# -*- coding: utf-8 -*-
"""管理后台 API 测试（api/adminApi.py + handler/adminAuth.py）
   Author :        jingting
   date：          2026/11/27

契约依据：docs/ADMIN_API.md
覆盖：
  - 鉴权：未登录 401、登录失败/成功、CSRF 403、登出、伪造 Cookie、登录限流、
    IP 白名单、X-Forwarded-For 默认不信任
  - overview / charts / sources / config / proxies / logs / actions / health 的状态码与字段
  - 配置写入生效、抓取源 CRUD、代理导出（CSV BOM / TXT）、日志接口越界防护
  - 调度器离线时的 503 与已知错误码
所有外部抓取/检测均被 mock，不访问网络。
"""

import json
import time
import unittest
from unittest import mock
from unittest.mock import AsyncMock

import pp_test_support as support

support.configure_env()

from helper.control import TASKS_HASH  # noqa: E402

import api.adminApi as admin_api  # noqa: E402
from api.proxyApi import app  # noqa: E402
from fetcher.sourceMeta import BUILTIN_SOURCES  # noqa: E402
from handler.adminAuth import AdminAuth  # noqa: E402
from handler.configHandler import CONFIG_SCHEMA, ConfigHandler  # noqa: E402
from handler.sourceHandler import SourceHandler  # noqa: E402
from helper.sourceChecker import CheckRunning  # noqa: E402
from helper.stats import Stats  # noqa: E402

app.config["TESTING"] = True

APP_VERSION = support.current_version()
BUILTIN_COUNT = len(BUILTIN_SOURCES)
TIME_RE = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"
PROTECTED_GET_ENDPOINTS = [
    "/admin/api/overview",
    "/admin/api/charts",
    "/admin/api/sources",
    "/admin/api/config",
    "/admin/api/proxies",
    "/admin/api/proxies/export",
    "/admin/api/logs",
    "/admin/api/actions/status?task_id=cmd_x",
    "/admin/api/sources/check/status",
    "/admin/api/sources/history",
    "/admin/api/health",
]
PROXIED_ITEM_FIELDS = ["proxy", "proxy_type", "region", "region_time",
                       "anonymous", "anonymous_time", "source",
                       "fail_count", "check_count", "last_status", "last_time"]


class AdminApiTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.client = app.test_client()
        self.csrf = None
        self.headers = {}
        self.addCleanup(support.clear_login_failures)

    def tearDown(self):
        support.flush_redis()

    def login(self, client=None):
        client = client or self.client
        self.csrf = support.admin_login(client)
        self.headers = {"X-CSRF-Token": self.csrf}
        return self.csrf

    def get_json(self, response, expected_status=200):
        self.assertEqual(response.status_code, expected_status,
                         "响应状态异常: %s %s" % (response.status_code, response.data[:500]))
        data = response.get_json()
        self.assertIsNotNone(data, "响应不是 JSON: %r" % (response.data[:200],))
        return data

    def api(self, path, method="get", expected_status=200, **kwargs):
        kwargs.setdefault("headers", {}).update(self.headers if method != "get" else {})
        response = getattr(self.client, method)(path, **kwargs)
        return self.get_json(response, expected_status)

    def seed_proxy(self, proxy, **kwargs):
        return support.insert_proxy(proxy, **kwargs)

    def seed_fetched_total(self, total=100):
        from handler.proxyHandler import ProxyHandler

        ProxyHandler().db.putTotalProxyCount({"total": total, "srcA": total})


