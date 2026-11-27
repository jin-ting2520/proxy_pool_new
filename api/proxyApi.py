# -*- coding: utf-8 -*-
# !/usr/bin/env python
"""
-------------------------------------------------
   File Name：     ProxyApi.py
   Author :        jingting
   date：          2026/11/27
   Description :   WebApi（公共代理接口 + 管理后台 + 健康检查/指标）

   公共接口保持旧版行为完全兼容；新增：
     - /health     健康检查（含 Redis / 调度器状态）
     - /metrics    Prometheus 指标
     - /stats/     代理池统计摘要
     - /admin      管理后台（见 api/adminApi.py）
     - 公共 API 请求量统计（供管理后台图表）
-------------------------------------------------
   Change Activity:
                   2016/12/04: WebApi
                   2019/08/14: 集成Gunicorn启动方式
                   2020/06/23: 新增pop接口
                   2022/07/21: 更新count接口
                   2025/05/14: 更新所有接口，支持socks4/5
                   2025/05/15: 更新所有查询接口type参数
                   2026/11/27: v3.0.0 管理后台、健康检查、指标、统计、启动参数优化
-------------------------------------------------
"""
__author__ = 'jingting'

import json
import os
import platform
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta

from flask import Flask, jsonify, render_template, request
from werkzeug.wrappers import Response

from api import portal
from api.adminApi import admin_bp
from handler.adminAuth import AdminAuth
from handler.configHandler import ConfigHandler
from handler.proxyHandler import ProxyHandler
from helper.proxy import Proxy
from setting import VERSION
from util.six import iteritems

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

app = Flask(
    __name__,
    static_folder=os.path.join(BASE_DIR, "static"),
    template_folder=os.path.join(BASE_DIR, "templates"),
)

conf = ConfigHandler()
proxy_handler = ProxyHandler()

# ---------------------------------------------------------------------- #
# 应用基础配置
# ---------------------------------------------------------------------- #
try:
    app.json.ensure_ascii = False  # Flask >= 2.3
except Exception:  # pragma: no cover
    app.config["JSON_AS_ASCII"] = False

_auth = AdminAuth()
try:
    _auth.ensure_initial_password()
except Exception:  # noqa: BLE001 - 初始化失败不阻塞服务
    pass
app.secret_key = _auth.secret_key
app.permanent_session_lifetime = timedelta(hours=int(conf.adminSessionHours or 12))
app.config.update({
    "SESSION_COOKIE_HTTPONLY": True,
    "SESSION_COOKIE_SAMESITE": "Lax",
    "SESSION_COOKIE_NAME": "proxy_pool_admin",
    "MAX_CONTENT_LENGTH": 4 * 1024 * 1024,
    "JSON_SORT_KEYS": False,
})

APPLICATION_STARTED_AT = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
APPLICATION_STARTED_EPOCH = time.time()
_heartbeat_state = {"last": 0.0, "thread": None}
_heartbeat_lock = threading.Lock()


class JsonResponse(Response):
    # 继承自 werkzeug Response 时默认 mimetype 是 text/plain，
    # 这里显式指定为 text/html，保证 render_template 返回的页面按 HTML 渲染；
    # 字典/列表响应仍会经 force_type 转成 jsonify（application/json）。
    default_mimetype = "text/html"

    @classmethod
    def force_type(cls, response, environ=None):
        if isinstance(response, (dict, list)):
            response = jsonify(response)
        return super(JsonResponse, cls).force_type(response, environ)


app.response_class = JsonResponse
app.register_blueprint(admin_bp)

# 公共 API 请求统计缓存
_count_cache = {"ts": 0.0, "data": None}
_count_cache_lock = threading.Lock()

# 公共接口元数据（由 api/portal.py 统一维护；旧版 JSON 结构按需生成）
api_list = []


