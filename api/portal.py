# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     portal
   Description :   根路径 API 门户（v3.1）

   目标：
     - 浏览器访问 http://host:5010/ 展示可视化 API 文档（接口卡片、参数说明、
       在线试调、实时状态），API 客户端访问仍返回 JSON（内容协商）；
     - 公共接口可配置：每个接口有独立开关（API_*_ENABLED），门户元数据可由
       API_PORTAL_CUSTOM 覆盖（标题/说明/参数/是否展示）；
     - 门户内容全部来自后端，前端零硬编码。
-------------------------------------------------
   Change Activity:
                   2026/11/27: v3.1 新增
-------------------------------------------------
"""

import json
import logging
import threading
import time
from datetime import datetime

from handler.configHandler import ConfigHandler
from setting import VERSION

logger = logging.getLogger(__name__)

# 公共接口定义（key 与配置项 API_<KEY>_ENABLED 对应）
API_ENDPOINTS = [
    {
        "key": "GET", "path": "/get", "method": "GET",
        "label": "随机获取代理",
        "description": "随机返回一个可用代理（JSON），可按类型/地区/匿名级别过滤。",
        "params": [
            {"name": "type", "description": "代理类型（可多选，逗号分隔）",
             "example": "http,socks5"},
            {"name": "region", "description": "地区关键字，如 香港", "example": "香港"},
            {"name": "anonymous", "description": "匿名级别 0/1/2", "example": "2"},
        ],
        "sample": "/get/?type=http",
    },
    {
        "key": "GETTXT", "path": "/gettxt", "method": "GET",
        "label": "随机获取代理（文本）",
        "description": "同 /get，返回纯文本 ip:port，便于直接写入配置。",
        "params": [{"name": "type", "description": "代理类型", "example": "http"},
                   {"name": "region", "description": "地区关键字", "example": ""},
                   {"name": "anonymous", "description": "匿名级别 0/1/2", "example": ""}],
        "sample": "/gettxt/?type=http",
    },
    {
        "key": "POP", "path": "/pop", "method": "GET",
        "label": "取出并删除代理",
        "description": "随机返回一个代理并从池中删除（适合用完即弃场景）。",
        "params": [{"name": "type", "description": "代理类型", "example": "socks5"},
                   {"name": "region", "description": "地区关键字", "example": ""},
                   {"name": "anonymous", "description": "匿名级别 0/1/2", "example": ""}],
        "sample": "/pop/",
    },
    {
        "key": "POPTXT", "path": "/poptxt", "method": "GET",
        "label": "取出并删除（文本）",
        "description": "同 /pop，返回纯文本 ip:port。",
        "params": [{"name": "type", "description": "代理类型", "example": ""},
                   {"name": "region", "description": "地区关键字", "example": ""},
                   {"name": "anonymous", "description": "匿名级别 0/1/2", "example": ""}],
        "sample": "/poptxt/",
    },
    {
        "key": "ALL", "path": "/all", "method": "GET",
        "label": "获取全部代理",
        "description": "返回代理池全部代理（JSON 数组），支持过滤。",
        "params": [{"name": "type", "description": "代理类型（可多选）", "example": "http"},
                   {"name": "region", "description": "地区关键字", "example": ""},
                   {"name": "anonymous", "description": "匿名级别", "example": ""}],
        "sample": "/all/?type=http",
    },
    {
        "key": "ALLTXT", "path": "/alltxt", "method": "GET",
        "label": "获取全部代理（文本）",
        "description": "返回全部代理，每行一个 ip:port，可直接下载使用。",
        "params": [{"name": "type", "description": "代理类型（可多选）", "example": ""},
                   {"name": "region", "description": "地区关键字", "example": ""},
                   {"name": "anonymous", "description": "匿名级别", "example": ""}],
        "sample": "/alltxt/?type=http",
    },
    {
        "key": "COUNT", "path": "/count", "method": "GET",
        "label": "代理数量统计",
        "description": "返回代理总数、按类型/来源的数量与存活率。",
        "params": [],
        "sample": "/count/",
    },
    {
        "key": "STATS_ENDPOINT", "path": "/stats", "method": "GET",
        "label": "统计摘要",
        "description": "返回类型/匿名/地区 Top10/来源健康度等统计摘要。",
        "params": [],
        "sample": "/stats/",
    },
    {
        "key": "DELETE", "path": "/delete", "method": "GET",
        "label": "删除代理",
        "description": "删除指定代理（可通过 PUBLIC_WRITE_ENABLED 关闭写接口）。",
        "params": [{"name": "proxy", "description": "代理地址 ip:port", "example": "1.2.3.4:8080"}],
        "sample": "/delete/?proxy=1.2.3.4:8080",
    },
    {
        "key": "CLEARDB", "path": "/cleardb", "method": "GET",
        "label": "清空代理池",
        "description": "清空代理池全部数据（高风险，可通过 PUBLIC_WRITE_ENABLED 关闭）。",
        "params": [],
        "sample": "/cleardb/",
    },
    {
        "key": "REFRESH", "path": "/refresh", "method": "GET",
        "label": "刷新占位接口",
        "description": "兼容旧版接口，返回 success；抓取由调度器定时执行。",
        "params": [],
        "sample": "/refresh/",
    },
    {
        "key": "VERSION", "path": "/version", "method": "GET",
        "label": "版本信息",
        "description": "返回服务版本、启动时间与运行时长。",
        "params": [],
        "sample": "/version/",
    },
    {
        "key": "METRICS", "path": "/metrics", "method": "GET",
        "label": "Prometheus 指标",
        "description": "Prometheus 文本格式指标，供监控系统采集。",
        "params": [],
        "sample": "/metrics",
    },
    {
        "key": "HEALTH", "path": "/health", "method": "GET",
        "label": "健康检查",
        "description": "返回 Redis/代理池/调度器健康状态，异常时 HTTP 503。",
        "params": [],
        "sample": "/health",
    },
]


def _config_value(conf, key, default=None):
    try:
        value = conf.get(key)
    except Exception:
        return default
    return default if value is None else value


def endpoint_config_key(endpoint):
    return "API_%s_ENABLED" % endpoint["key"]


def endpoint_enabled(conf, endpoint):
    return bool(_config_value(conf, endpoint_config_key(endpoint), True))


def resolve_custom(conf):
    """读取 API_PORTAL_CUSTOM（允许 JSON 字符串/对象）。"""
    custom = _config_value(conf, "API_PORTAL_CUSTOM", {}) or {}
    if isinstance(custom, str):
        try:
            custom = json.loads(custom)
        except (TypeError, ValueError):
            custom = {}
    return custom if isinstance(custom, dict) else {}


def merge_endpoints(conf):
    """返回合并自定义覆盖后的接口元数据列表。"""
    custom = resolve_custom(conf)
    merged = []
    for endpoint in API_ENDPOINTS:
        item = dict(endpoint)
        item["params"] = [dict(param) for param in endpoint.get("params") or []]
        override = None
        for key in (endpoint["path"], endpoint["path"] + "/", endpoint["key"]):
            if isinstance(custom.get(key), dict):
                override = custom[key]
                break
        if override:
            for field in ("label", "description", "path", "method", "sample"):
                if override.get(field):
                    item[field] = override[field]
            if isinstance(override.get("params"), list):
                item["params"] = [param for param in override["params"] if isinstance(param, dict)]
            if "enabled" in override:
                item["custom_enabled"] = bool(override["enabled"])
        item["config_key"] = endpoint_config_key(endpoint)
        item["enabled"] = endpoint_enabled(conf, endpoint)
        if item.get("custom_enabled") is False:
            item["visible"] = False
        else:
            item["visible"] = True
        merged.append(item)
    return merged


_STATUS_CACHE = {"ts": 0.0, "data": None}
_STATUS_LOCK = threading.Lock()


def _live_status():
    """门户首屏实时状态（失败不抛异常，5 秒进程内缓存）。"""
    now = time.time()
    with _STATUS_LOCK:
        cached = _STATUS_CACHE["data"]
        if cached is not None and now - _STATUS_CACHE["ts"] < 5:
            return cached
    status = {
        "pool_size": 0,
        "types": {},
        "anonymous": {},
        "scheduler_online": False,
        "redis_ok": False,
        "sources_ok": 0,
        "sources_total": 0,
        "fetched_total": 0,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        from handler.proxyHandler import ProxyHandler
        from collections import Counter
        handler = ProxyHandler()
        proxies = handler.getAll()
        status["pool_size"] = len(proxies)
        type_counter = Counter()
        anon_counter = Counter()
        for proxy in proxies:
            for ptype in getattr(proxy, "proxy_type", []) or []:
                type_counter[ptype] += 1
            anon_counter[str(getattr(proxy, "anonymous", -1))] += 1
        status["types"] = dict(type_counter)
        status["anonymous"] = dict(anon_counter)
        raw = handler.getProxyCount()
        if raw:
            data = raw if isinstance(raw, dict) else json.loads(raw)
            status["fetched_total"] = int(data.get("total", 0) or 0)
    except Exception as exc:
        logger.debug("读取代理池状态失败: %s", exc)
    try:
        from helper.stats import Stats
        stats = Stats()
        age = stats.hb_age("scheduler")
        status["scheduler_online"] = age is not None and age <= 60
        redis_info = stats.redis_info()
        status["redis_ok"] = bool(redis_info.get("ok"))
    except Exception:
        pass
    try:
        from handler.sourceHandler import SourceHandler
        summary = SourceHandler().summary()
        status["sources_ok"] = summary.get("ok", 0)
        status["sources_total"] = summary.get("total", 0)
    except Exception:
        pass
    with _STATUS_LOCK:
        _STATUS_CACHE["data"] = status
        _STATUS_CACHE["ts"] = time.time()
    return status


def portal_payload(conf=None):
    """门户页面与 /api/portal 共用的数据结构。"""
    conf = conf or ConfigHandler()
    endpoints = merge_endpoints(conf)
    return {
        "version": VERSION,
        "title": str(_config_value(conf, "API_PORTAL_TITLE", "ProxyPool 代理池 API")),
        "description": str(_config_value(conf, "API_PORTAL_DESCRIPTION", "")),
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status": _live_status(),
        "endpoints": [item for item in endpoints if item.get("visible")],
        "links": {
            "admin": "/admin",
            "health": "/health",
            "metrics": "/metrics",
            "github": "https://github.com/jin-ting2520/proxy-pool-platform",
        },
        "endpoint_groups": [
            {"title": "代理获取", "keys": ["GET", "GETTXT", "POP", "POPTXT"]},
            {"title": "代理列表", "keys": ["ALL", "ALLTXT", "COUNT", "STATS_ENDPOINT"]},
            {"title": "代理维护", "keys": ["DELETE", "CLEARDB", "REFRESH"]},
            {"title": "服务监控", "keys": ["VERSION", "METRICS", "HEALTH"]},
        ],
    }


def legacy_api_list(payload):
    """兼容旧版 GET / 返回的 JSON 结构（url/params/desc）。"""
    result = [{"作者github": "https://github.com/jin-ting2520/proxy-pool-platform"}]
    for endpoint in payload.get("endpoints", []):
        result.append({
            "url": endpoint["path"],
            "params": ", ".join("%s: %s" % (param.get("name"), param.get("description"))
                                for param in endpoint.get("params") or []),
            "desc": endpoint.get("label") or endpoint.get("description"),
            "method": endpoint.get("method", "GET"),
            "enabled": endpoint.get("enabled", True),
        })
    return result


def wants_html(request):
    """根据 Accept 判断是否是浏览器访问（内容协商）。"""
    accept = (request.headers.get("Accept") or "").lower()
    if not accept:
        return False
    if "text/html" in accept:
        return True
    return False


def portal_enabled(conf=None):
    conf = conf or ConfigHandler()
    return bool(_config_value(conf, "API_PORTAL_ENABLED", True))