class AuthTest(AdminApiTestBase):
    def test_unauthenticated_get_endpoints_return_401(self):
        for path in PROTECTED_GET_ENDPOINTS:
            with self.subTest(path=path):
                data = self.get_json(self.client.get(path), 401)
                self.assertFalse(data["ok"])
                self.assertEqual(data["code"], "unauthorized")

    def test_unauthenticated_write_returns_401_before_csrf(self):
        for path in ("/admin/api/logout", "/admin/api/actions/fetch"):
            with self.subTest(path=path):
                data = self.get_json(self.client.post(path), 401)
                self.assertEqual(data["code"], "unauthorized")

    def test_login_bad_credentials(self):
        data = self.get_json(self.client.post(
            "/admin/api/login", json={"username": "admin", "password": "wrong"}), 401)
        self.assertEqual(data["code"], "bad_credentials")
        self.assertFalse(data["ok"])

    def test_login_unknown_user(self):
        data = self.get_json(self.client.post(
            "/admin/api/login", json={"username": "nobody", "password": support.TEST_PASSWORD}), 401)
        self.assertEqual(data["code"], "bad_credentials")

    def test_login_missing_fields(self):
        data = self.get_json(self.client.post("/admin/api/login", json={}), 401)
        self.assertEqual(data["code"], "bad_credentials")

    def test_login_success_and_session(self):
        data = self.get_json(self.client.post(
            "/admin/api/login",
            json={"username": "admin", "password": support.TEST_PASSWORD}), 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["data"]["username"], "admin")
        csrf = data["data"]["csrf"]
        self.assertIsInstance(csrf, str)
        self.assertGreaterEqual(len(csrf), 32)
        self.assertEqual(data.get("message"), "登录成功")
        session = self.get_json(self.client.get("/admin/api/session"))
        self.assertTrue(session["data"]["authenticated"])
        self.assertEqual(session["data"]["username"], "admin")
        self.assertEqual(session["data"]["csrf"], csrf)
        self.assertEqual(session["data"]["version"], APP_VERSION)
        self.assertIsInstance(session["data"]["expires_in"], int)

    def test_session_anonymous(self):
        data = self.get_json(self.client.get("/admin/api/session"))
        self.assertTrue(data["ok"])
        self.assertFalse(data["data"]["authenticated"])
        self.assertIsNone(data["data"]["csrf"])
        self.assertIsNone(data["data"]["username"])

    def test_csrf_required_for_writes(self):
        self.login()
        # 缺少 CSRF
        data = self.get_json(self.client.put(
            "/admin/api/config", json={"values": {"FETCH_INTERVAL": 300}}), 403)
        self.assertEqual(data["code"], "csrf")
        # 错误 CSRF
        data = self.get_json(self.client.put(
            "/admin/api/config", json={"values": {"FETCH_INTERVAL": 300}},
            headers={"X-CSRF-Token": "deadbeef"}), 403)
        self.assertEqual(data["code"], "csrf")
        # 正确 CSRF
        data = self.get_json(self.client.put(
            "/admin/api/config", json={"values": {"FETCH_INTERVAL": 300}},
            headers=self.headers), 200)
        self.assertTrue(data["ok"])

    def test_csrf_token_is_reusable_within_session(self):
        # 契约未要求一次性 CSRF；同一会话复用 token 应持续有效
        self.login()
        for _ in range(2):
            data = self.get_json(self.client.put(
                "/admin/api/config", json={"values": {"FETCH_INTERVAL": 300}},
                headers=self.headers), 200)
            self.assertTrue(data["ok"])

    def test_logout_and_session_invalidation(self):
        self.login()
        data = self.get_json(self.client.post("/admin/api/logout", headers=self.headers), 200)
        self.assertEqual(data.get("message"), "已退出登录")
        data = self.get_json(self.client.get("/admin/api/overview"), 401)
        self.assertEqual(data["code"], "unauthorized")
        # 登出后写操作返回 401（未登录优先于 CSRF）
        data = self.get_json(self.client.post("/admin/api/logout", headers=self.headers), 401)
        self.assertEqual(data["code"], "unauthorized")

    def test_forged_cookie_rejected(self):
        self.client.set_cookie("proxy_pool_admin", "forged-session-value", domain="localhost")
        data = self.get_json(self.client.get("/admin/api/overview"), 401)
        self.assertEqual(data["code"], "unauthorized")

    def test_login_rate_limit(self):
        max_attempts = int(ConfigHandler().get("ADMIN_LOGIN_MAX_ATTEMPTS"))
        last = None
        for _ in range(max_attempts):
            last = self.client.post("/admin/api/login",
                                    json={"username": "admin", "password": "wrong"})
        self.assertEqual(last.status_code, 429)
        self.assertEqual(last.get_json()["code"], "rate_limited")
        # 锁定期间即使密码正确也返回 429
        data = self.get_json(self.client.post(
            "/admin/api/login",
            json={"username": "admin", "password": support.TEST_PASSWORD}), 429)
        self.assertEqual(data["code"], "rate_limited")
        AdminAuth().clear_login_failure("127.0.0.1")
        data = self.get_json(self.client.post(
            "/admin/api/login",
            json={"username": "admin", "password": support.TEST_PASSWORD}), 200)
        self.assertTrue(data["ok"])

    def test_xff_not_trusted_by_default(self):
        self.client.post("/admin/api/login",
                         json={"username": "admin", "password": "wrong"},
                         headers={"X-Forwarded-For": "9.9.9.9"})
        self.assertIsNone(self.redis.get("proxy_pool:admin:login_fail:9.9.9.9"))
        self.assertIsNotNone(self.redis.get("proxy_pool:admin:login_fail:127.0.0.1"))

    def test_xff_trusted_when_configured(self):
        ConfigHandler().set_many({"ADMIN_TRUST_PROXY_HEADERS": True})
        try:
            self.client.post("/admin/api/login",
                             json={"username": "admin", "password": "wrong"},
                             headers={"X-Forwarded-For": "9.9.9.9, 10.0.0.1"})
            self.assertIsNotNone(self.redis.get("proxy_pool:admin:login_fail:9.9.9.9"))
            self.assertIsNone(self.redis.get("proxy_pool:admin:login_fail:127.0.0.1"))
        finally:
            ConfigHandler().reset(["ADMIN_TRUST_PROXY_HEADERS"])
            AdminAuth().clear_login_failure("9.9.9.9")

    def test_ip_whitelist_blocks_login(self):
        ConfigHandler().set_many({"ADMIN_ALLOW_IPS": "10.0.0.0/8"})
        try:
            data = self.get_json(self.client.post(
                "/admin/api/login",
                json={"username": "admin", "password": support.TEST_PASSWORD}), 403)
            self.assertEqual(data["code"], "ip_forbidden")
            data = self.get_json(self.client.get("/admin/api/overview"), 401)
            self.assertEqual(data["code"], "unauthorized")
        finally:
            ConfigHandler().reset(["ADMIN_ALLOW_IPS"])

    def test_security_headers_and_no_store(self):
        self.login()
        response = self.client.get("/admin/api/overview")
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("application/json", response.headers.get("Content-Type", ""))

    def test_admin_page(self):
        for path in ("/admin", "/admin/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/html", response.headers.get("Content-Type", ""))
                self.assertIn(b"ProxyPool", response.data)

    def test_admin_disabled_returns_404(self):
        ConfigHandler().set_many({"ADMIN_ENABLED": False})
        try:
            data = self.get_json(self.client.get("/admin/api/overview"), 404)
            self.assertEqual(data["code"], "admin_disabled")
            data = self.get_json(self.client.get("/admin"), 404)
            self.assertEqual(data["code"], "admin_disabled")
        finally:
            ConfigHandler().reset(["ADMIN_ENABLED"])
        self.assertEqual(self.client.get("/admin").status_code, 200)


class OverviewTest(AdminApiTestBase):
    def test_overview_structure_on_empty_pool(self):
        self.login()
        data = self.api("/admin/api/overview")["data"]
        for field in ("version", "now", "pool", "sources", "scheduler", "server",
                      "redis", "system", "api", "fetch", "check", "source_check",
                      "tasks", "upstream"):
            self.assertIn(field, data)
        self.assertEqual(data["version"], APP_VERSION)
        self.assertRegex(data["now"], TIME_RE)
        for field in ("total", "fetched_total", "alive_rate", "types",
                      "anonymous", "regions", "updated_at"):
            self.assertIn(field, data["pool"])
        self.assertEqual(data["pool"]["total"], 0)
        self.assertIn("online", data["scheduler"])
        self.assertIn("heartbeat_age", data["scheduler"])
        self.assertIn("online", data["server"])
        self.assertIn("workers", data["server"])
        self.assertIn("ok", data["redis"])
        self.assertIn("cpu_count", data["system"])
        self.assertIn("requests_total", data["api"])
        self.assertIn("last_run", data["fetch"])
        self.assertIn("next_run", data["fetch"])
        self.assertIn("last_run", data["check"])
        self.assertIn("running", data["source_check"])
        self.assertIn("sources", data)
        self.assertEqual(data["sources"]["total"], BUILTIN_COUNT)
        self.assertEqual(data["sources"]["builtin"], BUILTIN_COUNT)

    def test_overview_upstream_status(self):
        self.login()
        with mock.patch("helper.upstream.check_upstream",
                        return_value={"enabled": True, "ok": False,
                                      "error": "上游代理不可用: HTTP 502"}):
            data = self.api("/admin/api/overview")["data"]
        self.assertFalse(data["upstream"]["ok"])
        self.assertIn("上游代理不可用", data["upstream"]["error"])

    def test_overview_reflects_pool_and_stats(self):
        self.seed_proxy("1.2.3.4:8080", proxy_type=["http", "httptohttps"],
                        anonymous=2, region="香港", source="srcA")
        self.seed_proxy("5.6.7.8:9090", proxy_type=["socks5"], anonymous=1,
                        region="台湾", source="srcA")
        self.seed_fetched_total(100)
        stats = Stats()
        stats.record_fetch_run({"started_at": "2026-11-27 16:00:00",
                                "finished_at": "2026-11-27 16:01:00",
                                "epoch": time.time() - 60, "duration_ms": 1000,
                                "fetched": 10, "saved": 2,
                                "sources": {"srcA": 10}, "trigger": "manual"})
        stats.record_check_run({"epoch": time.time() - 60, "checked": 2,
                                "alive": 2, "removed": 0})
        self.login()
        data = self.api("/admin/api/overview")["data"]
        self.assertEqual(data["pool"]["total"], 2)
        self.assertEqual(data["pool"]["fetched_total"], 100)
        self.assertAlmostEqual(data["pool"]["alive_rate"], 2.0, places=2)
        self.assertEqual(data["pool"]["types"].get("http"), 1)
        self.assertEqual(data["pool"]["types"].get("socks5"), 1)
        self.assertEqual(data["fetch"]["last_run"]["fetched"], 10)
        self.assertEqual(data["check"]["last_run"]["checked"], 2)
        self.assertEqual(
            {item["name"]: item["count"] for item in data["pool"]["regions"]},
            {"香港": 1, "台湾": 1})


