# -*- coding: utf-8 -*-
"""调度器命令通道测试（helper/control.py）
   Author :        jingting
   date：          2026/11/27

覆盖：
  - 调度器离线时 enqueue 抛 SchedulerOffline、心跳在线时可入队
  - 同命令去重（queued/running 状态复用任务）
  - poll → running、complete → done/failed、过期任务标记
  - expire_stale / clear_queue / queue_length
"""

import json
import time
import unittest

import pp_test_support as support

support.configure_env()

from db.kvStore import get_store  # noqa: E402
from handler.configHandler import ConfigHandler  # noqa: E402
from helper.control import (  # noqa: E402
    COMMAND_ANONYMITY_BACKFILL,
    COMMAND_CHECK,
    COMMAND_FETCH,
    COMMAND_REGION_BACKFILL,
    COMMAND_SOURCE_CHECK,
    KEEP_TASK_SECONDS,
    QUEUE_EXPIRE_SECONDS,
    QUEUE_KEY,
    SUPPORTED_COMMANDS,
    TASKS_HASH,
    Control,
    SchedulerOffline,
)
from helper.stats import Stats  # noqa: E402


class ControlTestBase(unittest.TestCase):
    def setUp(self):
        self.redis = support.flush_redis()
        self.control = Control()
        self.stats = Stats()

    def tearDown(self):
        support.flush_redis()

    def go_online(self):
        self.stats.hb_set("scheduler", {"pid": 12345, "jobs": []})
        self.assertTrue(self.control.scheduler_online())

    def make_queued(self, command=COMMAND_FETCH):
        self.go_online()
        return self.control.enqueue(command)

    def age_task(self, task_id, seconds):
        task = self.control.status(task_id)
        task["created_epoch"] = time.time() - seconds
        get_store().hset_json(TASKS_HASH, task_id, task)


class OnlineTest(ControlTestBase):
    def test_offline_enqueue_raises(self):
        self.assertFalse(self.control.scheduler_online())
        with self.assertRaises(SchedulerOffline) as ctx:
            self.control.enqueue(COMMAND_FETCH)
        self.assertEqual(ctx.exception.code, "scheduler_offline")
        self.assertEqual(self.control.queue_length(), 0)

    def test_offline_when_heartbeat_stale(self):
        get_store().hset_json("proxy_pool:heartbeat", "scheduler",
                              {"ts": time.time() - 120, "info": {}})
        self.assertFalse(self.control.scheduler_online())
        with self.assertRaises(SchedulerOffline):
            self.control.enqueue(COMMAND_FETCH)

    def test_online_enqueue(self):
        self.go_online()
        task = self.control.enqueue(COMMAND_FETCH, params={"limit": 10})
        self.assertEqual(task["state"], "queued")
        self.assertIn(task["command"], ("fetch",))
        self.assertTrue(task["task_id"].startswith("cmd_"))
        self.assertEqual(task["params"], {"limit": 10})
        self.assertTrue(task["created_at"])
        self.assertEqual(self.control.queue_length(), 1)
        self.assertIsNotNone(self.control.status(task["task_id"]))
        self.assertEqual(get_store().llen(QUEUE_KEY), 1)

    def test_enqueue_unsupported_command(self):
        self.go_online()
        with self.assertRaises(ValueError):
            self.control.enqueue("drop_database")
        with self.assertRaises(ValueError):
            self.control.enqueue("")

    def test_dedup_same_command_queued(self):
        self.go_online()
        first = self.control.enqueue(COMMAND_FETCH)
        second = self.control.enqueue(COMMAND_FETCH)
        self.assertEqual(first["task_id"], second["task_id"])
        self.assertTrue(second["dedup"])
        self.assertEqual(self.control.queue_length(), 1)

    def test_dedup_same_command_running(self):
        task = self.make_queued()
        self.control.poll(limit=1)
        again = self.control.enqueue(COMMAND_FETCH)
        self.assertEqual(again["task_id"], task["task_id"])
        self.assertTrue(again["dedup"])
        self.assertEqual(self.control.queue_length(), 0)

    def test_dedup_respects_params(self):
        self.go_online()
        first = self.control.enqueue(COMMAND_FETCH)
        same = self.control.enqueue(COMMAND_FETCH)
        self.assertEqual(first["task_id"], same["task_id"])
        per_source = self.control.enqueue(COMMAND_FETCH, params={"source": "ip89"})
        self.assertNotEqual(per_source["task_id"], first["task_id"])
        self.assertFalse(per_source.get("dedup"))
        again = self.control.enqueue(COMMAND_FETCH, params={"source": "ip89"})
        self.assertEqual(per_source["task_id"], again["task_id"])
        self.assertTrue(again.get("dedup"))
        other = self.control.enqueue(COMMAND_FETCH, params={"source": "speedxList"})
        self.assertNotEqual(other["task_id"], per_source["task_id"])

    def test_no_dedup_between_commands(self):
        self.go_online()
        fetch = self.control.enqueue(COMMAND_FETCH)
        check = self.control.enqueue(COMMAND_CHECK)
        self.assertNotEqual(fetch["task_id"], check["task_id"])
        self.assertEqual(self.control.queue_length(), 2)

    def test_dedup_released_after_complete(self):
        first = self.make_queued()
        self.control.poll(limit=1)
        self.control.complete(first["task_id"], result={"ok": True})
        second = self.control.enqueue(COMMAND_FETCH)
        self.assertNotEqual(first["task_id"], second["task_id"])
        self.assertFalse(second.get("dedup"))


