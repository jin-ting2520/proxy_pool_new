# -*- coding: utf-8 -*-
"""运行期配置中心测试（handler/configHandler.py）
   Author :        jingting
   date：          2026/11/27

覆盖：
  - 三层优先级：运行期配置 > 环境变量 > setting.py 默认值
  - set_many 校验（类型/范围/只读/密码脱敏/未知键/原子性）
  - 热更新、reset、describe() 契约结构与 unicode
  - 非法环境变量回退默认值
"""

import json
import os
import unittest

import pp_test_support as support

support.configure_env()

from db.kvStore import PREFIX, get_store  # noqa: E402
from handler.configHandler import (  # noqa: E402
    CONFIG_HASH_KEY,
    CONFIG_META_KEY,
    CONFIG_SCHEMA,
    ConfigError,
    ConfigHandler,
    ConfigValidationError,
    GROUP_LABELS,
)

ENV_KEYS = ("FETCH_INTERVAL", "USE_PROXY", "PROXIES", "WORKERS_NUMBER",
            "SOURCE_CHECK_TIMEOUT", "HTTP_URL", "ADMIN_ALLOW_IPS")

# describe() 契约要求每个配置项必须包含的字段（docs/ADMIN_API.md §5.1）
ITEM_FIELDS = ["key", "label", "type", "value", "default", "description",
               "editable", "restart_required", "min", "max", "options", "unit"]


class ConfigTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self._saved_env = {key: os.environ.get(key) for key in ENV_KEYS}
        self.conf = ConfigHandler()
        ConfigHandler._runtime_cache = (0.0, {})

    def tearDown(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        ConfigHandler._runtime_cache = (0.0, {})
        support.flush_redis()

    def _set_env(self, key, value):
        os.environ[key] = value
        ConfigHandler._runtime_cache = (0.0, {})
        self.conf._invalidate_cache()


class PriorityTest(ConfigTestBase):
    def test_default_layer(self):
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)
        self.assertEqual(self.conf.get_source("FETCH_INTERVAL"), "default")
        self.assertEqual(self.conf.get("TIMEZONE"), "Asia/Shanghai")
        self.assertTrue(self.conf.get("ADMIN_ENABLED"))

    def test_env_layer_overrides_default(self):
        self._set_env("FETCH_INTERVAL", "123")
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 123)
        self.assertEqual(self.conf.get_source("FETCH_INTERVAL"), "env")
        # 布尔/JSON 环境变量同样解析为目标类型
        self._set_env("USE_PROXY", "0")
        self.assertIs(self.conf.get("USE_PROXY"), False)
        self._set_env("PROXIES", '{"http": "http://1.2.3.4:8080"}')
        self.assertEqual(self.conf.get("PROXIES"), {"http": "http://1.2.3.4:8080"})

    def test_runtime_layer_overrides_env(self):
        self._set_env("FETCH_INTERVAL", "123")
        self.conf.set_many({"FETCH_INTERVAL": 456})
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 456)
        self.assertEqual(self.conf.get_source("FETCH_INTERVAL"), "runtime")
        # 运行期配置持久化在约定的 Redis hash 中（JSON 编码）
        raw = get_store().hgetall(CONFIG_HASH_KEY)
        self.assertIn("FETCH_INTERVAL", raw)
        self.assertEqual(json.loads(raw["FETCH_INTERVAL"]), 456)
        self.assertIn("updated_at", get_store().hgetall(CONFIG_META_KEY))

    def test_reset_falls_back_to_env_then_default(self):
        self._set_env("FETCH_INTERVAL", "123")
        self.conf.set_many({"FETCH_INTERVAL": 456})
        self.conf.reset(["FETCH_INTERVAL"])
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 123)
        self.assertEqual(self.conf.get_source("FETCH_INTERVAL"), "env")
        os.environ.pop("FETCH_INTERVAL", None)
        self.conf._invalidate_cache()
        self.conf.reset(["FETCH_INTERVAL"])
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)
        self.assertEqual(self.conf.get_source("FETCH_INTERVAL"), "default")

    def test_hot_update_visible_to_other_instance(self):
        self.conf.set_many({"FETCH_INTERVAL": 333})
        # ConfigHandler 为进程级单例；模拟其它调用方重新取实例/清缓存后仍能读到新值
        ConfigHandler._runtime_cache = (0.0, {})
        other = ConfigHandler()
        self.assertIs(other, self.conf)
        self.assertEqual(other.get("FETCH_INTERVAL"), 333)
        self.assertEqual(other.fetchInterval, 333)

    def test_runtime_value_in_redis_is_effective_for_new_process_cache(self):
        # 直接写 Redis（模拟其它 worker 的修改），本进程缓存失效后即可见
        store = get_store()
        store.hset(CONFIG_HASH_KEY, mapping={"FETCH_INTERVAL": "222"})
        self.conf._invalidate_cache()
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 222)
        self.assertEqual(self.conf.get_source("FETCH_INTERVAL"), "runtime")


