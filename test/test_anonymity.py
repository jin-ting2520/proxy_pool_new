# -*- coding: utf-8 -*-
"""匿名级别检测测试（helper/anonymity.py，v3.1）

覆盖：
  - _classify 判定规则（多 IP→透明、origin==代理 IP→匿名/高匿、origin≠代理 IP→透明、
    IPv6 出口、代理标识头、空/非法 origin）
  - _parse_addr / _kinds_for_types / is_unknown / _is_stale
  - detect_anonymity 多端点探测、冲突取低、类型连接器选择、失败降级（mock aiohttp 会话）
  - backfill 回填：只处理未知/过期、失败不覆盖已知值、limit 与统计

所有网络探测（aiohttp session / connector）均 mock，不访问外网。
"""

import asyncio
import datetime
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

import helper.anonymity as an  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from handler.proxyHandler import ProxyHandler  # noqa: E402


class FakeConnector(object):
    def __init__(self):
        self.close = mock.AsyncMock()


class FakeSession(object):
    def __init__(self, *args, **kwargs):
        self.connector = kwargs.get("connector")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


class AnonymityTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()

    def tearDown(self):
        try:
            self.conf.reset(None, updated_by="test-anonymity")
        finally:
            self.conf._invalidate_cache()
            support.flush_redis()


class ParseHelperTest(unittest.TestCase):
    def test_parse_addr(self):
        self.assertEqual(an._parse_addr("1.2.3.4:8080"), ("1.2.3.4", 8080, "", ""))
        self.assertEqual(an._parse_addr("u:p@1.2.3.4:80"), ("1.2.3.4", 80, "u", "p"))
        self.assertEqual(an._parse_addr("u@1.2.3.4:80"), ("1.2.3.4", 80, "u", ""))
        self.assertIsNone(an._parse_addr("bad"))
        self.assertIsNone(an._parse_addr(""))
        # 端口非数字时按 80 处理（兼容探测链路）
        self.assertEqual(an._parse_addr("1.2.3.4:http"), ("1.2.3.4", 80, "", ""))

    def test_kinds_for_types(self):
        self.assertEqual(an._kinds_for_types(["http"]), ["http"])
        self.assertEqual(an._kinds_for_types(["https", "httptohttps"]), ["http"])
        self.assertEqual(an._kinds_for_types(["socks4", "socks4tohttps"]),
                         ["socks4"])
        self.assertEqual(an._kinds_for_types(["socks5", "socks5tohttps"]),
                         ["socks5"])
        self.assertEqual(an._kinds_for_types(["http", "socks5", "socks4"]),
                         ["http", "socks5", "socks4"])
        self.assertEqual(an._kinds_for_types(["bogus", None]), [])
        self.assertEqual(an._kinds_for_types(None), [])

    def test_is_unknown(self):
        for value in (-1, None, "非HTTP代理", 3, "2"):
            self.assertTrue(an.is_unknown(value), value)
        for value in (0, 1, 2):
            self.assertFalse(an.is_unknown(value), value)

    def test_is_stale(self):
        proxy = mock.Mock(anonymous_time="")
        self.assertTrue(an._is_stale(proxy, 7))
        self.assertTrue(an._is_stale(proxy, 0))
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        old = (datetime.datetime.now() - datetime.timedelta(days=30)).strftime(
            "%Y-%m-%d %H:%M:%S")
        proxy.anonymous_time = now
        self.assertFalse(an._is_stale(proxy, 7))
        proxy.anonymous_time = old
        self.assertTrue(an._is_stale(proxy, 7))
        proxy.anonymous_time = "bad-format"
        self.assertTrue(an._is_stale(proxy, 7))


