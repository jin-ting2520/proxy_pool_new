# ProxyPool 项目分析报告

> **分析对象**：`proxy-pool-platform`（原名 `proxy_pool_new`，免费代理 IP 池平台）
> **代码快照**：2026-11-27（v3.0~v3.1 升级过程中的代码快照，部分行号在后续修复中可能有少量偏移）
> **分析方法**：全量源码只读走查 + 静态度量 + 本机（Windows / Python 3.13）微基准；未修改任何代码、未连接线上服务器、未执行会改数据的命令
> **引用约定**：`文件:行` 基于上述快照；标「待验证」的结论需在服务器侧确认；「本轮」指 2026-11-27 v3.0~v3.1 改造（管理 API 契约见 `docs/ADMIN_API.md`）

---

## 1. 项目定位与总体架构

### 1.1 定位

ProxyPool 是一个**公共免费代理 IP 池**：定时从第三方免费代理站点抓取候选 IP，逐个校验可用性/匿名级别/地域后写入 Redis，再通过 HTTP API 提供随机代理、全量列表、出池删除能力。典型用法见 `README.md:186-211`（取代理→失败→回删）。v3.0.0 目标是在保持公共 API 兼容的前提下补齐**可观测、可运维、可配置**能力：管理后台、抓取源注册与探测、运行时配置中心、指标统计、健康检查、手动任务通道（`docs/ADMIN_API.md:1-13`）。

### 1.2 进程模型（线上 Docker Compose）

| 组件 | 形态 | 证据 |
| --- | --- | --- |
| 容器 `proxy_pool` | 同一容器 **2 个进程**：API 服务 + 调度器；`start.sh` 用后台启动 + 5 秒轮询做简易守护，任一进程退出则容器退出；支持 `PP_ROLE=server|schedule` 单跑 | `start.sh:6-32`、`Dockerfile:23` |
| Web 服务 | Flask + gunicorn：`gthread` 4 进程 × 4 线程，`0.0.0.0:5010`，`timeout=180`，配置化 workers | `api/proxyApi.py:530-540`、`setting.py:40-45` |
| 调度器 | APScheduler `BlockingScheduler` + 3 个线程池（fetch 20 / check 10 / system 5），8 类 interval 任务 | `helper/scheduler.py:360-422` |
| Redis | 官方 `redis` 镜像，`DB_CONN=redis://@proxy_redis:6379/0`（**无密码**） | `docker-compose.yml:13-16` |
| 代码挂载 | 宿主机 bind mount 覆盖镜像内 `/proxy-pool-new` | `docker-compose.yml:6-7`、`Dockerfile:19` |
| 配置入口 | `setting.py` 默认值 < 环境变量 < Redis 运行期配置 | `setting.py:7-12`、`handler/configHandler.py:1-14` |

部署形态（参考）：服务器 Docker Compose 跑 `proxy_pool` + `redis`，bind mount `/opt/proxy_pool_new`，端口 5010，Redis 开启持久化。**仓库内 compose 以实际部署版本为准**（`docker-compose.yml`），不同环境的密码/上游代理等通过 `.env` 注入。

### 1.3 数据流（抓取 → 校验 → 入池 → API）

```
[17 个内置源 + N 个自定义源]
   │ helper/fetch.py: 每源 1 线程并发；只收集 "ip:port -> [来源]" 字符串；单源超时 180s
   ▼
[格式预校验] DoValidator.preValidator → helper/validator.py:IP_REGEX（fetch.py:148-155）
   ▼ 逐条 yield Proxy
[asyncio.Queue] 调度器先把整轮候选全部入队，再启动校验（scheduler.py:74-85）
   ▼
[raw 校验] Checker("raw")=100 协程 × DoValidator.validator
   │ 四类基础校验并发 → 条件依赖校验 → 匿名检测 → 地域查询（均有并发闸门/共享 session）
   ▼
[入池] ProxyHandler.put → Redis hash use_proxy
   ▼
[对外 API] /get /pop /all /delete /cleardb /count /stats /health /metrics（proxyApi.py:204-477）
   ▼
[每 120min 全池复检] 失败累计 > MAX_FAIL_COUNT 删除（scheduler.py:94-119、setting.py:106-112）
```

### 1.4 调度任务

| 任务 | 周期 | 首次触发 | 证据 |
| --- | --- | --- | --- |
| `proxy_fetch` 抓取 | `FETCH_INTERVAL`=480min | **启动后 5 秒** | `scheduler.py:384-387`、`setting.py:100` |
| `proxy_check` 存活检测 | `CHECK_INTERVAL`=120min | +30 分钟 | `scheduler.py:388-391`、`setting.py:106` |
| `proxy_source_check` 源探测 | `SOURCE_CHECK_INTERVAL`=180min | +10 分钟（可开关） | `scheduler.py:392-396`、`setting.py:116-119` |
| `pool_snapshot` 快照/告警 | `SNAPSHOT_INTERVAL`=5min | +30 秒 | `scheduler.py:397-400`、`setting.py:145` |
| `scheduler_heartbeat` 心跳 | `HEARTBEAT_INTERVAL`=10s | +2 秒 | `scheduler.py:401-405`、`setting.py:48` |
| `control_loop` 管理命令 | 3 秒 | +2 秒 | `scheduler.py:406-409`、`helper/control.py:29-30` |
| `config_watch` 配置热更新 / `maintenance` 清理 | 15 秒 / 6 小时 | +5 秒 / +5 分钟 | `scheduler.py:410-418` |

### 1.5 当前线上规模参考

| 指标 | 数值 | 来源/口径 |
| --- | --- | --- |
| 代理池存量 | ~2500 条（文档示例 2515） | 需求说明；`docs/ADMIN_API.md:69-71` |
| 单轮抓取候选 | ~68 万（文档示例 679071） | 需求说明；`docs/ADMIN_API.md:89,119` |
| 内置抓取源 | 代码登记 **17 个**（`freeProxy01`–`16` + `customProxy01`） | `fetcher/sourceMeta.py:17-52`；需求说明称 16 个，差额为 `customProxy01`，线上是否禁用**待验证** |
| Web 进程 | gunicorn 4 workers × 4 threads | `api/proxyApi.py:532-534` |

### 1.6 多进程部署的状态一致性问题

1. **配置缓存各进程一份**：运行期配置在进程内缓存，TTL 1.5s（`handler/configHandler.py:44-45,280-308`），4 个 Web worker + 调度器各读各的、无版本广播；`restart_required` 项（`configHandler.py:48`）改后不重启不生效。
2. **统计缓冲各进程一份**：API 统计进程内缓冲，满 20 条或 10 秒刷 Redis（`helper/stats.py:70-73,816-853`），跨 worker 最终一致但有秒级偏差；`/metrics` 只读到已落盘部分。
3. **登录限流跨进程一致、会话密钥依赖 Redis**：失败计数在 Redis（`handler/adminAuth.py:36,142-153`）；签名密钥优先存 Redis（`adminAuth.py:63-83`），Redis 不可用时退化为进程内随机值 → 多 worker 会话互踢（Redis 正常时无此问题）。
4. **心跳只能证明"至少一个 worker 存活"**：每个 Web worker 各起心跳线程写同一 field（`api/proxyApi.py:177-188`、`helper/stats.py:1046`），后写覆盖。
5. **调度器唯一性无锁、重启状态不连续**：手工再起一个 schedule 会双跑抓取/检测（`scheduler.py:360-422` 无单例锁）；"上次运行时间"仅在内存，重启后 5 秒即全量抓取（`scheduler.py:384-387`）。

---

## 2. 模块清单与职责

### 2.1 入口与部署

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `proxyPool.py` | click CLI | `schedule`/`server`/`fetch`/`check`/`source-check`/`config`/`sources`（`proxyPool.py:38-87`） |
| `helper/launcher.py` | 启动器/自检/运维命令 | 启动前自检并 `sys.exit(1)`（`launcher.py:85-118`）；手动任务、配置/源查看（`launcher.py:37-82`） |
| `setting.py` | 默认配置（180 行） | 分层优先级（`setting.py:7-12`）；v3.0.0 新增 admin/源探测/统计/告警（`39-161`） |
| `start.sh` / `Dockerfile` / `docker-compose.yml` | 容器运行形态 | 双进程 + 简易守护 + `PP_ROLE`（`start.sh:6-32`）；alpine 单阶段镜像（`Dockerfile:1-23`）；compose 无 restart/持久化（`docker-compose.yml:1-16`） |

