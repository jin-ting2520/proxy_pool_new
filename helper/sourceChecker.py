# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     sourceChecker
   Author :        jingting
   date：          2026/11/27
   Description :   抓取源可用性检测

   检测方式：真实拉取一次抓取源（限制样本量），统计
     - 拉取耗时
     - 抓到的代理条数
     - 格式合法的代理条数
   判定：ok（有足够合法代理）/ degraded（抓到但合法数不足）/ fail（异常或 0 条）。
   结果写入 Redis（helper/stats.py），并在连续失败达到阈值时自动禁用该源。

   批量检测带「全局互斥锁 + 进度上报」，管理后台可轮询进度；定时任务与手动
   检测不会并发执行。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

import logging
import queue as queue_module
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from db.kvStore import get_store
from handler.configHandler import ConfigHandler
from handler.sourceHandler import SourceError, SourceHandler
from helper.upstream import check_upstream

logger = logging.getLogger(__name__)

LOCK_KEY = "proxy_pool:lock:source_check"
PROGRESS_KEY = "proxy_pool:source_check:current"

_IP_PORT_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d):"
    r"(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{3}|[1-9]\d{2}|[1-9]\d|[1-9])$"
)

# 单源检测结果在 Redis 中保留的进度快照
_PROGRESS_DEFAULT = {
    "running": False,
    "task_id": None,
    "started_at": None,
    "finished_at": None,
    "total": 0,
    "done": 0,
    "current": None,
    "trigger": None,
    "results": [],
    "error": "",
}


class CheckRunning(RuntimeError):
    """已有抓取源检测任务在运行"""

    def __init__(self, task_id=None):
        super(CheckRunning, self).__init__("已有抓取源检测任务正在运行")
        self.task_id = task_id


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _is_valid_proxy(proxy):
    """格式合法性判断，优先复用 helper.validator.is_valid_proxy。"""
    try:
        from helper.validator import is_valid_proxy
        return bool(is_valid_proxy(proxy))
    except Exception:
        return bool(_IP_PORT_RE.match(str(proxy or "").strip()))


