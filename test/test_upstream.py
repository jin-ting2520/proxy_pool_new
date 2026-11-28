# -*- coding: utf-8 -*-
"""上游代理健康检查测试（helper/upstream.py，v3.2.3）。"""

import json
import time
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

import helper.upstream as upstream  # noqa: E402
from db.kvStore import get_store  # noqa: E402


class FakeConf(object):
    def __init__(self, use_proxy=True, proxies=None):
        self.useProxy = use_proxy
        self.proxies = proxies if proxies is not None else {"http": "http://127.0.0.1:9",
                                                            "https": "http://127.0.0.1:9"}


def fake_response(status_code=200, content=b"ok"):
    response = mock.Mock()
    response.status_code = status_code
    response.content = content
    return response


class UpstreamCheckTest(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        upstream.invalidate_cache()

    def tearDown(self):
        upstream.invalidate_cache()
        support.flush_redis()

    def test_disabled_proxy_returns_available_without_request(self):
        with mock.patch.object(upstream, "ConfigHandler", return_value=FakeConf(False)), \
                mock.patch.object(upstream.requests, "get") as get:
            result = upstream.check_upstream(force=True)
        self.assertFalse(result["enabled"])
        self.assertTrue(result["ok"])
        get.assert_not_called()

    def test_ok_and_cache(self):
        with mock.patch.object(upstream, "ConfigHandler", return_value=FakeConf(True)), \
                mock.patch.object(upstream.requests, "get", return_value=fake_response(200)) as get:
            result = upstream.check_upstream()
        self.assertTrue(result["ok"])
        self.assertTrue(result["endpoint"])
        self.assertEqual(get.call_count, 1)
        # 缓存命中：不再发起请求
        with mock.patch.object(upstream, "ConfigHandler", return_value=FakeConf(True)), \
                mock.patch.object(upstream.requests, "get", side_effect=AssertionError("should not call")):
            cached = upstream.check_upstream()
        self.assertTrue(cached["ok"])
        self.assertEqual(cached["endpoint"], result["endpoint"])

    def test_proxy_502_marks_unavailable(self):
        with mock.patch.object(upstream, "ConfigHandler", return_value=FakeConf(True)), \
                mock.patch.object(upstream.requests, "get", return_value=fake_response(502)):
            result = upstream.check_upstream(force=True)
            self.assertFalse(upstream.upstream_available())
        self.assertFalse(result["ok"])
        self.assertIn("上游代理不可用", result["error"])

    def test_connection_error_marks_unavailable(self):
        with mock.patch.object(upstream, "ConfigHandler", return_value=FakeConf(True)), \
                mock.patch.object(upstream.requests, "get", side_effect=RuntimeError("boom")):
            result = upstream.check_upstream(force=True)
        self.assertFalse(result["ok"])
        self.assertIn("boom", result["error"])

    def test_missing_proxies_config(self):
        with mock.patch.object(upstream, "ConfigHandler", return_value=FakeConf(True, {})), \
                mock.patch.object(upstream.requests, "get") as get:
            result = upstream.check_upstream(force=True)
        self.assertFalse(result["ok"])
        self.assertIn("未配置", result["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
