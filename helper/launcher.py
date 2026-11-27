# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     launcher
   Description :   启动器
   Author :        jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2021/3/26: 启动器
                   2026/11/27: v3.0.0 新增手动任务 CLI、启动自检
-------------------------------------------------
"""
__author__ = 'jingting'

import sys

from db.dbClient import DbClient
from handler.logHandler import LogHandler
from handler.configHandler import ConfigHandler

log = LogHandler('launcher')


def startServer():
    __beforeStart()
    from api.proxyApi import runFlask
    runFlask()


def startScheduler():
    __beforeStart()
    from helper.scheduler import runScheduler
    runScheduler()


def startFetch(limit=None):
    __beforeStart()
    from helper.scheduler import run_fetch_once
    run_fetch_once(trigger="cli", limit=limit)


def startCheck():
    __beforeStart()
    from helper.scheduler import run_check_once
    run_check_once(trigger="cli")


def startRegionBackfill(limit=None):
    __beforeStart()
    from helper.region import backfill_regions
    result = backfill_regions(limit)
    log.info("地区回填完成: %s", result)
    return result


def startAnonymityBackfill(limit=None):
    __beforeStart()
    from helper.anonymity import backfill_anonymity
    result = backfill_anonymity(limit)
    log.info("匿名级别回填完成: %s", result)
    return result


def startSourceCheck(names=None):
    __beforeStart()
    from helper.sourceChecker import SourceChecker
    checker = SourceChecker()
    if checker.is_running():
        log.warning("已有抓取源检测任务在运行，跳过本次手动检测")
        return None
    return checker.check_many(names=names, trigger="cli")


def showConfig():
    conf = ConfigHandler()
    for group in conf.describe()["groups"]:
        log.info("========== %s ==========" % group["label"])
        for item in group["items"]:
            value = item["value"]
            if item["type"] == "password":
                value = "******"
            log.info("%-28s = %s  (%s, 来源: %s%s)", item["key"], value,
                     item["label"], item["source"],
                     ", 需重启" if item["restart_required"] else "")


def showSources():
    from handler.sourceHandler import SourceHandler
    sources = SourceHandler().list_sources()
    log.info("%-18s %-8s %-6s %-8s %-10s %s", "名称", "类型", "启用", "状态", "耗时(ms)", "说明")
    for source in sources:
        stats = source.get("stats") or {}
        log.info("%-18s %-8s %-6s %-8s %-10s %s",
                 source["name"], source["type"], "是" if source.get("enabled") else "否",
                 stats.get("status", "unknown"), stats.get("duration_ms", 0),
                 stats.get("error") or source.get("description", ""))
    return sources


def __beforeStart():
    __showVersion()
    __showConfigure()
    if __checkDBConfig():
        log.error('数据库不可用，进程退出')
        sys.exit(1)
    __warnSecurity()


def __showVersion():
    from setting import VERSION
    log.info("ProxyPool Version: %s" % VERSION)


def __showConfigure():
    conf = ConfigHandler()
    log.info("ProxyPool configure HOST: %s" % conf.serverHost)
    log.info("ProxyPool configure PORT: %s" % conf.serverPort)
    log.info("ProxyPool configure PROXY_FETCHER: %s" % conf.fetchers)
    log.info("ProxyPool configure ADMIN: %s (/admin)" % ("enabled" if conf.adminEnabled else "disabled"))


def __checkDBConfig():
    conf = ConfigHandler()
    db = DbClient(conf.dbConn)
    log.info("============ DATABASE CONFIGURE ================")
    log.info("DB_TYPE: %s" % db.db_type)
    log.info("DB_HOST: %s" % db.db_host)
    log.info("DB_PORT: %s" % db.db_port)
    log.info("DB_NAME: %s" % db.db_name)
    log.info("DB_USER: %s" % db.db_user)
    log.info("=================================================")
    return db.test()


def __warnSecurity():
    try:
        from handler.adminAuth import AdminAuth
        AdminAuth().ensure_initial_password()
    except Exception:
        pass
    conf = ConfigHandler()
    if str(conf.adminPassword) == "admin123":
        log.warning("管理后台正在使用默认密码 admin123，请尽快通过环境变量 ADMIN_PASSWORD "
                    "或管理后台「实时配置」修改！")
    if conf.adminEnabled and not str(conf.adminAllowIps or "").strip():
        log.info("管理后台未配置 IP 白名单（ADMIN_ALLOW_IPS），公网环境下建议配合防火墙/反向代理鉴权使用")
