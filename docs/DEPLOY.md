# ProxyPool 部署与运维（v3.1）

本文档记录本项目的 Docker 部署方式、管理后台使用、监控接口与常见运维操作。
参考部署形态：Debian 12 + Docker Compose，容器名 `proxy-pool-platform` / `proxy-pool-platform-redis`，API 端口 5010。

## 1. 目录结构（服务器）

```
/opt/proxy_pool_new/            # 源码 + 数据（docker compose 项目目录）
├── .env                        # 部署环境变量（密码/上游代理/端口，勿提交）
├── docker-compose.yml
├── redis-data/                 # Redis 持久化数据（AOF）
├── log/                        # 应用日志（管理后台可在线查看）
├── api/ fetcher/ handler/ helper/ db/ util/ templates/ static/ docs/
```

容器：`proxy-pool-platform`（API + 调度器，端口 5010）、`proxy-pool-platform-redis`（Redis 7，带密码、AOF 持久化）。
`start.sh` 同时拉起 API 与调度器；任一进程退出容器退出并由 `restart: unless-stopped` 拉起。

## 2. 首次部署 / 升级

```bash
cd /opt/proxy_pool_new
cp .env.example .env    # 修改 REDIS_PASSWORD / ADMIN_PASSWORD / UPSTREAM_PROXIES
docker compose up -d --build
docker compose ps
docker compose logs -f --tail=100
```

升级代码（本项目采用 bind mount，代码改动重启容器即生效）：

```bash
cd /opt/proxy_pool_new
tar czf /root/proxy_pool_backups/backup_$(date +%Y%m%d_%H%M%S).tgz --exclude=redis-data --exclude=.git .
# 上传新代码后
docker compose up -d --no-deps proxy_pool
```

> 注意：`.env` 只在容器**重建**时生效；`setting.py` 默认值修改后需重启进程。
> 运行期配置（管理后台「实时配置」）写入 Redis，修改后秒级生效、无需重启。

### 2.1 推送 GitHub 并触发重新部署（推荐流程）

日常修改完成后：**提交 → 推送 GitHub → 服务器拉取并重建容器**，一条命令完成：

```bash
# 本地（脚本位于项目外的 _ops/ 目录，不随仓库发布）
python _ops/push_and_deploy.py -m "feat: 修改说明"
```

脚本流程：
1. 运行单元测试（需要本地 Redis；脚本会尝试自动启动随附的便携版 Redis，`--skip-tests` 可跳过）；
2. `git add -A` → commit → `git push origin main`；
3. SSH 到服务器执行 `/root/redeploy_proxy_pool.sh`：
   - `git fetch origin main` + `git reset --hard origin/main`（`.env`、`redis-data/`、`log/` 均在 .gitignore 中，不会被覆盖）；
   - `docker compose up -d --no-deps --force-recreate proxy_pool`（强制重建应用容器，Redis 容器与数据不动）；
   - 轮询 `http://127.0.0.1:5010/` 直到服务就绪，失败时打印最近日志并返回非 0；
4. 本地轮询线上 `/health` 确认部署成功。

也兼容手动方式：

```bash
git push origin main
ssh root@<服务器IP> "bash /root/redeploy_proxy_pool.sh"   # 服务器上该脚本需先用上述命令创建一次
```

> 推送代码到 GitHub 还会触发仓库自带的 GitHub Actions（构建并发布 Docker 镜像、README 的 GitHub Pages），
> 与服务器部署相互独立；服务器部署不依赖 Actions。

## 3. 配置优先级

```
管理后台运行期配置（Redis proxy_pool:config）
        ↓ 覆盖
环境变量（.env / docker compose environment）
        ↓ 覆盖
setting.py 默认值
```

- `HOST/PORT/DB_CONN/TABLE_NAME/TIMEZONE/SERVER_WORKERS/LOG_LEVEL` 需重启生效；
- 校验地址、抓取间隔、校验协程数、抓取源检测参数、告警等均支持热更新；
- 敏感项（管理密码、数据库连接）接口返回时脱敏；密码等运行期值以明文存 Redis，请限制 Redis 访问。

## 4. 管理后台

- 地址：`http://<服务器IP>:5010/admin`
- 账号密码：`.env` 中 `ADMIN_USERNAME` / `ADMIN_PASSWORD`（首次部署后可在「实时配置」里修改）
- 功能：概览图表、抓取源管理（启用/新增/编辑/删除/单源检测/批量检测）、实时配置、代理浏览/检测/导出、日志查看、手动触发抓取/存活检测
- 安全：会话登录 + CSRF + 登录失败限流 + 可选 IP 白名单；`ADMIN_TRUST_PROXY_HEADERS` 仅在可信反向代理后开启

## 5. 监控与健康检查

| 接口 | 用途 |
| --- | --- |
| `GET /health` | 健康检查：Redis 可用、代理池数量、调度器心跳；失败返回 503 |
| `GET /metrics` | Prometheus 文本指标（池大小/类型/来源/API 请求/任务耗时/源状态等） |
| `GET /stats/` | 代理池统计摘要 JSON |
| `GET /version/` | 版本与运行时长 |

Docker 自带 healthcheck（访问 `/`）。Prometheus 采集示例：

```yaml
scrape_configs:
  - job_name: proxy_pool
    static_configs:
      - targets: ['<服务器IP>:5010']
```

## 6. 调度任务