class TasksAndSourceFetchTest(AdminApiTestBase):
    def _insert_task(self, task_id, created_epoch, state="done"):
        self.redis.hset(TASKS_HASH, task_id, json.dumps({
            "task_id": task_id, "command": "fetch", "state": state,
            "created_at": "2026-11-28 00:00:00", "created_epoch": created_epoch,
            "started_at": None, "finished_at": None,
            "result": {"fetched": 9, "saved": 3}, "error": "",
        }))

    def test_overview_tasks_sorted_and_compact(self):
        self._insert_task("cmd_a", 100)
        self._insert_task("cmd_b", 300, state="running")
        self.login()
        data = self.api("/admin/api/overview")["data"]
        self.assertEqual([item["task_id"] for item in data["tasks"]], ["cmd_b", "cmd_a"])
        self.assertEqual(data["tasks"][0]["state"], "running")
        self.assertEqual(data["tasks"][0]["result"], {"fetched": 9, "saved": 3})

    def test_actions_tasks_endpoint(self):
        self._insert_task("cmd_a", 100)
        self.login()
        data = self.api("/admin/api/actions/tasks?limit=5")["data"]
        self.assertEqual(data["tasks"][0]["task_id"], "cmd_a")

    def test_sources_include_last_fetch_info(self):
        stats = Stats()
        stats.record_fetch_run({
            "started_at": "2026-11-28 00:00:00", "finished_at": "2026-11-28 00:01:00",
            "epoch": time.time() - 100, "duration_ms": 1000, "fetched": 10,
            "saved": 2, "sources": {"ip89": 7}, "trigger": "manual"})
        self.login()
        data = self.api("/admin/api/sources")["data"]
        ip89 = next(item for item in data["sources"] if item["name"] == "ip89")
        self.assertEqual(ip89["fetch"]["last_count"], 7)
        self.assertEqual(ip89["fetch"]["last_at"], "2026-11-28 00:01:00")
        other = next(item for item in data["sources"] if item["name"] != "ip89")
        self.assertEqual(other["fetch"]["last_count"], 0)
        self.assertEqual(other["fetch"]["last_at"], "")


class SourceFetchActionTest(AdminApiTestBase):
    def test_fetch_enabled_source(self):
        self.login()
        with mock.patch("api.adminApi.Control.enqueue",
                        return_value={"task_id": "cmd_x", "state": "queued",
                                      "dedup": False}) as enqueue:
            data = self.api("/admin/api/sources/ip89/fetch", method="post")["data"]
        self.assertEqual(data["task_id"], "cmd_x")
        self.assertEqual(data["command"], "fetch")
        self.assertEqual(data["source"], "ip89")
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.kwargs["params"], {"source": "ip89"})

    def test_fetch_unknown_source(self):
        self.login()
        data = self.get_json(self.client.post("/admin/api/sources/no_such_source/fetch",
                                              headers=self.headers), 404)
        self.assertEqual(data["code"], "not_found")

    def test_fetch_disabled_source(self):
        self.login()
        data = self.get_json(self.client.post("/admin/api/sources/kuaidaili/fetch",
                                              headers=self.headers), 400)
        self.assertEqual(data["code"], "source_disabled")

    def test_fetch_scheduler_offline(self):
        self.login()
        from helper.control import SchedulerOffline
        with mock.patch("api.adminApi.Control.enqueue", side_effect=SchedulerOffline):
            data = self.get_json(self.client.post("/admin/api/sources/ip89/fetch",
                                                  headers=self.headers), 503)
        self.assertEqual(data["code"], "scheduler_offline")


class ProxyServerApiTest(AdminApiTestBase):
    def test_get_proxy_server_contract(self):
        self.login()
        data = self.api("/admin/api/proxy-server")["data"]
        self.assertIn("config", data)
        self.assertIn("port_ranges", data)
        self.assertIn("strategies", data)
        self.assertEqual(data["port_ranges"]["http"], [8890, 8899])
        self.assertEqual(data["port_ranges"]["socks5"], [10890, 10899])
        for key in ("PROXY_SERVER_ENABLED", "PROXY_SERVER_HTTP_PORT",
                    "PROXY_SERVER_SOCKS5_PORT", "PROXY_SERVER_STRATEGY",
                    "PROXY_SERVER_TEST_URLS", "PROXY_SERVER_SEARCH_TEST_URLS",
                    "PROXY_SERVER_COUNTRIES", "PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL"):
            self.assertIn(key, data["config"])

    def test_get_proxy_server_reads_redis_status(self):
        import json as _json
        from helper.proxy_server import STATUS_KEY
        status = {"enabled": True, "running": True,
                  "listeners": {"http": {"running": True, "port": 8899, "error": ""},
                                "socks5": {"running": True, "port": 10899, "error": ""}},
                  "candidates_count": {"http": 3, "socks5": 2}, "stats": {"connections": 5}}
        self.redis.set(STATUS_KEY, _json.dumps(status))
        self.login()
        data = self.api("/admin/api/proxy-server")["data"]
        self.assertTrue(data["status"]["running"])
        self.assertEqual(data["status"]["candidates_count"]["http"], 3)

    def test_update_proxy_server_config(self):
        self.login()
        body = {"enabled": False, "http_port": 8899, "socks5_port": 10899,
                "strategy": "round_robin",
                "test_urls": ["https://www.baidu.com"],
                "search_test_urls": ["https://www.baidu.com", "https://www.google.com"],
                "countries": ["US", "JP"]}
        data = self.api("/admin/api/proxy-server", method="put", json=body)["data"]
        self.assertIn("updated", data)
        conf = ConfigHandler()
        conf._invalidate_cache()
        self.assertEqual(conf.proxyServerHttpPort, 8899)
        self.assertEqual(conf.proxyServerStrategy, "round_robin")
        self.assertEqual(conf.proxyServerSearchTestUrls, ["https://www.baidu.com", "https://www.google.com"])
        self.assertEqual(conf.proxyServerCountries, ["US", "JP"])

    def test_update_proxy_server_rejects_invalid_port(self):
        self.login()
        data = self.get_json(self.client.put("/admin/api/proxy-server",
                                             json={"http_port": 1234}, headers=self.headers), 400)
        self.assertEqual(data["code"], "invalid_config")

    def test_refresh_proxy_server(self):
        self.login()
        data = self.api("/admin/api/proxy-server/refresh", method="post")
        self.assertTrue(data["ok"])

    def test_config_schema_has_proxy_server_group(self):
        keys = {item["key"] for item in CONFIG_SCHEMA}
        for key in ("PROXY_SERVER_ENABLED", "PROXY_SERVER_HTTP_PORT",
                    "PROXY_SERVER_SOCKS5_PORT", "PROXY_SERVER_STRATEGY",
                    "PROXY_SERVER_TEST_URLS", "PROXY_SERVER_SEARCH_TEST_URLS",
                    "PROXY_SERVER_COUNTRIES", "PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL"):
            self.assertIn(key, keys)


