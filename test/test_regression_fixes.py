# -*- coding: utf-8 -*-
"""回归测试：覆盖独立验证发现并已修复的缺陷
   Author :        jingting
   date：          2026/11/27

对应缺陷：
  P3-1 ConfigHandler.get(unknown_key, default) 返回 None
  P3-2 非法环境变量回退默认值但 get_source() 误报 env
  P3-3 内置源 updated_at 永远为空
  P3-4 headers 允许 CRLF 注入
  P3-5 修改管理密码后旧会话仍有效
  P3-6 CSV/Metrics Content-Type 重复 charset
  P3-7 ProxyHandler.putTotalProxyCount 必然 AttributeError
  P2-1 私网 URL 源在开关关闭后无法禁用/编辑
  P2-2 自定义源正则 ReDoS 与响应体大小
  P4   /admin/api/* 未匹配路由返回 JSON 404
"""

import time
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

from api.proxyApi import app  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from handler.proxyHandler import ProxyHandler  # noqa: E402
from handler.sourceHandler import SourceError, SourceHandler  # noqa: E402

VALID_REGEX = r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+"


def custom_payload(name="regression_source", **overrides):
    payload = {
        "name": name,
        "label": "回归测试源",
        "urls": ["https://example.com/proxies.txt"],
        "parser": "regex",
        "regex": VALID_REGEX,
        "category": "其他",
        "description": "",
        "enabled": True,
        "use_proxy": False,
        "interval": 0,
        "priority": 0,
        "headers": {},
    }
    payload.update(overrides)
    return payload


class RegressionTestBase(unittest.TestCase):
    def setUp(self):
        support.flush_redis()
        support.clear_login_failures()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()

    def tearDown(self):
        try:
            self.conf.reset(None, updated_by="test-teardown")
        except Exception:
            pass
        self.conf._invalidate_cache()
        support.clear_login_failures()


class ConfigRegressionTest(RegressionTestBase):
    def test_unknown_key_returns_caller_default(self):
        self.assertEqual(self.conf.get("NOT_A_REAL_KEY", "fallback"), "fallback")
        self.assertIsNone(self.conf.get("NOT_A_REAL_KEY"))

    def test_invalid_env_falls_back_to_default_and_source_is_default(self):
        with mock.patch.dict("os.environ", {"FETCH_INTERVAL": "not-a-number"}):
            self.conf._invalidate_cache()
            self.assertEqual(self.conf.get("FETCH_INTERVAL"), 480)
            self.assertEqual(self.conf.get_source("FETCH_INTERVAL"), "default")
        self.conf._invalidate_cache()

    def test_log_level_requires_restart(self):
        detail = self.conf.describe()
        items = {item["key"]: item for group in detail["groups"] for item in group["items"]}
        self.assertTrue(items["LOG_LEVEL"]["restart_required"])

    def test_password_change_invalidates_existing_session(self):
        client, csrf = support.new_admin_client()
        self.assertEqual(client.get("/admin/api/overview").status_code, 200)
        # 修改管理密码后，旧会话应立即失效
        self.conf.set_many({"ADMIN_PASSWORD": "NewPassw0rd!"}, updated_by="test")
        self.assertEqual(client.get("/admin/api/overview").status_code, 401)
        # 新密码可登录
        response = client.post("/admin/api/login",
                               json={"username": "admin", "password": "NewPassw0rd!"})
        self.assertEqual(response.status_code, 200)
        self.conf.reset(["ADMIN_PASSWORD"], updated_by="test")
        self.conf._invalidate_cache()


