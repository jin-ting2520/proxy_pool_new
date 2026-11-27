# -*- coding: utf-8 -*-
"""管理后台前端契约静态检查（templates/admin.html + static/admin/*）
   Author :        jingting
   date：          2026/11/27

契约依据：docs/ADMIN_API.md
覆盖：
  - 前端引用的 /admin/api/* 路径全部存在于契约文档（含动态路径拼接）
  - 无外部 CDN / 字体 / 图片 URL；无 alert/confirm/prompt
  - admin.html 资源引用顺序（charts.js 先于 admin.js）与文件存在
  - admin.js 引用的 DOM id 全部存在于 admin.html
  - PPCharts 图表库 API、hash 路由与契约一致
  - node --check 语法检查（本机 node 不存在时 skip）
"""

import os
import re
import shutil
import subprocess
import unittest

import pp_test_support as support

ROOT = support.PROJECT_ROOT
ADMIN_HTML = os.path.join(ROOT, "templates", "admin.html")
ADMIN_CSS = os.path.join(ROOT, "static", "admin", "admin.css")
ADMIN_JS = os.path.join(ROOT, "static", "admin", "admin.js")
CHARTS_JS = os.path.join(ROOT, "static", "admin", "charts.js")
CONTRACT_DOC = os.path.join(ROOT, "docs", "ADMIN_API.md")

DYNAMIC = "{dyn}"


def read_text(path):
    with open(path, "r", encoding="utf-8") as file_obj:
        return file_obj.read()


def extract_contract_routes(doc_text):
    """从契约文档提取 /admin/api/* 路由，<name>/<proxy>/<command> 统一为动态段。"""
    routes = set()
    for match in re.finditer(r"/admin/api/[A-Za-z0-9_/<>.\-]+", doc_text):
        raw = match.group(0).rstrip(".-")
        segments = [DYNAMIC if seg.startswith("<") else seg
                    for seg in raw.split("/")]
        routes.add("/".join(segments))
    return routes


def extract_frontend_routes(js_text):
    """从 admin.js 提取前端调用的 /admin/api/* 路径。

    处理 `api('/sources/' + encodeURIComponent(name) + '/toggle')` 这类拼接：
    字符串字面量与 encodeURIComponent(...) 依次拼接，动态部分记为 {dyn}；
    JS 三元表达式中的多个字面量分别按独立路径处理。
    """
    routes = set()
    for line in js_text.splitlines():
        if "api(" not in line and "API_BASE" not in line and "'/actions/" not in line:
            continue
        if "function api(" in line:
            continue
        tokens = []
        for match in re.finditer(r"'(\/[^']*)'|encodeURIComponent\([^)]*\)", line):
            token = match.group(0)
            tokens.append(token[1:-1] if token.startswith("'") else DYNAMIC)
        if not tokens:
            continue
        # 三元表达式：每个路径字面量都是独立调用
        if "?" in line and ":" in line and not any(t == DYNAMIC for t in tokens):
            for token in tokens:
                routes.add("/admin/api" + token)
            continue
        joined = "".join(tokens)
        if not joined.startswith("/") or joined == "/admin/api":
            continue
        routes.add("/admin/api" + joined)
    return routes


def route_exists(frontend_route, contract_routes):
    front_segments = frontend_route.split("/")
    for route in contract_routes:
        route_segments = route.split("/")
        if len(route_segments) != len(front_segments):
            continue
        matched = True
        for front, contract in zip(front_segments, route_segments):
            if front == DYNAMIC or contract == DYNAMIC:
                continue
            if front != contract:
                matched = False
                break
        if matched:
            return True
    return False


