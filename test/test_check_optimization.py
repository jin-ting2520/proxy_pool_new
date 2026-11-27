# -*- coding: utf-8 -*-
"""检测链路优化测试（helper/check.py，v3.1）

覆盖：
  - CHECK_USE_EXISTING_TYPES：已分类代理只复检已有类型（含依赖基础类型），新代理仍全类型检测
  - 匿名级别按 ANONYMITY_RECHECK_DAYS 复检；失败不覆盖已知值
  - 地区只读缓存（校验链路不发起外网查询）
  - queue.join 死锁回归（validator 抛异常时仍 task_done）
"""

import asyncio
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

import helper.check as check  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from helper.proxy import Proxy  # noqa: E402
from helper.validator import ProxyValidator  # noqa: E402

ALL_LISTS = ("http_validator", "httptohttps_validator", "https_validator",
             "socks4_validator", "socks4tohttps_validator",
             "socks5_validator", "socks5tohttps_validator")


def make_validator(result=True, calls=None, name=""):
    async def validator(proxy_addr):
        if calls is not None:
            calls.append(name)
        return result

    return validator


class CheckOptimizationTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()
        support.set_config({"CHECK_USE_EXISTING_TYPES": True})
        self.calls = []
        self._patchers = []
        results = {
            "http": True, "httptohttps": True, "https": True, "socks4": True,
            "socks4tohttps": True, "socks5": True, "socks5tohttps": True,
        }
        for list_name in ALL_LISTS:
            key = list_name.replace("_validator", "")
            patcher = mock.patch.object(
                ProxyValidator, list_name,
                [make_validator(results[key], self.calls, key)])
            patcher.start()
            self._patchers.append(patcher)
        # 默认不触发外网匿名/地区查询
        self.detect_mock = mock.AsyncMock(return_value={"level": None, "origin": ""})
        patcher = mock.patch("helper.anonymity.detect_anonymity", self.detect_mock)
        patcher.start()
        self._patchers.append(patcher)

    def tearDown(self):
        for patcher in reversed(self._patchers):
            patcher.stop()
        try:
            self.conf.reset(None, updated_by="test-check")
        finally:
            self.conf._invalidate_cache()
            support.flush_redis()

    def set_result(self, name, result):
        """覆盖某个校验器的返回结果。"""
        for list_name in ALL_LISTS:
            if list_name.replace("_validator", "") == name:
                setattr(ProxyValidator, list_name,
                        [make_validator(result, self.calls, name)])

    def run_validator(self, proxy, work_type="use"):
        return asyncio.run(check.DoValidator.validator(proxy, work_type))


class ExistingTypesTest(CheckOptimizationTestBase):
    def test_only_existing_types_checked(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["socks5"])
        result = self.run_validator(proxy)
        self.assertTrue(result.last_status)
        self.assertEqual(sorted(self.calls), ["socks5"])
        self.assertEqual(result.proxy_type, ["socks5"])

    def test_dependency_base_type_checked(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["httptohttps"])
        result = self.run_validator(proxy)
        self.assertEqual(sorted(self.calls), ["http", "httptohttps"])
        self.assertEqual(result.proxy_type, ["http", "httptohttps"])

    def test_dependency_not_checked_when_base_fails(self):
        self.set_result("http", False)
        proxy = Proxy("1.2.3.4:80", proxy_type=["httptohttps"])
        result = self.run_validator(proxy)
        self.assertEqual(sorted(self.calls), ["http"])
        self.assertFalse(result.last_status)
        self.assertEqual(result.fail_count, 1)

    def test_new_proxy_full_detection(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=[])
        result = self.run_validator(proxy)
        # 全类型检测：4 个基础类型 + 3 个依赖类型全部执行
        self.assertEqual(sorted(self.calls), sorted(check.ALL_PROXY_TYPES))
        self.assertEqual(sorted(result.proxy_type), sorted(check.ALL_PROXY_TYPES))

    def test_flag_off_runs_full_detection(self):
        support.set_config({"CHECK_USE_EXISTING_TYPES": False})
        proxy = Proxy("1.2.3.4:80", proxy_type=["socks5"])
        self.run_validator(proxy)
        self.assertEqual(sorted(self.calls), sorted(check.ALL_PROXY_TYPES))

    def test_check_count_and_last_time(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], check_count=2,
                      fail_count=2)
        result = self.run_validator(proxy)
        self.assertEqual(result.check_count, 3)
        self.assertTrue(result.last_time)
        self.assertEqual(result.fail_count, 1)  # 成功时失败计数递减

    def test_all_failed_increments_fail_count(self):
        for name in ("http", "https", "socks4", "socks5"):
            self.set_result(name, False)
        proxy = Proxy("1.2.3.4:80", proxy_type=[], fail_count=2,
                      anonymous="非HTTP代理")
        result = self.run_validator(proxy)
        self.assertFalse(result.last_status)
        self.assertEqual(result.fail_count, 3)
        self.assertEqual(result.anonymous, -1)