class ClassifyTest(unittest.TestCase):
    def test_multiple_origin_ips_is_transparent(self):
        self.assertEqual(an._classify("1.1.1.1, 2.2.2.2", {}, {}, "9.9.9.9"), 0)
        self.assertEqual(an._classify("1.1.1.1,2.2.2.2,3.3.3.3", {}, {}, "9.9.9.9"), 0)

    def test_origin_equals_proxy(self):
        self.assertEqual(an._classify("1.1.1.1", {}, {}, "1.1.1.1"), 2)
        self.assertEqual(an._classify("1.1.1.1", {"Via": "1.0"}, {}, "1.1.1.1"), 1)
        self.assertEqual(an._classify("1.1.1.1", {}, {"X-Forwarded-For": "2.2.2.2"}, "1.1.1.1"), 1)
        self.assertEqual(an._classify("1.1.1.1", {"Forwarded": "for=2.2.2.2"}, {}, "1.1.1.1"), 1)
        self.assertEqual(an._classify("1.1.1.1", {"Proxy-Connection": "keep-alive"}, {},
                                      "1.1.1.1"), 1)

    def test_origin_differs_from_proxy_is_transparent(self):
        self.assertEqual(an._classify("2.2.2.2", {}, {}, "1.1.1.1"), 0)

    def test_ipv6_origin_with_ipv4_proxy_is_anonymous(self):
        self.assertEqual(an._classify("2001:db8::1", {}, {}, "1.1.1.1"), 1)

    def test_empty_or_garbage_origin(self):
        self.assertIsNone(an._classify("", {}, {}, "1.1.1.1"))
        self.assertIsNone(an._classify(None, {}, {}, "1.1.1.1"))
        self.assertIsNone(an._classify("garbage", {}, {}, "1.1.1.1"))
        # 代理地址未知时，回显 IPv4 与代理 IP 无法比对，按透明保守处理
        self.assertEqual(an._classify("1.1.1.1", {}, {}, ""), 0)

    def test_header_keys_case_insensitive(self):
        self.assertEqual(an._classify("1.1.1.1", {"x-forwarded-for": "2.2.2.2"}, {},
                                      "1.1.1.1"), 1)


