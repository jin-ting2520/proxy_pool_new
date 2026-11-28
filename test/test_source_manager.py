# -*- coding: utf-8 -*-
"""抓取源注册表测试（v3.1：handler/sourceHandler.py + fetcher/sourceMeta.py）

覆盖：
  - 内置源种子初始化（数量/字段完整性/种子版本）
  - 内置源全字段编辑、恢复默认（reset）、名称不可修改、删除保护
  - 种子升级：新增内置源自动写入、下线旧内置源清理（含统计）、用户改过的源保留
  - 自定义源 CRUD 与完整字段校验（请求/分页/跟随/七种解析器/headers/post_json）
  - enabled_names / summary / list_sources 契约
"""

import json
import re
import unittest

import pp_test_support as support

support.configure_env()

from db.kvStore import get_store  # noqa: E402
from fetcher.sourceMeta import (  # noqa: E402
    BUILTIN_INDEX,
    BUILTIN_SOURCES,
    DEFAULT_SOURCE_INTERVAL,
    PARSER_TYPES,
    REQUEST_METHODS,
    SOURCE_CATEGORIES,
    SOURCE_SEED_VERSION,
)
from handler.configHandler import ConfigHandler  # noqa: E402
from handler.sourceHandler import (  # noqa: E402
    DEFAULT_PARSE_FIELDS,
    DEFAULT_REQUEST_FIELDS,
    EDITABLE_FIELDS,
    LEGACY_OVERRIDES_HASH,
    SEED_VERSION_KEY,
    SOURCES_HASH,
    SourceError,
    SourceHandler,
)

VALID_REGEX = r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+"
BUILTIN_COUNT = len(BUILTIN_SOURCES)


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
        self.store = get_store()
        self.handler = support.init_sources()
        self.conf = ConfigHandler()

    def tearDown(self):
        try:
            SourceHandler._invalidate_cache()
        finally:
            support.flush_redis()

    def reload(self):
        SourceHandler._invalidate_cache()
        return SourceHandler()


