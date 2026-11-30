# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     proxyScheduler
   Author :        jingting
   date：          2026/11/27
   Description :   调度器（抓取 / 存活检测 / 抓取源检测 / 快照 / 心跳 / 命令通道）

   任务（均为 interval 触发器，修改配置后由 config_watch 任务在 15 秒内热更新）：
     - proxy_fetch       抓取代理                FETCH_INTERVAL 分钟
     - proxy_check       代理存活检测            CHECK_INTERVAL 分钟
     - proxy_source_check 抓取源可用性检测        SOURCE_CHECK_INTERVAL 分钟（可开关）
     - pool_snapshot     代理池快照 + 告警检查    SNAPSHOT_INTERVAL 分钟
     - scheduler_heartbeat 心跳                  HEARTBEAT_INTERVAL 秒
     - control_loop      执行管理后台下发的命令    3 秒
     - config_watch      配置热更新              15 秒
     - maintenance       统计清理/命令过期清理     6 小时
-------------------------------------------------
   Change Activity:
                   2019/08/05: proxyScheduler
                   2021/02/23: runProxyCheck时,剩余代理少于POOL_SIZE_MIN时执行抓取
                   2026/11/27: v3.0.0 重构：配置热更新、心跳、源检测、快照、命令通道
-------------------------------------------------
"""
__author__ = 'jingting'

import asyncio
import os
import threading
import time
from collections import Counter
from datetime import datetime, timedelta

from apscheduler.executors.pool import ThreadPoolExecutor as ApThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler

from helper.alert import alert_pool_too_small, alert_source_failing
from helper.anonymity import backfill_anonymity
from helper.check import Checker
from helper.control import Control
from helper.fetch import Fetcher
from helper.region import backfill_regions
from helper.sourceChecker import CheckRunning, SourceChecker
from handler.configHandler import ConfigHandler
from handler.logHandler import LogHandler
from handler.proxyHandler import ProxyHandler
from db.kvStore import get_store
from setting import VERSION

log = LogHandler("scheduler")

# 抓取/存活检测互斥锁（避免定时任务与手动命令并发执行同一类任务）
FETCH_LOCK = "proxy_pool:lock:fetch"
CHECK_LOCK = "proxy_pool:lock:check"
_control_lock = threading.Lock()

# 任务 id
JOB_FETCH = "proxy_fetch"
JOB_CHECK = "proxy_check"
JOB_SOURCE_CHECK = "proxy_source_check"
JOB_SNAPSHOT = "pool_snapshot"
JOB_HEARTBEAT = "scheduler_heartbeat"
JOB_CONTROL = "control_loop"
JOB_CONFIG = "config_watch"
JOB_MAINTENANCE = "maintenance"
JOB_REGION_BACKFILL = "region_backfill"
JOB_ANON_BACKFILL = "anonymity_backfill"

SCHEDULER_STARTED_AT = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
SCHEDULER_STARTED_EPOCH = time.time()


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _format_duration(seconds):
    seconds = max(float(seconds or 0), 0)
    if seconds >= 3600:
        return "%.2f 小时" % (seconds / 3600.0)
    return "%.2f 分钟" % (seconds / 60.0)


# ---------------------------------------------------------------------- #
# 业务任务
# ---------------------------------------------------------------------- #
async def run_proxy_fetch(trigger="schedule", limit=None, sources=None, raise_on_busy=False):
    """抓取一轮代理（可指定源），并把通过格式校验的代理交给 raw 校验队列。"""
    conf = ConfigHandler()
    store = get_store()
    token = None
    try:
        if store.available:
            token = store.acquire_lock(FETCH_LOCK, ttl=4 * 3600)  # 不限量抓取 + raw 校验可能耗时较长
            if token is None:
                message = "已有抓取任务运行中，请稍后重试"
                log.info("[%s] ProxyFetch: %s (trigger=%s)", _now(), message, trigger)
                if raise_on_busy:
                    raise RuntimeError(message)
                return 0
    except Exception:
        token = None
    try:
        fetcher = Fetcher()
        proxy_queue = asyncio.Queue()
        count = 0
        started = time.time()
        log.info("[%s] ProxyFetch start (trigger=%s, interval=%s min, sources=%s)",
                 _now(), trigger, conf.fetchInterval, sources or "all")
        for proxy in fetcher.run(trigger=trigger, limit=limit, sources=sources):
            await proxy_queue.put(proxy)
            count += 1
        log.info("[%s] ProxyFetch collected %s valid-format proxies in %s",
                 _now(), count, _format_duration(time.time() - started))
        if count:
            await Checker("raw", proxy_queue)
        else:
            log.warning("[%s] ProxyFetch: 本轮没有抓到任何可用格式的代理", _now())
        return count
    finally:
        if token:
            try:
                store.release_lock(FETCH_LOCK, token)
            except Exception:
                pass


async def run_proxy_check(trigger="schedule"):
    """对代理池做一轮存活检测，池子过小时先触发一次抓取。"""
    conf = ConfigHandler()
    store = get_store()
    token = None
    try:
        if store.available:
            token = store.acquire_lock(CHECK_LOCK, ttl=3 * 3600)
            if token is None:
                log.info("[%s] ProxyCheck: 已有存活检测任务运行中，跳过本次触发(trigger=%s)", _now(), trigger)
                return {"checked": 0, "before": 0, "after": 0, "skipped": True}
    except Exception:
        token = None
    try:
        proxy_handler = ProxyHandler()
        started = time.time()
        before = int(proxy_handler.db.getCount().get("total", 0))
        fetched = 0
        min_size = int(conf.poolSizeMin or 0)
        if before < min_size:
            log.info("[%s] ProxyCheck: 池子数量 %s < %s，先触发一次抓取", _now(), before, min_size)
            fetched = await run_proxy_fetch(trigger="auto")
            before = int(proxy_handler.db.getCount().get("total", 0))
        proxies = proxy_handler.getAll()
        checked = len(proxies)
        log.info("[%s] ProxyCheck start (trigger=%s, checked=%s, fetched=%s)",
                 _now(), trigger, checked, fetched)
        queue = asyncio.Queue()
        for proxy in proxies:
            queue.put_nowait(proxy)
        await Checker("use", queue)
        after = int(proxy_handler.db.getCount().get("total", 0))
        duration = time.time() - started
        log.info("[%s] ProxyCheck finished: before=%s after=%s removed=%s in %s",
                 _now(), before, after, max(before - after, 0), _format_duration(duration))
        _record_check_run(started, duration, checked, before, after, fetched, trigger)
        return {"checked": checked, "before": before, "after": after}
    finally:
        if token:
            try:
                store.release_lock(CHECK_LOCK, token)
            except Exception:
                pass


def _record_check_run(started, duration, checked, before, after, fetched, trigger):
    try:
        from helper.stats import Stats
        Stats().record_check_run({
            "started_at": datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": _now(),
            "epoch": time.time(),
            "duration_ms": int(duration * 1000),
            "checked": int(checked),
            "alive": int(after),
            "before": int(before),
            "after": int(after),
            "removed": int(max(before - after, 0)),
            "fetched": int(fetched),
            "trigger": trigger,
            "error": None,
        })
    except Exception as exc:
        log.warning("记录存活检测统计失败: %s", exc)


def run_source_check_job(trigger="schedule"):
    """定时检测抓取源可用性。"""
    conf = ConfigHandler()
    if not bool(conf.sourceCheckEnabled):
        return None
    checker = SourceChecker()
    if checker.is_running():
        log.info("[%s] SourceCheck: 已有检测任务运行中，跳过本轮", _now())
        return None
    try:
        summary = checker.check_many(trigger=trigger)
    except CheckRunning:
        log.info("[%s] SourceCheck: 已有检测任务运行中，跳过", _now())
        return None
    except Exception as exc:  # noqa: BLE001
        log.exception("[%s] SourceCheck 异常: %s", _now(), exc)
        return None
    # 连续失败的源发告警
    try:
        from helper.stats import Stats
        stats = Stats().source_stats() or {}
        threshold = int(conf.alertSourceFailCount or 0)
        for name, item in stats.items():
            if item.get("status") == "fail":
                alert_source_failing(name, int(item.get("consecutive_failures") or 0), threshold)
    except Exception as exc:
        log.debug("抓取源告警检查失败: %s", exc)
    return summary


def _collect_snapshot():
    """采集一次代理池快照（总量/类型/匿名级别/地区）。"""
    proxy_handler = ProxyHandler()
    proxies = proxy_handler.getAll()
    total = len(proxies)
    type_counter = Counter()
    anonymous_counter = Counter()
    region_counter = Counter()
    for proxy in proxies:
        for ptype in getattr(proxy, "proxy_type", None) or []:
            type_counter[ptype] += 1
        anonymous = getattr(proxy, "anonymous", None)
        anonymous_counter[str(anonymous if anonymous is not None else -1)] += 1
        region = getattr(proxy, "region", "") or ""
        if region:
            region_counter[region] += 1
    fetched_total = 0
    try:
        raw = proxy_handler.getProxyCount()
        if raw:
            import json
            data = raw if isinstance(raw, dict) else json.loads(raw)
            fetched_total = int(data.get("total", 0) or 0)
    except Exception:
        fetched_total = 0
    return {
        "ts": _now(),
        "epoch": time.time(),
        "total": total,
        "fetched_total": fetched_total,
        "types": dict(type_counter),
        "anonymous": dict(anonymous_counter),
        "regions": dict(region_counter.most_common(30)),
    }


def run_snapshot_job():
    """池快照 + 告警检查（代理池过小）。"""
    conf = ConfigHandler()
    try:
        snapshot = _collect_snapshot()
        from helper.stats import Stats
        Stats().record_pool_snapshot(snapshot)
        log.info("[%s] PoolSnapshot: total=%s fetched_total=%s",
                 _now(), snapshot["total"], snapshot["fetched_total"])
        alert_pool_too_small(snapshot["total"], int(conf.alertPoolMin or 0))
    except Exception as exc:  # noqa: BLE001
        log.warning("代理池快照失败: %s", exc)


def run_region_backfill_job():
    """地区回填任务：批量修复代理池中地区未知的代理（ip-api batch 优先）。"""
    try:
        result = backfill_regions()
        if result.get("checked"):
            log.info("[%s] RegionBackfill: checked=%s resolved=%s failed=%s duration=%sms",
                     _now(), result.get("checked"), result.get("resolved"),
                     result.get("failed"), result.get("duration_ms"))
    except Exception as exc:  # noqa: BLE001
        log.warning("地区回填任务失败: %s", exc)


def run_anonymity_backfill_job():
    """匿名级别回填任务：修复历史"未知/非HTTP代理"数据。"""
    try:
        result = backfill_anonymity()
        if result.get("checked"):
            log.info("[%s] AnonymityBackfill: checked=%s resolved=%s failed=%s duration=%sms",
                     _now(), result.get("checked"), result.get("resolved"),
                     result.get("failed"), result.get("duration_ms"))
    except Exception as exc:  # noqa: BLE001
        log.warning("匿名级别回填任务失败: %s", exc)


def run_heartbeat_job(scheduler):
    """写调度器心跳（含任务下次运行时间），供管理后台判断在线状态。"""
    try:
        from helper.stats import Stats
        jobs = []
        for job in scheduler.get_jobs():
            next_run = getattr(job, "next_run_time", None)
            jobs.append({
                "id": job.id,
                "name": job.name,
                "next_run": next_run.strftime("%Y-%m-%d %H:%M:%S") if next_run else "",
            })
        Stats().hb_set("scheduler", {
            "pid": os.getpid(),
            "started_at": SCHEDULER_STARTED_AT,
            "uptime_seconds": int(time.time() - SCHEDULER_STARTED_EPOCH),
            "version": VERSION,
            "jobs": jobs,
        })
    except Exception as exc:
        log.debug("写调度器心跳失败: %s", exc)


def run_control_job():
    """执行管理后台下发的命令（抓取/存活检测）。"""
    if not _control_lock.acquire(blocking=False):
        return
    try:
        control = Control()
        try:
            tasks = control.poll(limit=3)
        except Exception as exc:
            log.warning("读取命令队列失败: %s", exc)
            return
        for task in tasks:
            task_id = task.get("task_id")
            command = task.get("command")
            log.info("[%s] Control: 执行命令 %s (%s)", _now(), command, task_id)
            try:
                if command == "fetch":
                    params = task.get("params") or {}
                    source_name = str(params.get("source") or "").strip() or None
                    fetched = asyncio.run(run_proxy_fetch(
                        trigger="manual",
                        sources=[source_name] if source_name else None,
                        raise_on_busy=True))
                    result = {"fetched": fetched, "source": source_name or "all"}
                elif command == "check":
                    result = asyncio.run(run_proxy_check(trigger="manual"))
                elif command == "source_check":
                    checker = SourceChecker()
                    result = checker.start_async(trigger="manual")
                elif command == "region_backfill":
                    result = backfill_regions()
                elif command == "anonymity_backfill":
                    result = backfill_anonymity()
                else:
                    raise ValueError("不支持的命令: %s" % command)
                control.complete(task_id, result=result)
            except Exception as exc:  # noqa: BLE001
                log.exception("命令执行失败 %s: %s", task_id, exc)
                control.complete(task_id, error=str(exc))
    finally:
        _control_lock.release()


def run_maintenance_job():
    """清理过期命令与历史统计。"""
    try:
        from helper.stats import Stats
        conf = ConfigHandler()
        removed = Control().expire_stale()
        Stats().flush_api()
        Stats().trim(int(conf.statsRetentionDays or 7))
        log.info("[%s] Maintenance: 清理过期命令 %s 条", _now(), removed)
    except Exception as exc:
        log.warning("维护任务失败: %s", exc)


# ---------------------------------------------------------------------- #
# 任务注册 / 配置热更新
# ---------------------------------------------------------------------- #
def _job_interval_seconds(job):
    try:
        return int(job.trigger.interval.total_seconds())
    except Exception:
        return None


def ensure_interval_job(scheduler, job_id, func, seconds, executor, name,
                        enabled=True, initial_delay_seconds=None, args=None):
    """确保某 interval 任务按最新配置运行（不存在则创建，间隔变化则原地更新）。"""
    seconds = max(int(seconds), 1)
    existing = scheduler.get_job(job_id)
    if not enabled:
        if existing:
            scheduler.remove_job(job_id)
            log.info("任务 %s 已停用", job_id)
        return
    if existing is None:
        next_run = datetime.now() + timedelta(seconds=int(initial_delay_seconds if initial_delay_seconds is not None else 5))
        scheduler.add_job(func, "interval", seconds=seconds, id=job_id, name=name,
                          executor=executor, next_run_time=next_run,
                          max_instances=1, coalesce=True, replace_existing=True,
                          args=args or ())
        log.info("任务 %s 已注册: 每 %s 秒执行一次", job_id, seconds)
        return
    current = _job_interval_seconds(existing)
    if current != seconds:
        scheduler.reschedule_job(job_id, trigger="interval", seconds=seconds)
        log.info("任务 %s 间隔已更新: %s -> %s 秒", job_id, current, seconds)


def run_config_watch_job(scheduler):
    """每 15 秒检查一次配置，间隔/开关变化即时应用到调度器。"""
    try:
        conf = ConfigHandler()
        ensure_interval_job(scheduler, JOB_FETCH, _job_fetch, int(conf.fetchInterval) * 60,
                            "fetch_pool", "proxy采集")
        ensure_interval_job(scheduler, JOB_CHECK, _job_check, int(conf.checkInterval) * 60,
                            "check_pool", "proxy检查")
        ensure_interval_job(scheduler, JOB_SOURCE_CHECK, run_source_check_job,
                            int(conf.sourceCheckInterval) * 60, "system_pool", "抓取源检测",
                            enabled=bool(conf.sourceCheckEnabled))
        ensure_interval_job(scheduler, JOB_SNAPSHOT, run_snapshot_job,
                            int(conf.snapshotInterval) * 60, "system_pool", "池快照")
        ensure_interval_job(scheduler, JOB_REGION_BACKFILL, run_region_backfill_job,
                            int(conf.regionBackfillInterval) * 60, "system_pool", "地区回填",
                            enabled=bool(conf.regionBackfillEnabled))
        ensure_interval_job(scheduler, JOB_ANON_BACKFILL, run_anonymity_backfill_job,
                            int(conf.anonymityBackfillInterval) * 60, "system_pool", "匿名回填",
                            enabled=bool(conf.anonymityBackfillEnabled))
        ensure_interval_job(scheduler, JOB_HEARTBEAT, run_heartbeat_job,
                            int(conf.heartbeatInterval), "system_pool", "心跳",
                            args=(scheduler,))
    except Exception as exc:
        log.warning("配置热更新检查失败: %s", exc)


def _job_fetch():
    started = time.time()
    log.info("[%s] Starting proxy fetch...", _now())
    try:
        asyncio.run(run_proxy_fetch(trigger="schedule"))
    except Exception as exc:  # noqa: BLE001
        log.exception("抓取任务异常: %s", exc)
    log.info("[%s] Proxy fetch finished in %s", _now(), _format_duration(time.time() - started))


def _job_check():
    started = time.time()
    log.info("[%s] Starting proxy check...", _now())
    try:
        asyncio.run(run_proxy_check(trigger="schedule"))
    except Exception as exc:  # noqa: BLE001
        log.exception("存活检测任务异常: %s", exc)
    log.info("[%s] Proxy check finished in %s", _now(), _format_duration(time.time() - started))


def _last_run_epoch(kind):
    """读取最近一次抓取/检测的完成时间（epoch），用于重启后延续调度周期，避免重启即全量抓取。"""
    try:
        from helper.stats import Stats
        stats = Stats()
        if kind == "fetch":
            run = stats.latest_fetch_run() or {}
        elif kind == "check":
            run = stats.latest_check_run() or {}
        else:
            run = stats.latest_source_check_run() or {}
        epoch = float(run.get("epoch") or 0)
        if epoch > 0:
            return epoch
    except Exception:
        pass
    # 兼容旧版本数据：抓取时间记录在 proxyCount 的 fetch_time 字段中
    if kind == "fetch":
        try:
            import json as _json
            raw = ProxyHandler().getProxyCount()
            data = raw if isinstance(raw, dict) else _json.loads(raw or "{}")
            fetch_time = (data or {}).get("fetch_time") or ""
            if fetch_time:
                return datetime.strptime(fetch_time, "%Y-%m-%d %H:%M:%S").timestamp()
        except Exception:
            pass
    return 0.0


def clear_stale_task_locks(store=None):
    """清理上次进程异常退出遗留的抓取/检测锁（单调度器部署，启动时调用）。"""
    store = store or get_store()
    cleared = []
    if not getattr(store, "available", False):
        return cleared
    for key in (FETCH_LOCK, CHECK_LOCK):
        try:
            if store.delete(key):
                cleared.append(key)
        except Exception as exc:  # noqa: BLE001
            log.warning("清理遗留任务锁失败 %s: %s", key, exc)
    if cleared:
        log.warning("检测到上次进程遗留的任务锁，已清理: %s", ", ".join(cleared))
    return cleared


def _initial_next_run(interval_seconds, last_epoch, default_delay_seconds):
    """根据上次运行时间计算重启后的首次运行时间，保持原有调度节奏。"""
    now = time.time()
    if last_epoch:
        remain = int(interval_seconds) - int(now - last_epoch)
        if remain > 2:
            return datetime.now() + timedelta(seconds=min(remain, int(interval_seconds)))
    return datetime.now() + timedelta(seconds=int(default_delay_seconds))


def runScheduler():
    """启动调度器（阻塞）。"""
    conf = ConfigHandler()
    scheduler = BlockingScheduler(
        executors={
            "fetch_pool": ApThreadPoolExecutor(max_workers=20),
            "check_pool": ApThreadPoolExecutor(max_workers=10),
            "system_pool": ApThreadPoolExecutor(max_workers=5),
        },
        job_defaults={
            "coalesce": True,
            "max_instances": 1,
        },
        timezone=conf.timezone,
        logger=log,
    )

    # 清理上次运行遗留的命令；上次进程中断留下的 running 任务标记为失败
    try:
        control = Control()
        control.recover_interrupted()
        control.expire_stale()
    except Exception as exc:
        log.warning("清理历史命令失败: %s", exc)

    # 上一次进程被部署重建/异常退出时可能残留分布式任务锁（fetch 锁 TTL 4h），
    # 启动时清理，避免后续定时抓取被“任务进行中”永久跳过。
    try:
        clear_stale_task_locks()
    except Exception as exc:  # noqa: BLE001
        log.warning("清理遗留任务锁异常: %s", exc)

    now = datetime.now()
    fetch_interval = int(conf.fetchInterval) * 60
    check_interval = int(conf.checkInterval) * 60
    source_interval = int(conf.sourceCheckInterval) * 60
    fetch_next = _initial_next_run(fetch_interval, _last_run_epoch("fetch"), 5)
    check_next = _initial_next_run(check_interval, _last_run_epoch("check"), 30 * 60)
    source_next = _initial_next_run(source_interval, _last_run_epoch("source_check"), 10 * 60)
    log.info("首次运行时间: fetch=%s check=%s source_check=%s",
             fetch_next.strftime("%H:%M:%S"), check_next.strftime("%H:%M:%S"),
             source_next.strftime("%H:%M:%S"))

    scheduler.add_job(_job_fetch, "interval", seconds=fetch_interval,
                      id=JOB_FETCH, name="proxy采集", executor="fetch_pool",
                      next_run_time=fetch_next,
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(_job_check, "interval", seconds=check_interval,
                      id=JOB_CHECK, name="proxy检查", executor="check_pool",
                      next_run_time=check_next,
                      max_instances=1, coalesce=True, replace_existing=True)
    if bool(conf.sourceCheckEnabled):
        scheduler.add_job(run_source_check_job, "interval", seconds=source_interval,
                          id=JOB_SOURCE_CHECK, name="抓取源检测", executor="system_pool",
                          next_run_time=source_next,
                          max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(run_snapshot_job, "interval", seconds=int(conf.snapshotInterval) * 60,
                      id=JOB_SNAPSHOT, name="池快照", executor="system_pool",
                      next_run_time=now + timedelta(seconds=30),
                      max_instances=1, coalesce=True, replace_existing=True)
    if bool(conf.regionBackfillEnabled):
        scheduler.add_job(run_region_backfill_job, "interval",
                          seconds=int(conf.regionBackfillInterval) * 60,
                          id=JOB_REGION_BACKFILL, name="地区回填", executor="system_pool",
                          next_run_time=now + timedelta(seconds=45),
                          max_instances=1, coalesce=True, replace_existing=True)
    if bool(conf.anonymityBackfillEnabled):
        scheduler.add_job(run_anonymity_backfill_job, "interval",
                          seconds=int(conf.anonymityBackfillInterval) * 60,
                          id=JOB_ANON_BACKFILL, name="匿名回填", executor="system_pool",
                          next_run_time=now + timedelta(seconds=90),
                          max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(run_heartbeat_job, "interval", seconds=int(conf.heartbeatInterval),
                      id=JOB_HEARTBEAT, name="心跳", executor="system_pool",
                      next_run_time=now + timedelta(seconds=2),
                      max_instances=1, coalesce=True, replace_existing=True,
                      args=[scheduler])
    scheduler.add_job(run_control_job, "interval", seconds=3,
                      id=JOB_CONTROL, name="命令通道", executor="system_pool",
                      next_run_time=now + timedelta(seconds=2),
                      max_instances=5, coalesce=True, replace_existing=True)
    scheduler.add_job(run_config_watch_job, "interval", seconds=15,
                      id=JOB_CONFIG, name="配置热更新", executor="system_pool",
                      next_run_time=now + timedelta(seconds=5),
                      max_instances=1, coalesce=True, replace_existing=True,
                      args=[scheduler])
    scheduler.add_job(run_maintenance_job, "interval", hours=6,
                      id=JOB_MAINTENANCE, name="维护清理", executor="system_pool",
                      next_run_time=now + timedelta(minutes=5),
                      max_instances=1, coalesce=True, replace_existing=True)

    log.info("调度器启动完成: fetch=%s min, check=%s min, source_check=%s min, snapshot=%s min",
             conf.fetchInterval, conf.checkInterval, conf.sourceCheckInterval, conf.snapshotInterval)
    # 启动代理网关（HTTP/SOCKS5 本地代理服务器；由配置中心热更新）
    try:
        from helper.proxy_server import manager as proxy_server_manager
        proxy_server_manager.start()
    except Exception as exc:  # noqa: BLE001 - 网关异常不能影响抓取/检测主流程
        log.warning("启动代理网关失败: %s", exc)

    scheduler.start()


# ---------------------------------------------------------------------- #
# CLI 入口（python proxyPool.py fetch / check / source-check 使用）
# ---------------------------------------------------------------------- #
def run_fetch_once(trigger="manual", limit=None):
    log.info("手动抓取开始")
    result = asyncio.run(run_proxy_fetch(trigger=trigger, limit=limit))
    log.info("手动抓取完成: %s", result)
    return result


def run_check_once(trigger="manual"):
    log.info("手动存活检测开始")
    result = asyncio.run(run_proxy_check(trigger=trigger))
    log.info("手动存活检测完成: %s", result)
    return result


def run_source_check_once(trigger="manual"):
    log.info("手动抓取源检测开始")
    result = SourceChecker().check_many(trigger=trigger)
    log.info("手动抓取源检测完成: %s", result)
    return result


if __name__ == "__main__":
    runScheduler()
