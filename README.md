# ProxyPool · 爬虫代理 IP 池（v3.3.1 管理后台 + 代理生命周期可视化 + 配置化抓取源 + 离线地区库）

本仓库 [jin-ting2520/proxy_pool_new](https://github.com/jin-ting2520/proxy_pool_new) 基于 [jhao104/proxy_pool](https://github.com/jhao104/proxy_pool) 二次开发并持续维护增强：在原有「抓取 → 校验 → 入池 → 提供 API」的基础上，持续补充**可视化管理后台**、**抓取源可用性检测与配置化**、**实时配置**、**指标统计与图表**、**健康检查/Prometheus 指标**、**可视化 API 门户**等能力。

> 部署运维见 [docs/DEPLOY.md](docs/DEPLOY.md)，项目分析见 [docs/ANALYSIS.md](docs/ANALYSIS.md)，管理 API 契约见 [docs/ADMIN_API.md](docs/ADMIN_API.md)。

---

## 一、v3.0 / v3.1 新增能力

| 能力 | 说明 |
| --- | --- |
| 🖥 可视化管理后台 | `/admin`：深色主题 SPA（概览 / 抓取源 / 实时配置 / 代理浏览 / 运行日志），登录鉴权 + CSRF + 登录限流 |
| 🌐 可视化 API 门户 | 浏览器访问根路径 `/`（或 `/docs`）展示 API 文档、实时池状态与**在线试调**；API 客户端访问仍返回 JSON；接口元数据可通过 `API_PORTAL_CUSTOM` 配置 |
| 🔍 抓取源可用性检测 | 对每个抓取源真实拉取一次，统计条数/耗时/合法率，支持单源检测、批量检测（带进度）、定时检测、连续失败自动禁用 |
| 🗂 抓取源全部配置化 | **23 个内置源全部以「URL + 解析规则」配置化**（不再写死代码），可在后台修改 URL/解析/请求头/启停/一键恢复默认；同样支持零代码新增自定义源 |
| ⚙️ 实时配置 | 配置中心三层优先级（运行期配置 > 环境变量 > setting.py），管理后台修改秒级生效；分组表单 + 校验 + 恢复默认 |
| 📊 可视化图表 | 代理池趋势、代理类型/匿名级别/地区分布、来源产出、源健康状态、抓取/存活检测历史、API 请求趋势、抓取源有效数趋势（自研 Canvas 图表库，零外部依赖） |
| 📈 指标与监控 | `/health` 健康检查、`/metrics` Prometheus 指标、`/stats/` 统计摘要、服务/调度器心跳 |
| 🎛 任务控制 | 管理后台一键「立即抓取 / 立即检测 / 检测抓取源 / 地区回填 / 匿名回填」，通过 Redis 命令通道下发给调度器；重复命令自动去重 |
| 🗺 地区与匿名修复 | 地区查询多源降级（百度直连 → pconline 限流 → ip-api 代理批量）+ /24 缓存 + 定时回填；匿名级别支持 HTTP/SOCKS、按天复检、失败不覆盖、历史数据回填 |
| 🚀 性能优化 | 抓取源多 URL 并发/连接复用、单源限量去重；检测链路只复检已有类型、aiohttp 会话/并发优化、地区只读缓存；Redis 读放大消除（池版本号 + 进程内缓存）、queue.join 死锁修复 |
| 🔐 安全加固 | 管理后台登录/CSRF/IP 白名单/限流、XFF 伪造防护、自定义源 SSRF 防护、可关闭公开写接口与单独接口开关、默认密码告警 |
| 🧰 运维 CLI | `python proxyPool.py fetch / check / source-check / region-backfill / anonymity-backfill / config / sources` |

## 界面预览

| 管理后台（概览 / 图表 / 任务控制） | API 门户（可视化文档 + 在线试调） |
| --- | --- |
| ![管理后台概览](docs/images/admin-dashboard.png) | ![API 门户](docs/images/api-portal.png) |

### v3.3.0 更新（2026-11-28）

- **代理生命周期大图**：概览页将「抓取源产出 / 抓取历史 / 检测历史」合并为一张生命周期流转图——顶部列出全部启用抓取源及其绿色产出池，粒子动效展示「抓取 → 格式校验 → 存活代理池 → 存活检测失效 → 清除」的完整链路，中央存活池与灰色失效池实时显示数量，鼠标悬停可查看明细。

### v3.2.4 更新（2026-11-28）

- 概览「最近任务 / 状态」拆分为两张卡：**「调度器状态」**（服务端/调度器/定时任务）与 **「最近运行 / 任务」**（最近抓取/检测/源检测/手动任务，按时间倒序），信息更清晰。

### v3.2.3 更新（2026-11-28）

- **上游代理健康检查与自动降级**：新增 `helper/upstream.py`，对上游代理做带 60 秒缓存的健康探测；上游不可用时：
  - 需要代理的抓取源检测标记为「降级/degraded」（不计入连续失败、不触发自动禁用），直连国内源继续检测；
  - 抓取任务自动跳过需要代理的源，且不用局部结果覆盖全局「累计抓取」计数；
  - 管理后台概览返回 `upstream` 状态，页面显示「上游代理不可用」提示，恢复后自动继续。
- **代理浏览页来源列固定宽度**：超长来源列表改为固定最大宽度 + 省略号，悬停显示完整来源，避免挤压匿名/状态列。

### v3.2.2 更新（2026-11-28）

- **抓取源「立即抓取」**：抓取源列表每行新增「立即抓取」按钮，只抓取该源并校验入池（`POST /admin/api/sources/<name>/fetch`，任务可复用/去重，进度在最近任务中查看）。
- **抓取源列调整**：移除「抓取数量」列，保留「抓取时间」；「数量 / 有效」为全量检测统计（单源检测样本量默认 0=不限量）。
- **最近任务体验**：任务列表按时间倒序持久化；手动抓取超时不再误报「已过期」，改为「后台运行」；调度器重启时自动把中断任务标记失败。

### v3.2 更新（2026-11-27）

- **单源不限量**：`FETCH_MAX_PROXIES_PER_SOURCE` 默认改为 `0`（不限量），内置源也不再设置单源上限；超大列表源可按源设置 `max_items` 单独限量。
- **源元数据预填**：抓取源新增 `metadata` 配置，可从 geonode / proxyscrape / proxifly 等 JSON 源自带的 `anonymity`、`country`、`city` 字段**直接预填代理匿名额与地区**，避免全量重复检测。
- **ip2region 离线地区库（第四降级）**：内置 `data/ip2region_v4.xdb`（约 10.6MB，Apache-2.0），纯 Python 读取，地区查询链为 百度 → pconline → ip-api → **ip2region xdb**（离线兜底，微秒级），可用 `REGION_XDB_ENABLED/REGION_XDB_PATH` 配置。
- **新增可用抓取源**：新增 ProxyListPlus（HTML 表格，修正 IP/端口列）、ProxyScrape v4、xyzs996 校验列表、stormsia、ProxyScrape JSON、proxifly JSON 等，内置源 23 个；XPath 解析器增加「整行文本兜底提取」，列偏移/页面结构微调不再直接归零。
- **管理后台初始随机密码**：不再使用默认 `自动生成的随机密码`；首次启动自动生成 16 位随机密码，写入 `data/initial_admin_password.txt`（600 权限）并打印到启动日志，可用环境变量 `ADMIN_PASSWORD` 或后台「实时配置」覆盖/修改。
- **界面预览**：README 新增管理后台与 API 门户演示截图（`docs/images/`）。

### v3.1 更新（2026-11-27）

- **抓取源全部配置化**：23 个内置源全部改为「URL + 解析规则」配置（与自定义源同一模型），可在管理后台直接修改/启用/恢复默认；新增 7 种解析器（regex / json / json_embed / xpath / xpath_js / base64_regex / text）、多 URL 并发、`{page}`/`{offset}` 分页、二次请求（follow）、单源限量。
- **抓取源按实测重建**：下线失效源（站大爷 WAF、free-proxy-list 付费化、稻壳 TLS 故障、freeproxylist.cc JS 渲染、小幻站点挂起、proxy5 JS、proxydb API 404），新增 GitHub 大列表/ProxyScrape/openproxylist/geonode 等 12+ 个可稳定抓取的源。
- **地区查询修复**：百度（直连、全中文、0.1s 级）→ pconline（串行限流）→ ip-api（经代理 batch 100 条/请求）多源降级 + `/24` 缓存 + 定时回填任务；校验链路不再逐代理外网查询。
- **匿名级别修复**：支持 HTTP/SOCKS4/SOCKS5 检测；回显接口可配置；按 origin 与代理出口 IP、回显请求头判定；失败不再覆盖已知值；历史「未知/非HTTP代理」统一归为 `-1` 并由回填任务补齐。
- **API 门户与接口开关**：根路径浏览器访问为可视化 API 文档（含实时状态与在线试调），每个公共接口可通过 `API_*_ENABLED` 单独开关；`type` 参数支持逗号多选（如 `http,socks5`）。
- **检测优化**：已分类代理默认只复检已有类型（`CHECK_USE_EXISTING_TYPES`）；抓取默认单源限量 2000，避免超大列表灌入垃圾代理。
- **代理类型语义明确**：`http` / `httptohttps` / `https` / `socks4` / `socks4tohttps` / `socks5` / `socks5tohttps` 含义见下文与管理后台 API 门户；`anonymous` 取值为 `0 透明 / 1 匿名 / 2 高匿 / -1 未知`。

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
- 管理后台：<http://127.0.0.1:5010/admin>（默认账号 `admin` / 密码 `自动生成的随机密码`，**请立即修改**）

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
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | admin / 自动生成的随机密码 | 管理后台账号密码（生产务必修改） |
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
| `FETCH_SOURCE_CONCURRENCY` / `FETCH_MAX_PROXIES_PER_SOURCE` | 5 / 0（不限量） | 单源 URL 并发 / 单源单轮保留上限（0=不限量） |
| `SOURCE_CHECK_MAX_PROXIES` | 0（不限量） | 单源检测样本量（0=全量，展示真实抓取数量） |
| `CHECK_USE_EXISTING_TYPES` | true | 已分类代理只复检已有类型（加快检测） |
| `REGION_PROVIDERS` | 百度→pconline→ip-api→ip2region-xdb | 地区查询服务链（JSON，可按顺序/主备/批量/代理配置） |
| `REGION_XDB_ENABLED` / `REGION_XDB_PATH` | true / data/ip2region_v4.xdb | ip2region 离线地区库开关/路径（第四降级） |
| `REGION_TIMEOUT` / `REGION_CACHE_DAYS` | 8 秒 / 30 天 | 地区单次超时 / 缓存天数 |
| `REGION_BACKFILL_ENABLED` / `_INTERVAL` / `_BATCH` | true / 5 分钟 / 500 | 地区回填任务开关/间隔/批量 |
| `ANONYMITY_URLS` | httpbin /anything 等 | 匿名检测回显接口（JSON 数组，按顺序降级） |
| `ANONYMITY_TIMEOUT` / `ANONYMITY_RECHECK_DAYS` | 6 秒 / 7 天 | 匿名检测超时 / 已知级别复检间隔 |
| `ANONYMITY_BACKFILL_ENABLED` / `_INTERVAL` / `_BATCH` | true / 10 分钟 / 60 | 匿名回填任务开关/间隔/批量 |
| `API_PORTAL_ENABLED` / `API_PORTAL_TITLE` / `API_PORTAL_DESCRIPTION` / `API_PORTAL_CUSTOM` | true / ... | API 门户开关/标题/说明/自定义元数据 |
| `API_*_ENABLED` | true | 14 个公共接口独立开关（如 API_GET_ENABLED、API_CLEARDB_ENABLED） |
| `SNAPSHOT_INTERVAL` / `STATS_RETENTION_DAYS` | 5 分钟 / 7 天 | 图表快照间隔 / 统计保留 |
| `ALERT_ENABLED` / `ALERT_WEBHOOK_URL` | false / 空 | Webhook 告警（池子过小 / 源连续失败） |
| `INPUT_LOG_FILE` / `LOG_FILE_SAVE_DATE` / `LOG_LEVEL` | true / 1 / INFO | 日志配置 |

> 需要重启生效：`HOST/PORT/DB_CONN/TABLE_NAME/TIMEZONE/SERVER_WORKERS/LOG_LEVEL`；其余秒级热更新。

---

## 四、管理后台

访问 `http://<host>:5010/admin`，登录后：

1. **概览**：池子总量/累计抓取/源健康/API 请求/CPU/内存/Redis 统计卡；池趋势、类型环形、匿名柱状、地区 Top10、源产出、源状态、抓取/检测历史、API 趋势等图表（时间范围 1h/6h/24h/7d/30d）。
2. **抓取源**：23 个内置源（全部配置化，可编辑 URL/解析规则/请求头等）+ 自定义源；状态灯、最近检测、条数/合法数、耗时、成功率、连续失败；启停开关、单源检测、批量检测进度、历史记录、恢复默认、新增/编辑/删除自定义源。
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

**内置源同样完全可配置**：23 个内置源的默认定义在 `fetcher/sourceMeta.py`（作为种子初始化到 Redis），管理后台可直接编辑 URL、请求方式、Header、分页、解析规则（regex/json/json_embed/xpath/xpath_js/base64_regex/text）、并发与限量等，并可一键「恢复默认」。自定义源与内置源使用同一套配置模型与抓取引擎。

新增/调整内置源只需修改 `fetcher/sourceMeta.py` 的种子并提升 `SOURCE_SEED_VERSION`，升级时自动补充新源、清理已下线源（用户手动改过的源保留用户配置）。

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
| `type` | `http` / `httptohttps` / `https` / `socks4` / `socks4tohttps` / `socks5` / `socks5tohttps`，**支持逗号多选**（如 `http,socks5`） | 代理类型 |
| `region` | 中文，如 `香港` | 代理地区 |
| `anonymous` | `0` / `1` / `2` | 透明 / 匿名 / 高匿（`-1` 表示未知，会由回填任务补齐） |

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

### 可视化 API 门户

- 浏览器访问 `http://<host>:5010/` 或 `/docs` 会看到可视化 API 文档（接口分组、参数说明、在线试调、实时池状态）；
- API 客户端访问 `/` 仍返回 JSON 索引（`portal` 字段指向 `/api/portal` 元数据）；
- 每个公共接口可在管理后台「实时配置 → API 门户与接口开关」中单独启停，关闭后返回 `403 {"code":"api_disabled"}`；
- 门户标题/说明/接口展示可通过 `API_PORTAL_TITLE`、`API_PORTAL_DESCRIPTION`、`API_PORTAL_CUSTOM` 自定义。

---

## 六、运维 CLI

```bash
python proxyPool.py server          # API 服务（含管理后台）
python proxyPool.py schedule        # 调度器
python proxyPool.py fetch           # 立即抓取一次（调试用）
python proxyPool.py check           # 立即存活检测
python proxyPool.py source-check    # 立即检测抓取源（可 --name 指定）
python proxyPool.py region-backfill # 立即回填代理地区（可 --limit）
python proxyPool.py anonymity-backfill # 立即回填匿名级别（可 --limit）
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

# 单元/集成测试套件（514 个用例，使用本机 Redis 的 4 号库隔离，运行前请确保 Redis 可用）
python -m unittest discover -s test -p "test_*.py" -v
```

测试覆盖：配置中心、抓取源注册表、抓取源检测、命令通道、统计模块、管理后台 API、公共 API、前端契约、Redis 池缓存、缺陷回归，详见 [test/README.md](test/README.md)。

## 十、License

[MIT](LICENSE)
