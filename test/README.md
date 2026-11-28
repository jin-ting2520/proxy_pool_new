# ProxyPool v3.1 独立测试套件（兼容 v3.0）

本目录下的 `test_*.py` 覆盖 v3.0（管理后台 / 抓取源检测 / 运行期配置 / 统计 / 调度器命令通道 / 健康检查与指标 / Redis 池缓存）与 v3.1（抓取源全配置化 / 七种解析器 / 分页与 follow / 地区与匿名回填 / API 门户与接口开关 / 多类型查询）能力。
所有测试只使用标准库 `unittest` + `unittest.mock` + Flask `test_client`，不需要 pytest，也不访问外部网络（抓取器、requests、aiohttp 会话、地区/匿名服务商全部 mock）。

## 环境要求

- Python 3.13（Windows 本地）或 3.12（Docker/Debian），项目依赖已安装；
- 本机 Redis：**统一使用 4 号库** `redis://127.0.0.1:6379/4`（`pp_test_support.py` 会强制覆盖
  `DB_CONN`，不会碰本地开发实例使用的 0 号库）。若 Redis 未启动，可用便携版：
  `D:/Project/_ops/redis-win/redis-server.exe --port 6379`；
- 可选：`node`（用于 `test_frontend_contract.py` 的 `node --check`；缺失时该用例自动 skip）。

测试模块在导入时会固定以下环境变量（早于任何项目模块导入）：

```
DB_CONN=redis://127.0.0.1:6379/4
ADMIN_PASSWORD=test123456
ADMIN_TRUST_PROXY_HEADERS=False
PUBLIC_WRITE_ENABLED=True
SOURCE_ALLOW_PRIVATE_URL=False
SOURCE_CHECK_ENABLED=false
USE_PROXY=False
INPUT_LOG_FILE=False
API_STATS_ENABLED=True
```

每个测试前后都会 `FLUSHDB` 4 号库并失效各模块的进程内缓存（ConfigHandler 1.5s 缓存、
SourceHandler 2s 缓存、adminApi 5s 代理缓存、RedisClient 池缓存、地区查询进程内缓存、
stats API 缓冲），因此用例之间互不污染、可重复运行。

## 运行方式

在项目根目录执行（Windows 下请使用完整 Python 路径，避免 WindowsApps 桩）：

```bash
"C:/Users/jinting/AppData/Local/Programs/Python/Python313/python.exe" \
  -m unittest discover -s test -p "test_*.py" -v
```

也可以只跑某个文件：

```bash
"<python>" -m unittest discover -s test -p "test_source_fetcher.py" -v
```

注意：`-p "test_*.py"` 只收集本套件新增文件；`test/` 下旧版 `testXxx.py`（无下划线）
不会被收集，也不应修改它们。

> 建议不要与本套件同时运行其它写 4 号库的测试进程；套件假定 4 号库为测试独占。

## 测试文件清单（v3.1）

