# ProxyPool · 爬虫代理 IP 池（v3.0 管理后台增强版）

基于 [jhao104/proxy_pool](https://github.com/jhao104/proxy_pool) 与 [jin-ting2520/proxy_pool_new](https://github.com/jin-ting2520/proxy_pool_new) 继续维护增强：在原有「抓取 → 校验 → 入池 → 提供 API」的基础上，v3.0 新增**可视化管理后台**、**抓取源可用性检测**、**实时配置**、**指标统计与图表**、**健康检查/Prometheus 指标**等能力。

> 部署运维见 [docs/DEPLOY.md](docs/DEPLOY.md)，项目分析见 [docs/ANALYSIS.md](docs/ANALYSIS.md)，管理 API 契约见 [docs/ADMIN_API.md](docs/ADMIN_API.md)。

---

## 一、v3.0 新增能力

| 能力 | 说明 |
| --- | --- |
| 🖥 可视化管理后台 | `/admin`：深色主题 SPA（概览 / 抓取源 / 实时配置 / 代理浏览 / 运行日志），登录鉴权 + CSRF + 登录限流 |
| 🔍 抓取源可用性检测 | 对每个抓取源真实拉取一次，统计条数/耗时/合法率，支持单源检测、批量检测（带进度）、定时检测、连续失败自动禁用 |
| 🗂 抓取源管理 | 内置源启用/禁用、展示信息与间隔修改；**零代码新增自定义源**（URL + 正则/JSON 解析规则），持久化在 Redis |
| ⚙️ 实时配置 | 配置中心三层优先级（运行期配置 > 环境变量 > setting.py），管理后台修改秒级生效；分组表单 + 校验 + 恢复默认 |
| 📊 可视化图表 | 代理池趋势、代理类型/匿名级别/地区分布、来源产出、源健康状态、抓取/存活检测历史、API 请求趋势、抓取源有效数趋势（自研 Canvas 图表库，零外部依赖） |
| 📈 指标与监控 | `/health` 健康检查、`/metrics` Prometheus 指标、`/stats/` 统计摘要、服务/调度器心跳 |
| 🎛 任务控制 | 管理后台一键「立即抓取 / 立即检测 / 检测抓取源」，通过 Redis 命令通道下发给调度器；重复命令自动去重 |
| 🚀 性能优化 | 检测链路 aiohttp 会话/并发优化、region 查询缓存、Redis 读放大消除（池版本号 + 进程内缓存）、抓取内存峰值降低、queue.join 死锁修复、单源抓取超时保护 |
| 🔐 安全加固 | 管理后台登录/CSRF/IP 白名单/限流、XFF 伪造防护、自定义源 SSRF 防护、可关闭公开写接口、默认密码告警 |
| 🧰 运维 CLI | `python proxyPool.py fetch / check / source-check / config / sources` |

### 相比上游版本的修复/优化（历史）

- 去除 imp 依赖报错；代理地区获取失败；`ProxyValidator` 中 http/https 超时校验代理使用错误；docker 运行时 `start.sh` 缺失
- 随机 User-Agent、代理源更新、`WebRequest.Session`（携带 Cookie）、抓取源自动加载、count 重构、txt 接口、查询参数
- 获取 http 代理匿名级别、抓取代理时可走上游代理、日志文件配置、`proxy_type` 字段、随机 UA 校验、socks4/socks5 抓取与校验
- docker 挂载、count 存活率统计、quickjs 支持 JS 运算、代理采集/检查定时任务重构、asyncio + aiohttp 异步校验（40w 代理 4~5 天 → 约 4 小时）

---

## 二、快速开始

### 1. 源码运行

```bash
git clone https://github.com/jin-ting2520/proxy_pool_new.git
cd proxy_pool_new
pip install -r requirements.txt       # Windows 建议 Python ≤3.12（quickjs 依赖）
cp .env.example .env 2>/dev/null || true

# 准备 Redis（示例）
docker run -d --name redis -p 6379:6379 redis:7-alpine

# 启动 API 服务（含管理后台）
python proxyPool.py server
# 另开终端：启动调度器（抓取/校验/源检测/统计）
python proxyPool.py schedule
```

- API：<http://127.0.0.1:5010>
- 管理后台：<http://127.0.0.1:5010/admin>（默认账号 `admin` / 密码 `admin123`，**请立即修改**）

### 2. Docker Compose（推荐）

```bash
git clone https://github.com/jin-ting2520/proxy_pool_new.git
cd proxy_pool_new
cp .env.example .env          # 修改 REDIS_PASSWORD、ADMIN_PASSWORD、UPSTREAM_PROXIES
docker compose up -d --build
docker compose logs -f
```

### 3. 数据库配置

支持 Redis（默认，也是运行期配置/统计/管理后台的必需项）与 SSDB（仅代理池存取）：

```bash
DB_CONN=redis://:password@127.0.0.1:6379/0
TABLE_NAME=use_proxy
```

---

## 三、配置说明

三层优先级：**管理后台运行期配置 > 环境变量 > `setting.py` 默认值**。管理后台「实时配置」页面按分组展示全部配置项（含说明、默认值、是否需重启、当前来源），支持批量保存与恢复默认。

常用配置（完整列表见 `setting.py` 与后台页面）：

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | admin / admin123 | 管理后台账号密码（生产务必修改） |
| `ADMIN_SESSION_HOURS` | 12 | 登录会话有效期 |
| `ADMIN_ALLOW_IPS` / `ADMIN_TRUST_PROXY_HEADERS` | 空 / false | 后台 IP 白名单；是否信任反代 XFF |
| `PUBLIC_WRITE_ENABLED` | true | 是否允许公开 `/delete`、`/cleardb`（生产建议 false） |
| `HOST` / `PORT` / `SERVER_WORKERS` | 0.0.0.0 / 5010 / 4 | API 监听与 gunicorn 进程数（需重启） |
| `HTTP_URL` / `HTTPS_URL` | httpbin.org/ip | 代理校验目标地址（建议换自建轻量接口） |
| `WORKERS_NUMBER` / `VERIFY_TIMEOUT` | 100 / 10 | 存活检测并发协程数 / 单代理超时 |
| `FETCH_INTERVAL` / `CHECK_INTERVAL` | 480 / 120 分钟 | 抓取 / 存活检测间隔 |
| `FETCH_SOURCE_TIMEOUT` | 180 秒 | 单抓取源本轮最大抓取时长 |
| `MAX_FAIL_COUNT` / `POOL_SIZE_MIN` | 3 / 100 | 剔除阈值 / 低于该值先触发抓取 |
| `USE_PROXY` / `PROXIES` | true / `{}` | 抓取时使用的上游代理（JSON） |
| `SOURCE_CHECK_ENABLED` / `_INTERVAL` / `_TIMEOUT` / `_CONCURRENCY` | true / 180 分钟 / 60 秒 / 3 | 抓取源可用性检测 |
| `SOURCE_AUTO_DISABLE_THRESHOLD` / `SOURCE_MIN_VALID` | 0（不自动禁用） / 1 | 连续失败自动禁用 / 可用判定阈值 |
| `SOURCE_ALLOW_PRIVATE_URL` | false | 是否允许自定义源访问内网（SSRF 防护） |
| `SNAPSHOT_INTERVAL` / `STATS_RETENTION_DAYS` | 5 分钟 / 7 天 | 图表快照间隔 / 统计保留 |
| `ALERT_ENABLED` / `ALERT_WEBHOOK_URL` | false / 空 | Webhook 告警（池子过小 / 源连续失败） |
| `INPUT_LOG_FILE` / `LOG_FILE_SAVE_DATE` / `LOG_LEVEL` | true / 1 / INFO | 日志配置 |

> 需要重启生效：`HOST/PORT/DB_CONN/TABLE_NAME/TIMEZONE/SERVER_WORKERS/LOG_LEVEL`；其余秒级热更新。

---

## 四、管理后台

访问 `http://<host>:5010/admin`，登录后：

1. **概览**：池子总量/累计抓取/源健康/API 请求/CPU/内存/Redis 统计卡；池趋势、类型环形、匿名柱状、地区 Top10、源产出、源状态、抓取/检测历史、API 趋势等图表（时间范围 1h/6h/24h/7d/30d）。
2. **抓取源**：内置 17 个源 + 自定义源列表；状态灯、最近检测、条数/合法数、耗时、成功率、连续失败；启停开关、单源检测、批量检测进度、历史记录、新增/编辑/删除自定义源。
3. **实时配置**：分组表单，类型感知控件（开关/数字/下拉/JSON/密码），脏字段保存、单项与全部恢复默认。
4. **代理浏览**：按类型/匿名/地区/关键字筛选、排序分页、单代理实时检测、删除、清空（输入 CLEAR 确认）、导出 CSV/TXT。
5. **运行日志**：scheduler/checker/fetcher/launcher/api 日志在线查看，支持行数、关键字过滤、自动刷新。

### 自定义抓取源（零代码）

在「抓取源 → 新增」填写：

- `urls`：1~20 个 http(s) 链接（可返回纯文本/JSON）
- `parser=regex`：正则提取，默认 `ip:port` 正则；有捕获组时取前两组拼 `ip:port`
- `parser=json`：`json_path` 如 `data.list`（支持数组下标 `a.b.0`），再对字符串按正则/纯文本提取
- `headers`：自定义请求头（JSON）；`use_proxy`：是否经上游代理访问
- `interval`：该源建议抓取间隔（0=跟随全局）；`enabled`：是否启用

内置源的抓取逻辑由 `fetcher/proxyFetcher.py` 定义，后台仅可修改启用状态/展示信息/间隔；新增内置源需在 `fetcher/sourceMeta.py` 登记元数据。

---

## 五、公共 API

启动后默认 <http://127.0.0.1:5010>，接口保持旧版兼容：

| API | Method | 说明 | 参数 |
| --- | --- | --- | --- |
| `/` | GET | 接口介绍 | None |
| `/get` | GET | 随机获取一个代理（JSON） | `type` `region` `anonymous` |
| `/gettxt` | GET | 随机获取一个代理（ip:port 文本） | 同上 |
| `/pop` | GET | 获取并删除一个代理 | 同上 |
| `/poptxt` | GET | 获取并删除（文本） | 同上 |
| `/all` | GET | 获取所有代理 | 同上 |
| `/alltxt` | GET | 获取所有代理（文本） | 同上 |
| `/count` | GET | 代理数量/类型/来源/存活率 | None |
| `/delete` | GET | 删除代理 | `proxy=host:ip` |
| `/cleardb` | GET | 清空代理池 | None |
| `/stats` | GET | 统计摘要（类型/匿名/地区 Top10/源健康） | None |
| `/health` | GET | 健康检查（Redis/池子/调度器），异常 503 | None |
| `/metrics` | GET | Prometheus 文本指标 | None |
| `/version` | GET | 版本与运行时长 | None |

查询参数（`/get`、`/pop`、`/all` 等）：

| 参数 | 可选值 | 说明 |
| --- | --- | --- |
| `type` | `http` / `httptohttps` / `https` / `socks4` / `socks4tohttps` / `socks5` / `socks5tohttps` | 代理类型 |
| `region` | 中文，如 `香港` | 代理地区 |
| `anonymous` | `0` / `1` / `2` | 透明 / 匿名 / 高匿 |

```python
import requests

def get_proxy():
    return requests.get("http://127.0.0.1:5010/get/").json()

def delete_proxy(proxy):
    requests.get("http://127.0.0.1:5010/delete/?proxy={}".format(proxy))

retry_count = 5
while retry_count > 0:
    proxy = get_proxy().get("proxy")
    if not proxy:
        break
    try:
        html = requests.get("http://example.com", proxies={"http": "http://{}".format(proxy)}, timeout=5)
        break
    except Exception:
        delete_proxy(proxy)
        retry_count -= 1
```

管理后台接口（`/admin/api/*`，登录态 + CSRF）见 [docs/ADMIN_API.md](docs/ADMIN_API.md)。

---

## 六、运维 CLI

```bash
python proxyPool.py server          # API 服务（含管理后台）
python proxyPool.py schedule        # 调度器
python proxyPool.py fetch           # 立即抓取一次（调试用）
python proxyPool.py check           # 立即存活检测
python proxyPool.py source-check    # 立即检测抓取源（可 --name 指定）
python proxyPool.py config          # 打印当前生效配置及来源
python proxyPool.py sources         # 打印抓取源及可用性
```

容器内调试：`docker exec -it proxy_pool_new sh`，然后 `cd /proxy-pool-new && python proxyPool.py sources`。

---

## 七、监控接入

```yaml
# prometheus.yml
scrape_configs:
  - job_name: proxy_pool
    static_configs:
      - targets: ['<host>:5010']
```

关键指标：`proxy_pool_size`、`proxy_pool_fetched_total`、`proxy_pool_alive_rate`、`proxy_pool_type_total{type}`、`proxy_pool_source_total{source}`、`proxy_pool_source_check_status{source}`、`proxy_pool_api_requests_total`、`proxy_pool_last_fetch_duration_seconds`、`proxy_pool_scheduler_heartbeat_age_seconds`。

告警：配置 `ALERT_ENABLED=true` + `ALERT_WEBHOOK_URL`，池子低于 `ALERT_POOL_MIN` 或源连续失败达到 `ALERT_SOURCE_FAIL_COUNT` 时推送 JSON（兼容企业微信/钉钉/飞书机器人）。

---

## 八、目录结构

```
api/           公共 API（proxyApi.py）、管理后台 API（adminApi.py）
fetcher/       内置抓取源（proxyFetcher.py）、源元数据（sourceMeta.py）、自定义源抓取器（dynamicFetcher.py）
handler/       配置中心（configHandler.py）、抓取源注册表（sourceHandler.py）、代理 CRUD、鉴权、日志
helper/        调度器、抓取、存活检测、源检测、统计、控制通道、告警、启动器
db/            DB 工厂 + Redis/SSDB 客户端 + 运行时 KV 封装（kvStore.py）
util/          WebRequest、单例、LazyProperty 等工具
templates/     管理后台 HTML（admin.html）
static/admin/  管理后台样式与脚本（admin.css / charts.js / admin.js）
docs/          部署、管理 API 契约、项目分析
test/          测试
```

## 九、测试

```bash
# 兼容旧版的手写测试
python test.py

# 单元/集成测试套件（258 个用例，使用本机 Redis 的 4 号库隔离，运行前请确保 Redis 可用）
python -m unittest discover -s test -p "test_*.py" -v
```

测试覆盖：配置中心、抓取源注册表、抓取源检测、命令通道、统计模块、管理后台 API、公共 API、前端契约、Redis 池缓存、缺陷回归，详见 [test/README.md](test/README.md)。

## 十、License

[MIT](LICENSE)
