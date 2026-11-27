# -*- coding: utf-8 -*-
"""公共代理 API 测试（api/proxyApi.py）
   Author :        jingting
   date：          2026/11/27

契约依据：docs/ADMIN_API.md §8 + 旧版公共接口兼容性要求
覆盖：
  - /、/get、/gettxt、/pop、/poptxt、/all、/alltxt、/count、/stats、/version
  - /delete、/cleardb 与 PUBLIC_WRITE_ENABLED 写开关（含管理会话例外）
  - /health（正常 / Redis 故障 503）、/metrics（Prometheus 文本）
  - 空池 no proxy 行为与过滤参数
"""

import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

import api.proxyApi as proxy_api  # noqa: E402
from api.proxyApi import app  # noqa: E402
from fetcher.sourceMeta import BUILTIN_SOURCES  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from handler.proxyHandler import ProxyHandler  # noqa: E402
from helper.stats import Stats  # noqa: E402

app.config["TESTING"] = True

APP_VERSION = support.current_version()
BUILTIN_COUNT = len(BUILTIN_SOURCES)
NO_PROXY_BODY = {"code": 0, "src": "no proxy"}


class PublicApiTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.client = app.test_client()

    def tearDown(self):
        support.flush_redis()

    def seed(self, proxy, **kwargs):
        return support.insert_proxy(proxy, **kwargs)

    def seed_fetched_total(self, total=100):
        ProxyHandler().db.putTotalProxyCount({"total": total, "srcA": total})

    def get(self, path, **kwargs):
        return self.client.get(path, **kwargs)


class IndexAndEmptyPoolTest(PublicApiTestBase):
    def test_index(self):
        response = self.get("/")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        for field in ("url", "portal", "version"):
            self.assertIn(field, data)
        self.assertIsInstance(data["url"], list)
        self.assertTrue(any(entry.get("url") == "/get" for entry in data["url"]))
        self.assertEqual(data["portal"], "/api/portal")
        self.assertEqual(data["version"], APP_VERSION)

    def test_slashless_paths_redirect_to_slash(self):
        for path in ("/get", "/gettxt", "/pop", "/all", "/alltxt", "/count",
                     "/stats", "/delete", "/cleardb", "/version", "/refresh"):
            with self.subTest(path=path):
                response = self.get(path)
                self.assertIn(response.status_code, (301, 308))
                self.assertTrue(response.headers["Location"].endswith(path + "/"))
                followed = self.get(path, follow_redirects=True)
                self.assertEqual(followed.status_code, 200)

    def test_empty_pool_no_proxy(self):
        for path in ("/get/", "/gettxt/", "/pop/", "/poptxt/"):
            with self.subTest(path=path):
                response = self.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json(), NO_PROXY_BODY)
        self.assertEqual(self.get("/all/").get_json(), [])
        self.assertEqual(self.get("/alltxt/").get_data(as_text=True), "")

    def test_empty_count_and_stats(self):
        data = self.get("/count/").get_json()
        for field in ("proxy_type", "source", "count"):
            self.assertIn(field, data)
        self.assertEqual(data["proxy_type"], {})
        self.assertEqual(data["source"], {})
        data = self.get("/stats/").get_json()
        for field in ("proxy_type", "source", "count", "anonymous", "region_top",
                      "total", "fetched_total", "alive_rate", "fetch_time",
                      "updated_at", "source_health"):
            self.assertIn(field, data)
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["source_health"]["total"], BUILTIN_COUNT)
        self.assertEqual(data["source_health"]["builtin"], BUILTIN_COUNT)