### 2.2 api/

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `api/proxyApi.py`（545 行，本轮重写） | Flask 应用、公共 API、指标、健康检查 | 注册 admin 蓝图（`proxyApi.py:84`）；请求统计钩子（`118-143`）；公共 API（`204-269`）；`/count` `/stats`（`272-357`）；`/health`（`366-403`）；`/metrics`（`406-477`）；gunicorn 启动（`507-541`） |
| `api/adminApi.py`（1009 行，本轮新增） | 管理后台 REST API（Blueprint `/admin`） | 会话/CSRF 守卫（`adminApi.py:120-145`）、安全响应头（`143-152`）、35+ 端点（`182-1009`），含分页（`763-798`）、导出（`828-855`）、日志白名单（`48-55,958-996`） |

### 2.3 fetcher/

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `fetcher/proxyFetcher.py`（340 行，本轮改） | 17 个内置抓取源（生成器） | 各源独立 URL/翻页/正则/xpath；固定 `sleep`（`73,107,134,158,168,180,190,202,211,230,334`）；`quickjs` 改为可选 + `ast` 降级（`20-52`） |
| `fetcher/sourceMeta.py`（62 行，本轮新增） | 内置源元数据登记 | 17 条（`17-52`），与 `ProxyFetcher` 一一对应；未登记方法启动告警（`api/proxyApi.py:497-504`） |
| `fetcher/dynamicFetcher.py`（211 行，本轮新增） | 自定义源通用抓取器 | regex/json 提取与去重（`87-121,155-211`）；`requests` 直连（`124-152`，`verify=False`、跟随重定向、无大小上限） |

### 2.4 handler/

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `handler/configHandler.py`（608 行，本轮重写） | 配置中心 | 分层读取（`416-434`）、39 项 schema（`83-178`）、校验/写入（`455-501`）、恢复默认（`503-524`）、表单元数据（`529-572`）、camelCase 兼容（`577-581`） |
| `handler/sourceHandler.py`（513 行，本轮新增） | 抓取源注册表 | Redis 存储（`37-38`）、合并视图+2s 缓存（`99-161`）、统计合并（`197-235`）、校验（`263-375`）、CRUD（`380-494`） |
| `handler/adminAuth.py`（245 行，本轮新增） | 管理后台鉴权 | Redis 共享签名密钥（`63-83`）、默认口令告警（`85-94`）、IP 白名单（`96-122`）、登录限流（`124-153`）、登录/会话/CSRF（`166-245`） |
| `handler/proxyHandler.py`（102 行） | 代理 CRUD 门面 | 薄封装 `DbClient`（`24-102`） |
| `handler/logHandler.py`（119 行，本轮改） | 日志（控制台+按天滚动） | `LOG_LEVEL` 配置（`36-61`）、构造默认值（`67-77`）、文件滚动含 utf-8 与保留天数（`79-99`） |

### 2.5 helper/

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `helper/fetch.py`（196 行，本轮重构） | 多线程抓取+汇总+统计 | 只存字符串/来源降内存（`7-12,38-83`）、单源超时（`73-77`）、join 超时（`133-137`）、预校验后逐条 yield（`148-161`）、运行记录（`178-196`） |
| `helper/check.py`（457 行，本轮重构） | 异步校验核心 | 共享 ClientSession+并发闸门（`60-121`）、validator 异常隔离（`167-252`）、地域缓存（`136-160,287-330`）、匿名检测（`331-367`）、`worker`/`Checker`（`369-457`），**`queue.task_done` 移入 finally 修复死锁**（`419-420`） |
| `helper/validator.py`（275 行，本轮改） | validator 注册与实现 | 严格 `IP_REGEX`（`47-52`）、`is_valid_proxy`（`54-61`）、并发闸门（`87-113`）、`_head_via_proxy`+connector（`184-230`） |
| `helper/proxy.py`（190 行，本轮改） | Proxy 值对象 | 构造/来源拆分（`20-27`）、`createFromJson`（`49-61`）、`to_dict`（`119-135`）、`__repr__`（`137`）、`add_source` 去重（`186-190`） |
| `helper/scheduler.py`（450 行，本轮重构） | 调度器 | 8 类任务、interval+热更新+心跳+命令通道（`360-422`）；CLI 单次任务（`428-446`） |
| `helper/sourceChecker.py`（393 行，本轮新增） | 源可用性探测 | 单源检测（`91-157`）、ok/degraded/fail 判定（`146-157`）、自动禁用（`174-203,378-386`）、批量并发+进度（`218-283`）、全局锁+异步（`300-342`） |
| `helper/stats.py`（1319 行，本轮新增） | 指标/心跳/系统信息 | Redis 键（`51-60`）、历史记录（`515-813`）、API 缓冲（`816-953`）、心跳（`1029-1087`）、系统/Redis（`1128-1254`）、健康（`1256-1288`）、清理（`1289-1319`） |
| `helper/control.py`（231 行，本轮新增） | 管理命令通道 | 队列+任务 hash（`29-30`）、入队（`81-108`）、出队/过期（`113-140,176-202`）、完成回写（`142-156`） |
| `helper/alert.py`（100 行，本轮新增） | Webhook 告警 | 池过小/源连续失败，Redis 冷却去重（`27-100`） |

### 2.6 db/ 与 util/

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `db/kvStore.py`（340 行，本轮新增） | Redis 薄封装（新能力共用） | 前缀 `proxy_pool:`（`27`）、连接池单例（`58-96,316-340`）、JSON 语法糖（`143-189`）、列表/集合/ZSet（`224-275`）、分布式锁（`280-291`） |
| `db/redisClient.py`（295 行，本轮重构） | 代理 hash 读写 | **池版本号 `proxy_pool:pool:version` + 进程内只读缓存**（`31-33,39-46,76-135`），写操作 INCR 版本（`97-104`），缓存 TTL 5s 兜底（`33`）；`get/getAll/getCount` 走缓存（`156-260`） |
| `db/dbClient.py`（127 行） | DB 工厂（Redis/SSDB） | URI 解析（`60-69`）、动态导入（`71-88`）、`sys.path.append` 硬编码（`24`） |
| `db/ssdbClient.py`（194 行） | SSDB 实现 | 与 Redis 版功能同步，但无新统计能力（`35-48`） |
| `util/webRequest.py`（213 行，本轮改） | 同步 HTTP 抓取封装 | `raise_on_error` 保留异常语义（`86-116`）、`Session` 复用与 `close`（`156-197`）、失败仍默认空 200 响应并赋回 `self.response`（`108-116`） |
| `util/singleton.py` / `lazyProperty.py` / `six.py` | 元类单例 / 惰性属性 / 兼容层 | 单例忽略 `**kwargs`（`singleton.py:23-26`）；LazyProperty 首次求值后覆盖（`lazyProperty.py:25-31`）；`six.py` 保留 PY2 分支 |

### 2.7 test/

| 文件 | 职责 | 关键点 |
| --- | --- | --- |
| `test.py` | 冒烟入口 | 只串 4 个测试（`test.py:15-18,20-31`） |
| `test/test*.py` | 8 个脚本式测试 | 以 `print` 为主，仅 `testDbClient.py:21-34` 有断言；`testRedisClient.py:16-38`、`testSsdbClient.py:16-39` 依赖真实 DB 且未被入口引用 |

---

## 3. 数据模型

### 3.1 Redis 键（业务键 + 本轮新增键；新键前缀 `proxy_pool:` 见 `db/kvStore.py:27`）

| 键 | 类型 | 内容 | 证据 |
| --- | --- | --- | --- |
| `use_proxy`（TABLE_NAME） | hash | field=`ip:port`，value=Proxy JSON | `setting.py:80`、`db/redisClient.py:167-175` |
| `proxyCount` | string | 最近一轮抓取计数（total/各源/fetch_time） | `db/redisClient.py:291-295`、`helper/fetch.py:167-176` |
| `proxy_pool:pool:version` | string | 池数据版本号，写操作 INCR | `db/redisClient.py:31,97-104` |
| `proxy_pool:config` / `:config:meta` | hash | 运行期配置 / 更新元信息 | `handler/configHandler.py:41-42` |
| `proxy_pool:sources` / `:source_overrides` | hash | 自定义源 / 内置源覆盖 | `handler/sourceHandler.py:37-38` |
| `proxy_pool:stats:pool` `:fetch` `:check` `:source_check` `:source_run` | list | 快照/运行历史（cap 2000/500/500/1000/200） | `helper/stats.py:52-56` |
| `proxy_pool:source:stats` | hash | 单源最新聚合统计 | `helper/stats.py:57` |
| `proxy_pool:stats:api_total` / `:stats:api_min` | hash | API 累计 / 分钟序列 | `helper/stats.py:58-60` |
| `proxy_pool:heartbeat` | hash | server/scheduler 心跳 | `helper/stats.py:60,1029-1087` |
| `proxy_pool:control:queue` / `:control:tasks` | list/hash | 命令队列 / 任务状态 | `helper/control.py:29-30` |
| `proxy_pool:lock:source_check` / `:source_check:current` | string | 源探测互斥锁 / 进度 | `helper/sourceChecker.py:37-38` |
| `proxy_pool:alert:cooldown` | hash | 告警冷却 | `helper/alert.py:27` |
| `proxy_pool:admin:secret` / `:admin:login_fail:<ip>` / `:admin:last_login` | string/hash | 会话密钥 / 失败计数 / 登录记录 | `handler/adminAuth.py:35-37` |

