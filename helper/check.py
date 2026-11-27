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


class DoValidator(object):
    """ 执行校验 """

    conf = ConfigHandler()

    @classmethod
    async def validator(cls, proxy, work_type):
        """
        校验入口  异步并行
        Args:
            proxy: Proxy Object
            work_type: raw/use
        Returns:
            Proxy Object
        """
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 并行执行基础校验（各校验器相互独立，单个异常按失败处理，不中断整体校验）
        http_ok, https_ok, socks4_ok, socks5_ok = await asyncio.gather(
            cls.httpValidator(proxy),
            cls.httpsValidator(proxy),
            cls.socks4Validator(proxy),
            cls.socks5Validator(proxy),
        )
        results = {
            "http": http_ok,
            "https": https_ok,
            "socks4": socks4_ok,
            "socks5": socks5_ok,
        }

        # 条件依赖校验：仅当对应基础校验通过时执行；三者相互独立，并行等待
        results["httptohttps"] = False
        results["socks4tohttps"] = False
        results["socks5tohttps"] = False
        dependent_tasks = {}
        # httptohttps 仅在 http 成功的前提下检查
        if results["http"]:
            dependent_tasks["httptohttps"] = asyncio.create_task(cls.httptohttpsValidator(proxy))
        # socks4tohttps 仅在 socks4 成功的前提下检查
        if results["socks4"]:
            dependent_tasks["socks4tohttps"] = asyncio.create_task(cls.socks4tohttpsValidator(proxy))
        # socks5tohttps 仅在 socks5 成功的前提下检查
        if results["socks5"]:
            dependent_tasks["socks5tohttps"] = asyncio.create_task(cls.socks5tohttpsValidator(proxy))
        if dependent_tasks:
            dependent_results = await asyncio.gather(*dependent_tasks.values(), return_exceptions=True)
            for key, value in zip(dependent_tasks.keys(), dependent_results):
                if isinstance(value, BaseException):
                    logger.warning("依赖校验 %s 执行异常: %s", key, value)
                    value = False
                results[key] = value

        # 初始化属性
        proxy.check_count += 1
        proxy.last_time = now
        proxy.last_status = any(results.values())

        # 成功或失败计数更新
        if proxy.last_status:
            proxy.proxy_type = [ptype for ptype, valid in results.items() if valid]
            proxy.fail_count = max(proxy.fail_count - 1, 0)
            # 匿名性检测
            if results["http"] or results["https"]:
                proxy.anonymous = await cls.anonymousValidator(proxy.proxy, results["https"])
            if work_type == "raw" and cls.conf.proxyRegion:
                proxy.region = await cls.region_get(proxy.proxy)
        else:
            proxy.fail_count += 1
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

    @staticmethod
    async def _request_region(session, url, proxy_url, timeout):
        """请求单个地区查询接口，返回解析后的 JSON（失败返回 None）。"""
        try:
            async with session.get(url, proxy=proxy_url, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                text = await resp.text()
        except Exception as exc:
            logger.debug("region 请求失败 url=%s proxy=%s: %s", url, proxy_url, exc)
            return None
        try:
            return json.loads((text or "").strip())
        except (TypeError, ValueError):
            return None

    @classmethod
    async def region_get(cls, proxy):
        """
        查询代理 IP 归属地。

        优化：
          - 同 /24 前缀缓存 + 并发上限 + 复用共享 Session
          - 多服务商自动降级；服务器直连不可用时经上游代理再试
          - 连续失败熔断，避免整轮校验被慢查询拖死
        """
        try:
            ip = _extract_ip(proxy)
            if not ip:
                return REGION_FALLBACK
            cache_key = _region_cache_key(ip)
            cached = _region_cache_get(cache_key)
            if cached is not None:
                return cached
            if time.time() < _REGION_PROVIDER_STATE["skip_until"]:
                return REGION_FALLBACK
            state = _get_loop_state()
            async with state["region_semaphore"]:
                # 等待信号量期间可能已有其它协程写入缓存，二次检查
                cached = _region_cache_get(cache_key)
                if cached is not None:
                    return cached
                session = _get_direct_session(state)
                conf = cls.conf
                # 直连优先；配置了上游代理时再经代理试一次（很多免费 IP 库直连会被限流/阻断）
                routes = [None]
                try:
                    if bool(conf.useProxy) and isinstance(conf.proxies, dict):
                        upstream = conf.proxies.get("http") or conf.proxies.get("https")
                        if upstream:
                            routes.append(upstream)
                except Exception:
                    pass
                region = REGION_FALLBACK
                for route in routes:
                    for provider in REGION_PROVIDERS:
                        data = await cls._request_region(
                            session, provider["url"].format(ip=ip), route, REGION_TIMEOUT)
                        value = _format_region(provider, data) if data else None
                        if value:
                            region = value
                            break
                    if region != REGION_FALLBACK:
                        break
                if region != REGION_FALLBACK:
                    _REGION_PROVIDER_STATE["fails"] = 0
                    _region_cache_put(cache_key, region, REGION_CACHE_TTL)
                else:
                    _REGION_PROVIDER_STATE["fails"] += 1
                    if _REGION_PROVIDER_STATE["fails"] >= 5:
                        _REGION_PROVIDER_STATE["skip_until"] = time.time() + 120
                        _REGION_PROVIDER_STATE["fails"] = 0
                        logger.warning("region 查询连续失败，暂停 120 秒后重试")
                    _region_cache_put(cache_key, REGION_FALLBACK, REGION_CACHE_FAIL_TTL)
                return region
        except Exception as e:
            logger.warning("region_get 失败 %s: %s", proxy, e)
            return REGION_FALLBACK

    # 0 透明代理
    # 1 普通匿名代理
    # 2 高匿代理
    @classmethod
    async def anonymousValidator(cls, proxy_addr: str, https: bool, timeout: float = 5.0) -> int:
        """
        判断代理的匿名等级：
        0 = Transparent（透明代理）
        1 = Anonymous（匿名代理）
        2 = Elite（高匿代理）
       -1 = Error（检测失败）

        优化：复用共享 Session（per-request proxy 参数区分代理）+ 并发上限，
        避免每个代理都新建 ClientSession；失败只记日志，不再向 stdout 打印。
        """
        scheme = 'https' if https else 'http'
        url = f'{scheme}://httpbin.org/ip'
        proxy = f'{scheme}://{proxy_addr}'
        try:
            state = _get_loop_state()
            async with state["anonymous_semaphore"]:
                session = _get_anonymous_session(state)
                async with session.get(url, proxy=proxy, timeout=timeout) as resp:
                    if not resp.status == 200:
                        return -1
                    data = await resp.json()
                    origin = data.get('origin', '')
                    headers = dict((k.lower(), v) for k, v in resp.headers.items())
                    # 判断真实IP是否泄露
                    if ',' in origin:
                        return 0  # 透明代理
                    # 判断是否存在代理标识头
                    proxy_headers = ['via', 'proxy-connection', 'x-forwarded-for', 'forwarded']
                    if any(h in headers for h in proxy_headers):
                        return 1  # 匿名代理

                    return 2  # 高匿代理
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