class FrontendFilesTest(unittest.TestCase):
    def test_required_files_exist_and_not_empty(self):
        for path in (ADMIN_HTML, ADMIN_CSS, ADMIN_JS, CHARTS_JS):
            with self.subTest(path=path):
                self.assertTrue(os.path.isfile(path), "缺少前端文件: %s" % path)
                self.assertGreater(os.path.getsize(path), 0)

    def test_admin_html_asset_references(self):
        html = read_text(ADMIN_HTML)
        self.assertIn('href="/static/admin/admin.css"', html)
        charts_index = html.find('src="/static/admin/charts.js"')
        admin_index = html.find('src="/static/admin/admin.js"')
        self.assertGreaterEqual(charts_index, 0, "未引用 charts.js")
        self.assertGreaterEqual(admin_index, 0, "未引用 admin.js")
        self.assertLess(charts_index, admin_index, "charts.js 必须先于 admin.js 加载")
        self.assertIn('id="login-view"', html)
        self.assertIn('id="main-view"', html)

    def test_no_external_resources(self):
        # 只拦截「会真正加载外部资源」的引用；示例 URL（如 https://example.com/...）
        # 属于表单占位/文案，不是外部资源依赖。
        patterns = [
            r"<(?:script|link|img|iframe)[^>]+(?:src|href)=\"https?://",
            r"@import\s+(?:url\()?[\"']?https?://",
            r"url\(\s*[\"']?https?://",
            r"fetch\(\s*[\"']https?://",
            r"import\s+[^;]*from\s+[\"']https?://",
            r"//cdn[./]",
            r"cdnjs\.",
            r"unpkg\.com",
            r"jsdelivr",
            r"fonts\.googleapis",
            r"fonts\.gstatic",
        ]
        for path in (ADMIN_HTML, ADMIN_CSS, ADMIN_JS, CHARTS_JS):
            text = read_text(path)
            for pattern in patterns:
                with self.subTest(path=os.path.basename(path), pattern=pattern):
                    self.assertIsNone(re.search(pattern, text, re.IGNORECASE),
                                      "%s 存在外部资源引用: %s" % (path, pattern))

    def test_no_alert_confirm_prompt(self):
        pattern = re.compile(r"(?<![\w$])(alert|confirm|prompt)\s*\(")
        for path in (ADMIN_HTML, ADMIN_JS, CHARTS_JS):
            with self.subTest(path=os.path.basename(path)):
                self.assertIsNone(pattern.search(read_text(path)),
                                  "%s 使用了 alert/confirm/prompt" % path)

    def test_dom_ids_used_by_js_exist_in_html(self):
        html = read_text(ADMIN_HTML)
        js = read_text(ADMIN_JS)
        html_ids = set(re.findall(r'id="([^"]+)"', html))
        used_ids = set()
        for pattern in (r"el\('([^']+)'\)", r"getElementById\('([^']+)'\)",
                        r"querySelector\('#([A-Za-z0-9_-]+)'"):
            used_ids.update(re.findall(pattern, js))
        self.assertTrue(used_ids, "未能从 admin.js 提取 DOM id")
        missing = sorted(used_ids - html_ids)
        self.assertEqual(missing, [], "admin.js 引用了不存在的 DOM id: %s" % missing)

    def test_hash_routes_present(self):
        content = read_text(ADMIN_JS) + read_text(ADMIN_HTML)
        for route in ("#/dashboard", "#/sources", "#/config", "#/proxies", "#/logs"):
            with self.subTest(route=route):
                self.assertIn(route, content)


class V31SourceFormContractTest(unittest.TestCase):
    """v3.1 抓取源配置化：前端表单需覆盖契约 §10.1 的完整字段与解析器。"""

    SOURCE_FIELDS = [
        "method", "use_proxy", "timeout", "verify_tls", "headers", "post_json",
        "delay", "urls", "pages", "page_start", "page_size", "follow", "parser",
        "regex", "json_path", "json_ip_field", "json_port_field",
        "json_proxy_field", "xpath_rows", "xpath_ip", "xpath_port",
        "default_port", "encoding", "concurrency", "max_items",
    ]
    PARSERS = ["regex", "json", "json_embed", "xpath", "xpath_js",
               "base64_regex", "text"]

    def test_source_form_fields_present(self):
        js = read_text(ADMIN_JS)
        for field in self.SOURCE_FIELDS:
            with self.subTest(field=field):
                self.assertIn(field, js, "前端表单缺少字段 %s" % field)

    def test_parser_types_present(self):
        js = read_text(ADMIN_JS)
        for parser in self.PARSERS:
            with self.subTest(parser=parser):
                self.assertIn("'%s'" % parser, js, "前端缺少解析器 %s" % parser)

    def test_source_reset_action_present(self):
        js = read_text(ADMIN_JS)
        self.assertIn("/reset", js)
        self.assertIn("恢复默认", js)
        html = read_text(ADMIN_HTML)
        for button_id in ("btn-region-backfill", "btn-anonymity-backfill"):
            with self.subTest(button_id=button_id):
                self.assertIn('id="%s"' % button_id, html)