class ChartsTest(AdminApiTestBase):
    def _seed(self):
        self.seed_proxy("1.2.3.4:8080", proxy_type=["http", "httptohttps"],
                        anonymous=2, region="香港", source="srcA")
        self.seed_proxy("5.6.7.8:9090", proxy_type=["socks5"], anonymous=1,
                        region="台湾", source="srcA")
        self.seed_fetched_total(100)
        stats = Stats()
        now = time.time()
        stats.record_pool_snapshot({
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "epoch": now - 30,
            "total": 2, "fetched_total": 100,
            "types": {"http": 1, "socks5": 1},
            "anonymous": {"2": 1, "1": 1},
            "regions": {"香港": 1, "台湾": 1},
        })
        stats.record_fetch_run({"epoch": now - 40, "started_at": "2026-11-27 16:00:00",
                                "finished_at": "2026-11-27 16:01:00",
                                "duration_ms": 60000, "fetched": 10, "saved": 2,
                                "sources": {"srcA": 10}, "trigger": "manual"})
        stats.record_check_run({"epoch": now - 40, "checked": 2, "alive": 2,
                                "removed": 0, "duration_ms": 1000})
        self.builtin_name = BUILTIN_SOURCES[0]["name"]
        for status in ("ok", "degraded", "fail"):
            stats.record_source_check(self.builtin_name, {
                "status": status, "count": 10, "valid": 5, "duration_ms": 100,
                "samples": ["1.2.3.4:80"], "checked_at": "2026-11-27 17:00:00",
                "epoch": now - 20, "trigger": "manual", "label": "测试源",
            })
        with stats._api_lock:
            stats._api_buf = stats._empty_api_buffer()
        stats._api_backoff_until = 0
        stats.incr_api("/get/", 200)
        stats.incr_api("/get/", 500)
        stats.flush_api()

    def test_charts_structure_and_consistent_lengths(self):
        self._seed()
        self.login()
        data = self.api("/admin/api/charts?range=1h")["data"]
        for field in ("range", "generated_at", "pool_trend", "type_distribution",
                      "anonymous_distribution", "region_top", "source_yield",
                      "source_status", "fetch_history", "check_history",
                      "api_trend", "source_yield_trend"):
            self.assertIn(field, data)
        self.assertEqual(data["range"], "1h")
        pool_trend = data["pool_trend"]
        self.assertEqual(len(pool_trend["timestamps"]), len(pool_trend["labels"]))
        self.assertTrue(pool_trend["series"])
        self.assertIn("总数", [series["name"] for series in pool_trend["series"]])
        for series in pool_trend["series"]:
            self.assertEqual(len(series["data"]), len(pool_trend["timestamps"]))
        for series in data["type_distribution"]:
            self.assertIn("name", series)
            self.assertIn("value", series)
        for item in data["anonymous_distribution"]:
            self.assertIn(item["name"], ("高匿", "匿名", "透明", "未知/非HTTP", "非HTTP代理"))
        for item in data["region_top"]:
            self.assertIn("name", item)
            self.assertIn("count", item)
        for item in data["source_yield"]:
            for field in ("name", "fetched", "alive", "rate", "last_fetched", "status"):
                self.assertIn(field, item)
        for item in data["source_status"]:
            for field in ("name", "label", "enabled", "status", "duration_ms",
                          "count", "valid", "success_rate",
                          "consecutive_failures", "last_check"):
                self.assertIn(field, item)
        for block in ("fetch_history", "check_history", "api_trend"):
            block_data = data[block]
            self.assertIn("timestamps", block_data)
            self.assertIn("labels", block_data)
            lengths = {len(value) for key, value in block_data.items()
                       if key not in ("timestamps", "labels")}
            self.assertEqual(lengths, {len(block_data["timestamps"])},
                             "%s 数组长度不一致" % block)
        trend = data["source_yield_trend"]
        self.assertEqual(len(trend["timestamps"]), len(trend["labels"]))
        for series in trend["series"]:
            self.assertEqual(len(series["data"]), len(trend["timestamps"]))

    def test_charts_seeded_values(self):
        self._seed()
        self.login()
        data = self.api("/admin/api/charts?range=1h")["data"]
        totals = [series for series in data["pool_trend"]["series"]
                  if series["name"] == "总数"][0]["data"]
        self.assertEqual(totals, [2])
        self.assertEqual(data["source_yield"][0]["name"], "srcA")
        self.assertEqual(data["source_yield"][0]["fetched"], 10)
        self.assertEqual(data["source_yield"][0]["alive"], 2)
        self.assertEqual(data["source_yield"][0]["rate"], 20.0)
        self.assertEqual(data["source_yield"][0]["last_fetched"], 10)
        source = [item for item in data["source_status"]
                  if item["name"] == self.builtin_name][0]
        self.assertEqual(source["status"], "fail")
        self.assertEqual(source["check_count"] if "check_count" in source else 3, 3)
        self.assertEqual(sum(data["api_trend"]["requests"]), 2)
        self.assertEqual(sum(data["api_trend"]["errors"]), 1)
        self.assertEqual(len(data["fetch_history"]["fetched"]), 1)
        self.assertEqual(data["fetch_history"]["fetched"], [10])
        self.assertIn(self.builtin_name,
                      [series["name"] for series in data["source_yield_trend"]["series"]])

    def test_charts_range_mapping(self):
        self.login()
        for range_key in ("1h", "6h", "24h", "7d", "30d"):
            with self.subTest(range_key=range_key):
                data = self.api("/admin/api/charts?range=%s" % range_key)["data"]
                self.assertEqual(data["range"], range_key)
        # 非法 range 回退 24h
        data = self.api("/admin/api/charts?range=999")["data"]
        self.assertEqual(data["range"], "24h")
        data = self.api("/admin/api/charts")["data"]
        self.assertEqual(data["range"], "24h")

    def test_charts_empty_data_is_not_error(self):
        self.login()
        data = self.api("/admin/api/charts?range=24h")["data"]
        self.assertEqual(data["pool_trend"]["timestamps"], [])
        self.assertEqual(data["type_distribution"], [])
        self.assertEqual(data["source_yield"], [])
        self.assertEqual(len(data["api_trend"]["requests"]), 1440)