class ValidationTest(ConfigTestBase):
    def test_unknown_key_rejected(self):
        with self.assertRaises(ConfigValidationError) as ctx:
            self.conf.set_many({"NOT_A_REAL_KEY": 1})
        self.assertIn("NOT_A_REAL_KEY", ctx.exception.errors)

    def test_empty_values_rejected(self):
        with self.assertRaises(ConfigValidationError):
            self.conf.set_many({})
        with self.assertRaises(ConfigValidationError):
            self.conf.set_many(None)

    def test_type_and_range_validation(self):
        cases = [
            ({"FETCH_INTERVAL": "abc"}, "FETCH_INTERVAL"),
            ({"FETCH_INTERVAL": 0}, "FETCH_INTERVAL"),
            ({"FETCH_INTERVAL": 10081}, "FETCH_INTERVAL"),
            ({"SOURCE_CHECK_TIMEOUT": 3}, "SOURCE_CHECK_TIMEOUT"),
            ({"LOG_LEVEL": "TRACE"}, "LOG_LEVEL"),
            ({"PROXIES": {"http": "not-a-url"}}, "PROXIES"),
            ({"PROXIES": [1, 2]}, "PROXIES"),
            ({"ADMIN_PASSWORD": "123"}, "ADMIN_PASSWORD"),
            ({"ADMIN_ALLOW_IPS": "not-an-ip"}, "ADMIN_ALLOW_IPS"),
            ({"HTTP_URL": "ftp://example.com"}, "HTTP_URL"),
            ({"USE_PROXY": "maybe"}, "USE_PROXY"),
        ]
        for values, expected_key in cases:
            with self.subTest(values=values):
                with self.assertRaises(ConfigValidationError) as ctx:
                    self.conf.set_many(values)
                self.assertIn(expected_key, ctx.exception.errors)

    def test_readonly_keys_rejected(self):
        for key in ("DB_CONN", "TABLE_NAME", "HOST", "PORT"):
            with self.subTest(key=key):
                with self.assertRaises(ConfigValidationError) as ctx:
                    self.conf.set_many({key: "x"})
                self.assertIn(key, ctx.exception.errors)

    def test_restart_required_but_editable(self):
        updated, restart = self.conf.set_many({"LOG_LEVEL": "DEBUG", "SERVER_WORKERS": 2})
        self.assertEqual(sorted(updated), ["LOG_LEVEL", "SERVER_WORKERS"])
        self.assertEqual(sorted(restart), ["LOG_LEVEL", "SERVER_WORKERS"])
        # 值已生效但标记需要重启
        self.assertEqual(self.conf.get("LOG_LEVEL"), "DEBUG")

    def test_atomicity_all_or_nothing(self):
        with self.assertRaises(ConfigValidationError):
            self.conf.set_many({"FETCH_INTERVAL": 300, "NOT_A_REAL_KEY": 1})
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)
        self.assertEqual(get_store().hgetall(CONFIG_HASH_KEY), {})

    def test_success_returns_updated_and_restart(self):
        updated, restart = self.conf.set_many({"FETCH_INTERVAL": 240})
        self.assertEqual(updated, ["FETCH_INTERVAL"])
        self.assertEqual(restart, [])
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 240)

    def test_password_mask_is_ignored(self):
        updated, restart = self.conf.set_many({"ADMIN_PASSWORD": "******"})
        self.assertEqual(updated, [])
        self.assertEqual(restart, [])
        # 真实密码未被写成星号
        self.assertEqual(self.conf.get("ADMIN_PASSWORD"), support.TEST_PASSWORD)

    def test_valid_password_update(self):
        updated, _ = self.conf.set_many({"ADMIN_PASSWORD": "newpass123"})
        self.assertEqual(updated, ["ADMIN_PASSWORD"])
        self.assertEqual(self.conf.get("ADMIN_PASSWORD"), "newpass123")