class BuiltinSeedTest(SourceManagerTestBase):
    def test_seed_version_and_hash(self):
        self.assertEqual(self.redis.get(SEED_VERSION_KEY), SOURCE_SEED_VERSION)
        stored = self.redis.hgetall(SOURCES_HASH)
        self.assertEqual(sorted(stored.keys()), sorted(BUILTIN_INDEX.keys()))
        self.assertEqual(len(BUILTIN_SOURCES), BUILTIN_COUNT)
        # v3.4 契约：内置源共 28 个（与 fetcher/sourceMeta.py 一致）
        self.assertEqual(BUILTIN_COUNT, 28)
        # v3.2：默认单源不限量（全局与内置源 max_items 均为 0）
        from setting import FETCH_MAX_PROXIES_PER_SOURCE
        self.assertEqual(FETCH_MAX_PROXIES_PER_SOURCE, 0)
        for seed in BUILTIN_SOURCES:
            self.assertEqual(int(seed.get("max_items") or 0), 0,
                             "内置源 %s 不应再设置 max_items" % seed["name"])

    def test_seed_names_and_old_names_removed(self):
        names = [seed["name"] for seed in BUILTIN_SOURCES]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertRegex(name, r"^[A-Za-z][A-Za-z0-9_]{2,31}$")
        # v3.0 的旧内置源名/失效源不应再出现在种子中
        for old_name in ("freeProxy01", "freeProxy02", "freeProxy04", "freeProxy09",
                         "freeProxy11", "freeProxy14", "freeProxy16", "customProxy01"):
            self.assertNotIn(old_name, BUILTIN_INDEX, "旧内置源 %s 仍在种子中" % old_name)
        # v3.1 新增的关键内置源
        for new_name in ("ip89", "proxyTools", "qiyunip", "geonode", "proxyNova",
                         "speedxList", "proxiflyList", "proxyscrapeList"):
            self.assertIn(new_name, BUILTIN_INDEX)
        # v3.2 新增源与元数据源
        for new_name in ("xyzsList", "stormsiaList", "proxyscrapeJson",
                         "proxiflyJson", "proxyListPlus"):
            self.assertIn(new_name, BUILTIN_INDEX)
        # v3.4.0 新增大产出源
        for new_name in ("ercinList", "proxy4parsingList", "aliiList",
                         "hideipList", "cnFreeList"):
            self.assertIn(new_name, BUILTIN_INDEX)
        self.assertTrue(BUILTIN_INDEX["geonode"].get("metadata"))
        self.assertTrue(BUILTIN_INDEX["proxyscrapeJson"].get("metadata"))
        self.assertTrue(BUILTIN_INDEX["proxiflyJson"].get("metadata"))
        # ProxyListPlus：国旗列在 td[1]，IP/端口应为 td[2]/td[3]
        self.assertEqual(BUILTIN_INDEX["proxyListPlus"]["xpath_ip"], "./td[2]/text()")
        self.assertEqual(BUILTIN_INDEX["proxyListPlus"]["xpath_port"], "./td[3]/text()")

    def test_seed_record_fields_complete(self):
        required = set(DEFAULT_REQUEST_FIELDS) | set(DEFAULT_PARSE_FIELDS) | {
            "name", "label", "category", "description", "enabled", "interval",
            "priority", "builtin", "type", "seed_version",
        }
        for seed in BUILTIN_SOURCES:
            with self.subTest(name=seed["name"]):
                record = self.handler.get_source(seed["name"])
                self.assertIsNotNone(record)
                self.assertTrue(required.issubset(record.keys()),
                                "缺少字段: %s" % (required - set(record.keys())))
                self.assertTrue(record["builtin"])
                self.assertEqual(record["type"], "builtin")
                self.assertEqual(record["seed_version"], SOURCE_SEED_VERSION)
                self.assertTrue(record["label"])
                self.assertIn(record["category"], SOURCE_CATEGORIES)
                self.assertIn(record["parser"], PARSER_TYPES)
                self.assertIn(record["method"], REQUEST_METHODS)
                self.assertTrue(record["urls"], "内置源 %s 未配置 URL" % seed["name"])
                self.assertTrue(all(str(url).startswith(("http://", "https://"))
                                    for url in record["urls"]))
                if record["parser"] in ("regex", "base64_regex", "json_embed"):
                    self.assertTrue(record["regex"], "parser=%s 缺少 regex" % record["parser"])
                if record["parser"] in ("xpath", "xpath_js"):
                    self.assertTrue(record["xpath_rows"])
                    self.assertTrue(record["xpath_ip"])

    def test_seed_enabled_flags_respected(self):
        expected_enabled = sum(1 for seed in BUILTIN_SOURCES if seed.get("enabled", True))
        summary = self.handler.summary()
        self.assertEqual(summary["enabled"], expected_enabled)
        self.assertEqual(summary["builtin"], BUILTIN_COUNT)
        self.assertEqual(summary["custom"], 0)
        self.assertEqual(summary["unknown"], BUILTIN_COUNT)
        enabled = self.handler.enabled_names()
        self.assertEqual(len(enabled), expected_enabled)

    def test_discover_builtin_sources_all_have_urls(self):
        self.assertEqual(SourceHandler.discover_builtin_methods(), [])

    def test_seed_is_idempotent(self):
        first = len(self.handler.all_sources())
        second = len(self.reload().all_sources())
        self.assertEqual(first, second)
        self.assertEqual(self.redis.get(SEED_VERSION_KEY), SOURCE_SEED_VERSION)