class ProxyQueryTest(PublicApiTestBase):
    def setUp(self):
        super(ProxyQueryTest, self).setUp()
        self.seed("1.2.3.4:8080", proxy_type=["http", "httptohttps"],
                  anonymous=2, region="香港", source="srcA")
        self.seed("5.6.7.8:9090", proxy_type=["socks5"], anonymous=1,
                  region="台湾", source="srcA/srcB")

    def test_get_returns_proxy_dict(self):
        data = self.get("/get/").get_json()
        self.assertIn("proxy", data)
        self.assertIn(data["proxy"], ("1.2.3.4:8080", "5.6.7.8:9090"))
        for field in ("proxy_type", "anonymous", "source", "region",
                      "fail_count", "check_count", "last_status", "last_time"):
            self.assertIn(field, data)

    def test_gettxt_returns_plain_text(self):
        response = self.get("/gettxt/")
        self.assertEqual(response.status_code, 200)
        text = response.get_data(as_text=True)
        self.assertIn(text, ("1.2.3.4:8080", "5.6.7.8:9090"))
        self.assertNotIn("{", text)

    def test_get_with_filters(self):
        for _ in range(5):
            data = self.get("/get/?type=socks5").get_json()
            self.assertEqual(data["proxy"], "5.6.7.8:9090")
        data = self.get("/get/?type=http&region=香港&anonymous=2").get_json()
        self.assertEqual(data["proxy"], "1.2.3.4:8080")

    def test_all_and_alltxt(self):
        proxies = self.get("/all/").get_json()
        self.assertEqual(len(proxies), 2)
        self.assertEqual({item["proxy"] for item in proxies},
                         {"1.2.3.4:8080", "5.6.7.8:9090"})
        text = self.get("/alltxt/").get_data(as_text=True)
        self.assertEqual(set(text.splitlines()), {"1.2.3.4:8080", "5.6.7.8:9090"})
        socks = self.get("/all/?type=socks5").get_json()
        self.assertEqual([item["proxy"] for item in socks], ["5.6.7.8:9090"])

    def test_pop_returns_and_deletes(self):
        data = self.get("/pop/").get_json()
        self.assertIn(data["proxy"], ("1.2.3.4:8080", "5.6.7.8:9090"))
        remaining = self.get("/all/").get_json()
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(remaining[0]["proxy"], data["proxy"])

    def test_poptxt_returns_and_deletes(self):
        text = self.get("/poptxt/").get_data(as_text=True)
        self.assertIn(text, ("1.2.3.4:8080", "5.6.7.8:9090"))
        self.assertEqual(len(self.get("/all/").get_json()), 1)

    def test_count_data_with_fetch_total(self):
        self.seed_fetched_total(100)
        proxy_api._count_cache.update({"ts": 0.0, "data": None})
        data = self.get("/count/").get_json()
        self.assertEqual(data["count"], "2/100 存活率：2.00%")
        self.assertEqual(data["proxy_type"], {"http": 1, "httptohttps": 1, "socks5": 1})
        # proxyCount 中未登记 srcB 的抓取量 -> 分母按 0 处理
        self.assertEqual(data["source"], {"srcA": "2/100 存活率：2.00%",
                                          "srcB": "1/0 存活率：0.00%"})
        stats = self.get("/stats/").get_json()
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["fetched_total"], 100)
        self.assertAlmostEqual(stats["alive_rate"], 2.0, places=2)
        self.assertEqual(stats["anonymous"], {"2": 1, "1": 1})
        self.assertEqual({item["name"] for item in stats["region_top"]},
                         {"香港", "台湾"})

    def test_delete_public_write(self):
        self.assertEqual(ConfigHandler().get("PUBLIC_WRITE_ENABLED"), True)
        data = self.get("/delete/?proxy=1.2.3.4:8080").get_json()
        self.assertEqual(data["code"], 0)
        self.assertEqual(data["src"], 1)
        self.assertEqual(len(self.get("/all/").get_json()), 1)
        data = self.get("/delete/").get_json()
        self.assertEqual(data["src"], "missing proxy param")

    def test_cleardb_public_write(self):
        data = self.get("/cleardb/").get_json()
        self.assertEqual(data["code"], 0)
        self.assertEqual(data["src"], 1)
        self.assertEqual(self.get("/all/").get_json(), [])

    def test_public_write_disabled_blocks_writes(self):
        ConfigHandler().set_many({"PUBLIC_WRITE_ENABLED": False})
        try:
            response = self.get("/delete/?proxy=1.2.3.4:8080")
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.get_json()["code"], 0)
            response = self.get("/cleardb/")
            self.assertEqual(response.status_code, 403)
            # 数据未被删除
            self.assertEqual(len(self.get("/all/").get_json()), 2)
        finally:
            ConfigHandler().reset(["PUBLIC_WRITE_ENABLED"])
            proxy_api._count_cache.update({"ts": 0.0, "data": None})

    def test_public_write_disabled_allows_admin_session(self):
        support.admin_login(self.client)
        ConfigHandler().set_many({"PUBLIC_WRITE_ENABLED": False})
        try:
            response = self.get("/delete/?proxy=1.2.3.4:8080")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["src"], 1)
        finally:
            ConfigHandler().reset(["PUBLIC_WRITE_ENABLED"])
            proxy_api._count_cache.update({"ts": 0.0, "data": None})
            self.client.get("/admin/api/session")

    def test_refresh_compat(self):
        response = self.get("/refresh/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), "success")


class HealthAndMetricsTest(PublicApiTestBase):
    def test_version(self):
        data = self.get("/version/").get_json()
        self.assertEqual(data["version"], APP_VERSION)
        self.assertIn("started_at", data)
        self.assertIsInstance(data["uptime_seconds"], int)

    def test_health_degraded_but_redis_ok(self):
        response = self.get("/health")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        for field in ("status", "version", "time", "redis", "pool_size",
                      "scheduler", "scheduler_heartbeat_age"):
            self.assertIn(field, data)
        self.assertTrue(data["redis"])
        self.assertFalse(data["scheduler"])
        self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["version"], APP_VERSION)
        self.assertEqual(self.get("/health/").status_code, 200)

    def test_health_ok_when_pool_and_scheduler_ready(self):
        self.seed("1.2.3.4:8080")
        stats = Stats()
        stats.hb_set("scheduler", {"pid": 1, "jobs": []})
        proxy_api._count_cache.update({"ts": 0.0, "data": None})
        data = self.get("/health").get_json()
        self.assertEqual(data["status"], "ok")
        self.assertTrue(data["scheduler"])
        self.assertEqual(data["pool_size"], 1)
        self.assertLess(data["scheduler_heartbeat_age"], 60)

    def test_health_redis_down_returns_503(self):
        with mock.patch("db.kvStore.get_store", side_effect=RuntimeError("redis down")):
            response = self.get("/health")
        self.assertEqual(response.status_code, 503)
        data = response.get_json()
        self.assertEqual(data["status"], "error")
        self.assertFalse(data["redis"])

    def test_metrics_prometheus_text(self):
        self.seed("1.2.3.4:8080", proxy_type=["http"])
        Stats().hb_set("scheduler", {"pid": 1, "jobs": []})
        proxy_api._count_cache.update({"ts": 0.0, "data": None})
        response = self.get("/metrics")
        self.assertEqual(response.status_code, 200)
        content_type = response.headers.get("Content-Type", "")
        self.assertIn("version=0.0.4", content_type)
        # v3.1 修复：charset 参数只出现一次
        self.assertEqual(content_type.count("charset="), 1, content_type)
        text = response.get_data(as_text=True)
        self.assertIn("# HELP proxy_pool_size", text)
        self.assertIn("# TYPE proxy_pool_size gauge", text)
        self.assertIn("proxy_pool_size 1", text)
        self.assertIn("proxy_pool_redis_up 1", text)
        self.assertIn("proxy_pool_scheduler_heartbeat_age_seconds", text)
        self.assertIn("proxy_pool_api_requests_total", text)
        for line in text.splitlines():
            if line and not line.startswith("#"):
                self.assertRegex(line, r"^[a-zA-Z_][a-zA-Z0-9_]*(\{[^}]*\})? -?\d+(\.\d+)?$")

    def test_api_requests_are_tracked(self):
        Stats().flush_api()
        with Stats()._api_lock:
            Stats()._api_buf = Stats()._empty_api_buffer()
        self.get("/get/")
        Stats().flush_api()
        totals = Stats().api_totals()
        self.assertGreaterEqual(totals["requests_total"], 1)
        self.assertGreaterEqual(totals["by_path"].get("/get/", 0), 1)
        self.assertEqual(totals["errors_total"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
