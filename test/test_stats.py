# -*- coding: utf-8 -*-
"""统计模块测试（helper/stats.py）
   Author :        jingting
   date：          2026/11/27

覆盖：
  - 池快照 / 抓取 / 检测记录的写入、读取、上限裁剪
  - 抓取源检测聚合（success_rate / consecutive_failures / last_ok）
  - 心跳 age、health 结构
  - API 统计（缓冲刷写、分钟序列连续补零、by_path/top_endpoints）
  - Redis 不可用时降级（不抛异常、返回默认值）
"""

import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

import pp_test_support as support

support.configure_env()

from db.kvStore import get_store  # noqa: E402
import helper.stats as stats_module  # noqa: E402
from helper.stats import (  # noqa: E402
    API_FLUSH_COUNT,
    CAP_CHECK,
    CAP_FETCH,
    CAP_POOL,
    CAP_SOURCE_CHECK,
    CAP_SOURCE_RUN,
    KEY_API_MIN,
    KEY_HEARTBEAT,
    KEY_POOL,
    KEY_SOURCE_STATS,
    Stats,
    _key,
)


class StatsTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.stats = Stats()
        self.assertIs(Stats(), self.stats)  # 单例契约

    def tearDown(self):
        support.flush_redis()

    def clear_api_buffer(self):
        with self.stats._api_lock:
            self.stats._api_buf = self.stats._empty_api_buffer()
            self.stats._api_last_flush = time.time()
        self.stats._api_backoff_until = 0.0


class ListRecordTest(StatsTestBase):
    def test_caps_match_contract(self):
        self.assertEqual(CAP_POOL, 2000)
        self.assertEqual(CAP_FETCH, 500)
        self.assertEqual(CAP_CHECK, 500)
        self.assertEqual(CAP_SOURCE_CHECK, 1000)
        self.assertEqual(CAP_SOURCE_RUN, 200)

    def test_pool_snapshot_record_and_read(self):
        self.stats.record_pool_snapshot({
            "ts": "2026-11-27 16:00:00", "epoch": 1000.0, "total": 5,
            "fetched_total": 50, "types": {"http": 5},
            "anonymous": {"2": 5}, "regions": {"浙江": 5},
        })
        snapshots = self.stats.pool_snapshots()
        self.assertEqual(len(snapshots), 1)
        snapshot = snapshots[0]
        for field in ("ts", "epoch", "total", "fetched_total", "types",
                      "anonymous", "regions"):
            self.assertIn(field, snapshot)
        self.assertEqual(snapshot["total"], 5)
        self.assertEqual(self.stats.latest_pool_snapshot()["total"], 5)

    def test_pool_snapshot_adds_default_ts_and_epoch(self):
        self.stats.record_pool_snapshot({"total": 0})
        snapshot = self.stats.latest_pool_snapshot()
        self.assertRegex(snapshot["ts"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertIsInstance(snapshot["epoch"], float)

    def test_pool_snapshot_order_and_limit(self):
        for index in range(3):
            self.stats.record_pool_snapshot({"total": index})
        snapshots = self.stats.pool_snapshots(limit=2)
        self.assertEqual([item["total"] for item in snapshots], [2, 1])
        self.assertEqual(self.stats.latest_pool_snapshot()["total"], 2)

    def test_pool_snapshot_cap_trimming(self):
        # 用内部写入方法验证 cap 裁剪（避免写入 2000+ 条拖慢测试）
        for index in range(5):
            self.stats._write_json_list(KEY_POOL, {"index": index}, cap=3)
        items = self.stats.pool_snapshots(limit=10)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["index"], 4)
        self.assertEqual(get_store().llen(_key(KEY_POOL)), 3)

    def test_fetch_run_record(self):
        self.stats.record_fetch_run({
            "started_at": "2026-11-27 16:00:00", "finished_at": "2026-11-27 16:01:00",
            "epoch": 1000.0, "duration_ms": 60000, "fetched": 10, "saved": 2,
            "sources": {"srcA": 10}, "trigger": "manual", "error": None,
        })
        self.stats.record_fetch_run({"fetched": 20, "saved": 3})
        runs = self.stats.fetch_runs()
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0]["fetched"], 20)
        self.assertEqual(runs[0]["trigger"], "schedule")  # 默认值补齐
        self.assertEqual(self.stats.latest_fetch_run()["fetched"], 20)

    def test_check_run_record(self):
        self.stats.record_check_run({
            "started_at": "2026-11-27 16:00:00", "finished_at": "2026-11-27 16:05:00",
            "epoch": 1000.0, "duration_ms": 300000, "checked": 10, "alive": 8,
            "removed": 2, "before": 10, "after": 8, "trigger": "schedule",
        })
        latest = self.stats.latest_check_run()
        self.assertEqual(latest["checked"], 10)
        self.assertEqual(latest["alive"], 8)
        self.assertEqual(latest["removed"], 2)
        self.assertEqual(len(self.stats.check_runs()), 1)

    def test_generic_list_cap_trimming(self):
        for index in range(5):
            self.stats._write_json_list("stats:fetch", {"index": index}, cap=CAP_FETCH)
        self.assertEqual(len(self.stats.fetch_runs(limit=10)), 5)
        for index in range(5):
            self.stats._write_json_list("stats:fetch", {"index": index}, cap=3)
        self.assertEqual(len(self.stats.fetch_runs(limit=10)), 3)