> `db/kvStore.py:11` 明确运行期能力仅支持 Redis；`DB_CONN=ssdb://` 时配置中心/统计/管理后台降级（`configHandler.py:484-486`）。

### 3.2 Proxy 字段（`helper/proxy.py:18-190`）

| 字段 | 类型 | 含义 | 备注 |
| --- | --- | --- | --- |
| `proxy` | str | `ip:port`，可带 `user:pass@` | hash field 同值 |
| `proxy_type` | list[str] | 通过的协议能力集合 | 取值见 §3.3 |
| `fail_count` | int | 连续失败次数 | 成功一次 -1（`helper/check.py:220-229`） |
| `region` | str | 中文地域（如"浙江省温州市 联通"） | 仅 raw 校验查询（`check.py:225-228`） |
| `anonymous` | int/str | 匿名级别 0/1/2/-1 | 默认 `"非HTTP代理"`（`proxy.py:20`） |
| `source` | str | 多来源 `/` 拼接 | `proxy.py:94-96`，`add_source` 去重（`186-190`） |
| `check_count` | int | 累计检测次数 | |
| `last_status` | bool | 最近一次是否可用 | |
| `last_time` | str | 最近检测时间 | |

序列化 `to_dict/to_json`（`proxy.py:119-135`），反序列化 `createFromJson` 兼容 dict 与 JSON 字符串（`49-61`）。

### 3.3 ProxyType / anonymous 语义

| 值 | 含义 | 证据 |
| --- | --- | --- |
| `http` | HTTP 代理访问 HTTP 站点成功 | `helper/validator.py:231-236` |
| `httptohttps` | HTTP 代理访问 HTTPS（仅 http 成功才检测） | `check.py:195-216` |
| `https` | HTTPS 代理访问 HTTPS | `validator.py:243-248` |
| `socks4` / `socks4tohttps` | SOCKS4 访问 HTTP / HTTPS | `validator.py:249-260` |
| `socks5` / `socks5tohttps` | SOCKS5 访问 HTTP / HTTPS | `validator.py:261-273` |
| `anonymous` | 0 透明 / 1 匿名 / 2 高匿 / -1 检测失败 | `check.py:331-367` |

API 的 `type/anonymous` 参数、`/count` 的类型计数、`/metrics` 的 `proxy_pool_type_total` 均以此为枚举（`api/proxyApi.py:194-201,292-306,427-430`）。

---

## 4. 配置项清单与来源

- 优先级：**运行期配置（Redis）> 环境变量 > `setting.py`（`setting.py:7-12`、`configHandler.py:416-434`）**。
- 39 项配置由 `CONFIG_SCHEMA` 统一定义（`configHandler.py:83-178`），含 `type/min/max/group/description`，驱动后台表单与校验。
- 只读 `{DB_CONN, TABLE_NAME, HOST, PORT}`（`configHandler.py:51`）；需重启 `{HOST, PORT, DB_CONN, TABLE_NAME, TIMEZONE, SERVER_WORKERS}`（`48`）；脱敏 `{ADMIN_PASSWORD, DB_CONN}`（`54`）。
- 写路径：整体校验→HSET→meta→清缓存（`455-501`）；密码回显 `******`、提交 `******` 视为未改（`473-474,547-548`）；42 个 camelCase 旧属性名兼容（`191-235,577-581`）。

| 分组 | 配置项（默认值） | 证据 |
| --- | --- | --- |
| server | `HOST`(0.0.0.0)/`PORT`(5010)/`SERVER_WORKERS`(4)/`HEARTBEAT_INTERVAL`(10) | `setting.py:40-48` |
| admin | `ADMIN_ENABLED`(True)/`ADMIN_USERNAME`(admin)/`ADMIN_PASSWORD`(**admin123**)/`ADMIN_SESSION_HOURS`(12)/`ADMIN_LOGIN_MAX_ATTEMPTS`(5)/`ADMIN_LOGIN_LOCK_SECONDS`(60)/`ADMIN_ALLOW_IPS`("") | `setting.py:52-70` |
| DB | `DB_CONN`(`redis://:pwd@127.0.0.1:6379/0`)/`TABLE_NAME`(use_proxy) | `setting.py:77-80` |
| validator | `HTTP_URL/HTTPS_URL`(httpbin.org/ip)/`WORKERS_NUMBER`(100)/`VERIFY_TIMEOUT`(10)/`PROXY_REGION`(True)/`USE_PROXY`(True)/`PROXIES`(127.0.0.1:7897) | `setting.py:84-94,138` |
| fetch | `FETCH_INTERVAL`(480)/`FETCH_SOURCE_TIMEOUT`(180)/`CHECK_INTERVAL`(120)/`MAX_FAIL_COUNT`(3)/`POOL_SIZE_MIN`(100) | `setting.py:100-112` |
| source-check | `SOURCE_CHECK_ENABLED`(True)/`INTERVAL`(180)/`TIMEOUT`(60)/`CONCURRENCY`(3)/`MAX_PROXIES`(500)/`MIN_VALID`(1)/`AUTO_DISABLE_THRESHOLD`(0) | `setting.py:116-134` |
| stats | `STATS_RETENTION_DAYS`(7)/`SNAPSHOT_INTERVAL`(5)/`API_STATS_ENABLED`(True) | `setting.py:142-148` |
| alert | `ALERT_ENABLED`(**False**)/`WEBHOOK_URL`("")/`POOL_MIN`(50)/`SOURCE_FAIL_COUNT`(3) | `setting.py:152-161` |
| scheduler/log | `TIMEZONE`/`INPUT_LOG_FILE`/`LOG_FILE_SAVE_DATE`/`LOG_LEVEL` | `setting.py:172-180` |

环境变量与配置项同名（`configHandler.py:426-430`）；额外支持 `SECRET_KEY`/`ADMIN_SECRET_KEY` 覆盖会话密钥（`adminAuth.py:67-69`）。硬编码残留：抓取源 URL/翻页/`sleep`（`fetcher/proxyFetcher.py` 全文）、校验常量（`validator.py:30-92`）、gunicorn 参数（`proxyApi.py:533-539`）。

---

## 5. 已发现的缺陷与风险

> 分级：**P0** 影响线上可用性/安全边界须立即处理；**P1** 明确会造成故障/性能/安全问题应尽快排期；**P2** 可维护性/正确性瑕疵。基线已在本轮修复的问题集中列在 §6.1，本章只列**快照时仍存在**的问题。

### 5.1 P0

**P0-1【安全】公共 API 完全无鉴权，且清空/删除是 GET 接口**
- 证据：公共路由无鉴权（`api/proxyApi.py:204-269`）；`/cleardb/`、`/delete/` 仅 GET（`257-269`）；监听 `0.0.0.0:5010`（`setting.py:40`）且 compose 映射宿主（`docker-compose.yml:8-9`）。
- 触发/影响：任何能访问 5010 的主机 `GET /cleardb/` 即可清空约 2500 条代理，`GET /all/` 拖库、`GET /pop/` 无限消耗，也可被 `<img>` 等 GET 请求构造 CSRF；本轮管理后台鉴权（`adminApi.py:120-145`）**未覆盖**公共 API。

**P0-2【稳定性】存活校验依赖单一外部地址 `httpbin.org`，外部故障会误杀全池**
- 证据：默认 `HTTP_URL/HTTPS_URL` = httpbin.org/ip（`setting.py:84-86`）；所有校验与匿名检测均访问该地址（`helper/validator.py:202-273`、`helper/check.py:343,331-367`）；失败即 `fail_count+1`，超 `MAX_FAIL_COUNT=3` 删除（`setting.py:109`、`check.py:405-414`）；检测周期 120 分钟（`setting.py:106`）。
- 触发/影响：httpbin 被墙/超时/限流并持续 ≥3 个检测周期（约 6 小时）→ 全池被判死删除、抓取补不上量而池归零；URL 已运行期可改（`configHandler.py:129-132`），但默认值未变、无多目标 failover。

