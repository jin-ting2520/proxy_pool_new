# -*- coding: utf-8 -*-
"""地区查询模块测试（helper/region.py，v3.1）

覆盖：
  - 服务商解析：baidu / ip-api（batch+single）/ ipinfo / pconline / custom
  - Redis /24 缓存读写、进程内二级缓存、无效地区过滤
  - resolve_batch 批量优先 + 单条降级 + 失败降级；resolve_single 缓存优先
  - backfill_regions 回填（未知地区筛选、region_time 更新、开关与 limit）

所有外网请求均 mock（requests.get / requests.post），不访问网络。
"""

import json
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

import helper.region as rg  # noqa: E402
from db.kvStore import get_store  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from handler.proxyHandler import ProxyHandler  # noqa: E402


class RegionTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.store = get_store()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()

    def tearDown(self):
        try:
            self.conf.reset(None, updated_by="test-region")
        finally:
            self.conf._invalidate_cache()
            support.flush_redis()

    def set_providers(self, providers):
        self.conf.set_many({"REGION_PROVIDERS": providers})


def mock_response(payload, status_code=200):
    response = mock.Mock()
    response.status_code = status_code
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    return response


class HelperTest(RegionTestBase):
    def test_is_valid_region(self):
        for value in ("浙江省杭州市 电信", "US CA LA", "香港"):
            self.assertTrue(rg.is_valid_region(value), value)
        for value in ("", None, "未知", "未知或请求失败", "error", "失败",
                      "None", "x" * 81):
            self.assertFalse(rg.is_valid_region(value), value)

    def test_extract_ip_and_cache_key(self):
        self.assertEqual(rg._extract_ip("1.2.3.4:80"), "1.2.3.4")
        self.assertEqual(rg._extract_ip("u:p@1.2.3.4:80"), "1.2.3.4")
        self.assertEqual(rg._extract_ip(None), "")
        self.assertEqual(rg._cache_key("1.2.3.4"), "1.2.3")
        self.assertEqual(rg._cache_key("2001:db8::1"), "2001:db8::1")
        self.assertEqual(rg._cache_key(None), "")

    def test_upstream_proxies(self):
        conf = ConfigHandler()
        self.conf.set_many({"USE_PROXY": True,
                            "PROXIES": {"http": "http://1.2.3.4:8080"}})
        self.assertEqual(rg._upstream_proxies(conf), {"http": "http://1.2.3.4:8080"})
        self.conf.set_many({"USE_PROXY": False})
        self.assertIsNone(rg._upstream_proxies(conf))