class ChartsLibraryTest(unittest.TestCase):
    def test_ppcharts_global_and_methods(self):
        charts = read_text(CHARTS_JS)
        self.assertIn("window.PPCharts", charts)
        for method in ("line", "bar", "stackedBar", "donut", "gauge",
                       "sparkline", "destroy"):
            with self.subTest(method=method):
                self.assertRegex(charts, r"\b%s\s*:\s*function" % method)

    def test_charts_uses_no_external_lib(self):
        charts = read_text(CHARTS_JS)
        patterns = [r"\becharts\b", r"\bHighcharts\b", r"\bgoogle\.charts\b",
                    r"\bd3\s*\.", r"\bjQuery\b", r"\$\(\)", r"\bnew\s+Chart\s*\("]
        for pattern in patterns:
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, charts, re.IGNORECASE),
                                  "charts.js 引用了外部图表库: %s" % pattern)


class ApiContractTest(unittest.TestCase):
    def test_frontend_api_paths_exist_in_contract(self):
        doc_routes = extract_contract_routes(read_text(CONTRACT_DOC))
        self.assertTrue(doc_routes, "未能从 docs/ADMIN_API.md 解析出任何路由")
        frontend_routes = extract_frontend_routes(read_text(ADMIN_JS))
        self.assertTrue(frontend_routes, "未能从 admin.js 提取任何 API 路径")
        missing = sorted(route for route in frontend_routes
                         if not route_exists(route, doc_routes))
        self.assertEqual(missing, [], "前端调用了契约文档中不存在的接口: %s" % missing)

    def test_contract_routes_are_covered(self):
        # 契约中的核心接口应至少被前端引用一次（避免前端漏实现整个页面接口）
        doc_routes = extract_contract_routes(read_text(CONTRACT_DOC))
        frontend_routes = extract_frontend_routes(read_text(ADMIN_JS))
        required = [
            "/admin/api/session", "/admin/api/login", "/admin/api/logout",
            "/admin/api/overview", "/admin/api/charts", "/admin/api/sources",
            "/admin/api/sources/check", "/admin/api/sources/check/status",
            "/admin/api/sources/history", "/admin/api/config",
            "/admin/api/config/reset", "/admin/api/proxies",
            "/admin/api/proxies/clear", "/admin/api/proxies/export",
            "/admin/api/proxies/test", "/admin/api/actions/fetch",
            "/admin/api/actions/check", "/admin/api/actions/source-check",
            "/admin/api/actions/status", "/admin/api/logs", "/admin/api/health",
        ]
        for route in required:
            with self.subTest(route=route):
                self.assertIn(route, doc_routes, "契约文档缺少接口 %s" % route)
                self.assertTrue(route_exists(route, frontend_routes),
                                "前端未实现接口 %s" % route)


class NodeSyntaxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = None
        candidates = [
            r"D:/Program Files/nodejs/node.exe",
            r"C:/Program Files/nodejs/node.exe",
        ]
        for candidate in candidates:
            if os.path.isfile(candidate):
                cls.node = candidate
                break
        if cls.node is None:
            for name in ("node", "node.exe"):
                cls.node = shutil.which(name)
                if cls.node:
                    break

    def check(self, path):
        if not self.node:
            self.skipTest("本机未安装 node，跳过 JS 语法检查")
        result = subprocess.run([self.node, "--check", path],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0,
                         "%s 语法检查失败: %s" % (path, result.stderr))

    def test_admin_js_syntax(self):
        self.check(ADMIN_JS)

    def test_charts_js_syntax(self):
        self.check(CHARTS_JS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
