---
layout: default
title: "Proxy Pool / 免费代理 IP 池 - ProxyPool 代理池平台"
description: "ProxyPool 是一个开源的代理池（Proxy Pool）平台：自动抓取、校验、入池并提供 HTTP API，支持 HTTP / SOCKS5 代理、可视化管理后台、代理服务器、健康检查与 Prometheus 监控。Free proxy pool & proxy list for web scraping."
keywords: "proxy pool, free proxy pool, proxy list, free proxy list, 免费代理IP, 代理池, 爬虫代理, HTTP proxy, SOCKS5 proxy, proxy checker, web scraping proxy"
---

# ProxyPool · Free Proxy Pool / 免费代理 IP 池

**ProxyPool** 是一个可自部署的开源**代理池平台**：持续抓取公开代理、自动校验、按类型/地区/匿名度入池，并通过 HTTP API 对外提供可用代理；提供可视化管理后台、代理生命周期图表、代理服务器（网关）、健康检查与 Prometheus 监控。

> 适合：爬虫代理池、Web Scraping、SEO 数据采集、自动化测试、代理可用性校验等场景。
> 源码与文档：[GitHub - jin-ting2520/proxy-pool-platform](https://github.com/jin-ting2520/proxy-pool-platform)

## 核心关键词 / Keywords

Proxy Pool · Free Proxy Pool · Proxy List · Free Proxy List · 免费代理 IP 池 · 代理池 · 爬虫代理 · HTTP Proxy · SOCKS5 Proxy · Proxy Checker · Proxy Scraper · Web Scraping Proxy · 代理服务器 · 代理网关

## 主要能力

- **代理池 API**：`GET /get`、`GET /gettxt`、`GET /pop`、`GET /poptxt` 获取 HTTP / SOCKS5 代理，支持按类型、地区、匿名级别筛选；
- **自动抓取与校验**：28 个内置抓取源可配置，抓取源真实可用性检测，定时存活检测、匿名度/地区回填；
- **可视化管理后台**：概览、抓取源、实时配置、代理浏览、运行日志、任务控制、代理生命周期可视化；
- **代理服务器（网关）**：从有效代理池筛选 HTTP / SOCKS5 上游，延迟测速 + 负载均衡，可自定义端口；页面可查看百度/Google 可用性测试结果（仅展示，不影响负载均衡）；
- **可观测性**：`/health`、`/metrics`（Prometheus）、`/stats/`、调度器心跳；
- **易部署**：Docker Compose + Redis，一键部署；配置热更新、管理后台登录鉴权与 CSRF 防护。

## 快速开始

```bash
git clone https://github.com/jin-ting2520/proxy-pool-platform.git
cd proxy-pool-platform
cp .env.example .env
docker compose up -d --build
# 管理后台: http://<host>:5010/admin
# API 示例: http://<host>:5010/get?type=http
```

完整部署与 API 文档见 [docs/DEPLOY.md](https://github.com/jin-ting2520/proxy-pool-platform/blob/main/docs/DEPLOY.md) 与 [docs/ADMIN_API.md](https://github.com/jin-ting2520/proxy-pool-platform/blob/main/docs/ADMIN_API.md)。

<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  "name": "ProxyPool",
  "alternateName": ["Proxy Pool", "Free Proxy Pool", "代理池", "免费代理 IP 池"],
  "description": "开源代理池平台：自动抓取、校验并对外提供 HTTP/SOCKS5 代理 API，支持可视化管理后台、代理服务器、健康检查与监控。",
  "applicationCategory": "DeveloperApplication",
  "operatingSystem": "Linux, Docker",
  "url": "https://jin-ting2520.github.io/proxy-pool-platform/",
  "codeRepository": "https://github.com/jin-ting2520/proxy-pool-platform",
  "license": "https://github.com/jin-ting2520/proxy-pool-platform/blob/main/LICENSE",
  "offers": {"@type": "Offer", "price": "0", "priceCurrency": "CNY"}
}
</script>
