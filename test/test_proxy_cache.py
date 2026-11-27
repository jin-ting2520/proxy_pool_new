# -*- coding: utf-8 -*-
"""Redis 代理池缓存测试（db/redisClient.py）
   Author :        jingting
   date：          2026/11/27

覆盖 v3.0 新增的「池版本号 + 进程内只读缓存」：
  - get 返回 dict / 无数据返回 None；getAll / getCount 结构
  - 缓存命中（同版本不重复全量读取）、版本号变化失效、5 秒 TTL 兜底
  - pop 返回并删除；put/update/delete/clear/changeTable 语义
  - 多线程并发读不抛异常
"""

import time
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

from redis import Redis  # noqa: E402

from db.redisClient import POOL_VERSION_KEY, RedisClient  # noqa: E402
from helper.proxy import Proxy  # noqa: E402

TABLE = "cache_test_proxy"


def make_proxy(proxy, proxy_type=None, region="", anonymous=2, source="srcA"):
    return Proxy(
        proxy=proxy,
        proxy_type=proxy_type if proxy_type is not None else ["http", "httptohttps"],
        region=region,
        anonymous=anonymous,
        source=source,
        last_status=True,
        last_time="2026-11-27 17:00:00",
        check_count=3,
    )


class ProxyCacheTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.raw = Redis.from_url(support.REDIS_URL, decode_responses=True)
        self.raw.delete(TABLE)
        self.client = self._new_client()

    def tearDown(self):
        try:
            self.client.changeTable(TABLE)
            self.client.clear()
        except Exception:
            pass
        support.flush_redis()

    @staticmethod
    def _new_client():
        return RedisClient(host="127.0.0.1", port=6379, username=None,
                           password=None, db=4)

    def _bind(self, client=None):
        client = client or self.client
        client.changeTable(TABLE)
        client.clear()
        return client


class BasicOperationTest(ProxyCacheTestBase):
    def test_get_returns_none_when_empty(self):
        self._bind()
        self.assertIsNone(self.client.get("", "", -1))
        self.assertEqual(self.client.getAll("", "", -1), [])
        self.assertEqual(self.client.getCount(), {"total": 0})

    def test_put_and_get_returns_dict(self):
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080"))
        item = self.client.get("", "", -1)
        self.assertIsInstance(item, dict)
        self.assertEqual(item["proxy"], "1.2.3.4:8080")
        self.assertEqual(item["proxy_type"], ["http", "httptohttps"])
        self.assertEqual(self.client.getCount(), {"total": 1})
        # 返回的是副本：上层修改不污染缓存
        item["proxy"] = "hacked"
        self.assertEqual(self.client.get("", "", -1)["proxy"], "1.2.3.4:8080")

    def test_get_all_structure_and_filters(self):
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080", ["http"], region="香港", anonymous=2))
        self.client.put(make_proxy("5.6.7.8:9090", ["socks5"], region="台湾", anonymous=1))
        self.assertEqual(len(self.client.getAll("", "", -1)), 2)
        self.assertEqual(len(self.client.getAll("http", "", -1)), 1)
        self.assertEqual(len(self.client.getAll("socks5", "", -1)), 1)
        self.assertEqual(len(self.client.getAll("socks4", "", -1)), 0)
        self.assertEqual(len(self.client.getAll("", "香港", -1)), 1)
        self.assertEqual(len(self.client.getAll("", "", 2)), 1)
        self.assertEqual(len(self.client.getAll("", "", -1)), 2)

    def test_put_twice_updates_without_duplicate(self):
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080", region="香港"))
        self.client.put(make_proxy("1.2.3.4:8080", region="上海"))
        self.assertEqual(self.client.getCount(), {"total": 1})
        self.assertEqual(self.client.get("", "", -1)["region"], "上海")

    def test_pop_returns_and_deletes(self):
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080"))
        popped = self.client.pop("", "", -1)
        self.assertIsInstance(popped, dict)
        self.assertEqual(popped["proxy"], "1.2.3.4:8080")
        self.assertEqual(self.client.getCount(), {"total": 0})
        self.assertIsNone(self.client.get("", "", -1))
        self.assertIsNone(self.client.pop("", "", -1))

    def test_delete_and_exists(self):
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080"))
        self.assertTrue(self.client.exists("1.2.3.4:8080"))
        self.assertEqual(self.client.delete("1.2.3.4:8080"), 1)
        self.assertFalse(self.client.exists("1.2.3.4:8080"))
        self.assertEqual(self.client.getCount(), {"total": 0})

    def test_clear(self):
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080"))
        self.client.put(make_proxy("5.6.7.8:9090"))
        self.assertEqual(self.client.clear(), 1)
        self.assertEqual(self.client.getCount(), {"total": 0})

    def test_change_table_isolation(self):
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080"))
        self.client.changeTable(TABLE + "_other")
        self.assertEqual(self.client.getCount(), {"total": 0})
        self.client.changeTable(TABLE)
        self.assertEqual(self.client.getCount(), {"total": 1})
        self.raw.delete(TABLE + "_other")

    def test_test_returns_none_when_healthy(self):
        self._bind()
        self.assertIsNone(self.client.test())