class DescribeTest(ConfigTestBase):
    def test_groups_and_item_contract(self):
        data = self.conf.describe()
        support.require_keys(self, data, ["groups", "updated_at", "updated_by"], "describe")
        groups = data["groups"]
        self.assertIsInstance(groups, list)
        self.assertTrue(groups)
        seen_keys = []
        for group in groups:
            support.require_keys(self, group, ["group", "label", "items"], "describe.group")
            self.assertEqual(group["label"], GROUP_LABELS.get(group["group"], group["group"]))
            self.assertIsInstance(group["items"], list)
            for item in group["items"]:
                self.assertIsInstance(item, dict)
                support.require_keys(self, item, ITEM_FIELDS, "describe.item")
                self.assertIn(item["type"], ("string", "int", "float", "bool",
                                             "select", "json", "password"))
                seen_keys.append(item["key"])
        self.assertEqual(sorted(seen_keys), sorted(i["key"] for i in CONFIG_SCHEMA))

    def test_secret_values_masked(self):
        items = self._items()
        for key in ("ADMIN_PASSWORD", "DB_CONN"):
            self.assertEqual(items[key]["value"], "******", key)
            self.assertEqual(items[key]["default"], "******", key)
        self.assertEqual(items["ADMIN_PASSWORD"]["type"], "password")

    def test_editable_and_restart_flags(self):
        items = self._items()
        self.assertFalse(items["DB_CONN"]["editable"])
        self.assertTrue(items["DB_CONN"]["restart_required"])
        self.assertTrue(items["FETCH_INTERVAL"]["editable"])
        self.assertFalse(items["FETCH_INTERVAL"]["restart_required"])
        self.assertEqual(items["FETCH_INTERVAL"]["min"], 1)
        self.assertEqual(items["FETCH_INTERVAL"]["max"], 10080)
        self.assertEqual(items["LOG_LEVEL"]["options"],
                         ["DEBUG", "INFO", "WARNING", "ERROR"])

    def test_json_value_is_decoded_not_string(self):
        items = self._items()
        self.assertIsInstance(items["PROXIES"]["value"], dict)
        self.assertEqual(items["PROXIES"]["type"], "json")

    def test_unicode_and_source_field(self):
        data = self.conf.describe()
        text = json.dumps(data, ensure_ascii=False)
        self.assertIn("抓取间隔(分钟)", text)
        items = self._items()
        self.assertIn(items["FETCH_INTERVAL"]["source"], ("default", "env", "runtime"))
        self.assertIsInstance(items["FETCH_INTERVAL"]["description"], str)

    def test_updated_meta_after_set(self):
        self.conf.set_many({"FETCH_INTERVAL": 300}, updated_by="tester")
        data = self.conf.describe()
        self.assertEqual(data["updated_by"], "tester")
        self.assertRegex(data["updated_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

    def _items(self):
        data = self.conf.describe()
        return {item["key"]: item for group in data["groups"] for item in group["items"]}


class ResetTest(ConfigTestBase):
    def test_reset_single_key(self):
        self.conf.set_many({"FETCH_INTERVAL": 300, "MAX_FAIL_COUNT": 9})
        reset = self.conf.reset(["FETCH_INTERVAL"])
        self.assertEqual(reset, ["FETCH_INTERVAL"])
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)
        self.assertEqual(self.conf.get("MAX_FAIL_COUNT"), 9)

    def test_reset_all_keys(self):
        self.conf.set_many({"FETCH_INTERVAL": 300, "MAX_FAIL_COUNT": 9})
        reset = self.conf.reset()
        self.assertIn("FETCH_INTERVAL", reset)
        self.assertIn("MAX_FAIL_COUNT", reset)
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)
        self.assertEqual(self.conf.get("MAX_FAIL_COUNT"), 3)
        self.assertEqual(get_store().hgetall(CONFIG_HASH_KEY), {})

    def test_reset_ignores_unknown_and_readonly(self):
        reset = self.conf.reset(["NOT_A_REAL_KEY", "DB_CONN", "HOST", "FETCH_INTERVAL"])
        self.assertEqual(reset, ["FETCH_INTERVAL"])

    def test_reset_accepts_single_string(self):
        self.conf.set_many({"FETCH_INTERVAL": 300})
        reset = self.conf.reset("FETCH_INTERVAL")
        self.assertEqual(reset, ["FETCH_INTERVAL"])
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)


