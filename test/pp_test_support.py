# -*- coding: utf-8 -*-
"""
   Author :        jingting
   date：          2026/11/27
测试公共支撑模块（v3.0 独立测试套件）

职责：
  1. 在任何项目模块被导入之前，把环境变量固定到测试专用值（尤其是 DB_CONN=4 号库），
     避免污染本地开发实例正在使用的 0 号库或真实抓取网络。
  2. 提供 Redis 4 号库的清理/断言工具，并在清理后失效各模块的进程内缓存，
     保证测试可重复运行、互不污染。
  3. 提供管理后台登录、插入代理等高频测试辅助函数。

本文件不匹配 `test_*.py`，不会被 unittest 当作测试模块收集。
"""

import os
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REDIS_URL = "redis://127.0.0.1:6379/4"
TEST_PASSWORD = "test123456"

# 测试期间固定使用的环境变量（覆盖而非 setdefault，防止外部环境影响测试隔离）
ENV_OVERRIDES = {
    "DB_CONN": REDIS_URL,
    "ADMIN_USERNAME": "admin",
    "ADMIN_PASSWORD": TEST_PASSWORD,
    "ADMIN_ALLOW_IPS": "",
    "ADMIN_TRUST_PROXY_HEADERS": "False",
    "PUBLIC_WRITE_ENABLED": "True",
    "SOURCE_ALLOW_PRIVATE_URL": "False",
    "SOURCE_CHECK_ENABLED": "false",
    "USE_PROXY": "False",
    "INPUT_LOG_FILE": "False",
    "API_STATS_ENABLED": "True",
}


def configure_env():
    """设置测试环境变量并把项目根加入 sys.path。"""
    os.environ.update(ENV_OVERRIDES)
    if PROJECT_ROOT not in sys.path:
        sys.path.insert(0, PROJECT_ROOT)


# 导入本模块即完成环境隔离（早于任何项目模块导入）
configure_env()


def get_redis():
    """返回 4 号库的 redis 客户端（decode_responses=True）。"""
    import redis

    return redis.Redis.from_url(REDIS_URL, decode_responses=True)


def current_version():
    """返回当前项目版本号（从 setting.VERSION 读取，避免断言硬编码）。"""
    import setting

    return setting.VERSION


def _invalidate_caches():
    """失效项目内的各类进程内缓存（清理 Redis 后必须调用）。"""
    try:
        from handler.configHandler import ConfigHandler

        ConfigHandler._runtime_cache = (0.0, {})
        ConfigHandler()._invalidate_cache()
    except Exception:
        pass
    try:
        from handler.sourceHandler import SourceHandler

        SourceHandler._invalidate_cache()
    except Exception:
        pass
    # v3.1 地区查询的进程内二级缓存 / pconline 限流状态
    try:
        import helper.region as region

        with region._local_cache_lock:
            region._local_cache.clear()
        region._PROVIDER_FAIL_STATE.update({"fails": 0, "skip_until": 0.0, "provider": ""})
        region._PCONLINE_STATE["last"] = 0.0
    except Exception:
        pass
    # helper.check 内的地区缓存
    try:
        import helper.check as check

        check._REGION_CACHE.clear()
    except Exception:
        pass
    try:
        import api.adminApi as admin_api

        with admin_api._proxy_cache_lock:
            admin_api._proxy_cache.update({
                "ts": 0.0, "total": 0, "items": [],
                "types": {}, "anonymous": {}, "regions": [],
            })
    except Exception:
        pass
    try:
        import api.proxyApi as proxy_api

        proxy_api._count_cache.update({"ts": 0.0, "data": None})
    except Exception:
        pass
    try:
        from helper.stats import Stats

        stats = Stats()
        with stats._api_lock:
            stats._api_buf = stats._empty_api_buffer()
            stats._api_last_flush = time.time()
        stats._api_backoff_until = 0.0
    except Exception:
        pass


