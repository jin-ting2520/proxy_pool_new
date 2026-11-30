# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     setting.py
   Description :   配置文件（默认值）

   配置优先级（高 → 低）：
       1. 管理后台/运行期修改（持久化在 Redis 的 proxy_pool:config）
       2. 环境变量（同名，如 FETCH_INTERVAL=120）
       3. 本文件中的默认值
   DB_CONN / TABLE_NAME / HOST / PORT 等启动期配置只支持环境变量或本文件修改，
   修改后需要重启进程。

   Author :        jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2025/5/14: 原版
                   2026/11/27: v3.0.0 新增管理后台、抓取源检测、运行期配置
-------------------------------------------------
"""

BANNER = r"""
****************************************************************
*** ______  ********************* ______ *********** _  ********
*** | ___ \_ ******************** | ___ \ ********* | | ********
*** | |_/ / \__ __   __  _ __   _ | |_/ /___ * ___  | | ********
*** |  __/|  _// _ \ \ \/ /| | | ||  __// _ \ / _ \ | | ********
*** | |   | | | (_) | >  < \ |_| || |  | (_) | (_) || |___  ****
*** \_|   |_|  \___/ /_/\_\ \__  |\_|   \___/ \___/ \_____/ ****
****                       __ / /                          *****
************************* /___ / *******************************
*************************       ********************************
****************************************************************
"""

VERSION = "3.6.11"

# ############### server config ###############
HOST = "0.0.0.0"

PORT = 5010

# gunicorn 工作进程数（仅 Linux/Docker 生效，重启生效）
SERVER_WORKERS = 4

# 服务心跳写入间隔（秒），用于管理后台判断服务/调度器是否在线
HEARTBEAT_INTERVAL = 10

# ############### 管理后台（Admin）配置 ###############
# 是否启用管理后台（/admin）与运行时配置能力
ADMIN_ENABLED = True

# 管理后台登录账号
ADMIN_USERNAME = "admin"

# 管理后台登录密码（v3.2 起默认为空：首次启动自动生成随机密码，
# 保存到 data/initial_admin_password.txt 并打印到启动日志；也可用环境变量 ADMIN_PASSWORD
# 或管理后台「实时配置」指定固定密码覆盖）
ADMIN_PASSWORD = ""

# 登录会话有效期（小时）
ADMIN_SESSION_HOURS = 12

# 同一 IP 连续登录失败多少次后锁定
ADMIN_LOGIN_MAX_ATTEMPTS = 5

# 登录失败锁定时长（秒）
ADMIN_LOGIN_LOCK_SECONDS = 60

# 管理后台 IP 白名单（逗号分隔，例如 "1.2.3.4,10.0.0.0/8"），留空表示不限制
ADMIN_ALLOW_IPS = ""

# 是否信任反向代理传来的 X-Forwarded-For（默认关闭，避免伪造 IP 绕过登录限流/IP 白名单）
ADMIN_TRUST_PROXY_HEADERS = False

# 是否允许自定义抓取源访问内网/本机地址（默认关闭，防止 SSRF）
SOURCE_ALLOW_PRIVATE_URL = False

# 是否允许公开 API 执行写操作（/delete、/cleardb），生产环境建议关闭，
# 关闭后只能通过管理后台删除代理
PUBLIC_WRITE_ENABLED = True

# ############### database config ###################
# db connection uri
# example:
#      Redis: redis://:password@ip:port/db
#      Ssdb:  ssdb://:password@ip:port
DB_CONN = 'redis://:pwd@127.0.0.1:6379/0'

# proxy table name
TABLE_NAME = 'use_proxy'

# ############# proxy validator #################
# 代理验证目标网站
HTTP_URL = "http://www.msftconnecttest.com/connecttest.txt"

HTTPS_URL = "https://www.baidu.com"

# 代理校验目标地址列表（v3.4.0）：按顺序尝试，任一地址返回 2xx/3xx 即视为该代理可用。
# 单一 httpbin 在部分网络/代理下不可达，会导致可用代理被误判失效；这里使用全球可达的轻量地址。
HTTP_CHECK_URLS = [
    "http://www.msftconnecttest.com/connecttest.txt",
    "http://www.baidu.com",
    "http://httpbin.org/ip",
]
HTTPS_CHECK_URLS = [
    "https://www.baidu.com",
    "https://www.microsoft.com",
    "https://httpbin.org/ip",
]

# 抓取代理时使用的代理是否使用代理
USE_PROXY = True
# 抓取代理时使用的代理
PROXIES = {'http': "http://127.0.0.1:7897", 'https': "http://127.0.0.1:7897"}

# 代理验证时的工作协程数量
WORKERS_NUMBER = 100

# 代理验证时超时时间（秒）
VERIFY_TIMEOUT = 10

# 代理抓取最小时间间隔（分钟）；免费代理寿命短，默认 2 小时抓取一次
FETCH_INTERVAL = 120

# 单个抓取源的最大抓取时长（秒），超时后放弃该源本次抓取
FETCH_SOURCE_TIMEOUT = 180

# 单个抓取源内部多个 URL 的并发抓取数（1-20）
FETCH_SOURCE_CONCURRENCY = 5

# 单个抓取源单轮最多保留的代理数（0=不限制；v3.2 起默认不限量）
# 提示：超大列表源（数千~上万条）会显著拉长单轮抓取/检测时间，可按源在管理后台设置 max_items 单独限量
FETCH_MAX_PROXIES_PER_SOURCE = 0

# 是否对已分类代理只复检其已有类型（加快检测），关闭则每次全类型检测
CHECK_USE_EXISTING_TYPES = True

# 代理存活检测时间间隔（分钟）
CHECK_INTERVAL = 120

# 近PROXY_CHECK_COUNT次校验中允许的最大失败次数,超过则剔除代理
MAX_FAIL_COUNT = 3

# proxyCheck 时代理数量少于 POOL_SIZE_MIN 先触发一次抓取（v3.4.0 默认 2000，加快池子恢复）
POOL_SIZE_MIN = 2000

# ############# 代理网关（HTTP / SOCKS5 代理服务器） #################
# 从代理池筛选有效代理作为上游，做延迟测速后做负载均衡，对外提供本地代理端口。
PROXY_SERVER_ENABLED = False
# 端口需落在 Compose 已发布的端口范围内（HTTP 8890-8899 / SOCKS5 10890-10899）
PROXY_SERVER_HTTP_PORT = 8899
PROXY_SERVER_SOCKS5_PORT = 10899
# 负载均衡策略：least_latency / round_robin / random
PROXY_SERVER_STRATEGY = "least_latency"
# 上游测速间隔（秒）与每协议候选上限
PROXY_SERVER_REFRESH_SECONDS = 60
PROXY_SERVER_MAX_CANDIDATES = 100
# 上游测速目标（任一返回 2xx/3xx 即代表代理可用，用于延迟与可用性判断）
PROXY_SERVER_TEST_URLS = [
    "http://www.msftconnecttest.com/connecttest.txt",
    "https://www.microsoft.com",
]
# 搜索引擎可用性准入测试地址：上游代理必须全部通过才进入负载均衡
PROXY_SERVER_SEARCH_TEST_URLS = [
    "https://www.baidu.com",
    "https://www.google.com",
]
# 负载均衡国家筛选（ISO2 数组，空数组 = 全部国家；仅作用于代理服务器候选）
PROXY_SERVER_COUNTRIES = []
# SOCKS5 候选额外 Telegram 可用性测试（可选，默认留空禁用；设为 https://api.telegram.org 可只保留能访问 Telegram 的候选）
PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL = ""

# ############# 抓取源可用性检测 #################
# 是否开启定时抓取源可用性检测
SOURCE_CHECK_ENABLED = True

# 抓取源检测时间间隔（分钟）
SOURCE_CHECK_INTERVAL = 180

# 单个抓取源检测超时时间（秒）
SOURCE_CHECK_TIMEOUT = 60

# 抓取源检测并发数（1-10）
SOURCE_CHECK_CONCURRENCY = 3

# 单源检测最多拉取多少条代理（0=不限量，展示源的真实全量抓取数量；大列表源为纯文本解析，开销很低）
SOURCE_CHECK_MAX_PROXIES = 0

# 至少抓到多少条格式合法的代理才算「可用」
SOURCE_MIN_VALID = 1

# 连续失败多少次后自动禁用该抓取源（0=不自动禁用）
SOURCE_AUTO_DISABLE_THRESHOLD = 0

# ############# proxy attributes #################
# 是否启用代理地域属性
PROXY_REGION = True

# 地区查询服务列表（按顺序降级；type: ip-api / ipinfo / baidu / pconline / custom）
# ip-api 支持 batch（POST 批量，最多 100 条/IP），经上游代理访问时最稳定
REGION_PROVIDERS = [
    # 百度开放数据：服务器直连可用、全中文、0.1s 级（单条）
    {"name": "baidu", "type": "baidu", "enabled": True, "timeout": 6, "via_proxy": False},
    # pconline：直连可用但有限流，需串行 + 间隔
    {"name": "pconline", "type": "pconline", "enabled": True, "timeout": 6, "via_proxy": False},
    # ip-api：直连不可用，经上游代理批量（100 条/请求，0.6s），作为批量回填主力
    {"name": "ip-api", "type": "ip-api", "enabled": True, "lang": "zh-CN", "batch": True,
     "timeout": 8, "via_proxy": True},
    # ip2region xdb 离线库：本地文件查询（约 10.6MB），作为在线服务全部失败后的兜底
    {"name": "ip2region-xdb", "type": "xdb", "enabled": True, "timeout": 1, "via_proxy": False},
]

# ip2region xdb 离线地区库（v3.2 第四降级；文件默认随仓库提供，也可用绝对路径/远端挂载）
REGION_XDB_ENABLED = True
REGION_XDB_PATH = "data/ip2region_v4.xdb"

# 地区查询单次请求超时（秒）
REGION_TIMEOUT = 8

# 地区结果缓存天数（按 IP 段缓存，0=不缓存）
REGION_CACHE_DAYS = 30

# 是否开启地区回填任务（修复历史数据/新入池代理的地区）
REGION_BACKFILL_ENABLED = True

# 地区回填任务间隔（分钟）
REGION_BACKFILL_INTERVAL = 5

# 每轮地区回填处理的代理数量
REGION_BACKFILL_BATCH = 500

# ############# 匿名级别检测 #################
# 匿名检测回显接口（按顺序降级；需返回 JSON，支持 httpbin /anything 或 /ip 格式）
ANONYMITY_URLS = [
    "http://myip.ipip.net",
    "http://checkip.amazonaws.com",
    "http://ipinfo.io/ip",
    "http://members.3322.org/dyndns/getip",
    "http://httpbin.org/anything",
    "http://httpbin.org/ip",
    "http://ifconfig.me/ip",
    "http://api.ipify.org?format=json",
    "http://ip.3322.net",
    "http://ip-api.com/line/?fields=query",
]

# 匿名检测单次请求超时（秒，失败快速切换下一个回显端点）
ANONYMITY_TIMEOUT = 4

# 单个代理匿名检测总时间预算（秒），超时即跳过，避免回填任务被慢代理拖死
ANONYMITY_TOTAL_TIMEOUT = 12

# 已知匿名级别多少天后重新检测（0=每次检测）
ANONYMITY_RECHECK_DAYS = 7

# 是否开启匿名级别回填任务（修复历史"未知/非HTTP代理"数据）
ANONYMITY_BACKFILL_ENABLED = True

# 匿名级别回填任务间隔（分钟）
ANONYMITY_BACKFILL_INTERVAL = 10

# 每轮匿名级别回填处理的代理数量（30 并发，约 4-6 分钟/轮）
ANONYMITY_BACKFILL_BATCH = 600

# ############# 统计与图表 #################
# 统计数据保留天数（趋势图/历史记录）
STATS_RETENTION_DAYS = 7

# 代理池快照间隔（分钟），用于趋势图
SNAPSHOT_INTERVAL = 5

# 是否记录公共 API 请求统计
API_STATS_ENABLED = True

# ############# API 门户（根路径可视化文档） #################
# 是否启用根路径 API 门户（浏览器访问 http://host:5010/ 时显示可视化文档）
API_PORTAL_ENABLED = True
# API 门户标题 / 说明
API_PORTAL_TITLE = "ProxyPool 代理池 API"
API_PORTAL_DESCRIPTION = "免费代理 IP 池：随机获取、全量列表、出池删除、统计与监控。"
# API 门户自定义（JSON 对象，key 为接口路径）：可覆盖接口标题/说明/参数/是否展示，例如
# {"/get": {"label": "获取代理", "description": "随机返回一个可用代理", "params": [...], "enabled": true}}
API_PORTAL_CUSTOM = {}

# ############# 公共 API 开关 #################
# 可按需关闭某些公共接口（关闭后返回 403 {"code": "api_disabled"}）
API_GET_ENABLED = True
API_GETTXT_ENABLED = True
API_POP_ENABLED = True
API_POPTXT_ENABLED = True
API_ALL_ENABLED = True
API_ALLTXT_ENABLED = True
API_COUNT_ENABLED = True
API_STATS_ENDPOINT_ENABLED = True
API_DELETE_ENABLED = True
API_CLEARDB_ENABLED = True
API_REFRESH_ENABLED = True
API_VERSION_ENABLED = True
API_METRICS_ENABLED = True
API_HEALTH_ENABLED = True

# ############# 告警 #################
# 是否启用 Webhook 告警（池子过小 / 抓取源连续失败）
ALERT_ENABLED = False

# 告警 Webhook 地址（POST JSON，兼容企业微信/钉钉/飞书/自建服务）
ALERT_WEBHOOK_URL = ""

# 代理池低于该数量时告警（0=不告警）
ALERT_POOL_MIN = 50

# 抓取源连续失败达到该次数时告警（0=不告警）
ALERT_SOURCE_FAIL_COUNT = 3

# ############# scheduler config #################

# Set the timezone for the scheduler forcely (optional)
# If it is running on a VM, and
#   "ValueError: Timezone offset does not match system offset"
#   was raised during scheduling.
# Please uncomment the following line and set a timezone for the scheduler.
# Otherwise it will detect the timezone from the system automatically.

TIMEZONE = "Asia/Shanghai"

# ############# log config #################
# 是否将日志输出到文件
INPUT_LOG_FILE = True
# 日志文件保存日期
LOG_FILE_SAVE_DATE = 1
# 日志级别（DEBUG/INFO/WARNING/ERROR）
LOG_LEVEL = "INFO"
