# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     sourceMeta
   Description :   内置抓取源种子定义（v3.2：配置化 + 元数据预填 + 单源不限量）

   从 v3.1 起，内置抓取源不再由代码写死抓取逻辑，而是以「URL + 解析规则」的
   数据结构定义（本文件即默认种子），运行时持久化到 Redis 的 proxy_pool:sources，
   管理后台可像自定义源一样修改 URL/解析规则/请求头/启停等，也可一键恢复默认。

   本版种子基于 2026-11-27 对服务器（含上游代理 36.151.151.100:8521）的实测：
     - 下线已失效源：站大爷(WAF)、free-proxy-list.net(列表改付费)、稻壳(TLS 故障)、
       freeproxylist.cc(纯 JS 渲染)、小幻(站点挂)、proxy5(JS 刷新)、proxydb(API 404)
     - 新增/修复可用源：GitHub raw 大列表（TheSpeedX / B4RC0DE / proxifly / monosans /
       hookzof / vakhov / roosterkid）、ProxyScrape v2、openproxylist、geonode API、
       快代理（改为解析 HTML 表格）、my-proxy.com、89ip、齐云、proxy-tools、proxy-list.org 等

   字段说明：
     name/label/category/description  标识与展示
     enabled/interval/priority        启用、建议间隔（0=全局）、优先级
     method/use_proxy/timeout/verify_tls/headers/post_json/delay  请求配置
     urls/pages/page_start/page_size/{page}/{offset}  抓取地址与分页
     follow                           二次请求（如列表页 → 详情页）
     parser                           regex | json | json_embed | xpath | xpath_js | base64_regex | text
     regex/json_path/json_*_field/xpath_* 解析规则
     default_port                     端口固定时使用（如代理列表只给 IP）
     concurrency/max_items            单源并发/保留上限（0=使用全局配置）

   解析规则示例：
     regex        : "\\d{1,3}(\\.\\d{1,3}){3}:\\d+"（有捕获组时取前两组拼 ip:port）
     json         : json_path="data"、json_ip_field="ip"、json_port_field="port"
     json_embed   : regex 先取出页面中的 JSON 文本，再按 json_*_field 解析
     xpath        : xpath_rows="//table//tr"、xpath_ip="./td[1]/text()"、xpath_port="./td[2]/text()"
     xpath_js     : 行内 JS 表达式还原 IP（如 proxynova），xpath_ip 指向 script 文本
     base64_regex : regex 捕获 base64 字符串后解码再提取
-------------------------------------------------
   Change Activity:
                   2026/11/27: v3.1 内置源配置化并按实测重建（下线失效源、新增可用源）