class DetectAnonymityTest(AnonymityTestBase):
    def _run(self, proxy_addr, proxy_types=None, endpoints=None, probe_side_effect=None,
             connector_results=None, timeout=3):
        connector = FakeConnector()
        connector_factory = mock.Mock(
            side_effect=connector_results if connector_results is not None
            else lambda *args, **kwargs: connector)
        probe = mock.AsyncMock(side_effect=probe_side_effect)
        with mock.patch.object(an, "_probe", probe), \
                mock.patch.object(an, "_make_connector", connector_factory), \
                mock.patch.object(an.aiohttp, "ClientSession", FakeSession):
            result = asyncio.run(an.detect_anonymity(
                proxy_addr, proxy_types=proxy_types, endpoints=endpoints, timeout=timeout))
        return result, probe, connector_factory, connector

    def test_high_anonymous(self):
        result, probe, factory, connector = self._run(
            "1.1.1.1:8080", ["http"], ["http://echo/ip"],
            probe_side_effect=[("1.1.1.1", {}, {})])
        self.assertEqual(result["level"], 2)
        self.assertEqual(result["kind"], "http")
        self.assertEqual(result["endpoint"], "http://echo/ip")
        self.assertEqual(factory.call_args.args[0], "http")

    def test_conflict_takes_lower_level(self):
        result, probe, _, _ = self._run(
            "1.1.1.1:8080", ["http"],
            ["http://a", "http://b"],
            probe_side_effect=[("1.1.1.1", {}, {}),
                               ("1.1.1.1", {"Via": "1.0"}, {})])
        self.assertEqual(result["level"], 1)
        self.assertEqual(result["endpoint"], "http://b")

    def test_transparent(self):
        result, _, _, _ = self._run(
            "1.1.1.1:8080", ["http"], ["http://a"],
            probe_side_effect=[("1.1.1.1, 2.2.2.2", {}, {})])
        self.assertEqual(result["level"], 0)

    def test_endpoint_failure_falls_back_to_next(self):
        result, probe, _, _ = self._run(
            "1.1.1.1:8080", ["http"], ["http://a", "http://b"],
            probe_side_effect=[None, ("1.1.1.1", {}, {})])
        self.assertEqual(result["level"], 2)
        self.assertEqual(probe.await_count, 2)

    def test_probe_exception_ignored(self):
        result, _, _, _ = self._run(
            "1.1.1.1:8080", ["http"], ["http://a"],
            probe_side_effect=[RuntimeError("timeout")])
        self.assertIsNone(result["level"])

    def test_all_endpoints_fail(self):
        result, _, _, connector = self._run(
            "1.1.1.1:8080", ["http"], ["http://a"],
            probe_side_effect=[None])
        self.assertIsNone(result["level"])
        self.assertEqual(result["kind"], "")
        self.assertTrue(connector.close.await_count >= 1)

    def test_kind_fallback_when_connector_none(self):
        connector = FakeConnector()
        probe = mock.AsyncMock(return_value=("1.1.1.1", {}, {}))
        factory = mock.Mock(side_effect=[None, connector])
        with mock.patch.object(an, "_probe", probe), \
                mock.patch.object(an, "_make_connector", factory), \
                mock.patch.object(an.aiohttp, "ClientSession", FakeSession):
            result = asyncio.run(an.detect_anonymity(
                "1.1.1.1:8080", proxy_types=["http", "socks5"],
                endpoints=["http://a"], timeout=3))
        self.assertEqual(result["level"], 2)
        self.assertEqual(result["kind"], "socks5")
        self.assertEqual([call.args[0] for call in factory.call_args_list],
                         ["http", "socks5"])

    def test_all_connectors_none(self):
        factory = mock.Mock(return_value=None)
        with mock.patch.object(an, "_make_connector", factory):
            result = asyncio.run(an.detect_anonymity(
                "1.1.1.1:8080", proxy_types=["http"], endpoints=["http://a"]))
        self.assertIsNone(result["level"])
        self.assertFalse(factory.called is False)

    def test_endpoints_from_config(self):
        self.conf.set_many({"ANONYMITY_URLS": ["http://configured/ip"]})
        connector = FakeConnector()
        probe = mock.AsyncMock(return_value=("1.1.1.1", {}, {}))
        with mock.patch.object(an, "_probe", probe), \
                mock.patch.object(an, "_make_connector", return_value=connector), \
                mock.patch.object(an.aiohttp, "ClientSession", FakeSession):
            result = asyncio.run(an.detect_anonymity("1.1.1.1:8080", ["http"]))
        self.assertEqual(result["level"], 2)
        self.assertEqual(probe.await_args.args[1], "http://configured/ip")

    def test_default_endpoints_when_config_missing(self):
        fake_conf = mock.Mock()
        fake_conf.anonymityUrls = []
        fake_conf.anonymityTimeout = 3
        connector = FakeConnector()
        probe = mock.AsyncMock(return_value=("1.1.1.1", {}, {}))
        with mock.patch.object(an, "ConfigHandler", return_value=fake_conf), \
                mock.patch.object(an, "_probe", probe), \
                mock.patch.object(an, "_make_connector", return_value=connector), \
                mock.patch.object(an.aiohttp, "ClientSession", FakeSession):
            asyncio.run(an.detect_anonymity("1.1.1.1:8080", ["http"]))
        self.assertIn("httpbin.org", probe.await_args.args[1])

    def test_invalid_proxy_addr(self):
        result = asyncio.run(an.detect_anonymity("bad-address"))
        self.assertIsNone(result["level"])
        self.assertEqual(result["origin"], "")

    def test_default_kinds_when_types_empty(self):
        connector = FakeConnector()
        factory = mock.Mock(return_value=connector)
        probe = mock.AsyncMock(return_value=("1.1.1.1", {}, {}))
        with mock.patch.object(an, "_probe", probe), \
                mock.patch.object(an, "_make_connector", factory), \
                mock.patch.object(an.aiohttp, "ClientSession", FakeSession):
            result = asyncio.run(an.detect_anonymity(
                "1.1.1.1:8080", proxy_types=[], endpoints=["http://a"]))
        self.assertEqual(result["kind"], "http")
        kinds = [call.args[0] for call in factory.call_args_list]
        self.assertEqual(kinds, ["http"])


