# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     check
   Description :   执行代理校验 异步优化
   Author :        jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2019/08/06: 执行代理校验
                   2021/05/25: 分别校验http和https
                   2022/08/16: 获取代理Region信息
                   2025/5/14: 获取代理匿名信息
                              修复代理Region信息
                              添加socks代理效验
                   2025/5/16  添加socks代理效验https网站
                   2025/5/18  修改代理检测方法
                   2025/5/20  异步重构提升性能
                   2026/11/27: 修复 queue.join() 死锁（validator 异常时未 task_done）
                              共享 region/匿名检测 Session、region 前缀缓存、并发上限
                              print 改为 logging
-------------------------------------------------
"""
__author__ = 'jingting'

import asyncio
import inspect
import json
import logging
import os
import time
from datetime import datetime

import aiohttp

from handler.logHandler import LogHandler
from helper.validator import ProxyValidator
from handler.proxyHandler import ProxyHandler
from handler.configHandler import ConfigHandler

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 外网辅助请求（region / anonymous）资源控制
#   - region 查询直连外网，所有 worker 复用一个 ClientSession
#   - 匿名检测复用同一个 ClientSession，具体代理通过 per-request proxy 参数传入
#   - session 与信号量都绑定事件循环（scheduler 每次任务都是新 loop），按 loop 缓存
# --------------------------------------------------------------------------- #
REGION_TIMEOUT = 5
REGION_CACHE_TTL = 1800          # 成功结果缓存 30 分钟
REGION_CACHE_FAIL_TTL = 60       # 失败结果只缓存 1 分钟，避免 whois 故障时反复请求
REGION_CACHE_MAX = 4096
REGION_PREFIX_OCTETS = 3         # 同 /24 前缀共用一次查询结果
REGION_FALLBACK = '未知或请求失败'

# ---------------------------------------------------------------- #
# IP 归属地查询服务（按顺序尝试，失败自动切换下一个）
#   - 部分公网 IP 库在服务器直连不可用（被墙/限流），此时会经由
#     setting.PROXIES 配置的上游代理再试一次（USE_PROXY=True 时）
#   - 连续失败 5 次后暂停 2 分钟，避免整轮抓取被慢速查询拖死
# ---------------------------------------------------------------- #
REGION_PROVIDERS = [
    {"name": "ip-api", "kind": "json",
     "url": "http://ip-api.com/json/{ip}?lang=zh-CN&fields=status,country,regionName,city,isp"},
    {"name": "pconline", "kind": "pconline",
     "url": "https://whois.pconline.com.cn/ipJson.jsp?ip={ip}&json=true"},
    {"name": "ipinfo", "kind": "ipinfo", "url": "https://ipinfo.io/{ip}/json"},
]
_REGION_PROVIDER_STATE = {"fails": 0, "skip_until": 0.0}


def _format_region(provider, data):
    """把不同服务商的返回结构统一成中文地区字符串；无法解析返回 None。"""
    if not isinstance(data, dict):
        return None
    kind = provider.get("kind")
    if kind == "json":
        if data.get("status") != "success":
            return None
        parts = [str(data.get(key) or "").strip() for key in ("country", "regionName", "city", "isp")]
        text = " ".join(part for part in parts[:3] if part)
        return text or None
    if kind == "pconline":
        return str(data.get("addr") or "").strip() or None
    if kind == "ipinfo":
        parts = [str(data.get(key) or "").strip() for key in ("country", "region", "city")]
        text = " ".join(part for part in parts if part)
        return text or None
    return None


def _env_int(name, default):
    """读取正整数环境变量，非法值回退默认值（避免配置错误导致 import 失败）。"""
    try:
        value = int(os.getenv(name, ""))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


REGION_CONCURRENCY = _env_int("REGION_CONCURRENCY", 16)
ANONYMOUS_CONCURRENCY = _env_int("ANONYMOUS_CONCURRENCY", 32)

_LOOP_STATE_ATTR = "_proxy_pool_check_state"
# IP 前缀 -> (region, expire_ts)；region 是纯外网只读查询，可安全缓存
_REGION_CACHE = {}


def _get_loop_state():
    """获取当前事件循环的共享状态（session + 信号量），懒创建。"""
    loop = asyncio.get_running_loop()
    state = getattr(loop, _LOOP_STATE_ATTR, None)
    if state is None:
        state = {
            "direct_session": None,
            "anonymous_session": None,
            "region_semaphore": asyncio.Semaphore(max(1, REGION_CONCURRENCY)),
            "anonymous_semaphore": asyncio.Semaphore(max(1, ANONYMOUS_CONCURRENCY)),
        }
        setattr(loop, _LOOP_STATE_ATTR, state)
    return state


def _get_direct_session(state):
    """复用无代理的 ClientSession（region 查询等直连外网请求）。"""
    session = state.get("direct_session")
    if session is None or session.closed:
        connector = aiohttp.TCPConnector(limit=max(1, REGION_CONCURRENCY), ttl_dns_cache=300)
        session = aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=REGION_TIMEOUT,
                                          connect=min(3, REGION_TIMEOUT),
                                          sock_read=REGION_TIMEOUT),
        )
        state["direct_session"] = session
    return session


def _get_anonymous_session(state):
    """复用匿名检测的 ClientSession，具体代理通过 per-request proxy 参数传入。"""
    session = state.get("anonymous_session")
    if session is None or session.closed:
        connector = aiohttp.TCPConnector(limit=max(1, ANONYMOUS_CONCURRENCY), ttl_dns_cache=300)
        session = aiohttp.ClientSession(connector=connector)
        state["anonymous_session"] = session
    return session


async def _close_shared_sessions():
    """关闭当前事件循环内的共享 session（Checker 结束时调用）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    state = getattr(loop, _LOOP_STATE_ATTR, None)
    if not state:
        return
    for key in ("direct_session", "anonymous_session"):
        session = state.get(key)
        if session is None or session.closed:
            continue
        try:
            result = session.close()
            if inspect.isawaitable(result):
                await result
        except Exception as e:
            logger.debug("关闭共享 session 失败: %s", e)
    try:
        delattr(loop, _LOOP_STATE_ATTR)
    except Exception:
        pass


