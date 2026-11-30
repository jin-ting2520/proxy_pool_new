# ProxyPool 管理后台 API 契约（v3.6.11；兼容 v3.0/v3.1）

> 本文件是前后端并行开发的**唯一接口契约**。前端（`templates/admin.html` + `static/admin/*`）必须严格按照本契约调用接口；后端实现与本契约保持一致。
>
> 约定：
> - 所有管理接口都在 `/admin` 前缀下；JSON 请求/响应 `Content-Type: application/json; charset=utf-8`。
> - 未匹配的 `/admin/api/*` 路径统一返回 JSON 404 `{"ok": false, "error": "接口不存在", "code": "not_found"}`；方法不允许返回 JSON 405。
> - 除 `POST /admin/api/login`、`GET /admin/api/session` 外，所有 `/admin/api/*` 接口都要求已登录（Cookie 会话），否则返回 **401** `{"ok": false, "error": "未登录", "code": "unauthorized"}`。
> - 所有 **写操作**（POST/PUT/PATCH/DELETE）都必须带请求头 `X-CSRF-Token: <session 返回的 csrf>`，否则返回 **403** `{"ok": false, "error": "CSRF 校验失败", "code": "csrf"}`。
> - 成功响应统一为 `{"ok": true, "data": ...}`（部分写接口额外带 `message` 字符串）。
> - 失败响应统一为 `{"ok": false, "error": "人类可读中文错误", "code": "machine_code", "details": {...可选...}}`，HTTP 状态码 400/401/403/404/409/500。
> - 时间字段统一为本地时间字符串 `"YYYY-MM-DD HH:MM:SS"`；趋势图 X 轴另给 epoch 毫秒字段或 ISO 时间，见具体接口。
> - 服务端已开启 `no-store` 缓存控制，前端无需处理缓存。

---

## 0. 页面与静态资源

| 路径 | 说明 |
| --- | --- |
| `GET /admin` / `GET /admin/` | 管理后台页面（Flask `render_template('admin.html')`） |
| `GET /static/admin/admin.css` | 样式 |
| `GET /static/admin/admin.js` | SPA 逻辑 |
| `GET /static/admin/charts.js` | 纯前端图表库（无外部依赖） |

前端文件职责（只允许创建/修改这 4 个文件）：

```
templates/admin.html          单页应用骨架：登录视图 + 主框架（侧边栏/顶栏）+ 5 个页面容器 + 模态框 + Toast 容器
static/admin/admin.css        深色主题样式（响应式）
static/admin/charts.js        自研 Canvas/SVG 图表库，全局对象 PPCharts（见 §9）
static/admin/admin.js         路由、请求封装、各页面渲染与交互
```

**硬性约束**：纯原生 JS（ES2018+，无构建步骤）；**禁止**引用任何外部 CDN / 字体 / 图片 / npm 包（服务器与用户网络均可能受限），图标用内联 SVG 或 Unicode；所有文案中文；页面首屏不依赖后端以外资源。

---

## 1. 会话 / 登录

### `GET /admin/api/session`
无需登录即可调用。返回当前登录状态与 CSRF token（未登录时 `csrf` 为 `null`，登录成功后返回新 token）。

```json
{"ok": true, "data": {"authenticated": true, "username": "admin", "csrf": "c1a2...", "version": "3.1.0", "expires_in": 43200}}
```

### `POST /admin/api/login`
```json
{"username": "admin", "password": "******"}
```
成功：`{"ok": true, "data": {"csrf": "c1a2...", "username": "admin"}, "message": "登录成功"}`
失败（密码错误/账号错误/被限流）：401 `{"ok": false, "error": "用户名或密码错误", "code": "bad_credentials"}`
限流：同一 IP 连续失败 5 次后返回 429 `{"ok": false, "error": "尝试过于频繁，请 60 秒后再试", "code": "rate_limited"}`

### `POST /admin/api/logout`
成功：`{"ok": true, "message": "已退出登录"}`

---

## 2. 概览（Dashboard）

### `GET /admin/api/overview`
首屏统计数据，前端每 15 秒轮询。