-------------------------------------------------
"""

SOURCE_SEED_VERSION = "3.4.0"

SOURCE_CATEGORIES = ["国内", "国外", "开源列表", "其他"]

DEFAULT_SOURCE_INTERVAL = 0

# 默认 IP:PORT 提取正则（严格：IPv4 四段 0-255 + 端口 1-65535）
DEFAULT_PROXY_REGEX = (
    r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d):"
    r"(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{3}|[1-9]\d{2}|[1-9]\d|[1-9])"
    r"(?![0-9])"
)

PARSER_TYPES = ["regex", "json", "json_embed", "xpath", "xpath_js", "base64_regex", "text"]

REQUEST_METHODS = ["GET", "POST"]

# 常见现代浏览器 UA（部分站点对旧 UA 直接 403）
MODERN_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def _source(**kwargs):
    record = {
        "name": "", "label": "", "category": "其他", "description": "",
        "enabled": True, "interval": 0, "priority": 0,
        "method": "GET", "use_proxy": True, "timeout": 15, "verify_tls": False,
        "headers": {}, "post_json": None, "delay": 0,
        "urls": [], "pages": 1, "page_start": 1, "page_size": 0,
        "follow": None, "parser": "regex",
        "regex": DEFAULT_PROXY_REGEX,
        "json_path": "", "json_ip_field": "ip", "json_port_field": "port",
        "json_proxy_field": "",
        "xpath_rows": "", "xpath_ip": "", "xpath_port": "",
        "default_port": 0, "encoding": "", "concurrency": 0, "max_items": 0,
    }
    record.update(kwargs)
    return record


def _raw_list(name, label, urls, description, max_items=0, concurrency=3):
    """GitHub raw / 纯文本列表类源（逐行 ip:port；默认不限量）。"""
    return _source(
        name=name, label=label, category="开源列表", description=description,
        urls=urls, parser="text", use_proxy=True, timeout=20,
        max_items=max_items, concurrency=concurrency,
    )


BUILTIN_SOURCES = [
    # ---------------- 国内站点 ----------------
    _source(
        name="kuaidaili", label="快代理（反爬暂停）", category="国内", enabled=False,
        description="快代理免费代理：站点已启用 JS 反爬挑战（返回挑战页），默认停用；如站点恢复可在后台启用或改 URL",
        urls=["https://www.kuaidaili.com/free/inha/{page}/",
              "https://www.kuaidaili.com/free/intr/{page}/"],
        pages=3, page_start=1, use_proxy=False, timeout=15, delay=3, concurrency=1,
        headers={"Referer": "https://www.kuaidaili.com/", "User-Agent": MODERN_UA},
        parser="xpath", xpath_rows="//table//tr",
        xpath_ip="./td[1]/text()", xpath_port="./td[2]/text()",
    ),
    _source(
        name="ip89", label="89免费代理", category="国内",
        description="89ip.cn 免费代理列表（HTML 表格）",
        urls=["https://www.89ip.cn/",
              "https://www.89ip.cn/index_2.html",
              "https://www.89ip.cn/index_3.html",
              "https://www.89ip.cn/index_4.html",
              "https://www.89ip.cn/index_5.html"],
        use_proxy=False, timeout=15, concurrency=2,
        parser="xpath", xpath_rows="//table//tr",
        xpath_ip="./td[1]/text()", xpath_port="./td[2]/text()",
    ),
    _source(
        name="proxyTools", label="ProxyTools", category="国内",
        description="cn.proxy-tools.com 免费代理（列表仅 IP，端口固定 80）",
        urls=["https://cn.proxy-tools.com/proxy",
              "https://cn.proxy-tools.com/proxy?page=2",
              "https://cn.proxy-tools.com/proxy?page=3",
              "https://cn.proxy-tools.com/proxy?page=4",
              "https://cn.proxy-tools.com/proxy?page=5"],
        use_proxy=True, timeout=15, concurrency=2,
        parser="xpath", xpath_rows="//table//tr",
        xpath_ip="./td[1]/text()", xpath_port="", default_port=80,
    ),
    _source(
        name="qiyunip", label="齐云代理", category="国内",
        description="qiyunip.com 免费代理（HTML 表格）",
        urls=["https://www.qiyunip.com/freeProxy/"],
        use_proxy=False, timeout=15,
        parser="xpath", xpath_rows="//table//tr",
        xpath_ip="./th[1]/text()", xpath_port="./th[2]/text()",
    ),

    # ---------------- 国外站点 / API ----------------
    _source(
        name="proxyListOrg", label="ProxyList.org", category="国外",
        description="proxy-list.org 免费代理（base64 编码）",
        urls=["https://proxy-list.org/english/index.php?p={page}"],
        pages=5, page_start=1, use_proxy=True, timeout=20, concurrency=3,
        parser="base64_regex", regex=r"Proxy\('([^']+)'\)",
    ),
    _source(
        name="proxyListPlus", label="ProxyListPlus", category="国外",
        description="list.proxylistplus.com HTTP/SSL/SOCKS5 列表（HTML 表格，第 1 列为国旗，IP/端口在第 2/3 列）",
        urls=["https://list.proxylistplus.com/Fresh-HTTP-Proxy-List-{page}",
              "https://list.proxylistplus.com/SSL-List-{page}",
              "https://list.proxylistplus.com/SOCKS-List-{page}"],
        pages=10, page_start=1, use_proxy=True, timeout=20, concurrency=3,
        parser="xpath", xpath_rows="//table//tr",
        xpath_ip="./td[2]/text()", xpath_port="./td[3]/text()",
    ),
    _source(
        name="geonode", label="Geonode API", category="国外",
        description="proxylist.geonode.com 开放 API（带匿名级/国家元数据）",
        urls=[
            "https://proxylist.geonode.com/api/proxy-list?limit=500&page={page}"
            "&sort_by=lastChecked&sort_type=desc&protocols=http,https",
            "https://proxylist.geonode.com/api/proxy-list?limit=500&page={page}"
            "&sort_by=lastChecked&sort_type=desc&protocols=socks5",
        ],
        pages=2, page_start=1, use_proxy=True, timeout=25, concurrency=2,
        parser="json", json_path="data",
        json_ip_field="ip", json_port_field="port",
        metadata={"anonymity_field": "anonymityLevel",
                  "region_fields": ["country", "city"]},
    ),
    _source(
        name="freeProxyWorld", label="FreeProxyWorld", category="国外",
        description="freeproxy.world 免费代理列表（HTML 表格）",
        urls=["https://www.freeproxy.world/?type=&anonymity=&country=&speed=&port=&page={page}"],
        pages=3, page_start=1, use_proxy=True, timeout=20, concurrency=2,
        parser="xpath", xpath_rows="//table//tr",
        xpath_ip="./td[1]/text()", xpath_port="./td[2]/a/text()",
    ),
    _source(
        name="proxyNova", label="ProxyNova", category="国外",
        description="proxynova.com 代理列表（IP 经 JS atob 混淆，需 quickjs 或内置降级解码）",
        urls=["https://www.proxynova.com/proxy-server-list/"],
        use_proxy=True, timeout=20,
        parser="xpath_js", xpath_rows="//*[@id='tbl_proxy_list']/tbody/tr",
        xpath_ip="./td[1]//script/text()", xpath_port="./td[2]/text()",
    ),
    _source(
        name="myProxyCom", label="My-Proxy", category="国外",
        description="my-proxy.com 免费代理列表（静态 HTML，正文逐行 ip:port）",
        urls=["https://www.my-proxy.com/free-proxy-list.html"],
        use_proxy=True, timeout=20,
        parser="regex", regex=r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+",
    ),

    # ---------------- GitHub raw 开源列表 ----------------
    _raw_list(
        "speedxList", "TheSpeedX/PROXY-List",
        ["https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
         "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks4.txt",
         "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt"],
        "GitHub TheSpeedX/PROXY-List（HTTP/SOCKS4/SOCKS5，实测 ~7500 条）",
        concurrency=3,
    ),
    _raw_list(
        "b4rc0deList", "B4RC0DE-TM/proxy-list",
        ["https://raw.githubusercontent.com/B4RC0DE-TM/proxy-list/main/HTTP.txt",
         "https://raw.githubusercontent.com/B4RC0DE-TM/proxy-list/main/SOCKS4.txt",
         "https://raw.githubusercontent.com/B4RC0DE-TM/proxy-list/main/SOCKS5.txt"],
        "GitHub B4RC0DE-TM 代理列表（HTTP，实测 ~3185 条）",
        concurrency=1,
    ),
    _raw_list(
        "hookzofSocks5", "hookzof/socks5_list",
        ["https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt"],
        "GitHub hookzof SOCKS5 列表（实测 ~5788 条）",
        concurrency=1,
    ),
    _raw_list(
        "monosansList", "monosans/proxy-list",
        ["https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
         "https://cdn.jsdelivr.net/gh/monosans/proxy-list@main/proxies/http.txt",
         "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt",
         "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks4.txt"],
        "GitHub monosans 代理列表（HTTP/SOCKS5，raw + jsDelivr 镜像兜底）",
        concurrency=2,
    ),
    _raw_list(
        "proxiflyList", "proxifly/free-proxy-list",
        ["https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt",
         "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/socks4/data.txt",
         "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/socks5/data.txt",
         "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/https/data.txt"],
        "GitHub proxifly 免费代理列表（HTTP/SOCKS4/SOCKS5，文本带协议前缀自动容错）",
        concurrency=3,
    ),
    _raw_list(
        "proxyscrapeList", "ProxyScrape v2",
        ["https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=http&proxy_format=protocolipport&format=text",
         "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=socks4&proxy_format=protocolipport&format=text",
         "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=socks5&proxy_format=protocolipport&format=text"],
        "ProxyScrape v4 开放接口（HTTP/SOCKS4/SOCKS5）",
        concurrency=3,
    ),
    _raw_list(
        "openproxylist", "openproxylist.xyz",
        ["https://api.openproxylist.xyz/http.txt",
         "https://api.openproxylist.xyz/socks4.txt",
         "https://api.openproxylist.xyz/socks5.txt"],
        "openproxylist.xyz 大列表（量大噪声多，已限额取样）",
        concurrency=3,
    ),
    _raw_list(
        "vakhovList", "vakhov/fresh-proxy-list",
        ["https://raw.githubusercontent.com/vakhov/fresh-proxy-list/master/http.txt",
         "https://raw.githubusercontent.com/vakhov/fresh-proxy-list/master/socks4.txt"],
        "GitHub vakhov 每日代理列表（HTTP/SOCKS4）",
        concurrency=2,
    ),
    _raw_list(
        "roosterkidList", "roosterkid/openproxylist",
        ["https://raw.githubusercontent.com/roosterkid/openproxylist/main/HTTPS_RAW.txt",
         "https://raw.githubusercontent.com/roosterkid/openproxylist/main/SOCKS5_RAW.txt"],
        "GitHub roosterkid 代理列表（HTTPS/SOCKS5）",
        concurrency=2,
    ),
    _raw_list(
        "ercinList", "ErcinDedeoglu/proxies",
        ["https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/http.txt",
         "https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/socks4.txt",
         "https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/socks5.txt"],
        "GitHub ErcinDedeoglu 大列表（HTTP/SOCKS4/SOCKS5，实测约 7 万条）",
        concurrency=3,
    ),
    _raw_list(
        "proxy4parsingList", "proxy4parsing/proxy-list",
        ["https://raw.githubusercontent.com/proxy4parsing/proxy-list/main/http.txt"],
        "GitHub proxy4parsing 大列表（HTTP，实测约 1.9 万条）",
        concurrency=2,
    ),
    _raw_list(
        "aliiList", "ALIILAPRO/Proxy",
        ["https://raw.githubusercontent.com/ALIILAPRO/Proxy/main/http.txt",
         "https://raw.githubusercontent.com/ALIILAPRO/Proxy/main/socks4.txt",
         "https://raw.githubusercontent.com/ALIILAPRO/Proxy/main/socks5.txt"],
        "GitHub ALIILAPRO 代理列表（HTTP/SOCKS4/SOCKS5）",
        concurrency=2,
    ),
    _raw_list(
        "hideipList", "zloi-user/hideip.me",
        ["https://raw.githubusercontent.com/zloi-user/hideip.me/main/http.txt",
         "https://raw.githubusercontent.com/zloi-user/hideip.me/main/socks4.txt",
         "https://raw.githubusercontent.com/zloi-user/hideip.me/main/socks5.txt"],
        "GitHub hideip.me 代理列表（HTTP/SOCKS4/SOCKS5）",
        concurrency=2,
    ),
    _source(
        name="cnFreeList", label="Lionkings 国内免费代理", category="国内",
        description="GitHub 国内免费代理列表（cnfree.txt，直连抓取）",
        urls=["https://raw.githubusercontent.com/saisuiu/Lionkings-Http-Proxys-Proxies/main/cnfree.txt"],
        parser="text", use_proxy=False, timeout=20, concurrency=1,
    ),
    _raw_list(
        "xyzsList", "xyzs996/free-proxy-health-list",
        ["https://raw.githubusercontent.com/xyzs996/free-proxy-health-list/main/http.txt",
         "https://raw.githubusercontent.com/xyzs996/free-proxy-health-list/main/https.txt",
         "https://raw.githubusercontent.com/xyzs996/free-proxy-health-list/main/socks4.txt",
         "https://raw.githubusercontent.com/xyzs996/free-proxy-health-list/main/socks5.txt"],
        "GitHub 每 30 分钟校验一次的免费代理列表（HTTP/HTTPS/SOCKS4/SOCKS5，实测约 5000 条）",
        concurrency=4,
    ),
    _raw_list(
        "stormsiaList", "stormsia/proxy-list",
        ["https://raw.githubusercontent.com/stormsia/proxy-list/main/http.txt",
         "https://raw.githubusercontent.com/stormsia/proxy-list/main/socks5.txt"],
        "GitHub stormsia 代理列表（HTTP/SOCKS5，带协议前缀自动容错）",
        concurrency=2,
    ),
    _source(
        name="proxyscrapeJson", label="ProxyScrape JSON（元数据）", category="开源列表",
        description="ProxyScrape 全量 JSON（含 anonymity 匿名额 / country / city 元数据，可直接预填）",
        urls=["https://raw.githubusercontent.com/ProxyScrape/free-proxy-list/main/proxies/all/data.json"],
        parser="json", json_path="",
        json_ip_field="ip", json_port_field="port",
        metadata={"anonymity_field": "anonymity",
                  "region_fields": ["country", "city"]},
        use_proxy=True, timeout=40, concurrency=1, max_response_bytes=4 * 1024 * 1024,
    ),
    _source(
        name="proxiflyJson", label="proxifly JSON（元数据）", category="开源列表",
        description="proxifly 全量 JSON（含 anonymity 匿名额与 geolocation 国家/城市元数据）",
        urls=["https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/all/data.json"],
        parser="json", json_path="",
        json_proxy_field="proxy",
        metadata={"anonymity_field": "anonymity",
                  "region_fields": ["geolocation.country", "geolocation.city"]},
        use_proxy=True, timeout=60, concurrency=1, max_response_bytes=8 * 1024 * 1024,
    ),
]

BUILTIN_INDEX = {item["name"]: item for item in BUILTIN_SOURCES}

BUILTIN_SOURCE_NAMES = [item["name"] for item in BUILTIN_SOURCES]