class PollCompleteTest(ControlTestBase):
    def test_poll_marks_running(self):
        task = self.make_queued()
        polled = self.control.poll(limit=5)
        self.assertEqual(len(polled), 1)
        self.assertEqual(polled[0]["task_id"], task["task_id"])
        self.assertEqual(polled[0]["state"], "running")
        self.assertTrue(polled[0]["started_at"])
        self.assertEqual(self.control.queue_length(), 0)
        status = self.control.status(task["task_id"])
        self.assertEqual(status["state"], "running")
        # 已取出的任务不会被重复 poll
        self.assertEqual(self.control.poll(limit=5), [])

    def test_poll_fifo_order(self):
        self.go_online()
        fetch = self.control.enqueue(COMMAND_FETCH)
        check = self.control.enqueue(COMMAND_CHECK)
        polled = self.control.poll(limit=5)
        self.assertEqual([item["task_id"] for item in polled],
                         [fetch["task_id"], check["task_id"]])

    def test_poll_respects_limit(self):
        self.go_online()
        for command in (COMMAND_FETCH, COMMAND_CHECK):
            self.control.enqueue(command)
        polled = self.control.poll(limit=1)
        self.assertEqual(len(polled), 1)
        self.assertEqual(self.control.queue_length(), 1)

    def test_poll_expires_old_queued_task(self):
        task = self.make_queued()
        self.age_task(task["task_id"], QUEUE_EXPIRE_SECONDS + 60)
        polled = self.control.poll(limit=5)
        self.assertEqual(polled, [])
        status = self.control.status(task["task_id"])
        self.assertEqual(status["state"], "expired")
        self.assertIn("排队超时", status["error"])
        self.assertTrue(status["finished_at"])

    def test_poll_skips_orphan_queue_item(self):
        self.go_online()
        get_store().rpush(QUEUE_KEY, "cmd_orphan_missing")
        polled = self.control.poll(limit=5)
        self.assertEqual(polled, [])
        self.assertEqual(self.control.queue_length(), 0)

    def test_complete_done(self):
        task = self.make_queued()
        self.control.poll(limit=5)
        completed = self.control.complete(task["task_id"], result={"fetched": 7})
        self.assertEqual(completed["state"], "done")
        self.assertEqual(completed["result"], {"fetched": 7})
        self.assertEqual(completed["error"], "")
        self.assertTrue(completed["finished_at"])
        self.assertEqual(self.control.status(task["task_id"])["state"], "done")

    def test_complete_failed(self):
        task = self.make_queued()
        self.control.poll(limit=5)
        completed = self.control.complete(task["task_id"], error="执行异常")
        self.assertEqual(completed["state"], "failed")
        self.assertEqual(completed["error"], "执行异常")
        self.assertEqual(self.control.status(task["task_id"])["state"], "failed")

    def test_complete_unknown_task(self):
        self.assertIsNone(self.control.complete("cmd_missing"))
        self.assertIsNone(self.control.status("cmd_missing"))
        self.assertIsNone(self.control.status(None))