class CacheTest(ProxyCacheTestBase):
    def test_cache_hit_does_not_require_full_read(self):
        # 通过劫持 HVALS 统计全量读取次数：命中缓存时不应再次全量读取
        self._bind()
        self.client.put(make_proxy("1.2.3.4:8080"))
        self.client.get("", "", -1)  # 预热缓存
        real_hvals = self.raw.hvals
        calls = {"count": 0}
        conn = self.client._RedisClient__conn

        def counting_hvals(name):
            calls["count"] += 1
            return real_hvals(name)

        conn.hvals = counting_hvals
        try:
            for _ in range(5):
                self.client.get("", "", -1)
                self.client.getAll("", "", -1)
                self.client.getCount()
        finally:
            del conn.hvals
        self.assertEqual(calls["count"], 0)

    def test_version_change_invalidates_cache(self):
        self._bind()
        other = self._new_client()
        other.changeTable(TABLE)
        self.assertEqual(other.getCount(), {"total": 0})
        # 模拟其它进程写入：直接写 hash 并更新版本号（版本号为秒级时间戳，
        # 同一秒内的多次写入不会改变版本号，这里显式推进版本以模拟下一轮的写入）
        self.client.put(make_proxy("1.2.3.4:8080"))
        version = int(self.raw.get(POOL_VERSION_KEY) or 0)
        self.raw.set(POOL_VERSION_KEY, version + 5000)
        self.assertEqual(other.getCount(), {"total": 1})
        version = int(self.raw.get(POOL_VERSION_KEY) or 0)
        self.raw.hset(TABLE, "5.6.7.8:9090", make_proxy("5.6.7.8:9090").to_json)
        self.raw.set(POOL_VERSION_KEY, version + 1000)
        self.assertEqual(other.getCount(), {"total": 2})

    def test_ttl_fallback_without_version_change(self):
        self._bind()
        other = self._new_client()
        other.changeTable(TABLE)
        self.assertEqual(other.getCount(), {"total": 0})
        # 绕过版本号直接写 hash（模拟漏递增的异常场景）
        self.raw.hset(TABLE, "5.6.7.8:9090", make_proxy("5.6.7.8:9090").to_json)
        self.assertEqual(other.getCount(), {"total": 0})  # 5 秒内仍命中旧缓存
        with mock.patch("db.redisClient.time.time", return_value=time.time() + 6):
            self.assertEqual(other.getCount(), {"total": 1})  # TTL 兜底后重新加载

    def test_pop_invalidates_cache(self):
        self._bind()
        other = self._new_client()
        other.changeTable(TABLE)
        self.client.put(make_proxy("1.2.3.4:8080"))
        self.assertEqual(other.getCount(), {"total": 1})
        other.pop("", "", -1)
        self.assertEqual(other.getCount(), {"total": 0})
        self.client.changeTable(TABLE)
        self.assertEqual(self.client.getCount(), {"total": 0})

    def test_concurrent_reads(self):
        import threading

        self._bind()
        for index in range(20):
            self.client.put(make_proxy("10.0.0.%d:80" % index))
        errors = []

        def worker():
            try:
                for _ in range(25):
                    items = self.client.getAll("", "", -1)
                    assert len(items) == 20, len(items)
                    got = self.client.get("", "", -1)
                    assert isinstance(got, dict)
                    assert self.client.getCount() == {"total": 20}
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(errors, [])
        self.assertEqual(self.client.getCount(), {"total": 20})


if __name__ == "__main__":
    unittest.main(verbosity=2)
