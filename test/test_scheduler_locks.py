# -*- coding: utf-8 -*-
"""调度器遗留任务锁清理测试（部署重建后避免抓取被锁跳过）。"""

import unittest

import pp_test_support as support

support.configure_env()

from helper import scheduler as scheduler_module  # noqa: E402


class FakeStore(object):
    def __init__(self, available=True, existing=()):
        self.available = available
        self.existing = set(existing)
        self.deleted = []

    def delete(self, *keys):
        count = 0
        for key in keys:
            if key in self.existing:
                self.existing.discard(key)
                self.deleted.append(key)
                count += 1
        return count


class ClearStaleLocksTest(unittest.TestCase):
    def test_clears_fetch_and_check_locks(self):
        store = FakeStore(existing={scheduler_module.FETCH_LOCK, scheduler_module.CHECK_LOCK})
        cleared = scheduler_module.clear_stale_task_locks(store)
        self.assertEqual(set(cleared), {scheduler_module.FETCH_LOCK, scheduler_module.CHECK_LOCK})
        self.assertFalse(store.existing)

    def test_noop_when_no_locks_or_store_unavailable(self):
        self.assertEqual(scheduler_module.clear_stale_task_locks(FakeStore()), [])
        self.assertEqual(scheduler_module.clear_stale_task_locks(FakeStore(available=False)), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