class SourceChecker(object):
    """抓取源可用性检测器"""

    def __init__(self):
        self.store = get_store()
        self.conf = ConfigHandler()

    # ------------------------------------------------------------------ #
    # 单个源检测
    # ------------------------------------------------------------------ #
    def _consume(self, fetcher, state, limit, timeout):
        """
        在守护线程中消费抓取器生成器，超时后立即返回（线程自行结束）。
        state 为共享 dict，用于超时场景读取已抓取的部分数据。
        """
        result_queue = queue_module.Queue()

        def target():
            try:
                for item in fetcher():
                    if state.get("stop"):
                        break
                    if isinstance(item, dict):
                        item = item.get("proxy", "")
                    proxy = str(item or "").strip()
                    if not proxy:
                        continue
                    state["count"] += 1
                    if _is_valid_proxy(proxy):
                        state["valid"] += 1
                        if len(state["samples"]) < 5:
                            state["samples"].append(proxy)
                    if limit and state["count"] >= int(limit):
                        break
                result_queue.put({"ok": True})
            except Exception as exc:  # noqa: BLE001 - 第三方抓取器任何异常都视为源不可用
                state["error"] = "%s: %s" % (type(exc).__name__, exc)
                result_queue.put({"ok": False, "error": state["error"]})

        thread = threading.Thread(target=target, name="source-check", daemon=True)
        thread.start()
        try:
            payload = result_queue.get(timeout=max(1, int(timeout)))
        except queue_module.Empty:
            # 通知消费线程尽快退出（无法强制终止，但下一轮迭代会检查 stop 标记）
            state["stop"] = True
            return {"ok": False, "error": "检测超时（>%ss）" % timeout, "timeout": True}
        return payload

    def check_source(self, name, trigger="manual", limit=None):
        """
        检测单个抓取源并记录统计。
        :return: dict 检测结果（含聚合后的 success_rate/consecutive_failures）
        """
        handler = SourceHandler()
        record = handler.get_source(name)
        if not record:
            raise SourceError("抓取源不存在: %s" % name, code="source_not_found")
        # 上游代理本身不可用时：需要代理的源无法判断有效性，标记 degraded（不计入失败/自动禁用）
        if record.get("use_proxy", True):
            upstream = check_upstream()
            if upstream.get("enabled") and not upstream.get("ok"):
                result = self._build_result(
                    name, record, "degraded", 0, 0, 0,
                    "上游代理不可用，已跳过检测（%s）" % (upstream.get("error") or "连接失败"), [])
                return self._record(name, record, result, trigger)
        try:
            fetcher = handler.resolve_fetcher(name)
        except SourceError as exc:
            result = self._build_result(name, record, "fail", 0, 0, 0, exc.message, [])
            return self._record(name, record, result, trigger)

        timeout = int(self.conf.sourceCheckTimeout or 60)
        if limit is None:
            limit = int(self.conf.sourceCheckMaxProxies or 0)
        limit = max(0, int(limit or 0))
        started = time.time()
        state = {"count": 0, "valid": 0, "samples": [], "error": "", "stop": False}
        payload = self._consume(fetcher, state, limit, timeout)
        duration_ms = int((time.time() - started) * 1000)

        count, valid = state["count"], state["valid"]
        min_valid = int(self.conf.sourceMinValid or 1)
        if not payload.get("ok"):
            if payload.get("timeout") and count > 0:
                # 超时但已抓到数据：不算彻底失败，标记为 degraded 便于区分“源慢”与“源挂”
                status = "degraded"
                error = payload.get("error") or ("检测超时（>%ss），已抓取 %s 条" % (timeout, count))
            else:
                status, error = "fail", payload.get("error") or state["error"] or "抓取失败"
        elif count == 0:
            status, error = "fail", "未抓取到任何代理"
        elif valid < min_valid:
            status, error = "degraded", "抓到 %s 条但格式合法仅 %s 条" % (count, valid)
        else:
            status, error = "ok", ""
        result = self._build_result(name, record, status, count, valid, duration_ms, error, state["samples"])
        return self._record(name, record, result, trigger)

    @staticmethod
    def _build_result(name, record, status, count, valid, duration_ms, error, samples):
        return {
            "name": name,
            "label": record.get("label") or name,
            "status": status,
            "count": int(count),
            "valid": int(valid),
            "duration_ms": int(duration_ms),
            "error": error or "",
            "samples": list(samples or []),
            "checked_at": _now(),
            "epoch": time.time(),
        }

    def _record(self, name, record, result, trigger):
        """写入统计并处理自动禁用。"""
        result["trigger"] = trigger
        aggregated = {}
        try:
            from helper.stats import Stats
            aggregated = Stats().record_source_check(name, result) or {}
        except Exception as exc:
            logger.warning("记录抓取源检测统计失败: %s", exc)
        merged = dict(result)
        merged.update({key: aggregated[key] for key in (
            "success_rate", "consecutive_failures", "check_count", "last_ok"
        ) if key in aggregated})
        merged.setdefault("success_rate", 0.0)
        merged.setdefault("consecutive_failures", 0)
        merged["auto_disabled"] = False

        threshold = int(self.conf.sourceAutoDisableThreshold or 0)
        if threshold_should_disable(record, result, threshold, merged.get("consecutive_failures", 0)):
            try:
                SourceHandler().set_enabled(name, False)
                merged["auto_disabled"] = True
                logger.warning("抓取源 %s 连续失败 %s 次，已自动禁用",
                               name, merged.get("consecutive_failures"))
            except Exception as exc:
                logger.error("自动禁用抓取源 %s 失败: %s", name, exc)
        logger.info("抓取源检测 %s: status=%s count=%s valid=%s duration=%sms %s",
                    name, result["status"], result["count"], result["valid"],
                    result["duration_ms"], result["error"])
        return merged

    # ------------------------------------------------------------------ #
    # 批量检测
    # ------------------------------------------------------------------ #
    def resolve_names(self, names=None):
        if not names:
            return SourceHandler().enabled_names()
        handler = SourceHandler()
        result = []
        for name in names:
            if handler.get_source(name):
                result.append(name)
        return result

    def check_many(self, names=None, trigger="schedule", task_id=None):
        """
        批量检测（串行/并发受 SOURCE_CHECK_CONCURRENCY 控制）。
        调用方需保证互斥（手动入口通过 start_async，定时任务通过 lock 判断）。
        """
        names = self.resolve_names(names)
        task_id = task_id or "srcchk_%s_%s" % (int(time.time()), uuid.uuid4().hex[:6])
        total = len(names)
        started_at = _now()
        progress = dict(_PROGRESS_DEFAULT)
        progress.update({
            "running": True, "task_id": task_id, "started_at": started_at,
            "total": total, "trigger": trigger, "current": None,
        })
        self._write_progress(progress)
        logger.info("开始批量检测抓取源: task=%s total=%s trigger=%s", task_id, total, trigger)

        results = []
        done = 0
        try:
            concurrency = max(1, min(int(self.conf.sourceCheckConcurrency or 3), 10))
            if total and concurrency > 1:
                with ThreadPoolExecutor(max_workers=concurrency) as executor:
                    futures = {executor.submit(self._safe_check, name, trigger): name for name in names}
                    for future in as_completed(futures):
                        result = future.result()
                        results.append(result)
                        done += 1
                        progress.update({"done": done, "current": result.get("name"), "results": list(results)})
                        self._write_progress(progress)
            else:
                for name in names:
                    result = self._safe_check(name, trigger)
                    results.append(result)
                    done += 1
                    progress.update({"done": done, "current": name, "results": list(results)})
                    self._write_progress(progress)
        finally:
            finished_at = _now()
            summary = {
                "task_id": task_id,
                "started_at": started_at,
                "finished_at": finished_at,
                "epoch": time.time(),
                "duration_ms": int((time.time() - _parse_epoch(started_at)) * 1000) if started_at else 0,
                "total": total,
                "done": done,
                "ok": sum(1 for item in results if item.get("status") == "ok"),
                "degraded": sum(1 for item in results if item.get("status") == "degraded"),
                "fail": sum(1 for item in results if item.get("status") == "fail"),
                "trigger": trigger,
                "results": results,
            }
            progress.update({
                "running": False, "finished_at": finished_at, "done": done,
                "current": None, "results": list(results), "error": "",
            })
            self._write_progress(progress)
            try:
                from helper.stats import Stats
                Stats().record_source_check_run(summary)
            except Exception as exc:
                logger.warning("记录批量抓取源检测汇总失败: %s", exc)
            logger.info("批量检测抓取源完成: total=%s ok=%s degraded=%s fail=%s",
                        total, summary["ok"], summary["degraded"], summary["fail"])
        return summary

    def _safe_check(self, name, trigger):
        try:
            return self.check_source(name, trigger=trigger)
        except Exception as exc:
            logger.error("检测抓取源 %s 异常: %s", name, exc)
            record = SourceHandler().get_source(name) or {"name": name, "label": name}
            result = self._build_result(name, record, "fail", 0, 0, 0, str(exc), [])
            try:
                return self._record(name, record, result, trigger)
            except Exception:
                return result

    # ------------------------------------------------------------------ #
    # 异步入口（管理后台手动触发）
    # ------------------------------------------------------------------ #
    def start_async(self, names=None, trigger="manual"):
        """启动后台批量检测线程，返回任务信息；已在运行时抛 CheckRunning。"""
        names = self.resolve_names(names)
        task_id = "srcchk_%s_%s" % (int(time.time()), uuid.uuid4().hex[:6])
        current = self.status()
        if current.get("running"):
            raise CheckRunning(current.get("task_id"))
        ttl = max(600, int(self.conf.sourceCheckTimeout or 60) * max(len(names), 1) * 2)
        token = None
        try:
            token = self.store.acquire_lock(LOCK_KEY, ttl=ttl)
        except Exception as exc:
            logger.warning("获取抓取源检测锁失败（继续执行）: %s", exc)
            token = "november"
        if token is None:
            raise CheckRunning(self.status().get("task_id"))

        progress = dict(_PROGRESS_DEFAULT)
        progress.update({
            "running": True, "task_id": task_id, "started_at": _now(),
            "total": len(names), "trigger": trigger, "current": None,
        })
        self._write_progress(progress)

        def runner():
            try:
                self.check_many(names=names, trigger=trigger, task_id=task_id)
            except Exception as exc:  # noqa: BLE001
                logger.exception("批量检测抓取源线程异常: %s", exc)
                failed = dict(_PROGRESS_DEFAULT)
                failed.update({"running": False, "task_id": task_id, "error": str(exc),
                               "started_at": progress.get("started_at"), "finished_at": _now()})
                self._write_progress(failed)
            finally:
                if token and token != "november":
                    try:
                        self.store.release_lock(LOCK_KEY, token)
                    except Exception:
                        pass

        thread = threading.Thread(target=runner, name="source-check-batch", daemon=True)
        thread.start()
        return {"task_id": task_id, "state": "running", "total": len(names)}

    def status(self):
        """读取当前/最近一次批量检测进度。"""
        progress = None
        try:
            progress = self.store.get_json(PROGRESS_KEY)
        except Exception:
            progress = None
        if not isinstance(progress, dict):
            progress = dict(_PROGRESS_DEFAULT)
        # 锁过期但进度仍显示 running（进程被杀），做一次校正
        if progress.get("running"):
            try:
                lock_exists = self.store.exists(LOCK_KEY)
            except Exception:
                lock_exists = True
            if not lock_exists:
                progress["running"] = False
                progress["error"] = progress.get("error") or "检测进程已退出"
                self._write_progress(progress)
        return progress

    def is_running(self):
        try:
            return bool(self.status().get("running"))
        except Exception:
            return False

    def _write_progress(self, progress):
        try:
            self.store.set_json(PROGRESS_KEY, progress)
        except Exception as exc:
            logger.debug("写入抓取源检测进度失败: %s", exc)


def threshold_should_disable(record, result, threshold, consecutive_failures):
    """判断是否满足自动禁用条件（独立函数便于测试）。"""
    if not threshold or threshold <= 0:
        return False
    if not record.get("enabled", True):
        return False
    if result.get("status") != "fail":
        return False
    return int(consecutive_failures or 0) >= int(threshold)


def _parse_epoch(text):
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp()
    except Exception:
        return time.time()