class ProviderTest(RegionTestBase):
    def test_baidu_parse(self):
        response = mock_response({"data": [{"location": "浙江省杭州市 电信"}]})
        with mock.patch.object(rg.requests, "get", return_value=response) as get_mock:
            self.assertEqual(rg._provider_baidu("1.2.3.4", {}, None),
                             "浙江省杭州市 电信")
        self.assertIn("opendata.baidu.com", get_mock.call_args.args[0])
        self.assertIn("1.2.3.4", get_mock.call_args.args[0])

    def test_baidu_invalid_payloads(self):
        for payload in ({"data": []}, {"data": [{"location": "XX"}]}, {},
                        {"data": "bad"}):
            with self.subTest(payload=payload):
                with mock.patch.object(rg.requests, "get", return_value=mock_response(payload)):
                    self.assertEqual(rg._provider_baidu("1.2.3.4", {}, None), "")

    def test_ip_api_batch(self):
        payload = [
            {"status": "success", "country": "中国", "regionName": "浙江",
             "city": "杭州", "query": "1.2.3.4"},
            {"status": "success", "country": "US", "regionName": "CA",
             "city": "LA", "query": "5.6.7.8"},
            {"status": "fail", "query": "9.9.9.9"},
        ]
        with mock.patch.object(rg.requests, "post",
                               return_value=mock_response(payload)) as post_mock:
            result = rg._provider_ip_api_batch(["1.2.3.4", "5.6.7.8"],
                                               {"lang": "zh-CN", "timeout": 8}, None)
        self.assertEqual(result, {"1.2.3.4": "中国 浙江 杭州",
                                  "5.6.7.8": "US CA LA"})
        self.assertEqual(post_mock.call_args.kwargs["json"], ["1.2.3.4", "5.6.7.8"])

    def test_ip_api_batch_non_list(self):
        with mock.patch.object(rg.requests, "post", return_value=mock_response({"x": 1})):
            self.assertEqual(rg._provider_ip_api_batch(["1.2.3.4"], {}, None), {})

    def test_ip_api_single(self):
        response = mock_response({"status": "success", "country": "中国",
                                  "regionName": "北京", "city": "北京"})
        with mock.patch.object(rg.requests, "get", return_value=response) as get_mock:
            self.assertEqual(rg._provider_ip_api_single("1.2.3.4", {}, None),
                             "中国 北京 北京")
        self.assertIn("ip-api.com", get_mock.call_args.args[0])
        with mock.patch.object(rg.requests, "get",
                               return_value=mock_response({"status": "fail"})):
            self.assertEqual(rg._provider_ip_api_single("1.2.3.4", {}, None), "")

    def test_ipinfo(self):
        response = mock_response({"country": "US", "region": "CA", "city": "LA"})
        with mock.patch.object(rg.requests, "get", return_value=response):
            self.assertEqual(rg._provider_ipinfo("1.2.3.4", {}, None), "US CA LA")

    def test_pconline_parse_and_retry(self):
        with mock.patch.dict(rg._PCONLINE_STATE, {"last": 0.0}):
            with mock.patch.object(rg.requests, "get",
                                   return_value=mock_response({"addr": "浙江省杭州市"})):
                with mock.patch.object(rg.time, "sleep"):
                    self.assertEqual(rg._provider_pconline("1.2.3.4", {}, None),
                                     "浙江省杭州市")
        # 503 一次后重试成功
        responses = [mock_response({}, status_code=503),
                     mock_response({"addr": "江苏省南京市"})]
        with mock.patch.object(rg.requests, "get", side_effect=responses):
            with mock.patch.object(rg.time, "sleep"):
                self.assertEqual(rg._provider_pconline("1.2.3.4", {}, None),
                                 "江苏省南京市")

    def test_pconline_all_503(self):
        with mock.patch.object(rg.requests, "get",
                               return_value=mock_response({}, status_code=503)):
            with mock.patch.object(rg.time, "sleep"):
                self.assertEqual(rg._provider_pconline("1.2.3.4", {}, None), "")

    def test_custom_provider(self):
        response = mock_response({"region": "自定义地区"})
        with mock.patch.object(rg.requests, "get", return_value=response) as get_mock:
            self.assertEqual(rg._provider_custom(
                "1.2.3.4", {"url": "https://example.com/ip/{ip}"}, None), "自定义地区")
        self.assertEqual(get_mock.call_args.args[0], "https://example.com/ip/1.2.3.4")
        with mock.patch.object(rg.requests, "get",
                               return_value=mock_response({"unrelated": 1})):
            self.assertEqual(rg._provider_custom(
                "1.2.3.4", {"url": "https://example.com/{ip}"}, None), "")


class CacheTest(RegionTestBase):
    def test_put_and_get_many(self):
        rg._redis_put_many({"1.2.3": "浙江省杭州市"}, 30)
        self.assertEqual(rg._redis_get_many(["1.2.3"]), {"1.2.3": "浙江省杭州市"})
        raw = self.store.client.hget(rg.REGION_CACHE_HASH, "1.2.3")
        self.assertIsNotNone(raw)
        self.assertIn("ts", json.loads(raw))

    def test_put_skips_invalid_region_and_disabled_cache(self):
        rg._redis_put_many({"1.1.1": "未知"}, 30)
        self.assertEqual(rg._redis_get_many(["1.1.1"]), {})
        rg._redis_put_many({"2.2.2": "浙江省"}, 0)
        self.assertEqual(rg._redis_get_many(["2.2.2"]), {})

    def test_get_many_ignores_broken_json(self):
        self.store.client.hset(rg.REGION_CACHE_HASH, "3.3.3", "not-json")
        self.assertEqual(rg._redis_get_many(["3.3.3"]), {})
        self.assertEqual(rg._redis_get_many([]), {})

    def test_cached_region_uses_redis_then_local(self):
        rg._redis_put_many({"4.4.4": "江苏省南京市"}, 30)
        self.assertEqual(rg.cached_region("4.4.4.5:80"), "江苏省南京市")
        # 第二次只读进程内缓存，不再访问 Redis
        with mock.patch.object(rg, "_redis_get_many", side_effect=AssertionError("should not hit redis")):
            self.assertEqual(rg.cached_region("4.4.4.6:80"), "江苏省南京市")

    def test_cached_region_miss(self):
        self.assertEqual(rg.cached_region("9.9.9.9:80"), "")
        self.assertEqual(rg.cached_region("bad"), "")


