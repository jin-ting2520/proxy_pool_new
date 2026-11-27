# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     kvStore
   Author :        jingting
   date：          2026/11/27
   Description :   Redis 键值存储薄封装（配置/统计/抓取源/控制通道共用）

   设计约束：
   1. 本模块不导入 ConfigHandler / LogHandler，避免循环依赖（ConfigHandler 依赖本模块）。
   2. 连接参数来自环境变量 DB_CONN 或 setting.DB_CONN 的原始值，不经过 ConfigHandler。
   3. 所有方法都不抛出网络异常以外的错误；调用方负责兜底（运行时配置属于可降级能力）。
   4. 仅支持 Redis（项目同时支持 SSDB，但运行时配置/统计/图表依赖 Redis，SSDB 场景自动降级）。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

import json
import logging
import os
import threading
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

# 运行时数据统一前缀（与业务代理 hash "use_proxy" 区分）
PREFIX = "proxy_pool:"


def _load_db_conn():
    try:
        import setting
        return os.getenv("DB_CONN", getattr(setting, "DB_CONN", ""))
    except Exception:  # pragma: no cover - setting 缺失时兜底
        return os.getenv("DB_CONN", "")


def _parse_redis_uri(uri):
    """把 redis://:pwd@host:port/db 解析成 redis.Redis 参数。"""
    parsed = urlparse(uri)
    if parsed.scheme not in ("redis", "rediss"):
        return None
    kwargs = {
        "host": parsed.hostname or "127.0.0.1",
        "port": parsed.port or 6379,
        "db": int(parsed.path[1:]) if parsed.path and parsed.path[1:].isdigit() else 0,
        "decode_responses": True,
    }
    if parsed.password:
        kwargs["password"] = unquote(parsed.password)
    if parsed.username:
        kwargs["username"] = unquote(parsed.username)
    if parsed.scheme == "rediss":
        kwargs["ssl"] = True
    return kwargs


