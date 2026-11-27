# -*- coding: utf-8 -*-
"""抓取源注册表测试（handler/sourceHandler.py + fetcher/sourceMeta.py）
   Author :        jingting
   date：          2026/11/27

覆盖：
  - 内置源列表完整性（17 个，且与 ProxyFetcher 实际方法、sourceMeta 一致）
  - 启用/禁用与 enabled_names 语义
  - 自定义源新增/重名/非法名称/非法 URL/非法正则/私网 URL 防护
  - 内置源只读字段保护、内置源删除保护
  - 自定义源更新/删除与统计清理
"""

import re
import unittest

import pp_test_support as support

support.configure_env()

from db.kvStore import get_store  # noqa: E402
from fetcher.sourceMeta import (  # noqa: E402
    BUILTIN_SOURCE_NAMES,
    BUILTIN_SOURCES,
    DEFAULT_SOURCE_INTERVAL,
    SOURCE_CATEGORIES,
)
from handler.configHandler import ConfigHandler  # noqa: E402
from handler.sourceHandler import (  # noqa: E402
    OVERRIDES_HASH,
    SOURCES_HASH,
    SourceError,
    SourceHandler,
)

VALID_REGEX = r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+"


def custom_payload(name="my_source_01", **overrides):
    payload = {
        "name": name,
        "label": "我的源",
        "urls": ["https://example.com/proxies.txt"],
        "parser": "regex",
        "regex": VALID_REGEX,
        "category": "其他",
        "description": "",
        "enabled": True,
        "use_proxy": False,
        "interval": 480,
        "priority": 0,
    }
    payload.update(overrides)
    return payload


class SourceManagerTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        from handler.sourceHandler import SourceHandler

        SourceHandler._invalidate_cache()
        self.handler = SourceHandler()
        self.conf = ConfigHandler()

    def tearDown(self):
        try:
            from handler.sourceHandler import SourceHandler

            SourceHandler._invalidate_cache()
        finally:
            support.flush_redis()