class EnvFallbackTest(ConfigTestBase):
    def test_invalid_int_env_falls_back_to_default(self):
        self._set_env("FETCH_INTERVAL", "not-an-int")
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)

    def test_invalid_bool_env_falls_back_to_default(self):
        self._set_env("USE_PROXY", "perhaps")
        self.assertIs(self.conf.get("USE_PROXY"), True)  # setting.py 默认 True

    def test_invalid_json_env_falls_back_to_default(self):
        self._set_env("PROXIES", "{broken json")
        self.assertEqual(self.conf.get("PROXIES"),
                         {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})

    def test_runtime_skips_invalid_stored_value(self):
        # Redis 中被人工写坏的运行期值不应让进程崩溃，回退环境变量/默认值
        get_store().hset(CONFIG_HASH_KEY, mapping={"FETCH_INTERVAL": json.dumps("bad")})
        self.conf._invalidate_cache()
        self.assertEqual(self.conf.get("FETCH_INTERVAL"), 120)

    def test_snapshot_covers_schema(self):
        snapshot = self.conf.snapshot()
        self.assertEqual(sorted(snapshot.keys()), sorted(i["key"] for i in CONFIG_SCHEMA))

    def test_attribute_alias_and_unknown_attribute(self):
        self.assertEqual(self.conf.fetchInterval, self.conf.get("FETCH_INTERVAL"))
        self.assertEqual(self.conf.serverPort, 5010)
        self.assertEqual(self.conf.dbConn, get_store().db_conn)
        with self.assertRaises(AttributeError):
            getattr(self.conf, "definitely_not_a_config")

    def test_get_unknown_key_does_not_raise(self):
        # 未知 key 应返回调用方传入的 default（P3-1 已修复）
        self.assertEqual(self.conf.get("NOT_A_REAL_KEY", "fallback"), "fallback")
        self.assertIsNone(self.conf.get("NOT_A_REAL_KEY"))


class V34ValidatorUrlsTest(unittest.TestCase):
    """v3.4.0：HTTP/HTTPS 校验地址列表。"""

    def setUp(self):
        self.redis = support.flush_redis()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()

    def tearDown(self):
        try:
            self.conf.reset(None, updated_by="test-v34")
        finally:
            self.conf._invalidate_cache()
            support.flush_redis()

    def test_schema_has_check_url_lists(self):
        keys = {item["key"]: item for item in CONFIG_SCHEMA}
        self.assertIn("HTTP_CHECK_URLS", keys)
        self.assertIn("HTTPS_CHECK_URLS", keys)

    def test_default_lists(self):
        http_urls = self.conf.httpCheckUrls
        https_urls = self.conf.httpsCheckUrls
        self.assertIsInstance(http_urls, list)
        self.assertGreaterEqual(len(http_urls), 2)
        self.assertTrue(all(str(url).startswith("http") for url in http_urls))
        self.assertGreaterEqual(len(https_urls), 2)
        self.assertTrue(all(str(url).startswith("http") for url in https_urls))

    def test_set_and_validate_url_lists(self):
        urls = ["http://www.baidu.com", "http://httpbin.org/ip"]
        self.conf.set_many({"HTTP_CHECK_URLS": urls}, updated_by="test")
        self.assertEqual(self.conf.httpCheckUrls, urls)
        with self.assertRaises(ConfigError):
            self.conf.set_many({"HTTPS_CHECK_URLS": ["ftp://bad"]}, updated_by="test")
        with self.assertRaises(ConfigError):
            self.conf.set_many({"HTTP_CHECK_URLS": "not-array"}, updated_by="test")