| 文件 | 覆盖内容 |
| --- | --- |
| `pp_test_support.py` | 环境隔离、Redis 4 号库清理、各模块进程内缓存失效、内置源种子初始化、登录/造数辅助（非测试模块） |
| `test_runtime_config.py` | 配置三层优先级（运行期/环境变量/默认值）、set_many 校验、热更新、reset、describe() 契约；v3.1 新分组 region/anonymity/api 与 14 个接口开关 |
| `test_source_manager.py` | v3.1 内置源种子（19 个、字段完整、种子版本）、内置源全字段编辑/恢复默认/改名保护/删除保护、种子升级（新增/下线清理/用户配置保留/旧覆盖迁移）、自定义源完整字段校验、enabled_names/summary |
| `test_source_fetcher.py` | 七种解析器（regex/base64_regex/json/json_embed/xpath/xpath_js/text）、`{page}`/`{offset}` 分页、follow 二次请求、delay、max_items/limit、请求配置与 GET/POST/响应截断；含已知端口解析缺陷的 expectedFailure |
| `test_source_checker.py` | ok/degraded/fail 判定（0 条/异常/超时/部分数据）、阈值与格式校验、Stats 聚合、批量检测进度与 CheckRunning 互斥、自动禁用阈值 |
| `test_region.py` | baidu/ip-api(batch+single)/ipinfo/pconline/custom 解析、Redis+进程内缓存、resolve_batch 批量优先与失败降级、resolve_single、backfill_regions |
| `test_anonymity.py` | _classify 规则（多 IP/一致/不一致/IPv6/标记头）、_parse_addr、detect_anonymity 多端点冲突取低与类型连接器、失败不覆盖已知值、backfill |
| `test_api_portal.py` | `/` 内容协商（HTML/JSON）、`/docs`、`/api/portal` 结构、门户标题/说明/自定义覆盖/关闭、14 个 `API_*_ENABLED` 开关、`type` 逗号多选 |
| `test_proxy_model.py` | anonymous 默认 -1 与历史字符串归一化、anonymous_time/region_time、to_dict/createFromJson roundtrip、source 拆分去重 |
| `test_check_optimization.py` | CHECK_USE_EXISTING_TYPES 已有类型复检/依赖类型/新代理全检、匿名按天数复检与失败不覆盖、地区只读缓存、queue.join 死锁回归 |
| `test_control_channel.py` | SchedulerOffline、心跳入队、去重、poll/complete/expire_stale；v3.1 新命令（source_check/region_backfill/anonymity_backfill）与调度任务注册/热更新/停用 |
| `test_cli.py` | click CLI 子命令（fetch/check/source-check/region-backfill/anonymity-backfill/sources/config/server/schedule/--version）、launcher 委托、调度器命令执行与失败回写 |
| `test_stats.py` | 池快照/抓取/检测记录、上限裁剪、源检测聚合、API 缓冲与分钟序列、心跳/health、系统信息、Redis 不可用降级 |
| `test_admin_api.py` | 鉴权（401/CSRF/限流/IP 白名单/XFF/伪造 Cookie）、overview/charts/sources/config/proxies/logs/actions/health 契约、内置源全字段编辑与 reset、v3.1 回填 actions、导出、日志穿越防护、Redis 故障容错 |
| `test_public_api.py` | 公共接口兼容性（get/gettxt/pop/all/count/stats/delete/cleardb/version/health/metrics）、空池 no proxy、写开关、Redis 故障 503 |
| `test_frontend_contract.py` | 前端引用的 `/admin/api/*` 均在契约文档中、无外部资源、无 alert/confirm/prompt、DOM id 引用、PPCharts、hash 路由、v3.1 源表单字段/解析器/回填按钮、`node --check` |
| `test_proxy_cache.py` | RedisClient 缓存命中/版本失效/5s TTL、get/getAll/getCount/pop/delete/clear/changeTable、多线程并发读 |
| `test_regression_fixes.py` | v3.0 已修复缺陷回归（未知配置项 default、非法 env 来源、内置源 updated_at、headers CRLF、ReDoS 拒绝、私网源解锁、密码修改会话失效、JSON 404、Content-Type 单一 charset、putTotalProxyCount、检测超时降级） |

> 用例总数 517 个（以实际 `Ran` 输出为准）。其中 12 个用例在检测到 v3.1 已知缺陷时
> 以 `skip` 标记（带缺陷说明），缺陷被修复后会自动转为正常通过（无需改测试）：
> 常见 4 位端口被截断、`page_start=0` 失效、quickjs 存在时 `atob` 无回退、
> ReDoS 启发式漏判、`follow.link_regex` 未校验、`REGION_CACHE_DAYS` 未在读取时生效。

## 已知说明

- 测试全部 mock 抓取器（`SourceHandler.resolve_fetcher`、`fetcher.sourceFetcher._do_request`）、
  地区服务商（`requests.get/post`、`_PROVIDER_SINGLE`）、匿名探测（`_probe`/aiohttp 会话）与
  管理后台检测入口（`_validate_proxy`、`SourceChecker`），不会触发真实抓取或外网探测。
- 断言失败信息会给出接口字段/状态码差异，便于对照 `docs/ADMIN_API.md` 定位契约偏差。
- `_expand_urls` 的 `/24` 地区缓存语义：同一 /24 的 IP 共享一次查询结果（设计如此），
  相关用例使用不同 /24 避免歧义。