class SourceCheckStatsTest(StatsTestBase):
    def _result(self, status, **overrides):
        result = {
            "status": status, "count": 10, "valid": 5, "duration_ms": 100,
            "error": "", "samples": ["1.2.3.4:80"], "trigger": "manual",
            "checked_at": "2026-11-27 17:00:00", "epoch": 1000.0, "label": "标签",
        }
        result.update(overrides)
        return result

    def test_record_source_check_aggregate(self):
        first = self.stats.record_source_check("srcA", self._result("ok"))
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["check_count"], 1)
        self.assertEqual(first["ok_count"], 1)
        self.assertEqual(first["success_rate"], 100.0)
        self.assertEqual(first["last_ok"], "2026-11-27 17:00:00")
        self.assertEqual(first["label"], "标签")
        second = self.stats.record_source_check("srcA", self._result("fail", error="超时"))
        self.assertEqual(second["check_count"], 2)
        self.assertEqual(second["ok_count"], 1)
        self.assertEqual(second["consecutive_failures"], 1)
        self.assertEqual(second["success_rate"], 50.0)
        third = self.stats.record_source_check("srcA", self._result("degraded"))
        self.assertEqual(third["consecutive_failures"], 0)  # degraded 不算失败
        self.assertEqual(third["success_rate"], 33.33)
        self.assertEqual(third["last_ok"], "2026-11-27 17:00:00")
        aggregate = self.stats.source_stat("srcA")
        self.assertEqual(aggregate["check_count"], 3)
        self.assertEqual(aggregate["samples"], ["1.2.3.4:80"])

    def test_source_check_events_order_filter_limit(self):
        for status in ("ok", "degraded", "fail"):
            self.stats.record_source_check("srcA", self._result(status))
        self.stats.record_source_check("srcB", self._result("ok"))
        events = self.stats.source_check_events("srcA")
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0]["status"], "fail")  # 新 -> 旧
        self.assertEqual(len(self.stats.source_check_events("srcA", limit=2)), 2)
        self.assertEqual(len(self.stats.source_check_events()), 4)
        self.assertEqual(self.stats.source_check_events("no_such") , [])

    def test_samples_truncated(self):
        samples = ["10.0.0.%d:80" % i for i in range(50)]
        aggregate = self.stats.record_source_check(
            "srcA", self._result("ok", samples=samples))
        self.assertEqual(len(aggregate["samples"]), 20)

    def test_source_stats_and_remove(self):
        self.stats.record_source_check("srcA", self._result("ok"))
        self.stats.record_source_check("srcB", self._result("fail"))
        all_stats = self.stats.source_stats()
        self.assertEqual(sorted(all_stats.keys()), ["srcA", "srcB"])
        self.assertEqual(all_stats["srcA"]["status"], "ok")
        self.stats.remove_source_stat("srcA")
        self.assertIsNone(self.stats.source_stat("srcA"))
        self.assertIsNotNone(self.stats.source_stat("srcB"))
        # 删除后重新检测会从 0 重新聚合
        fresh = self.stats.record_source_check("srcA", self._result("ok"))
        self.assertEqual(fresh["check_count"], 1)

    def test_source_check_run(self):
        self.stats.record_source_check_run({
            "task_id": "srcchk_1", "started_at": "2026-11-27 17:00:00",
            "finished_at": "2026-11-27 17:01:00", "epoch": 1000.0,
            "duration_ms": 1000, "total": 3, "done": 3, "ok": 2,
            "degraded": 1, "fail": 0, "trigger": "manual", "results": [],
        })
        latest = self.stats.latest_source_check_run()
        self.assertEqual(latest["task_id"], "srcchk_1")
        self.assertEqual(latest["ok"], 2)
        self.assertEqual(len(self.stats.source_check_runs()), 1)

    def test_source_stat_missing(self):
        self.assertIsNone(self.stats.source_stat("no_such"))
        self.assertEqual(self.stats.source_stats(), {})

    def test_record_handles_malformed_input(self):
        aggregate = self.stats.record_source_check(None, None)
        self.assertEqual(aggregate["check_count"], 1)
        self.assertEqual(aggregate["status"], "unknown")
        self.stats.record_source_check("srcA", {"samples": "single-string"})
        self.assertEqual(self.stats.source_stat("srcA")["samples"], ["single-string"])


