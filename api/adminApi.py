# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     adminApi
   Author :        jingting
   date：          2026/11/27
   Description :   管理后台 API（Blueprint）

   页面：  GET /admin
   接口：  /admin/api/*   契约见 docs/ADMIN_API.md

   安全：会话登录 + CSRF（写操作）+ IP 白名单 + 登录限流，详见 handler/adminAuth.py
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

import asyncio
import csv
import io
import json
import logging
import os
import re
import threading
import time
from collections import Counter
from datetime import datetime

from flask import Blueprint, Response, jsonify, render_template, request, session

from handler.adminAuth import AdminAuth, AdminError
from db.kvStore import get_store
from handler.configHandler import (
    CONFIG_SCHEMA,
    ConfigError,
    ConfigHandler,
    ConfigValidationError,
)
from handler.proxyHandler import ProxyHandler
from handler.sourceHandler import SourceError, SourceHandler
from helper.control import Control, SchedulerOffline
from helper.sourceChecker import CheckRunning, SourceChecker
from setting import VERSION

logger = logging.getLogger(__name__)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "log")

LOG_TYPES = {
    "scheduler": "scheduler.log",
    "checker": "checker.log",
    "fetcher": "fetcher.log",
    "launcher": "launcher.log",
    "api": "api.log",
}

CHART_RANGES = {
    "1h": 60,
    "6h": 360,
    "24h": 1440,
    "7d": 10080,
    "30d": 43200,
}

PROXY_TYPE_OPTIONS = [
    "http", "httptohttps", "https", "socks4", "socks4tohttps", "socks5", "socks5tohttps",
]

ANONYMOUS_LABELS = {"0": "透明", "1": "匿名", "2": "高匿", "-1": "未知", "非HTTP代理": "未知"}

# 代理列表/概览的进程内缓存（多个 worker 各自缓存，5 秒兜底）
_PROXY_CACHE_TTL = 5.0
_proxy_cache = {"ts": 0.0, "total": 0, "items": [], "types": {}, "anonymous": {}, "regions": []}
_proxy_cache_lock = threading.RLock()

# 同步检测类接口（单源检测/单代理检测）会占用 gunicorn 工作线程，限制每进程并发数
_TEST_SEMAPHORE = threading.BoundedSemaphore(2)


def _acquire_test_slot():
    if not _TEST_SEMAPHORE.acquire(blocking=False):
        raise AdminError("当前检测任务较多，请稍后再试", code="busy", status=429)


def _release_test_slot():
    try:
        _TEST_SEMAPHORE.release()
    except ValueError:
        pass


# ---------------------------------------------------------------------- #
# 响应工具
# ---------------------------------------------------------------------- #
def ok(data=None, message=None, status=200):
    payload = {"ok": True, "data": data if data is not None else {}}
    if message:
        payload["message"] = message
    return jsonify(payload), status


def fail(error, code="error", status=400, details=None, data=None):
    payload = {"ok": False, "error": str(error), "code": code}
    if details:
        payload["details"] = details
    if data is not None:
        payload["data"] = data
    return jsonify(payload), status


def _json_body():
    if not request.data:
        return {}
    try:
        body = request.get_json(silent=True)
    except Exception:
        body = None
    return body if isinstance(body, dict) else {}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _stats():
    """延迟导入统计模块，避免启动期循环依赖。"""
    from helper.stats import Stats
    return Stats()


# ---------------------------------------------------------------------- #
# 鉴权钩子
# ---------------------------------------------------------------------- #
@admin_bp.before_request
def _guard():
    try:
        conf = ConfigHandler()
        if not bool(conf.adminEnabled):
            if request.path.startswith("/admin/api/"):
                return fail("管理后台已关闭", code="admin_disabled", status=404)
            return fail("管理后台已关闭", code="admin_disabled", status=404)
    except Exception:
        pass
    path = request.path.rstrip("/")
    # 管理页面本身公开（前端 SPA 自行展示登录页），数据接口一律鉴权
    if request.method == "GET" and path in ("/admin", ""):
        return None
    public_paths = ("/admin/api/login", "/admin/api/session")
    if path in public_paths:
        return None
    auth = AdminAuth()
    if not auth.session_valid(request):
        return fail("未登录", code="unauthorized", status=401)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if not auth.check_csrf(request):
            return fail("CSRF 校验失败，请刷新页面后重试", code="csrf", status=403)
    return None


@admin_bp.after_request
def _security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.path.startswith("/admin/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@admin_bp.errorhandler(AdminError)
def _handle_admin_error(exc):
    return fail(exc.message, code=exc.code, status=exc.status)


@admin_bp.errorhandler(ConfigValidationError)
def _handle_config_error(exc):
    return fail(exc.message, code="invalid_config", status=400, details=exc.errors)


@admin_bp.errorhandler(ConfigError)
def _handle_config_simple(exc):
    return fail(exc.message, code="invalid_config", status=400, details={exc.key: exc.message} if exc.key else None)


@admin_bp.errorhandler(SourceError)
def _handle_source_error(exc):
    details = {exc.field: exc.message} if getattr(exc, "field", None) else None
    return fail(exc.message, code=getattr(exc, "code", "invalid_source"), status=400, details=details)


@admin_bp.errorhandler(SchedulerOffline)
def _handle_scheduler_offline(exc):
    return fail("调度器未运行，命令无法执行", code="scheduler_offline", status=503)


# ---------------------------------------------------------------------- #
# 页面
# ---------------------------------------------------------------------- #
@admin_bp.route("/", strict_slashes=False)
def index():
    try:
        return render_template("admin.html", version=VERSION)
    except Exception:
        # 前端文件缺失时给出可读提示，避免 500
        return Response(
            "<h1>ProxyPool 管理后台</h1><p>前端模板 templates/admin.html 缺失或渲染失败。</p>",
            mimetype="text/html; charset=utf-8",
            status=500,
        )


# ---------------------------------------------------------------------- #
# 会话
# ---------------------------------------------------------------------- #
@admin_bp.route("/api/session")
def api_session():
    auth = AdminAuth()
    authenticated = auth.session_valid(request)
    data = {
        "authenticated": authenticated,
        "username": auth.current_user() if authenticated else None,
        "csrf": auth.csrf_token() if authenticated else None,
        "version": VERSION,
        "expires_in": int(ConfigHandler().adminSessionHours or 12) * 3600,
    }
    return ok(data)


@admin_bp.route("/api/login", methods=["POST"])
def api_login():
    body = _json_body()
    auth = AdminAuth()
    csrf = auth.login(request, body.get("username"), body.get("password"))
    return jsonify({"ok": True, "data": {"csrf": csrf, "username": auth.current_user()},
                    "message": "登录成功"}), 200


@admin_bp.route("/api/logout", methods=["POST"])
def api_logout():
    AdminAuth().logout()
    return ok(message="已退出登录")


# ---------------------------------------------------------------------- #
# 代理数据缓存
# ---------------------------------------------------------------------- #
def _load_proxies(force=False):
    now = time.time()
    with _proxy_cache_lock:
        if not force and _proxy_cache["items"] and now - _proxy_cache["ts"] < _PROXY_CACHE_TTL:
            return _proxy_cache
    try:
        proxies = ProxyHandler().getAll()
    except Exception as exc:
        logger.warning("读取代理列表失败: %s", exc)
        proxies = []
    items = []
    types = Counter()
    anonymous = Counter()
    regions = Counter()
    for proxy in proxies:
        data = proxy.to_dict
        items.append(data)
        for ptype in data.get("proxy_type") or []:
            types[ptype] += 1
        anonymous[str(data.get("anonymous"))] += 1
        if data.get("region"):
            regions[data["region"]] += 1
    with _proxy_cache_lock:
        _proxy_cache.update({
            "ts": now,
            "items": items,
            "total": len(items),
            "types": dict(types),
            "anonymous": dict(anonymous),
            "regions": [{"name": name, "count": count} for name, count in regions.most_common(10)],
        })
    return _proxy_cache


def _fetched_total():
    try:
        raw = ProxyHandler().getProxyCount()
        if not raw:
            return 0
        data = raw if isinstance(raw, dict) else json.loads(raw)
        return int(data.get("total", 0) or 0)
    except Exception:
        return 0


def _heartbeat(kind):
    try:
        return _stats().hb_get(kind)
    except Exception:
        return None


def _scheduler_online():
    hb = _heartbeat("scheduler")
    return bool(hb and hb.get("age") is not None and hb["age"] <= 60)


def _jobs_from_heartbeat():
    hb = _heartbeat("scheduler") or {}
    info = hb.get("info") or {}
    return info.get("jobs") or []


def _next_run(job_id):
    for job in _jobs_from_heartbeat():
        if job.get("id") == job_id:
            return job.get("next_run") or ""
    return ""


# ---------------------------------------------------------------------- #
# 概览
# ---------------------------------------------------------------------- #
def _compact_task(task):
    """精简任务字段，避免大结果塞满 overview 响应。"""
    task = task if isinstance(task, dict) else {}
    result = task.get("result")
    summary = None
    if isinstance(result, dict):
        keep_keys = ("fetched", "saved", "checked", "alive", "removed", "resolved",
                     "failed", "total", "ok", "fail", "degraded", "duration_ms",
                     "state", "skipped")
        summary = {key: result[key] for key in keep_keys if key in result}
        if not summary:
            summary = {"keys": list(result.keys())[:8]}
    elif isinstance(result, (int, float, str, bool)) or result is None:
        summary = result
    else:
        summary = str(result)[:200]
    return {
        "task_id": task.get("task_id"),
        "command": task.get("command"),
        "state": task.get("state"),
        "created_at": task.get("created_at"),
        "created_epoch": task.get("created_epoch"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
        "error": task.get("error") or "",
        "result": summary,
    }


def _recent_tasks(limit=10):
    try:
        return [_compact_task(task) for task in Control().list_tasks(limit=limit)]
    except Exception:
        return []


@admin_bp.route("/api/overview")
def api_overview():
    cache = _load_proxies()
    total = cache["total"]
    fetched_total = _fetched_total()
    sources_summary = {}
    try:
        sources_summary = SourceHandler().summary()
    except Exception as exc:
        logger.warning("读取抓取源汇总失败: %s", exc)
        sources_summary = {"total": 0, "enabled": 0, "custom": 0, "ok": 0, "degraded": 0,
                           "fail": 0, "unknown": 0, "last_check": ""}

    scheduler_hb = _heartbeat("scheduler") or {}
    server_hb = _heartbeat("server") or {}
    system_info, redis_info, api_totals = {}, {}, {}
    stats_obj = None
    try:
        stats_obj = _stats()
        system_info = stats_obj.system_info()
        redis_info = stats_obj.redis_info()
        api_totals = stats_obj.api_totals()
        last_fetch = stats_obj.latest_fetch_run()
        last_check = stats_obj.latest_check_run()
        source_runs = stats_obj.latest_source_check_run()
    except Exception as exc:
        logger.warning("读取统计数据失败: %s", exc)
        last_fetch, last_check, source_runs = None, None, None
    if not isinstance(last_fetch, dict):
        last_fetch = None
    if not isinstance(last_check, dict):
        last_check = None
    if not isinstance(source_runs, dict):
        source_runs = None

    source_check_status = {}
    try:
        source_check_status = SourceChecker().status()
    except Exception:
        source_check_status = {}

    upstream_status = {}
    try:
        from helper.upstream import check_upstream
        upstream_status = check_upstream()
    except Exception as exc:
        logger.warning("读取上游代理健康状态失败: %s", exc)
        upstream_status = {}

    alive_rate = round(total / fetched_total * 100, 2) if fetched_total else 0.0
    data = {
        "version": VERSION,
        "now": _now(),
        "pool": {
            "total": total,
            "fetched_total": fetched_total,
            "alive_rate": alive_rate,
            "types": cache["types"],
            "anonymous": cache["anonymous"],
            "regions": cache["regions"],
            "updated_at": _now(),
        },
        "sources": sources_summary,
        "scheduler": {
            "online": _scheduler_online(),
            "heartbeat_age": round(scheduler_hb.get("age") or 0, 1) if scheduler_hb else None,
            "pid": (scheduler_hb.get("info") or {}).get("pid"),
            "started_at": (scheduler_hb.get("info") or {}).get("started_at"),
            "jobs": _jobs_from_heartbeat(),
        },
        "server": {
            "online": bool(server_hb and server_hb.get("age") is not None and server_hb["age"] <= 60),
            "heartbeat_age": round(server_hb.get("age") or 0, 1) if server_hb else None,
            "workers": int(ConfigHandler().serverWorkers or 4),
            "uptime_seconds": int((server_hb.get("info") or {}).get("uptime_seconds") or 0),
        },
        "redis": redis_info,
        "system": system_info,
        "api": {
            "requests_total": api_totals.get("requests_total", 0),
            "requests_1h": api_totals.get("requests_1h", 0),
            "errors_total": api_totals.get("errors_total", 0),
            "errors_1h": api_totals.get("errors_1h", 0),
            "top_endpoints": api_totals.get("top_endpoints", []),
        },
        "upstream": upstream_status,
        "tasks": _recent_tasks(limit=10),
        "fetch": {"last_run": last_fetch, "next_run": _next_run("proxy_fetch")},
        "check": {"last_run": last_check, "next_run": _next_run("proxy_check")},
        "source_check": {
            "running": bool(source_check_status.get("running")),
            "last_run": {
                "started_at": (source_runs or {}).get("started_at", ""),
                "finished_at": (source_runs or {}).get("finished_at", ""),
                "total": (source_runs or {}).get("total", 0),
                "ok": (source_runs or {}).get("ok", 0),
                "fail": (source_runs or {}).get("fail", 0),
                "degraded": (source_runs or {}).get("degraded", 0),
                "trigger": (source_runs or {}).get("trigger", ""),
            } if source_runs else None,
        },
    }
    return ok(data)


# ---------------------------------------------------------------------- #
# 图表
# ---------------------------------------------------------------------- #
def _range_minutes():
    value = (request.args.get("range") or "24h").lower()
    return CHART_RANGES.get(value, 1440), value if value in CHART_RANGES else "24h"


def _label_for(epoch_seconds, range_key):
    try:
        moment = datetime.fromtimestamp(float(epoch_seconds))
    except Exception:
        moment = datetime.now()
    if range_key in ("1h", "6h", "24h"):
        return moment.strftime("%H:%M")
    return moment.strftime("%m-%d %H:%M")


def _epoch_of(item):
    """兼容快照/事件中的 epoch 字段。"""
    if isinstance(item.get("epoch"), (int, float)):
        return float(item["epoch"])
    for key in ("ts", "checked_at", "finished_at", "started_at"):
        text = item.get(key)
        if not text:
            continue
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime(text, fmt).timestamp()
            except ValueError:
                continue
    return 0.0


def _downsample(items, max_points=240):
    if len(items) <= max_points:
        return items
    step = len(items) / float(max_points)
    result = []
    index = 0.0
    while int(index) < len(items):
        result.append(items[int(index)])
        index += step
    return result


@admin_bp.route("/api/charts")
def api_charts():
    minutes, range_key = _range_minutes()
    since = time.time() - minutes * 60
    stats_obj = _stats()

    # ---------- 代理池趋势 ----------
    snapshots = []
    try:
        snapshots = stats_obj.pool_snapshots(limit=2000) or []
    except Exception:
        snapshots = []
    snapshots = [item for item in reversed(snapshots) if _epoch_of(item) >= since]
    snapshots = _downsample(snapshots, 240)
    timestamps = [int(_epoch_of(item) * 1000) for item in snapshots]
    labels = [_label_for(item.get("epoch") or _epoch_of(item), range_key) for item in snapshots]
    type_names = ["http", "httptohttps", "https", "socks4", "socks5", "socks5tohttps"]
    series = [{"name": "总数", "data": [int(item.get("total") or 0) for item in snapshots]}]
    for name in type_names:
        values = [int((item.get("types") or {}).get(name, 0)) for item in snapshots]
        if any(values):
            series.append({"name": name, "data": values})
    pool_trend = {"timestamps": timestamps, "labels": labels, "series": series}

    # ---------- 分布 ----------
    latest = None
    try:
        latest = stats_obj.latest_pool_snapshot()
    except Exception:
        latest = None
    pool_cache = _load_proxies()
    type_distribution = [{"name": name, "value": int(count)}
                         for name, count in sorted((pool_cache["types"] or {}).items(),
                                                   key=lambda item: -item[1])]
    anonymous_raw = (latest or {}).get("anonymous") or pool_cache["anonymous"]
    anonymous_distribution = []
    for key, count in sorted(anonymous_raw.items(), key=lambda item: -item[1]):
        anonymous_distribution.append({"name": ANONYMOUS_LABELS.get(str(key), str(key)),
                                       "value": int(count)})
    region_raw = (latest or {}).get("regions") or {}
    if isinstance(region_raw, dict):
        region_top = [{"name": name, "count": int(count)}
                      for name, count in list(region_raw.items())[:10]]
    else:
        region_top = pool_cache["regions"][:10]

    # ---------- 抓取源产出 ----------
    source_yield = []
    sources = []
    try:
        sources = SourceHandler().list_sources()
    except Exception:
        sources = []
    try:
        fetch_runs = stats_obj.fetch_runs(limit=200) or []
    except Exception:
        fetch_runs = []
    fetched_by_source = Counter()
    for run in fetch_runs:
        if _epoch_of(run) < since:
            continue
        for name, count in (run.get("sources") or {}).items():
            fetched_by_source[name] += int(count or 0)
    alive_by_source = Counter()
    for data in pool_cache["items"]:
        for name in str(data.get("source") or "").split("/"):
            if name:
                alive_by_source[name] += 1
    status_map = {record["name"]: record.get("stats", {}) for record in sources}
    # 最近一次全量抓取中每个源的实际抓取条数（用于生命周期图顶部“源抓取全部代理”）
    last_fetched_map = {}
    try:
        latest_fetch = stats_obj.latest_fetch_run() or {}
        for source_name, count in (latest_fetch.get("sources") or {}).items():
            last_fetched_map[source_name] = int(count or 0)
    except Exception:
        last_fetched_map = {}
    for name in set(list(fetched_by_source.keys()) + list(alive_by_source.keys())):
        fetched = int(fetched_by_source.get(name, 0))
        alive = int(alive_by_source.get(name, 0))
        rate = round(alive / fetched * 100, 2) if fetched else 0.0
        source_yield.append({
            "name": name,
            "fetched": fetched,
            "alive": alive,
            "rate": rate,
            "last_fetched": int(last_fetched_map.get(name, 0)),
            "status": (status_map.get(name) or {}).get("status", "unknown"),
        })
    source_yield.sort(key=lambda item: -item["fetched"])

    source_status = [{
        "name": record["name"],
        "label": record.get("label") or record["name"],
        "enabled": bool(record.get("enabled")),
        "status": (record.get("stats") or {}).get("status", "unknown"),
        "duration_ms": (record.get("stats") or {}).get("duration_ms", 0),
        "count": (record.get("stats") or {}).get("count", 0),
        "valid": (record.get("stats") or {}).get("valid", 0),
        "success_rate": (record.get("stats") or {}).get("success_rate", 0),
        "consecutive_failures": (record.get("stats") or {}).get("consecutive_failures", 0),
        "last_check": (record.get("stats") or {}).get("last_check", ""),
    } for record in sources]

    # ---------- 抓取/检测历史 ----------
    def _history(runs, fields):
        runs = [run for run in reversed(runs) if _epoch_of(run) >= since]
        runs = _downsample(runs, 120)
        return {
            "timestamps": [int(_epoch_of(run) * 1000) for run in runs],
            "labels": [_label_for(_epoch_of(run), range_key) for run in runs],
            **{field: [int(run.get(field) or 0) for run in runs] for field in fields},
        }

    fetch_history = _history(fetch_runs, ("fetched", "saved", "duration_ms"))
    try:
        check_runs = stats_obj.check_runs(limit=200) or []
    except Exception:
        check_runs = []
    check_history = _history(check_runs, ("checked", "alive", "removed", "duration_ms"))

    # ---------- API 趋势 ----------
    try:
        api_trend = stats_obj.api_series(minutes=minutes)
    except Exception:
        api_trend = {"timestamps": [], "labels": [], "requests": [], "errors": []}
    api_trend = {
        "timestamps": api_trend.get("timestamps", []),
        "labels": api_trend.get("labels", []),
        "requests": api_trend.get("requests", []),
        "errors": api_trend.get("errors", []),
    }

    # ---------- 抓取源有效数趋势（按检测事件） ----------
    try:
        events = stats_obj.source_check_events(limit=400) or []
    except Exception:
        events = []
    events = [event for event in reversed(events) if _epoch_of(event) >= since]
    events = _downsample(events, 120)
    yield_labels = [_label_for(_epoch_of(event), range_key) for event in events]
    yield_series = {}
    for event in events:
        name = event.get("name") or ""
        if not name:
            continue
        yield_series.setdefault(name, {"name": name, "data": []})
    event_names = sorted(yield_series.keys(),
                         key=lambda name: -sum(1 for event in events if event.get("name") == name))[:6]
    for event in events:
        for name in event_names:
            target = yield_series[name]
            if event.get("name") == name:
                target["data"].append(int(event.get("valid") or 0))
            else:
                target["data"].append(None)
    source_yield_trend = {
        "timestamps": [int(_epoch_of(event) * 1000) for event in events],
        "labels": yield_labels,
        "series": [yield_series[name] for name in event_names],
    }

    data = {
        "range": range_key,
        "generated_at": _now(),
        "pool_trend": pool_trend,
        "type_distribution": type_distribution,
        "anonymous_distribution": anonymous_distribution,
        "region_top": region_top,
        "source_yield": source_yield,
        "source_status": source_status,
        "fetch_history": fetch_history,
        "check_history": check_history,
        "api_trend": api_trend,
        "source_yield_trend": source_yield_trend,
    }
    return ok(data)


# ---------------------------------------------------------------------- #
# 抓取源管理
# ---------------------------------------------------------------------- #
@admin_bp.route("/api/sources")
def api_sources():
    handler = SourceHandler()
    sources = handler.list_sources()
    # 每个源最近一次「全量抓取」时间/条数（来自 stats:fetch 抓取运行历史）
    fetch_map = {}
    try:
        stats_obj = _stats()
        for run in stats_obj.fetch_runs(limit=50):
            if not isinstance(run, dict):
                continue
            finished_at = run.get("finished_at") or run.get("started_at") or ""
            epoch = run.get("epoch") or 0
            for name, count in (run.get("sources") or {}).items():
                if name not in fetch_map:
                    fetch_map[name] = {
                        "last_at": finished_at,
                        "last_count": int(count or 0),
                        "run_epoch": epoch,
                        "trigger": run.get("trigger") or "",
                    }
    except Exception as exc:
        logger.warning("读取抓取运行历史失败: %s", exc)
        fetch_map = {}
    for item in sources:
        item["fetch"] = fetch_map.get(item.get("name"),
                                      {"last_at": "", "last_count": 0, "run_epoch": 0, "trigger": ""})
    data = {
        "total": len(sources),
        "enabled": sum(1 for item in sources if item.get("enabled")),
        "builtin": sum(1 for item in sources if item.get("builtin")),
        "custom": sum(1 for item in sources if not item.get("builtin")),
        "categories": ["国内", "国外", "开源列表", "其他"],
        "sources": sources,
    }
    return ok(data)


@admin_bp.route("/api/sources", methods=["POST"])
def api_source_add():
    body = _json_body()
    record = SourceHandler().add_source(body, updated_by=session.get("user") or "admin")
    return ok({"source": record}, message="抓取源已添加", status=201)


@admin_bp.route("/api/sources/<name>", methods=["PUT"])
def api_source_update(name):
    body = _json_body()
    record = SourceHandler().update_source(name, body, updated_by=session.get("user") or "admin")
    return ok({"source": record}, message="已保存")


@admin_bp.route("/api/sources/<name>", methods=["DELETE"])
def api_source_delete(name):
    SourceHandler().delete_source(name)
    return ok(message="已删除")


@admin_bp.route("/api/sources/<name>/reset", methods=["POST"])
def api_source_reset(name):
    """把内置抓取源恢复为默认种子配置（v3.1 内置源可配置化后提供）。"""
    record = SourceHandler().reset_source(name, updated_by=session.get("user") or "admin")
    return ok({"source": record}, message="已恢复默认配置")


@admin_bp.route("/api/sources/<name>/toggle", methods=["POST"])
def api_source_toggle(name):
    body = _json_body()
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return fail("enabled 必须是布尔值", code="invalid_param", status=400)
    record = SourceHandler().set_enabled(name, enabled)
    return ok({"source": record}, message="已启用" if enabled else "已禁用")


@admin_bp.route("/api/sources/<name>/test", methods=["POST"])
def api_source_test(name):
    _acquire_test_slot()
    try:
        result = SourceChecker().check_source(name, trigger="manual")
    finally:
        _release_test_slot()
    return ok(result)


@admin_bp.route("/api/sources/<name>/fetch", methods=["POST"])
def api_source_fetch(name):
    """按源立即抓取：只抓取指定源并校验入池（v3.2.2）。"""
    record = SourceHandler().get_source(name)
    if not record:
        return fail("抓取源不存在: %s" % name, code="not_found", status=404)
    if not record.get("enabled"):
        return fail("抓取源已禁用，请先启用", code="source_disabled", status=400)
    try:
        task = Control().enqueue("fetch", params={"source": name},
                                 requested_by=session.get("user") or "admin")
    except SchedulerOffline:
        return fail("调度器未运行，命令无法执行", code="scheduler_offline", status=503)
    message = "已下发抓取任务：%s" % (record.get("label") or name)
    if task.get("dedup"):
        message = "该源已有抓取任务在执行中，已直接复用该任务"
    return ok({"task_id": task.get("task_id"), "command": "fetch",
               "state": task.get("state"), "source": name, "dedup": bool(task.get("dedup"))},
              message=message)


@admin_bp.route("/api/sources/check", methods=["POST"])
def api_source_check():
    body = _json_body()
    names = body.get("names")
    if names is not None and not isinstance(names, list):
        return fail("names 必须是数组", code="invalid_param", status=400)
    try:
        task = SourceChecker().start_async(names=names or None, trigger="manual")
    except CheckRunning as exc:
        return fail("已有抓取源检测任务正在运行", code="check_running", status=409,
                    data={"task_id": exc.task_id})
    return ok(task, message="已开始检测 %s 个抓取源" % task.get("total", 0))


@admin_bp.route("/api/sources/check/status")
def api_source_check_status():
    return ok(SourceChecker().status())


@admin_bp.route("/api/sources/history")
def api_source_history():
    name = request.args.get("name") or None
    try:
        limit = int(request.args.get("limit", 100))
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, 1000))
    try:
        events = _stats().source_check_events(name=name, limit=limit)
    except Exception:
        events = []
    return ok({"events": events or []})


# ---------------------------------------------------------------------- #
# 配置
# ---------------------------------------------------------------------- #
@admin_bp.route("/api/proxy-server")
def api_proxy_server():
    """代理网关状态与配置（运行在调度器进程，状态经 Redis 共享）。"""
    status = {}
    try:
        from helper.proxy_server import STATUS_KEY
        store = get_store()
        if store.available:
            raw = store.get(STATUS_KEY)
            if raw:
                status = json.loads(raw)
    except Exception as exc:
        logger.warning("读取代理网关状态失败: %s", exc)
    conf = ConfigHandler()
    config = {}
    for key in ("PROXY_SERVER_ENABLED", "PROXY_SERVER_HTTP_PORT", "PROXY_SERVER_SOCKS5_PORT",
                 "PROXY_SERVER_STRATEGY",
                 "PROXY_SERVER_REFRESH_SECONDS", "PROXY_SERVER_MAX_CANDIDATES",
                 "PROXY_SERVER_TEST_URLS", "PROXY_SERVER_SEARCH_TEST_URLS",
                 "PROXY_SERVER_COUNTRIES", "PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL"):
        try:
            config[key] = conf.get(key)
        except Exception:
            config[key] = None
    data = {
        "status": status,
        "config": config,
        "port_ranges": {"http": [8890, 8899], "socks5": [10890, 10899]},
        "strategies": ["least_latency", "round_robin", "random"],
        "updated_at": _now(),
    }
    return ok(data)


@admin_bp.route("/api/proxy-server", methods=["PUT"])
def api_proxy_server_save():
    body = _json_body()
    mapping = {
        "enabled": "PROXY_SERVER_ENABLED",
        "http_port": "PROXY_SERVER_HTTP_PORT",
        "socks5_port": "PROXY_SERVER_SOCKS5_PORT",
        "strategy": "PROXY_SERVER_STRATEGY",
        "refresh_seconds": "PROXY_SERVER_REFRESH_SECONDS",
        "max_candidates": "PROXY_SERVER_MAX_CANDIDATES",
        "test_urls": "PROXY_SERVER_TEST_URLS",
        "search_test_urls": "PROXY_SERVER_SEARCH_TEST_URLS",
        "countries": "PROXY_SERVER_COUNTRIES",
        "socks5_telegram_test_url": "PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL",
    }
    values = {}
    for field, key in mapping.items():
        if field in body:
            values[key] = body[field]
    if not values:
        return fail("没有可保存的字段", code="invalid_config", status=400)
    try:
        updated, restart = ConfigHandler().set_many(values, updated_by=session.get("user") or "admin")
    except ConfigValidationError as exc:
        return fail(str(exc), code="invalid_config", status=400, details=exc.errors)
    except ConfigError as exc:
        return fail(str(exc), code="invalid_config", status=400,
                    details={exc.key: str(exc)} if exc.key else None)
    try:
        from helper.proxy_server import manager as proxy_server_manager
        proxy_server_manager.request_refresh()
    except Exception:
        pass
    return ok({"updated": updated, "restart_required": restart, "effective_at": _now()},
              message="代理服务器配置已保存，调度器将在 1~2 秒内生效")


@admin_bp.route("/api/proxy-server/refresh", methods=["POST"])
def api_proxy_server_refresh():
    try:
        from helper.proxy_server import manager as proxy_server_manager
        proxy_server_manager.request_refresh()
    except Exception as exc:
        logger.warning("触发代理网关刷新失败: %s", exc)
        return fail("触发刷新失败: %s" % exc, code="error", status=500)
    return ok(message="已触发上游代理测速刷新，约 10~30 秒后更新")


@admin_bp.route("/api/config")
def api_config():
    return ok(ConfigHandler().describe())


@admin_bp.route("/api/config", methods=["PUT"])
def api_config_save():
    body = _json_body()
    values = body.get("values")
    if not isinstance(values, dict) or not values:
        return fail("values 不能为空", code="invalid_config", status=400)
    updated, restart = ConfigHandler().set_many(values, updated_by=session.get("user") or "admin")
    message = "配置已保存并生效"
    if restart:
        message = "配置已保存，其中 %s 需要重启后生效" % "/".join(restart)
    return ok({"updated": updated, "restart_required": restart, "effective_at": _now()},
              message=message)


@admin_bp.route("/api/config/reset", methods=["POST"])
def api_config_reset():
    body = _json_body()
    keys = body.get("keys") or []
    if keys and not isinstance(keys, list):
        return fail("keys 必须是数组", code="invalid_config", status=400)
    reset = ConfigHandler().reset(keys or None, updated_by=session.get("user") or "admin")
    return ok({"reset": reset}, message="已恢复默认值")


# ---------------------------------------------------------------------- #
# 代理浏览
# ---------------------------------------------------------------------- #
def _filtered_proxies():
    proxy_type = (request.args.get("type") or "").strip().lower()
    region = (request.args.get("region") or "").strip().lower()
    anonymous = (request.args.get("anonymous") or "").strip()
    keyword = (request.args.get("q") or "").strip().lower()
    items = list(_load_proxies()["items"])
    if proxy_type:
        items = [item for item in items if proxy_type in (item.get("proxy_type") or [])]
    if region:
        items = [item for item in items if region in str(item.get("region") or "").lower()]
    if anonymous not in ("", "-1"):
        try:
            target = int(anonymous)
            items = [item for item in items if item.get("anonymous") == target]
        except (TypeError, ValueError):
            pass
    if keyword:
        items = [item for item in items if keyword in str(item.get("proxy") or "").lower()
                 or keyword in str(item.get("source") or "").lower()
                 or keyword in str(item.get("region") or "").lower()]
    return items


@admin_bp.route("/api/proxies")
def api_proxies():
    items = _filtered_proxies()
    sort_field = request.args.get("sort") or "last_time"
    order = (request.args.get("order") or "desc").lower()
    if sort_field in ("proxy", "last_time", "fail_count", "check_count", "region", "source"):
        reverse = order != "asc"

        def sort_key(item):
            value = item.get(sort_field)
            if isinstance(value, (int, float)):
                return (0, value)
            return (1, str(value or ""))

        items.sort(key=sort_key, reverse=reverse)
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(request.args.get("page_size", 20))
    except (TypeError, ValueError):
        page_size = 20
    page_size = max(1, min(page_size, 200))
    total = len(items)
    pages = max(1, (total + page_size - 1) // page_size)
    start = (page - 1) * page_size
    return ok({
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "items": items[start:start + page_size],
    })


@admin_bp.route("/api/proxies/<path:proxy>", methods=["DELETE"])
def api_proxy_delete(proxy):
    from helper.proxy import Proxy
    try:
        deleted = ProxyHandler().delete(Proxy(proxy))
    except Exception as exc:
        return fail("删除失败: %s" % exc, code="delete_failed", status=500)
    with _proxy_cache_lock:
        _proxy_cache["items"] = []
        _proxy_cache["ts"] = 0
    return ok({"deleted": int(deleted or 0)}, message="已删除")


@admin_bp.route("/api/proxies/clear", methods=["POST"])
def api_proxies_clear():
    body = _json_body()
    if body.get("confirm") != "CLEAR":
        return fail("请输入 CLEAR 确认清空操作", code="confirm_required", status=400)
    try:
        status = ProxyHandler().cleardb()
    except Exception as exc:
        return fail("清空失败: %s" % exc, code="clear_failed", status=500)
    with _proxy_cache_lock:
        _proxy_cache["items"] = []
        _proxy_cache["ts"] = 0
    logger.warning("管理后台清空代理池 by=%s", session.get("user"))
    return ok({"result": status}, message="代理池已清空")


@admin_bp.route("/api/proxies/export")
def api_proxies_export():
    fmt = (request.args.get("format") or "csv").lower()
    items = _filtered_proxies()
    if fmt == "txt":
        body = "\n".join(str(item.get("proxy") or "") for item in items)
        return Response(body, content_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=proxies.txt"})
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["proxy", "proxy_type", "region", "anonymous", "source",
                     "fail_count", "check_count", "last_status", "last_time"])
    for item in items:
        writer.writerow([
            item.get("proxy", ""),
            "|".join(item.get("proxy_type") or []),
            item.get("region", ""),
            item.get("anonymous", ""),
            item.get("source", ""),
            item.get("fail_count", 0),
            item.get("check_count", 0),
            item.get("last_status", ""),
            item.get("last_time", ""),
        ])
    return Response("\ufeff" + buffer.getvalue(), content_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=proxies.csv"})


@admin_bp.route("/api/proxies/test", methods=["POST"])
def api_proxy_test():
    from helper.check import DoValidator
    from helper.proxy import Proxy
    body = _json_body()
    proxy = str(body.get("proxy") or "").strip()
    if not proxy or ":" not in proxy:
        return fail("代理格式应为 ip:port", code="invalid_param", status=400)
    _acquire_test_slot()
    started = time.time()
    try:
        result = asyncio.run(asyncio.wait_for(_validate_proxy(DoValidator, Proxy, proxy), timeout=90))
    except asyncio.TimeoutError:
        return ok({"proxy": proxy, "valid": False, "proxy_type": [], "anonymous": None,
                   "region": "", "latency_ms": int((time.time() - started) * 1000),
                   "error": "检测超时"})
    except Exception as exc:
        return ok({"proxy": proxy, "valid": False, "proxy_type": [], "anonymous": None,
                   "region": "", "latency_ms": int((time.time() - started) * 1000),
                   "error": str(exc)})
    finally:
        _release_test_slot()
    return ok(result)


async def _validate_proxy(DoValidator, Proxy, proxy):
    from helper.check import _close_shared_sessions
    try:
        instance = await DoValidator.validator(Proxy(proxy), "raw")
        region = instance.region or ""
        if instance.last_status and not region:
            try:
                from helper.region import resolve_single
                region = await asyncio.to_thread(resolve_single, proxy.split(":")[0])
                if region:
                    instance.region = region
            except Exception:
                region = ""
        return {
            "proxy": instance.proxy,
            "valid": bool(instance.last_status),
            "proxy_type": instance.proxy_type if isinstance(instance.proxy_type, list) else [],
            "anonymous": instance.anonymous if instance.anonymous in (0, 1, 2) else -1,
            "region": region,
            "latency_ms": None,
            "error": "",
        }
    finally:
        # 手动检测绕过 Checker，需要主动关闭共享 aiohttp 会话，避免连接泄漏
        try:
            await _close_shared_sessions()
        except Exception:
            pass


# ---------------------------------------------------------------------- #
# 手动任务
# ---------------------------------------------------------------------- #
@admin_bp.route("/api/actions/<command>", methods=["POST"])
def api_action(command):
    command = (command or "").lower()
    action_commands = {
        "fetch": "fetch",
        "check": "check",
        "source-check": "source_check",
        "region-backfill": "region_backfill",
        "anonymity-backfill": "anonymity_backfill",
    }
    if command not in action_commands:
        return fail("未知操作: %s" % command, code="invalid_command", status=400)
    if command == "source-check":
        try:
            task = SourceChecker().start_async(trigger="manual")
        except CheckRunning as exc:
            return fail("已有抓取源检测任务正在运行", code="check_running", status=409,
                        data={"task_id": exc.task_id})
        return ok({"task_id": task.get("task_id"), "command": command, "state": "running"},
                  message="已开始检测 %s 个抓取源" % task.get("total", 0))
    control_command = action_commands[command]
    try:
        task = Control().enqueue(control_command, requested_by=session.get("user") or "admin")
    except SchedulerOffline:
        return fail("调度器未运行，命令无法执行", code="scheduler_offline", status=503)
    command_labels = {"fetch": "抓取", "check": "检测", "source_check": "源检测",
                      "region_backfill": "地区回填", "anonymity_backfill": "匿名回填"}
    message = "命令已下发，等待调度器执行"
    if task.get("dedup"):
        message = "已有相同的%s任务在执行中，已直接复用该任务" % command_labels.get(control_command, "任务")
    return ok({"task_id": task["task_id"], "command": command, "state": task["state"],
               "dedup": bool(task.get("dedup"))}, message=message)


@admin_bp.route("/api/actions/tasks")
def api_action_tasks():
    try:
        limit = int(request.args.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    return ok({"tasks": _recent_tasks(limit=limit)})


@admin_bp.route("/api/actions/status")
def api_action_status():
    task_id = request.args.get("task_id") or ""
    task = Control().status(task_id)
    if not task:
        return fail("任务不存在或已过期", code="task_not_found", status=404)
    return ok({
        "task_id": task.get("task_id"),
        "command": task.get("command"),
        "state": task.get("state"),
        "created_at": task.get("created_at"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
        "result": task.get("result"),
        "error": task.get("error") or "",
    })


# ---------------------------------------------------------------------- #
# 日志
# ---------------------------------------------------------------------- #
def _tail_file(path, lines, keyword=None):
    """读取文件末尾若干行，可按关键字过滤。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return [], False
    if size == 0:
        return [], False
    read_size = min(size, 2 * 1024 * 1024)
    with open(path, "rb") as file_obj:
        file_obj.seek(-read_size, os.SEEK_END)
        data = file_obj.read().decode("utf-8", "replace")
    text_lines = data.splitlines()
    truncated = read_size < size
    if keyword:
        keyword_lower = keyword.lower()
        text_lines = [line for line in text_lines if keyword_lower in line.lower()]
    return text_lines[-lines:], truncated


@admin_bp.route("/api/logs")
def api_logs():
    log_type = (request.args.get("type") or "scheduler").lower()
    if log_type not in LOG_TYPES:
        return fail("不支持的日志类型: %s" % log_type, code="invalid_param", status=400)
    try:
        lines = int(request.args.get("lines", 200))
    except (TypeError, ValueError):
        lines = 200
    lines = max(1, min(lines, 2000))
    keyword = request.args.get("keyword") or None
    files = []
    try:
        for name in sorted(os.listdir(LOG_DIR)):
            if not name.endswith(".log"):
                continue
            path = os.path.join(LOG_DIR, name)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            files.append({
                "name": name,
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "type": next((key for key, value in LOG_TYPES.items() if value == name), ""),
            })
    except Exception as exc:
        logger.debug("读取日志目录失败: %s", exc)
    filename = LOG_TYPES.get(log_type, "scheduler.log")
    path = os.path.join(LOG_DIR, filename)
    content, truncated = _tail_file(path, lines, keyword)
    if not content and not os.path.exists(path):
        content = ["[日志文件不存在] %s" % path,
                   "提示：INPUT_LOG_FILE 为 False 或当前运行在 Windows 时不会写入文件日志。"]
    return ok({"files": files, "selected": filename, "lines": lines,
               "content": content, "truncated": truncated})


# ---------------------------------------------------------------------- #
# 健康
# ---------------------------------------------------------------------- #
@admin_bp.route("/api/health")
def api_health():
    try:
        health = _stats().health()
    except Exception as exc:
        health = {"status": "degraded", "redis": {"ok": False, "error": str(exc)},
                  "scheduler": {"online": False, "heartbeat_age": None}}
    hb = _heartbeat("server") or {}
    health["version"] = VERSION
    health["uptime_seconds"] = int((hb.get("info") or {}).get("uptime_seconds") or 0)
    return ok(health)
