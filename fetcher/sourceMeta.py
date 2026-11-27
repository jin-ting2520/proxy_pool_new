# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     sourceMeta
   Author :        jingting
   date：          2026/11/27
   Description :   内置抓取源元数据（名称、展示名、分类、说明）

   与 fetcher/proxyFetcher.py 中的抓取方法一一对应。新增内置抓取方法时，
   请同时在此登记元数据，否则管理后台无法展示该源（抓取逻辑本身仍可通过
   兜底扫描发现）。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

# 内置抓取源元数据：name 必须与 ProxyFetcher 中的静态方法同名
BUILTIN_SOURCES = [
    {"name": "freeProxy01", "label": "站大爷", "category": "国内",
     "description": "站大爷免费代理 https://www.zdaye.com/dayProxy.html"},
    {"name": "freeProxy02", "label": "FreeProxyList", "category": "国外",
     "description": "free-proxy-list.net 免费代理列表"},
    {"name": "freeProxy03", "label": "快代理", "category": "国内",
     "description": "快代理免费代理列表 https://www.kuaidaili.com"},
    {"name": "freeProxy04", "label": "稻壳代理", "category": "国内",
     "description": "稻壳代理开放数据 https://www.docip.net"},
    {"name": "freeProxy05", "label": "ProxyList", "category": "国外",
     "description": "proxy-list.org 免费代理列表"},
    {"name": "freeProxy06", "label": "ProxyListPlus", "category": "国外",
     "description": "list.proxylistplus.com HTTP/SOCKS 列表"},
    {"name": "freeProxy07", "label": "Geonode", "category": "国外",
     "description": "proxylist.geonode.com 开放 API"},
    {"name": "freeProxy08", "label": "FreeProxyWorld", "category": "国外",
     "description": "freeproxy.world 免费代理列表"},
    {"name": "freeProxy09", "label": "FreeProxyListCC", "category": "国外",
     "description": "freeproxylist.cc 服务器列表"},
    {"name": "freeProxy10", "label": "ProxyTools", "category": "国内",
     "description": "cn.proxy-tools.com 免费代理"},
    {"name": "freeProxy11", "label": "小幻代理", "category": "国内",
     "description": "ip.ihuan.me 今日代理"},
    {"name": "freeProxy12", "label": "89免费代理", "category": "国内",
     "description": "89ip.cn 免费代理列表"},
    {"name": "freeProxy13", "label": "齐云代理", "category": "国内",
     "description": "qiyunip.com 免费代理"},
    {"name": "freeProxy14", "label": "Proxy5", "category": "国外",
     "description": "proxy5.net 免费代理列表"},
    {"name": "freeProxy15", "label": "ProxyNova", "category": "国外",
     "description": "proxynova.com 代理列表（JS 混淆解码）"},
    {"name": "freeProxy16", "label": "ProxyDB", "category": "国外",
     "description": "proxydb.net 开放接口"},
    {"name": "customProxy01", "label": "开源代理列表合集", "category": "开源列表",
     "description": "GitHub / proxy-list.download / proxyscrape / openproxylist 等 16 个公开列表"},
]

BUILTIN_INDEX = {item["name"]: item for item in BUILTIN_SOURCES}

BUILTIN_SOURCE_NAMES = [item["name"] for item in BUILTIN_SOURCES]

# 自定义源分类（管理后台下拉选项）
SOURCE_CATEGORIES = ["国内", "国外", "开源列表", "其他"]

# 自定义源默认抓取间隔（分钟，0=跟随全局 FETCH_INTERVAL）
DEFAULT_SOURCE_INTERVAL = 0