class ApiStatsTest(StatsTestBase):
    def test_incr_api_buffer_and_flush(self):
        self.clear_api_buffer()
        for _ in range(API_FLUSH_COUNT - 1):
            self.stats.incr_api("/get/", 200)
        # 未达阈值不落盘
        self.assertIsNone(get_store().hget(_key("stats:api_total"), "total"))
        self.stats.incr_api("/get/", 200)
        # 第 20 条触发自动刷写
        self.assertEqual(get_store().hget(_key("stats:api_total"), "total"), "20")

    def test_api_totals_structure(self):
        self.clear_api_buffer()
        for _ in range(3):
            self.stats.incr_api("/get/", 200)
        self.stats.incr_api("/get/", 500)
        self.stats.incr_api("pop", 200)
        self.stats.flush_api()
        totals = self.stats.api_totals()
        for field in ("requests_total", "errors_total", "requests_1h",
                      "errors_1h", "by_path", "top_endpoints"):
            self.assertIn(field, totals)
        self.assertEqual(totals["requests_total"], 5)
        self.assertEqual(totals["errors_total"], 1)
        self.assertEqual(totals["requests_1h"], 5)
        self.assertEqual(totals["errors_1h"], 1)
        self.assertEqual(totals["by_path"]["/get/"], 4)
        self.assertEqual(totals["by_path"]["/pop/"], 1)
        self.assertEqual(totals["top_endpoints"][0], {"path": "/get/", "count": 4})

    def test_api_series_zero_fill(self):
        self.clear_api_buffer()
        self.stats.incr_api("/get/", 200)
        self.stats.incr_api("/get/", 500)
        self.stats.flush_api()
        series = self.stats.api_series(5)
        for field in ("timestamps", "labels", "requests", "errors"):
            self.assertIn(field, series)
            self.assertEqual(len(series[field]), 5)
        self.assertEqual(sum(series["requests"]), 2)
        self.assertEqual(sum(series["errors"]), 1)
        self.assertRegex(series["labels"][-1], r"^\d{2}:\d{2}$")
        self.assertIsInstance(series["timestamps"][0], int)
        self.assertLess(series["timestamps"][0], series["timestamps"][-1])
        # 无请求的分钟补 0（不能缺项）
        self.assertEqual(series["requests"][0], 0)

    def test_api_series_minutes_clamped(self):
        self.assertEqual(len(self.stats.api_series(0)["requests"]), 1)
        self.assertEqual(len(self.stats.api_series(99999)["requests"]), 1440)

    def test_incr_api_normalizes_path(self):
        self.clear_api_buffer()
        self.stats.incr_api("/get/?type=http", 200)
        self.stats.incr_api("", 200)
        self.stats.incr_api("/x" * 200, 200)
        self.stats.flush_api()
        by_path = self.stats.api_totals()["by_path"]
        self.assertIn("/get/", by_path)
        self.assertIn("/", by_path)
        # 超长路径被截断到 120 字符
        self.assertTrue(all(len(path) <= 121 for path in by_path))

    def test_flush_api_without_buffer(self):
        self.clear_api_buffer()
        self.stats.flush_api()
        self.assertEqual(self.stats.api_totals()["requests_total"], 0)

    def test_trim_removes_old_minute_fields(self):
        old = (datetime.now() - timedelta(days=10)).strftime("%Y%m%d%H%M")
        recent = datetime.now().strftime("%Y%m%d%H%M")
        store = get_store()
        store.hset(_key(KEY_API_MIN), mapping={old: 5, "e_" + old: 1, recent: 2})
        self.stats.trim(7)
        remaining = store.hgetall(_key(KEY_API_MIN))
        self.assertNotIn(old, remaining)
        self.assertNotIn("e_" + old, remaining)
        self.assertIn(recent, remaining)


