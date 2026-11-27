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

VERSION = "3.0.0"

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

# 管理后台登录密码（生产环境务必修改！可用环境变量 ADMIN_PASSWORD 或管理后台实时配置覆盖）
ADMIN_PASSWORD = "admin123"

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
HTTP_URL = "http://httpbin.org/ip"

HTTPS_URL = "https://httpbin.org/ip"

# 抓取代理时使用的代理是否使用代理
USE_PROXY = True
# 抓取代理时使用的代理
PROXIES = {'http': "http://127.0.0.1:7897", 'https': "http://127.0.0.1:7897"}

# 代理验证时的工作协程数量
WORKERS_NUMBER = 100

# 代理验证时超时时间（秒）
VERIFY_TIMEOUT = 10

# 代理抓取最小时间间隔（分钟）
FETCH_INTERVAL = 480

# 单个抓取源的最大抓取时长（秒），超时后放弃该源本次抓取
FETCH_SOURCE_TIMEOUT = 180

# 代理存活检测时间间隔（分钟）
CHECK_INTERVAL = 120

# 近PROXY_CHECK_COUNT次校验中允许的最大失败次数,超过则剔除代理
MAX_FAIL_COUNT = 3

# proxyCheck时代理数量少于POOL_SIZE_MIN触发抓取
POOL_SIZE_MIN = 100

# ############# 抓取源可用性检测 #################
# 是否开启定时抓取源可用性检测
SOURCE_CHECK_ENABLED = True

# 抓取源检测时间间隔（分钟）
SOURCE_CHECK_INTERVAL = 180

# 单个抓取源检测超时时间（秒）
SOURCE_CHECK_TIMEOUT = 60

# 抓取源检测并发数（1-10）
SOURCE_CHECK_CONCURRENCY = 3

# 单源检测最多拉取多少条代理（避免大源耗时过久）
SOURCE_CHECK_MAX_PROXIES = 500

# 至少抓到多少条格式合法的代理才算「可用」
SOURCE_MIN_VALID = 1

# 连续失败多少次后自动禁用该抓取源（0=不自动禁用）
SOURCE_AUTO_DISABLE_THRESHOLD = 0

# ############# proxy attributes #################
# 是否启用代理地域属性
PROXY_REGION = True

# ############# 统计与图表 #################
# 统计数据保留天数（趋势图/历史记录）
STATS_RETENTION_DAYS = 7

# 代理池快照间隔（分钟），用于趋势图
SNAPSHOT_INTERVAL = 5

# 是否记录公共 API 请求统计
API_STATS_ENABLED = True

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