class KvStore(object):
    """Redis 薄封装，所有 JSON 编解码集中在这里，方便统一异常处理。"""

    def __init__(self, db_conn=None):
        self.db_conn = db_conn or _load_db_conn()
        self._client = None
        self._lock = threading.Lock()
        self._kwargs = _parse_redis_uri(self.db_conn or "")

    # ------------------------------------------------------------------ #
    # 连接
    # ------------------------------------------------------------------ #
    @property
    def available(self):
        """当前 DB_CONN 是否为 Redis 且 redis-py 可用。"""
        if not self._kwargs:
            return False
        try:
            import redis  # noqa: F401
            return True
        except ImportError:
            return False

    @property
    def client(self):
        if not self.available:
            raise RuntimeError("当前 DB_CONN 不是 Redis 连接，运行时功能不可用")
        if self._client is None:
            with self._lock:
                if self._client is None:
                    from redis import Redis
                    from redis.connection import ConnectionPool
                    kwargs = dict(self._kwargs)
                    kwargs.setdefault("socket_timeout", 5)
                    kwargs.setdefault("socket_connect_timeout", 3)
                    kwargs.setdefault("health_check_interval", 30)
                    kwargs.setdefault("retry_on_timeout", True)
                    self._client = Redis(connection_pool=ConnectionPool(**kwargs))
        return self._client

    def ping(self):
        try:
            return bool(self.client.ping())
        except Exception:
            return False

    def close(self):
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None

    # ------------------------------------------------------------------ #
    # 字符串
    # ------------------------------------------------------------------ #
    def get(self, key):
        return self.client.get(key)

    def set(self, key, value, ex=None):
        return self.client.set(key, value, ex=ex)

    def delete(self, *keys):
        return self.client.delete(*keys)

    def exists(self, key):
        return bool(self.client.exists(key))

    def incr(self, key, amount=1):
        return self.client.incrby(key, amount)

    def expire(self, key, seconds):
        return self.client.expire(key, seconds)

    def ttl(self, key):
        return self.client.ttl(key)

    def scan_iter(self, match=None, count=1000):
        return self.client.scan_iter(match=match, count=count)

    # ------------------------------------------------------------------ #
    # JSON 语法糖
    # ------------------------------------------------------------------ #
    def get_json(self, key, default=None):
        raw = self.get(key)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("kvStore: 无法解析 JSON key=%s", key)
            return default

    def set_json(self, key, value, ex=None):
        return self.set(key, json.dumps(value, ensure_ascii=False, default=str), ex=ex)

    def hget_json(self, name, field, default=None):
        raw = self.client.hget(name, field)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("kvStore: 无法解析 JSON hash=%s field=%s", name, field)
            return default

    def hset_json(self, name, field, value):
        return self.client.hset(name, field, json.dumps(value, ensure_ascii=False, default=str))

    def hmget_json(self, name, fields):
        values = self.client.hmget(name, fields)
        result = {}
        for field, raw in zip(fields, values):
            if raw is None:
                continue
            try:
                result[field] = json.loads(raw)
            except (TypeError, ValueError):
                continue
        return result

    def hgetall_json(self, name):
        raw = self.client.hgetall(name)
        result = {}
        for field, value in raw.items():
            try:
                result[field] = json.loads(value)
            except (TypeError, ValueError):
                result[field] = value
        return result

    # ------------------------------------------------------------------ #
    # 哈希
    # ------------------------------------------------------------------ #
    def hset(self, name, key=None, value=None, mapping=None):
        return self.client.hset(name, key=key, value=value, mapping=mapping)

    def hget(self, name, field):
        return self.client.hget(name, field)

    def hdel(self, name, *fields):
        return self.client.hdel(name, *fields)

    def hkeys(self, name):
        return self.client.hkeys(name)

    def hvals(self, name):
        return self.client.hvals(name)

    def hlen(self, name):
        return self.client.hlen(name)

    def exists_hash(self, name):
        return bool(self.client.exists(name))

    def hincrby(self, name, field, amount=1):
        return self.client.hincrby(name, field, amount)

    def hgetall(self, name):
        return self.client.hgetall(name)

    # ------------------------------------------------------------------ #
    # 列表（趋势/历史）
    # ------------------------------------------------------------------ #
    def lpush_json(self, key, value, cap=None):
        pipe = self.client.pipeline()
        pipe.lpush(key, json.dumps(value, ensure_ascii=False, default=str))
        if cap:
            pipe.ltrim(key, 0, int(cap) - 1)
        return pipe.execute()

    def lrange_json(self, key, start=0, end=-1):
        raw = self.client.lrange(key, start, end)
        items = []
        for item in raw:
            try:
                items.append(json.loads(item))
            except (TypeError, ValueError):
                continue
        return items

    def llen(self, key):
        return self.client.llen(key)

    def ltrim(self, key, start, end):
        return self.client.ltrim(key, start, end)

    def lpop(self, key):
        return self.client.lpop(key)

    def rpush(self, key, *values):
        return self.client.rpush(key, *values)

    def brpop(self, key, timeout=1):
        return self.client.brpop(key, timeout=timeout)

    # ------------------------------------------------------------------ #
    # 有序集合 / 集合
    # ------------------------------------------------------------------ #
    def sadd(self, name, *values):
        return self.client.sadd(name, *values)

    def smembers(self, name):
        return self.client.smembers(name)

    def srem(self, name, *values):
        return self.client.srem(name, *values)

    def scard(self, name):
        return self.client.scard(name)

    def zadd(self, name, mapping):
        return self.client.zadd(name, mapping)

    def zrange(self, name, start, end, withscores=False):
        return self.client.zrange(name, start, end, withscores=withscores)

    # ------------------------------------------------------------------ #
    # 锁
    # ------------------------------------------------------------------ #
    def acquire_lock(self, name, ttl=300, token=None):
        token = token or str(os.getpid())
        ok = self.client.set(name, token, nx=True, ex=int(ttl))
        return token if ok else None

    def release_lock(self, name, token):
        script = ("if redis.call('get', KEYS[1]) == ARGV[1] then "
                  "return redis.call('del', KEYS[1]) else return 0 end")
        try:
            return bool(self.client.eval(script, 1, name, token))
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # 运维信息
    # ------------------------------------------------------------------ #
    def dbsize(self):
        return self.client.dbsize()

    def info(self, section=None):
        return self.client.info(section) if section else self.client.info()

    def config_get(self, pattern="*"):
        try:
            return self.client.config_get(pattern)
        except Exception:
            return {}

    def memory_usage(self):
        try:
            used = self.client.info("memory").get("used_memory", 0)
            return int(used)
        except Exception:
            return 0


# ---------------------------------------------------------------------- #
# 进程内单例（一个连接串一个实例）
# ---------------------------------------------------------------------- #
_stores = {}
_stores_lock = threading.Lock()


def get_store(db_conn=None):
    """按连接串缓存 KvStore 实例，便于大量调用方共享连接池。"""
    conn = db_conn or _load_db_conn()
    with _stores_lock:
        store = _stores.get(conn)
        if store is None:
            store = KvStore(conn)
            _stores[conn] = store
        return store


def reset_store(db_conn=None):
    """测试/重建连接时使用。"""
    conn = db_conn or _load_db_conn()
    with _stores_lock:
        store = _stores.pop(conn, None)
    if store:
        store.close()
