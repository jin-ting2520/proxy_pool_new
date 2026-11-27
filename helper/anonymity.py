# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     anonymity
   Description :   代理匿名级别检测（v3.1）

   问题背景：旧实现只对 http/https 校验通过的代理调用 httpbin.org/ip，
   一旦回显失败就把匿名级别覆盖为 -1（未知），且 socks 代理永远停留在
   "非HTTP代理" 字符串，导致线上大量"未知/非HTTP"。

   v3.1 方案：
     - 回显接口可配置（ANONYMITY_URLS），默认 httpbin /anything（一次返回 origin+headers）
     - 按代理实际支持的类型自动选择 HTTP / SOCKS4 / SOCKS5 连接器
     - 判定规则：origin 含多个 IP → 透明(0)；回显请求头含代理标识 → 匿名(1)；否则高匿(2)
     - 已知级别在 ANONYMITY_RECHECK_DAYS 天内不重复检测
     - 失败不再覆盖已知级别（仅未知时保持未知，由回填任务重试）
     - 回填任务批量修复历史"未知/非HTTP代理"数据
-------------------------------------------------
   Change Activity:
                   2026/11/27: v3.1 新增（替代 check.py 内嵌匿名检测）
-------------------------------------------------
"""

import asyncio
import json
import logging
import re
import ssl
import time
from datetime import datetime

import aiohttp
from aiohttp_socks import ProxyConnector, ProxyType

from handler.configHandler import ConfigHandler
from handler.proxyHandler import ProxyHandler

logger = logging.getLogger(__name__)

_PROXY_RE = re.compile(r"^(?:.*@)?(?P<host>\d{1,3}(?:\.\d{1,3}){3}):(?P<port>\d{1,5})$")
ANONYMOUS_UNKNOWN = -1
ANONYMOUS_LABELS = {0: "透明", 1: "匿名", 2: "高匿", -1: "未知"}

_TYPE_KIND = {
    "http": "http",
    "httptohttps": "http",
    "https": "http",
    "socks4": "socks4",
    "socks4tohttps": "socks4",
    "socks5": "socks5",
    "socks5tohttps": "socks5",
}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_addr(proxy_addr):
    text = str(proxy_addr or "").strip()
    match = _PROXY_RE.match(text)
    if not match:
        if "@" in text:
            text = text.rsplit("@", 1)[1]
        parts = text.split(":")
        if len(parts) != 2:
            return None
        return parts[0], int(parts[1]) if parts[1].isdigit() else 80, "", ""
    username = ""
    password = ""
    if "@" in text:
        credentials, _ = text.rsplit("@", 1)
        if ":" in credentials:
            username, password = credentials.split(":", 1)
        else:
            username = credentials
    return match.group("host"), int(match.group("port")), username, password


def _kinds_for_types(types):
    kinds = []
    for ptype in types or []:
        kind = _TYPE_KIND.get(str(ptype))
        if kind and kind not in kinds:
            kinds.append(kind)
    return kinds


def _make_connector(kind, host, port, username="", password=""):
    try:
        if kind == "http":
            return ProxyConnector(proxy_type=ProxyType.HTTP, host=host, port=port,
                                  username=username or None, password=password or None)
        if kind == "socks4":
            return ProxyConnector(proxy_type=ProxyType.SOCKS4, host=host, port=port,
                                  username=username or None)
        if kind == "socks5":
            return ProxyConnector(proxy_type=ProxyType.SOCKS5, host=host, port=port,
                                  username=username or None, password=password or None)
    except Exception as exc:
        logger.debug("创建匿名检测连接器失败 kind=%s %s:%s: %s", kind, host, port, exc)
    return None


_IP_PATTERN = re.compile(r"^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
                          r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$")


def _classify(origin, request_headers, response_headers, proxy_host):
    """
    根据回显的 origin/请求头/响应头判定匿名级别；无法判定返回 None。

    实测规则（2026-11-27）：
      - origin 含多个 IP → 透明代理(0)
      - origin == 代理出口 IP 且带代理标识头 → 匿名(1)
      - origin == 代理出口 IP 且无标识头 → 高匿(2)
      - origin 不是代理 IP（单条且非 IPv6 出口）→ 大概率透明代理泄露客户端 IP(0)
    """
    origin = str(origin or "").strip()
    if not origin:
        return None
    origin_ips = [part.strip() for part in origin.split(",") if part.strip()]
    headers = {}
    for source in (request_headers or {}, response_headers or {}):
        try:
            for key, value in dict(source).items():
                headers[str(key).lower()] = str(value)
        except Exception:
            continue
    markers = ("via", "proxy-connection", "x-forwarded-for", "forwarded",
               "client-ip", "x-real-ip", "x-client-ip", "proxy-agent", "x-proxy-id")
    has_marker = any(marker in headers for marker in markers)
    if len(origin_ips) > 1:
        return 0
    origin_ip = origin_ips[0]
    if proxy_host and origin_ip == str(proxy_host).strip():
        return 1 if has_marker else 2
    # 代理出口为 IPv6（常见于双栈代理）时无法与 IPv4 代理地址比较，保守记为匿名
    if ":" in origin_ip and proxy_host and ":" not in str(proxy_host):
        return 1
    if _IP_PATTERN.match(origin_ip):
        # 回显 IP 与代理 IP 不一致：要么多跳，要么透明代理泄露客户端 IP；按透明处理
        return 0
    return None


async def _probe(session, url, timeout):
    """请求回显接口，返回 (origin, request_headers, response_headers) 或 None。"""
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout), ssl=False) as response:
        if response.status != 200:
            return None
        text = await response.text()
    response_headers = {}
    try:
        response_headers = dict(response.headers)
    except Exception:
        pass
    payload = None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict):
        origin = payload.get("origin")
        if origin is None:
            error = payload.get("error")
            if isinstance(error, str):
                return None
        headers = payload.get("headers")
        if not isinstance(headers, dict):
            headers = {}
        if origin:
            return str(origin), headers, response_headers
        ip = payload.get("ip") or payload.get("query")
        if ip:
            return str(ip), headers, response_headers
    # 纯文本 IP 回显（严格校验，避免把 HTML 里的 IP 误判为回显）
    text = str(text or "").strip()
    if text and len(text) < 200 and "<" not in text:
        candidate = text.split()[0].strip()
        if candidate and (_IP_PATTERN.match(candidate) or ":" in candidate and candidate.count(":") > 1):
            return candidate, {}, response_headers
        # 兼容「当前 IP：1.2.3.4 来自于：…」等中文回显
        match = re.search(r"((?:\d{1,3}\.){3}\d{1,3})", text)
        if match:
            return match.group(1), {}, response_headers
    return None


async def detect_anonymity(proxy_addr, proxy_types=None, endpoints=None, timeout=None, budget=None):
    """
    检测单个代理的匿名级别（带总时间预算，超时返回未知）。
    :return: dict {"level": 0/1/2 或 None, "origin": str, "endpoint": str, "kind": str}
    """
    if budget is None:
        try:
            budget = int(ConfigHandler().anonymityTotalTimeout or 12)
        except Exception:
            budget = 12
    try:
        return await asyncio.wait_for(
            _detect_anonymity_inner(proxy_addr, proxy_types, endpoints, timeout),
            timeout=max(3, int(budget)))
    except asyncio.TimeoutError:
        logger.debug("匿名检测超时 %s（>%ss）", proxy_addr, budget)
        return {"level": None, "origin": "", "endpoint": "", "kind": ""}
    except Exception as exc:
        logger.debug("匿名检测异常 %s: %s", proxy_addr, exc)
        return {"level": None, "origin": "", "endpoint": "", "kind": ""}


async def _probe_kind(kind, host, port, username, password, endpoints, timeout):
    """单个连接器类型内并发探测所有回显端点，返回 [(endpoint, probed)]。"""
    connector = _make_connector(kind, host, port, username, password)
    if connector is None:
        return []
    output = []
    try:
        async with aiohttp.ClientSession(
                connector=connector,
                timeout=aiohttp.ClientTimeout(total=max(2, timeout + 1))) as session:
            tasks = {asyncio.create_task(_probe(session, endpoint, timeout)): endpoint
                     for endpoint in endpoints}
            done, pending = await asyncio.wait(tasks.keys(), timeout=timeout + 0.5)
            for task in pending:
                task.cancel()
            for task in done:
                endpoint = tasks[task]
                try:
                    probed = task.result()
                except Exception:
                    continue
                if probed:
                    output.append((endpoint, probed))
    except Exception as exc:
        logger.debug("匿名检测 kind=%s 异常: %s", kind, exc)
    finally:
        try:
            await connector.close()
        except Exception:
            pass
    return output


async def _detect_anonymity_inner(proxy_addr, proxy_types=None, endpoints=None, timeout=None):
    parsed = _parse_addr(proxy_addr)
    if not parsed:
        return {"level": None, "origin": "", "endpoint": "", "kind": ""}
    host, port, username, password = parsed
    if endpoints is None or timeout is None:
        conf = ConfigHandler()
        if endpoints is None:
            try:
                endpoints = conf.anonymityUrls
                if isinstance(endpoints, str):
                    endpoints = json.loads(endpoints)
            except Exception:
                endpoints = None
        if timeout is None:
            try:
                timeout = int(conf.anonymityTimeout or 6)
            except Exception:
                timeout = 6
    if not isinstance(endpoints, list) or not endpoints:
        endpoints = ["http://httpbin.org/anything", "http://httpbin.org/ip"]
    kinds = _kinds_for_types(proxy_types or [])
    if not kinds:
        kinds = ["http", "socks5", "socks4"]
    for kind in kinds:
        probed_items = await _probe_kind(kind, host, port, username, password, endpoints, timeout)
        levels = []
        origin_seen = ""
        for endpoint, probed in probed_items:
            if not probed:
                continue
            origin, request_headers, response_headers = probed
            level = _classify(origin, request_headers, response_headers, host)
            if level is None:
                continue
            levels.append((level, origin, endpoint))
            origin_seen = origin_seen or origin
            if len(levels) >= 2:
                break
        if levels:
            level, origin, endpoint = min(levels, key=lambda item: item[0])
            return {"level": level, "origin": origin or origin_seen,
                    "endpoint": endpoint, "kind": kind}
    return {"level": None, "origin": "", "endpoint": "", "kind": ""}


def is_unknown(anonymous):
    return anonymous not in (0, 1, 2)


def _is_stale(proxy, recheck_days):
    if recheck_days <= 0:
        return True
    checked_at = getattr(proxy, "anonymous_time", "") or ""
    if not checked_at:
        return True
    try:
        moment = datetime.strptime(checked_at, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    return (datetime.now() - moment).days >= recheck_days


async def _backfill_async(limit, concurrency=30):
    conf = ConfigHandler()
    try:
        recheck_days = int(conf.anonymityRecheckDays)
    except Exception:
        recheck_days = 7
    try:
        endpoints = conf.anonymityUrls
        if isinstance(endpoints, str):
            endpoints = json.loads(endpoints)
    except Exception:
        endpoints = None
    try:
        timeout = int(conf.anonymityTimeout or 6)
    except Exception:
        timeout = 6
    handler = ProxyHandler()
    proxies = handler.getAll()
    candidates = [proxy for proxy in proxies
                  if is_unknown(proxy.anonymous) or _is_stale(proxy, recheck_days)]
    candidates.sort(key=lambda item: getattr(item, "anonymous_time", "") or "")
    selected = candidates[:limit]
    if not selected:
        return {"checked": 0, "resolved": 0, "failed": 0, "duration_ms": 0}
    started = time.time()
    semaphore = asyncio.Semaphore(max(1, int(concurrency)))

    async def worker(proxy):
        async with semaphore:
            types = proxy.proxy_type if isinstance(proxy.proxy_type, list) else []
            result = await detect_anonymity(proxy.proxy, types, endpoints, timeout)
            level = result.get("level")
            if level in (0, 1, 2):
                proxy.anonymous = level
                proxy.anonymous_time = _now()
                handler.put(proxy)
                return True
            return False

    results = await asyncio.gather(*[worker(proxy) for proxy in selected], return_exceptions=True)
    resolved = sum(1 for item in results if item is True)
    failed = len(selected) - resolved
    duration_ms = int((time.time() - started) * 1000)
    logger.info("匿名级别回填完成: 检查=%s 成功=%s 失败=%s 耗时=%sms",
                len(selected), resolved, failed, duration_ms)
    return {"checked": len(selected), "resolved": resolved, "failed": failed,
            "duration_ms": duration_ms}


def backfill_anonymity(limit=None):
    """回填匿名级别（同步入口，供调度器线程调用）。"""
    conf = ConfigHandler()
    if not bool(conf.anonymityBackfillEnabled):
        return {"checked": 0, "resolved": 0, "failed": 0, "duration_ms": 0, "skipped": True}
    try:
        limit = int(limit or conf.anonymityBackfillBatch or 600)
    except Exception:
        limit = 60
    try:
        return asyncio.run(_backfill_async(limit))
    except Exception as exc:
        logger.exception("匿名级别回填任务异常: %s", exc)
        return {"checked": 0, "resolved": 0, "failed": 1, "duration_ms": 0}