class V31ConfigTest(ConfigTestBase):
    """v3.1 新增配置分组：地区查询 / 匿名检测 / API 门户与接口开关。"""

    NEW_GROUPS = ("region", "anonymity", "api")

    def _items(self):
        data = self.conf.describe()
        return {item["key"]: item for group in data["groups"] for item in group["items"]}

    def test_new_groups_present(self):
        data = self.conf.describe()
        groups = {group["group"]: group for group in data["groups"]}
        for name in self.NEW_GROUPS:
            with self.subTest(group=name):
                self.assertIn(name, groups)
                self.assertEqual(groups[name]["label"], GROUP_LABELS[name])
                self.assertTrue(groups[name]["items"])

    def test_new_item_types_and_ranges(self):
        items = self._items()
        expected = {
            "FETCH_SOURCE_CONCURRENCY": ("int", 1, 20),
            "FETCH_MAX_PROXIES_PER_SOURCE": ("int", 0, 1000000),
            "CHECK_USE_EXISTING_TYPES": ("bool", None, None),
            "REGION_TIMEOUT": ("int", 2, 60),
            "REGION_CACHE_DAYS": ("int", 0, 365),
            "REGION_BACKFILL_INTERVAL": ("int", 1, 1440),
            "ANONYMITY_TIMEOUT": ("int", 1, 60),
            "ANONYMITY_RECHECK_DAYS": ("int", 0, 365),
            "ANONYMITY_BACKFILL_BATCH": ("int", 1, 2000),
            "API_PORTAL_ENABLED": ("bool", None, None),
            "API_PORTAL_TITLE": ("string", None, None),
            "API_PORTAL_CUSTOM": ("json", None, None),
            "API_GET_ENABLED": ("bool", None, None),
        }
        schema_groups = {item["key"]: item.get("group") for item in CONFIG_SCHEMA}
        for key, (value_type, minimum, maximum) in expected.items():
            with self.subTest(key=key):
                self.assertIn(key, items)
                self.assertEqual(items[key]["type"], value_type)
                self.assertEqual(items[key]["min"], minimum)
                self.assertEqual(items[key]["max"], maximum)
                self.assertIn(schema_groups[key], ("source", "validator", "region",
                                                   "anonymity", "api"))

    def test_json_defaults_decoded(self):
        items = self._items()
        for key in ("REGION_PROVIDERS", "ANONYMITY_URLS", "API_PORTAL_CUSTOM"):
            with self.subTest(key=key):
                self.assertEqual(items[key]["type"], "json")
                self.assertIsInstance(items[key]["value"], (list, dict))
        self.assertIsInstance(items[key], dict)
        self.assertTrue(items["REGION_PROVIDERS"]["value"])
        self.assertTrue(items["ANONYMITY_URLS"]["value"])
        self.assertIsInstance(items["ANONYMITY_URLS"]["value"], list)
        for url in items["ANONYMITY_URLS"]["value"]:
            self.assertTrue(str(url).startswith(("http://", "https://")))

    def test_default_switch_values(self):
        items = self._items()
        self.assertIs(items["CHECK_USE_EXISTING_TYPES"]["value"], True)
        self.assertIs(items["API_PORTAL_ENABLED"]["value"], True)
        self.assertIs(items["API_GET_ENABLED"]["value"], True)
        self.assertIs(items["REGION_BACKFILL_ENABLED"]["value"], True)
        self.assertIs(items["ANONYMITY_BACKFILL_ENABLED"]["value"], True)
        self.assertEqual(items["REGION_CACHE_DAYS"]["value"], 30)
        self.assertEqual(items["ANONYMITY_RECHECK_DAYS"]["value"], 7)

    def test_all_public_api_switches_exist(self):
        from api.portal import API_ENDPOINTS

        items = self._items()
        for endpoint in API_ENDPOINTS:
            key = "API_%s_ENABLED" % endpoint["key"]
            with self.subTest(key=key):
                self.assertIn(key, items)
                self.assertEqual(items[key]["type"], "bool")
                self.assertIs(items[key]["value"], True)

    def test_valid_writes(self):
        updated, restart = self.conf.set_many({
            "CHECK_USE_EXISTING_TYPES": False,
            "REGION_CACHE_DAYS": 0,
            "REGION_PROVIDERS": [{"name": "baidu", "type": "baidu", "enabled": True}],
            "ANONYMITY_URLS": ["http://echo.example/ip"],
            "API_GET_ENABLED": False,
            "API_PORTAL_CUSTOM": {"/get": {"label": "自定义"}},
        })
        self.assertEqual(sorted(updated), sorted([
            "CHECK_USE_EXISTING_TYPES", "REGION_CACHE_DAYS", "REGION_PROVIDERS",
            "ANONYMITY_URLS", "API_GET_ENABLED", "API_PORTAL_CUSTOM",
        ]))
        self.assertEqual(restart, [])
        self.assertFalse(self.conf.get("CHECK_USE_EXISTING_TYPES"))
        self.assertFalse(self.conf.get("API_GET_ENABLED"))
        self.assertEqual(self.conf.get("REGION_PROVIDERS")[0]["type"], "baidu")
        self.assertEqual(self.conf.get("ANONYMITY_URLS"), ["http://echo.example/ip"])
        self.conf.reset(["CHECK_USE_EXISTING_TYPES", "REGION_CACHE_DAYS",
                         "REGION_PROVIDERS", "ANONYMITY_URLS", "API_GET_ENABLED",
                         "API_PORTAL_CUSTOM"])
        self.assertEqual(self.conf.get("REGION_CACHE_DAYS"), 30)
        self.assertTrue(self.conf.get("API_GET_ENABLED"))

    def test_invalid_values(self):
        cases = [
            ({"REGION_PROVIDERS": []}, "REGION_PROVIDERS"),
            ({"REGION_PROVIDERS": "not-json"}, "REGION_PROVIDERS"),
            ({"REGION_PROVIDERS": [{"type": "baidu"}] * 11}, "REGION_PROVIDERS"),
            ({"REGION_PROVIDERS": [{"name": "x", "type": "unknown"}]}, "REGION_PROVIDERS"),
            ({"ANONYMITY_URLS": []}, "ANONYMITY_URLS"),
            ({"ANONYMITY_URLS": ["ftp://x"]}, "ANONYMITY_URLS"),
            ({"ANONYMITY_URLS": ["http://x"] * 11}, "ANONYMITY_URLS"),
            ({"API_PORTAL_CUSTOM": [1, 2]}, "API_PORTAL_CUSTOM"),
            ({"API_PORTAL_CUSTOM": {"get": {"label": "x"}}}, "API_PORTAL_CUSTOM"),
            ({"API_PORTAL_CUSTOM": {"/get": "bad"}}, "API_PORTAL_CUSTOM"),
            ({"API_GET_ENABLED": "maybe"}, "API_GET_ENABLED"),
            ({"REGION_TIMEOUT": 1}, "REGION_TIMEOUT"),
            ({"ANONYMITY_RECHECK_DAYS": 366}, "ANONYMITY_RECHECK_DAYS"),
            ({"FETCH_SOURCE_CONCURRENCY": 0}, "FETCH_SOURCE_CONCURRENCY"),
            ({"CHECK_USE_EXISTING_TYPES": "sometimes"}, "CHECK_USE_EXISTING_TYPES"),
        ]
        for values, expected_key in cases:
            with self.subTest(values=values):
                with self.assertRaises(ConfigValidationError) as ctx:
                    self.conf.set_many(values)
                self.assertIn(expected_key, ctx.exception.errors)

    def test_atomicity_of_new_keys(self):
        with self.assertRaises(ConfigValidationError):
            self.conf.set_many({"REGION_TIMEOUT": 10, "ANONYMITY_URLS": []})
        self.assertEqual(self.conf.get("REGION_TIMEOUT"), 8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