def _extract_ip(proxy_addr):
    """从代理字符串中取出 IP（兼容 user:pass@ip:port 格式）。"""
    addr = str(proxy_addr or "").strip()
    if '@' in addr:
        addr = addr.rsplit('@', 1)[1]
    return addr.split(':')[0].strip()


def _region_cache_key(ip):
    """按 IP 前缀（默认 /24）生成缓存 key，减少重复外网查询。"""
    parts = ip.split('.')
    if len(parts) == 4:
        return '.'.join(parts[:REGION_PREFIX_OCTETS])
    return ip


def _region_cache_get(key):
    entry = _REGION_CACHE.get(key)
    if not entry:
        return None
    region, expire_at = entry
    if expire_at <= time.time():
        _REGION_CACHE.pop(key, None)
        return None
    return region


def _region_cache_put(key, region, ttl):
    if len(_REGION_CACHE) >= REGION_CACHE_MAX:
        _REGION_CACHE.clear()
    _REGION_CACHE[key] = (region, time.time() + ttl)


# ---------------------------------------------------------------------- #
# 代理类型与复检策略
# ---------------------------------------------------------------------- #
ALL_PROXY_TYPES = ["http", "httptohttps", "https", "socks4",
                   "socks4tohttps", "socks5", "socks5tohttps"]
BASE_PROXY_TYPES = ["http", "https", "socks4", "socks5"]
TYPE_DEPENDENCIES = {
    "httptohttps": "http",
    "socks4tohttps": "socks4",
    "socks5tohttps": "socks5",
}


