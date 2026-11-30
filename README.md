# ProxyPool 代理池平台

本仓库基于 [jhao104/proxy_pool](https://github.com/jhao104/proxy_pool) 二次开发并持续维护增强：实现「抓取 → 校验 → 入池 → 提供 API」的完整代理池，并补充可视化管理后台、抓取源配置化、实时配置、代理服务器（网关）、指标监控与代理生命周期可视化。

> 文档：[部署运维](docs/DEPLOY.md) · [管理 API](docs/ADMIN_API.md) · [项目分析](docs/ANALYSIS.md) · [测试说明](test/README.md)

## 功能

- **代理池 API**：`/get`、`/gettxt`、`/pop`、`/poptxt`、`/all` 等接口，支持按类型/地区/匿名级别查询；
- **自动抓取与校验**：28 个内置抓取源可配置，抓取源真实可用性检测、定时存活检测、匿名级别与地区回填；
- **可视化管理后台**：概览、抓取源、实时配置、代理浏览、运行日志、任务控制；
- **代理服务器（网关）**：从有效代理池筛选 HTTP/SOCKS5 上游，延迟测速 + 负载均衡，可自定义端口；支持百度/Google 可用性准入测试、按国家多选过滤候选；
- **可观测性**：`/health`、`/metrics`（Prometheus）、`/stats/`、调度器心跳与 Webhook 告警；
- **配置中心**：运行期配置 > 环境变量 > `setting.py`，后台修改秒级生效；
- **易部署**：Docker Compose + Redis，管理后台登录鉴权与 CSRF 防护。

![管理后台概览](docs/images/admin-dashboard.png)

## 快速开始

### Docker Compose（推荐）

```bash
git clone https://github.com/jin-ting2520/proxy-pool-platform.git
cd proxy-pool-platform
cp .env.example .env          # 修改 REDIS_PASSWORD、ADMIN_PASSWORD 等
docker compose up -d --build
docker compose logs -f
```

- API/门户：`http://<host>:5010/`
- 管理后台：`http://<host>:5010/admin`（默认密码首次启动自动生成，见 `data/initial_admin_password.txt`，请立即修改）

### 源码运行

```bash
pip install -r requirements.txt    # Windows 建议 Python ≤3.12（quickjs 依赖）
cp .env.example .env 2>/dev/null || true
python proxyPool.py server         # API + 管理后台
python proxyPool.py schedule       # 另开终端：调度器
```

默认需要本机 Redis；连接串可通过 `DB_CONN` 配置，例如 `redis://:password@127.0.0.1:6379/0`。

## 代理服务器（网关）

管理后台「代理服务器」页面可启停网关并自定义端口（HTTP `8890-8899`、SOCKS5 `10890-10899`）：

```bash
# HTTP 代理（HTTPS 走 CONNECT）
curl -x http://<host>:8899 https://www.baidu.com
# SOCKS5（远程 DNS）
curl --socks5-hostname <host>:10899 https://www.baidu.com
```

候选必须通过百度/Google 可用性准入测试才进入负载均衡；可按国家多选过滤候选；失败自动切换上游。

## 公共 API

| API | 说明 |
| --- | --- |
| `/get` / `/gettxt` | 随机获取代理（JSON / ip:port 文本） |
| `/pop` / `/poptxt` | 获取并删除一个代理 |
| `/all` / `/alltxt` | 获取所有代理 |
| `/count` | 代理数量、类型、来源、存活率 |
| `/delete?proxy=ip:port` | 删除代理 |
| `/stats` | 匿名/地区 Top10/源健康等统计摘要 |
| `/health` | 健康检查（异常返回 503） |
| `/metrics` | Prometheus 指标 |
| `/version` | 版本与运行时长 |

`/get` 等接口支持 `type`（`http,socks5` 逗号多选）、`region`、`anonymous` 参数。完整参数与管理接口见 [docs/ADMIN_API.md](docs/ADMIN_API.md)。

## 常用运维

```bash
python proxyPool.py fetch               # 立即抓取一次
python proxyPool.py check               # 立即存活检测
python proxyPool.py source-check        # 立即检测抓取源
python proxyPool.py region-backfill     # 立即回填地区
python proxyPool.py anonymity-backfill  # 立即回填匿名级别
python proxyPool.py config              # 查看当前配置
python proxyPool.py sources             # 查看抓取源
```

监控：`/metrics` 暴露 `proxy_pool_size`、`proxy_pool_alive_rate`、`proxy_pool_source_total` 等指标，可直接接入 Prometheus。

完整配置项、部署细节、自定义抓取源格式与故障排查见 [docs/DEPLOY.md](docs/DEPLOY.md)。

## 测试

```bash
python test.py
python -m unittest discover -s test -p "test_*.py" -v
```

测试使用本机 Redis 的 4 号库隔离，运行前请确保 Redis 可用。

## 更新记录

- 可视化管理后台、实时配置中心、抓取源配置化与可用性检测；
- 代理池趋势/类型/匿名/地区/源健康/API 请求等图表，代理生命周期可视化；
- 健康检查、Prometheus 指标、调度器心跳与 Webhook 告警；
- 代理服务器（网关）：HTTP/SOCKS5 上游筛选、延迟测速负载均衡、百度/Google 准入测试、国家多选过滤；
- 部署命名统一为 `proxy-pool-platform`，文档持续更新。

## License

[MIT](LICENSE)