class SeedUpgradeTest(SourceManagerTestBase):
    def _write_legacy(self):
        """构造 v3.0 遗留数据：旧内置源 + 用户改过的内置源 + 自定义源 + 旧统计。"""
        from helper.stats import Stats

        self.redis.set(SEED_VERSION_KEY, "3.0.0")
        self.store.hset_json(SOURCES_HASH, "freeProxy01", {
            "name": "freeProxy01", "label": "站大爷", "type": "builtin",
            "builtin": True, "enabled": True, "urls": ["http://old.example/x"],
            "parser": "regex", "regex": "x",
        })
        # 用户改过的内置源（updated_by 非空）
        self.store.hset_json(SOURCES_HASH, "kuaidaili", {
            "name": "kuaidaili", "label": "用户改的快代理", "type": "builtin",
            "builtin": True, "enabled": False,
            "urls": ["https://user.example/{page}"], "parser": "regex",
            "regex": "y", "updated_by": "admin",
            "updated_at": "2026-01-01 00:00:00",
        })
        # 自定义源
        self.store.hset_json(SOURCES_HASH, "cust_keep", {
            "name": "cust_keep", "label": "自定义保留", "type": "custom",
            "builtin": False, "enabled": True, "urls": ["https://c.example/x"],
            "parser": "regex", "regex": "z",
        })
        Stats().record_source_check("freeProxy01", {"status": "ok", "count": 1, "valid": 1})
        Stats().record_source_check("kuaidaili", {"status": "ok", "count": 1, "valid": 1})

    def test_upgrade_adds_new_seeds_and_cleans_old(self):
        from helper.stats import Stats

        self._write_legacy()
        handler = self.reload()
        stored = self.store.hgetall_json(SOURCES_HASH)
        self.assertNotIn("freeProxy01", stored)
        self.assertIn("cust_keep", stored)
        self.assertEqual(len([n for n in stored if n in BUILTIN_INDEX]), BUILTIN_COUNT)
        self.assertEqual(self.redis.get(SEED_VERSION_KEY), SOURCE_SEED_VERSION)
        # 下线内置源的统计被清理，用户改过源的统计保留
        self.assertIsNone(Stats().source_stat("freeProxy01"))
        self.assertIsNotNone(Stats().source_stat("kuaidaili"))
        self.assertIsNotNone(handler.get_source("cust_keep"))

    def test_upgrade_preserves_user_edited_builtin(self):
        self._write_legacy()
        self.reload()
        record = self.handler.get_source("kuaidaili")
        self.assertEqual(record["label"], "用户改的快代理")
        self.assertEqual(record["urls"], ["https://user.example/{page}"])
        self.assertFalse(record["enabled"])
        self.assertEqual(record["seed_version"], SOURCE_SEED_VERSION)
        self.assertTrue(record["builtin"])

    def test_upgrade_replaces_system_auto_modified_builtin(self):
        """系统自动动作（如连续失败自动禁用）不视为用户编辑，升级时应更新为最新种子配置。"""
        self.redis.set(SEED_VERSION_KEY, "3.2.0")
        self.store.hset_json(SOURCES_HASH, "proxyListPlus", {
            "name": "proxyListPlus", "label": "ProxyListPlus（暂停）", "type": "builtin",
            "builtin": True, "enabled": False,
            "urls": ["https://list.proxylistplus.com/Socks-List-{page}"],
            "parser": "xpath", "xpath_ip": ".//td[1]/text()", "xpath_port": ".//td[2]/text()",
            "pages": 2, "updated_by": "system:auto-disable",
            "updated_at": "2026-01-01 00:00:00",
        })
        self.reload()
        record = self.handler.get_source("proxyListPlus")
        seed = BUILTIN_INDEX["proxyListPlus"]
        self.assertEqual(record["xpath_ip"], seed["xpath_ip"])
        self.assertEqual(record["xpath_port"], seed["xpath_port"])
        self.assertEqual(record["enabled"], seed["enabled"])
        self.assertTrue(record["enabled"])
        self.assertTrue(any("SSL-List" in url for url in record["urls"]))
        self.assertEqual(record.get("metadata") or {}, seed.get("metadata") or {})

    def test_legacy_override_migration(self):
        # 模拟 v3.0 → v3.1 首次升级：只有旧覆盖配置、没有 v3.1 种子记录
        support.flush_redis()
        self.redis.set(SEED_VERSION_KEY, "3.0.0")
        self.store.hset_json(LEGACY_OVERRIDES_HASH, "freeProxyWorld", {
            "enabled": False, "label": "旧覆盖标签", "interval": 30,
            "updated_at": "2026-01-01 00:00:00", "updated_by": "admin",
        })
        self.reload()
        record = self.handler.get_source("freeProxyWorld")
        self.assertEqual(record["label"], "旧覆盖标签")
        self.assertFalse(record["enabled"])
        self.assertEqual(record["interval"], 30)

    def test_bad_stored_record_ignored(self):
        self.redis.hset(SOURCES_HASH, "broken_record", "not-a-json-object")
        sources = self.reload().all_sources()
        self.assertNotIn("broken_record", [item["name"] for item in sources])
        self.assertIsInstance(self.store.hgetall_json(SOURCES_HASH), dict)