class SourceApiTest(AdminApiTestBase):
    def setUp(self):
        super(SourceApiTest, self).setUp()
        SourceHandler._invalidate_cache()

    def _source(self, name=None):
        data = self.api("/admin/api/sources")["data"]
        if name is None:
            return data, data["sources"][0]
        return data, [item for item in data["sources"] if item["name"] == name][0]

    def test_sources_list_contract(self):
        self.login()
        data, source = self._source()
        for field in ("total", "enabled", "builtin", "custom", "categories", "sources"):
            self.assertIn(field, data)
        self.assertEqual(data["total"], BUILTIN_COUNT)
        self.assertEqual(data["builtin"], BUILTIN_COUNT)
        self.assertEqual(data["custom"], 0)
        self.assertEqual(data["enabled"],
                         sum(1 for seed in BUILTIN_SOURCES if seed.get("enabled", True)))
        self.assertEqual(data["categories"], ["国内", "国外", "开源列表", "其他"])
        for field in ("name", "label", "type", "builtin", "enabled", "category",
                      "description", "method", "use_proxy", "timeout", "verify_tls",
                      "headers", "post_json", "delay", "urls", "pages",
                      "page_start", "page_size", "follow", "parser", "regex",
                      "json_path", "json_ip_field", "json_port_field",
                      "json_proxy_field", "xpath_rows", "xpath_ip", "xpath_port",
                      "default_port", "encoding", "concurrency", "max_items",
                      "interval", "priority", "created_at", "updated_at",
                      "seed_version", "stats"):
            self.assertIn(field, source)
        self.assertTrue(source["builtin"])
        self.assertEqual(source["type"], "builtin")
        for field in ("status", "last_check", "count", "valid", "duration_ms",
                      "error", "consecutive_failures", "check_count",
                      "success_rate", "last_ok"):
            self.assertIn(field, source["stats"])
        self.assertEqual(source["stats"]["status"], "unknown")

    def test_builtin_source_editable_all_fields(self):
        self.login()
        name = BUILTIN_SOURCES[0]["name"]
        payload = {
            "label": "后台改的内置源",
            "method": "POST",
            "timeout": 30,
            "verify_tls": True,
            "headers": {"X-Test": "1"},
            "post_json": {"page": "{offset}"},
            "delay": 0.5,
            "urls": ["https://example.com/list/{page}"],
            "pages": 2,
            "page_start": 1,
            "page_size": 100,
            "parser": "regex",
            "regex": r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+",
            "json_path": "data",
            "xpath_rows": "",
            "xpath_ip": "",
            "default_port": 8080,
            "encoding": "utf-8",
            "concurrency": 2,
            "max_items": 300,
            "interval": 60,
            "priority": 3,
        }
        data = self.api("/admin/api/sources/%s" % name, "put", json=payload)
        source = data["data"]["source"]
        self.assertEqual(source["label"], "后台改的内置源")
        self.assertEqual(source["method"], "POST")
        self.assertEqual(source["urls"], ["https://example.com/list/{page}"])
        self.assertEqual(source["parser"], "regex")
        self.assertEqual(source["default_port"], 8080)
        self.assertTrue(source["builtin"])
        self.assertEqual(data["message"], "已保存")

    def test_builtin_source_reset(self):
        self.login()
        seed = BUILTIN_SOURCES[0]
        name = seed["name"]
        self.api("/admin/api/sources/%s" % name, "put",
                 json={"label": "被改坏", "parser": "regex", "regex": "x",
                       "urls": ["https://example.com/x"]})
        data = self.api("/admin/api/sources/%s/reset" % name, "post", json={})
        source = data["data"]["source"]
        self.assertEqual(source["label"], seed["label"])
        self.assertEqual(source["urls"], seed["urls"])
        self.assertEqual(source["parser"], seed["parser"])
        self.assertIn("已恢复默认", data["message"])
        # 自定义源不支持 reset
        self.api("/admin/api/sources", "post", expected_status=201, json={
            "name": "reset_custom", "urls": ["https://example.com/x"],
            "parser": "regex", "regex": "x"})
        data = self.api("/admin/api/sources/reset_custom/reset", "post",
                        json={}, expected_status=400)
        self.assertEqual(data["code"], "not_builtin")

    def test_source_crud_lifecycle(self):
        self.login()
        payload = {
            "name": "my_source_01", "label": "我的源",
            "urls": ["https://example.com/proxies.txt"],
            "parser": "regex",
            "regex": r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+",
            "category": "其他",
        }
        data = self.api("/admin/api/sources", "post", json=payload, expected_status=201)
        self.assertTrue(data["ok"])
        self.assertEqual(data["data"]["source"]["name"], "my_source_01")
        self.assertEqual(data["data"]["source"]["method"], "GET")
        self.assertEqual(data["message"], "抓取源已添加")
        data = self.api("/admin/api/sources")["data"]
        self.assertEqual(data["custom"], 1)
        self.assertEqual(data["total"], BUILTIN_COUNT + 1)
        # 更新（含新增请求/解析字段）
        data = self.api("/admin/api/sources/my_source_01", "put",
                        json={"label": "改后的名字", "method": "POST",
                              "post_json": {"page": 2}, "pages": 3})
        self.assertEqual(data["data"]["source"]["label"], "改后的名字")
        self.assertEqual(data["data"]["source"]["method"], "POST")
        self.assertEqual(data["data"]["source"]["post_json"], {"page": 2})
        # 禁用/启用
        data = self.api("/admin/api/sources/my_source_01/toggle", "post",
                        json={"enabled": False})
        self.assertFalse(data["data"]["source"]["enabled"])
        self.assertIn("已禁用", data["message"])
        data = self.api("/admin/api/sources/my_source_01/toggle", "post",
                        json={"enabled": True})
        self.assertTrue(data["data"]["source"]["enabled"])
        # 检测历史（无数据也不报错）
        data = self.api("/admin/api/sources/history?name=my_source_01&limit=10")["data"]
        self.assertEqual(data["events"], [])
        # 删除
        data = self.api("/admin/api/sources/my_source_01", "delete")
        self.assertEqual(data["message"], "已删除")
        data = self.api("/admin/api/sources")["data"]
        self.assertEqual(data["custom"], 0)

    def test_source_validation_error_codes(self):
        self.login()
        builtin_name = BUILTIN_SOURCES[0]["name"]
        base = {"label": "x", "urls": ["https://example.com/x"], "regex": "x"}
        # 与内置源重名
        data = self.api("/admin/api/sources", "post",
                        json=dict(base, name=builtin_name), expected_status=400)
        self.assertEqual(data["code"], "invalid_source")
        self.assertIn("name", data.get("details", {}))
        # 非法名称
        data = self.api("/admin/api/sources", "post",
                        json=dict(base, name="1bad"), expected_status=400)
        self.assertEqual(data["code"], "invalid_source")
        self.assertIn("name", data.get("details", {}))
        # 私网 URL
        data = self.api("/admin/api/sources", "post",
                        json=dict(base, name="priv_src",
                                  urls=["http://127.0.0.1/x"]), expected_status=400)
        self.assertEqual(data["code"], "invalid_source")
        self.assertIn("urls", data.get("details", {}))
        # 内置源非法字段值（timeout 越界）
        data = self.api("/admin/api/sources/%s" % builtin_name, "put",
                        json={"timeout": 2}, expected_status=400)
        self.assertEqual(data["code"], "invalid_source")
        self.assertIn("timeout", data.get("details", {}))
        # 内置源改名
        data = self.api("/admin/api/sources/%s" % builtin_name, "put",
                        json={"name": "renamed_source"}, expected_status=400)
        self.assertEqual(data["code"], "name_immutable")
        # 内置源禁止删除
        data = self.api("/admin/api/sources/%s" % builtin_name, "delete",
                        expected_status=400)
        self.assertEqual(data["code"], "builtin_readonly")
        # 删除不存在的源
        data = self.api("/admin/api/sources/no_such_source", "delete",
                        expected_status=400)
        self.assertEqual(data["code"], "source_not_found")
        # toggle 参数类型
        data = self.api("/admin/api/sources/%s/toggle" % builtin_name, "post",
                        json={"enabled": "yes"}, expected_status=400)
        self.assertEqual(data["code"], "invalid_param")
        # 批量检测 names 类型
        data = self.api("/admin/api/sources/check", "post",
                        json={"names": builtin_name}, expected_status=400)
        self.assertEqual(data["code"], "invalid_param")
        # 校验失败带 details.field
        data = self.api("/admin/api/sources", "post",
                        json=dict(base, name="bad_src", regex="(a+)+$"),
                        expected_status=400)
        self.assertIn("regex", data.get("details", {}))

    def test_single_source_test_endpoint_is_mocked(self):
        self.login()
        name = BUILTIN_SOURCES[0]["name"]
        fake = mock.MagicMock()
        fake.return_value.check_source.return_value = {
            "name": name, "status": "ok", "count": 3, "valid": 3,
            "duration_ms": 12, "error": "", "samples": ["1.2.3.4:80"],
            "checked_at": "2026-11-27 17:00:00", "success_rate": 100.0,
            "consecutive_failures": 0,
        }
        with mock.patch.object(admin_api, "SourceChecker", fake):
            data = self.api("/admin/api/sources/%s/test" % name, "post", json={})
        self.assertEqual(data["data"]["status"], "ok")
        self.assertEqual(data["data"]["count"], 3)
        fake.return_value.check_source.assert_called_once()

    def test_batch_source_check_endpoint_mocked(self):
        self.login()
        fake = mock.MagicMock()
        fake.return_value.start_async.return_value = {
            "task_id": "srcchk_1", "state": "running", "total": 3}
        with mock.patch.object(admin_api, "SourceChecker", fake):
            data = self.api("/admin/api/sources/check", "post", json={})
        self.assertEqual(data["data"]["task_id"], "srcchk_1")
        self.assertEqual(data["data"]["total"], 3)
        self.assertIn("已开始检测", data["message"])
        # 已有任务在跑 -> 409
        fake2 = mock.MagicMock()
        fake2.return_value.start_async.side_effect = CheckRunning("srcchk_running")
        with mock.patch.object(admin_api, "SourceChecker", fake2):
            data = self.api("/admin/api/sources/check", "post", json={},
                            expected_status=409)
        self.assertEqual(data["code"], "check_running")
        self.assertEqual(data["data"]["task_id"], "srcchk_running")

    def test_source_check_status_endpoint(self):
        self.login()
        self.redis.set("proxy_pool:lock:source_check", "test-token", ex=60)
        self.redis.set("proxy_pool:source_check:current", json.dumps({
            "running": True, "task_id": "srcchk_x", "started_at": "2026-11-27 17:00:00",
            "finished_at": None, "total": 3, "done": 1,
            "current": BUILTIN_SOURCES[1]["name"],
            "trigger": "manual", "results": [],
        }))
        data = self.api("/admin/api/sources/check/status")["data"]
        for field in ("running", "task_id", "started_at", "finished_at", "total",
                      "done", "current", "trigger", "results"):
            self.assertIn(field, data)
        self.assertTrue(data["running"])
        self.assertEqual(data["done"], 1)