def flush_redis():
    """FLUSHDB 测试库，并让所有进程内缓存失效、代理池版本号变化。

    :return: redis 客户端
    """
    configure_env()
    assert REDIS_URL.rsplit("/", 1)[-1] == "4", "测试只允许使用 Redis 4 号库"
    client = get_redis()
    client.flushdb()
    # 让 list_sources 等模块的 2 秒缓存以及 RedisClient 的池缓存确定失效：
    # 版本号取毫秒时间戳，与任何历史版本（秒级时间戳/0）都不同。
    client.set("proxy_pool:pool:version", int(time.time() * 1000))
    _invalidate_caches()
    return client


def force_proxy_cache_refresh():
    """清空管理后台代理浏览/概览的 5 秒进程内缓存，确保读到刚写入的数据。"""
    import api.adminApi as admin_api

    with admin_api._proxy_cache_lock:
        admin_api._proxy_cache.update({
            "ts": 0.0, "total": 0, "items": [],
            "types": {}, "anonymous": {}, "regions": [],
        })
    try:
        import api.proxyApi as proxy_api

        proxy_api._count_cache.update({"ts": 0.0, "data": None})
    except Exception:
        pass


def insert_proxy(proxy, proxy_type=None, region="", anonymous=-1,
                 source="", check_count=0, fail_count=0, last_status=True,
                 last_time="", anonymous_time="", region_time=""):
    """向 4 号库 use_proxy hash 写入一个代理对象（测试数据构造）。"""
    from handler.proxyHandler import ProxyHandler
    from helper.proxy import Proxy

    item = Proxy(
        proxy=proxy,
        proxy_type=proxy_type if proxy_type is not None else ["http"],
        fail_count=fail_count,
        region=region,
        anonymous=anonymous,
        source=source,
        check_count=check_count,
        last_status=last_status,
        last_time=last_time or time.strftime("%Y-%m-%d %H:%M:%S"),
        anonymous_time=anonymous_time,
        region_time=region_time,
    )
    ProxyHandler().put(item)
    force_proxy_cache_refresh()
    return item


def init_sources():
    """创建 SourceHandler（触发 v3.1 内置源种子初始化）并返回实例。"""
    from handler.sourceHandler import SourceHandler

    SourceHandler._invalidate_cache()
    return SourceHandler()


def builtin_meta():
    """返回当前内置源种子列表（fetcher/sourceMeta.BUILTIN_SOURCES）。"""
    from fetcher.sourceMeta import BUILTIN_SOURCES

    return list(BUILTIN_SOURCES)


def builtin_names():
    """返回当前内置源名称列表（动态读取，避免版本升级后硬编码失效）。"""
    from fetcher.sourceMeta import BUILTIN_SOURCE_NAMES

    return list(BUILTIN_SOURCE_NAMES)


def admin_login(client, password=None):
    """登录管理后台并返回 CSRF token；登录失败直接断言失败。"""
    response = client.post(
        "/admin/api/login",
        json={"username": "admin", "password": password or TEST_PASSWORD},
    )
    if response.status_code != 200:
        raise AssertionError(
            "管理后台登录失败: status=%s body=%s" % (response.status_code, response.data[:400])
        )
    data = response.get_json()["data"]
    return data["csrf"]


def new_admin_client():
    """返回 (test_client, csrf)。"""
    from api.proxyApi import app

    app.config["TESTING"] = True
    client = app.test_client()
    csrf = admin_login(client)
    return client, csrf


def clear_login_failures():
    """清除当前测试 IP 的登录失败计数（避免限流影响其它用例）。"""
    try:
        from handler.adminAuth import AdminAuth

        auth = AdminAuth()
        for ip in ("127.0.0.1", "9.9.9.9"):
            auth.clear_login_failure(ip)
    except Exception:
        pass


def set_config(values):
    """写运行期配置（用于测试），返回 (updated, restart)。"""
    from handler.configHandler import ConfigHandler

    return ConfigHandler().set_many(values, updated_by="test")


def reset_config(keys=None):
    """重置运行期配置。"""
    from handler.configHandler import ConfigHandler

    return ConfigHandler().reset(keys, updated_by="test")


def require_keys(testcase, mapping, keys, label=""):
    """断言 mapping 包含全部 keys，失败信息带 label 便于定位契约偏差。"""
    testcase.assertIsInstance(mapping, dict, "%s 响应不是 JSON 对象" % label)
    for key in keys:
        testcase.assertIn(key, mapping, "%s 缺少字段 %s" % (label, key))
