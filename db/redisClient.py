# -*- coding: utf-8 -*-
"""
-----------------------------------------------------
   File Name：     redisClient.py
   Description :   封装Redis相关操作
   Author :        jingting
   date：          2026/11/27
------------------------------------------------------
   Change Activity:
                   2019/08/09: 封装Redis相关操作
                   2020/06/23: 优化pop方法, 改用hscan命令
                   2021/05/26: 区别http/https代理
                   2026/11/27: 增加池版本号 + 进程内只读缓存，消除 get/getAll/getCount 的 HVALS 读放大
------------------------------------------------------
"""
__author__ = 'jingting'

from redis.exceptions import TimeoutError, ConnectionError, ResponseError
from redis.connection import BlockingConnectionPool
from handler.logHandler import LogHandler
from random import choice
from redis import Redis
import json
import logging
import threading
import time

logger = logging.getLogger(__name__)

# 池数据版本号：所有写操作成功后 INCR 该 key，其它进程通过版本变化感知池数据更新
POOL_VERSION_KEY = "proxy_pool:pool:version"
# 进程内缓存兜底 TTL（秒）：即使版本号异常（如 Redis 被清空/漏递增），最多读到 5 秒前的数据
POOL_CACHE_TTL = 5.0


class _PoolCache(object):
    """进程内池数据缓存快照（items 为只读元组，避免上层修改污染缓存）"""

    __slots__ = ("version", "table", "ts", "items")

    def __init__(self, version, table, ts, items):
        self.version = version
        self.table = table
        self.ts = ts
        self.items = items


