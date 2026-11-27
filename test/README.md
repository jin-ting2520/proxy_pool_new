# ProxyPool v3.0 独立测试套件

本目录下的 `test_*.py` 是 v3.0 升级（管理后台 / 抓取源检测 / 运行期配置 / 统计 / 调度器命令通道 / 健康检查与指标 / Redis 池缓存）的独立测试套件。
所有测试只使用标准库 `unittest` + `unittest.mock` + Flask `test_client`，不需要 pytest，也不访问外部网络。

## 环境要求

- Python 3.13（Windows 本地）或 3.12（Docker/Debian），项目依赖已安装；
- 本机 Redis：**统一使用 4 号库** `redis://127.0.0.1:6379/4`（`pp_test_support.py` 会强制覆盖
  `DB_CONN`，不会碰本地开发实例使用的 0 号库）；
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
```

每个测试前后都会 `FLUSHDB` 4 号库并失效各模块的进程内缓存（ConfigHandler 1.5s 缓存、
SourceHandler 2s 缓存、adminApi 5s 代理缓存、stats API 缓冲），因此用例之间互不污染、可重复运行。

## 运行方式

在项目根目录执行（Windows 下请使用完整 Python 路径，避免 WindowsApps 桩）：

```bash
python -m unittest discover -s test -p "test_*.py" -v
```

> Windows 下如 `python` 指向 WindowsApps 桩，请使用完整解释器路径（如 `C:/Users/<you>/AppData/Local/Programs/Python/Python313/python.exe`）。

注意：`-p "test_*.py"` 只收集本套件新增文件；`test/` 下旧版 `testXxx.py`（无下划线）
不会被收集，也不应修改它们。

运行单个文件示例：

```bash
"<python>" -m unittest discover -s test -p "test_source_checker.py" -v
```

## 测试文件清单

| 文件 | 覆盖内容 |
| --- | --- |
| `pp_test_support.py` | 环境隔离、Redis 4 号库清理、进程内缓存失效、登录/造数辅助（非测试模块） |
| `test_runtime_config.py` | 配置三层优先级（运行期/环境变量/默认值）、set_many 校验（类型/范围/只读/密码脱敏/未知键/原子性）、热更新、reset、describe() 契约、非法 env 回退 |
| `test_source_manager.py` | 17 个内置源完整性（与 sourceMeta/ProxyFetcher 一致）、启用禁用、自定义源 CRUD、重名/非法名称/URL/正则、私网 URL 防护、内置源只读保护、统计清理、enabled_names 语义 |
| `test_source_checker.py` | ok/degraded/fail 判定（0 条/异常/超时/部分数据）、threshold_should_disable、_is_valid_proxy、Stats 聚合（success_rate/consecutive_failures）、批量检测进度与 CheckRunning 互斥、自动禁用阈值 |
| `test_control_channel.py` | 调度器离线 SchedulerOffline、心跳在线入队、同命令去重、poll→running、complete→done/failed、排队过期标记、expire_stale、clear_queue、FIFO |
| `test_stats.py` | 池快照/抓取/检测记录读写、上限裁剪、抓取源聚合、API 缓冲刷写、分钟序列连续补零、心跳 age、health、系统/Redis 信息结构、Redis 不可用降级、垃圾入参不抛异常 |
| `test_admin_api.py` | 未登录 401、登录/限流/IP 白名单/XFF/伪造 Cookie、CSRF 403、overview/charts/sources/config/proxies/logs/actions/health 契约与错误码、配置生效、源 CRUD、CSV BOM/TXT 导出、日志路径穿越与 lines 越界、调度器离线 503、Redis 故障容错 |
| `test_public_api.py` | `/`、`/get`、`/gettxt`、`/pop`、`/all`、`/alltxt`、`/count`、`/stats`、`/delete`、`/cleardb`、`/version`、`/health`、`/metrics`；空池 no proxy；PUBLIC_WRITE_ENABLED 写保护（含管理会话例外）；Redis 故障 503 |
| `test_frontend_contract.py` | 前端引用的 `/admin/api/*` 路径均在 `docs/ADMIN_API.md` 中、无外部 CDN/字体、无 alert/confirm/prompt、资源加载顺序、JS 引用的 DOM id 均存在、PPCharts API、hash 路由、`node --check` 语法检查 |
| `test_proxy_cache.py` | RedisClient 进程内缓存命中（不重复 HVALS）、版本号失效、5 秒 TTL 兜底、get 返回 dict、getAll/getCount/pop/delete/clear/changeTable、多线程并发读 |
| `test_regression_fixes.py` | 回归测试：验证代理发现的缺陷修复（未知配置项 default、非法 env 来源标记、内置源 updated_at、headers CRLF 注入、ReDoS 正则拒绝、私网源解锁、密码修改使旧会话失效、JSON 404、Content-Type 重复 charset、putTotalProxyCount、检测超时降级） |

> 用例总数：258 个；`test_runtime_config.py` 中「未知 key 返回 None」的断言已按 P3-1 修复同步为「返回调用方 default」。

## 已知说明

- 测试全部 mock 抓取器（`SourceHandler.resolve_fetcher`、`proxyApi._validate_proxy`、
  `adminApi.SourceChecker` 等），不会触发真实抓取或外网探测。
- 断言失败信息会给出接口字段/状态码差异，便于对照 `docs/ADMIN_API.md` 定位契约偏差。
- 若在运行测试的同时有其它进程正在写 4 号库，可能出现偶发干扰；本套件假定 4 号库为测试独占。
