# GitHub / 搜索引擎可见性（SEO）说明

目标：让别人在 Google / Bing / GitHub 搜索 `proxy pool`、`free proxy pool`、`proxy list`、`代理池`、`免费代理IP` 等关键词时，更容易找到本仓库。

## 已做的优化

### 1. GitHub 仓库元数据
- 仓库名：`proxy-pool-platform`（包含 core 关键词）
- Description：中英文关键词覆盖 `ProxyPool / 免费代理 IP 池 / Free Proxy Pool & Proxy List / HTTP & SOCKS5`
- Topics：`proxy-pool`、`free-proxy`、`proxy-list`、`http-proxy`、`socks5`、`web-scraping`、`crawler` 等
- Homepage：指向 GitHub Pages 官网
- README 标题、首段、关键词行包含中英文核心词

### 2. GitHub Pages 官网（可被搜索引擎收录）
- `index.md`：独立落地页，包含 `Proxy Pool / Free Proxy Pool / Proxy List / 免费代理 IP 池` 等关键词与功能描述
- `_config.yml`：站点标题、描述、`lang=zh-CN`、`url/baseurl`
- `robots.txt` + `sitemap.xml`：允许搜索引擎抓取并提交站点地图
- Jekyll 默认 `jekyll-seo-tag` 输出 title/description/Open Graph/Twitter 卡片；落地页内嵌 `SoftwareApplication` 结构化数据（JSON-LD）
- 官网地址：<https://jin-ting2520.github.io/proxy-pool-platform/>

### 3. 内容与内链
- README 与站点落地页相互链接（GitHub ↔ Pages ↔ docs）
- README 内链接部署/API/分析文档，提升内容相关性与抓取路径

## 需要持续做的（SEO 不是一次性配置）
1. **提交搜索引擎**：Google Search Console、Bing Webmaster Tools 添加 `https://jin-ting2520.github.io/proxy-pool-platform/` 并提交 `sitemap.xml`；GitHub 仓库页面通常由搜索引擎自然抓取，但主动提交更快。
2. **外部反链（权重关键）**：
   - 提交到 awesome 列表（如 `awesome-web-scraping`、`awesome-proxy`、`awesome-crawler`）的 Proxy 相关章节（需遵守列表收录规范，提 PR）；
   - 在掘金/知乎/CSDN/Medium/Reddit r/webscraping 等平台发项目介绍并链接 GitHub 与 Pages（避免纯广告，写技术实践更容易被收录）；
   - 相关开源项目 README 的「类似项目/生态」链接互链。
3. **Stars / Fork / 更新活跃度**：GitHub 搜索排序会参考活跃度与影响力；持续提交代码、Release、Issue 回复、文档更新。
4. **Release 与标签**：每个版本创建 GitHub Release（含变更说明），增加可被抓取的版本页面。
5. **README 首屏关键词**：保持标题/首段自然出现 `proxy pool`、`free proxy`、`代理池` 等词，不做关键词堆砌。
6. **检查收录**：用 `site:github.com/jin-ting2520/proxy-pool-platform`、`site:jin-ting2520.github.io` 观察收录；在 Search Console 查看查询词并优化描述。

## 验证地址
- GitHub：<https://github.com/jin-ting2520/proxy-pool-platform>
- GitHub Pages：<https://jin-ting2520.github.io/proxy-pool-platform/>
- Sitemap：<https://jin-ting2520.github.io/proxy-pool-platform/sitemap.xml>
- Robots：<https://jin-ting2520.github.io/proxy-pool-platform/robots.txt>