```json
{"ok": true, "data": {
  "version": "3.1.0",
  "now": "2026-11-27 17:00:00",
  "pool": {
    "total": 2515,
    "fetched_total": 679071,
    "alive_rate": 0.37,
    "types": {"http": 2355, "httptohttps": 368, "socks4": 1242, "socks4tohttps": 3, "socks5": 1126, "socks5tohttps": 131},
    "anonymous": {"0": 12, "1": 40, "-1": 300, "2": 2163},
    "regions": [{"name": "浙江省温州市 联通", "count": 120}],
    "updated_at": "2026-11-27 16:58:00"
  },
  "sources": {"total": 16, "enabled": 14, "ok": 9, "degraded": 1, "fail": 2, "unknown": 2, "last_check": "2026-11-27 16:40:00"},
  "scheduler": {
    "online": true, "heartbeat_age": 3.2, "pid": 3113929, "started_at": "2026-11-27 11:54:00",
    "jobs": [{"id": "proxy_fetch", "name": "proxy采集", "next_run": "2026-11-28 03:54:00"}]
  },
  "server": {"online": true, "heartbeat_age": 1.1, "workers": 4, "uptime_seconds": 19000},
  "redis": {"used_memory_human": "12.4M", "connected_clients": 8, "dbsize": 3, "hit_rate": 99.2, "keys": 5},
  "system": {"cpu_percent": 12.5, "cpu_count": 2, "load_avg": [0.42, 0.51, 0.55], "uptime_seconds": 190000,
             "memory": {"total": 4100000000, "used": 2100000000, "percent": 51.2},
             "disk": {"total": 63000000000, "used": 33000000000, "percent": 52.4}},
  "api": {"requests_total": 1234, "requests_1h": 123, "errors_total": 3, "errors_1h": 1, "top_endpoints": [{"path": "/get/", "count": 900}]},
  "fetch": {"last_run": {"started_at": "2026-11-27 03:54:00", "finished_at": "2026-11-27 04:30:00", "duration_ms": 2160000, "fetched": 679071, "saved": 12, "trigger": "schedule"}, "next_run": "2026-11-28 03:54:00"},
  "check": {"last_run": {"started_at": "2026-11-27 13:54:00", "finished_at": "2026-11-27 15:20:00", "duration_ms": 5160000, "checked": 2515, "alive": 2400, "removed": 115, "trigger": "schedule"}, "next_run": "2026-11-27 17:20:00"},
  "source_check": {"running": false, "last_run": {"started_at": "2026-11-27 16:00:00", "finished_at": "2026-11-27 16:05:00", "total": 14, "ok": 9, "fail": 2, "degraded": 1, "unknown": 2}}
}}
```
字段缺失时前端需容错显示 `--`。

---

## 3. 图表数据

### `GET /admin/api/charts?range=1h|6h|24h|7d|30d`
默认 `24h`。前端每 60 秒轮询（可手动刷新）。所有数组长度一致（缺失点补 null，前端可跳过 null）。

```json
{"ok": true, "data": {
  "range": "24h",
  "generated_at": "2026-11-27 17:00:00",
  "pool_trend": {
    "timestamps": [1764200000000, 1764200300000],
    "labels": ["11-27 16:00", "11-27 16:05"],
    "series": [
      {"name": "总数", "data": [2515, 2500]},
      {"name": "http", "data": [2355, 2340]},
      {"name": "socks5", "data": [1126, 1120]}
    ]
  },
  "type_distribution": [{"name": "http", "value": 2355}],
  "anonymous_distribution": [{"name": "高匿", "value": 2163}, {"name": "匿名", "value": 40}, {"name": "透明", "value": 12}, {"name": "未知", "value": 300}],
  "region_top": [{"name": "浙江省温州市 联通", "count": 120}],
  "source_yield": [{"name": "customProxy01", "fetched": 677066, "alive": 2509, "rate": 0.37, "status": "ok"}],
  "source_status": [{"name": "freeProxy03", "label": "快代理", "enabled": true, "status": "ok", "duration_ms": 3300, "count": 120, "valid": 118, "success_rate": 80.0, "consecutive_failures": 0, "last_check": "2026-11-27 16:40:00"}],
  "fetch_history": {"timestamps": [], "labels": [], "fetched": [], "saved": [], "duration_ms": []},
  "check_history": {"timestamps": [], "labels": [], "checked": [], "alive": [], "removed": [], "duration_ms": []},
  "api_trend": {"timestamps": [], "labels": [], "requests": [], "errors": []},
  "source_yield_trend": {"timestamps": [], "labels": [], "series": [{"name": "freeProxy06", "data": [88, 44]}]}
}}
```

图表要求（详见 §9）：`pool_trend` 用多序列折线/面积图；`type_distribution` 环形图；`anonymous_distribution` 柱状图；`region_top` 横向条形图；`source_yield` 堆叠/分组柱状图或「抓取量 vs 存活量」双柱；`source_status` 状态卡片/列表；`fetch_history` / `check_history` / `api_trend` 折线双轴图。

---

## 4. 抓取源管理

### 4.1 `GET /admin/api/sources`
```json
{"ok": true, "data": {"total": 16, "enabled": 14, "custom": 2, "sources": [{
  "name": "freeProxy03",
  "label": "快代理",
  "type": "builtin",                     // builtin | custom
  "enabled": true,
  "category": "国内",                     // 国内 | 国外 | 开源列表 | 其他
  "description": "快代理免费代理列表",
  "urls": ["https://www.kuaidaili.com/..."],   // builtin 可为空数组；custom 必填
  "parser": "regex",                      // v3.1 支持 regex/json/json_embed/xpath/xpath_js/base64_regex/text
  "regex": "\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}:\\d+",
  "json_path": "",                        // parser=json 时使用，如 data.list
  "headers": {},                          // 可选自定义请求头
  "use_proxy": false,                     // 拉取该源时是否使用上游代理
  "interval": 480,                        // 该源建议抓取间隔(分钟)，0=跟随后端全局
  "priority": 0,
  "created_at": "2026-11-27 11:00:00",
  "updated_at": "2026-11-27 11:00:00",
  "stats": {
    "status": "ok",                       // ok | degraded | fail | unknown | running
    "last_check": "2026-11-27 16:40:00",
    "count": 120, "valid": 118, "duration_ms": 3300, "error": "",
    "consecutive_failures": 0, "check_count": 10, "success_rate": 80.0, "last_ok": "2026-11-27 16:40:00"
  }
}]}}
```