**P0-3【安全】默认管理口令 `admin123` + 管理后台默认开启 + 与公共 API 同端口明文 HTTP**（v3.2 已修复默认口令：首次启动自动生成随机密码）
- 证据/影响：`ADMIN_PASSWORD="admin123"`（`setting.py:58`）、`ADMIN_ENABLED=True`（`52`）、`/admin` 与公共 API 同 Flask 应用且无 TLS（`proxyApi.py:84`），仅有启动告警（`adminAuth.py:85-94`）→ 登录后可清池（`adminApi.py:812-825`）、改配置、加恶意源（配合 P1-5）、读全量代理与日志（`adminApi.py:956-995`）；默认值与文档示例一致（`docs/ADMIN_API.md:223`）。

**P0-4【安全】无条件信任 `X-Forwarded-For`，可绕过登录限流与 IP 白名单**
- 证据/影响：`AdminAuth.client_ip` 只要存在 XFF 就取第一段（`adminAuth.py:96-100`），白名单（`102-122`）与失败锁定（`124-153`）都基于它；5010 直连公网时无前置反代剥离该头 → 每次请求伪造不同 XFF 即可绕过 `5 次/IP` 限流（配合 P0-3 可无限尝试）与 `ADMIN_ALLOW_IPS` 白名单，且会话绑定伪造 IP（`adminAuth.py:211-234`）可能误踢正常登录。

**P0-5【容量】单轮 68 万候选全量驻留 + 高并发外连**
- 证据：抓取结果先收集全部候选（`helper/fetch.py:66-70,148-155`）；调度器**先把整轮候选全部放入无界 `asyncio.Queue`，再启动校验**（`scheduler.py:74-85`）；100 协程（`setting.py:94`）。
- 量化/影响：68 万 Proxy 常驻估算 **0.35–0.5 GB**（§9.3）、每候选至少 4 连接 → 单轮 **≥272 万**次外连；调度器 RSS 峰值接近容器内存上限 → OOM kill（叠加 P0-6 无自愈），GC/分配抖动拖慢校验。

**P0-6【可用性】容器无重启策略，进程退出后不会自愈**
- 证据/影响：`start.sh:26-32` 在任一进程退出时结束容器并 `exit 1`（注释称"交给 restart 策略"），但 compose 无 `restart`/healthcheck（`docker-compose.yml:1-16`）→ 调度器 OOM/异常后抓取、检测、源探测、快照、心跳全停，仅 `/health` 反映（`proxyApi.py:391-397`），需人工重启；重启又立即全量抓取（P1-3），形成"崩溃→重启→再崩溃"循环。

### 5.2 P1

**P1-1【性能】Redis 读放大已被缓存消除，但写侧版本号抖动会导致缓存频繁失效**
- 证据：缓存命中需"版本号相同 + 5s TTL"（`db/redisClient.py:31-33,76-135`）；而存活检测每轮对每个存活代理 `put` 一次（`helper/check.py:405-414`）、每次写都 INCR 版本（`redisClient.py:97-104`）→ 检测窗口内（约 2 小时）每隔数秒版本就变，Web worker 的下一次请求仍未命中缓存、重新 `HVALS`+全量 `json.loads`。
- 量化/建议：单次全量解析 **11.2 ms / 559 KB**（2500 条，§9.3），检测窗口内 4 个 worker 反复失效、实际收益低于预期；建议写侧版本号改"批量/时间窗合并递增"（如每 1 秒最多 INCR 一次，或 `put` 后延迟 1s 统一 bump），或缓存改用"版本不变才复用 + 写后本地失效"策略（§6.2-6）。

**P1-2【性能】`/all` 单次约 0.56 MB，无分页/无压缩；`/count` 每次全量重算**
- 证据：`/all/` 直接 jsonify 全池（`proxyApi.py:243-247`）；`_build_count_data` 全量遍历并构造 4 类 Counter（`272-333`），仅 3 秒进程内缓存（`273-277`）。管理后台有分页（`adminApi.py:762-796`），公共 API 没有。

**P1-3【稳定性】重启即全量抓取，无 last_run 持久化**
- 证据：`proxy_fetch` 以 `next_run_time=now+5s` 注册（`scheduler.py:384-387`）、抓取时间不落 Redis。影响：每次发布/重启/扩容触发 68 万级抓取+校验，放大外部请求与内存峰值。

**P1-4【安全】Redis 无鉴权、口令明文，管理口令以明文 JSON 存 Redis**
- 证据：`setting.py:77` 默认 URI 带占位密码；`docker-compose.yml:13` 的 `DB_CONN` **不带密码**；`README.md:144` 演示命令行 `--env DB_CONN=redis://:password@...` 传密码（进 shell history/docker inspect）；运行期配置整体明文 JSON 写 Redis（`configHandler.py:488-489`），其中含 `ADMIN_PASSWORD`；compose 无 appendonly/volume（`docker-compose.yml:14-16`）→ 容器重建丢池。线上"Redis 持久化"与仓库 compose 不一致，**待验证**。

**P1-5【安全】自定义抓取源 SSRF / 资源耗尽**
- 证据/影响：URL 仅校验 http(s) 前缀（`sourceHandler.py:327-345`）、未拦私网/回环/云元数据；抓取端 `requests.get(..., verify=False, allow_redirects=True)` 无响应大小上限（`dynamicFetcher.py:124-152`）→ 可探读内网服务/云元数据、超大响应撑爆调度器，并与 P0-3/0-4 组成"弱口令→SSRF"利用链。

**P1-6【安全/隐私】日志与指标泄漏代理资产**
- 证据：检测/抓取逐条打印代理（`helper/check.py:397-414`、`helper/fetch.py:82-83`）；日志落 `log/`（`logHandler.py:36-46`）且后台可读（`adminApi.py:956-995`，类型白名单无路径穿越）；`/metrics` 公开暴露源名与规模（`proxyApi.py:406-477`）；accesslog 打到 stdout（`proxyApi.py:538`）。

**P1-7【稳定性】自定义源正则/响应无上限（ReDoS）**
- 证据：仅 `re.compile`（`sourceHandler.py:351-358`），对整段响应 `findall` 无长度上限（`dynamicFetcher.py:87-104`）；源探测在 daemon 线程消费，超时只"放弃等待"（`sourceChecker.py:91-122`）→ 线程仍占 CPU；`dynamicFetcher` 每源默认 20 URL × 2 次重试（`dynamicFetcher.py:135`、`sourceHandler.py:333`）。

**P1-8【一致性】多进程缓存/阈值口径不一致**
- 证据：配置 1.5s TTL（`configHandler.py:44-45`）、源注册表 2s TTL（`sourceHandler.py:46`）、后台代理列表 5s 缓存（`adminApi.py:73,233-266`）、API 统计 10s 刷写（`stats.py:70-73`）；`/health` 的池规模来自 3 秒缓存的全量解析（`proxyApi.py:388`），Redis 抖动时可能短暂不一致。

**P1-9【可维护性】测试与 CI 实质缺失**
- 证据：`test.py:15-18` 仅串 4 个 print 型测试；集成测试依赖真实 DB 且未纳入入口；`.travis.yml:3-11` 仍列 Python 2.7–3.11（项目需 3.12）；GitHub workflow 仅构建镜像（`.github/workflows/docker-image.yml:1-36`），不跑测试。本轮新增约 5300 行无自动化保护。

**P1-10【正确性】抓取计数语义与 Prometheus 指标类型不符**
- 证据/影响：`proxyCount` 每轮抓取被覆盖（`redisClient.py:291-295`、`fetch.py:167-176`），`/count` 存活率分母是上一轮候选数（`proxyApi.py:291,325-327`）；`/metrics` 把 `proxy_pool_fetched_total` 声明为 `counter`（`proxyApi.py:424-425`）却写最近一轮值 →"累计抓取 68 万"实为**单轮候选数**，`counter` 值会下降导致 `rate()/increase()` 告警失真。

**P1-11【部署】依赖仅部分锁定、镜像不可复现**
- 证据：`requirements.txt:1-11` 仅 `APScheduler`、`Flask` 有上下界，其余无约束；`docker-compose.yml:15` 用 `image: "redis"`（漂移大版本）；`Dockerfile:1,9-13` 单阶段 alpine、构建期装/卸编译链。

