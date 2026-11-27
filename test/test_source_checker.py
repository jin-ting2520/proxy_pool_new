# -*- coding: utf-8 -*-
"""抓取源可用性检测测试（helper/sourceChecker.py + helper/stats.py 聚合）
   Author :        jingting
   date：          2026/11/27

覆盖：
  - ok / degraded / fail 判定（0 条、全空、异常、超时）
  - threshold_should_disable / _is_valid_proxy
  - 检测结果写入 Stats 的 success_rate / consecutive_failures 聚合
  - 批量检测进度（running/done）与启动互斥（CheckRunning）
  - 自动禁用阈值联动

所有抓取器均被 mock（monkeypatch SourceHandler.resolve_fetcher），不访问外网。
"""

import contextlib
import time
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

from db.kvStore import get_store  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from handler.sourceHandler import SourceError, SourceHandler  # noqa: E402
from helper.sourceChecker import (  # noqa: E402
    LOCK_KEY,
    PROGRESS_KEY,
    CheckRunning,
    SourceChecker,
    _is_valid_proxy,
    threshold_should_disable,
)
from helper.stats import Stats  # noqa: E402

SOURCE_A = "chk_source_a"
SOURCE_B = "chk_source_b"
_MISSING = object()


def _resolver(fetch_callable):
    """构造 SourceHandler.resolve_fetcher 的替身：返回一个无参可调用对象。"""

    def resolve(self, name):
        return fetch_callable

    return resolve


@contextlib.contextmanager
def patched_fetcher(fetch_callable):
    with mock.patch.object(SourceHandler, "resolve_fetcher", _resolver(fetch_callable)):
        yield


@contextlib.contextmanager
def override_conf(**attrs):
    """临时覆盖 ConfigHandler 单例属性（用于把超时缩短到秒级）。"""
    conf = ConfigHandler()
    saved = {}
    for key, value in attrs.items():
        saved[key] = conf.__dict__.get(key, _MISSING)
        setattr(conf, key, value)
    try:
        yield conf
    finally:
        for key, old in saved.items():
            if old is _MISSING:
                try:
                    delattr(conf, key)
                except AttributeError:
                    pass
            else:
                setattr(conf, key, old)


def make_source(name, **overrides):
    payload = {
        "name": name,
        "label": name,
        "urls": ["https://example.com/proxies.txt"],
        "parser": "regex",
        "regex": r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+",
        "category": "其他",
    }
    payload.update(overrides)
    return payload


class CheckerTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        SourceHandler._invalidate_cache()
        handler = SourceHandler()
        handler.add_source(make_source(SOURCE_A))
        handler.add_source(make_source(SOURCE_B))
        self.checker = SourceChecker()
        self.stats = Stats()

    def tearDown(self):
        try:
            SourceHandler._invalidate_cache()
        finally:
            support.flush_redis()


class ValidatorHelperTest(unittest.TestCase):
    def test_is_valid_proxy(self):
        valid = ["1.2.3.4:80", "255.255.255.255:65535", "user:pass@1.2.3.4:8080",
                 "1.1.1.1:1"]
        invalid = ["1.2.3.4:0", "1.2.3.4:65536", "999.1.1.1:80", "1.2.3.4",
                   "1.2.3.4:80:90", "", None, " 1.2.3.4:80 ", "01.2.3.4:80",
                   "1.2.3.4:-1", 12345, b"1.2.3.4:80"]
        for proxy in valid:
            with self.subTest(proxy=proxy):
                self.assertTrue(_is_valid_proxy(proxy))
        for proxy in invalid:
            with self.subTest(proxy=proxy):
                self.assertFalse(_is_valid_proxy(proxy))

    def test_threshold_should_disable(self):
        enabled = {"enabled": True}
        disabled = {"enabled": False}
        self.assertFalse(threshold_should_disable(enabled, {"status": "fail"}, 0, 9))
        self.assertFalse(threshold_should_disable(enabled, {"status": "fail"}, 2, 1))
        self.assertTrue(threshold_should_disable(enabled, {"status": "fail"}, 2, 2))
        self.assertTrue(threshold_should_disable(enabled, {"status": "fail"}, 2, 3))
        self.assertFalse(threshold_should_disable(disabled, {"status": "fail"}, 2, 9))
        self.assertFalse(threshold_should_disable(enabled, {"status": "ok"}, 2, 9))
        self.assertFalse(threshold_should_disable(enabled, {"status": "degraded"}, 2, 9))
        self.assertFalse(threshold_should_disable(enabled, {"status": "fail"}, -1, 9))


