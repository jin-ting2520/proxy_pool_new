# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     stats
   Author :        jingting
   date：          2026/11/27
   Description :   指标统计模块（代理池快照 / 抓取与存活检测运行记录 /
                   抓取源检测统计与历史 / API 分钟级统计 / 进程心跳 /
                   系统与 Redis 信息 / 数据维护）

   设计约束：
   1. 单例：Stats() 每次返回同一实例（模块级 _instance + 锁），
      供 api/、helper/ 多模块共享。
   2. 永不抛出异常：所有 Redis 操作、/proc 读取均 try/except 兜底；
      Redis 不可用时返回空列表 / 默认 dict，保证 /health 与管理页在
      Redis 故障时仍能打开。
   3. 不导入 handler.logHandler / handler.configHandler，避免循环依赖；
      日志直接用 logging.getLogger(__name__)，Redis 连接统一走
      db.kvStore.get_store()。
   4. 目标运行环境 Debian + Python 3.12（Docker），本地 Windows Python 3.13
      亦可运行；仅使用标准库，不新增第三方依赖。
   5. 所有 Redis 键实际为 db.kvStore.PREFIX + 逻辑键名，
      例如逻辑键 stats:pool 实际为 proxy_pool:stats:pool。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增（指标统计模块）
-------------------------------------------------
"""

import logging
import os
import shutil
import threading
import time
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

try:  # 极端环境（缺少 db 包）下模块仍可导入，所有方法降级为空实现
    from db import kvStore
except Exception:  # pragma: no cover - 正常部署不会走到这里
    kvStore = None
    logger.warning("stats: 无法导入 db.kvStore，统计模块降级为空实现", exc_info=True)

__all__ = ["Stats"]

# ---------------------------------------------------------------------- #
# 常量
# ---------------------------------------------------------------------- #
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"   # 统一时间字符串格式
_MINUTE_FORMAT = "%Y%m%d%H%M"        # API 分钟统计 field 格式

# Redis 逻辑键名（实际键名 = db.kvStore.PREFIX + 以下名称）
KEY_POOL = "stats:pool"
KEY_FETCH = "stats:fetch"
KEY_CHECK = "stats:check"
KEY_SOURCE_CHECK = "stats:source_check"
KEY_SOURCE_RUN = "stats:source_run"
KEY_SOURCE_STATS = "source:stats"
KEY_API_TOTAL = "stats:api_total"
KEY_API_MIN = "stats:api_min"
KEY_HEARTBEAT = "heartbeat"

# 各列表上限（与 docs/INTERNAL_CONTRACTS.md §1.1 保持一致）
CAP_POOL = 2000
CAP_FETCH = 500
CAP_CHECK = 500
CAP_SOURCE_CHECK = 1000
CAP_SOURCE_RUN = 200

# API 统计进程内缓冲参数
API_FLUSH_COUNT = 20          # 缓冲满 20 条触发批量刷写
API_FLUSH_INTERVAL = 10.0     # 距上次刷写超过 10 秒触发批量刷写
API_FLUSH_BACKOFF = 30.0      # 刷写失败后的退避时间（秒），避免持续阻塞
API_BUFFER_MAX = 50000        # 缓冲条数上限，Redis 长期不可用时丢弃防止内存膨胀
API_SERIES_MAX_MINUTES = 1440  # api_series 最多返回 1440 分钟（24 小时）
API_TOP_ENDPOINTS = 10        # api_totals 中 top_endpoints 条数

# 系统采样
CPU_CACHE_SECONDS = 2.0       # /proc/stat CPU 采样缓存时间（秒）
HEARTBEAT_TIMEOUT = 60.0      # 心跳超过该秒数视为离线（与 adminApi/proxyApi 阈值一致）
TRIM_BATCH_SIZE = 500         # trim 时单次 HDEL 字段数

# 进程启动时间兜底值（模块导入时刻，Windows 等无 /proc 环境使用）
_MODULE_IMPORT_TS = time.time()

# API 路径计数中已知端点 -> 展示用路径（兼容调用方传 "get" 或 "/get/"）
_KNOWN_API_PATHS = {
    "get": "/get/",
    "pop": "/pop/",
    "all": "/all/",
    "count": "/count/",
}


# ---------------------------------------------------------------------- #
# 通用小工具（全部不抛异常）
# ---------------------------------------------------------------------- #
def _now_str():
    """返回当前本地时间字符串，格式 %Y-%m-%d %H:%M:%S。"""
    try:
        return datetime.now().strftime(_TIME_FORMAT)
    except Exception:  # pragma: no cover - 系统时间异常
        return ""


def _fmt_ts(epoch):
    """把 epoch 秒格式化为 %Y-%m-%d %H:%M:%S；失败返回空字符串。"""
    try:
        return datetime.fromtimestamp(float(epoch)).strftime(_TIME_FORMAT)
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _to_text(value, default=""):
    """把任意值转成 str（兼容 bytes）；None 返回 default。"""
    if value is None:
        return default
    try:
        if isinstance(value, bytes):
            return value.decode("utf-8", "ignore")
        return str(value)
    except Exception:  # pragma: no cover
        return default


def _to_int(value, default=0):
    """把任意值转成 int（兼容 str/bytes/float）；失败返回 default。"""
    try:
        if value is None:
            return default
        if isinstance(value, bytes):
            value = value.decode("utf-8", "ignore")
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_float(value, default=None):
    """把任意值转成 float（兼容 str/bytes）；失败返回 default。"""
    try:
        if value is None:
            return default
        if isinstance(value, bytes):
            value = value.decode("utf-8", "ignore")
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp_int(value, minimum, maximum, default):
    """把 value 转成 int 并裁剪到 [minimum, maximum]。"""
    number = _to_int(value, default)
    return max(minimum, min(maximum, number))


def _key(name):
    """拼接 Redis 实际键名：db.kvStore.PREFIX + 逻辑键名。"""
    prefix = getattr(kvStore, "PREFIX", "proxy_pool:") if kvStore is not None else "proxy_pool:"
    return "{}{}".format(prefix, name)


def _with_defaults(data, defaults):
    """为 dict 补齐缺失字段（不覆盖调用方已提供的值）。"""
    result = dict(data) if isinstance(data, dict) else {}
    for key, value in defaults.items():
        if key not in result:
            result[key] = value() if callable(value) else value
    return result


def _normalize_api_path(path):
    """规范化 API 路径：去掉 query/fragment、截断超长路径；空值记为 "/"。"""
    try:
        path = str(path or "")
    except Exception:  # pragma: no cover
        path = ""
    path = path.split("?", 1)[0].split("#", 1)[0].strip()
    if not path:
        path = "/"
    if len(path) > 120:
        path = path[:120]
    return path


def _display_api_path(field):
    """把 stats:api_total 的 field 转成展示用路径（已知端点补全为 /get/ 形式）。"""
    if field in _KNOWN_API_PATHS:
        return _KNOWN_API_PATHS[field]
    if field.startswith("/"):
        return field
    return "/" + field


def _recent_minute_keys(count):
    """返回最近 count 个分钟 field（旧 -> 新，格式 YYYYmmddHHMM）。"""
    count = _clamp_int(count, 1, API_SERIES_MAX_MINUTES, 60)
    base = datetime.now().replace(second=0, microsecond=0)
    return [(base - timedelta(minutes=offset)).strftime(_MINUTE_FORMAT)
            for offset in range(count - 1, -1, -1)]


def _minute_fields(minutes):
    """把分钟 key 列表展开为 [key, e_key, ...]，用于批量读取请求/错误计数。"""
    fields = []
    for minute in minutes:
        fields.append(minute)
        fields.append("e_" + minute)
    return fields


def _format_heartbeat(raw):
    """把心跳 hash 的原始 JSON 解析为 {"ts","age","info"}；非法返回 None。"""
    if not isinstance(raw, dict):
        return None
    ts = _to_float(raw.get("ts"))
    if ts is None:
        return None
    info = raw.get("info")
    return {
        "ts": ts,
        "age": round(max(0.0, time.time() - ts), 3),
        "info": info if isinstance(info, dict) else {},
    }


# ---------------------------------------------------------------------- #
# 系统信息采集（Linux 读 /proc；其它平台优雅降级为 0 / 默认值）
# ---------------------------------------------------------------------- #
def _read_cpu_sample():
    """读取 /proc/stat 首行，返回 (总 jiffies, 空闲 jiffies)；非 Linux 返回 None。"""
    try:
        with open("/proc/stat", "r", encoding="utf-8") as fp:
            line = fp.readline()
    except (OSError, IOError):
        return None
    if not line.startswith("cpu "):
        return None
    try:
        fields = [int(value) for value in line.split()[1:]]
    except (TypeError, ValueError):
        return None
    if len(fields) < 4:
        return None
    # 第 4、5 列分别为 idle、iowait，二者均视为空闲
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    return sum(fields), idle


def _read_load_avg():
    """读取系统负载 [1, 5, 15] 分钟；失败返回 [0.0, 0.0, 0.0]。"""
    try:
        with open("/proc/loadavg", "r", encoding="utf-8") as fp:
            parts = fp.read().split()
        return [round(float(parts[0]), 2), round(float(parts[1]), 2), round(float(parts[2]), 2)]
    except (OSError, IOError, TypeError, ValueError, IndexError):
        pass
    try:
        return [round(float(value), 2) for value in os.getloadavg()]
    except (OSError, AttributeError):
        return [0.0, 0.0, 0.0]


def _read_memory_info():
    """读取 /proc/meminfo，返回 {"total","used","percent"}（单位字节）。"""
    result = {"total": 0, "used": 0, "percent": 0.0}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fp:
            lines = fp.readlines()
    except (OSError, IOError):
        return result
    values = {}
    for line in lines:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        parts = rest.strip().split()
        if not parts:
            continue
        values[name.strip()] = _to_int(parts[0])
    total = values.get("MemTotal", 0) * 1024
    if total <= 0:
        return result
    available = values.get("MemAvailable")
    if available is None:
        available = (values.get("MemFree", 0) + values.get("Buffers", 0) +
                     values.get("Cached", 0))
    available *= 1024
    used = max(0, total - available)
    return {
        "total": int(total),
        "used": int(used),
        "percent": round(used * 100.0 / total, 2),
    }


def _read_uptime_seconds():
    """读取 /proc/uptime 系统运行秒数；失败返回 0。"""
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as fp:
            return int(float(fp.read().split()[0]))
    except (OSError, IOError, TypeError, ValueError, IndexError):
        return 0


def _read_disk_info():
    """读取根分区磁盘占用，返回 {"total","used","percent"}（单位字节）。"""
    result = {"total": 0, "used": 0, "percent": 0.0}
    try:
        usage = shutil.disk_usage(os.path.abspath(os.sep))
        total = int(usage.total)
        used = int(usage.used)
        if total <= 0:
            return result
        return {
            "total": total,
            "used": used,
            "percent": round(used * 100.0 / total, 2),
        }
    except (OSError, IOError, AttributeError, ValueError):
        return result


def _read_rss_bytes():
    """读取当前进程常驻内存字节数；非 Linux / 失败返回 0。"""
    try:
        with open("/proc/self/statm", "r", encoding="utf-8") as fp:
            parts = fp.read().split()
        pages = int(parts[1])
        return pages * int(os.sysconf("SC_PAGE_SIZE"))
    except (OSError, IOError, TypeError, ValueError, IndexError, AttributeError):
        pass
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fp:
            for line in fp:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, IOError, TypeError, ValueError, IndexError):
        pass
    return 0


def _read_thread_count():
    """读取当前进程线程数；非 Linux / 失败返回 None。"""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fp:
            for line in fp:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, IOError, TypeError, ValueError, IndexError):
        pass
    return None


def _read_process_cpu_seconds():
    """读取当前进程累计 CPU 秒数（utime + stime）；失败返回 None。"""
    try:
        with open("/proc/self/stat", "r", encoding="utf-8") as fp:
            stat = fp.read()
        rest = stat[stat.rfind(")") + 2:].split()
        utime = int(rest[11])
        stime = int(rest[12])
        hz = int(os.sysconf("SC_CLK_TCK"))
        if hz <= 0:
            return None
        return (utime + stime) / float(hz)
    except (OSError, IOError, TypeError, ValueError, IndexError, AttributeError):
        return None


def _read_process_started_at():
    """推算当前进程启动时间（epoch 秒）；失败回退到模块导入时刻。"""
    try:
        with open("/proc/self/stat", "r", encoding="utf-8") as fp:
            stat = fp.read()
        rest = stat[stat.rfind(")") + 2:].split()
        start_ticks = int(rest[19])
        hz = int(os.sysconf("SC_CLK_TCK"))
        btime = 0
        with open("/proc/stat", "r", encoding="utf-8") as fp:
            for line in fp:
                if line.startswith("btime "):
                    btime = int(line.split()[1])
                    break
        if btime > 0 and hz > 0:
            return btime + start_ticks / float(hz)
    except (OSError, IOError, TypeError, ValueError, IndexError, AttributeError):
        pass
    return _MODULE_IMPORT_TS


def _read_cpu_count():
    """返回可用 CPU 核数，至少为 1。"""
    try:
        count = os.cpu_count()
        if count:
            return int(count)
    except Exception:  # pragma: no cover
        pass
    return 1


# ---------------------------------------------------------------------- #
# 单例
# ---------------------------------------------------------------------- #
_instance = None
_instance_lock = threading.Lock()


class Stats(object):
    """指标统计单例。

    用法::

        from helper.stats import Stats
        stats = Stats()   # 每次返回同一实例

    所有方法均不抛出异常；Redis 不可用时返回空列表或默认值。
    """

    def __new__(cls):
        global _instance
        if _instance is None:
            with _instance_lock:
                if _instance is None:
                    _instance = object.__new__(cls)
        return _instance

    def __init__(self):
        # 单例只初始化一次
        if getattr(self, "_initialized", False):
            return
        # API 请求计数进程内缓冲（线程安全）
        self._api_lock = threading.Lock()
        self._api_buf = self._empty_api_buffer()
        self._api_last_flush = time.time()
        self._api_backoff_until = 0.0
        # 系统 CPU 采样缓存
        self._cpu_lock = threading.Lock()
        self._cpu_sample = None
        self._cpu_value = 0.0
        self._cpu_value_at = 0.0
        # 进程 CPU 采样
        self._proc_lock = threading.Lock()
        self._proc_sample = None
        self._proc_cpu_value = 0.0
        # 进程启动时间（近似值，用于 process_info.started_at）
        self._started_at = _read_process_started_at()
        self._initialized = True

    # ------------------------------------------------------------------ #
    # 内部：存储访问与通用读写
    # ------------------------------------------------------------------ #
    @staticmethod
    def _empty_api_buffer():
        """返回空的 API 统计缓冲结构。"""
        return {"total": 0, "errors": 0, "paths": {}, "minutes": {}}

    @staticmethod
    def _get_store():
        """获取共享 KvStore 实例；异常时返回 None（不抛出）。"""
        try:
            if kvStore is None:
                return None
            return kvStore.get_store()
        except Exception:
            logger.warning("stats: 获取 KvStore 失败", exc_info=True)
            return None

    def _get_redis(self):
        """获取可用的 Redis 存储；未配置/不可用/异常时返回 None。"""
        store = self._get_store()
        if store is None:
            return None
        try:
            if not getattr(store, "available", False):
                return None
        except Exception:
            logger.warning("stats: 检查 Redis 可用性失败", exc_info=True)
            return None
        return store

    def _read_json_list(self, key_name, cap, limit):
        """读取 JSON 列表（新 -> 旧），最多 limit 条；失败返回 []。"""
        try:
            limit = _clamp_int(limit, 1, cap, cap)
            store = self._get_redis()
            if store is None:
                return []
            items = store.lrange_json(_key(key_name), 0, limit - 1)
            return items if isinstance(items, list) else []
        except Exception:
            logger.warning("stats: 读取列表 %s 失败", key_name, exc_info=True)
            return []

    def _latest_json(self, key_name, cap):
        """读取 JSON 列表最新一条；无数据返回 None。"""
        items = self._read_json_list(key_name, cap, 1)
        return items[0] if items else None

    def _write_json_list(self, key_name, value, cap):
        """向 JSON 列表头部追加一条记录并按 cap 裁剪；失败静默。"""
        try:
            if not isinstance(value, dict):
                logger.warning("stats: 列表 %s 写入数据不是 dict，已忽略", key_name)
                return
            store = self._get_redis()
            if store is None:
                return
            store.lpush_json(_key(key_name), value, cap=cap)
        except Exception:
            logger.warning("stats: 写入列表 %s 失败", key_name, exc_info=True)

    # ------------------------------------------------------------------ #
    # 池快照
    # ------------------------------------------------------------------ #
    def record_pool_snapshot(self, snapshot):
        """记录一次代理池快照到 stats:pool（新 -> 旧，上限 2000）。

        :param snapshot: {"ts","epoch","total","fetched_total","types",
                          "anonymous","regions"} 字典
        """
        try:
            data = _with_defaults(snapshot, {
                "ts": _now_str,
                "epoch": time.time,
            })
            self._write_json_list(KEY_POOL, data, CAP_POOL)
        except Exception:
            logger.warning("stats: 记录池快照失败", exc_info=True)

    def pool_snapshots(self, limit=720):
        """返回最近的池快照列表（新 -> 旧），默认 720 条，最多 2000 条。"""
        return self._read_json_list(KEY_POOL, CAP_POOL, limit)

    def latest_pool_snapshot(self):
        """返回最新一条池快照；无数据返回 None。"""
        return self._latest_json(KEY_POOL, CAP_POOL)

    # ------------------------------------------------------------------ #
    # 抓取运行记录
    # ------------------------------------------------------------------ #
    def record_fetch_run(self, run):
        """记录一次抓取运行到 stats:fetch（新 -> 旧，上限 500）。

        :param run: {"started_at","finished_at","epoch","duration_ms","fetched",
                     "saved","sources","trigger","error"} 字典
        """
        try:
            data = _with_defaults(run, {
                "started_at": _now_str,
                "finished_at": _now_str,
                "epoch": time.time,
                "duration_ms": 0,
                "fetched": 0,
                "saved": 0,
                "sources": {},
                "trigger": "schedule",
                "error": None,
            })
            self._write_json_list(KEY_FETCH, data, CAP_FETCH)
        except Exception:
            logger.warning("stats: 记录抓取运行失败", exc_info=True)

    def fetch_runs(self, limit=50):
        """返回最近的抓取运行记录（新 -> 旧），默认 50 条，最多 500 条。"""
        return self._read_json_list(KEY_FETCH, CAP_FETCH, limit)

    def latest_fetch_run(self):
        """返回最新一条抓取运行记录；无数据返回 None。"""
        return self._latest_json(KEY_FETCH, CAP_FETCH)

    # ------------------------------------------------------------------ #
    # 存活检测运行记录
    # ------------------------------------------------------------------ #
    def record_check_run(self, run):
        """记录一次存活检测运行到 stats:check（新 -> 旧，上限 500）。

        :param run: {"started_at","finished_at","epoch","duration_ms","checked",
                     "alive","removed","before","after","trigger","error"} 字典
        """
        try:
            data = _with_defaults(run, {
                "started_at": _now_str,
                "finished_at": _now_str,
                "epoch": time.time,
                "duration_ms": 0,
                "checked": 0,
                "alive": 0,
                "removed": 0,
                "before": 0,
                "after": 0,
                "trigger": "schedule",
                "error": None,
            })
            self._write_json_list(KEY_CHECK, data, CAP_CHECK)
        except Exception:
            logger.warning("stats: 记录存活检测运行失败", exc_info=True)

    def check_runs(self, limit=50):
        """返回最近的存活检测记录（新 -> 旧），默认 50 条，最多 500 条。"""
        return self._read_json_list(KEY_CHECK, CAP_CHECK, limit)

    def latest_check_run(self):
        """返回最新一条存活检测记录；无数据返回 None。"""
        return self._latest_json(KEY_CHECK, CAP_CHECK)

    # ------------------------------------------------------------------ #
    # 抓取源检测
    # ------------------------------------------------------------------ #
    def record_source_check(self, name, result):
        """记录一次单源检测结果，聚合到 source:stats 并写入 stats:source_check。

        聚合规则：
        - check_count 每次 +1；
        - ok_count 仅在 status == "ok" 时 +1；
        - consecutive_failures 仅在 status == "fail" 时 +1，ok/degraded 时清零
          （degraded 视为非失败，但不计入 ok）；
        - success_rate = ok_count / check_count * 100，保留 2 位小数；
        - last_ok 仅在 status == "ok" 时更新。

        :param name: 抓取源名称
        :param result: {"status","count","valid","duration_ms","error","samples",
                        "trigger","checked_at","epoch","label"} 字典
        :return: 聚合后的统计 dict（字段见契约 §1.2）
        """
        aggregate = {
            "name": _to_text(name),
            "label": None,
            "status": "unknown",
            "count": 0,
            "valid": 0,
            "duration_ms": 0,
            "error": "",
            "samples": [],
            "checked_at": _now_str(),
            "last_ok": "",
            "consecutive_failures": 0,
            "check_count": 0,
            "ok_count": 0,
            "success_rate": 0.0,
        }
        try:
            source_name = _to_text(name)
            payload = result if isinstance(result, dict) else {}
            status = _to_text(payload.get("status"), "unknown").lower() or "unknown"
            checked_at = _to_text(payload.get("checked_at")) or _now_str()
            epoch = _to_float(payload.get("epoch"), time.time())
            samples = payload.get("samples") or []
            if not isinstance(samples, (list, tuple)):
                samples = [samples]
            samples = [_to_text(sample) for sample in samples][:20]

            # 单源检测事件（写入 stats:source_check，cap 1000）
            event = {
                "name": source_name,
                "label": payload.get("label"),
                "status": status,
                "count": _to_int(payload.get("count")),
                "valid": _to_int(payload.get("valid")),
                "duration_ms": _to_int(payload.get("duration_ms")),
                "error": _to_text(payload.get("error")),
                "samples": samples,
                "trigger": _to_text(payload.get("trigger"), "manual"),
                "checked_at": checked_at,
                "epoch": epoch,
            }

            store = self._get_redis()
            previous = {}
            if store is not None:
                try:
                    raw_previous = store.hget_json(_key(KEY_SOURCE_STATS), source_name)
                    previous = raw_previous if isinstance(raw_previous, dict) else {}
                except Exception:
                    logger.warning("stats: 读取源统计失败 name=%s", source_name, exc_info=True)
                    previous = {}

            check_count = _to_int(previous.get("check_count")) + 1
            ok_count = _to_int(previous.get("ok_count")) + (1 if status == "ok" else 0)
            consecutive_failures = _to_int(previous.get("consecutive_failures"))
            if status == "fail":
                consecutive_failures += 1
            else:
                consecutive_failures = 0
            last_ok = _to_text(previous.get("last_ok"))
            if status == "ok":
                last_ok = checked_at
            success_rate = round(ok_count * 100.0 / check_count, 2) if check_count else 0.0

            aggregate = {
                "name": source_name,
                "label": payload.get("label") or previous.get("label") or source_name,
                "status": status,
                "count": event["count"],
                "valid": event["valid"],
                "duration_ms": event["duration_ms"],
                "error": event["error"],
                "samples": samples,
                "checked_at": checked_at,
                "last_ok": last_ok,
                "consecutive_failures": consecutive_failures,
                "check_count": check_count,
                "ok_count": ok_count,
                "success_rate": success_rate,
            }

            if store is not None:
                try:
                    store.hset_json(_key(KEY_SOURCE_STATS), source_name, aggregate)
                    store.lpush_json(_key(KEY_SOURCE_CHECK), event, cap=CAP_SOURCE_CHECK)
                except Exception:
                    logger.warning("stats: 写入源检测结果失败 name=%s", source_name, exc_info=True)
            return aggregate
        except Exception:
            logger.warning("stats: 记录源检测结果失败 name=%s", name, exc_info=True)
            return aggregate

    def source_stats(self):
        """返回全部抓取源最新统计 {name: stats}；无数据返回 {}。"""
        result = {}
        try:
            store = self._get_redis()
            if store is None:
                return result
            raw = store.hgetall_json(_key(KEY_SOURCE_STATS)) or {}
            for name, value in raw.items():
                if isinstance(value, dict):
                    result[_to_text(name)] = value
        except Exception:
            logger.warning("stats: 读取全部源统计失败", exc_info=True)
        return result

    def source_stat(self, name):
        """返回指定抓取源最新统计 dict；不存在返回 None。"""
        try:
            store = self._get_redis()
            if store is None:
                return None
            value = store.hget_json(_key(KEY_SOURCE_STATS), _to_text(name))
            return value if isinstance(value, dict) else None
        except Exception:
            logger.warning("stats: 读取源统计失败 name=%s", name, exc_info=True)
            return None

    def remove_source_stat(self, name):
        """删除指定抓取源的统计（源被删除时调用）；失败静默。"""
        try:
            store = self._get_redis()
            if store is None:
                return
            store.hdel(_key(KEY_SOURCE_STATS), _to_text(name))
        except Exception:
            logger.warning("stats: 删除源统计失败 name=%s", name, exc_info=True)

    def source_check_events(self, name=None, limit=200):
        """返回单源检测事件列表（新 -> 旧）；name 为空时返回全部源的事件。

        :param name: 抓取源名称，None 表示不过滤
        :param limit: 最多返回条数（1~1000）
        """
        try:
            limit = _clamp_int(limit, 1, CAP_SOURCE_CHECK, 200)
            store = self._get_redis()
            if store is None:
                return []
            if not name:
                items = store.lrange_json(_key(KEY_SOURCE_CHECK), 0, limit - 1)
                return items if isinstance(items, list) else []
            # 单源过滤：列表总上限 1000，全量扫描后按 name 过滤再截断
            items = store.lrange_json(_key(KEY_SOURCE_CHECK), 0, CAP_SOURCE_CHECK - 1)
            if not isinstance(items, list):
                return []
            source_name = _to_text(name)
            filtered = [item for item in items
                        if isinstance(item, dict) and _to_text(item.get("name")) == source_name]
            return filtered[:limit]
        except Exception:
            logger.warning("stats: 读取源检测历史失败 name=%s", name, exc_info=True)
            return []

    def record_source_check_run(self, run):
        """记录一次批量源检测运行汇总到 stats:source_run（新 -> 旧，上限 200）。

        :param run: {"task_id","started_at","finished_at","epoch","duration_ms",
                     "total","done","ok","degraded","fail","trigger","results"} 字典
        """
        try:
            data = _with_defaults(run, {
                "task_id": "",
                "started_at": _now_str,
                "finished_at": _now_str,
                "epoch": time.time,
                "duration_ms": 0,
                "total": 0,
                "done": 0,
                "ok": 0,
                "degraded": 0,
                "fail": 0,
                "trigger": "manual",
                "results": [],
            })
            self._write_json_list(KEY_SOURCE_RUN, data, CAP_SOURCE_RUN)
        except Exception:
            logger.warning("stats: 记录批量源检测运行失败", exc_info=True)

    def source_check_runs(self, limit=20):
        """返回最近的批量源检测运行汇总（新 -> 旧），默认 20 条，最多 200 条。"""
        return self._read_json_list(KEY_SOURCE_RUN, CAP_SOURCE_RUN, limit)

    def latest_source_check_run(self):
        """返回最新一次批量源检测运行汇总；无数据返回 None。"""
        return self._latest_json(KEY_SOURCE_RUN, CAP_SOURCE_RUN)

    # ------------------------------------------------------------------ #
    # API 统计
    # ------------------------------------------------------------------ #
    def incr_api(self, path, status=200, latency_ms=0):
        """记录一次 API 请求（进程内缓冲，满 20 条或距上次刷写 > 10 秒批量写 Redis）。

        线程安全；Redis 不可用时仅缓冲/丢弃，永不抛出异常。

        :param path: 请求路径（如 "/get/"），同时作为 stats:api_total 的计数 field
        :param status: HTTP 状态码，>= 400 记为错误
        :param latency_ms: 响应耗时（毫秒，预留给后续扩展，当前不参与统计）
        """
        try:
            path = _normalize_api_path(path)
            is_error = _to_int(status, 200) >= 400
            minute = time.strftime(_MINUTE_FORMAT)
            now = time.time()
            pending = None
            with self._api_lock:
                buf = self._api_buf
                buf["total"] += 1
                buf["paths"][path] = buf["paths"].get(path, 0) + 1
                if is_error:
                    buf["errors"] += 1
                slot = buf["minutes"].setdefault(minute, [0, 0])
                slot[0] += 1
                if is_error:
                    slot[1] += 1
                # 缓冲超过上限（Redis 长期不可用）：丢弃，防止内存膨胀
                if buf["total"] > API_BUFFER_MAX:
                    logger.warning("stats: API 统计缓冲超过上限 %s，丢弃缓冲", API_BUFFER_MAX)
                    self._api_buf = self._empty_api_buffer()
                elif now >= self._api_backoff_until and (
                        buf["total"] >= API_FLUSH_COUNT or
                        now - self._api_last_flush >= API_FLUSH_INTERVAL):
                    pending = self._swap_api_buffer_locked()
            if pending is not None:
                self._write_api_buffer(pending)
        except Exception:
            logger.debug("stats: 记录 API 请求失败", exc_info=True)

    def flush_api(self):
        """把进程内缓冲的 API 计数立即批量写入 Redis；失败静默。"""
        try:
            pending = None
            with self._api_lock:
                if self._api_buf["total"] > 0:
                    pending = self._swap_api_buffer_locked()
            if pending is not None:
                self._write_api_buffer(pending)
        except Exception:
            logger.warning("stats: 刷新 API 统计失败", exc_info=True)

    def _swap_api_buffer_locked(self):
        """取走当前缓冲并重置（调用方必须持有 _api_lock）。"""
        pending = self._api_buf
        self._api_buf = self._empty_api_buffer()
        self._api_last_flush = time.time()
        return pending

    def _merge_api_buffer(self, pending):
        """刷写失败时把缓冲合并回进程内缓冲（受 API_BUFFER_MAX 限制）。"""
        try:
            with self._api_lock:
                buf = self._api_buf
                if buf["total"] + pending.get("total", 0) > API_BUFFER_MAX:
                    logger.warning("stats: API 统计缓冲超过上限，丢弃 %s 条", pending.get("total", 0))
                    return
                buf["total"] += pending.get("total", 0)
                buf["errors"] += pending.get("errors", 0)
                for path, count in pending.get("paths", {}).items():
                    buf["paths"][path] = buf["paths"].get(path, 0) + count
                for minute, counts in pending.get("minutes", {}).items():
                    slot = buf["minutes"].setdefault(minute, [0, 0])
                    slot[0] += counts[0]
                    slot[1] += counts[1]
        except Exception:  # pragma: no cover
            logger.warning("stats: 合并 API 统计缓冲失败", exc_info=True)

    @staticmethod
    def _hincrby_many(store, pairs):
        """批量 HINCRBY：优先用 pipeline，客户端不支持时逐条执行。"""
        if not pairs:
            return
        client = store.client
        pipeline = getattr(client, "pipeline", None)
        if callable(pipeline):
            pipe = pipeline()
            for key, field, amount in pairs:
                pipe.hincrby(key, field, amount)
            pipe.execute()
            return
        for key, field, amount in pairs:
            store.hincrby(key, field, amount)

    @staticmethod
    def _hmget_ints(store, key, fields):
        """批量读取 hash 的整数值；客户端不支持 hmget 时逐条 hget。"""
        if not fields:
            return {}
        try:
            client = store.client
            hmget = getattr(client, "hmget", None)
            if callable(hmget):
                values = hmget(key, list(fields))
                return {field: _to_int(value) for field, value in zip(fields, values)}
            return {field: _to_int(store.hget(key, field)) for field in fields}
        except Exception:
            logger.warning("stats: 批量读取 hash 失败 key=%s", key, exc_info=True)
            return {}

    def _write_api_buffer(self, pending):
        """把一批 API 计数批量写入 Redis；失败时回填缓冲并进入退避。"""
        if not pending or pending.get("total", 0) <= 0:
            return
        try:
            store = self._get_redis()
            if store is None:
                # Redis 不可用：直接丢弃并退避，避免每条请求都重试阻塞
                self._api_backoff_until = time.time() + API_FLUSH_BACKOFF
                return
            key_total = _key(KEY_API_TOTAL)
            key_min = _key(KEY_API_MIN)
            pairs = [(key_total, "total", pending["total"])]
            if pending["errors"]:
                pairs.append((key_total, "errors", pending["errors"]))
            for path, count in pending["paths"].items():
                if count:
                    pairs.append((key_total, path, count))
            for minute, counts in pending["minutes"].items():
                if counts[0]:
                    pairs.append((key_min, minute, counts[0]))
                if counts[1]:
                    pairs.append((key_min, "e_" + minute, counts[1]))
            self._hincrby_many(store, pairs)
            self._api_backoff_until = 0.0
        except Exception:
            logger.warning("stats: 批量写入 API 统计失败，已回填缓冲", exc_info=True)
            self._api_backoff_until = time.time() + API_FLUSH_BACKOFF
            self._merge_api_buffer(pending)

    def api_totals(self):
        """返回 API 汇总统计。

        :return: {"requests_total","errors_total","requests_1h","errors_1h",
                  "by_path": {path: int}, "top_endpoints": [{"path","count"}]}
        """
        result = {
            "requests_total": 0,
            "errors_total": 0,
            "requests_1h": 0,
            "errors_1h": 0,
            "by_path": {},
            "top_endpoints": [],
        }
        try:
            store = self._get_redis()
            if store is None:
                return result
            raw = store.hgetall(_key(KEY_API_TOTAL)) or {}
            raw = {_to_text(field): value for field, value in raw.items()}
            by_path = {}
            for field, value in raw.items():
                if field in ("total", "errors"):
                    continue
                count = _to_int(value)
                if count <= 0:
                    continue
                path = _display_api_path(field)
                by_path[path] = by_path.get(path, 0) + count
            result["by_path"] = by_path
            if "total" in raw:
                result["requests_total"] = _to_int(raw.get("total"))
            else:
                result["requests_total"] = sum(by_path.values())
            result["errors_total"] = _to_int(raw.get("errors"))

            minutes = _recent_minute_keys(60)
            values = self._hmget_ints(store, _key(KEY_API_MIN), _minute_fields(minutes))
            result["requests_1h"] = sum(values.get(minute, 0) for minute in minutes)
            result["errors_1h"] = sum(values.get("e_" + minute, 0) for minute in minutes)
            ordered = sorted(by_path.items(), key=lambda item: (-item[1], item[0]))
            result["top_endpoints"] = [{"path": path, "count": count}
                                       for path, count in ordered[:API_TOP_ENDPOINTS]]
        except Exception:
            logger.warning("stats: 读取 API 汇总统计失败", exc_info=True)
        return result

    def api_series(self, minutes=60):
        """返回最近 N 分钟的连续 API 请求/错误序列（缺失分钟补 0）。

        :param minutes: 分钟数（1~1440），默认 60
        :return: {"timestamps":[epoch_ms...], "labels":["HH:MM"...],
                  "requests":[...], "errors":[...]}
        """
        minutes = _clamp_int(minutes, 1, API_SERIES_MAX_MINUTES, 60)
        base = datetime.now().replace(second=0, microsecond=0)
        slots = [base - timedelta(minutes=offset) for offset in range(minutes - 1, -1, -1)]
        keys = [slot.strftime(_MINUTE_FORMAT) for slot in slots]
        values = {}
        try:
            store = self._get_redis()
            if store is not None:
                values = self._hmget_ints(store, _key(KEY_API_MIN), _minute_fields(keys))
        except Exception:
            logger.warning("stats: 读取 API 分钟统计失败", exc_info=True)
        return {
            "timestamps": [int(slot.timestamp() * 1000) for slot in slots],
            "labels": [slot.strftime("%H:%M") for slot in slots],
            "requests": [_to_int(values.get(key)) for key in keys],
            "errors": [_to_int(values.get("e_" + key)) for key in keys],
        }

    # ------------------------------------------------------------------ #
    # 心跳
    # ------------------------------------------------------------------ #
    def hb_set(self, kind, info=None):
        """写入进程心跳到 hash heartbeat。

        :param kind: "server" 或 "scheduler"
        :param info: 附加信息 dict（如 pid/jobs/workers）
        """
        try:
            kind = _to_text(kind).strip()
            if not kind:
                return
            store = self._get_redis()
            if store is None:
                return
            payload = {
                "ts": time.time(),
                "info": info if isinstance(info, dict) else {},
            }
            store.hset_json(_key(KEY_HEARTBEAT), kind, payload)
        except Exception:
            logger.warning("stats: 写入心跳失败 kind=%s", kind, exc_info=True)

    def hb_get(self, kind=None):
        """读取进程心跳。

        :param kind: 指定时返回 {"ts","age","info"}；不指定返回 {kind: {...}}
        :return: dict 或 None（指定 kind 且无心跳）
        """
        try:
            store = self._get_redis()
            if store is None:
                return None if kind else {}
            if kind:
                raw = store.hget_json(_key(KEY_HEARTBEAT), _to_text(kind))
                return _format_heartbeat(raw)
            raw_all = store.hgetall_json(_key(KEY_HEARTBEAT)) or {}
            result = {}
            for name, raw in raw_all.items():
                item = _format_heartbeat(raw)
                if item is not None:
                    result[_to_text(name)] = item
            return result
        except Exception:
            logger.warning("stats: 读取心跳失败 kind=%s", kind, exc_info=True)
            return None if kind else {}

    def hb_age(self, kind):
        """返回指定进程心跳距今秒数；无心跳/不可用返回 None。"""
        try:
            item = self.hb_get(kind)
            if not isinstance(item, dict):
                return None
            age = _to_float(item.get("age"))
            return age
        except Exception:
            logger.warning("stats: 读取心跳时间失败 kind=%s", kind, exc_info=True)
            return None

    # ------------------------------------------------------------------ #
    # 系统 / 进程 / Redis 信息
    # ------------------------------------------------------------------ #
    def _cpu_percent(self):
        """计算系统 CPU 使用率（两次 /proc/stat 采样差值，2 秒缓存）。"""
        now = time.time()
        with self._cpu_lock:
            if now - self._cpu_value_at < CPU_CACHE_SECONDS:
                return self._cpu_value
            sample = _read_cpu_sample()
            if sample is None:
                return self._cpu_value
            total, idle = sample
            percent = self._cpu_value
            if self._cpu_sample is not None:
                delta_total = total - self._cpu_sample[0]
                delta_idle = idle - self._cpu_sample[1]
                if delta_total > 0:
                    percent = (1.0 - float(delta_idle) / delta_total) * 100.0
            elif total > 0:
                # 首次调用没有上一次采样，用开机至今的均值兜底
                percent = (1.0 - float(idle) / total) * 100.0
            self._cpu_sample = (total, idle)
            self._cpu_value = max(0.0, min(100.0, percent))
            self._cpu_value_at = now
            return self._cpu_value

    def _process_cpu_percent(self):
        """计算当前进程 CPU 使用率（两次 /proc/self/stat 采样差值，可返回 0）。"""
        now = time.time()
        cpu_seconds = _read_process_cpu_seconds()
        if cpu_seconds is None:
            return self._proc_cpu_value
        with self._proc_lock:
            if self._proc_sample is not None and now > self._proc_sample[1]:
                delta_cpu = cpu_seconds - self._proc_sample[0]
                delta_time = now - self._proc_sample[1]
                if delta_cpu >= 0 and delta_time > 0:
                    self._proc_cpu_value = max(0.0, min(100.0, delta_cpu / delta_time * 100.0))
            self._proc_sample = (cpu_seconds, now)
            return self._proc_cpu_value

    def system_info(self):
        """返回系统信息（Linux 读 /proc；Windows/失败时给默认值，0 允许）。

        :return: {"cpu_percent","cpu_count","load_avg","uptime_seconds",
                  "memory":{"total","used","percent"},
                  "disk":{"total","used","percent"}}
        """
        result = {
            "cpu_percent": 0.0,
            "cpu_count": _read_cpu_count(),
            "load_avg": [0.0, 0.0, 0.0],
            "uptime_seconds": 0,
            "memory": {"total": 0, "used": 0, "percent": 0.0},
            "disk": {"total": 0, "used": 0, "percent": 0.0},
        }
        try:
            result["cpu_percent"] = round(self._cpu_percent(), 2)
        except Exception:
            logger.debug("stats: 采集 CPU 使用率失败", exc_info=True)
        try:
            result["load_avg"] = _read_load_avg()
        except Exception:
            logger.debug("stats: 采集负载失败", exc_info=True)
        try:
            result["memory"] = _read_memory_info()
        except Exception:
            logger.debug("stats: 采集内存信息失败", exc_info=True)
        try:
            result["disk"] = _read_disk_info()
        except Exception:
            logger.debug("stats: 采集磁盘信息失败", exc_info=True)
        try:
            result["uptime_seconds"] = _read_uptime_seconds()
        except Exception:
            logger.debug("stats: 采集系统运行时长失败", exc_info=True)
        return result

    def process_info(self):
        """返回当前进程信息。

        :return: {"pid","rss_mb","cpu_percent","threads","started_at"}
        """
        result = {
            "pid": os.getpid(),
            "rss_mb": 0.0,
            "cpu_percent": 0.0,
            "threads": threading.active_count(),
            "started_at": _fmt_ts(self._started_at),
        }
        try:
            rss_bytes = _read_rss_bytes()
            if rss_bytes > 0:
                result["rss_mb"] = round(rss_bytes / 1024.0 / 1024.0, 2)
        except Exception:
            logger.debug("stats: 采集进程内存失败", exc_info=True)
        try:
            result["cpu_percent"] = round(self._process_cpu_percent(), 2)
        except Exception:
            logger.debug("stats: 采集进程 CPU 失败", exc_info=True)
        try:
            threads = _read_thread_count()
            if threads:
                result["threads"] = threads
        except Exception:
            logger.debug("stats: 采集进程线程数失败", exc_info=True)
        return result

    def redis_info(self):
        """返回 Redis 运行信息（ping 延迟 / 内存 / 客户端 / 命中率 / dbsize）。

        :return: {"ok","latency_ms","used_memory_human","used_memory",
                  "connected_clients","dbsize","hit_rate",
                  "total_commands_processed","uptime_seconds"}
        """
        result = {
            "ok": False,
            "latency_ms": 0.0,
            "used_memory_human": "",
            "used_memory": 0,
            "connected_clients": 0,
            "dbsize": 0,
            "hit_rate": 0.0,
            "total_commands_processed": 0,
            "uptime_seconds": 0,
        }
        try:
            store = self._get_store()
            if store is None:
                return result
            try:
                if not getattr(store, "available", False):
                    return result
            except Exception:
                return result
            started = time.time()
            try:
                ok = bool(store.ping())
            except Exception:
                logger.warning("stats: Redis ping 失败", exc_info=True)
                ok = False
            result["latency_ms"] = round((time.time() - started) * 1000.0, 2)
            result["ok"] = ok
            if not ok:
                return result
            try:
                info = store.info() or {}
            except Exception:
                logger.warning("stats: 读取 Redis INFO 失败", exc_info=True)
                info = {}
            if isinstance(info, dict):
                info = {_to_text(field): value for field, value in info.items()}
                result["used_memory"] = _to_int(info.get("used_memory"))
                result["used_memory_human"] = _to_text(info.get("used_memory_human"))
                result["connected_clients"] = _to_int(info.get("connected_clients"))
                result["total_commands_processed"] = _to_int(info.get("total_commands_processed"))
                result["uptime_seconds"] = _to_int(info.get("uptime_in_seconds"))
                hits = _to_int(info.get("keyspace_hits"))
                misses = _to_int(info.get("keyspace_misses"))
                if hits + misses > 0:
                    result["hit_rate"] = round(hits * 100.0 / (hits + misses), 2)
            try:
                result["dbsize"] = _to_int(store.dbsize())
            except Exception:
                logger.warning("stats: 读取 Redis dbsize 失败", exc_info=True)
        except Exception:
            logger.warning("stats: 获取 Redis 信息失败", exc_info=True)
        return result

    def health(self):
        """返回组件健康状态汇总。

        :return: {"redis":{"ok","latency_ms"},
                  "scheduler":{"online","heartbeat_age"},
                  "server":{"online","heartbeat_age"},
                  "status": "ok|degraded"}
        """
        result = {
            "redis": {"ok": False, "latency_ms": 0.0},
            "scheduler": {"online": False, "heartbeat_age": None},
            "server": {"online": False, "heartbeat_age": None},
            "status": "degraded",
        }
        try:
            redis_detail = self.redis_info()
            result["redis"] = {
                "ok": bool(redis_detail.get("ok")),
                "latency_ms": redis_detail.get("latency_ms", 0.0),
            }
            for kind in ("scheduler", "server"):
                age = self.hb_age(kind)
                online = age is not None and age <= HEARTBEAT_TIMEOUT
                result[kind] = {"online": online, "heartbeat_age": age}
            if result["redis"]["ok"] and result["scheduler"]["online"] and result["server"]["online"]:
                result["status"] = "ok"
        except Exception:
            logger.warning("stats: 汇总健康状态失败", exc_info=True)
        return result

    # ------------------------------------------------------------------ #
    # 维护
    # ------------------------------------------------------------------ #
    def trim(self, retention_days=7):
        """清理 stats:api_min 中超过 retention_days 天的分钟字段。

        其余统计列表已按各自 cap 自动裁剪，无需额外处理。

        :param retention_days: 保留天数（1~3650），默认 7
        """
        try:
            days = _clamp_int(retention_days, 1, 3650, 7)
            # 先把进程内缓冲写入，避免清理后仍有旧计数待写
            self.flush_api()
            store = self._get_redis()
            if store is None:
                return
            key = _key(KEY_API_MIN)
            cutoff_key = (datetime.now() - timedelta(days=days)).strftime(_MINUTE_FORMAT)
            raw = store.hgetall(key) or {}
            stale_fields = []
            for field in raw:
                name = _to_text(field)
                minute = name[2:] if name.startswith("e_") else name
                if len(minute) == 12 and minute.isdigit() and minute < cutoff_key:
                    stale_fields.append(name)
            for start in range(0, len(stale_fields), TRIM_BATCH_SIZE):
                batch = stale_fields[start:start + TRIM_BATCH_SIZE]
                if batch:
                    store.hdel(key, *batch)
            if stale_fields:
                logger.info("stats: 清理 API 分钟统计字段 %s 个", len(stale_fields))
        except Exception:
            logger.warning("stats: 清理统计字段失败", exc_info=True)