class BuiltinSourceTest(SourceManagerTestBase):
    def test_builtin_count_and_meta_consistency(self):
        self.assertEqual(len(BUILTIN_SOURCES), 17)
        self.assertEqual(len(BUILTIN_SOURCE_NAMES), 17)
        self.assertEqual(len(set(BUILTIN_SOURCE_NAMES)), 17)
        self.assertEqual(sorted(self.handler.builtin_names()), sorted(BUILTIN_SOURCE_NAMES))
        for meta in BUILTIN_SOURCES:
            self.assertEqual(meta["name"], meta["name"].strip())
            self.assertIn(meta["category"], SOURCE_CATEGORIES)
            self.assertTrue(meta["label"])
            self.assertTrue(meta["description"])

    def test_builtin_meta_matches_proxy_fetcher(self):
        from fetcher.proxyFetcher import ProxyFetcher

        for name in BUILTIN_SOURCE_NAMES:
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(ProxyFetcher, name, None)),
                                "内置源 %s 在 ProxyFetcher 中不存在" % name)

    def test_no_undiscovered_builtin_fetchers(self):
        # 若 ProxyFetcher 新增抓取方法但未登记 sourceMeta，此断言会失败
        self.assertEqual(SourceHandler.discover_builtin_methods(), [])

    def test_all_sources_default_shape(self):
        sources = self.handler.all_sources()
        self.assertEqual(len(sources), 17)
        for record in sources:
            with self.subTest(name=record["name"]):
                self.assertEqual(record["type"], "builtin")
                self.assertTrue(record["enabled"])
                self.assertEqual(record["parser"], "builtin")
                self.assertEqual(record["urls"], [])
                self.assertEqual(record["interval"], DEFAULT_SOURCE_INTERVAL)
                self.assertEqual(record["headers"], {})
                for field in ("name", "label", "category", "description",
                              "regex", "json_path", "use_proxy", "priority"):
                    self.assertIn(field, record)

    def test_enabled_names_by_default(self):
        enabled = self.handler.enabled_names()
        self.assertEqual(sorted(enabled), sorted(BUILTIN_SOURCE_NAMES))

    def test_toggle_builtin_source(self):
        record = self.handler.set_enabled("freeProxy01", False)
        self.assertFalse(record["enabled"])
        self.assertNotIn("freeProxy01", self.handler.enabled_names())
        self.assertEqual(self.handler.summary()["enabled"], 16)
        # 覆盖配置写入 Redis，重新构造 handler（新进程语义）后仍生效
        from handler.sourceHandler import SourceHandler

        SourceHandler._invalidate_cache()
        self.assertFalse(SourceHandler().get_source("freeProxy01")["enabled"])
        self.assertIsNotNone(get_store().hget(OVERRIDES_HASH, "freeProxy01"))
        SourceHandler().set_enabled("freeProxy01", True)
        SourceHandler._invalidate_cache()
        self.assertTrue(SourceHandler().get_source("freeProxy01")["enabled"])

    def test_update_builtin_display_fields(self):
        record = self.handler.update_source(
            "freeProxy02",
            {"label": "展示名", "description": "说明", "category": "国外",
             "interval": 30, "priority": 5, "enabled": False},
        )
        self.assertEqual(record["label"], "展示名")
        self.assertEqual(record["description"], "说明")
        self.assertEqual(record["category"], "国外")
        self.assertEqual(record["interval"], 30)
        self.assertEqual(record["priority"], 5)
        self.assertFalse(record["enabled"])
        self.assertEqual(record["type"], "builtin")
        # 内置源的覆盖配置带更新时间（源记录本身的 updated_at 字段为代码定义的默认值）
        override = get_store().hgetall_json(OVERRIDES_HASH)["freeProxy02"]
        self.assertRegex(override["updated_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(override["label"], "展示名")

    def test_update_builtin_readonly_fields_rejected(self):
        cases = [
            {"urls": ["https://example.com/x"]},
            {"regex": VALID_REGEX},
            {"parser": "regex"},
            {"json_path": "data.list"},
            {"headers": {"X": "1"}},
            {"use_proxy": True},
            {"name": "renamed"},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.update_source("freeProxy01", payload)
                self.assertEqual(ctx.exception.code, "builtin_readonly")

    def test_delete_builtin_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.delete_source("freeProxy01")
        self.assertEqual(ctx.exception.code, "builtin_readonly")
        self.assertIsNotNone(self.handler.get_source("freeProxy01"))


class CustomSourceTest(SourceManagerTestBase):
    def test_add_custom_source(self):
        record = self.handler.add_source(custom_payload())
        self.assertEqual(record["name"], "my_source_01")
        self.assertEqual(record["type"], "custom")
        self.assertEqual(record["urls"], ["https://example.com/proxies.txt"])
        self.assertEqual(record["parser"], "regex")
        self.assertTrue(record["enabled"])
        self.assertRegex(record["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(len(self.handler.all_sources()), 18)
        stats = self.handler.summary()
        self.assertEqual(stats["total"], 18)
        self.assertEqual(stats["custom"], 1)
        # 持久化在 Redis hash 中
        self.assertIsNotNone(get_store().hget(SOURCES_HASH, "my_source_01"))
        self.assertIn("my_source_01", self.handler.enabled_names())

    def test_add_duplicate_name_rejected(self):
        self.handler.add_source(custom_payload())
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload())
        self.assertEqual(ctx.exception.code, "source_exists")
        self.assertEqual(ctx.exception.field, "name")

    def test_add_name_conflicts_with_builtin(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload(name="freeProxy01"))
        self.assertEqual(ctx.exception.field, "name")

    def test_invalid_names_rejected(self):
        for name in ("ab", "1abc", "bad name", "bad-name", "a" * 33,
                     "名字", "", None, "freeProxy01", "ok\nname"):
            with self.subTest(name=name):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name=name))
                self.assertEqual(ctx.exception.field, "name", name)
        # 失败的名字不能污染 Redis
        self.assertEqual(get_store().hkeys(SOURCES_HASH), [])

    def test_invalid_urls_rejected(self):
        cases = [
            [],
            [""],
            ["ftp://example.com/x"],
            ["example.com/x"],
            ["https://example.com/" + "a" * 10] * 21,
            "not-a-list" and [123],
        ]
        for urls in cases:
            with self.subTest(urls=urls):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name="url_src", urls=urls))
                self.assertEqual(ctx.exception.field, "urls")

    def test_private_url_blocked_by_default(self):
        private_urls = [
            "http://127.0.0.1/proxies.txt",
            "http://localhost:8080/x",
            "http://10.1.2.3/x",
            "http://172.16.0.1/x",
            "http://192.168.1.1/x",
            "http://169.254.1.1/x",
            "http://[::1]/x",
            "http://0.0.0.0/x",
            "http://foo.local/x",
        ]
        for url in private_urls:
            with self.subTest(url=url):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name="priv_src", urls=[url]))
                self.assertEqual(ctx.exception.field, "urls")

    def test_private_url_allowed_when_configured(self):
        self.conf.set_many({"SOURCE_ALLOW_PRIVATE_URL": True})
        try:
            record = self.handler.add_source(
                custom_payload(name="priv_src", urls=["http://127.0.0.1/proxies.txt"]))
            self.assertEqual(record["urls"], ["http://127.0.0.1/proxies.txt"])
        finally:
            self.conf.reset(["SOURCE_ALLOW_PRIVATE_URL"])
            from handler.sourceHandler import SourceHandler

            SourceHandler._invalidate_cache()

    def test_invalid_regex_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload(name="re_src", regex="(unclosed"))
        self.assertEqual(ctx.exception.field, "regex")
        # 合法正则允许保存
        record = self.handler.add_source(custom_payload(name="re_src"))
        self.assertEqual(record["regex"], VALID_REGEX)

    def test_parser_json_allows_empty_regex(self):
        record = self.handler.add_source(
            custom_payload(name="json_src", parser="json", regex="", json_path="data.list"))
        self.assertEqual(record["parser"], "json")
        self.assertEqual(record["json_path"], "data.list")

    def test_parser_regex_requires_regex(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload(name="re_src", regex=""))
        self.assertEqual(ctx.exception.field, "regex")

    def test_invalid_parser_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload(name="p_src", parser="xml"))
        self.assertEqual(ctx.exception.field, "parser")

    def test_headers_validation_and_normalization(self):
        record = self.handler.add_source(
            custom_payload(name="hdr_src", headers={" X-Token ": "abc"}))
        self.assertEqual(record["headers"], {"X-Token": "abc"})
        for headers in ("not-json", {"A": 1}, {"A": "b", "C": None},
                        {("k",): "v"}):
            with self.subTest(headers=headers):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name="hdr2_src", headers=headers))
                self.assertEqual(ctx.exception.field, "headers")
        too_many = {"K%d" % i: "v" for i in range(21)}
        with self.assertRaises(SourceError):
            self.handler.add_source(custom_payload(name="hdr2_src", headers=too_many))

    def test_field_range_validation(self):
        cases = [
            ({"label": ""}, "label"),
            ({"label": "x" * 65}, "label"),
            ({"description": "x" * 257}, "description"),
            ({"category": "不存在"}, "category"),
            ({"enabled": "yes"}, "enabled"),
            ({"use_proxy": "no"}, "use_proxy"),
            ({"interval": -1}, "interval"),
            ({"interval": 10081}, "interval"),
            ({"priority": -101}, "priority"),
            ({"priority": 101}, "priority"),
        ]
        for overrides, field in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(**overrides))
                self.assertEqual(ctx.exception.field, field)

    def test_update_custom_source(self):
        self.handler.add_source(custom_payload())
        record = self.handler.update_source(
            "my_source_01",
            {"label": "新标签", "enabled": False, "interval": 60, "regex": r"[0-9]+"})
        self.assertEqual(record["label"], "新标签")
        self.assertFalse(record["enabled"])
        self.assertEqual(record["interval"], 60)
        self.assertEqual(record["regex"], r"[0-9]+")
        self.assertEqual(record["type"], "custom")
        self.assertNotIn("my_source_01", self.handler.enabled_names())

    def test_update_custom_invalid_regex_keeps_old_value(self):
        self.handler.add_source(custom_payload())
        with self.assertRaises(SourceError):
            self.handler.update_source("my_source_01", {"regex": "((("})
        self.assertEqual(self.handler.get_source("my_source_01")["regex"], VALID_REGEX)

    def test_update_missing_source_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.update_source("no_such_source", {"label": "x"})
        self.assertEqual(ctx.exception.code, "source_not_found")

    def test_delete_custom_source_removes_stats(self):
        from helper.stats import Stats

        self.handler.add_source(custom_payload())
        Stats().record_source_check("my_source_01", {
            "status": "ok", "count": 3, "valid": 3, "duration_ms": 10,
            "error": "", "samples": ["1.2.3.4:80"], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1.0, "label": "我的源",
        })
        self.assertIsNotNone(Stats().source_stat("my_source_01"))
        self.assertTrue(self.handler.delete_source("my_source_01"))
        self.assertIsNone(self.handler.get_source("my_source_01"))
        self.assertIsNone(Stats().source_stat("my_source_01"))
        self.assertEqual(self.handler.summary()["custom"], 0)

    def test_delete_missing_custom_source(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.delete_source("no_such_source")
        self.assertEqual(ctx.exception.code, "source_not_found")

    def test_non_dict_payload_rejected(self):
        with self.assertRaises(SourceError):
            self.handler.add_source(["not", "a", "dict"])
        with self.assertRaises(SourceError):
            self.handler.add_source("string payload")
        with self.assertRaises(SourceError):
            self.handler.update_source("freeProxy01", None)

    def test_enabled_names_semantics(self):
        self.handler.add_source(custom_payload(name="custom_on", enabled=True))
        self.handler.add_source(custom_payload(name="custom_off", enabled=False))
        self.handler.set_enabled("freeProxy03", False)
        enabled = self.handler.enabled_names()
        self.assertIn("custom_on", enabled)
        self.assertNotIn("custom_off", enabled)
        self.assertNotIn("freeProxy03", enabled)
        # 自定义源缺少 urls（数据被人工改坏）时不应进入抓取列表
        get_store().hset_json(SOURCES_HASH, "broken_src", {
            "name": "broken_src", "type": "custom", "enabled": True,
            "label": "坏源", "urls": [], "parser": "regex", "regex": "x",
        })
        from handler.sourceHandler import SourceHandler

        SourceHandler._invalidate_cache()
        self.assertNotIn("broken_src", self.handler.enabled_names())

    def test_summary_status_counts(self):
        from helper.stats import Stats

        self.assertEqual(self.handler.summary()["unknown"], 17)
        Stats().record_source_check("freeProxy01", {
            "status": "ok", "count": 10, "valid": 10, "duration_ms": 1,
            "error": "", "samples": [], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1.0,
        })
        Stats().record_source_check("freeProxy02", {
            "status": "fail", "count": 0, "valid": 0, "duration_ms": 1,
            "error": "x", "samples": [], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1.0,
        })
        summary = self.handler.summary()
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(summary["fail"], 1)
        self.assertEqual(summary["unknown"], 15)
        self.assertEqual(summary["last_check"], "2026-11-27 17:00:00")

    def test_list_sources_stats_contract(self):
        from helper.stats import Stats

        Stats().record_source_check("freeProxy01", {
            "status": "degraded", "count": 5, "valid": 1, "duration_ms": 8,
            "error": "格式合法数不足", "samples": [], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1.0, "label": "站大爷",
        })
        sources = self.handler.list_sources()
        first = [s for s in sources if s["name"] == "freeProxy01"][0]
        stats = first["stats"]
        for field in ("status", "last_check", "count", "valid", "duration_ms",
                      "error", "consecutive_failures", "check_count",
                      "success_rate", "last_ok"):
            self.assertIn(field, stats)
        self.assertEqual(stats["status"], "degraded")
        self.assertEqual(stats["count"], 5)
        self.assertEqual(stats["valid"], 1)

    def test_resolve_fetcher(self):
        builtin = self.handler.resolve_fetcher("freeProxy01")
        self.assertTrue(callable(builtin))
        self.handler.add_source(custom_payload(name="dyn_src"))
        # 不调用：只验证解析结果为可调用对象（调用会访问外网）
        self.assertTrue(callable(self.handler.resolve_fetcher("dyn_src")))
        with self.assertRaises(SourceError) as ctx:
            self.handler.resolve_fetcher("no_such_source")
        self.assertEqual(ctx.exception.code, "source_not_found")

    def test_source_type_and_get_source(self):
        self.assertEqual(self.handler.source_type("freeProxy01"), "builtin")
        self.assertIsNone(self.handler.source_type("no_such_source"))
        self.handler.add_source(custom_payload())
        self.assertEqual(self.handler.source_type("my_source_01"), "custom")
        record = self.handler.get_source("my_source_01")
        self.assertIsNotNone(record)
        # 返回值是副本：修改不影响注册表
        record["label"] = "被改坏"
        self.assertEqual(self.handler.get_source("my_source_01")["label"], "我的源")


if __name__ == "__main__":
    unittest.main(verbosity=2)