class ConsumeTest(CheckerTestBase):
    def test_consume_ok_and_limits(self):
        def generator():
            yield from ["1.2.3.4:80", "bad", "5.6.7.8:8080", "", "9.9.9.9:9999"]

        state = {"count": 0, "valid": 0, "samples": [], "error": ""}
        payload = self.checker._consume(generator, state, limit=100, timeout=10)
        self.assertTrue(payload["ok"])
        self.assertEqual(state["count"], 4)  # 空字符串被跳过，但仍计入其它
        self.assertEqual(state["valid"], 3)
        self.assertEqual(len(state["samples"]), 3)

    def test_consume_sample_limit(self):
        def generator():
            for i in range(10):
                yield "10.0.0.%d:80" % i

        state = {"count": 0, "valid": 0, "samples": [], "error": ""}
        self.checker._consume(generator, state, limit=3, timeout=10)
        self.assertEqual(state["count"], 3)
        self.assertLessEqual(len(state["samples"]), 5)

    def test_consume_exception(self):
        def generator():
            yield "1.2.3.4:80"
            raise RuntimeError("源接口不可用")

        state = {"count": 0, "valid": 0, "samples": [], "error": ""}
        payload = self.checker._consume(generator, state, limit=100, timeout=10)
        self.assertFalse(payload["ok"])
        self.assertIn("RuntimeError", payload["error"])
        self.assertIn("源接口不可用", payload["error"])
        self.assertEqual(state["count"], 1)

    def test_consume_timeout(self):
        def generator():
            yield "1.2.3.4:80"
            time.sleep(2)

        state = {"count": 0, "valid": 0, "samples": [], "error": ""}
        started = time.time()
        payload = self.checker._consume(generator, state, limit=100, timeout=1)
        elapsed = time.time() - started
        self.assertFalse(payload["ok"])
        self.assertTrue(payload.get("timeout"))
        self.assertIn("检测超时", payload["error"])
        self.assertLess(elapsed, 1.8)
        self.assertEqual(state["count"], 1)


