# -*- coding: utf-8 -*-
"""API 门户与公共接口开关测试（api/portal.py + api/proxyApi.py，v3.1）

覆盖：
  - GET / 内容协商：Accept 含 text/html 返回门户 HTML，API 客户端返回 JSON（含旧版 url 列表）
  - GET /docs、/api/docs、GET /api/portal 的 HTML/JSON 结构与契约字段
  - API_PORTAL_ENABLED / API_PORTAL_TITLE / API_PORTAL_DESCRIPTION / API_PORTAL_CUSTOM
  - 14 个公共接口的 API_<KEY>_ENABLED 开关（关闭返回 403 api_disabled）
  - type 参数逗号多选过滤
"""

import json
import re
import unittest

import pp_test_support as support

support.configure_env()

from api import portal  # noqa: E402
from api.proxyApi import app  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from helper.proxy import Proxy  # noqa: E402

app.config["TESTING"] = True
HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9"}
JSON_HEADERS = {"Accept": "application/json"}


class PortalTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.client = app.test_client()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()

    def tearDown(self):
        try:
            self.conf.reset(None, updated_by="test-portal")
        finally:
            self.conf._invalidate_cache()
            support.flush_redis()

    def seed_proxy(self, proxy, proxy_type, **kwargs):
        return support.insert_proxy(proxy, proxy_type=proxy_type, **kwargs)