### 4.2 `POST /admin/api/sources` 新增自定义源
```json
{"name": "my_source_01", "label": "我的源", "urls": ["https://example.com/proxies.txt"],
 "parser": "regex", "regex": "\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}:\\d+",
 "json_path": "", "headers": {}, "category": "其他", "description": "",
 "enabled": true, "use_proxy": false, "interval": 480, "priority": 0}
```
校验：`name` 必须匹配 `^[A-Za-z][A-Za-z0-9_]{2,31}$` 且不能与内置源重名；`urls` 必须为 1~30 个 http(s) 地址；`regex` 在 parser=regex 时必填且能被 `re.compile` 编译；headers 为对象。成功 201：`{"ok": true, "data": {"source": {...同 4.1 单条...}}, "message": "抓取源已添加"}`

### 4.3 `PUT /admin/api/sources/<name>` 修改
请求体为**部分字段**（同 4.2，不含 `name`）。**v3.1 起内置源与自定义源一致，除 `name` 外所有字段均可修改**（见 §10.1；`POST /admin/api/sources/<name>/reset` 可恢复默认）。成功：`{"ok": true, "data": {"source": {...}}, "message": "已保存"}`

### 4.4 `DELETE /admin/api/sources/<name>`
仅自定义源可删；内置源返回 400 `{"code": "builtin_readonly"}`。成功：`{"ok": true, "message": "已删除"}`

### 4.5 `POST /admin/api/sources/<name>/toggle`
`{"enabled": true}` → `{"ok": true, "data": {"source": {...}}, "message": "已启用/已禁用"}`

### 4.6 `POST /admin/api/sources/<name>/test` 单源可用性检测（同步，最长 ~60s）
实际拉取该源（最多 500 条）并统计。
```json
{"ok": true, "data": {
  "name": "freeProxy06", "status": "ok", "count": 348, "valid": 340,
  "duration_ms": 8200, "error": "", "samples": ["1.2.3.4:8080"],
  "checked_at": "2026-11-27 17:00:00", "success_rate": 90.0, "consecutive_failures": 0
}}
```
失败时 `ok` 仍为 true（检测本身成功执行），`data.status` 为 `fail`/`degraded`，`data.error` 为原因。

### 4.7 `POST /admin/api/sources/check` 批量检测（异步）
请求体可选：`{"names": ["freeProxy03"]}`；省略或空数组 = 检测全部**已启用**源。立即返回：
```json
{"ok": true, "data": {"task_id": "srcchk_1732784000", "state": "running", "total": 14}, "message": "已开始检测 14 个抓取源"}
```
若已有任务在跑：409 `{"ok": false, "code": "check_running", "error": "已有抓取源检测任务正在运行", "data": {"task_id": "..."}}`

### 4.8 `GET /admin/api/sources/check/status`
```json
{"ok": true, "data": {
  "running": true, "task_id": "srcchk_...", "started_at": "...", "finished_at": null,
  "total": 14, "done": 5, "current": "freeProxy08", "trigger": "manual",
  "results": [{"name": "freeProxy03", "label": "快代理", "status": "ok", "count": 120, "valid": 118, "duration_ms": 3300, "error": "", "checked_at": "..."}]
}}
```

### 4.9 `GET /admin/api/sources/history?name=&limit=100`
单源检测历史（新→旧），用于详情抽屉：
```json
{"ok": true, "data": {"events": [{"name": "freeProxy03", "status": "ok", "count": 120, "valid": 118, "duration_ms": 3300, "error": "", "checked_at": "...", "trigger": "schedule"}]}}
```

---

## 5. 实时配置

### 5.1 `GET /admin/api/config`
```json
{"ok": true, "data": {"updated_at": "2026-11-27 16:00:00", "updated_by": "admin", "groups": [{
  "group": "server", "label": "服务与安全",
  "items": [{
    "key": "ADMIN_PASSWORD", "label": "管理密码", "type": "password",
    "value": "******", "default": "", "description": "管理后台登录密码（默认空=首次启动自动生成随机密码）",
    "editable": true, "restart_required": false, "min": null, "max": null, "options": null, "unit": ""
  }]
}]}}
```
`type` 取值：`string | int | float | bool | select | json | password`。`restart_required: true` 的项前端需提示「需重启生效」（后端会写入配置并标记）。`value` 为当前生效值（password 永远返回 `"******"`；其 `default` 同样脱敏为 `"******"`；json 类型返回对象/数组而**不是**字符串）。

### 5.2 `PUT /admin/api/config`
```json
{"values": {"FETCH_INTERVAL": 240, "USE_PROXY": false, "PROXIES": {"http": "http://1.2.3.4:8080", "https": "http://1.2.3.4:8080"}}}
```
成功：`{"ok": true, "data": {"updated": ["FETCH_INTERVAL"], "restart_required": [], "effective_at": "2026-11-27 16:00:05"}, "message": "配置已保存并生效"}`
校验失败 400：`{"ok": false, "code": "invalid_config", "error": "配置校验失败", "details": {"FETCH_INTERVAL": "必须为 1-1440 的整数"}}`
只读项（如 `DB_CONN`、`HOST`、`PORT`、`TABLE_NAME`）提交时返回 400，`details` 中标注 `restart_required` 或 `editable=false`。

### 5.3 `POST /admin/api/config/reset`
`{"keys": ["FETCH_INTERVAL"]}`（空数组/省略 = 全部重置为默认值）→ `{"ok": true, "data": {"reset": ["FETCH_INTERVAL"]}, "message": "已恢复默认值"}`

---

## 6. 代理浏览