class ListTasksTest(ControlTestBase):
    def _insert_task(self, task_id, created_epoch, state="done"):
        task = {
            "task_id": task_id,
            "command": "fetch",
            "state": state,
            "created_at": "2026-11-28 00:00:00",
            "created_epoch": created_epoch,
            "started_at": None,
            "finished_at": None,
            "result": {"fetched": 1},
            "error": "",
        }
        self.redis.hset(TASKS_HASH, task_id, json.dumps(task))

    def test_list_tasks_sorted_by_created_desc(self):
        self._insert_task("cmd_old", 100)
        self._insert_task("cmd_new", 300)
        self._insert_task("cmd_mid", 200)
        tasks = self.control.list_tasks(limit=10)
        self.assertEqual([item["task_id"] for item in tasks],
                         ["cmd_new", "cmd_mid", "cmd_old"])
        self.assertEqual(len(self.control.list_tasks(limit=2)), 2)

    def test_list_tasks_empty(self):
        self.assertEqual(self.control.list_tasks(), [])


class RecoverInterruptedTest(ControlTestBase):
    def _insert(self, task_id, state, created_epoch=None):
        task = {
            "task_id": task_id, "command": "fetch", "state": state,
            "created_at": "2026-11-28 00:00:00",
            "created_epoch": created_epoch if created_epoch is not None else time.time(),
            "started_at": "2026-11-28 00:00:01", "finished_at": None,
            "result": None, "error": "",
        }
        self.redis.hset(TASKS_HASH, task_id, json.dumps(task))

    def test_recover_interrupted_marks_running_failed(self):
        self._insert("cmd_running", "running")
        self._insert("cmd_done", "done")
        self._insert("cmd_queued", "queued")
        recovered = self.control.recover_interrupted()
        self.assertEqual(recovered, 1)
        tasks = {task["task_id"]: task for task in self.control.list_tasks(limit=10)}
        self.assertEqual(tasks["cmd_running"]["state"], "failed")
        self.assertIn("中断", tasks["cmd_running"]["error"])
        self.assertEqual(tasks["cmd_done"]["state"], "done")
        self.assertEqual(tasks["cmd_queued"]["state"], "queued")

    def test_expire_stale_marks_long_running_failed(self):
        from helper.control import RUNNING_STALE_SECONDS
        self._insert("cmd_stale_run", "running", time.time() - RUNNING_STALE_SECONDS - 10)
        self.control.expire_stale()
        task = self.control.status("cmd_stale_run")
        self.assertEqual(task["state"], "failed")
        self.assertIn("执行超时", task["error"])


class MaintenanceTest(ControlTestBase):
    def test_expire_stale_marks_old_queued(self):
        task = self.make_queued()
        self.age_task(task["task_id"], QUEUE_EXPIRE_SECONDS + 60)
        self.control.expire_stale()
        status = self.control.status(task["task_id"])
        self.assertEqual(status["state"], "expired")
        self.assertIn("排队超时", status["error"])

    def test_expire_stale_deletes_old_finished_task(self):
        task = self.make_queued()
        self.control.poll(limit=5)
        self.control.complete(task["task_id"], result={})
        self.age_task(task["task_id"], KEEP_TASK_SECONDS + 60)
        removed = self.control.expire_stale()
        self.assertEqual(removed, 1)
        self.assertIsNone(self.control.status(task["task_id"]))

    def test_expire_stale_keeps_recent_tasks(self):
        queued = self.make_queued(COMMAND_FETCH)
        done = self.control.enqueue(COMMAND_CHECK)
        self.control.poll(limit=5)
        self.control.complete(done["task_id"], result={})
        removed = self.control.expire_stale()
        self.assertEqual(removed, 0)
        self.assertIsNotNone(self.control.status(queued["task_id"]))
        self.assertIsNotNone(self.control.status(done["task_id"]))

    def test_expire_stale_deletes_garbage_values(self):
        get_store().hset(TASKS_HASH, "not_json_task", "not-json")
        removed = self.control.expire_stale()
        self.assertGreaterEqual(removed, 1)

    def test_clear_queue(self):
        self.go_online()
        self.control.enqueue(COMMAND_FETCH)
        self.control.enqueue(COMMAND_CHECK)
        self.assertEqual(self.control.queue_length(), 2)
        self.assertEqual(self.control.clear_queue(), 2)
        self.assertEqual(self.control.queue_length(), 0)