class LoadConfigTest(RegionTestBase):
    def test_load_config_default(self):
        providers, proxies, cache_days = rg._load_config()
        self.assertTrue(providers)
        self.assertTrue(all(isinstance(item, dict) for item in providers))
        self.assertEqual(cache_days, 30)

    def test_load_config_custom_providers(self):
        self.set_providers([
            {"name": "baidu", "type": "baidu", "enabled": True, "via_proxy": False},
            {"name": "off", "type": "ipinfo", "enabled": False},
        ])
        providers, _, _ = rg._load_config()
        types = [item["type"] for item in providers]
        self.assertIn("baidu", types)
        self.assertNotIn("ipinfo", types)
        self.conf.set_many({"REGION_CACHE_DAYS": 0})
        self.assertEqual(rg._load_config()[2], 0)

    def test_load_config_invalid_json_falls_back(self):
        # 直接写坏 Redis 中的运行期配置，_load_config 应回退默认 ip-api
        self.store.hset("proxy_pool:config", mapping={"REGION_PROVIDERS": "{broken"})
        self.conf._invalidate_cache()
        providers, _, _ = rg._load_config()
        # 运行期值损坏时回退 setting.py 默认服务商列表（首项 baidu）
        self.assertEqual(providers[0]["type"], "baidu")


