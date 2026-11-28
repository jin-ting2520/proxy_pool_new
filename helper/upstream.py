# -*- coding: utf-8 -*-
"""上游代理健康检查模块（v3.2.3）

上游代理（服务器 8521 端口）本身不可用时，需要代理的国外抓取源不应被误判为“失效”，
更不应触发连续失败自动禁用；本模块提供带 Redis 缓存的健康探测。
"""

import json
import logging
import time
from datetime import datetime

import requests
import urllib3

from db.kvStore import get_store
from handler.configHandler import ConfigHandler

logger = logging.getLogger(__name__)

urllib3.disable_warnings()

CACHE_KEY = "proxy_pool:upstream:health"
CACHE_TTL = 60
PROBE_URLS = (
    # GitHub raw 通常经上游代理最快（实测 0.4~0.7s），httpbin 作为备用
    "https://raw.githubusercontent.com/lionsoul2014/ip2region/master/README.md",
    "http://httpbin.org/ip",
)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _read_cache():
    try:
        store = get_store()
        if not store.available:
            return None
        raw = store.get(CACHE_KEY)
        if not raw:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        if time.time() - float(data.get("ts") or 0) > CACHE_TTL:
            return None
        data.pop("ts", None)
        return data
    except Exception:
        return None


def _write_cache(data):
    try:
        store = get_store()
        if not store.available:
            return
        payload = dict(data)
        payload["ts"] = time.time()
        store.set(CACHE_KEY, json.dumps(payload, ensure_ascii=False), ex=CACHE_TTL * 2)
    except Exception:
        pass


def check_upstream(force=False, timeout=5):
    """探测上游代理是否可用（Redis 缓存 60 秒；禁用代理时直接返回可用）。"""
    conf = ConfigHandler()
    try:
        enabled = bool(conf.useProxy)
    except Exception:
        enabled = False
    result = {
        "enabled": enabled,
        "ok": True,
        "latency_ms": 0,
        "checked_at": _now(),
        "error": "",
        "endpoint": "",
    }
    if not enabled:
        return result
    if not force:
        cached = _read_cache()
        if cached is not None:
            return cached
    try:
        proxies = conf.proxies
    except Exception:
        proxies = None
    if not isinstance(proxies, dict) or not proxies:
        result.update({"ok": False, "error": "未配置上游代理"})
        _write_cache(result)
        return result
    started = time.time()
    last_error = ""
    for url in PROBE_URLS:
        try:
            response = requests.get(url, proxies=proxies, timeout=(3, timeout), verify=False)
            latency = int((time.time() - started) * 1000)
            if 200 <= response.status_code < 400:
                result.update({"ok": True, "latency_ms": latency,
                               "checked_at": _now(), "endpoint": url})
                _write_cache(result)
                return result
            last_error = "HTTP %s" % response.status_code
        except Exception as exc:  # noqa: BLE001 - 探测失败即视为不可用
            last_error = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    latency = int((time.time() - started) * 1000)
    result.update({"ok": False, "latency_ms": latency,
                   "checked_at": _now(),
                   "error": "上游代理不可用: %s" % (last_error or "连接失败")})
    logger.warning("上游代理健康检查失败: %s", result["error"])
    _write_cache(result)
    return result


def upstream_available():
    """便捷函数：上游代理是否可用（禁用代理时视为可用）。"""
    try:
        return bool(check_upstream().get("ok"))
    except Exception:
        return False


def invalidate_cache():
    try:
        store = get_store()
        if store.available:
            store.delete(CACHE_KEY)
    except Exception:
        pass