# ---------------------------------------------------------------------- #
# 公共接口开关
# ---------------------------------------------------------------------- #
def _api_guard(config_key, path):
    """接口关闭时返回统一 403 响应（可在管理后台「API 门户与接口开关」中配置）。"""
    try:
        enabled = bool(conf.get(config_key))
    except Exception:
        enabled = True
    if enabled:
        return None
    return {"code": "api_disabled", "error": "接口 %s 已关闭，可在管理后台实时配置中开启" % path}, 403


def _portal_page():
    """渲染 API 门户页面（模板缺失时优雅降级）。"""
    payload = portal.portal_payload(conf)
    try:
        return render_template("api_portal.html",
                               portal_json=json.dumps(payload, ensure_ascii=False),
                               version=VERSION)
    except Exception as exc:  # 模板缺失/语法错误时返回可读提示，不影响 API
        logging.getLogger(__name__).warning("API 门户模板渲染失败: %s", exc)
        return render_template("api_portal.html", portal_json=json.dumps(payload, ensure_ascii=False),
                               version=VERSION) if False else Response(
            "<!doctype html><meta charset='utf-8'><title>ProxyPool API</title>"
            "<body style='font-family:sans-serif;background:#0f172a;color:#e2e8f0;padding:40px'>"
            "<h1>ProxyPool API</h1><p>API 门户模板缺失，请使用 <a style='color:#38bdf8' "
            "href='/api/portal'>/api/portal</a> 获取接口元数据（JSON）。</p></body>",
            content_type="text/html; charset=utf-8")


# ---------------------------------------------------------------------- #
# 请求统计 / 服务心跳
# ---------------------------------------------------------------------- #
def _should_track(path):
    if not bool(conf.apiStatsEnabled):
        return False
    if path.startswith(("/static/", "/admin", "/metrics", "/favicon")):
        return False
    return True


@app.before_request
def _before_request():
    request._pp_start = time.time()
    _ensure_server_heartbeat()


@app.after_request
def _after_request(response):
    try:
        if _should_track(request.path):
            started = getattr(request, "_pp_start", None)
            latency = (time.time() - started) * 1000 if started else 0
            from helper.stats import Stats
            Stats().incr_api(request.path, response.status_code, latency)
    except Exception:
        pass
    return response


@app.teardown_request
def _teardown(_exc):
    try:
        from helper.stats import Stats
        Stats().flush_api()
    except Exception:
        pass


def _server_heartbeat_info():
    return {
        "pid": os.getpid(),
        "started_at": APPLICATION_STARTED_AT,
        "uptime_seconds": int(time.time() - APPLICATION_STARTED_EPOCH),
        "version": VERSION,
        "workers": int(conf.serverWorkers or 4),
    }


def _write_server_heartbeat():
    try:
        from helper.stats import Stats
        Stats().hb_set("server", _server_heartbeat_info())
    except Exception:
        pass


def _heartbeat_loop():
    while True:
        try:
            _write_server_heartbeat()
        except Exception:
            pass
        try:
            interval = max(2, int(conf.heartbeatInterval or 10))
        except Exception:
            interval = 10
        time.sleep(interval)


def _ensure_server_heartbeat(force=False):
    """每个 Web 进程一个心跳线程（gunicorn 多 worker 各自上报，取最新时间）。"""
    now = time.time()
    with _heartbeat_lock:
        if not force and _heartbeat_state["thread"] is not None and now - _heartbeat_state["last"] < 5:
            return
        _heartbeat_state["last"] = now
        if _heartbeat_state["thread"] is None:
            thread = threading.Thread(target=_heartbeat_loop, name="server-heartbeat", daemon=True)
            thread.start()
            _heartbeat_state["thread"] = thread
            _write_server_heartbeat()


# ---------------------------------------------------------------------- #
# 公共 API
# ---------------------------------------------------------------------- #
def _proxy_filters():
    """解析公共接口查询参数；type 支持逗号分隔多选（v3.1）。"""
    raw_type = (request.args.get("type") or "").strip().lower()
    proxy_type = [part for part in re.split(r"[,\s]+", raw_type) if part]
    region = (request.args.get("region") or "").strip().lower()
    try:
        anonymous = int((request.args.get("anonymous") or "").strip().lower())
    except (TypeError, ValueError):
        anonymous = -1
    return (proxy_type or ""), region, anonymous