class IndexNegotiationTest(PortalTestBase):
    def test_json_client_gets_json(self):
        response = self.client.get("/", headers=JSON_HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/json", response.headers.get("Content-Type", ""))
        data = response.get_json()
        for field in ("url", "portal", "version"):
            self.assertIn(field, data)
        self.assertEqual(data["portal"], "/api/portal")
        self.assertEqual(data["version"], support.current_version())
        self.assertIsInstance(data["url"], list)
        self.assertTrue(any(entry.get("url") == "/get" for entry in data["url"]))

    def test_default_accept_gets_json(self):
        response = self.client.get("/")
        self.assertIn("application/json", response.headers.get("Content-Type", ""))
        self.assertIn("url", response.get_json())

    def test_wildcard_accept_gets_json(self):
        response = self.client.get("/", headers={"Accept": "*/*"})
        self.assertIn("application/json", response.headers.get("Content-Type", ""))

    def test_browser_accept_gets_html(self):
        response = self.client.get("/", headers=HTML_HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers.get("Content-Type", ""))
        self.assertIn(b"ProxyPool", response.data)
        # 门户页面内嵌后端下发的 JSON 元数据（script#portal-data）
        self.assertIn(b'id="portal-data"', response.data)
        match = re.search(r'id="portal-data"[^>]*>(.*?)</script>', response.get_data(as_text=True), re.S)
        self.assertIsNotNone(match)
        embedded = json.loads(match.group(1))
        self.assertEqual(len(embedded["endpoints"]), 14)

    def test_legacy_json_list_shape(self):
        data = self.client.get("/", headers=JSON_HEADERS).get_json()
        entry = [item for item in data["url"] if item.get("url") == "/get"][0]
        for field in ("url", "params", "desc", "method", "enabled"):
            self.assertIn(field, entry)
        self.assertEqual(entry["method"], "GET")
        self.assertTrue(entry["enabled"])

    def test_legacy_json_list_marks_disabled_endpoint(self):
        self.conf.set_many({"API_GET_ENABLED": False})
        data = self.client.get("/", headers=JSON_HEADERS).get_json()
        entry = [item for item in data["url"] if item.get("url") == "/get"][0]
        self.assertFalse(entry["enabled"])


class DocsAndPortalApiTest(PortalTestBase):
    def test_docs_html(self):
        for path in ("/docs", "/api/docs"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn("text/html", response.headers.get("Content-Type", ""))
                self.assertIn(b"ProxyPool", response.data)

    def test_api_portal_structure(self):
        response = self.client.get("/api/portal")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        for field in ("version", "title", "description", "generated_at",
                      "status", "endpoints", "links", "endpoint_groups"):
            self.assertIn(field, data)
        self.assertEqual(data["version"], support.current_version())
        self.assertEqual(len(portal.API_ENDPOINTS), 14)
        self.assertEqual(len(data["endpoints"]), 14)
        for field in ("key", "path", "method", "label", "description",
                      "params", "sample", "config_key", "enabled", "visible"):
            self.assertIn(field, data["endpoints"][0])
        for field in ("admin", "health", "metrics", "github"):
            self.assertIn(field, data["links"])
        self.assertEqual([group["title"] for group in data["endpoint_groups"]],
                         ["代理获取", "代理列表", "代理维护", "服务监控"])
        status = data["status"]
        for field in ("pool_size", "types", "anonymous", "scheduler_online",
                      "redis_ok", "sources_ok", "sources_total",
                      "fetched_total", "updated_at"):
            self.assertIn(field, status)

    def test_api_portal_config_keys_covered(self):
        data = self.client.get("/api/portal").get_json()
        keys = {endpoint["key"] for endpoint in data["endpoints"]}
        expected = {"GET", "GETTXT", "POP", "POPTXT", "ALL", "ALLTXT", "COUNT",
                    "STATS_ENDPOINT", "DELETE", "CLEARDB", "REFRESH", "VERSION",
                    "METRICS", "HEALTH"}
        self.assertEqual(keys, expected)
        for endpoint in data["endpoints"]:
            self.assertEqual(endpoint["config_key"],
                             "API_%s_ENABLED" % endpoint["key"])

    def test_portal_meta_override(self):
        self.conf.set_many({"API_PORTAL_TITLE": "自定义标题",
                            "API_PORTAL_DESCRIPTION": "自定义说明"})
        data = self.client.get("/api/portal").get_json()
        self.assertEqual(data["title"], "自定义标题")
        self.assertEqual(data["description"], "自定义说明")

    def test_portal_custom_override(self):
        self.conf.set_many({"API_PORTAL_CUSTOM": {
            "/get": {"label": "自定义获取代理", "description": "自定义说明",
                     "params": [{"name": "type", "description": "类型"}]},
        }})
        data = self.client.get("/api/portal").get_json()
        endpoint = [item for item in data["endpoints"] if item["key"] == "GET"][0]
        self.assertEqual(endpoint["label"], "自定义获取代理")
        self.assertEqual(endpoint["params"],
                         [{"name": "type", "description": "类型"}])

    def test_portal_custom_hide_endpoint(self):
        self.conf.set_many({"API_PORTAL_CUSTOM": {"/get": {"enabled": False}}})
        data = self.client.get("/api/portal").get_json()
        self.assertEqual(len(data["endpoints"]), 13)
        self.assertNotIn("GET", [item["key"] for item in data["endpoints"]])
        # 仅隐藏门户展示，不影响接口本身
        self.assertEqual(self.client.get("/get/").status_code, 200)

    def test_portal_disabled(self):
        self.conf.set_many({"API_PORTAL_ENABLED": False})
        response = self.client.get("/", headers=HTML_HEADERS)
        self.assertIn("application/json", response.headers.get("Content-Type", ""))
        data = response.get_json()
        self.assertEqual(data["url"][0].get("作者github"),
                         "https://github.com/jin-ting2520/proxy-pool-platform")
        self.assertEqual(len(data["url"]), 1)
        self.assertEqual(self.client.get("/docs").status_code, 404)
        response = self.client.get("/api/portal")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["code"], "portal_disabled")

    def test_portal_template_no_external_resources(self):
        path = support.PROJECT_ROOT + "/templates/api_portal.html"
        with open(path, "r", encoding="utf-8") as file_obj:
            html = file_obj.read()
        self.assertIsNone(re.search(r'<script[^>]+src="https?://', html))
        self.assertIsNone(re.search(r'<link[^>]+href="https?://', html))
        self.assertIn('id="portal-data"', html)
        self.assertIn("{{ portal_json", html)


class ApiSwitchTest(PortalTestBase):
    def test_all_switches_default_enabled(self):
        for endpoint in portal.API_ENDPOINTS:
            with self.subTest(key=endpoint["key"]):
                self.assertTrue(self.conf.get("API_%s_ENABLED" % endpoint["key"]))

    def test_get_switch_off_returns_403(self):
        self.conf.set_many({"API_GET_ENABLED": False})
        response = self.client.get("/get/")
        self.assertEqual(response.status_code, 403)
        data = response.get_json()
        self.assertEqual(data["code"], "api_disabled")
        self.assertIn("/get", data["error"])
        # 其它接口不受影响
        self.assertEqual(self.client.get("/all/").status_code, 200)
        # 门户元数据中该接口 enabled=false（前端渲染为「已关闭」）
        portal_data = self.client.get("/api/portal").get_json()
        endpoint = [item for item in portal_data["endpoints"] if item["key"] == "GET"][0]
        self.assertFalse(endpoint["enabled"])

    def test_other_switches_off(self):
        cases = [
            ("API_GETTXT_ENABLED", "/gettxt/"),
            ("API_POP_ENABLED", "/pop/"),
            ("API_POPTXT_ENABLED", "/poptxt/"),
            ("API_ALL_ENABLED", "/all/"),
            ("API_ALLTXT_ENABLED", "/alltxt/"),
            ("API_COUNT_ENABLED", "/count/"),
            ("API_STATS_ENDPOINT_ENABLED", "/stats/"),
            ("API_DELETE_ENABLED", "/delete/?proxy=1.2.3.4:80"),
            ("API_CLEARDB_ENABLED", "/cleardb/"),
            ("API_REFRESH_ENABLED", "/refresh/"),
            ("API_VERSION_ENABLED", "/version/"),
            ("API_METRICS_ENABLED", "/metrics"),
            ("API_HEALTH_ENABLED", "/health"),
        ]
        for key, path in cases:
            with self.subTest(key=key):
                self.conf.set_many({key: False})
                response = self.client.get(path)
                self.assertEqual(response.status_code, 403, path)
                self.assertEqual(response.get_json()["code"], "api_disabled")
                self.conf.reset([key])

    def test_switch_reopen(self):
        self.conf.set_many({"API_GET_ENABLED": False})
        self.assertEqual(self.client.get("/get/").status_code, 403)
        self.conf.reset(["API_GET_ENABLED"])
        self.assertEqual(self.client.get("/get/").status_code, 200)


class MultiTypeFilterTest(PortalTestBase):
    def setUp(self):
        super(MultiTypeFilterTest, self).setUp()
        self.seed_proxy("1.2.3.4:80", ["http"])
        self.seed_proxy("5.6.7.8:80", ["socks5"])
        self.seed_proxy("9.9.9.9:80", ["http", "httptohttps"])
        self.seed_proxy("10.0.0.1:80", ["socks4"])

    def _all(self, query):
        return sorted(item["proxy"] for item in
                      self.client.get("/all/?" + query).get_json())

    def test_single_type(self):
        self.assertEqual(self._all("type=http"), ["1.2.3.4:80", "9.9.9.9:80"])

    def test_multi_type(self):
        self.assertEqual(self._all("type=http,socks5"),
                         ["1.2.3.4:80", "5.6.7.8:80", "9.9.9.9:80"])
        self.assertEqual(self._all("type=socks4,socks5"),
                         ["10.0.0.1:80", "5.6.7.8:80"])

    def test_multi_type_with_spaces_and_case(self):
        self.assertEqual(self._all("type=%20HTTP%20,%20Socks5%20"),
                         ["1.2.3.4:80", "5.6.7.8:80", "9.9.9.9:80"])

    def test_multi_type_with_other_filters(self):
        self.seed_proxy("11.0.0.1:80", ["http"], region="香港", anonymous=2)
        result = self._all("type=http,socks5&region=香港")
        self.assertEqual(result, ["11.0.0.1:80"])

    def test_get_with_multi_type(self):
        for _ in range(10):
            data = self.client.get("/get/?type=socks4,socks5").get_json()
            self.assertIn(data["proxy"], ("5.6.7.8:80", "10.0.0.1:80"))

    def test_unknown_type_no_proxy(self):
        self.assertEqual(self._all("type=unknown"), [])
        data = self.client.get("/get/?type=unknown").get_json()
        self.assertEqual(data, {"code": 0, "src": "no proxy"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