| 任务 | 默认间隔 | 说明 |
| --- | --- | --- |
| proxy_fetch | 480 分钟 | 抓取全部已启用抓取源，通过格式校验后交给存活检测 |
| proxy_check | 120 分钟 | 代理池存活检测，失败超阈值剔除 |
| proxy_source_check | 180 分钟 | 抓取源可用性检测，可自动禁用连续失败源 |
| pool_snapshot | 5 分钟 | 池快照，供管理后台趋势图 |
| region_backfill | 5 分钟 | 地区回填：批量补齐代理地区（百度→pconline→ip-api batch） |
| anonymity_backfill | 10 分钟 | 匿名级别回填：修复未知/历史字符串数据 |
| heartbeat | 10 秒 | 调度器/服务心跳 |
| control_loop | 3 秒 | 执行管理后台手动下发的命令 |
| config_watch | 15 秒 | 配置热更新（间隔/开关实时生效） |
| maintenance | 6 小时 | 清理过期命令与统计 |

重启后首次任务时间会按上次完成时间延续，不会重启即全量抓取。

## 7. 运维命令

```bash
# 查看状态 / 日志
docker compose ps
docker logs --tail 200 -f proxy-pool-platform
tail -f /opt/proxy_pool_new/log/scheduler.log

# Redis 检查
docker exec -it proxy-pool-platform-redis redis-cli -a "$(grep REDIS_PASSWORD /opt/proxy_pool_new/.env | cut -d= -f2)" \
  dbsize
docker exec -it proxy-pool-platform-redis redis-cli -a "$(grep REDIS_PASSWORD /opt/proxy_pool_new/.env | cut -d= -f2)" \
  hlen use_proxy

# 进入容器调试
docker exec -it proxy-pool-platform sh
cd /proxy-pool-new && python proxyPool.py sources     # 源列表与可用性
cd /proxy-pool-new && python proxyPool.py config      # 当前生效配置
cd /proxy-pool-new && python proxyPool.py source-check # 立即检测（也可用管理后台）
```

## 8. 备份与回滚

- Redis 数据：`/opt/proxy_pool_new/redis-data`（AOF）。备份：`tar czf redis_backup.tgz redis-data`
- 代码/配置备份：见第 2 节；回滚时解压备份并 `docker compose up -d --no-deps proxy_pool`
- 配置误改：管理后台「实时配置」支持单项/全部恢复默认，或 `POST /admin/api/config/reset`

## 9. 安全清单（上线必查）

- [ ] 配置 `ADMIN_PASSWORD` 强密码（v3.2 起未配置时首次启动会自动生成随机密码，见 `data/initial_admin_password.txt`）
- [ ] `PUBLIC_WRITE_ENABLED=false`：关闭公开 `/delete`、`/cleardb`（生产建议）
- [ ] 5010 不建议直接暴露公网；如需暴露，前置 nginx + HTTPS + IP 白名单/基础认证
- [ ] `ADMIN_ALLOW_IPS` 配置管理后台来源 IP（直连时有效；代理后需开 `ADMIN_TRUST_PROXY_HEADERS`）
- [ ] 定期备份 `redis-data/`；日志按天滚动
- [ ] 抓取源只添加可信 URL（默认禁止访问内网地址，防 SSRF）


---

## 容器/镜像更名迁移记录（v3.4.2）

原命名（`proxy_pool_new` 时期）→ 新命名：

| 项目 | 旧 | 新 |
| --- | --- | --- |
| 本地 Compose 镜像 | `proxy_pool_new:latest` | `proxy-pool-platform:latest` |
| 应用容器 | `proxy_pool_new` | `proxy-pool-platform` |
| Redis 容器 | `proxy_pool_redis` | `proxy-pool-platform-redis` |
| Docker Hub 镜像 | `docker.io/ywtm/proxy_pool_new:latest` | `docker.io/ywtm/proxy-pool-platform:latest` |

平滑迁移顺序（已按此执行，服务只出现秒级重建窗口，Redis 数据卷 `./redis-data` 不变）：

1. `docker compose build proxy_pool` 先构建新镜像（旧容器继续运行）；
2. 停止旧应用容器 → `docker compose up -d --no-deps --force-recreate proxy_pool` 创建 `proxy-pool-platform` → 轮询 `/health`（status ok、redis true、version 匹配）与容器 health；
3. `docker compose up -d --no-deps redis` 重建 Redis 为 `proxy-pool-platform-redis` → `redis-cli ping` + 应用 `/health` 恢复检查 + 池子数量核对；
4. 确认新旧容器/镜像清理（旧容器已由 Compose 回收，旧镜像手动删除）；
5. `/root/redeploy_proxy_pool.sh` 已更新为新容器名并加入「容器 health + /health 的 status/redis 双条件」健康等待，后续部署沿用。

> 服务器目录 `/opt/proxy_pool_new`、Compose 项目名、Compose service key（`proxy_pool` / `redis`）保持不变，避免不必要的数据/网络迁移；对外标识已是统一后的名称。


---

## 代理服务器（网关）使用（v3.5）

管理后台「代理服务器」页面开启后，调度器会在容器内监听：

- HTTP 代理：`8899`（可改 8890-8899）
- SOCKS5 代理：`10899`（可改 10890-10899）

```bash
# HTTP 代理（HTTPS 目标走 CONNECT）
curl -x http://<服务器IP>:8899 https://www.baidu.com
# SOCKS5（远程 DNS）
curl --socks5-hostname <服务器IP>:10899 https://www.baidu.com
```

上游代理来源：有效代理池中 HTTP / SOCKS5 类型；每 60 秒测速（延迟/可用性），
按延迟排序并在失败时自动切换候选；测速目标可在页面配置（任一 2xx/3xx 视为可用）。代理服务器页面可配置百度/Google 可用性准入测试：候选必须全部通过才进入**代理网关**的负载均衡；该测试只作用于代理服务器页面/网关候选，默认代理池的抓取、校验与 API 不受影响。

> 安全提示：网关端口是**开放代理**，默认无鉴权。公网部署请通过云安全组/防火墙限制来源 IP，
> 或仅在受信网络内开启；不要长期对全网开放（避免被滥用）。