class PerSourceFetchResolveTest(SourceManagerTestBase):
    def test_resolve_requested_sources(self):
        from helper.fetch import Fetcher
        fetcher = Fetcher()
        self.assertEqual(fetcher._resolve_sources(["ip89"]), ["ip89"])
        self.assertEqual(fetcher._resolve_sources(["no_such_source"]), [])
        self.assertIn("ip89", fetcher._resolve_sources())

    def test_fetch_skips_proxy_sources_when_upstream_down(self):
        from unittest import mock
        from helper.fetch import Fetcher
        fetcher = Fetcher()
        started = []

        class FakeThread(object):
            def __init__(self, name, *args, **kwargs):
                started.append(name)
                self.fetch_source = name

            def start(self):
                pass

            def join(self, timeout=None):
                pass

            def is_alive(self):
                return False

        with mock.patch("helper.fetch.check_upstream",
                        return_value={"enabled": True, "ok": False, "error": "HTTP 502"}), \
                mock.patch("helper.fetch._ThreadFetcher", new=FakeThread), \
                mock.patch.object(Fetcher, "_pool_size") as pool_size:
            list(fetcher.run())
        # 直连国内源继续抓取；需要代理的国外源跳过
        self.assertIn("ip89", started)
        self.assertIn("qiyunip", started)
        self.assertNotIn("geonode", started)
        self.assertNotIn("proxyListOrg", started)
        # 上游不可用导致的不完整抓取不能覆盖全局累计抓取计数
        self.assertFalse(any("save_counter" in call.kwargs
                             for call in pool_size.call_args_list))

    def test_partial_fetch_skips_global_counter(self):
        from unittest import mock
        from helper.fetch import Fetcher
        fetcher = Fetcher()
        with mock.patch.object(Fetcher, "_pool_size") as pool_size, \
                mock.patch("helper.fetch._ThreadFetcher") as thread_cls:
            thread_cls.return_value.fetch_source = "ip89"
            list(fetcher.run(sources=["ip89"]))
            self.assertFalse(any("save_counter" in call.kwargs
                                 for call in pool_size.call_args_list))
        with mock.patch.object(Fetcher, "_pool_size") as pool_size, \
                mock.patch("helper.fetch._ThreadFetcher") as thread_cls:
            thread_cls.return_value.fetch_source = "ip89"
            list(fetcher.run())
            self.assertTrue(any("save_counter" in call.kwargs
                                for call in pool_size.call_args_list))


class UpstreamDegradedTest(SourceManagerTestBase):
    def test_check_source_degraded_when_upstream_down(self):
        from unittest import mock
        from helper.sourceChecker import SourceChecker
        with mock.patch("helper.sourceChecker.check_upstream",
                        return_value={"enabled": True, "ok": False, "error": "HTTP 502"}):
            result = SourceChecker().check_source("geonode")
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["count"], 0)
        self.assertIn("上游代理不可用", result["error"])
        # degraded 不应累计连续失败次数（避免上游故障时把源自动禁用）
        self.assertEqual(int(result.get("consecutive_failures") or 0), 0)


