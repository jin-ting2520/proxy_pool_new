# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     control
   Author :        jingting
   date：          2026/11/27
   Description :   管理后台 → 调度器的命令通道

   管理页面（Web 进程）无法直接操作调度器进程，这里用 Redis 做一个轻量命令队列：
       proxy_pool:control:queue   list   待执行任务 id（LPUSH / RPOP，FIFO）
       proxy_pool:control:tasks   hash   id -> 任务 JSON（状态、参数、结果）

   调度器每 3 秒轮询一次队列并执行命令（抓取/存活检测），任务状态回写后
   管理页面可轮询 /admin/api/actions/status 获取结果。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

import json
import logging
import time
import uuid
from datetime import datetime

from db.kvStore import get_store

logger = logging.getLogger(__name__)

QUEUE_KEY = "proxy_pool:control:queue"
TASKS_HASH = "proxy_pool:control:tasks"

# 支持的命令
COMMAND_FETCH = "fetch"
COMMAND_CHECK = "check"
COMMAND_SOURCE_CHECK = "source_check"
COMMAND_REGION_BACKFILL = "region_backfill"
COMMAND_ANONYMITY_BACKFILL = "anonymity_backfill"
SUPPORTED_COMMANDS = (COMMAND_FETCH, COMMAND_CHECK, COMMAND_SOURCE_CHECK,
                      COMMAND_REGION_BACKFILL, COMMAND_ANONYMITY_BACKFILL)

# 排队超过该秒数仍未被执行视为过期
QUEUE_EXPIRE_SECONDS = 600
# 已完成任务保留数量/时间
KEEP_TASKS = 500
KEEP_TASK_SECONDS = 86400
# 运行中任务超过该秒数仍未结束视为异常（任何正常任务都不应超过 6 小时）
RUNNING_STALE_SECONDS = 6 * 3600

_TASK_STATES = ("queued", "running", "done", "failed", "expired", "unknown")