### 5.3 P2（摘要，逐条可查）

| # | 问题 | 证据 | 影响 |
| --- | --- | --- | --- |
| P2-1 | 异常裸奔（`except Exception: pass` 密集）与 `print` 残留 | `adminApi.py` 多处、`adminAuth.py:157-160`、`control.py:212-214`；`proxyFetcher.py:118,340`、`proxyApi.py:501`、`configHandler.py:607-608` | 真实错误被掩盖、绕过日志级别与文件滚动 |
| P2-3 | `quickjs` 执行远程 JS（本轮已改为可选+`ast` 降级，但仍优先执行） | `fetcher/proxyFetcher.py:20-52,289` | 源站投毒时在进程内执行 JS；无 quickjs 时安全降级 |
| P2-4 | `pop` 非原子（随机 GET + HDEL） | `db/redisClient.py:177-207` | 并发 pop 可能返回已删代理；建议 Lua 原子化 |
| P2-5 | SSDB 与 Redis 能力不等价 | `db/kvStore.py:11`、`configHandler.py:484-486` | `DB_CONN=ssdb://` 时配置中心/后台不可用，需文档明确 |
| P2-6 | 单例忽略 kwargs、LazyProperty 无失效 | `util/singleton.py:23-26`、`util/lazyProperty.py:25-31` | 多数据源测试串实例；配置无法主动失效（ConfigHandler 已替代，util 仍被 LogHandler 使用） |
| P2-7 | 每个 worker 各建 Logger/文件 handler | `helper/check.py:369-380`（worker 内建 `LogHandler`） | 100 个 handler 打开同一文件，滚动时竞争 |
| P2-8 | README 与实现不一致 | `README.md:109`（PORT=5000）vs `setting.py:42`（5010）；`README.md:144` 命令行传密码 | 部署误配、密码泄漏 |
| P2-9 | `.env` 未被 `.gitignore` 覆盖 | `.gitignore:1-7` | 未来 `.env` 存密钥会误提交 |
| P2-10 | 会话 Cookie 未显式设置 `Secure/SameSite` | `api/proxyApi.py:507-541` 无 `SESSION_COOKIE_*` 配置；Flask 默认 HttpOnly、无 Secure | 明文 HTTP 下 Cookie 可嗅探/跨站携带；**待验证**部署是否强制 HTTPS |
| P2-11 | `dbClient` 动态导入 + `sys.path.append`；后台示例源数（16）与代码（17）不一致 | `db/dbClient.py:24,84-88`；`docs/ADMIN_API.md:78` vs `fetcher/sourceMeta.py:17-52` | 依赖注入不可测；后台总数展示与实际不符 |

---

## 6. 优化建议

### 6.1 本轮已实现（对照 `docs/ADMIN_API.md`/`docs/INTERNAL_CONTRACTS.md` 与快照代码）