class CheckSourceTest(CheckerTestBase):
    def test_check_ok(self):
        with patched_fetcher(lambda: iter(["1.2.3.4:80", "5.6.7.8:8080", "bad-token"])):
            result = self.checker.check_source(SOURCE_A, trigger="manual")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["valid"], 2)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["name"], SOURCE_A)
        self.assertGreaterEqual(result["duration_ms"], 0)
        self.assertLessEqual(len(result["samples"]), 5)
        self.assertIn("success_rate", result)
        self.assertEqual(result["check_count"], 1)
        self.assertEqual(result["success_rate"], 100.0)
        aggregated = self.stats.source_stat(SOURCE_A)
        self.assertEqual(aggregated["status"], "ok")
        self.assertEqual(aggregated["valid"], 2)
        self.assertEqual(aggregated["check_count"], 1)

    def test_check_zero_proxies_is_fail(self):
        with patched_fetcher(lambda: iter(())):
            result = self.checker.check_source(SOURCE_A, trigger="manual")
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["count"], 0)
        self.assertIn("未抓取到任何代理", result["error"])
        self.assertEqual(result["consecutive_failures"], 1)

    def test_check_degraded_when_valid_below_threshold(self):
        ConfigHandler().set_many({"SOURCE_MIN_VALID": 3})
        try:
            with patched_fetcher(lambda: iter(["1.2.3.4:80", "bad-token"])):
                result = self.checker.check_source(SOURCE_A, trigger="manual")
        finally:
            ConfigHandler().reset(["SOURCE_MIN_VALID"])
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["valid"], 1)
        self.assertIn("格式合法", result["error"])
        # degraded 不算失败：consecutive_failures 归零
        self.assertEqual(result["consecutive_failures"], 0)

    def test_check_exception_is_fail_with_error(self):
        def generator():
            yield "1.2.3.4:80"
            raise RuntimeError("boom")

        with patched_fetcher(generator):
            result = self.checker.check_source(SOURCE_A, trigger="manual")
        self.assertEqual(result["status"], "fail")
        self.assertIn("RuntimeError", result["error"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["consecutive_failures"], 1)

    def test_check_timeout_without_data_is_fail(self):
        def generator():
            time.sleep(2)
            yield "1.2.3.4:80"

        with override_conf(sourceCheckTimeout=1):
            with patched_fetcher(generator):
                result = self.checker.check_source(SOURCE_A, trigger="manual")
        self.assertEqual(result["status"], "fail")
        self.assertIn("超时", result["error"])
        self.assertEqual(result["count"], 0)

    def test_check_timeout_with_partial_data_is_degraded(self):
        def generator():
            yield "1.2.3.4:80"
            time.sleep(2)
            yield "5.6.7.8:80"

        with override_conf(sourceCheckTimeout=1):
            with patched_fetcher(generator):
                result = self.checker.check_source(SOURCE_A, trigger="manual")
        # 超时但已抓到数据：区分「源慢」与「源挂」
        self.assertEqual(result["status"], "degraded")
        self.assertIn("超时", result["error"])
        self.assertEqual(result["count"], 1)

    def test_check_unknown_source_raises(self):
        with self.assertRaises(SourceError) as ctx:
            self.checker.check_source("no_such_source")
        self.assertEqual(ctx.exception.code, "source_not_found")

    def test_check_resolve_failure_recorded_as_fail(self):
        with mock.patch.object(SourceHandler, "resolve_fetcher",
                               side_effect=SourceError("抓取器缺失", code="fetcher_missing")):
            result = self.checker.check_source(SOURCE_A, trigger="manual")
        self.assertEqual(result["status"], "fail")
        self.assertIn("抓取器缺失", result["error"])

    def test_aggregate_success_rate_and_consecutive_failures(self):
        with patched_fetcher(lambda: iter(["1.2.3.4:80"])):
            ok = self.checker.check_source(SOURCE_A, trigger="manual")
        with patched_fetcher(lambda: iter(["bad-token"])):
            degraded = self.checker.check_source(SOURCE_A, trigger="manual")
        with patched_fetcher(lambda: iter(())):
            failed = self.checker.check_source(SOURCE_A, trigger="manual")
        self.assertEqual(ok["check_count"], 1)
        self.assertEqual(degraded["check_count"], 2)
        self.assertEqual(degraded["consecutive_failures"], 0)
        self.assertEqual(failed["check_count"], 3)
        self.assertEqual(failed["consecutive_failures"], 1)
        # ok_count=1 / check_count=3
        self.assertEqual(failed["success_rate"], 33.33)
        self.assertTrue(failed["last_ok"])
        aggregated = self.stats.source_stat(SOURCE_A)
        self.assertEqual(aggregated["ok_count"], 1)
        self.assertEqual(aggregated["check_count"], 3)
        self.assertEqual(aggregated["consecutive_failures"], 1)
        events = self.stats.source_check_events(SOURCE_A)
        self.assertEqual(len(events), 3)

    def test_check_records_trigger(self):
        with patched_fetcher(lambda: iter(["1.2.3.4:80"])):
            self.checker.check_source(SOURCE_A, trigger="schedule")
        events = self.stats.source_check_events(SOURCE_A)
        self.assertEqual(events[0]["trigger"], "schedule")

    def test_auto_disable_threshold(self):
        ConfigHandler().set_many({"SOURCE_AUTO_DISABLE_THRESHOLD": 1})
        try:
            with patched_fetcher(lambda: iter(())):
                result = self.checker.check_source(SOURCE_A, trigger="manual")
            self.assertTrue(result["auto_disabled"])
            self.assertEqual(result["consecutive_failures"], 1)
            SourceHandler._invalidate_cache()
            self.assertFalse(SourceHandler().get_source(SOURCE_A)["enabled"])
        finally:
            ConfigHandler().reset(["SOURCE_AUTO_DISABLE_THRESHOLD"])
            SourceHandler._invalidate_cache()

    def test_auto_disable_disabled_when_threshold_zero(self):
        with patched_fetcher(lambda: iter(())):
            result = self.checker.check_source(SOURCE_A, trigger="manual")
        self.assertFalse(result["auto_disabled"])
        SourceHandler._invalidate_cache()
        self.assertTrue(SourceHandler().get_source(SOURCE_A)["enabled"])


class BatchCheckTest(CheckerTestBase):
    def _slow_fetcher(self, delay=0.25):
        def generator():
            time.sleep(delay)
            yield "1.2.3.4:80"

        return generator

    def test_start_async_mutex_and_progress(self):
        fetch = self._slow_fetcher()
        with patched_fetcher(fetch):
            task = self.checker.start_async(names=[SOURCE_A, SOURCE_B], trigger="manual")
            self.assertRegex(task["task_id"], r"^srcchk_\d+_[0-9a-f]{6}$")
            self.assertEqual(task["state"], "running")
            self.assertEqual(task["total"], 2)
            with self.assertRaises(CheckRunning) as ctx:
                self.checker.start_async(names=[SOURCE_A], trigger="manual")
            self.assertEqual(ctx.exception.task_id, task["task_id"])
            status = self.checker.status()
            self.assertTrue(status["running"])
            self.assertEqual(status["task_id"], task["task_id"])
            # 等待后台线程完成（mock 抓取很快）
            deadline = time.time() + 10
            while self.checker.status().get("running") and time.time() < deadline:
                time.sleep(0.05)
        status = self.checker.status()
        self.assertFalse(status["running"])
        self.assertEqual(status["total"], 2)
        self.assertEqual(status["done"], 2)
        self.assertIsNone(status["current"])
        self.assertEqual(len(status["results"]), 2)
        self.assertTrue(status["finished_at"])
        # 锁已释放，可再次启动
        self.assertFalse(get_store().exists(LOCK_KEY))
        runs = self.stats.source_check_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["total"], 2)
        self.assertEqual(runs[0]["done"], 2)

    def test_start_async_empty_names_uses_enabled_sources(self):
        with patched_fetcher(lambda: iter(["1.2.3.4:80"])):
            task = self.checker.start_async(names=None, trigger="manual")
            deadline = time.time() + 20
            while self.checker.status().get("running") and time.time() < deadline:
                time.sleep(0.05)
        self.assertGreaterEqual(task["total"], 17)

    def test_check_many_filters_unknown_names(self):
        with patched_fetcher(lambda: iter(["1.2.3.4:80"])):
            summary = self.checker.check_many(names=[SOURCE_A, "no_such_source"],
                                              trigger="manual")
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["done"], 1)
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(len(summary["results"]), 1)

    def test_check_many_status_results(self):
        with patched_fetcher(lambda: iter(["1.2.3.4:80", "bad-token"])):
            summary = self.checker.check_many(names=[SOURCE_A, SOURCE_B], trigger="schedule")
        status = self.checker.status()
        self.assertFalse(status["running"])
        self.assertEqual(status["done"], 2)
        self.assertEqual(status["trigger"], "schedule")
        self.assertEqual(status["results"], summary["results"])
        self.assertEqual(summary["ok"], 2)

    def test_status_without_progress(self):
        status = self.checker.status()
        self.assertFalse(status["running"])
        self.assertIsNone(status["task_id"])
        self.assertEqual(status["total"], 0)
        self.assertEqual(status["results"], [])

    def test_status_corrects_stale_running_without_lock(self):
        get_store().set_json(PROGRESS_KEY, {
            "running": True, "task_id": "srcchk_stale", "total": 3, "done": 1,
            "results": [], "current": SOURCE_A,
        })
        status = self.checker.status()
        self.assertFalse(status["running"])
        self.assertIn("检测进程已退出", status["error"])
        # 校正结果写回 Redis
        cached = get_store().get_json(PROGRESS_KEY)
        self.assertFalse(cached["running"])

    def test_is_running(self):
        self.assertFalse(self.checker.is_running())
        get_store().set_json(PROGRESS_KEY, {"running": True, "task_id": "x"})
        get_store().set(LOCK_KEY, "token")
        self.assertTrue(self.checker.is_running())
        get_store().delete(LOCK_KEY)


if __name__ == "__main__":
    unittest.main(verbosity=2)