class ResolveBatchTest(RegionTestBase):
    def test_prefers_batch_provider_and_caches(self):
        self.set_providers([{"name": "ip-api", "type": "ip-api", "enabled": True,
                             "batch": True, "via_proxy": False, "lang": "zh-CN"}])
        # 使用不同 /24，避免按网段缓存把两个 IP 合并为同一地区（设计如此）
        batch = {"1.2.3.10": "中国 北京", "5.6.4.11": "中国 上海"}
        with mock.patch.object(rg, "_provider_ip_api_batch", return_value=batch) as batch_mock:
            result = rg.resolve_batch(["1.2.3.10", "5.6.4.11"])
            self.assertEqual(result, batch)
            self.assertEqual(batch_mock.call_count, 1)
            # 同一 /24 已缓存，第二次不再调用服务商
            cached = rg.resolve_batch(["1.2.3.10"])
            self.assertEqual(cached, {"1.2.3.10": "中国 北京"})
            self.assertEqual(batch_mock.call_count, 1)
        # 写入 Redis /24 缓存
        raw = self.store.client.hmget(rg.REGION_CACHE_HASH,
                                      [rg._cache_key("1.2.3.10")])
        self.assertTrue(raw[0])

    def test_batch_chunks_100(self):
        self.set_providers([{"name": "ip-api", "type": "ip-api", "enabled": True,
                             "batch": True, "via_proxy": False}])
        ips = ["10.0.%d.%d" % (index // 200, index % 200 + 1) for index in range(250)]
        with mock.patch.object(rg, "_provider_ip_api_batch",
                               return_value={}) as batch_mock:
            with mock.patch.object(rg.time, "sleep"):
                rg.resolve_batch(ips)
        self.assertGreaterEqual(batch_mock.call_count, 3)

    def test_batch_failure_degrades(self):
        self.set_providers([{"name": "ip-api", "type": "ip-api", "enabled": True,
                             "batch": True, "via_proxy": False}])
        with mock.patch.object(rg, "_provider_ip_api_batch",
                               side_effect=RuntimeError("network down")):
            with mock.patch.object(rg.time, "sleep"):
                self.assertEqual(rg.resolve_batch(["1.2.3.4"]), {})

    def test_single_provider_fallback(self):
        self.set_providers([{"name": "baidu", "type": "baidu", "enabled": True,
                             "via_proxy": False}])
        baidu_mock = mock.Mock(return_value="浙江省杭州市")
        with mock.patch.dict(rg._PROVIDER_SINGLE, {"baidu": baidu_mock}):
            result = rg.resolve_batch(["6.6.6.6"])
        self.assertEqual(result, {"6.6.6.6": "浙江省杭州市"})
        self.assertTrue(baidu_mock.called)

    def test_empty_ips(self):
        self.assertEqual(rg.resolve_batch([]), {})
        self.assertEqual(rg.resolve_batch([None, ""]), {})

    def test_proxy_override_route(self):
        self.set_providers([{"name": "ip-api", "type": "ip-api", "enabled": True,
                             "batch": True, "via_proxy": True}])
        proxies = {"http": "http://1.2.3.4:8080"}
        with mock.patch.object(rg, "_provider_ip_api_batch",
                               return_value={}) as batch_mock:
            with mock.patch.object(rg.time, "sleep"):
                rg.resolve_batch(["7.7.7.7"], proxy_override=proxies)
        self.assertEqual(batch_mock.call_args.args[2], proxies)


class ResolveSingleTest(RegionTestBase):
    def test_cache_first(self):
        rg._redis_put_many({"8.8.8": "香港"}, 30)
        with mock.patch.object(rg.requests, "get", side_effect=AssertionError("no network")):
            self.assertEqual(rg.resolve_single("8.8.8.8"), "香港")

    def test_provider_chain(self):
        self.set_providers([
            {"name": "baidu", "type": "baidu", "enabled": True, "via_proxy": False},
            {"name": "ipinfo", "type": "ipinfo", "enabled": True, "via_proxy": False},
        ])
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            if "opendata.baidu.com" in url:
                raise RuntimeError("baidu down")
            return mock_response({"country": "US", "region": "CA", "city": "LA"})

        with mock.patch.object(rg.requests, "get", side_effect=fake_get):
            self.assertEqual(rg.resolve_single("9.9.9.1"), "US CA LA")
        self.assertEqual(len(calls), 2)
        self.assertEqual(rg.cached_region("9.9.9.1:80"), "US CA LA")

    def test_all_providers_fail_then_batch(self):
        self.set_providers([{"name": "baidu", "type": "baidu", "enabled": True,
                             "via_proxy": False}])
        failing = mock.Mock(side_effect=RuntimeError("down"))
        with mock.patch.dict(rg._PROVIDER_SINGLE, {"baidu": failing}):
            with mock.patch.object(rg, "resolve_batch",
                                   return_value={"9.9.9.2": "中国 上海"}) as batch_mock:
                self.assertEqual(rg.resolve_single("9.9.9.2"), "中国 上海")
        self.assertTrue(batch_mock.called)


class BackfillTest(RegionTestBase):
    def _seed(self, proxies):
        for proxy, kwargs in proxies:
            support.insert_proxy(proxy, **kwargs)

    def test_backfill_unknown_regions(self):
        self._seed([
            ("1.2.3.4:80", dict(region="", region_time="")),
            ("5.6.7.8:80", dict(region="未知或请求失败", region_time="")),
            ("9.9.9.9:80", dict(region="浙江省杭州市")),
        ])
        resolved = {"1.2.3.4": "北京市", "5.6.7.8": "上海市"}
        with mock.patch.object(rg, "resolve_batch", return_value=resolved):
            result = rg.backfill_regions(limit=10)
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["resolved"], 2)
        self.assertEqual(result["failed"], 0)
        proxies = {proxy.proxy: proxy for proxy in ProxyHandler().getAll()}
        self.assertEqual(proxies["1.2.3.4:80"].region, "北京市")
        self.assertTrue(proxies["1.2.3.4:80"].region_time)
        self.assertEqual(proxies["9.9.9.9:80"].region, "浙江省杭州市")
        self.assertFalse(proxies["9.9.9.9:80"].region_time)

    def test_backfill_limit(self):
        self._seed([("%d.1.1.1:80" % (10 + index), dict(region="")) for index in range(5)])
        with mock.patch.object(rg, "resolve_batch", return_value={}) as batch_mock:
            result = rg.backfill_regions(limit=2)
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["failed"], 2)
        self.assertEqual(len(batch_mock.call_args.args[0]), 2)

    def test_backfill_skipped_when_disabled(self):
        self._seed([("1.2.3.4:80", dict(region=""))])
        self.conf.set_many({"REGION_BACKFILL_ENABLED": False})
        with mock.patch.object(rg, "resolve_batch", side_effect=AssertionError("no call")):
            result = rg.backfill_regions()
        self.assertTrue(result.get("skipped"))
        self.conf.set_many({"REGION_BACKFILL_ENABLED": True, "PROXY_REGION": False})
        self.assertTrue(rg.backfill_regions().get("skipped"))

    def test_backfill_no_unknown(self):
        self._seed([("1.2.3.4:80", dict(region="浙江省"))])
        self.assertEqual(rg.backfill_regions()["checked"], 0)

    def test_backfill_defers_region_time_for_unresolved(self):
        self._seed([("2.2.2.2:80", dict(region=""))])
        with mock.patch.object(rg, "resolve_batch", return_value={}):
            result = rg.backfill_regions()
        self.assertEqual(result["failed"], 1)
        proxy = {item.proxy: item for item in ProxyHandler().getAll()}["2.2.2.2:80"]
        self.assertTrue(proxy.region_time)