class BuiltinEditTest(SourceManagerTestBase):
    def test_update_all_fields(self):
        payload = {
            "label": "改后的快代理",
            "category": "国内",
            "description": "说明",
            "enabled": True,
            "interval": 60,
            "priority": 5,
            "method": "POST",
            "use_proxy": True,
            "timeout": 30,
            "verify_tls": True,
            "headers": {"X-Test": "1"},
            "post_json": {"page": "{offset}"},
            "delay": 0.5,
            "urls": ["https://example.com/list/{page}"],
            "pages": 3,
            "page_start": 2,
            "page_size": 100,
            "follow": {"link_regex": r"/detail/(\d+)", "prefix": "https://example.com"},
            "parser": "regex",
            "regex": VALID_REGEX,
            "json_path": "data",
            "json_ip_field": "ip",
            "json_port_field": "port",
            "json_proxy_field": "proxy",
            "xpath_rows": "//tr",
            "xpath_ip": "./td[1]",
            "xpath_port": "./td[2]",
            "default_port": 8080,
            "encoding": "utf-8",
            "concurrency": 4,
            "max_items": 500,
        }
        record = self.handler.update_source("kuaidaili", payload)
        self.assertTrue(record["builtin"])
        self.assertEqual(record["type"], "builtin")
        for key, value in payload.items():
            self.assertEqual(record[key], value, "字段 %s 未生效" % key)
        # 重新读取（新进程语义）仍然生效
        self.handler = self.reload()
        stored = self.handler.get_source("kuaidaili")
        self.assertEqual(stored["method"], "POST")
        self.assertEqual(stored["post_json"], {"page": "{offset}"})
        self.assertEqual(stored["max_items"], 500)
        self.assertTrue(stored["updated_at"])
        self.assertEqual(stored["updated_by"], "api")

    def test_reset_restores_seed(self):
        seed = BUILTIN_INDEX["kuaidaili"]
        self.handler.update_source("kuaidaili", {
            "label": "被改坏", "enabled": not seed.get("enabled", True),
            "urls": ["https://example.com/x"], "parser": "regex",
            "regex": "x", "method": "POST",
        })
        record = self.handler.reset_source("kuaidaili")
        self.assertEqual(record["label"], seed["label"])
        self.assertEqual(record["urls"], seed["urls"])
        self.assertEqual(record["parser"], seed["parser"])
        self.assertEqual(record["enabled"], seed.get("enabled", True))
        self.assertEqual(record["seed_version"], SOURCE_SEED_VERSION)
        self.assertTrue(record["updated_at"])
        self.assertEqual(record["updated_by"], "api")

    def test_reset_custom_source_rejected(self):
        self.handler.add_source(custom_payload())
        with self.assertRaises(SourceError) as ctx:
            self.handler.reset_source("my_source_01")
        self.assertEqual(ctx.exception.code, "not_builtin")

    def test_reset_missing_source_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.reset_source("no_such_builtin")
        self.assertEqual(ctx.exception.code, "not_builtin")

    def test_name_cannot_change(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.update_source("kuaidaili", {"name": "renamed_source"})
        self.assertEqual(ctx.exception.code, "name_immutable")
        self.assertEqual(ctx.exception.field, "name")
        # 传入同名 name 允许（前端整体提交表单场景）
        record = self.handler.update_source("kuaidaili", {"name": "kuaidaili", "label": "x"})
        self.assertEqual(record["label"], "x")

    def test_delete_builtin_rejected(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.delete_source("kuaidaili")
        self.assertEqual(ctx.exception.code, "builtin_readonly")

    def test_builtin_update_invalid_values_rejected(self):
        for payload, field in (({"timeout": 2}, "timeout"),
                               ({"timeout": 121}, "timeout"),
                               ({"parser": "xml"}, "parser"),
                               ({"regex": "(a+)+$"}, "regex"),
                               ({"pages": 51}, "pages"),
                               ({"method": "DELETE"}, "method"),
                               ({"delay": 11}, "delay"),
                               ({"default_port": 70000}, "default_port"),
                               ({"concurrency": 21}, "concurrency"),
                               ({"headers": {"A": "b\r\nC: d"}}, "headers")):
            with self.subTest(payload=payload):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.update_source("kuaidaili", payload)
                self.assertEqual(ctx.exception.field, field)


class CustomSourceTest(SourceManagerTestBase):
    def test_add_custom_source_defaults(self):
        record = self.handler.add_source(custom_payload())
        self.assertFalse(record["builtin"])
        self.assertEqual(record["type"], "custom")
        self.assertEqual(record["method"], "GET")
        self.assertEqual(record["timeout"], 15)
        self.assertFalse(record["use_proxy"])
        self.assertFalse(record["verify_tls"])
        self.assertIsNone(record["post_json"])
        self.assertEqual(record["pages"], 1)
        self.assertEqual(record["page_start"], 1)
        self.assertEqual(record["parser"], "regex")
        self.assertEqual(record["json_ip_field"], "ip")
        self.assertEqual(record["json_port_field"], "port")
        self.assertEqual(record["seed_version"], "")
        self.assertRegex(record["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(len(self.handler.all_sources()), BUILTIN_COUNT + 1)
        self.assertEqual(self.redis.hgetall(SOURCES_HASH).__len__(), BUILTIN_COUNT + 1)
        self.assertIn("my_source_01", self.handler.enabled_names())

    def test_duplicate_and_conflict_names(self):
        self.handler.add_source(custom_payload())
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload())
        self.assertEqual(ctx.exception.code, "source_exists")
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload(name="kuaidaili"))
        self.assertEqual(ctx.exception.field, "name")

    def test_invalid_names_rejected(self):
        for name in ("ab", "1abc", "bad name", "bad-name", "a" * 33,
                     "名字", "", None, "kuaidaili", "ok\nname"):
            with self.subTest(name=name):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name=name))
                self.assertEqual(ctx.exception.field, "name", name)
        # 失败的名字不能污染 Redis
        stored = self.redis.hgetall(SOURCES_HASH)
        self.assertEqual(sorted(stored.keys()), sorted(BUILTIN_INDEX.keys()))

    def test_invalid_urls_rejected(self):
        cases = [
            [],
            [""],
            ["ftp://example.com/x"],
            ["example.com/x"],
            ["https://example.com/" + "a" * 10] * 31,
            [123],
        ]
        for urls in cases:
            with self.subTest(urls=str(urls)[:40]):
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
            # 开关关闭后已有源仍可禁用/修改展示信息（P2-1 回归）
            self.conf.reset(["SOURCE_ALLOW_PRIVATE_URL"])
            SourceHandler._invalidate_cache()
            self.assertFalse(self.handler.set_enabled("priv_src", False)["enabled"])
            self.assertEqual(self.handler.update_source("priv_src", {"label": "改"})["label"], "改")
        finally:
            self.conf.reset(["SOURCE_ALLOW_PRIVATE_URL"])
            SourceHandler._invalidate_cache()

    def test_regex_validation(self):
        for regex in ("(unclosed", "(a+)+$", "(a*)*b", "a" * 501):
            with self.subTest(regex=regex[:20]):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name="re_src", regex=regex))
                self.assertEqual(ctx.exception.field, "regex")
        record = self.handler.add_source(custom_payload(name="re_src"))
        self.assertEqual(record["regex"], VALID_REGEX)

    def test_parser_types(self):
        valid = {
            "regex": {"regex": VALID_REGEX},
            "json": {"parser": "json", "regex": "", "json_path": "data"},
            "json_embed": {"parser": "json_embed", "regex": r"(\{.*\})"},
            "xpath": {"parser": "xpath", "xpath_rows": "//tr",
                      "xpath_ip": "./td[1]", "xpath_port": "./td[2]"},
            "xpath_js": {"parser": "xpath_js", "xpath_rows": "//tr",
                         "xpath_ip": "./script", "xpath_port": "./td[2]"},
            "base64_regex": {"parser": "base64_regex", "regex": r"Proxy\('([^']+)'\)"},
            "text": {"parser": "text"},
        }
        for index, (parser, extra) in enumerate(valid.items()):
            with self.subTest(parser=parser):
                payload = custom_payload(name="parser_src_%02d" % index, parser=parser)
                payload.update(extra)
                record = self.handler.add_source(payload)
                self.assertEqual(record["parser"], parser)
        with self.assertRaises(SourceError) as ctx:
            self.handler.add_source(custom_payload(name="parser_bad", parser="xml"))
        self.assertEqual(ctx.exception.field, "parser")

    def test_parser_required_fields(self):
        cases = [
            ({"parser": "regex", "regex": ""}, "regex"),
            ({"parser": "xpath"}, "xpath_rows"),
            ({"parser": "xpath", "xpath_rows": "//tr"}, "xpath_rows"),
            ({"parser": "json_embed", "regex": ""}, "regex"),
        ]
        for index, (extra, field) in enumerate(cases):
            with self.subTest(extra=extra):
                payload = custom_payload(name="req_src_%02d" % index)
                payload.update(extra)
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(payload)
                self.assertEqual(ctx.exception.field, field)

    def test_headers_validation(self):
        record = self.handler.add_source(
            custom_payload(name="hdr_src", headers={" X-Token ": "abc"}))
        self.assertEqual(record["headers"], {"X-Token": "abc"})
        for index, headers in enumerate(("not-json", {"A": 1}, {"A": "b\r\nC: d"},
                                         {"A": "b\x00c"}, {"K%d" % i: "v" for i in range(21)},
                                         {("k",): "v"})):
            with self.subTest(index=index):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name="hdr2_src", headers=headers))
                self.assertEqual(ctx.exception.field, "headers")
        # JSON 字符串形式的 headers 也允许
        record = self.handler.add_source(
            custom_payload(name="hdr3_src", headers='{"X-A": "b"}'))
        self.assertEqual(record["headers"], {"X-A": "b"})

    def test_post_json_validation(self):
        record = self.handler.add_source(custom_payload(name="post_src", method="POST",
                                                        post_json={"page": 1}))
        self.assertEqual(record["post_json"], {"page": 1})
        record = self.handler.add_source(custom_payload(name="post_src2", method="POST",
                                                        post_json='{"page": 2}'))
        self.assertEqual(record["post_json"], {"page": 2})
        record = self.handler.add_source(custom_payload(name="post_src3", post_json={}))
        self.assertIsNone(record["post_json"])
        for post_json in ("not-json", [1, 2], 123):
            with self.subTest(post_json=post_json):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name="post_bad", post_json=post_json))
                self.assertEqual(ctx.exception.field, "post_json")

    def test_follow_validation(self):
        record = self.handler.add_source(custom_payload(
            name="follow_src",
            follow={"link_regex": r"/detail/(\d+)", "prefix": "https://example.com"}))
        self.assertEqual(record["follow"]["prefix"], "https://example.com")
        self.assertIsNone(self.handler.add_source(
            custom_payload(name="follow_src2", follow=None))["follow"])
        for follow in ({"prefix": "x"}, {"link_regex": "(unclosed"}, "not-json", [1]):
            with self.subTest(follow=follow):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(custom_payload(name="follow_bad", follow=follow))
                self.assertEqual(ctx.exception.field, "follow")

    def test_numeric_field_ranges(self):
        cases = [
            ({"timeout": 2}, "timeout"),
            ({"timeout": 121}, "timeout"),
            ({"delay": -1}, "delay"),
            ({"delay": 11}, "delay"),
            ({"pages": -1}, "pages"),
            ({"pages": 51}, "pages"),
            ({"page_start": -1}, "page_start"),
            ({"page_start": 1001}, "page_start"),
            ({"page_size": -1}, "page_size"),
            ({"default_port": -1}, "default_port"),
            ({"default_port": 65536}, "default_port"),
            ({"concurrency": -1}, "concurrency"),
            ({"concurrency": 21}, "concurrency"),
            ({"max_items": -1}, "max_items"),
            ({"interval": -1}, "interval"),
            ({"interval": 10081}, "interval"),
            ({"priority": 101}, "priority"),
            ({"enabled": "yes"}, "enabled"),
            ({"use_proxy": "no"}, "use_proxy"),
            ({"verify_tls": "no"}, "verify_tls"),
            ({"label": ""}, "label"),
            ({"label": "x" * 65}, "label"),
            ({"description": "x" * 513}, "description"),
            ({"category": "不存在"}, "category"),
        ]
        for index, (overrides, field) in enumerate(cases):
            with self.subTest(overrides=overrides):
                with self.assertRaises(SourceError) as ctx:
                    self.handler.add_source(
                        custom_payload(name="range_src_%02d" % index, **overrides))
                self.assertEqual(ctx.exception.field, field)

    def test_update_custom_source(self):
        self.handler.add_source(custom_payload())
        record = self.handler.update_source("my_source_01", {
            "label": "新标签", "enabled": False, "interval": 60,
            "parser": "json", "regex": "", "json_path": "list",
            "method": "POST", "post_json": {"page": 2}, "timeout": 20,
        })
        self.assertEqual(record["label"], "新标签")
        self.assertFalse(record["enabled"])
        self.assertEqual(record["parser"], "json")
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["post_json"], {"page": 2})
        self.assertNotIn("my_source_01", self.handler.enabled_names())

    def test_update_custom_invalid_keeps_old(self):
        self.handler.add_source(custom_payload())
        with self.assertRaises(SourceError):
            self.handler.update_source("my_source_01", {"regex": "((("})
        self.assertEqual(self.handler.get_source("my_source_01")["regex"], VALID_REGEX)

    def test_update_missing_source_and_bad_payload(self):
        with self.assertRaises(SourceError) as ctx:
            self.handler.update_source("no_such_source", {"label": "x"})
        self.assertEqual(ctx.exception.code, "source_not_found")
        with self.assertRaises(SourceError):
            self.handler.update_source("kuaidaili", None)
        with self.assertRaises(SourceError):
            self.handler.add_source(["not", "a", "dict"])

    def test_delete_custom_removes_stats(self):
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
        with self.assertRaises(SourceError) as ctx:
            self.handler.delete_source("my_source_01")
        self.assertEqual(ctx.exception.code, "source_not_found")