class HeartbeatAndHealthTest(StatsTestBase):
    def test_hb_set_get_age(self):
        self.stats.hb_set("server", {"pid": 7, "workers": 4})
        item = self.stats.hb_get("server")
        self.assertEqual(item["info"]["pid"], 7)
        self.assertLess(item["age"], 5)
        self.assertIsInstance(self.stats.hb_age("server"), float)
        self.assertIsNone(self.stats.hb_age("scheduler"))
        all_hb = self.stats.hb_get()
        self.assertIn("server", all_hb)
        self.assertNotIn("scheduler", all_hb)

    def test_hb_age_with_old_timestamp(self):
        get_store().hset_json(_key(KEY_HEARTBEAT), "scheduler",
                              {"ts": time.time() - 120, "info": {}})
        age = self.stats.hb_age("scheduler")
        self.assertGreater(age, 100)
        self.assertLess(age, 200)

    def test_hb_get_ignores_malformed_entries(self):
        get_store().hset(_key(KEY_HEARTBEAT), "bad", "not-json")
        self.assertIsNone(self.stats.hb_get("bad"))
        self.assertEqual(self.stats.hb_get(), {})

    def test_health_structure(self):
        health = self.stats.health()
        for field in ("redis", "scheduler", "server", "status"):
            self.assertIn(field, health)
        self.assertIn("ok", health["redis"])
        self.assertIn("latency_ms", health["redis"])
        for kind in ("scheduler", "server"):
            self.assertIn("online", health[kind])
            self.assertIn("heartbeat_age", health[kind])
        self.assertIn(health["status"], ("ok", "degraded"))
        self.assertTrue(health["redis"]["ok"])
        self.assertFalse(health["scheduler"]["online"])
        self.assertEqual(health["status"], "degraded")

    def test_health_online_when_all_components_heartbeat(self):
        self.stats.hb_set("server", {})
        self.stats.hb_set("scheduler", {})
        health = self.stats.health()
        self.assertTrue(health["scheduler"]["online"])
        self.assertTrue(health["server"]["online"])
        self.assertEqual(health["status"], "ok")