### 6.1 `GET /admin/api/proxies?type=&region=&anonymous=&q=&page=1&page_size=20&sort=last_time&order=desc`
`q` 模糊匹配 ip:port；`sort` 可选 `proxy|last_time|fail_count|check_count|region`；`order` = `asc|desc`。
```json
{"ok": true, "data": {"total": 2515, "page": 1, "page_size": 20, "pages": 126, "items": [{
  "proxy": "1.2.3.4:8080", "proxy_type": ["http", "httptohttps"], "region": "浙江省温州市 联通",
  "anonymous": 2, "source": "customProxy01", "fail_count": 0, "check_count": 3,
  "last_status": true, "last_time": "2026-11-27 16:58:00"
}]}}
```

### 6.2 `DELETE /admin/api/proxies/<proxy>`
`<proxy>` 形如 `1.2.3.4:8080`（URL 编码）。成功 `{"ok": true, "message": "已删除"}`

### 6.3 `POST /admin/api/proxies/clear`
`{"confirm": "CLEAR"}` 才执行；否则 400。成功 `{"ok": true, "message": "代理池已清空"}`

### 6.4 `POST /admin/api/proxies/test` 实时检测单个代理
```json
{"proxy": "1.2.3.4:8080"}
```
最长 ~60s。返回：
```json
{"ok": true, "data": {"proxy": "1.2.3.4:8080", "valid": true, "proxy_type": ["http", "httptohttps"],
  "anonymous": 2, "region": "浙江省温州市 联通", "latency_ms": 2100, "error": ""}}
```

### 6.5 `GET /admin/api/proxies/export?format=csv|txt&type=&region=&anonymous=`
导出当前过滤后的全部代理。`csv` 返回 `text/csv`（表头 proxy,proxy_type,region,anonymous,source,fail_count,check_count,last_status,last_time，UTF-8 BOM）；`txt` 返回 `text/plain`，每行 `ip:port`。前端用 `<a download>` 或 fetch+blob 下载。

---

## 7. 操作与日志

### 7.1 手动触发任务
- `POST /admin/api/actions/fetch` → 触发一次抓取
- `POST /admin/api/actions/check` → 触发一次存活检测
- `POST /admin/api/actions/source-check` → 等价 §4.7

立即返回：`{"ok": true, "data": {"task_id": "cmd_1732784000123", "command": "fetch", "state": "queued"}, "message": "命令已下发，等待调度器执行"}`
调度器 3 秒内未领取时仍返回 queued；前端轮询状态。`ADMIN` 接口不会等待任务完成。
502/503：调度器离线时返回 `{"ok": false, "code": "scheduler_offline", "error": "调度器未运行，命令无法执行"}`

### 7.2 `GET /admin/api/actions/status?task_id=cmd_...`
```json
{"ok": true, "data": {"task_id": "cmd_...", "command": "fetch", "state": "running|done|failed|queued|expired",
  "created_at": "...", "started_at": "...", "finished_at": "...", "result": {...}, "error": ""}}
```
`expired`：5 分钟内未被调度器领取。

### 7.3 `GET /admin/api/logs?type=scheduler&lines=200&keyword=`
`type` 可选 `scheduler|checker|fetcher|api|launcher`（`api` 对应 `log/api.log`，没有日志文件时返回空内容并给出提示）。`lines` 1~2000。
```json
{"ok": true, "data": {"files": [{"name": "scheduler.log", "size": 102400, "modified": "2026-11-27 16:58:00"}],
  "selected": "scheduler.log", "lines": 200, "content": ["2026-11-27 16:58:00 ..."], "truncated": false}}
```

### 7.4 `GET /admin/api/health`
组件健康（管理页面顶栏状态灯也用它）：
```json
{"ok": true, "data": {"status": "ok|degraded", "redis": {"ok": true, "latency_ms": 1}, "scheduler": {"online": true, "heartbeat_age": 3},
  "version": "3.1.0", "uptime_seconds": 19000}}
```

---

## 8. 公共 API（非管理页，供展示/运维）

| 路径 | 说明 |
| --- | --- |
| `GET /health` | 纯健康检查（不需要登录）：`{"status":"ok","version":"3.1.0","redis":true,"scheduler":true,"pool_size":2515,"time":"..."}`；异常时 503 |
| `GET /metrics` | Prometheus 文本格式指标（不需要登录） |
| `GET /stats/` | 代理池统计摘要 JSON（同旧 `/count/` 结构 + 扩展字段） |

---

## 9. 前端图表库与 UI 规范

### 9.1 `static/admin/charts.js`
自研小型图表库，挂载 `window.PPCharts`，无需构建、无依赖。至少提供：

```js
PPCharts.line(el, {series:[{name,data:[...],color?}], labels:[...], yFormatter?, area?:true, height?, beginAtZero?})
PPCharts.bar(el, {items:[{name,value,color?}], horizontal?:false, yFormatter?})
PPCharts.stackedBar(el, {labels, series:[{name,data,color?}], yFormatter?})
PPCharts.donut(el, {items:[{name,value,color?}], centerText?:{title,value}, legend?:true})
PPCharts.gauge(el, {value:0-100, text?, color?})
PPCharts.sparkline(el, {data:[...], color?, fill?:true})
PPCharts.destroy(el)   // 移除时清理
```
要求：Canvas 2D 实现（或 SVG），`devicePixelRatio` 适配、ResizeObserver 自适应、鼠标 hover 提示（tooltip，跟随鼠标）、网格/坐标轴/图例、空数据占位「暂无数据」、颜色主题跟随 CSS 变量（提供默认深色配色表）。时间标签过密时自动跳帧显示。