class SchedulerOffline(RuntimeError):
    """调度器未运行，命令无法执行"""

    def __init__(self, message="调度器未运行，命令无法执行"):
        super(SchedulerOffline, self).__init__(message)
        self.code = "scheduler_offline"


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Control(object):
    """命令入队 / 轮询 / 状态查询"""

    def __init__(self):
        self.store = get_store()

    # ------------------------------------------------------------------ #
    # 在线判断
    # ------------------------------------------------------------------ #
    def scheduler_online(self):
        try:
            from helper.stats import Stats
            age = Stats().hb_age("scheduler")
            if age is None:
                return False
            return age <= 60
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # 入队（管理后台）
    # ------------------------------------------------------------------ #
    def enqueue(self, command, params=None, requested_by="admin"):
        command = str(command or "").strip().lower()
        if command not in SUPPORTED_COMMANDS:
            raise ValueError("不支持的命令: %s" % command)
        if not self.scheduler_online():
            raise SchedulerOffline()
        # 幂等：同类型且同参数的命令已在排队/执行中时直接复用，避免重复排队多轮耗时任务
        # （全局抓取 params={} 与按源抓取 params={"source": name} 视为不同任务）
        params = params if isinstance(params, dict) else {}
        try:
            for task in (self.store.hgetall_json(TASKS_HASH) or {}).values():
                if not isinstance(task, dict):
                    continue
                if task.get("command") != command or task.get("state") not in ("queued", "running"):
                    continue
                if (task.get("params") or {}) != params:
                    continue
                task["dedup"] = True
                return task
        except Exception:
            pass
        task_id = "cmd_%s_%s" % (int(time.time() * 1000), uuid.uuid4().hex[:6])
        task = {
            "task_id": task_id,
            "command": command,
            "params": params or {},
            "state": "queued",
            "requested_by": str(requested_by or "admin"),
            "created_at": _now(),
            "created_epoch": time.time(),
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": "",
        }
        try:
            self.store.hset_json(TASKS_HASH, task_id, task)
            self.store.rpush(QUEUE_KEY, task_id)
        except Exception as exc:
            logger.error("命令入队失败: %s", exc)
            raise
        logger.info("调度器命令已入队: %s %s", command, task_id)
        return task

    # ------------------------------------------------------------------ #
    # 出队（调度器）
    # ------------------------------------------------------------------ #
    def poll(self, limit=5):
        """取出待执行命令并标记 running，返回任务列表（新→旧）。"""
        tasks = []
        for _ in range(max(1, int(limit))):
            try:
                item = self.store.lpop(QUEUE_KEY)
            except Exception as exc:
                logger.warning("读取命令队列失败: %s", exc)
                break
            if not item:
                break
            try:
                task = self.store.hget_json(TASKS_HASH, item)
            except Exception:
                task = None
            if not isinstance(task, dict):
                continue
            if task.get("state") != "queued":
                continue
            if time.time() - float(task.get("created_epoch") or 0) > QUEUE_EXPIRE_SECONDS:
                task.update({"state": "expired", "finished_at": _now(), "error": "排队超时未执行"})
                self._save(task)
                continue
            task.update({"state": "running", "started_at": _now(),
                         "started_epoch": time.time()})
            self._save(task)
            tasks.append(task)
        return tasks

    def complete(self, task_id, result=None, error=""):
        task = self.status(task_id)
        if not task:
            return None
        state = "failed" if error else "done"
        task.update({
            "state": state,
            "finished_at": _now(),
            "finished_epoch": time.time(),
            "result": result,
            "error": str(error or ""),
        })
        self._save(task)
        logger.info("调度器命令完成: %s state=%s", task_id, state)
        return task

    # ------------------------------------------------------------------ #
    # 状态查询 / 维护
    # ------------------------------------------------------------------ #
    def list_tasks(self, limit=20):
        """最近任务列表（按创建时间倒序），供管理后台「最近任务/状态」展示。"""
        try:
            tasks = self.store.hgetall_json(TASKS_HASH) or {}
        except Exception:
            return []
        items = [task for task in tasks.values() if isinstance(task, dict)]
        items.sort(key=lambda task: float(task.get("created_epoch") or 0), reverse=True)
        try:
            limit = max(1, min(int(limit), 100))
        except (TypeError, ValueError):
            limit = 20
        return items[:limit]

    def status(self, task_id):
        if not task_id:
            return None
        try:
            task = self.store.hget_json(TASKS_HASH, task_id)
        except Exception:
            return None
        return task if isinstance(task, dict) else None

    def queue_length(self):
        try:
            return self.store.llen(QUEUE_KEY)
        except Exception:
            return 0

    def recover_interrupted(self):
        """调度器启动时调用：把上次进程遗留的 running 任务标记为失败，避免永远“执行中”。"""
        recovered = 0
        try:
            tasks = self.store.hgetall_json(TASKS_HASH) or {}
        except Exception:
            return 0
        for task_id, task in tasks.items():
            if not isinstance(task, dict) or task.get("state") != "running":
                continue
            task.update({"state": "failed", "finished_at": _now(),
                         "error": "调度器重启导致任务中断，请重新发起"})
            self._save(task)
            recovered += 1
        if recovered:
            logger.warning("已标记 %s 个中断的手动任务为失败", recovered)
        return recovered

    def expire_stale(self):
        """清理超时未执行与过期的历史任务，返回清理数量。"""
        removed = 0
        try:
            tasks = self.store.hgetall_json(TASKS_HASH) or {}
        except Exception:
            return 0
        now = time.time()
        for task_id, task in tasks.items():
            if not isinstance(task, dict):
                self._delete(task_id)
                removed += 1
                continue
            created = float(task.get("created_epoch") or 0)
            if task.get("state") == "queued" and now - created > QUEUE_EXPIRE_SECONDS:
                task.update({"state": "expired", "finished_at": _now(), "error": "排队超时未执行"})
                self._save(task)
            elif task.get("state") == "running" and now - created > RUNNING_STALE_SECONDS:
                task.update({"state": "failed", "finished_at": _now(), "error": "执行超时（>6 小时）"})
                self._save(task)
            elif task.get("state") in ("done", "failed", "expired") and now - created > KEEP_TASK_SECONDS:
                self._delete(task_id)
                removed += 1
        # 超出保留数量时删最旧的
        if len(tasks) - removed > KEEP_TASKS:
            ordered = sorted(tasks.values(), key=lambda item: float(item.get("created_epoch") or 0))
            for task in ordered[:len(tasks) - removed - KEEP_TASKS]:
                self._delete(task.get("task_id"))
                removed += 1
        return removed

    def clear_queue(self):
        """清空待执行队列（用于调度器重启后避免执行陈旧命令）。"""
        removed = 0
        try:
            while self.store.lpop(QUEUE_KEY):
                removed += 1
                if removed >= 1000:
                    break
        except Exception:
            pass
        return removed

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _save(self, task):
        try:
            self.store.hset_json(TASKS_HASH, task["task_id"], task)
        except Exception as exc:
            logger.warning("保存命令状态失败: %s", exc)

    def _delete(self, task_id):
        if not task_id:
            return
        try:
            self.store.hdel(TASKS_HASH, task_id)
        except Exception:
            pass