class ExtendedCommandsTest(ControlTestBase):
    """v3.1 新增命令：source_check / region_backfill / anonymity_backfill。"""

    def test_supported_commands(self):
        self.assertEqual(sorted(SUPPORTED_COMMANDS),
                         sorted([COMMAND_FETCH, COMMAND_CHECK, COMMAND_SOURCE_CHECK,
                                 COMMAND_REGION_BACKFILL, COMMAND_ANONYMITY_BACKFILL]))

    def test_enqueue_new_commands(self):
        self.go_online()
        for command in (COMMAND_SOURCE_CHECK, COMMAND_REGION_BACKFILL,
                        COMMAND_ANONYMITY_BACKFILL):
            with self.subTest(command=command):
                task = self.control.enqueue(command)
                self.assertEqual(task["command"], command)
                self.assertEqual(task["state"], "queued")
        self.assertEqual(self.control.queue_length(), 3)

    def test_dedup_per_command(self):
        self.go_online()
        region = self.control.enqueue(COMMAND_REGION_BACKFILL)
        again = self.control.enqueue(COMMAND_REGION_BACKFILL)
        anon = self.control.enqueue(COMMAND_ANONYMITY_BACKFILL)
        self.assertEqual(region["task_id"], again["task_id"])
        self.assertTrue(again["dedup"])
        self.assertNotEqual(region["task_id"], anon["task_id"])

    def test_poll_and_complete_new_commands(self):
        self.go_online()
        task = self.control.enqueue(COMMAND_REGION_BACKFILL)
        polled = self.control.poll(limit=5)
        self.assertEqual(polled[0]["command"], COMMAND_REGION_BACKFILL)
        completed = self.control.complete(task["task_id"], result={"resolved": 3})
        self.assertEqual(completed["state"], "done")
        self.assertEqual(completed["result"], {"resolved": 3})


class SchedulerJobRegistrationTest(unittest.TestCase):
    """调度器新增任务注册/热更新（helper/scheduler.py run_config_watch_job）。"""

    def setUp(self):
        self.redis = support.flush_redis()
        self.conf = ConfigHandler()
        self.conf._invalidate_cache()
        from apscheduler.schedulers.background import BackgroundScheduler

        self.scheduler = BackgroundScheduler()

    def tearDown(self):
        try:
            self.scheduler.remove_all_jobs()
            if self.scheduler.running:
                self.scheduler.shutdown(wait=False)
        except Exception:
            pass
        try:
            self.conf.reset(None, updated_by="test-scheduler")
        finally:
            self.conf._invalidate_cache()
            support.flush_redis()

    def _jobs(self):
        return {job.id: job for job in self.scheduler.get_jobs()}

    def test_registers_new_backfill_jobs(self):
        import helper.scheduler as scheduler_module

        scheduler_module.run_config_watch_job(self.scheduler)
        jobs = self._jobs()
        self.assertIn(scheduler_module.JOB_REGION_BACKFILL, jobs)
        self.assertIn(scheduler_module.JOB_ANON_BACKFILL, jobs)
        self.assertIn(scheduler_module.JOB_FETCH, jobs)
        self.assertEqual(jobs[scheduler_module.JOB_REGION_BACKFILL].trigger.interval.total_seconds(),
                         int(self.conf.regionBackfillInterval) * 60)
        self.assertEqual(jobs[scheduler_module.JOB_ANON_BACKFILL].trigger.interval.total_seconds(),
                         int(self.conf.anonymityBackfillInterval) * 60)

    def test_config_change_reschedules(self):
        import helper.scheduler as scheduler_module

        scheduler_module.run_config_watch_job(self.scheduler)
        support.set_config({"REGION_BACKFILL_INTERVAL": 1,
                            "ANONYMITY_BACKFILL_INTERVAL": 2})
        scheduler_module.run_config_watch_job(self.scheduler)
        jobs = self._jobs()
        self.assertEqual(jobs[scheduler_module.JOB_REGION_BACKFILL].trigger.interval.total_seconds(), 60)
        self.assertEqual(jobs[scheduler_module.JOB_ANON_BACKFILL].trigger.interval.total_seconds(), 120)

    def test_disabled_backfill_removes_job(self):
        import helper.scheduler as scheduler_module

        scheduler_module.run_config_watch_job(self.scheduler)
        support.set_config({"REGION_BACKFILL_ENABLED": False,
                            "ANONYMITY_BACKFILL_ENABLED": False})
        scheduler_module.run_config_watch_job(self.scheduler)
        jobs = self._jobs()
        self.assertNotIn(scheduler_module.JOB_REGION_BACKFILL, jobs)
        self.assertNotIn(scheduler_module.JOB_ANON_BACKFILL, jobs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
