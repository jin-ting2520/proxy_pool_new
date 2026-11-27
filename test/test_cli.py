# -*- coding: utf-8 -*-
"""运维 CLI 与调度器命令执行测试（proxyPool.py / helper/launcher.py / helper/scheduler.py，v3.1）

覆盖：
  - click CLI 子命令：fetch / check / source-check / region-backfill /
    anonymity-backfill / sources / config / server / schedule / --version
  - 调度器命令通道执行新增命令（region_backfill / anonymity_backfill /
    source_check / fetch / check）并回写任务状态
  - 回填任务调度函数委托 helper.region / helper.anonymity

不启动任何常驻服务，所有实际执行函数均 mock。
"""

import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

import helper.scheduler as scheduler_module  # noqa: E402
import proxyPool  # noqa: E402
from click.testing import CliRunner  # noqa: E402
from db.kvStore import get_store  # noqa: E402
from helper.control import (  # noqa: E402
    COMMAND_ANONYMITY_BACKFILL,
    COMMAND_REGION_BACKFILL,
    Control,
)
from helper.stats import Stats  # noqa: E402

CLI_MODULE = "proxyPool"


class CliTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.runner = CliRunner()

    def tearDown(self):
        support.flush_redis()


class CliCommandTest(CliTestBase):
    def _invoke(self, args):
        return self.runner.invoke(proxyPool.cli, args, catch_exceptions=False)

    def test_version(self):
        result = self.runner.invoke(proxyPool.cli, ["--version"], catch_exceptions=False)
        self.assertEqual(result.exit_code, 0)
        self.assertIn(support.current_version(), result.output)

    def test_help_lists_new_commands(self):
        result = self._invoke(["--help"])
        self.assertEqual(result.exit_code, 0)
        for command in ("fetch", "check", "source-check", "region-backfill",
                        "anonymity-backfill", "config", "sources", "server",
                        "schedule"):
            with self.subTest(command=command):
                self.assertIn(command, result.output)

    def test_region_backfill_command(self):
        expected = {"checked": 5, "resolved": 4, "failed": 1}
        with mock.patch("%s.startRegionBackfill" % CLI_MODULE,
                        return_value=expected) as start_mock:
            result = self._invoke(["region-backfill", "--limit", "5"])
        self.assertEqual(result.exit_code, 0)
        start_mock.assert_called_once_with(5)
        self.assertIn("checked=5", result.output)
        self.assertIn("地区回填", result.output)

    def test_anonymity_backfill_command(self):
        expected = {"checked": 3, "resolved": 3, "failed": 0}
        with mock.patch("%s.startAnonymityBackfill" % CLI_MODULE,
                        return_value=expected) as start_mock:
            result = self._invoke(["anonymity-backfill"])
        self.assertEqual(result.exit_code, 0)
        start_mock.assert_called_once_with(None)
        self.assertIn("resolved=3", result.output)

    def test_source_check_command(self):
        expected = {"total": 2, "ok": 1, "degraded": 1, "fail": 0}
        with mock.patch("%s.startSourceCheck" % CLI_MODULE,
                        return_value=expected) as start_mock:
            result = self._invoke(["source-check", "--name", "a",
                                   "--name", "b"])
        self.assertEqual(result.exit_code, 0)
        start_mock.assert_called_once_with(names=["a", "b"])
        self.assertIn("total=2", result.output)

    def test_fetch_and_check_commands(self):
        with mock.patch("%s.startFetch" % CLI_MODULE) as fetch_mock:
            self.assertEqual(self._invoke(["fetch", "--limit", "10"]).exit_code, 0)
            fetch_mock.assert_called_once_with(limit=10)
        with mock.patch("%s.startCheck" % CLI_MODULE) as check_mock:
            self.assertEqual(self._invoke(["check"]).exit_code, 0)
            check_mock.assert_called_once_with()

    def test_sources_and_config_commands(self):
        with mock.patch("%s.showSources" % CLI_MODULE) as sources_mock:
            self.assertEqual(self._invoke(["sources"]).exit_code, 0)
            sources_mock.assert_called_once_with()
        with mock.patch("%s.showConfig" % CLI_MODULE) as config_mock:
            self.assertEqual(self._invoke(["config"]).exit_code, 0)
            config_mock.assert_called_once_with()

    def test_server_and_schedule_commands(self):
        with mock.patch("%s.startServer" % CLI_MODULE) as server_mock:
            self.assertEqual(self._invoke(["server"]).exit_code, 0)
            server_mock.assert_called_once_with()
        with mock.patch("%s.startScheduler" % CLI_MODULE) as schedule_mock:
            self.assertEqual(self._invoke(["schedule"]).exit_code, 0)
            schedule_mock.assert_called_once_with()

    def test_unknown_command(self):
        result = self.runner.invoke(proxyPool.cli, ["not-a-command"])
        self.assertNotEqual(result.exit_code, 0)