class SystemInfoTest(StatsTestBase):
    def test_system_info_shape(self):
        info = self.stats.system_info()
        for field in ("cpu_percent", "cpu_count", "load_avg", "uptime_seconds",
                      "memory", "disk"):
            self.assertIn(field, info)
        self.assertGreaterEqual(info["cpu_count"], 1)
        self.assertGreaterEqual(info["cpu_percent"], 0)
        self.assertLessEqual(info["cpu_percent"], 100)
        self.assertEqual(len(info["load_avg"]), 3)
        for key in ("total", "used", "percent"):
            self.assertIn(key, info["memory"])
            self.assertIn(key, info["disk"])
        self.assertIsInstance(info["uptime_seconds"], int)

    def test_process_info_shape(self):
        info = self.stats.process_info()
        self.assertEqual(info["pid"], __import__("os").getpid())
        self.assertGreaterEqual(info["rss_mb"], 0)
        self.assertGreaterEqual(info["threads"], 1)
        self.assertRegex(info["started_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

    def test_redis_info_shape(self):
        info = self.stats.redis_info()
        for field in ("ok", "latency_ms", "used_memory_human", "used_memory",
                      "connected_clients", "dbsize", "hit_rate"):
            self.assertIn(field, info)
        self.assertTrue(info["ok"])
        self.assertGreaterEqual(info["latency_ms"], 0)
        self.assertGreaterEqual(info["dbsize"], 0)
        self.assertIsInstance(info["used_memory_human"], str)


class DegradeTest(StatsTestBase):
    def _degraded(self):
        stack = [
            mock.patch.object(Stats, "_get_store", staticmethod(lambda: None)),
            mock.patch.object(Stats, "_get_redis", lambda self: None),
        ]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def test_reads_degrade_without_exception(self):
        self._degraded()
        self.assertEqual(self.stats.pool_snapshots(), [])
        self.assertIsNone(self.stats.latest_pool_snapshot())
        self.assertEqual(self.stats.fetch_runs(), [])
        self.assertIsNone(self.stats.latest_fetch_run())
        self.assertEqual(self.stats.check_runs(), [])
        self.assertIsNone(self.stats.latest_check_run())
        self.assertEqual(self.stats.source_stats(), {})
        self.assertIsNone(self.stats.source_stat("x"))
        self.assertEqual(self.stats.source_check_events(), [])
        self.assertEqual(self.stats.source_check_runs(), [])
        self.assertIsNone(self.stats.latest_source_check_run())
        totals = self.stats.api_totals()
        self.assertEqual(totals["requests_total"], 0)
        self.assertEqual(totals["top_endpoints"], [])
        series = self.stats.api_series(3)
        self.assertEqual(series["requests"], [0, 0, 0])
        self.assertIsNone(self.stats.hb_get("server"))
        self.assertIsNone(self.stats.hb_age("server"))
        self.assertEqual(self.stats.hb_get(), {})
        self.assertEqual(self.stats.health()["status"], "degraded")
        self.assertFalse(self.stats.redis_info()["ok"])

    def test_writes_degrade_without_exception(self):
        self._degraded()
        self.stats.record_pool_snapshot({"total": 1})
        self.stats.record_fetch_run({"fetched": 1})
        self.stats.record_check_run({"checked": 1})
        aggregate = self.stats.record_source_check("x", {"status": "ok"})
        self.assertEqual(aggregate["check_count"], 1)
        self.stats.record_source_check_run({"total": 1})
        self.stats.incr_api("/get/")
        self.stats.flush_api()
        self.stats.hb_set("server", {})
        self.stats.remove_source_stat("x")
        self.stats.trim(7)

    def test_malformed_arguments_do_not_raise(self):
        self.stats.record_pool_snapshot(None)
        self.stats.record_fetch_run("not-a-dict")
        self.stats.record_check_run([])
        self.stats.record_source_check(None, None)
        self.stats.record_source_check_run(None)
        self.stats.incr_api(None, None, None)
        self.stats.hb_set("", None)
        self.stats.trim("bad-retention")
        self.stats.flush_api()


if __name__ == "__main__":
    unittest.main(verbosity=2)
