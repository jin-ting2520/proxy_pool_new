# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     configHandler
   Description :   配置中心

   分层配置（优先级从高到低）：
       1. 运行期配置（Redis hash: proxy_pool:config，管理后台修改，多进程共享）
       2. 环境变量（与配置项同名）
       3. setting.py 默认值

   运行期配置带 1.5 秒进程内缓存，因此管理后台修改后各进程会在秒级生效，
   无需重启；标记 restart_required 的配置（监听地址、数据库、时区、worker 数）
   仅写入持久化值，重启后生效。

   Author :        jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2020/6/22: 原版
                   2026/11/27: v3.0.0 支持运行期热更新 + 配置元数据 + 校验
-------------------------------------------------
"""
__author__ = 'jingting'

import ipaddress
import json
import logging
import os
import re
import threading

import setting
from db.kvStore import get_store
from util.singleton import Singleton
from util.six import withMetaclass

logger = logging.getLogger(__name__)

# 运行期配置在 Redis 中的存储位置
CONFIG_HASH_KEY = "proxy_pool:config"
CONFIG_META_KEY = "proxy_pool:config:meta"

# 进程内缓存有效期（秒）
_CONFIG_CACHE_TTL = 1.5

# 不可运行期修改 / 需要重启的配置
_RESTART_REQUIRED = {"HOST", "PORT", "DB_CONN", "TABLE_NAME", "TIMEZONE",
                    "SERVER_WORKERS", "LOG_LEVEL"}

# 只读配置（管理后台不可修改）
_READONLY = {"DB_CONN", "TABLE_NAME", "HOST", "PORT"}

# 敏感配置（接口返回时脱敏）
_SECRET = {"ADMIN_PASSWORD", "DB_CONN"}

_UNSET = object()


class ConfigError(ValueError):
    """配置错误基类"""

    def __init__(self, message, key=None):
        super(ConfigError, self).__init__(message)
        self.key = key
        self.message = message


class ConfigValidationError(ConfigError):
    """批量校验失败，errors 为 {key: 错误说明}"""

    def __init__(self, errors):
        self.errors = dict(errors or {})
        message = "；".join("%s: %s" % (k, v) for k, v in self.errors.items()) or "配置校验失败"
        super(ConfigValidationError, self).__init__(message)


# ---------------------------------------------------------------------- #
# 配置元数据：驱动管理后台表单渲染、校验与文档
# 字段说明：
#   key/label/group/type/default/description/editable/restart_required/min/max/options/unit
#   type: string | int | float | bool | select | json | password
# ---------------------------------------------------------------------- #
CONFIG_SCHEMA = [
    # ---------------- server / admin ----------------
    {"key": "ADMIN_ENABLED", "label": "启用管理后台", "group": "server", "type": "bool",
     "description": "关闭后 /admin 页面与全部管理接口不可用（公共代理 API 不受影响），立即生效"},
    {"key": "ADMIN_USERNAME", "label": "管理账号", "group": "server", "type": "string",
     "description": "管理后台登录用户名，修改后需重新登录"},
    {"key": "ADMIN_PASSWORD", "label": "管理密码", "group": "server", "type": "password",
     "description": "管理后台登录密码，建议 12 位以上，修改后立即生效"},
    {"key": "ADMIN_SESSION_HOURS", "label": "会话有效期(小时)", "group": "server", "type": "int",
     "min": 1, "max": 720, "description": "管理后台登录状态有效时长"},
    {"key": "ADMIN_LOGIN_MAX_ATTEMPTS", "label": "登录失败上限", "group": "server", "type": "int",
     "min": 1, "max": 100, "description": "同一 IP 连续登录失败多少次后临时锁定"},
    {"key": "ADMIN_LOGIN_LOCK_SECONDS", "label": "锁定时长(秒)", "group": "server", "type": "int",
     "min": 10, "max": 86400, "description": "登录失败达到上限后的锁定时长"},
    {"key": "ADMIN_ALLOW_IPS", "label": "IP 白名单", "group": "server", "type": "string",
     "description": "逗号分隔的 IP/CIDR，例如 1.2.3.4,10.0.0.0/8；留空表示不限制"},
    {"key": "ADMIN_TRUST_PROXY_HEADERS", "label": "信任代理转发头", "group": "server", "type": "bool",
     "description": "仅当管理后台位于可信反向代理（nginx 等）之后时开启，用于读取真实客户端 IP；直连时请保持关闭以防伪造"},
    {"key": "SOURCE_ALLOW_PRIVATE_URL", "label": "允许内网抓取源", "group": "source", "type": "bool",
     "description": "是否允许自定义抓取源访问内网/本机地址（默认关闭以防 SSRF）"},
    {"key": "PUBLIC_WRITE_ENABLED", "label": "公开接口写操作", "group": "server", "type": "bool",
     "description": "是否允许公开 API 执行 /delete、/cleardb 等写操作；生产环境建议关闭，仅通过管理后台操作"},
    {"key": "HOST", "label": "监听地址", "group": "server", "type": "string",
     "description": "API 服务监听地址，需重启生效"},
    {"key": "PORT", "label": "监听端口", "group": "server", "type": "int",
     "min": 1, "max": 65535, "description": "API 服务监听端口，需重启生效"},
    {"key": "SERVER_WORKERS", "label": "Web 工作进程数", "group": "server", "type": "int",
     "min": 1, "max": 32, "description": "gunicorn 进程数，越大并发越高但内存占用越大，需重启生效"},
    {"key": "HEARTBEAT_INTERVAL", "label": "心跳间隔(秒)", "group": "server", "type": "int",
     "min": 2, "max": 300, "description": "服务/调度器心跳写入间隔，用于管理后台在线状态判断"},

    # ---------------- 抓取源 ----------------
    {"key": "FETCH_INTERVAL", "label": "抓取间隔(分钟)", "group": "source", "type": "int",
     "min": 1, "max": 10080, "description": "两次抓取之间的最小间隔，修改后从下一次调度开始生效"},
    {"key": "FETCH_SOURCE_TIMEOUT", "label": "单源抓取超时(秒)", "group": "source", "type": "int",
     "min": 10, "max": 1800, "description": "单个抓取源本次抓取的最大时长，超时放弃该源"},
    {"key": "SOURCE_CHECK_ENABLED", "label": "定时检测抓取源", "group": "source", "type": "bool",
     "description": "是否按间隔自动检测所有已启用抓取源的可用性"},
    {"key": "SOURCE_CHECK_INTERVAL", "label": "源检测间隔(分钟)", "group": "source", "type": "int",
     "min": 10, "max": 10080, "description": "抓取源可用性定时检测间隔"},
    {"key": "SOURCE_CHECK_TIMEOUT", "label": "单源检测超时(秒)", "group": "source", "type": "int",
     "min": 5, "max": 600, "description": "单个抓取源可用性检测的最大耗时"},
    {"key": "SOURCE_CHECK_CONCURRENCY", "label": "源检测并发数", "group": "source", "type": "int",
     "min": 1, "max": 10, "description": "批量检测抓取源时的并发数"},
    {"key": "SOURCE_CHECK_MAX_PROXIES", "label": "单源检测样本量", "group": "source", "type": "int",
     "min": 0, "max": 1000000, "description": "0=不限量（展示源的真实全量抓取数量）；大于 0 时只统计前 N 条，越大越准确但越慢"},
    {"key": "SOURCE_MIN_VALID", "label": "可用判定阈值", "group": "source", "type": "int",
     "min": 1, "max": 1000, "description": "至少抓到多少条格式合法的代理才算该源可用"},
    {"key": "SOURCE_AUTO_DISABLE_THRESHOLD", "label": "自动禁用阈值", "group": "source", "type": "int",
     "min": 0, "max": 100, "description": "连续失败多少次自动禁用抓取源，0 表示不自动禁用"},
    {"key": "FETCH_SOURCE_CONCURRENCY", "label": "单源 URL 并发数", "group": "source", "type": "int",
     "min": 1, "max": 20, "description": "单个抓取源内部多个 URL/分页的并发抓取数，越大越快但占用更多连接"},
    {"key": "FETCH_MAX_PROXIES_PER_SOURCE", "label": "单源保留上限", "group": "source", "type": "int",
     "min": 0, "max": 1000000, "description": "单个源单轮最多保留的代理数，0 表示不限制"},

    # ---------------- 代理校验 ----------------
    {"key": "HTTP_URL", "label": "HTTP 校验地址", "group": "validator", "type": "string",
     "description": "校验 HTTP 代理时访问的目标 URL，建议使用自己的轻量接口"},
    {"key": "HTTPS_URL", "label": "HTTPS 校验地址（兼容）", "group": "validator", "type": "string",
     "description": "旧版单地址校验；建议使用下方 HTTPS 校验地址列表"},
    {"key": "HTTP_CHECK_URLS", "label": "HTTP 校验地址列表", "group": "validator", "type": "json",
     "description": "JSON 数组，按顺序尝试，任一地址返回 2xx/3xx 即通过（建议 2~4 个轻量地址）"},
    {"key": "HTTPS_CHECK_URLS", "label": "HTTPS 校验地址列表", "group": "validator", "type": "json",
     "description": "JSON 数组，按顺序尝试，任一地址返回 2xx/3xx 即通过（建议 2~4 个轻量地址）"},
    {"key": "WORKERS_NUMBER", "label": "校验协程数", "group": "validator", "type": "int",
     "min": 1, "max": 1000, "description": "存活检测的异步协程数量，越大越快但 CPU/带宽压力越大"},
    {"key": "VERIFY_TIMEOUT", "label": "校验超时(秒)", "group": "validator", "type": "int",
     "min": 1, "max": 120, "description": "单个代理单次校验的超时时间"},
    {"key": "CHECK_INTERVAL", "label": "存活检测间隔(分钟)", "group": "validator", "type": "int",
     "min": 5, "max": 10080, "description": "代理池存活检测的定时任务间隔"},
    {"key": "MAX_FAIL_COUNT", "label": "最大失败次数", "group": "validator", "type": "int",
     "min": 0, "max": 100, "description": "连续校验失败超过该次数的代理会被移出代理池"},
    {"key": "POOL_SIZE_MIN", "label": "触发抓取阈值", "group": "validator", "type": "int",
     "min": 0, "max": 1000000, "description": "存活检测时代理数低于该值时先触发一次抓取"},
    {"key": "PROXY_REGION", "label": "获取代理地区", "group": "validator", "type": "bool",
     "description": "是否查询并记录代理所属地区（会增加校验耗时）"},
    {"key": "CHECK_USE_EXISTING_TYPES", "label": "仅复检已有类型", "group": "validator", "type": "bool",
     "description": "开启后已分类代理只复检其已有代理类型，显著加快存活检测；新代理仍会全类型检测"},
    {"key": "USE_PROXY", "label": "抓取时使用代理", "group": "validator", "type": "bool",
     "description": "抓取代理源时是否通过上游代理访问（访问境外源时建议开启）"},
    {"key": "PROXIES", "label": "上游代理", "group": "validator", "type": "json",
     "description": "抓取时使用的代理，JSON 格式，例如 {\"http\": \"http://1.2.3.4:7890\", \"https\": \"http://1.2.3.4:7890\"}"},

    # ---------------- 地区查询 ----------------
    {"key": "REGION_PROVIDERS", "label": "地区查询服务", "group": "region", "type": "json",
     "description": "JSON 数组，按顺序降级；type 支持 ip-api/ipinfo/baidu/pconline/xdb/custom，可配置 via_proxy/batch/lang/timeout"},
    {"key": "REGION_TIMEOUT", "label": "地区查询超时(秒)", "group": "region", "type": "int",
     "min": 2, "max": 60, "description": "单次地区查询请求超时"},
    {"key": "REGION_CACHE_DAYS", "label": "地区缓存天数", "group": "region", "type": "int",
     "min": 0, "max": 365, "description": "同 IP 段地区结果缓存天数，0 表示不缓存"},
    {"key": "REGION_XDB_ENABLED", "label": "启用 ip2region 离线库", "group": "region", "type": "bool",
     "description": "地区第四降级：本地 xdb 文件离线查询（不联网，查询微秒级）"},
    {"key": "REGION_XDB_PATH", "label": "ip2region xdb 路径", "group": "region", "type": "string",
     "description": "xdb 文件路径（相对项目根目录或绝对路径），默认 data/ip2region_v4.xdb"},
    {"key": "REGION_BACKFILL_ENABLED", "label": "地区回填任务", "group": "region", "type": "bool",
     "description": "是否定时回填代理池中地区未知的代理"},
    {"key": "REGION_BACKFILL_INTERVAL", "label": "地区回填间隔(分钟)", "group": "region", "type": "int",
     "min": 1, "max": 1440, "description": "地区回填任务执行间隔"},
    {"key": "REGION_BACKFILL_BATCH", "label": "地区回填批量", "group": "region", "type": "int",
     "min": 1, "max": 1000, "description": "每轮回填处理的代理数量"},

    # ---------------- 匿名级别 ----------------
    {"key": "ANONYMITY_URLS", "label": "匿名检测回显接口", "group": "anonymity", "type": "json",
     "description": "JSON 数组，按顺序降级；建议使用 httpbin /anything（返回 origin+headers）"},
    {"key": "ANONYMITY_TIMEOUT", "label": "匿名检测超时(秒)", "group": "anonymity", "type": "int",
     "min": 1, "max": 60, "description": "匿名检测单次请求超时"},
    {"key": "ANONYMITY_TOTAL_TIMEOUT", "label": "单代理检测总预算(秒)", "group": "anonymity", "type": "int",
     "min": 3, "max": 120, "description": "单个代理匿名检测的总时间预算，超时即跳过"},
    {"key": "ANONYMITY_RECHECK_DAYS", "label": "匿名复检天数", "group": "anonymity", "type": "int",
     "min": 0, "max": 365, "description": "已知匿名级别多少天后重新检测，0 表示每次检测"},
    {"key": "ANONYMITY_BACKFILL_ENABLED", "label": "匿名回填任务", "group": "anonymity", "type": "bool",
     "description": "是否定时回填匿名级别未知/历史字符串数据的代理"},
    {"key": "ANONYMITY_BACKFILL_INTERVAL", "label": "匿名回填间隔(分钟)", "group": "anonymity", "type": "int",
     "min": 1, "max": 1440, "description": "匿名级别回填任务执行间隔"},
    {"key": "ANONYMITY_BACKFILL_BATCH", "label": "匿名回填批量", "group": "anonymity", "type": "int",
     "min": 1, "max": 2000, "description": "每轮回填处理的代理数量（30 并发）"},

    # ---------------- API 门户与公共接口开关 ----------------
    {"key": "API_PORTAL_ENABLED", "label": "启用 API 门户", "group": "api", "type": "bool",
     "description": "浏览器访问根路径 / 时展示可视化 API 文档（API 客户端仍返回 JSON）"},
    {"key": "API_PORTAL_TITLE", "label": "门户标题", "group": "api", "type": "string",
     "description": "API 门户页面标题"},
    {"key": "API_PORTAL_DESCRIPTION", "label": "门户说明", "group": "api", "type": "string",
     "description": "API 门户页面副标题/说明"},
    {"key": "API_PORTAL_CUSTOM", "label": "门户自定义(JSON)", "group": "api", "type": "json",
     "description": "JSON 对象，按 path 覆盖接口标题/说明/参数/是否展示，例如 {\"/get\": {\"label\":\"获取代理\",\"description\":\"...\",\"params\":[...]}}"},
    {"key": "API_GET_ENABLED", "label": "接口 /get", "group": "api", "type": "bool", "description": "随机获取一个代理（JSON）"},
    {"key": "API_GETTXT_ENABLED", "label": "接口 /gettxt", "group": "api", "type": "bool", "description": "随机获取一个代理（文本）"},
    {"key": "API_POP_ENABLED", "label": "接口 /pop", "group": "api", "type": "bool", "description": "获取并删除一个代理"},
    {"key": "API_POPTXT_ENABLED", "label": "接口 /poptxt", "group": "api", "type": "bool", "description": "获取并删除一个代理（文本）"},
    {"key": "API_ALL_ENABLED", "label": "接口 /all", "group": "api", "type": "bool", "description": "获取全部代理"},
    {"key": "API_ALLTXT_ENABLED", "label": "接口 /alltxt", "group": "api", "type": "bool", "description": "获取全部代理（文本）"},
    {"key": "API_COUNT_ENABLED", "label": "接口 /count", "group": "api", "type": "bool", "description": "代理数量与来源统计"},
    {"key": "API_STATS_ENDPOINT_ENABLED", "label": "接口 /stats", "group": "api", "type": "bool", "description": "代理池统计摘要"},
    {"key": "API_DELETE_ENABLED", "label": "接口 /delete", "group": "api", "type": "bool", "description": "删除单个代理"},
    {"key": "API_CLEARDB_ENABLED", "label": "接口 /cleardb", "group": "api", "type": "bool", "description": "清空代理池"},
    {"key": "API_REFRESH_ENABLED", "label": "接口 /refresh", "group": "api", "type": "bool", "description": "刷新占位接口"},
    {"key": "API_VERSION_ENABLED", "label": "接口 /version", "group": "api", "type": "bool", "description": "版本与运行时长"},
    {"key": "API_METRICS_ENABLED", "label": "接口 /metrics", "group": "api", "type": "bool", "description": "Prometheus 指标"},
    {"key": "API_HEALTH_ENABLED", "label": "接口 /health", "group": "api", "type": "bool", "description": "健康检查"},

    # ---------------- 统计 / 日志 / 告警 ----------------
    {"key": "SNAPSHOT_INTERVAL", "label": "快照间隔(分钟)", "group": "system", "type": "int",
     "min": 1, "max": 1440, "description": "代理池趋势图数据点的采集间隔"},
    {"key": "STATS_RETENTION_DAYS", "label": "统计保留天数", "group": "system", "type": "int",
     "min": 1, "max": 90, "description": "趋势图与历史记录的保留天数"},
    {"key": "API_STATS_ENABLED", "label": "记录 API 统计", "group": "system", "type": "bool",
     "description": "是否统计公共 API 请求量（用于图表展示）"},
    {"key": "INPUT_LOG_FILE", "label": "日志写入文件", "group": "system", "type": "bool",
     "description": "是否将日志同时写入 log/ 目录（Linux/Docker 生效）"},
    {"key": "LOG_FILE_SAVE_DATE", "label": "日志保留天数", "group": "system", "type": "int",
     "min": 1, "max": 365, "description": "日志文件滚动保留天数"},
    {"key": "LOG_LEVEL", "label": "日志级别", "group": "system", "type": "select",
     "options": ["DEBUG", "INFO", "WARNING", "ERROR"], "description": "日志输出级别，需重启生效"},
    {"key": "TIMEZONE", "label": "时区", "group": "system", "type": "select",
     "options": ["Asia/Shanghai", "Asia/Hong_Kong", "Asia/Tokyo", "UTC"],
     "description": "调度器时区，需重启生效"},
    {"key": "DB_CONN", "label": "数据库连接", "group": "system", "type": "password",
     "description": "Redis/SSDB 连接串，通过环境变量或 setting.py 修改，需重启生效"},
    {"key": "TABLE_NAME", "label": "代理表名", "group": "system", "type": "string",
     "description": "存放代理的 Redis hash 名称，需重启生效"},
    # ---------------- 代理服务器（网关） ----------------
    {"key": "PROXY_SERVER_ENABLED", "label": "启用代理服务器", "group": "proxy_server", "type": "bool",
     "description": "开启后由调度器在本地监听 HTTP / SOCKS5 代理端口，上游取自有效代理池"},
    {"key": "PROXY_SERVER_HTTP_PORT", "label": "HTTP 代理端口", "group": "proxy_server", "type": "int",
     "min": 8890, "max": 8899, "description": "HTTP 网关端口（Docker 已发布 8890-8899，修改后约 2 秒生效）"},
    {"key": "PROXY_SERVER_SOCKS5_PORT", "label": "SOCKS5 代理端口", "group": "proxy_server", "type": "int",
     "min": 10890, "max": 10899, "description": "SOCKS5 网关端口（Docker 已发布 10890-10899，修改后约 2 秒生效）"},
    {"key": "PROXY_SERVER_STRATEGY", "label": "负载均衡策略", "group": "proxy_server", "type": "select",
     "options": ["least_latency", "round_robin", "random"],
     "description": "least_latency=优先低延迟，round_robin=轮询，random=随机"},
    {"key": "PROXY_SERVER_REFRESH_SECONDS", "label": "上游测速间隔(秒)", "group": "proxy_server", "type": "int",
     "min": 10, "max": 600, "description": "定期对候选代理做延迟/可用性检测"},
    {"key": "PROXY_SERVER_MAX_CANDIDATES", "label": "每协议候选上限", "group": "proxy_server", "type": "int",
     "min": 5, "max": 500, "description": "参与测速与负载均衡的候选代理数量上限"},
    {"key": "PROXY_SERVER_TEST_URLS", "label": "上游测速目标", "group": "proxy_server", "type": "json",
     "description": "JSON 数组，对每个候选代理访问测速；任一返回 2xx/3xx 即视为代理可用"},
    {"key": "PROXY_SERVER_SEARCH_TEST_URLS", "label": "搜索引擎可用性测试地址", "group": "proxy_server",
     "type": "json", "description": "JSON 数组；候选必须全部通过这些地址的测试才会进入负载均衡"},
    {"key": "PROXY_SERVER_COUNTRIES", "label": "负载均衡国家", "group": "proxy_server", "type": "json",
     "description": "ISO2 国家码数组（如 [\"US\",\"JP\"]）；空数组表示全部国家，仅作用于代理服务器候选"},
    {"key": "PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL", "label": "SOCKS5 Telegram 可用性测试", "group": "proxy_server",
     "type": "string", "description": "SOCKS5 候选需额外通过的 Telegram 测试地址（默认 https://api.telegram.org）；留空禁用"},
    {"key": "ALERT_ENABLED", "label": "启用告警", "group": "alert", "type": "bool",
     "description": "代理池过小或抓取源连续失败时通过 Webhook 推送告警"},
    {"key": "ALERT_WEBHOOK_URL", "label": "告警 Webhook", "group": "alert", "type": "string",
     "description": "POST JSON 消息的 Webhook 地址（企业微信/钉钉/飞书机器人或自建服务）"},
    {"key": "ALERT_POOL_MIN", "label": "池子告警阈值", "group": "alert", "type": "int",
     "min": 0, "max": 1000000, "description": "代理池数量低于该值时告警，0 表示不告警"},
    {"key": "ALERT_SOURCE_FAIL_COUNT", "label": "源失败告警次数", "group": "alert", "type": "int",
     "min": 0, "max": 100, "description": "抓取源连续失败达到该次数时告警，0 表示不告警"},
]

GROUP_LABELS = {
    "server": "服务与安全",
    "source": "抓取源与检测",
    "validator": "代理校验",
    "region": "地区查询",
    "anonymity": "匿名级别检测",
    "api": "API 门户与接口开关",
    "proxy_server": "代理服务器（网关）",
    "system": "数据、日志与统计",
    "alert": "告警通知",
}

_SCHEMA_INDEX = {item["key"]: item for item in CONFIG_SCHEMA}

# 兼容旧属性名 → 配置 key
_ATTRIBUTE_ALIASES = {
    "serverHost": "HOST",
    "serverPort": "PORT",
    "dbConn": "DB_CONN",
    "tableName": "TABLE_NAME",
    "serverWorkers": "SERVER_WORKERS",
    "adminEnabled": "ADMIN_ENABLED",
    "adminUsername": "ADMIN_USERNAME",
    "adminPassword": "ADMIN_PASSWORD",
    "adminSessionHours": "ADMIN_SESSION_HOURS",
    "adminLoginMaxAttempts": "ADMIN_LOGIN_MAX_ATTEMPTS",
    "adminLoginLockSeconds": "ADMIN_LOGIN_LOCK_SECONDS",
    "adminAllowIps": "ADMIN_ALLOW_IPS",
    "adminTrustProxyHeaders": "ADMIN_TRUST_PROXY_HEADERS",
    "sourceAllowPrivateUrl": "SOURCE_ALLOW_PRIVATE_URL",
    "publicWriteEnabled": "PUBLIC_WRITE_ENABLED",
    "httpUrl": "HTTP_URL",
    "httpsUrl": "HTTPS_URL",
    "httpCheckUrls": "HTTP_CHECK_URLS",
    "proxyServerEnabled": "PROXY_SERVER_ENABLED",
    "proxyServerHttpPort": "PROXY_SERVER_HTTP_PORT",
    "proxyServerSocks5Port": "PROXY_SERVER_SOCKS5_PORT",
    "proxyServerStrategy": "PROXY_SERVER_STRATEGY",
    "proxyServerRefreshSeconds": "PROXY_SERVER_REFRESH_SECONDS",
    "proxyServerMaxCandidates": "PROXY_SERVER_MAX_CANDIDATES",
    "proxyServerTestUrls": "PROXY_SERVER_TEST_URLS",
    "proxyServerSearchTestUrls": "PROXY_SERVER_SEARCH_TEST_URLS",
    "proxyServerCountries": "PROXY_SERVER_COUNTRIES",
    "proxyServerSocks5TelegramTestUrl": "PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL",
    "httpsCheckUrls": "HTTPS_CHECK_URLS",
    "useProxy": "USE_PROXY",
    "proxies": "PROXIES",
    "workersNumber": "WORKERS_NUMBER",
    "verifyTimeout": "VERIFY_TIMEOUT",
    "fetchInterval": "FETCH_INTERVAL",
    "fetchSourceTimeout": "FETCH_SOURCE_TIMEOUT",
    "checkInterval": "CHECK_INTERVAL",
    "maxFailCount": "MAX_FAIL_COUNT",
    "poolSizeMin": "POOL_SIZE_MIN",
    "sourceCheckEnabled": "SOURCE_CHECK_ENABLED",
    "sourceCheckInterval": "SOURCE_CHECK_INTERVAL",
    "sourceCheckTimeout": "SOURCE_CHECK_TIMEOUT",
    "sourceCheckConcurrency": "SOURCE_CHECK_CONCURRENCY",
    "sourceCheckMaxProxies": "SOURCE_CHECK_MAX_PROXIES",
    "sourceMinValid": "SOURCE_MIN_VALID",
    "sourceAutoDisableThreshold": "SOURCE_AUTO_DISABLE_THRESHOLD",
    "proxyRegion": "PROXY_REGION",
    "statsRetentionDays": "STATS_RETENTION_DAYS",
    "snapshotInterval": "SNAPSHOT_INTERVAL",
    "apiStatsEnabled": "API_STATS_ENABLED",
    "alertEnabled": "ALERT_ENABLED",
    "alertWebhookUrl": "ALERT_WEBHOOK_URL",
    "alertPoolMin": "ALERT_POOL_MIN",
    "alertSourceFailCount": "ALERT_SOURCE_FAIL_COUNT",
    "timezone": "TIMEZONE",
    "inputLogFile": "INPUT_LOG_FILE",
    "logFileSaveDate": "LOG_FILE_SAVE_DATE",
    "logLevel": "LOG_LEVEL",
    "heartbeatInterval": "HEARTBEAT_INTERVAL",
}

_CAMEL_RE = re.compile(r"(?<!^)(?=[A-Z])")


def _to_upper_snake(name):
    return _CAMEL_RE.sub("_", name).upper()


def _truthy(raw):
    """把常见字符串解析成 bool，无法识别返回 None。"""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on", "y", "t"):
        return True
    if text in ("0", "false", "no", "off", "n", "f", ""):
        return False
    return None


def _default_value(key):
    """返回配置默认值；未知配置项返回 _UNSET（便于 get 使用调用方传入的 default）。"""
    if key in _SCHEMA_INDEX:
        return getattr(setting, key, _SCHEMA_INDEX[key].get("default"))
    if hasattr(setting, key):
        return getattr(setting, key)
    return _UNSET


class ConfigHandler(withMetaclass(Singleton)):
    """
    配置中心。所有配置项都支持属性访问（camelCase 兼容旧代码）与 get/set API。
    """

    _runtime_cache = (0.0, {})
    _cache_lock = threading.RLock()

    def __init__(self):
        object.__setattr__(self, "_store_error_logged", False)

    # ------------------------------------------------------------------ #
    # 内部：运行期配置读取/缓存
    # ------------------------------------------------------------------ #
    @property
    def store(self):
        return get_store()

    def _load_runtime(self):
        """读取 Redis 中的运行期配置，带 1.5 秒进程内缓存。"""
        import time
        now = time.time()
        cached_ts, cached = ConfigHandler._runtime_cache
        if now - cached_ts < _CONFIG_CACHE_TTL:
            return cached
        data = {}
        try:
            store = self.store
            if store.available:
                raw = store.hgetall(CONFIG_HASH_KEY) or {}
                for key, value in raw.items():
                    try:
                        data[key] = json.loads(value)
                    except (TypeError, ValueError):
                        continue
        except Exception as exc:  # Redis 故障时降级为默认配置
            if not object.__getattribute__(self, "_store_error_logged"):
                logger.warning("运行期配置不可用，使用环境变量/默认配置: %s", exc)
                object.__setattr__(self, "_store_error_logged", True)
            data = {}
        with ConfigHandler._cache_lock:
            ConfigHandler._runtime_cache = (now, data)
        return data

    def _invalidate_cache(self):
        with ConfigHandler._cache_lock:
            ConfigHandler._runtime_cache = (0.0, {})

    # ------------------------------------------------------------------ #
    # 内部：值解析与校验
    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse_value(key, raw):
        """把环境变量/运行期 JSON 值解析成目标类型，失败返回 _UNSET。"""
        item = _SCHEMA_INDEX.get(key)
        if item is None:
            return raw if isinstance(raw, (dict, list)) else str(raw)
        value_type = item.get("type", "string")
        if value_type == "bool":
            parsed = _truthy(raw)
            return _UNSET if parsed is None else parsed
        if value_type == "int":
            try:
                return int(str(raw).strip())
            except (TypeError, ValueError):
                return _UNSET
        if value_type == "float":
            try:
                return float(str(raw).strip())
            except (TypeError, ValueError):
                return _UNSET
        if value_type == "json":
            if isinstance(raw, (dict, list)):
                return raw
            try:
                return json.loads(raw)
            except (TypeError, ValueError):
                return _UNSET
        return raw if isinstance(raw, str) else str(raw)

    @staticmethod
    def _validate(key, value):
        """校验并规整单个配置值，非法时抛 ConfigError。"""
        item = _SCHEMA_INDEX.get(key)
        if item is None:
            raise ConfigError("未知配置项: %s" % key, key)
        value_type = item.get("type", "string")
        if value_type == "bool":
            parsed = _truthy(value)
            if parsed is None:
                raise ConfigError("必须是布尔值", key)
            return parsed
        if value_type == "int":
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                raise ConfigError("必须是整数", key)
            if item.get("min") is not None and parsed < item["min"]:
                raise ConfigError("不能小于 %s" % item["min"], key)
            if item.get("max") is not None and parsed > item["max"]:
                raise ConfigError("不能大于 %s" % item["max"], key)
            return parsed
        if value_type == "float":
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                raise ConfigError("必须是数字", key)
            return parsed
        if value_type == "select":
            options = item.get("options") or []
            if value not in options:
                raise ConfigError("可选值: %s" % "/".join(options), key)
            return value
        if value_type == "json":
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except (TypeError, ValueError):
                    raise ConfigError("必须是合法的 JSON", key)
            if not isinstance(value, (dict, list)):
                raise ConfigError("必须是 JSON 对象或数组", key)
            if key == "PROXIES":
                if not isinstance(value, dict):
                    raise ConfigError("代理配置必须是 JSON 对象", key)
                for scheme, proxy_url in value.items():
                    if not isinstance(proxy_url, str) or "://" not in proxy_url:
                        raise ConfigError("代理地址必须形如 http://ip:port", key)
            if key == "REGION_PROVIDERS":
                if not isinstance(value, list) or not value:
                    raise ConfigError("地区查询服务必须是 JSON 数组", key)
                if len(value) > 10:
                    raise ConfigError("地区查询服务最多 10 个", key)
                allowed = {"ip-api", "ipinfo", "baidu", "pconline", "xdb", "custom"}
                for item in value:
                    if not isinstance(item, dict):
                        raise ConfigError("地区查询服务每一项必须是对象", key)
                    if item.get("type") not in allowed:
                        raise ConfigError("地区查询服务 type 必须是 %s 之一" % "/".join(sorted(allowed)), key)
                    if not isinstance(item.get("name") or "", str):
                        raise ConfigError("地区查询服务必须包含 name", key)
            if key == "PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL":
                if value and (not isinstance(value, str) or not value.startswith(("http://", "https://"))):
                    raise ConfigError("SOCKS5 Telegram 测试地址必须是 http(s) 地址或留空", key)
            if key == "PROXY_SERVER_COUNTRIES":
                if not isinstance(value, list):
                    raise ConfigError("负载均衡国家必须是 JSON 数组", key)
                if len(value) > 100:
                    raise ConfigError("负载均衡国家最多 100 个", key)
                for code in value:
                    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z]{2}", code.strip()):
                        raise ConfigError("负载均衡国家必须是 ISO2 国家码", key)
                value = [code.strip().upper() for code in value]
            if key in ("PROXY_SERVER_TEST_URLS", "PROXY_SERVER_SEARCH_TEST_URLS"):
                label = "上游测速目标" if key == "PROXY_SERVER_TEST_URLS" else "搜索引擎可用性测试地址"
                if not isinstance(value, list) or not value:
                    raise ConfigError("%s 必须是 JSON 数组" % label, key)
                if len(value) > 6:
                    raise ConfigError("%s最多 6 个" % label, key)
                for url in value:
                    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                        raise ConfigError("%s必须是 http(s) 地址" % label, key)
            if key in ("HTTP_CHECK_URLS", "HTTPS_CHECK_URLS"):
                if not isinstance(value, list) or not value:
                    raise ConfigError("校验地址列表必须是 JSON 数组", key)
                if len(value) > 8:
                    raise ConfigError("校验地址列表最多 8 个", key)
                for url in value:
                    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                        raise ConfigError("校验地址必须是 http(s) 地址", key)
            if key == "ANONYMITY_URLS":
                if not isinstance(value, list) or not value:
                    raise ConfigError("匿名检测回显接口必须是 JSON 数组", key)
                if len(value) > 10:
                    raise ConfigError("匿名检测回显接口最多 10 个", key)
                for url in value:
                    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                        raise ConfigError("匿名检测回显接口必须是 http(s) 地址", key)
            if key == "API_PORTAL_CUSTOM":
                if not isinstance(value, dict):
                    raise ConfigError("门户自定义必须是 JSON 对象", key)
                for path, item in value.items():
                    if not str(path).startswith("/"):
                        raise ConfigError("门户自定义的 key 必须是接口路径（以 / 开头）", key)
                    if not isinstance(item, dict):
                        raise ConfigError("门户自定义的每项必须是对象", key)
            return value
        if value_type == "password":
            value = "" if value is None else str(value)
            if len(value) < 6:
                raise ConfigError("密码至少 6 位", key)
            return value
        # string
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        if key == "ADMIN_ALLOW_IPS" and value.strip():
            for token in value.split(","):
                token = token.strip()
                if not token:
                    continue
                try:
                    ipaddress.ip_network(token, strict=False)
                except ValueError:
                    raise ConfigError("IP 白名单格式错误: %s" % token, key)
        if key in ("HTTP_URL", "HTTPS_URL") and value and not value.startswith(("http://", "https://")):
            raise ConfigError("必须是 http(s) 地址", key)
        return value

    # ------------------------------------------------------------------ #
    # 公开读取
    # ------------------------------------------------------------------ #
    def get(self, key, default=_UNSET):
        """按优先级读取配置：运行期 > 环境变量 > 默认值。"""
        runtime = self._load_runtime()
        if key in runtime:
            item = _SCHEMA_INDEX.get(key)
            value = runtime[key]
            if item and item.get("type") in ("int", "float", "bool", "json", "select", "string", "password"):
                parsed = self._parse_value(key, value) if item.get("type") in ("bool", "int", "float", "json") else value
                if parsed is not _UNSET:
                    return parsed
        env_raw = os.environ.get(key)
        if env_raw is not None:
            parsed = self._parse_value(key, env_raw)
            if parsed is not _UNSET:
                return parsed
        value = _default_value(key)
        if value is _UNSET:
            # 未知配置项：返回调用方传入的 default（未传则 None），避免返回内部哨兵对象
            return None if default is _UNSET else default
        return value

    def get_source(self, key):
        """返回当前值来自哪里：runtime / env / default。"""
        if key in self._load_runtime():
            return "runtime"
        env_raw = os.environ.get(key)
        if env_raw is not None:
            parsed = self._parse_value(key, env_raw)
            if parsed is not _UNSET:
                return "env"
        return "default"

    def snapshot(self):
        return {item["key"]: self.get(item["key"]) for item in CONFIG_SCHEMA}

    # ------------------------------------------------------------------ #
    # 公开写入
    # ------------------------------------------------------------------ #
    def set(self, key, value, updated_by="api"):
        """修改单个配置，返回 (key, value, restart_required)。"""
        updated, restart = self.set_many({key: value}, updated_by=updated_by)
        return updated[0] if updated else key, self.get(key), restart

    def set_many(self, values, updated_by="api"):
        """
        批量修改配置（先整体校验，全部通过后一次性写入）。
        :return: (updated_keys, restart_required_keys)
        :raises ConfigValidationError: 校验失败
        """
        if not isinstance(values, dict) or not values:
            raise ConfigValidationError({"values": "请求体不能为空"})
        errors = {}
        normalized = {}
        for key, raw_value in values.items():
            item = _SCHEMA_INDEX.get(key)
            if item is None:
                errors[key] = "未知配置项"
                continue
            if key in _READONLY:
                errors[key] = "该项只读，请通过环境变量或 setting.py 修改"
                continue
            if item.get("type") == "password" and raw_value == "******":
                continue  # 前端未修改密码
            try:
                normalized[key] = self._validate(key, raw_value)
            except ConfigError as exc:
                errors[key] = exc.message
        if errors:
            raise ConfigValidationError(errors)
        if not normalized:
            return [], []

        store = self.store
        if not store.available:
            raise ConfigError("数据库不支持运行期配置（需要 Redis）")
        try:
            mapping = {key: json.dumps(value, ensure_ascii=False) for key, value in normalized.items()}
            store.hset(CONFIG_HASH_KEY, mapping=mapping)
            store.hset(CONFIG_META_KEY, mapping={
                "updated_at": _now(),
                "updated_by": str(updated_by or "api"),
            })
        except Exception as exc:
            raise ConfigError("配置写入失败: %s" % exc)
        self._invalidate_cache()

        updated = list(normalized.keys())
        restart = [key for key in updated if key in _RESTART_REQUIRED]
        logger.info("运行期配置已更新 by=%s: %s", updated_by, updated)
        return updated, restart

    def reset(self, keys=None, updated_by="api"):
        """恢复默认值（从 Redis 删除运行期覆盖）。"""
        store = self.store
        if not store.available:
            raise ConfigError("数据库不支持运行期配置（需要 Redis）")
        if keys is None:
            keys = [item["key"] for item in CONFIG_SCHEMA if item["key"] not in _READONLY]
        elif isinstance(keys, str):
            keys = [keys]
        reset_keys = []
        for key in keys:
            if key not in _SCHEMA_INDEX or key in _READONLY:
                continue
            store.hdel(CONFIG_HASH_KEY, key)
            reset_keys.append(key)
        try:
            if store.exists(CONFIG_HASH_KEY):
                store.hset(CONFIG_META_KEY, mapping={"updated_at": _now(), "updated_by": str(updated_by)})
        except Exception:
            pass
        self._invalidate_cache()
        return reset_keys

    # ------------------------------------------------------------------ #
    # 元数据（管理后台）
    # ------------------------------------------------------------------ #
    def describe(self):
        """返回配置元数据 + 当前值，供管理后台渲染表单。"""
        groups = []
        bucket = {}
        for item in CONFIG_SCHEMA:
            group = item.get("group", "other")
            if group not in bucket:
                bucket[group] = {
                    "group": group,
                    "label": GROUP_LABELS.get(group, group),
                    "items": [],
                }
                groups.append(bucket[group])
            key = item["key"]
            try:
                value = self.get(key)
            except Exception:
                value = _default_value(key)
            if key in _SECRET:
                value = "******"
            entry = {
                "key": key,
                "label": item.get("label", key),
                "type": item.get("type", "string"),
                "value": value,
                "default": "******" if key in _SECRET else _default_value(key),
                "description": item.get("description", ""),
                "editable": key not in _READONLY,
                "restart_required": key in _RESTART_REQUIRED,
                "min": item.get("min"),
                "max": item.get("max"),
                "options": item.get("options"),
                "unit": item.get("unit", ""),
                "source": self.get_source(key),
            }
            bucket[group]["items"].append(entry)
        meta = {}
        try:
            store = self.store
            if store.available:
                meta = store.hgetall(CONFIG_META_KEY) or {}
        except Exception:
            meta = {}
        return {"groups": groups, "updated_at": meta.get("updated_at", ""), "updated_by": meta.get("updated_by", "")}

    # ------------------------------------------------------------------ #
    # 兼容旧属性访问（camelCase）
    # ------------------------------------------------------------------ #
    def __getattr__(self, item):
        key = _ATTRIBUTE_ALIASES.get(item, _to_upper_snake(item))
        if key in _SCHEMA_INDEX:
            return self.get(key)
        raise AttributeError("ConfigHandler 没有属性 %r" % item)

    @property
    def fetchers(self):
        """当前启用的抓取源名称列表（内置源 + 自定义源，可能为空列表）。"""
        try:
            from handler.sourceHandler import SourceHandler
            return SourceHandler().enabled_names() or []
        except Exception as exc:
            logger.warning("读取抓取源失败，回退到内置源列表: %s", exc)
        try:
            from fetcher.sourceMeta import BUILTIN_SOURCE_NAMES
            return list(BUILTIN_SOURCE_NAMES)
        except Exception:
            return []


def _now():
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


if __name__ == '__main__':
    config = ConfigHandler()
    print(config.fetchers)
    print(config.describe()["groups"][0]["items"][0])