class RedisClient(object):
    """
    Redis client

    Redis中代理存放的结构为hash：
    key为ip:port, value为代理属性的字典;

    """

    def __init__(self, **kwargs):
        """
        init
        :param host: host
        :param port: port
        :param password: password
        :param db: db
        :return:
        """
        self.name = ""
        kwargs.pop("username")
        self.__conn = Redis(connection_pool=BlockingConnectionPool(decode_responses=True,
                                                                   timeout=5,
                                                                   socket_timeout=5,
                                                                   **kwargs))
        # 进程内只读缓存（多线程安全：快照整体替换 + 锁保护）
        self.__cache = None
        self.__cache_lock = threading.Lock()
        self.__load_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # 池版本号与进程内缓存
    # ------------------------------------------------------------------ #
    def __getVersion(self):
        """读取池数据版本号；key 不存在（首次使用）时视为 0。"""
        version = self.__conn.get(POOL_VERSION_KEY)
        if version is None:
            return 0
        try:
            return int(version)
        except (TypeError, ValueError):
            return 0

    def __invalidateCache(self):
        """失效进程内缓存（线程安全）。"""
        with self.__cache_lock:
            self.__cache = None

    def __bumpVersion(self):
        """
        写操作成功后更新池版本号并失效进程内缓存，保证跨进程一致。

        版本号取「当前秒级时间戳」而不是 INCR：存活检测/抓取期间写操作非常频繁，
        每次 INCR 会让其它进程的缓存持续失效、退化为全量读取；按秒更新后其它进程
        最多 1 秒内感知到变化（缓存本身还有 5 秒 TTL 兜底），从而在数据一致性与
        读性能之间取得平衡。
        """
        self.__invalidateCache()
        try:
            self.__conn.set(POOL_VERSION_KEY, int(time.time()))
        except Exception as e:
            # 版本号更新失败不影响本次写入：其它进程最多等缓存 TTL 过期后看到新数据
            logger.warning("更新代理池版本号失败: %s", e)

    def __loadAll(self):
        """从 Redis 全量读取并解析（HVALS + json.loads），返回只读元组。"""
        items = self.__conn.hvals(self.name)
        return tuple(json.loads(item) for item in items)

    def __getCachedAll(self):
        """
        获取池数据（优先命中进程内缓存）。

        只读取一次 O(1) 的版本号：版本未变且未超 TTL 时直接复用上次解析结果，
        避免每次 get/getAll/getCount 都执行 HVALS + 全量 json.loads。
        """
        version = self.__getVersion()
        now = time.time()
        cache = self.__cache
        if cache is not None and cache.version == version and cache.table == self.name \
                and (now - cache.ts) < POOL_CACHE_TTL:
            return cache.items
        # 未命中：串行化加载，避免并发请求同时触发 HVALS（惊群）
        with self.__load_lock:
            version = self.__getVersion()
            now = time.time()
            cache = self.__cache
            if cache is not None and cache.version == version and cache.table == self.name \
                    and (now - cache.ts) < POOL_CACHE_TTL:
                return cache.items
            items = self.__loadAll()
            with self.__cache_lock:
                self.__cache = _PoolCache(version, self.name, now, items)
            return items

    @staticmethod
    def __filter(items, proxy_type, region, anonymous):
        """按代理类型/地区/匿名级别过滤；proxy_type 支持字符串或列表（多选）。"""
        parsed = items
        if proxy_type:
            if isinstance(proxy_type, (list, tuple, set)):
                wanted = [str(item) for item in proxy_type if item]
                parsed = [p for p in parsed
                          if any(t in (p.get("proxy_type") or []) for t in wanted)]
            else:
                parsed = [p for p in parsed if proxy_type in (p.get("proxy_type") or [])]
        if region:
            parsed = [p for p in parsed if region in p.get("region", "")]
        if anonymous != -1:
            parsed = [p for p in parsed if p.get("anonymous") == anonymous]
        return parsed

    @staticmethod
    def __copyItem(item):
        """返回缓存条目的浅拷贝（proxy_type 为 list 时一并复制），避免上层修改污染缓存。"""
        copied = dict(item)
        proxy_types = copied.get("proxy_type")
        if isinstance(proxy_types, list):
            copied["proxy_type"] = list(proxy_types)
        return copied

    def get(self, proxy_type, region, anonymous):
        """
        返回一个代理（dict），无匹配时返回 None。
        走进程内缓存，避免每次请求都 HVALS + 全量 json.loads。
        :return:
        """
        items = self.__getCachedAll()
        parsed = self.__filter(items, proxy_type, region, anonymous)
        # 随机返回一个，如果列表空则返回 None
        return self.__copyItem(choice(parsed)) if parsed else None

    def put(self, proxy_obj):
        """
        将代理放入hash, 使用changeTable指定hash name
        :param proxy_obj: Proxy obj
        :return:
        """
        data = self.__conn.hset(self.name, proxy_obj.proxy, proxy_obj.to_json)
        self.__bumpVersion()
        return data

    def pop(self, proxy_type, region, anonymous):
        """
        弹出一个代理，返回一个 dict（或 None）。
        支持上游返回 JSON 字符串或已经解析好的 dict；删除后递增版本并失效缓存。
        """
        raw = self.get(proxy_type, region, anonymous)
        if not raw:
            return None
        # 准备一个变量用于存最终的 proxy dict
        proxy_data = None
        # 情况 A：上游返回的是 JSON 文本
        if isinstance(raw, (str, bytes, bytearray)):
            try:
                proxy_data = json.loads(raw)
            except json.JSONDecodeError:
                # 解析失败，就当没拿到
                return None
        # 情况 B：上游已经给了一个 dict
        elif isinstance(raw, dict):
            proxy_data = raw
        else:
            # 其它类型不支持，直接放弃
            return None
        # 到这里，proxy_data 肯定是一个 dict
        proxy_addr = proxy_data.get("proxy", "")
        if proxy_addr:
            # 从 Redis hash 里把这个 proxy key 删除
            self.__conn.hdel(self.name, proxy_addr)
        # 无论删除是否命中，都递增版本并失效缓存，避免 pop 后仍从缓存读到已弹出的代理
        self.__bumpVersion()
        return proxy_data

    def delete(self, proxy_str):
        """
        移除指定代理, 使用changeTable指定hash name
        :param proxy_str: proxy str
        :return:
        """
        data = self.__conn.hdel(self.name, proxy_str)
        self.__bumpVersion()
        return data

    def exists(self, proxy_str):
        """
        判断指定代理是否存在, 使用changeTable指定hash name
        :param proxy_str: proxy str
        :return:
        """
        return self.__conn.hexists(self.name, proxy_str)

    def update(self, proxy_obj):
        """
        更新 proxy 属性
        :param proxy_obj:
        :return:
        """
        data = self.__conn.hset(self.name, proxy_obj.proxy, proxy_obj.to_json)
        self.__bumpVersion()
        return data

    def getAll(self, proxy_type, region, anonymous):
        """
        字典形式返回所有代理, 使用changeTable指定hash name
        走进程内缓存；返回浅拷贝列表，避免上层修改污染缓存。
        :return:
        """
        items = self.__getCachedAll()
        return [self.__copyItem(item) for item in self.__filter(items, proxy_type, region, anonymous)]

    def clear(self):
        """
        清空所有代理, 使用changeTable指定hash name
        :return:
        """
        data = self.__conn.delete(self.name)
        self.__bumpVersion()
        return data

    def getCount(self):
        """
        返回代理数量
        :return:
        """
        return {'total': len(self.__getCachedAll())}

    def changeTable(self, name):
        """
        切换操作对象
        :param name:
        :return:
        """
        if self.name == name:
            return
        self.name = name
        self.__invalidateCache()
        # 表切换后数据空间变化，递增版本号让其它进程的缓存也失效
        self.__bumpVersion()

    def test(self):
        log = LogHandler('redis_client')
        try:
            # 清空本地缓存，确保 test() 真实访问 Redis（不被 5 秒缓存掩盖故障）
            self.__invalidateCache()
            self.getCount()
        except TimeoutError as e:
            log.error('redis connection time out: %s' % str(e), exc_info=True)
            return e
        except ConnectionError as e:
            log.error('redis connection error: %s' % str(e), exc_info=True)
            return e
        except ResponseError as e:
            log.error('redis connection error: %s' % str(e), exc_info=True)
            return e

    def putTotalProxyCount(self, proxyCount: dict):
        data = self.__conn.set('proxyCount', json.dumps(proxyCount))
        return data

    def getProxyCount(self):
        return self.__conn.get('proxyCount')