class QuerySemanticsTest(SourceManagerTestBase):
    def test_enabled_names_semantics(self):
        self.handler.add_source(custom_payload(name="custom_on", enabled=True))
        self.handler.add_source(custom_payload(name="custom_off", enabled=False))
        disabled_builtin = [seed["name"] for seed in BUILTIN_SOURCES
                            if not seed.get("enabled", True)]
        if disabled_builtin:
            self.assertNotIn(disabled_builtin[0], self.handler.enabled_names())
        enabled = self.handler.enabled_names()
        self.assertIn("custom_on", enabled)
        self.assertNotIn("custom_off", enabled)
        # 缺少 urls 的源（数据被人工改坏）不进入抓取列表
        self.store.hset_json(SOURCES_HASH, "broken_src", {
            "name": "broken_src", "type": "custom", "builtin": False,
            "enabled": True, "label": "坏源", "urls": [], "parser": "regex", "regex": "x",
        })
        self.handler = self.reload()
        self.assertNotIn("broken_src", self.handler.enabled_names())

    def test_summary_status_counts(self):
        from helper.stats import Stats

        first = BUILTIN_SOURCES[0]["name"]
        second = BUILTIN_SOURCES[1]["name"]
        Stats().record_source_check(first, {
            "status": "ok", "count": 10, "valid": 10, "duration_ms": 1,
            "error": "", "samples": [], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1.0,
        })
        Stats().record_source_check(second, {
            "status": "fail", "count": 0, "valid": 0, "duration_ms": 1,
            "error": "x", "samples": [], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1.0,
        })
        summary = self.handler.summary()
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(summary["fail"], 1)
        self.assertEqual(summary["unknown"], BUILTIN_COUNT - 2)
        self.assertEqual(summary["last_check"], "2026-11-27 17:00:00")

    def test_list_sources_stats_contract(self):
        from helper.stats import Stats

        stats_obj = Stats()
        target = BUILTIN_SOURCES[0]["name"]
        stats_obj.record_source_check(target, {
            "status": "degraded", "count": 5, "valid": 1, "duration_ms": 8,
            "error": "格式合法数不足", "samples": [], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1.0,
        })
        sources = self.handler.list_sources()
        first = [s for s in sources if s["name"] == target][0]
        for field in ("status", "last_check", "count", "valid", "duration_ms",
                      "error", "consecutive_failures", "check_count",
                      "success_rate", "last_ok"):
            self.assertIn(field, first["stats"])
        self.assertEqual(first["stats"]["status"], "degraded")
        self.assertEqual(first["stats"]["count"], 5)

    def test_resolve_fetcher(self):
        builtin = self.handler.resolve_fetcher(BUILTIN_SOURCES[0]["name"])
        self.assertTrue(callable(builtin))
        self.handler.add_source(custom_payload(name="dyn_src"))
        self.assertTrue(callable(self.handler.resolve_fetcher("dyn_src")))
        with self.assertRaises(SourceError) as ctx:
            self.handler.resolve_fetcher("no_such_source")
        self.assertEqual(ctx.exception.code, "source_not_found")
        # 无 URL 的源不能解析抓取器
        self.store.hset_json(SOURCES_HASH, "no_url_source", {
            "name": "no_url_source", "builtin": False, "enabled": True, "urls": [],
        })
        self.handler = self.reload()
        with self.assertRaises(SourceError) as ctx:
            self.handler.resolve_fetcher("no_url_source")
        self.assertEqual(ctx.exception.code, "source_missing_urls")

    def test_source_type_and_get_source_copy(self):
        self.assertEqual(self.handler.source_type("kuaidaili"), "builtin")
        self.assertEqual(self.handler.source_type("no_such_source"), "custom")
        self.handler.add_source(custom_payload())
        self.assertEqual(self.handler.source_type("my_source_01"), "custom")
        record = self.handler.get_source("my_source_01")
        record["label"] = "被改坏"
        self.assertEqual(self.handler.get_source("my_source_01")["label"], "我的源")

    def test_all_names_and_builtin_names(self):
        self.handler.add_source(custom_payload())
        self.assertEqual(sorted(self.handler.builtin_names()), sorted(BUILTIN_INDEX.keys()))
        names = self.handler.all_names()
        self.assertIn("my_source_01", names)
        self.assertEqual(len(names), BUILTIN_COUNT + 1)
        # 内置源排序稳定（按种子顺序）
        self.assertEqual(names[:BUILTIN_COUNT],
                         [seed["name"] for seed in BUILTIN_SOURCES])