class AnonymityRecheckTest(CheckOptimizationTestBase):
    def test_known_fresh_not_rechecked(self):
        import datetime

        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=2,
                      anonymous_time=now)
        self.run_validator(proxy)
        self.assertFalse(self.detect_mock.called)

    def test_unknown_detected_and_updated(self):
        self.detect_mock.return_value = {"level": 2, "origin": "1.2.3.4"}
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=-1)
        result = self.run_validator(proxy)
        self.assertTrue(self.detect_mock.called)
        self.assertEqual(result.anonymous, 2)
        self.assertTrue(result.anonymous_time)

    def test_stale_detected(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=1,
                      anonymous_time="2020-01-01 00:00:00")
        self.detect_mock.return_value = {"level": 2}
        result = self.run_validator(proxy)
        self.assertTrue(self.detect_mock.called)
        self.assertEqual(result.anonymous, 2)

    def test_detection_failure_keeps_known_value(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=1,
                      anonymous_time="2020-01-01 00:00:00")
        self.detect_mock.return_value = {"level": None}
        result = self.run_validator(proxy)
        self.assertEqual(result.anonymous, 1)

    def test_detection_exception_keeps_known_value(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=1,
                      anonymous_time="2020-01-01 00:00:00")
        self.detect_mock.side_effect = RuntimeError("network down")
        result = self.run_validator(proxy)
        self.assertEqual(result.anonymous, 1)

    def test_recheck_days_zero_always_detects(self):
        import datetime

        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        support.set_config({"ANONYMITY_RECHECK_DAYS": 0})
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=2,
                      anonymous_time=now)
        self.detect_mock.return_value = {"level": 1}
        result = self.run_validator(proxy)
        self.assertTrue(self.detect_mock.called)
        self.assertEqual(result.anonymous, 1)

    def test_unknown_not_overwritten_to_non_unknown_on_failure(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=1,
                      anonymous_time="2020-01-01 00:00:00")
        self.detect_mock.return_value = {"level": None}
        self.run_validator(proxy)
        self.assertEqual(proxy.anonymous, 1)


class RegionCacheReadTest(CheckOptimizationTestBase):
    def test_raw_check_reads_region_cache_only(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], region="")
        with mock.patch("helper.region.cached_region", return_value="浙江省杭州市") as cached_mock:
            with mock.patch("helper.region.resolve_single",
                            side_effect=AssertionError("should not query network")):
                result = self.run_validator(proxy, work_type="raw")
        self.assertTrue(cached_mock.called)
        self.assertEqual(result.region, "浙江省杭州市")
        self.assertTrue(result.region_time)

    def test_use_check_does_not_touch_region(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], region="")
        with mock.patch("helper.region.cached_region",
                        side_effect=AssertionError("should not read region")):
            self.run_validator(proxy, work_type="use")
        self.assertEqual(proxy.region, "")

    def test_valid_region_kept(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], region="浙江省")
        with mock.patch("helper.region.cached_region",
                        side_effect=AssertionError("should not read region")):
            self.run_validator(proxy, work_type="raw")
        self.assertEqual(proxy.region, "浙江省")


class QueueJoinRegressionTest(unittest.TestCase):
    """validator 抛异常时 queue.join() 不能死锁（v3.0 P0 回归）。"""

    def setUp(self):
        self.redis = support.flush_redis()

    def tearDown(self):
        support.flush_redis()

    def test_worker_task_done_on_exception(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"])

        async def scenario():
            queue = asyncio.Queue()
            queue.put_nowait(proxy)
            with mock.patch.object(check.DoValidator, "validator",
                                   side_effect=RuntimeError("boom")):
                await check.worker("test-worker", "use", queue)
            await asyncio.wait_for(queue.join(), timeout=2)
            return queue.qsize()

        self.assertEqual(asyncio.run(scenario()), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
