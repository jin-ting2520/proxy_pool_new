# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     region
   Description :   代理 IP 地区查询（v3.1）

   目标：稳定、可配置、可批量、可缓存。
     - 服务商可配置（REGION_PROVIDERS）：ip-api（支持 batch 批量）、ipinfo、baidu、pconline、custom
     - 查询结果按 IP /24 段缓存到 Redis（REGION_CACHE_DAYS），跨进程/重启复用
     - 回填任务：批量修复代理池中地区未知/为空的历史数据（ip-api batch 100 条/请求）
     - 校验链路不再逐代理实时查询外网，避免拖慢检测；新代理由回填任务在分钟级补齐

   在线服务商地址/字段适配集中在 _PROVIDER_IMPL，新增服务商只需扩展该表。
-------------------------------------------------
   Change Activity:
                   2026/11/27: v3.1 新增（替代 check.py 内嵌的 pconline 单源查询）
-------------------------------------------------
"""

import json
import logging
import os
import threading
import time
from datetime import datetime

import requests
import urllib3

from db.kvStore import get_store
from handler.configHandler import ConfigHandler
from handler.proxyHandler import ProxyHandler
from helper.ip2region import lookup_region as ip2region_lookup

urllib3.disable_warnings()

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

REGION_CACHE_HASH = "proxy_pool:region:cache"
REGION_CACHE_MAX = 200000
REGION_FALLBACK = ""
_UNKNOWN_MARKERS = ("未知", "error", "失败", "None")

# 进程内二级缓存（Redis 缓存命中时避免反序列化开销）
_local_cache = {}
_local_cache_lock = threading.Lock()
_PROVIDER_FAIL_STATE = {"fails": 0, "skip_until": 0.0, "provider": ""}


# ---------------------------------------------------------------------- #
# 工具
# ---------------------------------------------------------------------- #
def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def is_valid_region(region):
    """判断地区是否有效（过滤历史"未知或请求失败"等占位值）。"""
    if not region:
        return False
    text = str(region).strip()
    if not text or len(text) > 80:
        return False
    for marker in _UNKNOWN_MARKERS:
        if marker in text:
            return False
    return True


def _extract_ip(proxy_addr):
    addr = str(proxy_addr or "").strip()
    if "@" in addr:
        addr = addr.rsplit("@", 1)[1]
    return addr.split(":")[0].strip()


def _cache_key(ip):
    parts = str(ip or "").split(".")
    if len(parts) == 4:
        return ".".join(parts[:3])
    return str(ip or "")


def _upstream_proxies(conf):
    try:
        if bool(conf.useProxy):
            proxies = conf.proxies
            if isinstance(proxies, dict) and proxies:
                return proxies
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------- #
# 服务商实现（同步 requests；回填任务在调度器线程中执行）
# ---------------------------------------------------------------------- #
def _provider_ip_api_batch(ips, config, proxies):
    url = "http://ip-api.com/batch?lang=%s&fields=status,country,regionName,city,isp,query" % (
        config.get("lang") or "zh-CN")
    timeout = int(config.get("timeout") or 8)
    response = requests.post(url, json=list(ips), proxies=proxies, timeout=(6, timeout))
    response.raise_for_status()
    data = response.json()
    result = {}
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict) or item.get("status") != "success":
                continue
            ip = item.get("query")
            parts = [str(item.get(key) or "").strip() for key in ("country", "regionName", "city")]
            region = " ".join(part for part in parts if part)
            if ip and region:
                result[ip] = region
    return result


def _format_ip_api(item):
    if not isinstance(item, dict) or item.get("status") != "success":
        return ""
    parts = [str(item.get(key) or "").strip() for key in ("country", "regionName", "city")]
    return " ".join(part for part in parts if part)


def _provider_ip_api_single(ip, config, proxies):
    url = ("http://ip-api.com/json/%s?lang=%s&fields=status,country,regionName,city,isp"
           % (ip, config.get("lang") or "zh-CN"))
    timeout = int(config.get("timeout") or 8)
    response = requests.get(url, proxies=proxies, timeout=(6, timeout))
    response.raise_for_status()
    return _format_ip_api(response.json())


def _provider_ipinfo(ip, config, proxies):
    timeout = int(config.get("timeout") or 8)
    response = requests.get("https://ipinfo.io/%s/json" % ip, proxies=proxies, timeout=(6, timeout))
    response.raise_for_status()
    data = response.json()
    parts = [str(data.get(key) or "").strip() for key in ("country", "region", "city")]
    return " ".join(part for part in parts if part)


def _provider_baidu(ip, config, proxies):
    """百度开放数据（国内可直连，稳定）。"""
    timeout = int(config.get("timeout") or 6)
    url = ("https://opendata.baidu.com/api.php?query=%s&co=&resource_id=6006&oe=utf8"
           % ip)
    response = requests.get(url, proxies=proxies, timeout=(6, timeout),
                            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.baidu.com/"})
    response.raise_for_status()
    data = response.json()
    try:
        items = data.get("data") or []
        if items and isinstance(items[0], dict):
            location = str(items[0].get("location") or "").strip()
            if location and location != "XX":
                return location
    except (AttributeError, TypeError, ValueError):
        pass
    return ""


_PCONLINE_STATE = {"last": 0.0, "lock": threading.Lock()}


def _provider_pconline(ip, config, proxies):
    """pconline：直连可用但有限流，需串行请求 + 间隔，503 时退避重试。"""
    timeout = int(config.get("timeout") or 6)
    url = "https://whois.pconline.com.cn/ipJson.jsp?ip=%s&json=true" % ip
    for attempt in range(2):
        with _PCONLINE_STATE["lock"]:
            wait = 0.35 - (time.time() - _PCONLINE_STATE["last"])
            if wait > 0:
                time.sleep(wait)
            _PCONLINE_STATE["last"] = time.time()
        try:
            response = requests.get(url, proxies=proxies, timeout=(6, timeout), verify=False)
            if response.status_code == 503:
                time.sleep(1.0 + attempt)
                continue
            response.raise_for_status()
            data = response.json()
            return str(data.get("addr") or "").strip()
        except Exception:
            if attempt == 0:
                time.sleep(0.8)
            else:
                raise
    return ""


def _provider_xdb(ip, config, proxies):
    """ip2region xdb 离线库（本地文件，永不联网；作为第四降级）。"""
    conf = ConfigHandler()
    try:
        if not bool(conf.regionXdbEnabled):
            return ""
        db_path = str(conf.regionXdbPath or "").strip() or None
    except Exception:
        db_path = config.get("path") or None
    if db_path and not os.path.isabs(db_path):
        db_path = os.path.join(PROJECT_ROOT, db_path)
    return ip2region_lookup(ip, db_path)


_PROVIDER_SINGLE = {
    "ip-api": _provider_ip_api_single,
    "ipinfo": _provider_ipinfo,
    "baidu": _provider_baidu,
    "pconline": _provider_pconline,
    "xdb": _provider_xdb,
}


def _provider_custom(ip, config, proxies):
    template = str(config.get("url") or "")
    if not template:
        return ""
    url = template.replace("{ip}", ip)
    timeout = int(config.get("timeout") or 8)
    response = requests.get(url, proxies=proxies, timeout=(6, timeout))
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError:
        return ""
    for field in ("region", "addr", "location", "city", "regionName"):
        value = data.get(field)
        if value:
            return str(value).strip()
    return ""


# ---------------------------------------------------------------------- #
# 配置
# ---------------------------------------------------------------------- #
def _load_config():
    conf = ConfigHandler()
    providers = []
    try:
        raw = conf.regionProviders
        if isinstance(raw, str):
            raw = json.loads(raw)
        if isinstance(raw, list):
            providers = [item for item in raw if isinstance(item, dict) and item.get("enabled", True)]
    except Exception as exc:
        logger.warning("读取地区查询服务配置失败，使用默认 ip-api: %s", exc)
    if not providers:
        providers = [{"name": "ip-api", "type": "ip-api", "enabled": True, "lang": "zh-CN",
                      "batch": True, "timeout": 8, "via_proxy": True}]
    proxies = _upstream_proxies(conf)
    try:
        cache_days = int(conf.regionCacheDays)
    except Exception:
        cache_days = 30
    return providers, proxies, cache_days


# ---------------------------------------------------------------------- #
# 缓存
# ---------------------------------------------------------------------- #
def _redis_get_many(keys, cache_days=0):
    """读取地区缓存；cache_days>0 时校验写入时间，过期数据忽略。"""
    if not keys:
        return {}
    result = {}
    expire_seconds = max(0, int(cache_days or 0)) * 86400
    now = time.time()
    try:
        store = get_store()
        if not store.available:
            return result
        values = store.client.hmget(REGION_CACHE_HASH, keys)
        for key, raw in zip(keys, values):
            if not raw:
                continue
            try:
                item = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if expire_seconds and now - float(item.get("ts") or 0) > expire_seconds:
                continue
            region = item.get("region") or ""
            if is_valid_region(region):
                result[key] = region
    except Exception as exc:
        logger.debug("读取地区缓存失败: %s", exc)
    return result


def _redis_put_many(mapping, cache_days):
    if not mapping or cache_days <= 0:
        return
    try:
        store = get_store()
        if not store.available:
            return
        payload = {}
        now = time.time()
        for key, region in mapping.items():
            payload[key] = json.dumps({"region": region, "ts": now}, ensure_ascii=False)
        if payload:
            store.client.hset(REGION_CACHE_HASH, mapping=payload)
    except Exception as exc:
        logger.debug("写入地区缓存失败: %s", exc)


def cached_region(proxy_addr):
    """仅从缓存取地区（不发外网请求），供校验链路使用。"""
    ip = _extract_ip(proxy_addr)
    if not ip:
        return ""
    key = _cache_key(ip)
    now = time.time()
    with _local_cache_lock:
        entry = _local_cache.get(key)
        if entry and entry[1] > now:
            return entry[0]
    try:
        cache_days = int(ConfigHandler().regionCacheDays)
    except Exception:
        cache_days = 30
    values = _redis_get_many([key], cache_days)
    region = values.get(key, "")
    if region:
        with _local_cache_lock:
            _local_cache[key] = (region, now + 1800)
    return region


# ---------------------------------------------------------------------- #
# 解析（批量优先，失败降级单条）
# ---------------------------------------------------------------------- #
def _batch_via_provider(ips, provider, proxies):
    """优先使用批量接口（目前 ip-api 支持），返回 {ip: region}。"""
    provider_type = provider.get("type")
    use_proxy_route = bool(provider.get("via_proxy", True))
    route = proxies if (use_proxy_route and proxies) else None
    if provider_type == "ip-api" and provider.get("batch", True) and len(ips) > 1:
        result = {}
        try:
            result.update(_provider_ip_api_batch(ips[:100], provider, route))
        except Exception as exc:
            logger.debug("ip-api 批量查询失败: %s", exc)
        return result
    return {}


def _cache_resolved(resolved, cache_days):
    if not resolved or cache_days <= 0:
        return
    mapping = {_cache_key(ip): region for ip, region in resolved.items()}
    _redis_put_many(mapping, cache_days)
    now = time.time()
    with _local_cache_lock:
        for key, region in mapping.items():
            _local_cache[key] = (region, now + 1800)


def resolve_batch(ips, proxy_override=None):
    """
    批量解析 IP 地区（同步，供回填任务使用）。
    策略：先批量接口（ip-api，100 条/请求）快速覆盖，再用单条接口（百度/pconline）兜底少量剩余。
    :return: {ip: region}（仅包含解析成功的）
    """
    ips = [ip for ip in dict.fromkeys(ips) if ip]
    if not ips:
        return {}
    providers, proxies, cache_days = _load_config()
    if proxy_override is not None:
        proxies = proxy_override
    resolved = {}
    keys = {ip: _cache_key(ip) for ip in ips}
    cached = _redis_get_many(list(set(keys.values())), cache_days)
    for ip, key in keys.items():
        if key in cached:
            resolved[ip] = cached[key]
    pending = [ip for ip in ips if ip not in resolved]

    batch_providers = [item for item in providers if item.get("batch") and item.get("type") == "ip-api"]
    single_providers = [item for item in providers if item not in batch_providers]

    # 1) 批量接口：按 100 条一批，最多 10 批（对应 ip-api 45 次/分钟限制内的安全范围）
    for provider in batch_providers:
        if not pending:
            break
        route = proxies if (provider.get("via_proxy", True) and proxies) else None
        for start in range(0, min(len(pending), 1000), 100):
            chunk = pending[start:start + 100]
            if not chunk:
                break
            try:
                batch_result = _provider_ip_api_batch(chunk, provider, route)
            except Exception as exc:
                logger.debug("批量地区查询失败 provider=%s: %s", provider.get("name"), exc)
                batch_result = {}
            for ip, region in batch_result.items():
                if is_valid_region(region):
                    resolved[ip] = region
            pending = [ip for ip in pending if ip not in resolved]
            if not pending:
                break
            time.sleep(0.25)
        pending = [ip for ip in pending if ip not in resolved]

    # 2) 单条接口兜底：在线服务最多处理 30 条；xdb 离线库处理全部剩余
    for provider in single_providers:
        if not pending:
            break
        resolver = _PROVIDER_SINGLE.get(provider.get("type"))
        route = proxies if (provider.get("via_proxy", True) and proxies) else None
        is_offline = provider.get("type") == "xdb"
        candidates = pending[:10000] if is_offline else pending[:30]
        for ip in candidates:
            try:
                region = resolver(ip, provider, route) if resolver else ""
            except Exception as exc:
                logger.debug("地区查询失败 provider=%s ip=%s: %s", provider.get("name"), ip, exc)
                region = ""
            if is_valid_region(region):
                resolved[ip] = region
        pending = [ip for ip in pending if ip not in resolved]

    _cache_resolved(resolved, cache_days)
    return resolved


def resolve_single(ip, proxy_override=None):
    """解析单个 IP（管理后台单代理检测使用）：优先直连单条接口，失败再用批量/代理。"""
    region = cached_region("%s:0" % ip)
    if region:
        return region
    providers, proxies, cache_days = _load_config()
    if proxy_override is not None:
        proxies = proxy_override
    for provider in providers:
        resolver = _PROVIDER_SINGLE.get(provider.get("type"))
        if not resolver:
            continue
        route = proxies if (provider.get("via_proxy", True) and proxies) else None
        try:
            value = resolver(ip, provider, route)
        except Exception as exc:
            logger.debug("单条地区查询失败 provider=%s ip=%s: %s", provider.get("name"), ip, exc)
            continue
        if is_valid_region(value):
            _cache_resolved({ip: value}, cache_days)
            return value
    result = resolve_batch([ip], proxy_override=proxy_override)
    return result.get(ip, "")


# ---------------------------------------------------------------------- #
# 回填任务
# ---------------------------------------------------------------------- #
def backfill_regions(limit=None):
    """
    回填代理池中地区未知/无效的代理。
    :return: {"checked": n, "resolved": n, "failed": n, "duration_ms": n}
    """
    conf = ConfigHandler()
    if not bool(conf.proxyRegion) or not bool(conf.regionBackfillEnabled):
        return {"checked": 0, "resolved": 0, "failed": 0, "duration_ms": 0, "skipped": True}
    try:
        limit = int(limit or conf.regionBackfillBatch or 500)
    except Exception:
        limit = 500
    started = time.time()
    handler = ProxyHandler()
    try:
        proxies = handler.getAll()
    except Exception as exc:
        logger.warning("地区回填读取代理池失败: %s", exc)
        return {"checked": 0, "resolved": 0, "failed": 0, "duration_ms": 0}
    unknown = [proxy for proxy in proxies if not is_valid_region(proxy.region)]
    if not unknown:
        return {"checked": 0, "resolved": 0, "failed": 0, "duration_ms": 0}
    # 优先处理从未查询过（region_time 为空）或最久未更新的
    unknown.sort(key=lambda item: getattr(item, "region_time", "") or "")
    selected = unknown[:limit]
    ips = []
    for proxy in selected:
        ip = _extract_ip(proxy.proxy)
        if ip and ip not in ips:
            ips.append(ip)
    resolved = resolve_batch(ips)
    fixed = 0
    failed = 0
    for proxy in selected:
        ip = _extract_ip(proxy.proxy)
        region = resolved.get(ip)
        try:
            proxy.region_time = _now()
            if region:
                proxy.region = region
                fixed += 1
            else:
                failed += 1
            handler.put(proxy)
        except Exception as exc:
            logger.debug("回填地区保存失败 %s: %s", proxy.proxy, exc)
    duration_ms = int((time.time() - started) * 1000)
    logger.info("地区回填完成: 检查=%s 成功=%s 失败=%s 耗时=%sms",
                len(selected), fixed, failed, duration_ms)
    return {"checked": len(selected), "resolved": fixed, "failed": failed,
            "duration_ms": duration_ms}