@app.route('/')
def index():
    """根路径：浏览器访问展示可视化 API 门户，API 客户端仍返回 JSON（内容协商）。"""
    enabled = portal.portal_enabled(conf)
    if enabled and portal.wants_html(request):
        return _portal_page()
    payload = portal.portal_payload(conf)
    if not enabled:
        payload["endpoints"] = []
    return {"url": portal.legacy_api_list(payload), "portal": "/api/portal", "version": VERSION}


@app.route('/docs')
@app.route('/api/docs')
def docs():
    """可视化 API 门户（固定 HTML）。"""
    if not portal.portal_enabled(conf):
        return Response("API 门户已关闭", status=404, content_type="text/plain; charset=utf-8")
    return _portal_page()


@app.route('/api/portal')
def api_portal():
    """API 门户元数据（前端渲染/外部集成使用）。"""
    if not portal.portal_enabled(conf):
        return {"code": "portal_disabled", "error": "API 门户已关闭"}, 404
    return jsonify(portal.portal_payload(conf))


@app.route('/get/')
def get():
    disabled = _api_guard("API_GET_ENABLED", "/get")
    if disabled:
        return disabled
    proxy_type, region, anonymous = _proxy_filters()
    proxy = proxy_handler.get(proxy_type, region, anonymous)
    return proxy.to_dict if proxy else {"code": 0, "src": "no proxy"}


@app.route('/gettxt/')
def gettxt():
    disabled = _api_guard("API_GETTXT_ENABLED", "/gettxt")
    if disabled:
        return disabled
    proxy_type, region, anonymous = _proxy_filters()
    proxy = proxy_handler.get(proxy_type, region, anonymous)
    return proxy._proxy if proxy else {"code": 0, "src": "no proxy"}


@app.route('/pop/')
def pop():
    disabled = _api_guard("API_POP_ENABLED", "/pop")
    if disabled:
        return disabled
    proxy_type, region, anonymous = _proxy_filters()
    proxy = proxy_handler.pop(proxy_type, region, anonymous)
    return proxy.to_dict if proxy else {"code": 0, "src": "no proxy"}


@app.route('/poptxt/')
def poptxt():
    disabled = _api_guard("API_POPTXT_ENABLED", "/poptxt")
    if disabled:
        return disabled
    proxy_type, region, anonymous = _proxy_filters()
    proxy = proxy_handler.pop(proxy_type, region, anonymous)
    return proxy._proxy if proxy else {"code": 0, "src": "no proxy"}


@app.route('/refresh/')
def refresh():
    disabled = _api_guard("API_REFRESH_ENABLED", "/refresh")
    if disabled:
        return disabled
    # 守护程序会定时执行抓取；这里仅保持旧版返回，避免公开接口被用来频繁触发抓取
    return 'success'


@app.route('/all/')
def getAll():
    disabled = _api_guard("API_ALL_ENABLED", "/all")
    if disabled:
        return disabled
    proxy_type, region, anonymous = _proxy_filters()
    proxies = proxy_handler.getAll(proxy_type, region, anonymous)
    return jsonify([_.to_dict for _ in proxies])


@app.route('/alltxt/')
def getAllTxt():
    disabled = _api_guard("API_ALLTXT_ENABLED", "/alltxt")
    if disabled:
        return disabled
    proxy_type, region, anonymous = _proxy_filters()
    proxies = proxy_handler.getAll(proxy_type, region, anonymous)
    return '\n'.join([str(_.proxy) for _ in proxies])


def _public_write_allowed():
    """公开写操作开关：PUBLIC_WRITE_ENABLED 为 False 时要求管理后台登录态。"""
    try:
        if bool(conf.publicWriteEnabled):
            return True
        return AdminAuth().session_valid(request)
    except Exception:
        return False