| # | 能力 | 落地证据 | 评价与剩余风险 |
| --- | --- | --- | --- |
| 1 | **Redis 运行时配置中心 + 环境变量/默认值分层** | `configHandler.py:416-434`（分层）、`83-178`（39 项 schema）、`455-501`（校验+写入）、`529-572`（表单元数据）、`setting.py:7-12` | 设计完整（校验/脱敏/重启标记/旧属性兼容）；剩余：明文存 Redis（P1-4）、多进程 TTL（P1-8） |
| 2 | **抓取源注册表 + 动态自定义源（URL+正则/JSON）** | `handler/sourceHandler.py`、`fetcher/sourceMeta.py:17-52`、`fetcher/dynamicFetcher.py:87-121,155-211` | 内置只读、命名冲突、URL/正则校验齐备；剩余：SSRF/ReDoS（P1-5/P1-7） |
| 3 | **抓取源可用性检测（单源/批量/定时/自动禁用）** | `sourceChecker.py:91-157`（检测判定）、`218-283`（并发批量+进度）、`300-342`（锁+异步）、`378-386`（自动禁用）、`scheduler.py:392-396`、`adminApi.py:620-704` | 解决"源失效无感知"；判定是"格式合法条数"非真实可用（§9.2） |
| 4 | **管理后台（登录鉴权+CSRF+限流+白名单+安全头）** | `handler/adminAuth.py:63-245`、`adminApi.py:120-155`、`182-1009`（35+ 端点） | 关键项齐备；剩余：XFF 信任（P0-4）、默认口令（P0-3）、Cookie Secure（P2-10） |
| 5 | **指标统计与心跳** | `helper/stats.py`（1319 行）、`scheduler.py:222-242`、`proxyApi.py:146-188` | 结构完整、Redis 故障降级不抛异常；剩余：阈值口径（P1-8） |
| 6 | **手动任务控制通道** | `helper/control.py:29-214`、`scheduler.py:245-270`、`adminApi.py:893-933` | 解决 Web 进程无法操作调度器；队列无去重、`source_check` 返回"已启动"非结果 |
| 7 | **健康检查 /health 与 /metrics** | `proxyApi.py:366-403`（503 语义）、`406-477`（13 类指标） | 可接探针/Prometheus；剩余：指标语义（P1-10）、无鉴权暴露源名（P1-6）、`/health` 触发全池解析（P1-2） |
| 8 | **公共统计接口 /stats/、/version/** | `proxyApi.py:346-363` | 兼容旧 `/count` 并扩展匿名/地域/存活率/源健康 |
| 9 | **抓取内存与超时优化** | `helper/fetch.py:7-12,66-70,73-77,133-137` | 消除"每候选建 Proxy"与单源卡死；剩余：队列全量预填（P0-5） |
| 10 | **调度器重构（interval+热更新+心跳+维护）** | `scheduler.py:360-422`、`296-337`、`415-418` | 避免任务自续排堆积；剩余：无 last_run（P1-3）、无单例锁（§1.6-5） |
| 11 | **Webhook 告警** | `helper/alert.py:27-100`、`scheduler.py:141-169,208-219` | 默认关闭需运营开启；冷却依赖 Redis |
| 12 | **运维 CLI（fetch/check/source-check/config/sources）** | `proxyPool.py:38-87`、`launcher.py:37-118` | 便于排障；需提示"先停 schedule"（`proxyPool.py:55`） |
| 13 | **Web 服务参数配置化** | `proxyApi.py:530-540`：`SERVER_WORKERS`、`gthread` 4×4、`timeout=180` | 解决管理接口同步检测（最长 60s）被 gunicorn 默认 30s 杀掉的问题；注意内存×线程数 |
| 14 | **检测链路 aiohttp 资源优化** | `check.py:60-121`（共享 direct/anonymous Session + TCPConnector 限制）、`check.py:167-252`（gather 异常按失败处理）、`validator.py:87-113,184-230`（并发闸门+兜底关闭 connector） | 显著降低 session/socket 爆炸；剩余：每候选仍 4+ 连接（P0-5 的根因） |
| 15 | **`queue.join()` 死锁修复** | `check.py:405-420`：`queue.task_done()` 移入 `finally`，"无论成功/失败/异常都归还任务" | 消除 validator 异常导致调度器线程永久阻塞（历史 P0） |
| 16 | **Redis 客户端缓存（读放大）** | `db/redisClient.py:31-33,76-135`：`pool:version` INCR + 进程内只读缓存 + 5s TTL + 加载去重 | 常规请求从 O(N) 降为 O(1)；剩余：写侧版本抖动（P1-1） |
| 17 | **地域查询缓存 + 日志化 + WebRequest 修复** | `check.py:136-160,287-330`（IP 级缓存）/`print`→`logger`；`util/webRequest.py:86-116`（`raise_on_error`）、`156-197`（`Session` 复用+`close`）、失败响应赋回 `self.response` | 减少外网查询与 stdout 污染；下游可感知真实失败且默认行为兼容 |
| 19 | **Proxy 值对象加固 + 抓取器依赖可选化** | `helper/proxy.py:20-27,49-61,94-96,119-137,182-190`；`fetcher/proxyFetcher.py:20-52`（quickjs 缺失时 `ast` 降级） | source 归一化/去重、`__repr__`、dict/str 双兼容；依赖缺失不再导致模块导入失败 |
| 20 | **进程守护与角色拆分** | `start.sh:6-32`：后台双进程 + 5s 看护 + `PP_ROLE` 单跑 + trap 清理 | 配合 compose restart 可实现自愈；当前 compose 未配（P0-6） |
| 21 | **管理后台前端** | `templates/admin.html`、`static/admin/admin.css|admin.js|charts.js`（契约 §0/§9） | 文件已落地，需联调与浏览器自检（**进行中**） |
| 22 | **测试补充** | 契约 §0 由 verifier 新增测试文件 | **进行中**：快照时 `test/` 未新增，§7 缺口仍有效 |

### 6.2 建议后续（按优先级/成本）

1. **【高优/低成本】校验目标去单点**：`HTTP_URL/HTTPS_URL` 支持多目标逗号分隔 + 健康探测自动切换，优先自建轻量 echo 接口。消除 P0-2，成本 1 天。
2. **【高优/中成本】公共 API 安全基线**：`/cleardb`、`/delete` 改 POST + 管理员会话/API Key；`/get /pop /all` 加 Redis 令牌桶限流；`/metrics /health` 仅内网或 Token；部署层加 Caddy/Nginx TLS。消除 P0-1、P1-6，成本 2–3 天。
3. **【高优/低成本】XFF 信任链**：新增 `TRUSTED_PROXIES` 配置，仅 `remote_addr` 命中可信反代才解析 XFF。消除 P0-4，成本 0.5 天。
4. **【高优/中成本】管理口令与会话加固**：口令 `hashlib.scrypt` 加盐哈希存储、首次登录强制改密、`SESSION_COOKIE_SECURE/HTTPONLY/SAMESITE`、失败锁定按"IP+账号"、操作审计（配置/源/清空/删除记录 who+IP+时间）。消除 P0-3、P2-10，成本 2 天。
5. **【高优/低成本】调度器持久化与容器自愈**：`last_run`/`next_run` 落 Redis，启动按 `max(last_run+interval, now+抖动)` 排程；启动抢 Redis 单例锁（`kvStore.acquire_lock` 已有）；compose 加 `restart: unless-stopped` + `healthcheck: /health`。消除 P0-6、P1-3、§1.6-5，成本 1 天。
6. **【高优/中成本】存储与缓存写放大治理**：池版本号改为"写侧合并递增"（如每 1s 最多 INCR 一次）或改用 `HSET` 变更时间戳（`pool:changed_at`）比较；中期以 `ZSET`+`ZRANDMEMBER` 实现 O(1) 随机取、`HLEN` 计数、`HSCAN` 分页 + gzip。消除 P1-1/P1-2，成本 3–5 天。
7. **【高优/低成本】指标语义修复**：`fetched_total` 改真实累计（`HINCRBY`）；"最近一轮"另设键；Prometheus `counter` 只放单调值。消除 P1-10，成本 0.5 天。
8. **【中优/中成本】自定义源 SSRF/ReDoS 防护**：拒绝私网/回环/链路本地/云元数据网段（`ipaddress` 标准库可用）、限制重定向次数、响应大小上限、总时限；正则长度 ≤512 且在受限线程/子进程执行 + 超时中断。消除 P1-5/P1-7，成本 2 天。
9. **【中优/中成本】抓取流水线化与限速**：边抓边校验、队列 `maxsize` 背压、全局令牌桶替代各源 `sleep`（当前固定 sleep 合计约 313s/轮，§9.2）、每源条数/时长预算。消除 P0-5，成本 3–5 天。
10. **【中优/低成本】日志治理**：代理逐条日志降 DEBUG 或按 1/100 采样，INFO 只留汇总；`print` 全替换 logger；容器日志 `max-size/max-file`；日志中 `ip:port` 可脱敏。消除 P1-6，成本 1 天。
11. **【中优/低成本】部署可复现**：`requirements.txt` 全量固定版本；`redis:7.2-alpine`+`requirepass`+`appendonly yes`+named volume；compose 用 `env_file`；多阶段 Dockerfile。消除 P1-4/P1-11，成本 1 天。
12. **【中优/低成本】测试与 CI**：pytest + 进程内 fake store（契约 §1.3 已给 fake 思路）覆盖 config/source/stats/control/auth；按 `docs/ADMIN_API.md` 写契约测试；GitHub Actions 跑 `compileall + pytest`（可加 Redis service）。消除 P1-9，成本 2–3 天并持续投入。
13. **【低优/低成本】代码清理**：删除/标注 `db/ssdbClient.py`、`util/six.py` 的 PY2 分支与过期 `.travis.yml`；`handler/logHandler.py` 改为 `logging.getLogger` 统一配置；`db/dbClient.py` 用显式映射替代 `__import__`。成本 1 天。
14. **【低优/低成本】口径统一**：`/health` 不触发全池解析（读快照或 `HLEN`）、`docs/ADMIN_API.md` 示例源数与代码（17）对齐、README 端口修正。成本 0.5 天。

---

## 7. 测试现状与缺口

| 测试 | 类型 | 覆盖内容 | 缺口 |
| --- | --- | --- | --- |
| `test.py:15-18` | 冒烟入口 | 仅串 4 个模块 | 未覆盖 api/check/fetch/scheduler/sourceChecker/control/stats/adminAuth |
| `test/testConfigHandler.py:19-33`、`testLogHandler.py:18-21` | 脚本 | 配置打印、日志 | 均无断言；不覆盖新配置中心/校验/脱敏 |
| `test/testDbClient.py:18-35` | 单元（有断言） | `parseDbConn` 的 redis/ssdb URI 解析 | 只测解析，不测读写 |
| `test/testProxyClass.py:19-30`、`testProxyValidator.py:18-24` | 脚本 | Proxy 序列化往返、validator 列表 | 均无断言；未覆盖 source 去重/非法输入 |
| `test/testRedisClient.py:16-38` / `testSsdbClient.py:16-39` | 集成（未纳入入口） | put/get/pop/getAll | 依赖真实 DB；不覆盖版本缓存/pop 原子性 |
| `test/testProxyFetcher.py:19-29` | 集成（未纳入入口） | 逐源真实抓取 | 依赖外网，不能进 CI |

- 缺**本轮新增约 5300 行**的测试：`configHandler`（分层/校验/脱敏）、`sourceHandler`（CRUD/覆盖/校验）、`sourceChecker`（判定/自动禁用/锁）、`stats`（缓冲/降级/保留）、`control`（入队/过期/回写）、`adminAuth`（限流/CSRF/白名单）、`dynamicFetcher`（regex/json 提取）、`redisClient` 缓存失效。
- 缺**API 契约测试**（`docs/ADMIN_API.md` 35+ 端点，含 401/403/409/429 分支）与**端到端链路测试**（fake fetcher + 内存 Redis 替身）。
- 缺 CI：`.travis.yml` 已过期（`3-11` 仍含 2.7）；建议 GitHub Actions：`python -m compileall` + `pytest` + 前端 `node --check`。
- 本轮契约已安排 verifier 在 `test/` 下新增测试（`docs/INTERNAL_CONTRACTS.md:15`），**快照时尚未落地**。

---

## 8. 改进路线图

| 阶段 | 目标 | 关键动作 | 验收标准 |
| --- | --- | --- | --- |
| **短期（1–2 周）** | 堵住安全与可用性硬伤 | §6.2-1/2/3/4/5/7 | 危险公共接口不可公网直调；重启不触发全量抓取；`/metrics` 口径正确；无默认口令；容器可自愈 |
| **中期（1–2 月）** | 性能与容量可扩展 | §6.2-6/8/9 | 2500 池 `/get` P99 < 20ms；单轮抓取内存峰值降 50%+；自定义源无法访问私网 |
| **长期（1 季度）** | 工程化与可观测 | §6.2-10/11/12/13/14 + Prometheus/Grafana 看板 | CI 覆盖新增模块 ≥60%；依赖可复现；有 SLO（可用性/池规模/抓取成功率）与告警 |

---

## 9. 附录

### 9.1 API 清单

| 路径 | 方法 | 参数 | 说明 | 证据 |
| --- | --- | --- | --- | --- |
| `/` | GET | - | API 列表 | `proxyApi.py:204-206` |
| `/get/` `/pop/` | GET | `type/region/anonymous` | 随机取一个/取出并删除（JSON） | `209-227` |
| `/gettxt/` `/poptxt/` | GET | 同上 | 同上（`ip:port` 文本） | `216-234` |
| `/refresh/` | GET | - | 兼容占位，不再触发抓取 | `237-240` |
| `/all/` `/alltxt/` | GET | 同上 | 全量代理 JSON/文本 | `243-254` |
| `/delete/` | GET | `proxy` | 删除指定代理（**无鉴权/GET**） | `257-262` |
| `/cleardb/` | GET | - | 清空代理池（**无鉴权/GET**） | `266-269` |
| `/count/` | GET | - | 类型/来源/存活率 | `336-343` |
| `/stats/`、`/version/` | GET | - | 扩展统计（匿名/地域/源健康）、版本/启动时间/uptime **本轮新增** | `346-363` |
| `/health` `/health/` | GET | - | 健康检查（Redis/池/调度器，503 语义）**本轮新增** | `366-403` |
| `/metrics` `/metrics/` | GET | - | Prometheus 文本指标 **本轮新增** | `406-477` |
| `/admin`、`/admin/api/*` | 多 | 见契约 | 管理后台 **本轮新增**（鉴权+CSRF） | `adminApi.py:46,182-1008`、`docs/ADMIN_API.md:16-356` |

管理 API 概览（详见 `docs/ADMIN_API.md`）：**会话** `GET /admin/api/session`、`POST /login|logout`；**概览/图表** `GET /overview`、`GET /charts?range=`；**抓取源** `GET|POST /sources`、`PUT|DELETE /sources/<name>`、`POST /sources/<name>/toggle|test`、`POST /sources/check`、`GET /sources/check/status`、`GET /sources/history`；**配置** `GET|PUT /config`、`POST /config/reset`；**代理** `GET /proxies`、`DELETE /proxies/<proxy>`、`POST /proxies/clear|test`、`GET /proxies/export`；**动作** `POST /actions/<fetch|check|source-check>`、`GET /actions/status`；**日志/健康** `GET /logs`、`GET /health`（`adminApi.py:665-1008`）。CLI：`proxyPool.py fetch|check|source-check|config|sources`（`proxyPool.py:52-87`）。

### 9.2 抓取源清单与可用性评估

内置源（`fetcher/sourceMeta.py:17-52` + `fetcher/proxyFetcher.py:62-334`）：

| 源 | 展示名/分类 | 入口 | 页数×固定 sleep | 走上游代理 | 代码风险点 |
| --- | --- | --- | --- | --- | --- |
| freeProxy01 | 站大爷/国内 | zdaye.com/free | 4 页 ×8s | 否 | 表结构改版即 0 |
| freeProxy02 | FreeProxyList/国外 | free-proxy-list.net | 1 页 | 是 | `proxies[0]` 无兜底（`proxyFetcher.py:76-83`） |
| freeProxy03 | 快代理/国内 | kuaidaili.com | 24 URL ×5s | 否 | 依赖 `fpsList` JS 变量 |
| freeProxy04 | 稻壳代理/国内 | docip.net | 1 页 | 是 | JSON 接口，异常仅 print（`118`） |
| freeProxy05/06 | ProxyList/ProxyListPlus·国外 | proxy-list.org / proxylistplus.com | 16 URL ×2s（9+7） | 是 | base64 解码/正则表解析 |
| freeProxy07/09 | Geonode/FreeProxyListCC·国外 | geonode API / freeproxylist.cc | 各 3 页 ×5s | 是 | JSON API / 正则表解析 |
| freeProxy08 | FreeProxyWorld/国外 | freeproxy.world | 5 页 ×2s | 是 | xpath 表解析 |
| freeProxy10 | ProxyTools/国内 | cn.proxy-tools.com | 8 页 ×5s | 是 | 端口硬编码 80（`199`） |
| freeProxy11 | 小幻代理/国内 | ip.ihuan.me | 2 请求 ×2s | 否 | `xpath[0]` 无兜底（`210`） |
| freeProxy12 | 89免费代理/国内 | 89ip.cn | 5 页 ×3s | 否 | xpath 表解析 |
| freeProxy13 | 齐云代理/国内 | qiyunip.com | 1 页 | 否 | 用 `<th>` 而非 `<td>`（`238`），易失效 |
| freeProxy14 | Proxy5/国外 | proxy5.net | 1 页 | 是 | xpath 表解析 |
| freeProxy15 | ProxyNova/国外 | proxynova.com | 1 页 | 否 | 需执行混淆 JS（`255-293`，quickjs 可选） |
| freeProxy16 | ProxyDB/国外 | proxydb.net | 2 页 POST | 是 | JSON API |
| customProxy01 | 开源列表合集/开源 | 16 个 raw.githubusercontent/proxyscrape 等 | 16 URL ×2s | 是 | 单源产出最大（线上约 67.7 万/轮，`docs/ADMIN_API.md:119`） |

- **固定 sleep 合计**：约 313 秒/轮（按页数与 sleep 逐项求和，不含请求耗时与重试）；源间并发、源内串行，故抓取轮时长≈最慢源（`freeProxy03` 24 URL × 最多 3 次重试 ×(5+5)s ≈ 最坏 12 分钟）。本轮 `FETCH_SOURCE_TIMEOUT=180s`（`setting.py:103`、`fetch.py:73-77,133-137`）兜底。
- **基线可用性评估（旧）**：只能看 `/count` 每源"存活数/上一轮抓取数"，无法区分"源失效（0 条）"与"解析失败/改版（异常被线程吞掉，`fetch.py:78-80`）"，也无时间维度。
- **本轮评估（SourceChecker）**：真实拉取单源（默认 ≤500 条，`setting.py:128`）→ 统计条数/格式合法数/耗时 → `ok`（合法数 ≥ `SOURCE_MIN_VALID`）/`degraded`/`fail`（`sourceChecker.py:146-157`）；聚合成功率/连续失败（`stats.py:609-716`）；连续失败达阈值自动禁用（默认 0=不自动，`sourceChecker.py:378-386`）。**局限**：`valid` 仅格式校验，不代表真实可用；建议抽样前 20 条做真实校验以区分"源挂"与"源只出垃圾"。
- 需求说明"16 源"与代码 17 源差异：`customProxy01` 是否计入/禁用**待验证**（§1.5）。

### 9.3 容量与性能量化（估算口径）

| 指标 | 数值/口径 |
| --- | --- |
| 单条代理 JSON | ~229 字节（9 字段） |
| 2500 条 `HVALS` 载荷 / 解析 | **559 KB / 11.2 ms**（本机单核 Python 3.13；2 vCPU 服务器预计 1.2–2×）—仅缓存未命中时 |
| `/all` 响应体 | ~0.56 MB/次（未压缩） |
| 68 万候选内存 | Proxy 48B + `__dict__` 296B + 代理字符串 ~53B ≈ 451B/条 → **约 292 MiB**；dict 槽位 ~120B/条 → **+65 MiB**；合计峰值 **0.35–0.5 GB**（待线上实测） |
| 每轮外连 | 68 万 × 基础 4 = **≥272 万**；含条件/匿名/地域最多 9 → ≤612 万 |
| 校验吞吐参考 | git `c84a514`："40 万代理 4–5 天 → 重构后 4 小时"（≈28 条/秒）；68 万按同吞吐约 6.7 小时 |
| 日志量 | 基线每候选 1 行（`check.py:397-414`）→ 单轮约 **68 万行 / 60–80 MB**；保留 1 天（`setting.py:178`） |
| Redis 写入 | 存活检测每轮对全池各写 1 次 HSET+INCR（~2500 次/轮）→ 触发 P1-1 |

### 9.4 待验证清单（需服务器侧确认）

1. 线上 `/opt/proxy_pool_new` 的 compose：是否配 `restart`/`healthcheck`/Redis `requirepass`/`appendonly`/volume（仓库 compose 未配）。
2. `ADMIN_PASSWORD` 是否已改、`ADMIN_ALLOW_IPS` 是否启用、5010 是否直接暴露公网（决定 P0-3/P0-4 实际风险）。
3. `HTTP_URL/HTTPS_URL` 线上是否已换自建地址（决定 P0-2 触发概率）。
4. 实际池规模/单轮抓取量/源数量（以 `/stats/`、`/metrics`、`proxy_pool:source:stats` 为准，验证 §1.5）。
5. 调度器进程 RSS 峰值与容器内存上限（验证 P0-5 估算）。
6. 公共 API 实际 QPS 与来源 IP 分布（决定限流/鉴权优先级）。
7. SSDB 是否仍在使用（决定是否可删 `db/ssdbClient.py`）；管理后台前端联调与浏览器自检结果（本轮进行中）。

---

## 10. v3.1 复核补充（2026-11-27 线上实测）

### 10.1 抓取源可用性复核

对 19 个原内置源逐一在服务器（含上游代理）实测后：**8 个已失效/不可静态抓取**——站大爷（WAF JSON 挑战）、free-proxy-list.net（`#raw` textarea 已清空、改付费）、稻壳（TLS EOF/502）、freeproxylist.cc（纯 JS 渲染）、小幻（站点挂起/超时）、proxy5（前端 JS 刷新）、proxydb（POST API 404）、list.proxylistplus（已无可解析数据）。

v3.1 处理：下线以上源；修复快代理（改解析 HTML 表格，但随后出现 JS 反爬挑战，默认停用）；新增/接入 GitHub raw 大列表（TheSpeedX / B4RC0DE-TM / proxifly / monosans / hookzof / vakhov / roosterkid）、ProxyScrape v2、openproxylist.xyz、geonode API、my-proxy.com 等，当前 **19 个内置源全部配置化、实测 16 个可稳定抓取**（staging：17 个启用源 4.1s 抓取 627 条原始代理，单源上限 2000 条，避免超大列表灌入垃圾）。

### 10.2 地区查询失败原因与修复

线上 2358/2376（99.3%）代理地区为「未知或请求失败」，根因：
1. 旧实现只调用 pconline 单源且服务器直连被限流/403；
2. 校验链路对每个新代理实时请求外网，命中率低且拖慢检测；
3. ip-api 直连在服务器被墙，但旧配置把它放在优先且无代理降级。

v3.1：改为「百度开放数据（直连、全中文、0.1s 级）→ pconline（串行限流+503 退避）→ ip-api（经上游代理批量 100 条/请求）」多源降级 + `/24` Redis 缓存 + 定时回填；校验链路只读缓存。staging 实测：**20/20 代理地区 0.58s 全部补全**，批量接口 5 个 IP 0.47s。

### 10.3 匿名级别「未知/非HTTP」根因与修复

线上 `anonymous` 分布：`-1` 2050 条（86.3%）、历史字符串「非HTTP代理」154 条、0/1/2 共 172 条。根因：
1. 旧实现仅在 `http`/`https` 校验通过时调用 `httpbin.org/ip`，socks 代理永远不检测 → 154 条 socks-only 代理保持默认字符串「非HTTP代理」；
2. 回显请求一旦失败（免费代理普遍访问 httpbin 不稳定）就把匿名级别覆盖为 `-1`，即使之前已正确判定；
3. 每次存活检测都重复检测匿名级别，失败率高、耗时大。

v3.1：匿名检测支持 HTTP/SOCKS4/SOCKS5 连接器；回显接口可配置并多端点降级（httpbin /anything 一次返回 origin+headers，其次 /ip、ifconfig.me、ipify）；按 origin 与代理出口 IP、回显请求头判定 0/1/2；失败不覆盖已知值；`ANONYMITY_RECHECK_DAYS` 控制复检；单代理总时间预算 12s；历史字符串统一归一为 `-1` 并由匿名回填任务（30 并发）补齐。staging 对 8 个存活代理实测 5 个成功判定（此前基本无法判定）。

### 10.4 代理类型分类复核

现有类型为「代理协议 + 目标协议」组合，**整体合理**：
- `http`：HTTP 代理 → HTTP 网站；`httptohttps`：同一 HTTP 代理经 CONNECT → HTTPS 网站（免费代理两种能力常同时存在，因此多类型列表是合理的）；
- `https`：TLS 直连代理（客户端与代理之间 TLS），实际极少见，线上统计为 0，文档中已说明其与 `httptohttps` 的区别；
- `socks4/5` 与 `socks4tohttps/socks5tohttps` 同理，依赖基础类型检测结果。

可改进点（未破坏兼容，v3.1 仅文档与查询能力增强）：① 类型命名易混淆，建议前端展示中文化（已在 API 门户/管理后台提供中文说明）；② 支持 `type=http,socks5` 逗号多选，便于按能力族筛选；③ 多类型代理会出现在多个单类型查询结果中，统计口径按「能力计数」而非「代理数」理解。

### 10.5 独立验证发现并已修复的缺陷（v3.1 发布前）

| 级别 | 缺陷 | 修复 |
| --- | --- | --- |
| P1 | 端口正则缺少 4 位段（`[1-5]\d{3}` 后直接跟 3 位段），`8080/8888/9090` 被截成 `808/888/909`，污染代理池 | 统一修正 `fetcher/sourceFetcher.py`、`fetcher/sourceMeta.py`、`fetcher/dynamicFetcher.py`、`helper/sourceChecker.py` 的端口正则为「5 位 → 4 位 → 3 位」降序并加 `(?![0-9])` 边界（与 `helper/validator.py` 一致） |
| P2 | ReDoS 启发式漏判 `(a|a?)+`；`follow.link_regex` 未经 ReDoS/长度校验 | 新增「含交替的捕获组 + 无界量词」规则；`follow.link_regex` 复用 `_validate_regex`，错误字段定位 `follow` |
| P2 | quickjs 存在时 `proxynova` 的 `atob` 表达式直接 eval 失败、无降级 | `_eval_js` 先还原 `atob(...)` 再 eval，失败回退本地字符串拼接解析（实测 `atob("NDcuMjU0LjM=")` → `47.254.3`） |
| P3 | `page_start=0` 被 `or 1` 吞掉 | 显式判断 `None`/空串，0 合法 |
| P3 | `REGION_CACHE_DAYS` 只写不读（Redis 地区缓存永不过期） | 读取时校验写入时间戳，过期忽略 |
| P4 | `API_PORTAL_CUSTOM` 注释示例与校验规则不一致；`Proxy` 构造器未归一化 anonymous | 注释改为 map 形式；构造器统一 `_normalize_anonymous` |

修复后测试套件 **477 用例全部通过**（此前 12 个 skip 的已知缺陷用例自动转为通过）。

### 10.6 v3.1 上线实测数据（2026-11-27 20:44~21:45，服务器 36.151.151.100）

| 指标 | v3.0 现状 | v3.1 上线实测 |
| --- | --- | --- |
| 抓取（17 个启用源） | 单轮 68 万原始代理，耗时约 30+ 分钟 | **9446 条格式合法代理，4.5 秒**（单源限量 400~2000，多 URL 并发） |
| 抓取源可用性 | 9/17 可用，8 个失效 | **17/17 全部 ok**（失效源已下线/替换，新增 12+ 可用源） |
| 地区覆盖率 | 2358/2376 未知（99.3%） | **1739/1739 已知（100%）**，地区回填 0.5s/批（百度直连 + ip-api batch 经代理） |
| 匿名级别已知率 | 172/2376（7.2%）+ 154 条历史字符串 | **687/1739（39.5%）且随每 10 分钟回填任务持续提升**；历史字符串已归一为 -1 |
| 存活检测耗时 | 2707 条 / 287 秒 | **2668 条 / 180 秒**（已分类代理只复检已有类型，约提速 37%） |
| 免费代理存活率 | 0.4%~21% 区间波动 | 单轮抓取 9446 条 → 校验后净增 344 条（约 14% 存活，符合免费代理客观水平） |
| 公共接口 | 仅 JSON 索引 | 根路径可视化 API 门户 + 14 个接口独立开关 + type 多选 + `/docs` |
| 测试 | 258 用例 | **477 用例全部通过**（新增抓取引擎/地区/匿名/门户/模型/CLI/检测优化测试） |

---

## 11. v3.2 更新（2026-11-27）

1. **单源不限量**：`FETCH_MAX_PROXIES_PER_SOURCE` 默认 0，内置源取消单源上限；超大列表源可按源 `max_items` 单独限量。
2. **元数据预填**：抓取源支持 `metadata`（匿名额/地区映射），geonode / proxyscrapeJson / proxiflyJson 等自带 `anonymity`、`country`、`city` 的源可直接预填 `anonymous/region`，入池即标记新鲜时间，减少重复检测。
3. **ip2region xdb 第四降级**：`helper/ip2region.py` 纯 Python 读取 `data/ip2region_v4.xdb`（约 10.6MB），地区链变为 百度 → pconline → ip-api（batch）→ **ip2region xdb**；xdb 离线查询在批量回填时兜底全部剩余代理。
4. **新增抓取源与修复**：修复 ProxyListPlus（列表页第 1 列为国旗，IP/端口在第 2/3 列；同时 XPath 解析器增加「整行文本兜底」防列偏移）；新增 xyzs996、stormsia、ProxyScrape JSON、proxifly JSON，ProxyScrape 升级 v4；内置源共 23 个。
5. **管理后台初始随机密码**：默认不再使用 `admin123`；首次启动自动生成 16 位随机密码，写入运行期配置 + `data/initial_admin_password.txt`（600 权限）+ 启动日志，可用环境变量或后台配置覆盖。
6. **README 界面预览**：新增管理后台与 API 门户演示截图 `docs/images/`。