### 9.2 UI 页面
1. **登录页**：居中卡片，logo/标题「ProxyPool 管理后台」，账号、密码、登录按钮、错误提示；回车提交。
2. **顶栏**：标题 + 版本号 + 健康状态灯（绿/黄/红）+ 「立即抓取」「立即检测」「检测抓取源」按钮 + 刷新 + 退出登录。移动端折叠为汉堡菜单。
3. **侧边栏**：概览 / 抓取源 / 实时配置 / 代理浏览 / 运行日志（hash 路由 `#/dashboard`、`#/sources`、`#/config`、`#/proxies`、`#/logs`）。
4. **概览页**：6 张统计卡（代理总数、累计抓取、源健康、API 请求、CPU/内存、Redis 内存）+ 图表网格（池趋势、类型分布、匿名分布、地区 Top10、源产出、源状态、抓取历史、检测历史、API 趋势）+ 最近任务/动作状态。
5. **抓取源页**：工具条（搜索、状态筛选、全部检测、检测进度条、新增源）+ 表格（状态灯、名称/标签、类型、分类、启用开关、最近检测、数量/有效、耗时、成功率、连续失败、操作：检测/编辑/删除/history 抽屉）。新增/编辑用模态框，按 §4.2 字段生成表单，`type=builtin` 时 URL/解析字段只读并提示。删除需二次确认。
6. **实时配置页**：按 group 分卡片，依据 §5.1 的 `type` 渲染控件（switch/数字输入/下拉/JSON textarea/password），标注默认值、说明、`restart_required` 徽标；支持「保存修改」（只提交脏字段）、单项「恢复默认」、全部「恢复默认」；保存后 Toast 提示，重启生效项单独提示。
7. **代理浏览页**：过滤（类型下拉、匿名下拉、地区输入、搜索框）+ 表格（分页、排序、每页 20/50/100）+ 行操作（检测/删除）+ 顶部「清空代理池」「导出 CSV/TXT」；检测用模态框显示实时结果。
8. **运行日志页**：日志文件切换、行数选择、关键字过滤、自动刷新开关（5s）、等宽字体滚动区、自动滚到底部开关。