class LauncherWiringTest(CliTestBase):
    def test_region_backfill_launcher_delegates(self):
        from helper import launcher

        expected = {"checked": 1, "resolved": 1, "failed": 0}
        with mock.patch.object(launcher, "__beforeStart", create=True), \
                mock.patch("helper.region.backfill_regions",
                           return_value=expected) as backfill_mock:
            # __beforeStart 是模块私有函数（name mangling），改为 mock 内部依赖
            with mock.patch("db.dbClient.DbClient.test", return_value=None):
                result = launcher.startRegionBackfill(limit=3)
        self.assertEqual(result, expected)
        backfill_mock.assert_called_once_with(3)

    def test_anonymity_backfill_launcher_delegates(self):
        from helper import launcher

        expected = {"checked": 2, "resolved": 2, "failed": 0}
        with mock.patch("helper.anonymity.backfill_anonymity",
                        return_value=expected) as backfill_mock:
            with mock.patch("db.dbClient.DbClient.test", return_value=None):
                result = launcher.startAnonymityBackfill(limit=2)
        self.assertEqual(result, expected)
        backfill_mock.assert_called_once_with(2)


class SchedulerControlExecutionTest(CliTestBase):
    def setUp(self):
        super(SchedulerControlExecutionTest, self).setUp()
        self.control = Control()
        self.stats = Stats()

    def _enqueue(self, command, params=None):
        self.stats.hb_set("scheduler", {"pid": 1, "jobs": []})
        return self.control.enqueue(command, params=params)

    def _task_state(self, task_id):
        return self.control.status(task_id)

    def test_execute_region_backfill_command(self):
        task = self._enqueue(COMMAND_REGION_BACKFILL)
        with mock.patch.object(scheduler_module, "backfill_regions",
                               return_value={"checked": 2, "resolved": 1}) as backfill_mock:
            scheduler_module.run_control_job()
        backfill_mock.assert_called_once()
        status = self._task_state(task["task_id"])
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["result"], {"checked": 2, "resolved": 1})

    def test_execute_anonymity_backfill_command(self):
        task = self._enqueue(COMMAND_ANONYMITY_BACKFILL)
        with mock.patch.object(scheduler_module, "backfill_anonymity",
                               return_value={"checked": 3, "resolved": 3}) as backfill_mock:
            scheduler_module.run_control_job()
        backfill_mock.assert_called_once()
        status = self._task_state(task["task_id"])
        self.assertEqual(status["state"], "done")

    def test_execute_fetch_and_check_commands(self):
        fetch_task = self._enqueue("fetch")
        check_task = self._enqueue("check")
        fetch_mock = mock.AsyncMock(return_value=5)
        check_mock = mock.AsyncMock(return_value={"checked": 1, "before": 1, "after": 1})
        with mock.patch.object(scheduler_module, "run_proxy_fetch", fetch_mock), \
                mock.patch.object(scheduler_module, "run_proxy_check", check_mock):
            scheduler_module.run_control_job()
        self.assertEqual(self._task_state(fetch_task["task_id"])["state"], "done")
        self.assertEqual(self._task_state(check_task["task_id"])["state"], "done")

    def test_execute_source_check_command(self):
        task = self._enqueue("source_check")
        fake = mock.MagicMock()
        fake.return_value.start_async.return_value = {"task_id": "srcchk_1",
                                                      "state": "running"}
        with mock.patch.object(scheduler_module, "SourceChecker", fake):
            scheduler_module.run_control_job()
        status = self._task_state(task["task_id"])
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["result"]["task_id"], "srcchk_1")

    def test_execute_unknown_command_marks_failed(self):
        # 绕过 Control.enqueue 的命令白名单，直接写入未知命令
        store = get_store()
        task = {
            "task_id": "cmd_unknown_1", "command": "unknown_cmd", "params": {},
            "state": "queued", "requested_by": "test", "created_at": "x",
            "created_epoch": __import__("time").time(), "started_at": None,
            "finished_at": None, "result": None, "error": "",
        }
        store.hset_json("proxy_pool:control:tasks", task["task_id"], task)
        store.rpush("proxy_pool:control:queue", task["task_id"])
        scheduler_module.run_control_job()
        status = self.control.status(task["task_id"])
        self.assertEqual(status["state"], "failed")
        self.assertIn("不支持的命令", status["error"])

    def test_failure_marks_task_failed(self):
        task = self._enqueue(COMMAND_REGION_BACKFILL)
        with mock.patch.object(scheduler_module, "backfill_regions",
                               side_effect=RuntimeError("network down")):
            scheduler_module.run_control_job()
        status = self._task_state(task["task_id"])
        self.assertEqual(status["state"], "failed")
        self.assertIn("network down", status["error"])

    def test_backfill_scheduler_jobs_delegate(self):
        with mock.patch.object(scheduler_module, "backfill_regions",
                               return_value={"checked": 0}) as region_mock:
            scheduler_module.run_region_backfill_job()
        region_mock.assert_called_once()
        with mock.patch.object(scheduler_module, "backfill_anonymity",
                               return_value={"checked": 0}) as anon_mock:
            scheduler_module.run_anonymity_backfill_job()
        anon_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
