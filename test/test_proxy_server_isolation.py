# -*- coding: utf-8 -*-
"""网关隔离测试：百度/Google 可用性测试仅属于代理服务器页面/网关，默认代理池不受影响。"""

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(relative):
    with open(os.path.join(ROOT, relative), encoding="utf-8") as handle:
        return handle.read()


class GatewaySearchIsolationTest(unittest.TestCase):
    def test_search_test_config_only_used_by_gateway(self):
        gateway = read("helper/proxy_server.py")
        self.assertIn("PROXY_SERVER_SEARCH_TEST_URLS", read("handler/configHandler.py"))
        self.assertIn("proxyServerSearchTestUrls", gateway)
        for relative in ("helper/check.py", "helper/validator.py", "helper/fetch.py",
                         "api/proxyApi.py", "helper/scheduler.py"):
            source = read(relative)
            self.assertNotIn("PROXY_SERVER_SEARCH_TEST_URLS", source, relative)
            self.assertNotIn("proxyServerSearchTestUrls", source, relative)
            self.assertNotIn("search_ok", source, relative)

    def test_search_config_belongs_to_proxy_server_group(self):
        from handler.configHandler import CONFIG_SCHEMA
        item = next(x for x in CONFIG_SCHEMA if x["key"] == "PROXY_SERVER_SEARCH_TEST_URLS")
        self.assertEqual(item["group"], "proxy_server")

    def test_default_pool_check_uses_generic_targets_only(self):
        import setting
        self.assertTrue(setting.HTTP_CHECK_URLS)
        self.assertTrue(setting.HTTPS_CHECK_URLS)
        self.assertNotEqual(setting.HTTP_CHECK_URLS, setting.PROXY_SERVER_SEARCH_TEST_URLS)
        self.assertNotEqual(setting.HTTPS_CHECK_URLS, setting.PROXY_SERVER_SEARCH_TEST_URLS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