class BackfillTest(AnonymityTestBase):
    def _insert(self, proxy, **kwargs):
        return support.insert_proxy(proxy, **kwargs)

    def test_backfill_updates_unknown_and_stale(self):
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        old = (datetime.datetime.now() - datetime.timedelta(days=30)).strftime(
            "%Y-%m-%d %H:%M:%S")
        self._insert("1.2.3.4:80", anonymous=-1)
        self._insert("5.6.7.8:80", anonymous=2, anonymous_time=old)
        self._insert("9.9.9.9:80", anonymous=2, anonymous_time=now)
        calls = []

        async def fake_detect(proxy_addr, types=None, endpoints=None, timeout=None):
            calls.append(proxy_addr)
            return {"level": 2 if proxy_addr.startswith("1.2.3.4") else 1}

        with mock.patch.object(an, "detect_anonymity", side_effect=fake_detect):
            result = asyncio.run(an._backfill_async(limit=10))
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["resolved"], 2)
        self.assertEqual(result["failed"], 0)
        proxies = {item.proxy: item for item in ProxyHandler().getAll()}
        self.assertEqual(proxies["1.2.3.4:80"].anonymous, 2)
        self.assertTrue(proxies["1.2.3.4:80"].anonymous_time)
        self.assertEqual(proxies["5.6.7.8:80"].anonymous, 1)
        self.assertEqual(proxies["9.9.9.9:80"].anonymous, 2)
        self.assertNotIn("9.9.9.9:80", calls)

    def test_backfill_failure_does_not_overwrite_known(self):
        old = "2020-01-01 00:00:00"
        self._insert("1.2.3.4:80", anonymous=1, anonymous_time=old)

        async def fake_detect(*args, **kwargs):
            return {"level": None}

        with mock.patch.object(an, "detect_anonymity", side_effect=fake_detect):
            result = asyncio.run(an._backfill_async(limit=10))
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["resolved"], 0)
        self.assertEqual(result["failed"], 1)
        proxy = {item.proxy: item for item in ProxyHandler().getAll()}["1.2.3.4:80"]
        self.assertEqual(proxy.anonymous, 1)
        self.assertEqual(proxy.anonymous_time, old)

    def test_backfill_limit(self):
        for index in range(5):
            self._insert("%d.1.1.1:80" % (10 + index), anonymous=-1)
        seen = []

        async def fake_detect(proxy_addr, *args, **kwargs):
            seen.append(proxy_addr)
            return {"level": 2}

        with mock.patch.object(an, "detect_anonymity", side_effect=fake_detect):
            result = asyncio.run(an._backfill_async(limit=2))
        self.assertEqual(result["checked"], 2)
        self.assertEqual(len(seen), 2)

    def test_backfill_no_candidates(self):
        self._insert("1.2.3.4:80", anonymous=2,
                     anonymous_time=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        with mock.patch.object(an, "detect_anonymity",
                               side_effect=AssertionError("should not detect")):
            result = asyncio.run(an._backfill_async(limit=10))
        self.assertEqual(result["checked"], 0)

    def test_backfill_sync_disabled(self):
        self.conf.set_many({"ANONYMITY_BACKFILL_ENABLED": False})
        with mock.patch.object(an, "asyncio") as asyncio_mock:
            result = an.backfill_anonymity()
        self.assertTrue(result.get("skipped"))
        self.assertFalse(asyncio_mock.run.called)

    def test_backfill_sync_enabled(self):
        expected = {"checked": 1, "resolved": 1, "failed": 0, "duration_ms": 1}
        with mock.patch.object(an, "_backfill_async",
                               mock.AsyncMock(return_value=expected)) as backfill_mock:
            result = an.backfill_anonymity(limit=5)
        self.assertEqual(result, expected)
        backfill_mock.assert_awaited_once_with(5)

    def test_backfill_sync_exception_returns_default(self):
        with mock.patch.object(an, "_backfill_async",
                               mock.AsyncMock(side_effect=RuntimeError("boom"))):
            result = an.backfill_anonymity()
        self.assertEqual(result["checked"], 0)
        self.assertEqual(result["failed"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