### 9.3 交互规范
- 所有请求封装 `api(path, {method, body})`：自动带 `X-CSRF-Token`；401 统一跳回登录页并提示「登录已过期」；非 2xx 弹 Toast 显示 `error`。
- Toast 右上角堆叠，成功/失败/警告三色，3 秒自动消失。
- 加载态：表格 skeleton 或「加载中…」占位；按钮请求期间禁用并显示 loading。
- 危险操作（删除源、清空代理池、恢复默认配置）必须二次确认。
- 页面隐藏（`document.visibilityState === 'hidden'`）时暂停轮询，恢复时立即刷新一次。
- 移动端（<768px）表格横向滚动、侧边栏抽屉化。
- 不使用 `alert/confirm/prompt`，全部自绘模态框。
```

（文档结束）

---

## 10. v3.1 变更补充（抓取源配置化 / API 门户 / 接口开关）

### 10.1 抓取源：内置源与自定义源统一配置模型

`GET /admin/api/sources` 每个源在原有字段基础上新增完整请求/解析配置（内置源同样返回，并可通过 PUT 修改）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `builtin` | bool | 是否内置源（顶层 `data` 同时返回 `builtin` 数量） |
| `method` | `GET|POST` | 请求方式 |
| `use_proxy` | bool | 抓取该源时是否经上游代理 |
| `timeout` / `verify_tls` | int / bool | 请求超时（3-120 秒）/ 是否校验 TLS |
| `headers` | object | 自定义请求头 |
| `post_json` | object/null | POST JSON 请求体（可含 `{offset}` 占位） |
| `urls` | string[] | 抓取地址（可含 `{page}` 分页占位，最多 30 个） |
| `pages` / `page_start` / `page_size` | int | 分页展开数量/起始页/步长（POST offset 计算） |
| `follow` | `{link_regex, prefix}`/null | 二次请求（先取列表页再取详情页，如小幻代理） |
| `parser` | enum | `regex` / `json` / `json_embed` / `xpath` / `xpath_js` / `base64_regex` / `text` |
| `regex` | string | regex/base64_regex/json_embed 的匹配正则（有捕获组时取前两组拼 ip:port） |
| `json_path` / `json_ip_field` / `json_port_field` / `json_proxy_field` | string | JSON 解析路径与字段名 |
| `xpath_rows` / `xpath_ip` / `xpath_port` | string | XPath 行与行内 IP/端口表达式 |
| `default_port` | int | 源只提供 IP 时使用的固定端口（0=无） |
| `encoding` / `concurrency` / `max_items` | string/int/int | 响应编码 / 单源 URL 并发(0=全局) / 单源保留上限(0=全局) |
| `delay` | float | 抓取该源每个 URL 前的延迟秒数（0-10，小数），用于规避站点限流 |

`PUT /admin/api/sources/<name>` 对**内置源同样生效**（仅 `name` 不可修改），用于在管理后台直接调整 URL/解析规则/请求头等。

新增内置源恢复默认：

```
POST /admin/api/sources/<name>/reset
→ 200 {"ok": true, "data": {"source": {...}}, "message": "已恢复默认配置"}
（仅内置源可用；自定义源返回 400 not_builtin）
```

`DELETE` 内置源仍返回 400 `builtin_readonly`（请禁用或恢复默认）。

### 10.2 手动任务命令扩展

`POST /admin/api/actions/<command>` 的 command 扩展为：
`fetch` | `check` | `source-check` | `region-backfill` | `anonymity-backfill`
（均返回 `task_id`，用 `/admin/api/actions/status?task_id=` 轮询；调度器离线返回 503 `scheduler_offline`）

### 10.3 实时配置新增分组

配置接口自动返回以下新分组（结构与 §5.1 一致）：
- `region`：REGION_PROVIDERS / REGION_TIMEOUT / REGION_CACHE_DAYS / REGION_BACKFILL_ENABLED / REGION_BACKFILL_INTERVAL / REGION_BACKFILL_BATCH
- `anonymity`：ANONYMITY_URLS / ANONYMITY_TIMEOUT / ANONYMITY_RECHECK_DAYS / ANONYMITY_BACKFILL_ENABLED / ANONYMITY_BACKFILL_INTERVAL / ANONYMITY_BACKFILL_BATCH
- `api`：API_PORTAL_* 门户配置 + `API_<接口>_ENABLED` 接口开关（GET/GETTXT/POP/POPTXT/ALL/ALLTXT/COUNT/STATS_ENDPOINT/DELETE/CLEARDB/REFRESH/VERSION/METRICS/HEALTH）

### 10.4 根路径 API 门户与公共接口开关（公共 API）

- `GET /`：浏览器访问（Accept 含 `text/html`）返回可视化 API 门户 HTML；API 客户端仍返回 JSON（`{"url": [...], "portal": "/api/portal", "version": "3.1.0"}`）。
- `GET /docs` / `GET /api/docs`：固定返回可视化 API 门户。
- `GET /api/portal`：门户元数据 JSON（标题/说明/实时状态/接口列表/分组/链接），受 `API_PORTAL_ENABLED` 与 `API_PORTAL_CUSTOM` 影响。
- 公共接口开关：对应 `API_<接口>_ENABLED` 为 false 时，该接口返回 `403 {"code":"api_disabled","error":"接口 /xxx 已关闭，可在管理后台实时配置中开启"}`。
- 查询参数 `type` 支持逗号分隔多选，例如 `/get/?type=http,socks5`、`/all/?type=socks4,socks5tohttps`。

### 10.5 代理类型与匿名级别语义（v3.1 明确）

| proxy_type | 含义 |
| --- | --- |
| `http` | HTTP 代理 → HTTP 网站 |
| `httptohttps` | HTTP 代理 → HTTPS 网站（CONNECT） |
| `https` | HTTPS/TLS 代理 → HTTPS 网站 |
| `socks4` / `socks5` | SOCKS 代理 → HTTP 网站 |
| `socks4tohttps` / `socks5tohttps` | SOCKS 代理 → HTTPS 网站 |

`anonymous`：`0` 透明、`1` 匿名、`2` 高匿、`-1` 未知（历史“非HTTP代理”字符串已统一归一为 `-1`，由匿名回填任务逐步补齐）。

---

## 11. v3.2 变更（2026-11-27）

### 11.1 抓取源新增 `metadata`（元数据预填）

用于从源页面 JSON 自带的匿名额/地区字段直接预填代理元数据（减少重复检测）：

```json
{
  "metadata": {
    "anonymity_field": "anonymity",
    "anonymity_map": {"elite": 2, "anonymous": 1, "transparent": 0},
    "region_fields": ["country", "city"]
  }
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `anonymity_field` | string | JSON 项中匿名额字段名（如 anonymityLevel/anonymity） |
| `anonymity_map` | object | 可选，源字段值 → 0/1/2 映射；缺省内置 elite/anonymous/transparent 映射 |
| `region_field` | string | 单字段地区（与 region_fields 二选一） |
| `region_fields` | string[] | 最多 5 个字段（支持 `geolocation.city` 点号路径），按顺序拼成地区 |
| `proxy_type_field` | string | 预留：源中协议字段名（当前不预填类型，检测时按实际能力分类） |

另：新增 `max_response_bytes`（整数，0=默认 2MB，1KB~20MB），用于 proxifly 等全量 JSON 大列表源放宽响应截断。

- `GET /admin/api/sources` 返回 `metadata`（默认 `{}`）；`POST/PUT` 接受并校验；`reset` 恢复默认 `{}`；
- 内置 geonode / proxyscrapeJson / proxiflyJson 已配置 metadata；抓取产出 `{proxy, anonymous?, region?}`，入池时同时写入 `anonymous_time/region_time`（视为刚更新，检测失败不会覆盖）。

### 11.2 单源不限量

- `FETCH_MAX_PROXIES_PER_SOURCE` 默认 `0`（不限量），内置源 `max_items` 全部为 0；
- 可在「实时配置 → 抓取」设置全局上限，或按源设置 `max_items` 单独限量（超大列表建议单独限制）。

### 11.3 ip2region 离线地区库（第四降级）

- `REGION_XDB_ENABLED`（默认 true）、`REGION_XDB_PATH`（默认 `data/ip2region_v4.xdb`）；
- 地区查询链：`REGION_PROVIDERS` 顺序 → 百度 → pconline → ip-api（batch）→ **ip2region xdb**；
- 离线查询不联网，批量回填时 xdb 会一次性兜底全部剩余代理。

### 11.4 管理后台初始随机密码

- 首次启动（无 `ADMIN_PASSWORD` 或仍为历史默认 `admin123`）自动生成 16 位随机密码；
- 写入运行期配置（Redis）+ `data/initial_admin_password.txt`（600 权限，文件路径可用 `ADMIN_INITIAL_PASSWORD_FILE` 覆盖）+ 启动日志；
- `ADMIN_PASSWORD` 环境变量/后台实时配置优先，已配置时不会生成。

### 11.5 抓取源变更

- 修复 ProxyListPlus（`https://list.proxylistplus.com/Fresh-HTTP-Proxy-List-{page}`、`SSL-List-{page}`、`SOCKS-List-{page}`，IP/端口在表格第 2/3 列）；XPath 解析器增加整行文本兜底，列偏移不再直接归零；
- 新增 xyzsList、stormsiaList、proxyscrapeJson、proxiflyJson；ProxyScrape 升级到 v4 接口；内置源共 **23 个**（默认启用 22 个）。

---

### 4.3 按源立即抓取（v3.2.2）

`POST /admin/api/sources/<name>/fetch`（登录态 + CSRF，无请求体）

- 只抓取该源并把通过格式校验的代理交给 raw 校验入池；用于管理后台抓取源列表的「立即抓取」按钮；
- 局部抓取**不会覆盖**全局「累计抓取」计数（`/count`、概览 fetched_total 仍为最近一次全量抓取口径）。
- 成功 200：`{"ok": true, "data": {"task_id": "cmd_...", "command": "fetch", "state": "queued", "source": "ip89"}, "message": "已下发抓取任务：89免费代理"}`
- 错误：源不存在 404 `not_found`；源已禁用 400 `source_disabled`；调度器离线 503 `scheduler_offline`；该源已有抓取任务执行中时返回同一任务并带 `dedup=true`。
- 任务进度/结果通过 `GET /admin/api/actions/status` 或 `GET /admin/api/actions/tasks` 查询。

---

## 12. v3.2.1 变更（2026-11-28）

### 12.1 最近任务 / 状态

- `GET /admin/api/overview` 新增 `tasks`：最近 10 个手动任务，**按创建时间倒序**；每项字段：
  `task_id, command, state(queued/running/done/failed/expired), created_at, created_epoch, started_at, finished_at, error, result`（result 已精简为 fetched/saved/checked/alive/removed/resolved/failed/duration_ms 等）。
- 新增 `GET /admin/api/actions/tasks?limit=20`：返回最近任务列表（默认 20，1~100）。
- 前端轮询：抓取任务超时上限提高到 4 小时（其它任务 30~60 分钟），超时不再判定为「已过期」，而是标记「后台运行」并交给 overview.tasks 展示最终状态。

### 12.2 抓取源展示最近抓取

- `GET /admin/api/sources` 每个源新增 `fetch` 对象：
  `{"last_at": "2026-11-28 01:23:00", "last_count": 12489, "run_epoch": 1795800180.0, "trigger": "manual"}`
  （取自 `stats:fetch` 抓取运行历史，表示最近一次全量抓取该源的真实条数，不截断）。
- 单源检测样本量 `SOURCE_CHECK_MAX_PROXIES` 默认改为 `0`（不限量），源检测统计的 `count/valid` 为全量；仍可设置正数只统计前 N 条。

### 12.3 语义说明

- 抓取源操作列「检测可用性」= 试抓该源并统计条数/合法率，**不写入代理池**；
- 顶栏/概览「立即抓取」/「抓取」= 从全部启用源全量抓取 + 校验 + 入池。


---

## 13. v3.2.3 变更（2026-11-28）

### 13.1 上游代理健康状态

- `GET /admin/api/overview` 新增 `upstream`：
  ```json
  {"enabled": true, "ok": false, "latency_ms": 120,
   "checked_at": "2026-11-28 15:20:00", "error": "上游代理不可用: HTTP 502", "endpoint": ""}
  ```
  （60 秒 Redis 缓存，多 worker/sched 共享；`enabled=false` 表示未启用上游代理，此时 `ok=true`）
- 上游不可用时：
  - 需要代理的抓取源检测结果标记为 `degraded`，错误信息「上游代理不可用，已跳过检测」，**不计入连续失败、不触发自动禁用**；
  - 抓取任务跳过需要代理的源（日志告警），直连源继续抓取；本轮不覆盖全局累计抓取计数。

### 13.2 代理浏览来源列

- 前端展示调整：来源列固定最大宽度、超长省略、title 显示完整来源，避免挤压匿名/状态列。


---

## 14. v3.3.0 前端变更（2026-11-28）

- 概览页将「抓取源产出 / 抓取历史 / 检测历史」三张图合并为「代理生命周期」大图（`#chart-lifecycle`，`PPCharts.lifecycle`）：
  - 顶部展示全部启用抓取源及每个源的绿色产出池（来自 `charts.source_yield` 的 alive/fetched 与 `source_status` 的 enabled/label）；
  - 中央为**所有抓取代理池**（`overview.pool.fetched_total`，小字显示当前存活 `overview.pool.total`），周围绿色小池为各源有效代理（`source_yield.alive`），灰色无效池 = 所有抓取 - 有效之和（附本轮检测移除）；`source_yield` 新增 `last_fetched`（最近一次全量抓取该源全部条数）供顶部源池展示；
  - 展示本轮抓取 `fetch.last_run.fetched/saved`、检测 `check.last_run.checked/alive`，动效表示「抓取 → 校验 → 入池 → 检测失效 → 清除」。
- 无新增后端接口；数据仍来自 `GET /admin/api/overview` 与 `GET /admin/api/charts`。


---

## 15. v3.4.0 变更（2026-11-28）

- 实时配置新增 `HTTP_CHECK_URLS`、`HTTPS_CHECK_URLS`（JSON 数组，最多 8 个 http(s) 地址）：代理校验按顺序尝试，任一地址返回 2xx/3xx 即通过；目标拒绝 HEAD 时自动回退 GET。
- 默认调整：`FETCH_INTERVAL=120`（分钟）、`POOL_SIZE_MIN=2000`（池子低于该值检测前自动补抓）；旧字段 `HTTP_URL`/`HTTPS_URL` 保留兼容。
- `SOURCE_SEED_VERSION=3.4.0`：内置源新增 ercinList / proxy4parsingList / aliiList / hideipList / cnFreeList，并扩展 proxifly/monosans/B4RC0DE 的 HTTPS/SOCKS 列表地址（共 28 个内置源）。
- `charts.source_yield[]` 含 `last_fetched`（v3.3.1 起）。



---

## 16. v3.5.0 代理服务器（网关）

代理网关运行在调度器进程内，从有效代理池筛选 HTTP/SOCKS5 上游：**候选必须通过全部搜索引擎可用性测试地址（默认百度/Google）才会进入负载均衡**，再按延迟测速和策略选择；对外提供本地 HTTP/SOCKS5 代理端口。该准入测试与国家筛选仅用于代理服务器候选，**不影响默认代理池**的抓取、校验和 `/get` API。

### 16.1 状态与配置

`GET /admin/api/proxy-server`

```json
{
  "status": {
    "enabled": true, "running": true,
    "listeners": {"http": {"running": true, "port": 8899, "error": ""},
                  "socks5": {"running": true, "port": 10899, "error": ""}},
    "ports": {"http": 8899, "socks5": 10899,
              "http_range": [8890, 8899], "socks5_range": [10890, 10899]},
    "strategy": "least_latency",
    "test_urls": ["http://www.msftconnecttest.com/connecttest.txt", "https://www.microsoft.com"],
    "search_urls": ["https://www.baidu.com", "https://www.google.com"],
    "search_required": true,
    "telegram_required": true,
    "countries": [{"code": "US", "name": "美国", "count": 5}, {"code": "JP", "name": "日本", "count": 2}],
    "selected_countries": ["US"],
    "refresh_seconds": 60,
    "candidates_count": {"http": 100, "socks5": 100},
    "stats": {"connections": 0, "http_plain": 0, "http_connect": 0,
              "socks5_connect": 0, "bytes_in": 0, "bytes_out": 0,
              "upstream_errors": 0, "active": 0, "started_at": "", "last_error": ""},
    "checked_at": "2026-11-30 17:40:00",
    "candidates": [{"proxy": "1.2.3.4:8080", "protocol": "http", "region": "美国 加利福尼亚 圣克拉拉",
                    "country_code": "US", "country_name": "美国", "latency_ms": 320,
                    "ok": true, "failures": 0, "cooldown": 0, "checked_at": "",
                    "search_ok": {"https://www.baidu.com": true, "https://www.google.com": true}}]
  },
  "config": {"PROXY_SERVER_ENABLED": false, "PROXY_SERVER_HTTP_PORT": 8899, "...": "..."},
  "port_ranges": {"http": [8890, 8899], "socks5": [10890, 10899]},
  "strategies": ["least_latency", "round_robin", "random"]
}
```

### 16.2 保存配置

`PUT /admin/api/proxy-server`（登录态 + CSRF）

请求字段（均可选，至少一个）：`enabled(bool)`, `http_port(8890-8899)`, `socks5_port(10890-10899)`, `strategy(least_latency/round_robin/random)`, `refresh_seconds(10-600)`, `max_candidates(5-500)`, `test_urls(string[])`（普通上游测速目标）、`search_test_urls(string[])`（百度/Google 可用性准入测试地址，候选须全部通过）、`countries(string[])`（ISO2 国家码多选，空数组=全部国家，仅过滤代理服务器候选）、`socks5_telegram_test_url(string)`（SOCKS5 候选需通过的 Telegram 测试地址，留空禁用）。
配置写入实时配置中心，调度器 1~2 秒内热更新监听端口/策略。

### 16.3 立即测速刷新

`POST /admin/api/proxy-server/refresh`（登录态 + CSRF）：触发上游候选延迟/可用性重测，约 10~30 秒后更新状态。

### 16.4 相关配置项

`PROXY_SERVER_ENABLED` / `PROXY_SERVER_HTTP_PORT` / `PROXY_SERVER_SOCKS5_PORT` / `PROXY_SERVER_STRATEGY` / `PROXY_SERVER_REFRESH_SECONDS` / `PROXY_SERVER_MAX_CANDIDATES` / `PROXY_SERVER_TEST_URLS` / `PROXY_SERVER_SEARCH_TEST_URLS` / `PROXY_SERVER_COUNTRIES` / `PROXY_SERVER_SOCKS5_TELEGRAM_TEST_URL`。