class SourceRegressionTest(RegressionTestBase):
    def test_headers_crlf_injection_rejected(self):
        handler = SourceHandler()
        with self.assertRaises(SourceError) as ctx:
            handler.add_source(custom_payload(headers={"X-Test": "ok\r\nInjected: evil"}))
        self.assertEqual(ctx.exception.field, "headers")

    def test_redos_regex_rejected(self):
        handler = SourceHandler()
        with self.assertRaises(SourceError) as ctx:
            handler.add_source(custom_payload(regex=r"(a+)+$"))
        self.assertEqual(ctx.exception.field, "regex")
        with self.assertRaises(SourceError):
            handler.add_source(custom_payload(regex="a" * 600))

    def test_private_url_source_not_locked_after_switch_off(self):
        handler = SourceHandler()
        support.set_config({"SOURCE_ALLOW_PRIVATE_URL": True})
        handler.add_source(custom_payload(name="private_source", urls=["http://127.0.0.1/data.txt"]))
        support.set_config({"SOURCE_ALLOW_PRIVATE_URL": False})
        # 开关关闭后，已有源仍可禁用、修改展示信息
        disabled = handler.set_enabled("private_source", False)
        self.assertFalse(disabled["enabled"])
        updated = handler.update_source("private_source", {"label": "改名"})
        self.assertEqual(updated["label"], "改名")
        handler.delete_source("private_source")

    def test_private_url_still_rejected_for_new_source(self):
        handler = SourceHandler()
        with self.assertRaises(SourceError) as ctx:
            handler.add_source(custom_payload(name="private_new", urls=["http://10.0.0.8/x.txt"]))
        self.assertEqual(ctx.exception.field, "urls")

    def test_builtin_source_updated_at_exposed(self):
        handler = SourceHandler()
        name = support.builtin_names()[0]
        record = handler.update_source(name, {"label": "改名-回归"})
        self.assertTrue(record["updated_at"])
        listed = {item["name"]: item for item in handler.list_sources(include_stats=False)}
        self.assertTrue(listed[name]["updated_at"])


class ApiRegressionTest(RegressionTestBase):
    def test_unmatched_admin_api_returns_json_404(self):
        client = app.test_client()
        response = client.get("/admin/api/this-route-does-not-exist")
        self.assertEqual(response.status_code, 404)
        payload = response.get_json()
        self.assertIsNotNone(payload)
        self.assertEqual(payload["code"], "not_found")

    def test_export_content_type_has_single_charset(self):
        client, _ = support.new_admin_client()
        response = client.get("/admin/api/proxies/export?format=csv")
        content_type = response.headers.get("Content-Type", "")
        self.assertIn("text/csv", content_type)
        self.assertEqual(content_type.count("charset="), 1, content_type)

    def test_metrics_content_type_has_single_charset(self):
        client = app.test_client()
        response = client.get("/metrics")
        content_type = response.headers.get("Content-Type", "")
        self.assertIn("text/plain", content_type)
        self.assertEqual(content_type.count("charset="), 1, content_type)


class HandlerRegressionTest(RegressionTestBase):
    def test_put_total_proxy_count_works(self):
        handler = ProxyHandler()
        handler.putTotalProxyCount({"total": 5, "srcA": 5})
        raw = handler.getProxyCount()
        self.assertIn('"total"', raw)
        self.assertEqual(handler.db.getCount()["total"], 0)


class SourceCheckerTimeoutTest(RegressionTestBase):
    def test_timeout_with_partial_data_marked_degraded(self):
        from handler.sourceHandler import SourceHandler as SH
        from helper.sourceChecker import SourceChecker

        def slow_fetcher():
            for index in range(100):
                time.sleep(0.2)
                yield "1.2.3.%d:8080" % (index % 250 + 1)

        support.set_config({"SOURCE_CHECK_TIMEOUT": 5})
        builtin_name = support.builtin_names()[0]
        with mock.patch.dict("os.environ", {"SOURCE_CHECK_TIMEOUT": "1"}):
            self.conf._invalidate_cache()
            with mock.patch.object(SH, "resolve_fetcher", return_value=slow_fetcher):
                result = SourceChecker().check_source(builtin_name, trigger="test")
        self.conf._invalidate_cache()
        self.assertEqual(result["status"], "degraded")
        self.assertGreater(result["count"], 0)
        self.assertIn("超时", result["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