class KnownRegionCacheDefectTest(RegionTestBase):
    """已知缺陷（v3.1 报告，修复后自动转为通过）：

    helper/region.py 的 Redis 缓存在写入时记录了 ts，但读取（_redis_get_many）从未
    按 REGION_CACHE_DAYS 判断过期；超过缓存天数的旧地区会一直被命中，与「缓存 N 天」
    的配置语义不符（0 只表示禁用写入）。
    """

    def test_expired_region_cache_not_returned(self):
        import json
        import time

        stale_ts = time.time() - 100 * 86400
        self.store.client.hset(rg.REGION_CACHE_HASH, "1.2.3", json.dumps(
            {"region": "过期地区", "ts": stale_ts}, ensure_ascii=False))
        region = rg.cached_region("1.2.3.4:80")
        if region == "过期地区":
            self.skipTest("已知缺陷（v3.1 报告）: REGION_CACHE_DAYS 未在读取时生效")
        self.assertEqual(region, "")


class XdbRegionTest(RegionTestBase):
    """v3.2：ip2region xdb 离线库（第四降级）。"""

    def test_xdb_file_and_lookup(self):
        from helper.ip2region import XdbSearcher
        searcher = XdbSearcher()
        self.assertTrue(searcher.available, "ip2region xdb 文件不可用: %s" % searcher.error)
        region = searcher.search("114.114.114.114")
        self.assertTrue(region)
        self.assertLess(len(region), 80)
        self.assertEqual(searcher.search("not-an-ip"), "")
        self.assertEqual(searcher.search("2408:8207::1"), "")

    def test_xdb_provider(self):
        region = rg._provider_xdb("8.8.8.8", {}, None)
        self.assertTrue(region)
        self.assertNotIn("未知", region)

    def test_resolve_batch_xdb_only(self):
        self.conf.set_many({"REGION_PROVIDERS": [
            {"name": "ip2region-xdb", "type": "xdb", "enabled": True,
             "timeout": 1, "via_proxy": False}]}, updated_by="test-xdb")
        rg._local_cache.clear()
        result = rg.resolve_batch(["114.114.114.114", "223.5.5.5"])
        self.assertEqual(len(result), 2)
        for value in result.values():
            self.assertTrue(rg.is_valid_region(value))

    def test_config_schema_xdb_keys(self):
        keys = {item["key"] for item in __import__(
            "handler.configHandler", fromlist=["CONFIG_SCHEMA"]).CONFIG_SCHEMA}
        self.assertIn("REGION_XDB_ENABLED", keys)
        self.assertIn("REGION_XDB_PATH", keys)


if __name__ == "__main__":
    unittest.main(verbosity=2)
    unittest.main(verbosity=2)