def _anon_stale(proxy, recheck_days):
    """已知匿名级别是否需要按天数复检。"""
    if recheck_days <= 0:
        return True
    checked_at = getattr(proxy, "anonymous_time", "") or ""
    if not checked_at:
        return True
    try:
        moment = datetime.strptime(str(checked_at), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    return (datetime.now() - moment).days >= int(recheck_days)


class DoValidator(object):
    """ 执行校验 """

    conf = ConfigHandler()

    @classmethod
    async def validator(cls, proxy, work_type):
        """
        校验入口（异步并行）。

        v3.1 优化：
          - CHECK_USE_EXISTING_TYPES 开启时，已分类代理只复检已有类型（新代理仍全类型检测），
            避免每轮都做 7 类全量探测，显著加快存活检测；
          - 匿名级别按 ANONYMITY_RECHECK_DAYS 复检，失败不覆盖已知值；
          - 地区只读缓存（由地区回填任务批量补齐），不再逐代理实时请求外网。
        """
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        validator_map = {
            "http": cls.httpValidator,
            "httptohttps": cls.httptohttpsValidator,
            "https": cls.httpsValidator,
            "socks4": cls.socks4Validator,
            "socks4tohttps": cls.socks4tohttpsValidator,
            "socks5": cls.socks5Validator,
            "socks5tohttps": cls.socks5tohttpsValidator,
        }
        existing = [ptype for ptype in (proxy.proxy_type or [])
                    if isinstance(ptype, str) and ptype in ALL_PROXY_TYPES]
        use_existing = bool(cls.conf.checkUseExistingTypes) and bool(existing)
        results = {ptype: False for ptype in ALL_PROXY_TYPES}

        if use_existing:
            # 只复检已有类型（含依赖的基础类型）
            needed = set(existing)
            for dep_type, base_type in TYPE_DEPENDENCIES.items():
                if dep_type in needed:
                    needed.add(base_type)
            base_tasks = {
                ptype: asyncio.create_task(validator_map[ptype](proxy))
                for ptype in BASE_PROXY_TYPES if ptype in needed
            }
            if base_tasks:
                base_results = await asyncio.gather(*base_tasks.values(), return_exceptions=True)
                for ptype, value in zip(base_tasks.keys(), base_results):
                    if isinstance(value, BaseException):
                        logger.warning("校验器异常 %s type=%s: %s", proxy.proxy, ptype, value)
                        value = False
                    results[ptype] = bool(value)
            dep_tasks = {
                dep_type: asyncio.create_task(validator_map[dep_type](proxy))
                for dep_type, base_type in TYPE_DEPENDENCIES.items()
                if dep_type in needed and results.get(base_type)
            }
            if dep_tasks:
                dep_results = await asyncio.gather(*dep_tasks.values(), return_exceptions=True)
                for dep_type, value in zip(dep_tasks.keys(), dep_results):
                    if isinstance(value, BaseException):
                        value = False
                    results[dep_type] = bool(value)
        else:
            # 全类型检测（新代理首检）
            base_tasks = {
                ptype: asyncio.create_task(validator_map[ptype](proxy))
                for ptype in BASE_PROXY_TYPES
            }
            base_results = await asyncio.gather(*base_tasks.values(), return_exceptions=True)
            for ptype, value in zip(base_tasks.keys(), base_results):
                if isinstance(value, BaseException):
                    logger.warning("校验器异常 %s type=%s: %s", proxy.proxy, ptype, value)
                    value = False
                results[ptype] = bool(value)
            dep_tasks = {
                dep_type: asyncio.create_task(validator_map[dep_type](proxy))
                for dep_type, base_type in TYPE_DEPENDENCIES.items()
                if results.get(base_type)
            }
            if dep_tasks:
                dep_results = await asyncio.gather(*dep_tasks.values(), return_exceptions=True)
                for dep_type, value in zip(dep_tasks.keys(), dep_results):
                    if isinstance(value, BaseException):
                        value = False
                    results[dep_type] = bool(value)

        proxy.check_count += 1
        proxy.last_time = now
        proxy.last_status = any(results.values())

        if proxy.last_status:
            proxy.proxy_type = [ptype for ptype in ALL_PROXY_TYPES if results.get(ptype)]
            proxy.fail_count = max(proxy.fail_count - 1, 0)
            # ---- 匿名级别（未知/历史字符串/过期时才检测） ----
            current_anonymous = proxy.anonymous if proxy.anonymous in (0, 1, 2) else -1
            try:
                recheck_days = int(cls.conf.anonymityRecheckDays)
            except Exception:
                recheck_days = 7
            if current_anonymous not in (0, 1, 2) or _anon_stale(proxy, recheck_days):
                try:
                    from helper.anonymity import detect_anonymity
                    detail = await detect_anonymity(proxy.proxy, proxy.proxy_type)
                    level = detail.get("level")
                    if level in (0, 1, 2):
                        proxy.anonymous = level
                        proxy.anonymous_time = now
                    elif current_anonymous not in (0, 1, 2):
                        proxy.anonymous = -1
                except Exception as exc:
                    logger.debug("匿名检测失败 %s: %s", proxy.proxy, exc)
                    if current_anonymous not in (0, 1, 2):
                        proxy.anonymous = -1
            # ---- 地区（仅读缓存，实时补齐由地区回填任务完成） ----
            if work_type == "raw" and bool(cls.conf.proxyRegion):
                try:
                    from helper.region import cached_region, is_valid_region
                    if not is_valid_region(proxy.region):
                        region = cached_region(proxy.proxy)
                        if region:
                            proxy.region = region
                            proxy.region_time = now
                except Exception as exc:
                    logger.debug("地区缓存读取失败 %s: %s", proxy.proxy, exc)
        else:
            proxy.fail_count += 1
            if proxy.anonymous not in (0, 1, 2):
                proxy.anonymous = -1
        return proxy

    @classmethod
    async def _runValidators(cls, funcs, proxy):
        """
        并行执行一组校验函数。
        单个校验器抛异常时按 False 处理（并记录日志），不影响同组其它校验，
        避免 gather 直接抛出导致整个代理校验中断。
        """
        if not funcs:
            return True
        results = await asyncio.gather(*(func(proxy.proxy) for func in funcs), return_exceptions=True)
        valid = True
        for result in results:
            if isinstance(result, BaseException):
                logger.warning("validator 执行异常 %s: %s", proxy.proxy, result)
                valid = False
            elif not result:
                valid = False
        return valid

    @classmethod
    async def httpValidator(cls, proxy):
        return await cls._runValidators(ProxyValidator.http_validator, proxy)

    @classmethod
    async def httptohttpsValidator(cls, proxy):
        return await cls._runValidators(ProxyValidator.httptohttps_validator, proxy)

    @classmethod
    async def httpsValidator(cls, proxy):
        return await cls._runValidators(ProxyValidator.https_validator, proxy)

    @classmethod
    async def socks4Validator(cls, proxy):
        return await cls._runValidators(ProxyValidator.socks4_validator, proxy)

    @classmethod
    async def socks4tohttpsValidator(cls, proxy):
        return await cls._runValidators(ProxyValidator.socks4tohttps_validator, proxy)

    @classmethod
    async def socks5Validator(cls, proxy):
        return await cls._runValidators(ProxyValidator.socks5_validator, proxy)

    @classmethod
    async def socks5tohttpsValidator(cls, proxy):
        return await cls._runValidators(ProxyValidator.socks5tohttps_validator, proxy)

    @classmethod
    def preValidator(cls, proxy):
        for func in ProxyValidator.pre_validator:
            if not func(proxy):
                return False
        return True

    @classmethod
    async def region_get(cls, proxy):
        """
        查询代理 IP 归属地（兼容入口）。
        v3.1 起校验链路只读缓存；未命中时会做一次单条查询，主要用于管理后台/调试。
        """
        try:
            from helper.region import cached_region, resolve_single
            cached = cached_region(proxy)
            if cached:
                return cached
            ip = _extract_ip(proxy)
            if not ip:
                return REGION_FALLBACK
            region = await asyncio.to_thread(resolve_single, ip)
            return region or REGION_FALLBACK
        except Exception as e:
            logger.warning("region_get 失败 %s: %s", proxy, e)
            return REGION_FALLBACK

    # 0 透明代理
    # 1 普通匿名代理
    # 2 高匿代理
    @classmethod
    async def anonymousValidator(cls, proxy_addr: str, https: bool = False, timeout: float = 5.0) -> int:
        """
        判断代理的匿名等级（兼容入口，实际委托 helper.anonymity）：
        0 = 透明代理 / 1 = 匿名代理 / 2 = 高匿代理 / -1 = 检测失败
        """
        try:
            from helper.anonymity import detect_anonymity
            types = ["https"] if https else ["http"]
            result = await detect_anonymity(proxy_addr, types, timeout=timeout)
            level = result.get("level")
            return level if level in (0, 1, 2) else -1
        except Exception as e:
            logger.warning("anonymousValidator 检测失败 %s: %s", proxy_addr, e)
            return -1


async def worker(name: str, work_type: str, queue: asyncio.Queue):
    """
    异步工作协程
    :param name: 工作者名称
    :param work_type: raw/use
    :param queue: 任务队列
    """
    log = LogHandler("checker")
    proxy_handler = ProxyHandler()
    conf = ConfigHandler()

    log.info(f"{work_type.title()}ProxyCheck - {name}: start")

    while True:
        try:
            proxy = queue.get_nowait()
        except asyncio.QueueEmpty:
            log.info(f"{work_type.title()}ProxyCheck - {name}: All Proxy Check Complete")
            break

        try:
            # 执行异步校验
            proxy = await DoValidator.validator(proxy, work_type)

            # 处理校验结果
            if work_type == "raw":
                if proxy.last_status:
                    if proxy_handler.exists(proxy):
                        log.info(f'RawProxyCheck - {name}: {proxy.proxy.ljust(23)} {proxy.proxy_type} exist')
                    else:
                        log.info(f'RawProxyCheck - {name}: {proxy.proxy.ljust(23)} {proxy.proxy_type} pass')
                        proxy_handler.put(proxy)
                else:
                    log.info(f'RawProxyCheck - {name}: {proxy.proxy.ljust(23)} fail')
            else:
                if proxy.last_status:
                    log.info(f'UseProxyCheck - {name}: {proxy.proxy.ljust(23)} {proxy.proxy_type} pass')
                    proxy_handler.put(proxy)
                else:
                    if proxy.fail_count > conf.maxFailCount:
                        log.info(
                            f'UseProxyCheck - {name}: {proxy.proxy.ljust(23)} fail, count {proxy.fail_count} delete')
                        proxy_handler.delete(proxy)
                    else:
                        log.info(f'UseProxyCheck - {name}: {proxy.proxy.ljust(23)} fail, count {proxy.fail_count} keep')
                        proxy_handler.put(proxy)

        except Exception as e:
            log.error(f"Worker {name} error: {str(e)}")
        finally:
            # 无论校验成功、失败还是抛异常，都必须归还任务，否则 queue.join() 永久阻塞
            queue.task_done()


async def Checker(tp: str, queue: asyncio.Queue):
    """
    异步代理检查器
    :param tp: raw/use
    :param queue: 代理队列
    """
    conf = ConfigHandler()
    try:
        max_workers = max(1, int(conf.workersNumber))
    except (TypeError, ValueError):
        max_workers = 100

    log = LogHandler("checker")
    log.info(f"Starting {max_workers} async workers for {tp} proxy check")

    # 创建工作者任务
    workers = [
        asyncio.create_task(worker(f"worker_{i:03d}", tp, queue))
        for i in range(max_workers)
    ]

    try:
        # 等待队列处理完成
        await queue.join()
    finally:
        # 队列处理完成或异常时都取消 worker，避免任务泄漏
        for w in workers:
            w.cancel()

        # 等待任务取消完成
        await asyncio.gather(*workers, return_exceptions=True)

        # 关闭当前事件循环复用的共享 session
        await _close_shared_sessions()

    log.info(f"All {tp} proxy checks completed")