class ConfigApiTest(AdminApiTestBase):
    def test_config_get_contract(self):
        self.login()
        data = self.api("/admin/api/config")["data"]
        for field in ("updated_at", "updated_by", "groups"):
            self.assertIn(field, data)
        self.assertTrue(data["groups"])
        item_fields = ("key", "label", "type", "value", "default", "description",
                       "editable", "restart_required", "min", "max", "options", "unit")
        items = {}
        for group in data["groups"]:
            for item in group["items"]:
                for field in item_fields:
                    self.assertIn(field, item)
                self.assertIn(item["type"], ("string", "int", "float", "bool",
                                             "select", "json", "password"))
                items[item["key"]] = item
        self.assertEqual(items["ADMIN_PASSWORD"]["value"], "******")
        self.assertFalse(items["DB_CONN"]["editable"])
        self.assertIsInstance(items["PROXIES"]["value"], dict)
        # v3.1 新增分组与 JSON/接口开关配置项
        groups = {group["group"] for group in data["groups"]}
        for name in ("region", "anonymity", "api"):
            self.assertIn(name, groups)
        self.assertIsInstance(items["REGION_PROVIDERS"]["value"], list)
        self.assertIsInstance(items["ANONYMITY_URLS"]["value"], list)
        self.assertIsInstance(items["API_PORTAL_CUSTOM"]["value"], dict)
        self.assertIs(items["CHECK_USE_EXISTING_TYPES"]["value"], True)
        self.assertIs(items["API_GET_ENABLED"]["value"], True)

    def test_config_write_new_api_switch(self):
        self.login()
        data = self.api("/admin/api/config", "put",
                        json={"values": {"API_GET_ENABLED": False,
                                         "REGION_CACHE_DAYS": 0,
                                         "ANONYMITY_RECHECK_DAYS": 3}})
        self.assertIn("API_GET_ENABLED", data["data"]["updated"])
        self.assertFalse(ConfigHandler().get("API_GET_ENABLED"))
        self.assertEqual(self.client.get("/get/").status_code, 403)
        data = self.api("/admin/api/config/reset", "post",
                        json={"keys": ["API_GET_ENABLED", "REGION_CACHE_DAYS",
                                       "ANONYMITY_RECHECK_DAYS"]})
        self.assertIn("API_GET_ENABLED", data["data"]["reset"])
        self.assertEqual(self.client.get("/get/").status_code, 200)

    def test_config_write_effective_and_reset(self):
        self.login()
        data = self.api("/admin/api/config", "put",
                        json={"values": {"FETCH_INTERVAL": 240}})
        self.assertEqual(data["data"]["updated"], ["FETCH_INTERVAL"])
        self.assertEqual(data["data"]["restart_required"], [])
        self.assertRegex(data["data"]["effective_at"], TIME_RE)
        self.assertIn("配置已保存并生效", data["message"])
        self.assertEqual(ConfigHandler().get("FETCH_INTERVAL"), 240)
        data = self.api("/admin/api/config/reset", "post",
                        json={"keys": ["FETCH_INTERVAL"]})
        self.assertEqual(data["data"]["reset"], ["FETCH_INTERVAL"])
        self.assertEqual(ConfigHandler().get("FETCH_INTERVAL"), 120)

    def test_config_restart_required_flag(self):
        self.login()
        data = self.api("/admin/api/config", "put",
                        json={"values": {"LOG_LEVEL": "DEBUG"}})
        self.assertIn("LOG_LEVEL", data["data"]["restart_required"])
        self.assertIn("重启", data["message"])
        ConfigHandler().reset(["LOG_LEVEL"])

    def test_config_validation_errors(self):
        self.login()
        # 数值越界
        data = self.api("/admin/api/config", "put",
                        json={"values": {"FETCH_INTERVAL": 0}}, expected_status=400)
        self.assertEqual(data["code"], "invalid_config")
        self.assertIn("FETCH_INTERVAL", data["details"])
        # 只读项
        data = self.api("/admin/api/config", "put",
                        json={"values": {"DB_CONN": "redis://127.0.0.1:6379/4"}},
                        expected_status=400)
        self.assertEqual(data["code"], "invalid_config")
        self.assertIn("DB_CONN", data["details"])
        # 未知项
        data = self.api("/admin/api/config", "put",
                        json={"values": {"NOT_A_KEY": 1}}, expected_status=400)
        self.assertEqual(data["code"], "invalid_config")
        # 空 values
        data = self.api("/admin/api/config", "put",
                        json={"values": {}}, expected_status=400)
        self.assertEqual(data["code"], "invalid_config")
        # reset keys 类型错误
        data = self.api("/admin/api/config/reset", "post",
                        json={"keys": "FETCH_INTERVAL"}, expected_status=400)
        self.assertEqual(data["code"], "invalid_config")

    def test_config_reset_all(self):
        self.login()
        ConfigHandler().set_many({"FETCH_INTERVAL": 240, "MAX_FAIL_COUNT": 9})
        data = self.api("/admin/api/config/reset", "post", json={})
        self.assertIn("FETCH_INTERVAL", data["data"]["reset"])
        self.assertEqual(ConfigHandler().get("FETCH_INTERVAL"), 120)