@app.route('/delete/', methods=['GET'])
def delete():
    disabled = _api_guard("API_DELETE_ENABLED", "/delete")
    if disabled:
        return disabled
    if not _public_write_allowed():
        return {"code": 0, "src": "public write disabled, please use admin dashboard"}, 403
    proxy = request.args.get('proxy')
    if not proxy:
        return {"code": 0, "src": "missing proxy param"}
    status = proxy_handler.delete(Proxy(proxy))
    return {"code": 0, "src": status}


@app.route('/cleardb/', methods=['GET'])
def cleardb():
    disabled = _api_guard("API_CLEARDB_ENABLED", "/cleardb")
    if disabled:
        return disabled
    if not _public_write_allowed():
        return {"code": 0, "src": "public write disabled, please use admin dashboard"}, 403
    status = proxy_handler.cleardb()
    return {"code": 0, "src": status}


def _build_count_data():
    """生成 /count 与 /stats 共用的统计数据（带 3 秒进程内缓存）。"""
    now = time.time()
    with _count_cache_lock:
        if _count_cache["data"] is not None and now - _count_cache["ts"] < 3:
            return _count_cache["data"]
    proxies = proxy_handler.getAll()
    raw = proxy_handler.getProxyCount()
    if raw is None:
        proxy_count_data = {}
    elif isinstance(raw, dict):
        proxy_count_data = raw
    elif isinstance(raw, (str, bytes, bytearray)):
        try:
            proxy_count_data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            proxy_count_data = {}
    else:
        proxy_count_data = {}
    total_proxies = proxy_count_data.get('total', 0)
    proxy_type_counter = Counter(
        ptype
        for proxy in proxies
        for ptype in getattr(proxy, 'proxy_type', []) or []
    )
    source_counter = Counter(
        src
        for proxy in proxies
        for src in str(getattr(proxy, 'source', '') or '').split('/')
        if src
    )
    anonymous_counter = Counter(str(getattr(proxy, "anonymous", -1)) for proxy in proxies)
    region_counter = Counter(
        getattr(proxy, "region", "") for proxy in proxies if getattr(proxy, "region", "")
    )

    def format_rate(count, total):
        rate = (count / total * 100) if total else 0
        return f"{count}/{total} 存活率：{rate:.2f}%"

    source_stats = {
        source: format_rate(count, proxy_count_data.get(source, 0))
        for source, count in source_counter.items()
    }
    total_count = len(proxies)
    data = {
        "proxy_type": dict(proxy_type_counter),
        "source": source_stats,
        "count": format_rate(total_count, total_proxies),
        "anonymous": dict(anonymous_counter),
        "region_top": [{"name": name, "count": count}
                       for name, count in region_counter.most_common(10)],
        "total": total_count,
        "fetched_total": int(total_proxies or 0),
        "alive_rate": round(total_count / total_proxies * 100, 2) if total_proxies else 0.0,
        "fetch_time": proxy_count_data.get("fetch_time", ""),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with _count_cache_lock:
        _count_cache["data"] = data
        _count_cache["ts"] = now
    return data


@app.route('/count/')
def getCount():
    disabled = _api_guard("API_COUNT_ENABLED", "/count")
    if disabled:
        return disabled
    data = _build_count_data()
    return {
        "proxy_type": data["proxy_type"],
        "source": data["source"],
        "count": data["count"],
    }


@app.route('/stats/')
def getStats():
    disabled = _api_guard("API_STATS_ENDPOINT_ENABLED", "/stats")
    if disabled:
        return disabled
    data = _build_count_data()
    sources_summary = {}
    try:
        from handler.sourceHandler import SourceHandler
        sources_summary = SourceHandler().summary()
    except Exception:
        sources_summary = {}
    data = dict(data)
    data["source_health"] = sources_summary
    return data


@app.route('/version/')
def getVersion():
    disabled = _api_guard("API_VERSION_ENABLED", "/version")
    if disabled:
        return disabled
    return {"version": VERSION, "started_at": APPLICATION_STARTED_AT,
            "uptime_seconds": int(time.time() - APPLICATION_STARTED_EPOCH)}


@app.route('/health')
@app.route('/health/')
def health():
    disabled = _api_guard("API_HEALTH_ENABLED", "/health")
    if disabled:
        return disabled
    """健康检查：Redis 可用 + 代理池可读 + 调度器心跳（调度器离线不影响 API，仅标记）。"""
    payload = {
        "status": "ok",
        "version": VERSION,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "redis": False,
        "pool_size": 0,
        "scheduler": False,
        "scheduler_heartbeat_age": None,
        "uptime_seconds": int(time.time() - APPLICATION_STARTED_EPOCH),
    }
    status_code = 200
    try:
        from db.kvStore import get_store
        store = get_store()
        payload["redis"] = store.ping() if store.available else False
    except Exception:
        payload["redis"] = False
    try:
        payload["pool_size"] = int(_build_count_data()["total"])
    except Exception:
        payload["pool_size"] = 0
    try:
        from helper.stats import Stats
        age = Stats().hb_age("scheduler")
        payload["scheduler_heartbeat_age"] = round(age, 1) if age is not None else None
        payload["scheduler"] = age is not None and age <= 60
    except Exception:
        payload["scheduler"] = False
    if not payload["redis"]:
        payload["status"] = "error"
        status_code = 503
    elif payload["pool_size"] == 0 or not payload["scheduler"]:
        payload["status"] = "degraded"
    return payload, status_code


@app.route('/metrics')
@app.route('/metrics/')
def metrics():
    disabled = _api_guard("API_METRICS_ENABLED", "/metrics")
    if disabled:
        return disabled
    """Prometheus 文本格式指标。"""
    lines = []

    def add(name, value, metric_type="gauge", help_text="", labels=None):
        lines.append("# HELP %s %s" % (name, help_text or name))
        lines.append("# TYPE %s %s" % (name, metric_type))
        if labels:
            label_text = ",".join('%s="%s"' % (key, value) for key, value in labels.items())
            lines.append("%s{%s} %s" % (name, label_text, value))
        else:
            lines.append("%s %s" % (name, value))

    try:
        count_data = _build_count_data()
        add("proxy_pool_size", count_data["total"], help_text="当前代理池代理数量")
        add("proxy_pool_fetched_total", count_data["fetched_total"], "counter",
            help_text="累计抓取代理数量")
        add("proxy_pool_alive_rate", count_data["alive_rate"], help_text="代理存活率(百分比)")
        for ptype, value in (count_data["proxy_type"] or {}).items():
            add("proxy_pool_type_total", value, "gauge", "按代理类型统计的数量", {"type": ptype})
        for anon, value in (count_data["anonymous"] or {}).items():
            add("proxy_pool_anonymous_total", value, "gauge", "按匿名级别统计的数量", {"level": anon})
        for source, value in (count_data["source"] or {}).items():
            try:
                count = int(str(value).split("/")[0])
            except (TypeError, ValueError):
                count = 0
            add("proxy_pool_source_total", count, "gauge", "按来源统计的存活代理数", {"source": source})
    except Exception:
        pass
    try:
        from helper.stats import Stats
        stats = Stats()
        health = stats.health()
        add("proxy_pool_redis_up", 1 if (health.get("redis") or {}).get("ok") else 0,
            help_text="Redis 可用性")
        age = (health.get("scheduler") or {}).get("heartbeat_age")
        add("proxy_pool_scheduler_heartbeat_age_seconds",
            round(age, 2) if age is not None else -1,
            help_text="调度器心跳间隔秒数，-1 表示无心跳")
        api_totals = stats.api_totals()
        add("proxy_pool_api_requests_total", api_totals.get("requests_total", 0), "counter",
            help_text="公共 API 请求总数")
        add("proxy_pool_api_errors_total", api_totals.get("errors_total", 0), "counter",
            help_text="公共 API 错误总数")
        fetch_run = stats.latest_fetch_run() or {}
        add("proxy_pool_last_fetch_fetched", fetch_run.get("fetched", 0),
            help_text="最近一次抓取的代理数量")
        add("proxy_pool_last_fetch_duration_seconds", round((fetch_run.get("duration_ms", 0) or 0) / 1000.0, 2),
            help_text="最近一次抓取耗时(秒)")
        check_run = stats.latest_check_run() or {}
        add("proxy_pool_last_check_alive", check_run.get("alive", 0),
            help_text="最近一次存活检测后的代理数量")
        for name, item in (stats.source_stats() or {}).items():
            add("proxy_pool_source_check_status",
                1 if item.get("status") == "ok" else (0.5 if item.get("status") == "degraded" else 0),
                "gauge", "抓取源可用状态(1=ok,0.5=degraded,0=fail)", {"source": name})
        jobs = []
        hb = stats.hb_get("scheduler") or {}
        for job in ((hb.get("info") or {}).get("jobs") or []):
            jobs.append(job)
        for job in jobs:
            add("proxy_pool_job_next_run_timestamp",
                _epoch_of_time(job.get("next_run")), "gauge",
                "调度任务下次执行时间戳", {"job": job.get("id", "")})
    except Exception:
        pass
    body = "\n".join(lines) + "\n"
    return Response(body, content_type="text/plain; version=0.0.4; charset=utf-8")


@app.errorhandler(404)
def _handle_not_found(error):
    """管理/公共 JSON 接口路径不存在时返回统一 JSON，而不是 HTML 错误页。"""
    if request.path.startswith(("/admin/api/", "/admin/api", "/static/")):
        if request.path.startswith("/static/"):
            return error
        return {"ok": False, "error": "接口不存在", "code": "not_found"}, 404
    return error


@app.errorhandler(405)
def _handle_method_not_allowed(error):
    if request.path.startswith(("/admin/api/", "/admin/api")):
        return {"ok": False, "error": "请求方法不允许", "code": "method_not_allowed"}, 405
    return error


def _epoch_of_time(text):
    try:
        return int(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp())
    except Exception:
        return 0


# ---------------------------------------------------------------------- #
# 启动
# ---------------------------------------------------------------------- #
def _init_runtime():
    """启动时的初始化：默认密码告警 + 心跳线程 + 统计信息。"""
    try:
        _auth.warn_default_password()
    except Exception:
        pass
    _ensure_server_heartbeat(force=True)
    try:
        from handler.sourceHandler import SourceHandler
        missing = SourceHandler.discover_builtin_methods()
        if missing:
            print("警告: 以下内置抓取源种子缺少 URL，请检查 fetcher/sourceMeta.py: %s"
                  % ", ".join(missing))
    except Exception:
        pass


def runFlask():
    _init_runtime()
    if platform.system() == "Windows":
        app.run(host=conf.serverHost, port=int(conf.serverPort), threaded=True)
        return
    import gunicorn.app.base

    class StandaloneApplication(gunicorn.app.base.BaseApplication):

        def __init__(self, application, options=None):
            self.options = options or {}
            self.application = application
            super(StandaloneApplication, self).__init__()

        def load_config(self):
            _config = dict([(key, value) for key, value in iteritems(self.options)
                            if key in self.cfg.settings and value is not None])
            for key, value in iteritems(_config):
                self.cfg.set(key.lower(), value)

        def load(self):
            return self.application

    _options = {
        'bind': '%s:%s' % (conf.serverHost, conf.serverPort),
        'workers': int(conf.serverWorkers or 4),
        'worker_class': 'gthread',
        'threads': 4,
        'timeout': 180,
        'graceful_timeout': 30,
        'keepalive': 5,
        'accesslog': '-',  # log to stdout
        'access_log_format': '%(h)s %(l)s %(t)s "%(r)s" %(s)s "%(a)s"'
    }
    StandaloneApplication(app, _options).run()


if __name__ == '__main__':
    runFlask()