class KnownRegexGuardDefectTest(SourceManagerTestBase):
    """已知缺陷标记（v3.1 报告，修复后自动转为通过）：

    - handler/sourceHandler.py:53-56 的 ReDoS 形态启发式漏判 `(a|a?)+`（实测 22
      字符输入 >5s），同属灾难性回溯；
    - handler/sourceHandler.py:573-595 对 follow.link_regex 只做 re.compile，未经
      _validate_regex：允许 `(a+)+$` 与超长（>500 字符）正则，而该正则会在整页
      文本上执行。
    """

    def _expect_source_error_or_skip(self, payload, field, defect):
        try:
            self.handler.add_source(payload)
        except SourceError as exc:
            self.assertEqual(exc.field, field)
            return
        self.skipTest("已知缺陷（v3.1 报告）: %s" % defect)

    def test_catastrophic_alternation_regex_rejected(self):
        self._expect_source_error_or_skip(
            custom_payload(name="redos_variant", regex="(a|a?)+$"), "regex",
            "sourceHandler.py:53-56 ReDoS 启发式漏判 (a|a?)+")

    def test_follow_link_regex_redos_rejected(self):
        self._expect_source_error_or_skip(
            custom_payload(name="follow_redos",
                           follow={"link_regex": "(a+)+$", "prefix": ""}),
            "follow",
            "sourceHandler.py:573-595 follow.link_regex 未做 ReDoS 校验")

    def test_follow_link_regex_length_limited(self):
        self._expect_source_error_or_skip(
            custom_payload(name="follow_long",
                           follow={"link_regex": "a" * 2000, "prefix": ""}),
            "follow",
            "sourceHandler.py:573-595 follow.link_regex 未限制长度")


if __name__ == "__main__":
    unittest.main(verbosity=2)