class ProxyApiTest(AdminApiTestBase):
    def _seed(self):
        self.seed_proxy("1.2.3.4:8080", proxy_type=["http"], anonymous=2,
                        region="香港", source="srcA")
        self.seed_proxy("5.6.7.8:9090", proxy_type=["socks5"], anonymous=1,
                        region="台湾", source="srcB", fail_count=2, check_count=5)
        self.seed_proxy("9.9.9.9:7070", proxy_type=["http"], anonymous=0,
                        region="美国", source="srcA")

    def test_proxies_list_pagination_filters(self):
        self._seed()
        self.login()
        data = self.api("/admin/api/proxies?page=1&page_size=2")["data"]
        for field in ("total", "page", "page_size", "pages", "items"):
            self.assertIn(field, data)
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["page_size"], 2)
        self.assertEqual(data["pages"], 2)
        self.assertEqual(len(data["items"]), 2)
        for item in data["items"]:
            self.assertEqual(sorted(item.keys()), sorted(PROXIED_ITEM_FIELDS))
            self.assertIn("anonymous_time", item)
            self.assertIn("region_time", item)
        # 过滤
        self.assertEqual(self.api("/admin/api/proxies?type=socks5")["data"]["total"], 1)
        self.assertEqual(self.api("/admin/api/proxies?region=香港")["data"]["total"], 1)
        self.assertEqual(self.api("/admin/api/proxies?anonymous=2")["data"]["total"], 1)
        self.assertEqual(self.api("/admin/api/proxies?q=1.2.3")["data"]["total"], 1)
        # 分页大小限制
        data = self.api("/admin/api/proxies?page_size=999")["data"]
        self.assertEqual(data["page_size"], 200)
        data = self.api("/admin/api/proxies?page_size=0")["data"]
        self.assertEqual(data["page_size"], 1)
        # 排序
        data = self.api("/admin/api/proxies?sort=fail_count&order=desc")["data"]
        self.assertEqual(data["items"][0]["fail_count"], 2)

    def test_delete_proxy(self):
        self._seed()
        self.login()
        data = self.api("/admin/api/proxies/1.2.3.4%3A8080", "delete")
        self.assertEqual(data["data"]["deleted"], 1)
        self.assertEqual(self.api("/admin/api/proxies")["data"]["total"], 2)

    def test_clear_requires_confirm(self):
        self._seed()
        self.login()
        data = self.api("/admin/api/proxies/clear", "post", json={}, expected_status=400)
        self.assertEqual(data["code"], "confirm_required")
        self.assertEqual(self.api("/admin/api/proxies")["data"]["total"], 3)
        data = self.api("/admin/api/proxies/clear", "post", json={"confirm": "CLEAR"})
        self.assertEqual(data["message"], "代理池已清空")
        self.assertEqual(self.api("/admin/api/proxies")["data"]["total"], 0)

    def test_export_csv(self):
        self._seed()
        self.login()
        response = self.client.get("/admin/api/proxies/export?format=csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.headers.get("Content-Type", ""))
        self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
        self.assertTrue(response.data.startswith(b"\xef\xbb\xbf"), "CSV 缺少 UTF-8 BOM")
        text = response.data.decode("utf-8-sig")
        lines = text.splitlines()
        self.assertEqual(lines[0],
                         "proxy,proxy_type,region,anonymous,source,fail_count,"
                         "check_count,last_status,last_time")
        self.assertEqual(len(lines), 4)
        # 过滤后导出
        response = self.client.get("/admin/api/proxies/export?format=csv&type=socks5")
        self.assertEqual(len(response.data.decode("utf-8-sig").splitlines()), 2)

    def test_export_txt(self):
        self._seed()
        self.login()
        response = self.client.get("/admin/api/proxies/export?format=txt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response.headers.get("Content-Type", ""))
        lines = [line for line in response.get_data(as_text=True).splitlines() if line]
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertRegex(line, r":\d+$")

    def test_proxy_test_endpoint_is_mocked(self):
        self.login()
        fake_result = {
            "proxy": "1.2.3.4:8080", "valid": True,
            "proxy_type": ["http", "httptohttps"], "anonymous": 2,
            "region": "香港", "latency_ms": None, "error": "",
        }
        with mock.patch.object(admin_api, "_validate_proxy",
                               new=AsyncMock(return_value=fake_result)):
            data = self.api("/admin/api/proxies/test", "post",
                            json={"proxy": "1.2.3.4:8080"})
        self.assertTrue(data["data"]["valid"])
        self.assertEqual(data["data"]["proxy"], "1.2.3.4:8080")
        # 非法代理格式
        data = self.api("/admin/api/proxies/test", "post",
                        json={"proxy": "not-a-proxy"}, expected_status=400)
        self.assertEqual(data["code"], "invalid_param")


class ActionApiTest(AdminApiTestBase):
    def test_actions_scheduler_offline(self):
        self.login()
        for command in ("fetch", "check", "region-backfill", "anonymity-backfill"):
            with self.subTest(command=command):
                data = self.api("/admin/api/actions/%s" % command, "post",
                                expected_status=503)
                self.assertEqual(data["code"], "scheduler_offline")

    def test_actions_invalid_command(self):
        self.login()
        data = self.api("/admin/api/actions/drop", "post", expected_status=400)
        self.assertEqual(data["code"], "invalid_command")

    def test_actions_queued_when_scheduler_online(self):
        Stats().hb_set("scheduler", {"pid": 1, "jobs": []})
        self.login()
        data = self.api("/admin/api/actions/fetch", "post")
        task_id = data["data"]["task_id"]
        self.assertEqual(data["data"]["state"], "queued")
        self.assertTrue(task_id.startswith("cmd_"))
        self.assertIn("命令已下发", data["message"])
        # 同命令第二次下发去重
        data = self.api("/admin/api/actions/fetch", "post")
        self.assertTrue(data["data"].get("dedup"))
        self.assertEqual(data["data"]["task_id"], task_id)
        # 状态查询
        data = self.api("/admin/api/actions/status?task_id=%s" % task_id)["data"]
        for field in ("task_id", "command", "state", "created_at", "started_at",
                      "finished_at", "result", "error"):
            self.assertIn(field, data)
        self.assertEqual(data["state"], "queued")
        self.assertEqual(data["command"], "fetch")
        # 未知任务
        data = self.api("/admin/api/actions/status?task_id=cmd_missing",
                        expected_status=404)
        self.assertEqual(data["code"], "task_not_found")

    def test_actions_backfill_commands_queued(self):
        Stats().hb_set("scheduler", {"pid": 1, "jobs": []})
        self.login()
        # 下发响应沿用 URL 命令名（短横线）；状态接口返回调度器内部命令名（下划线）
        for command, expected in (("region-backfill", "region_backfill"),
                                  ("anonymity-backfill", "anonymity_backfill")):
            with self.subTest(command=command):
                data = self.api("/admin/api/actions/%s" % command, "post")
                self.assertEqual(data["data"]["state"], "queued")
                self.assertEqual(data["data"]["command"], command)
                task_id = data["data"]["task_id"]
                status = self.api(
                    "/admin/api/actions/status?task_id=%s" % task_id)["data"]
                self.assertEqual(status["command"], expected)
                self.assertEqual(status["state"], "queued")

    def test_actions_source_check_mocked(self):
        self.login()
        fake = mock.MagicMock()
        fake.return_value.start_async.return_value = {
            "task_id": "srcchk_1", "state": "running", "total": 2}
        with mock.patch.object(admin_api, "SourceChecker", fake):
            data = self.api("/admin/api/actions/source-check", "post")
        self.assertEqual(data["data"]["task_id"], "srcchk_1")
        self.assertEqual(data["data"]["state"], "running")
        fake2 = mock.MagicMock()
        fake2.return_value.start_async.side_effect = CheckRunning("srcchk_running")
        with mock.patch.object(admin_api, "SourceChecker", fake2):
            data = self.api("/admin/api/actions/source-check", "post",
                            expected_status=409)
        self.assertEqual(data["code"], "check_running")


class LogsApiTest(AdminApiTestBase):
    def test_logs_contract(self):
        self.login()
        data = self.api("/admin/api/logs?type=scheduler&lines=10")["data"]
        for field in ("files", "selected", "lines", "content", "truncated"):
            self.assertIn(field, data)
        self.assertEqual(data["selected"], "scheduler.log")
        self.assertEqual(data["lines"], 10)
        self.assertIsInstance(data["files"], list)
        self.assertIsInstance(data["content"], list)
        self.assertIsInstance(data["truncated"], bool)
        # 测试环境 INPUT_LOG_FILE=False，日志文件通常不存在：返回提示而非报错
        self.assertTrue(data["content"])

    def test_logs_lines_clamped(self):
        self.login()
        data = self.api("/admin/api/logs?type=scheduler&lines=0")["data"]
        self.assertEqual(data["lines"], 1)
        data = self.api("/admin/api/logs?type=scheduler&lines=99999")["data"]
        self.assertEqual(data["lines"], 2000)

    def test_logs_invalid_type_and_traversal(self):
        self.login()
        for log_type in ("../../etc/passwd", "..%2F..%2Fsetting", "unknown_type",
                         "scheduler/../../setting"):
            with self.subTest(log_type=log_type):
                data = self.api("/admin/api/logs?type=%s" % log_type, expected_status=400)
                self.assertEqual(data["code"], "invalid_param")

    def test_logs_keyword_special_characters(self):
        self.login()
        for keyword in (".*[", "中文关键字", "..", "%00", "a" * 300):
            with self.subTest(keyword=keyword):
                data = self.api("/admin/api/logs?type=scheduler&keyword=%s" % keyword)
                self.assertIsInstance(data["data"]["content"], list)


class HealthApiTest(AdminApiTestBase):
    def test_health_structure(self):
        self.login()
        data = self.api("/admin/api/health")["data"]
        for field in ("status", "redis", "scheduler", "server", "version",
                      "uptime_seconds"):
            self.assertIn(field, data)
        self.assertIn(data["status"], ("ok", "degraded"))
        self.assertIn("ok", data["redis"])
        self.assertIn("latency_ms", data["redis"])
        self.assertIn("online", data["scheduler"])
        self.assertIn("heartbeat_age", data["scheduler"])
        self.assertEqual(data["version"], APP_VERSION)
        self.assertIsInstance(data["uptime_seconds"], int)

    def test_health_ok_when_all_components_online(self):
        stats = Stats()
        stats.hb_set("server", {"uptime_seconds": 10})
        stats.hb_set("scheduler", {"pid": 1, "jobs": []})
        self.login()
        data = self.api("/admin/api/health")["data"]
        self.assertTrue(data["redis"]["ok"])
        self.assertTrue(data["scheduler"]["online"])
        self.assertEqual(data["status"], "ok")
        self.assertGreaterEqual(data["uptime_seconds"], 10)


class RedisFailureToleranceTest(AdminApiTestBase):
    """管理 API 在 Redis 故障时不应 500（依赖 Stats 的降级能力）。"""

    def test_overview_and_charts_and_health_tolerate_redis_failure(self):
        self.login()
        with mock.patch.object(Stats, "_get_store", staticmethod(lambda: None)), \
                mock.patch.object(Stats, "_get_redis", lambda self: None):
            data = self.api("/admin/api/overview")["data"]
            self.assertIn("pool", data)
            data = self.api("/admin/api/charts")["data"]
            self.assertIn("pool_trend", data)
            data = self.api("/admin/api/health")["data"]
            self.assertIn(data["status"], ("ok", "degraded"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
