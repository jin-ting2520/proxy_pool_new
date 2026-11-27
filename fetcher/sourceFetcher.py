# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     sourceFetcher
   Description :   通用抓取源抓取引擎（v3.1）

   内置源与自定义源统一走本引擎：根据源记录中的 URL / 请求配置 / 解析规则抓取代理，
   支持：多 URL 并发、分页模板、二次请求（follow）、自定义 Header/POST JSON、
         regex/json/json_embed/xpath/xpath_js/base64_regex/text 七种解析器、
         固定端口、响应编码、单源并发与保留上限。

   设计目标：
     - 所有内置源都能在管理后台以配置形式编辑，不再需要改代码
     - 单源内部并发抓取（替代旧版逐 URL sleep 的串行方式），显著缩短抓取耗时
-------------------------------------------------
   Change Activity:
                   2026/11/27: v3.1 新增（替代 dynamicFetcher，统一内置/自定义源抓取）
-------------------------------------------------
"""

import ast
import base64
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import urllib3
from lxml import etree

from handler.configHandler import ConfigHandler

try:  # quickjs 可选：仅 Web 页面内嵌 JS 还原 IP 时使用
    import quickjs as _quickjs
except Exception:  # pragma: no cover
    _quickjs = None

urllib3.disable_warnings()

logger = logging.getLogger(__name__)

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 单次响应最多解析 2MB，避免超大响应拖慢解析
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

STRICT_PROXY_REGEX = (
    r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d):"
    r"(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{3}|[1-9]\d{2}|[1-9]\d|[1-9])"
    r"(?![0-9])"
)
_PROXY_RE = re.compile(STRICT_PROXY_REGEX)

_thread_local = threading.local()
_js_ctx = _quickjs.Context() if _quickjs is not None else None


# ---------------------------------------------------------------------- #
# 工具函数
# ---------------------------------------------------------------------- #
def _session():
    """每线程复用一个 requests.Session（连接池复用，减少握手开销）。"""
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=0)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        _thread_local.session = session
    return session


def _redos_safe(pattern_text):
    """简单 ReDoS 形态检查（与管理后台校验保持一致）。"""
    if not pattern_text:
        return True
    if len(pattern_text) > 500:
        return False
    for pattern in (
        re.compile(r"\([^()]*(?:\*|\+)[^()]*\)\s*(?:[*+]|\{\d+,\})"),
        re.compile(r"\([^()]*\|[^()]*\)\s*(?:[*+]|\{\d+,\})"),
        re.compile(r"\([^()]*\|[^()]*\)[+*]"),
    ):
        if pattern.search(pattern_text):
            return False
    return True


def _normalize_proxy(token, default_port=0):
    """把候选字符串规整为 ip:port；无法识别返回 None。"""
    if token is None:
        return None
    token = str(token).strip()
    if not token:
        return None
    found = _PROXY_RE.findall(token)
    if found:
        return found[0]
    if default_port:
        numbers = re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", token)
        if numbers:
            return "%s:%s" % (numbers[0], int(default_port))
    return None


def _split_proxy_fields(ip_text, port_text, default_port=0):
    """把 IP 文本与端口文本拼成 ip:port。"""
    ip = str(ip_text or "").strip()
    port = str(port_text or "").strip()
    ip = ip.replace("\n", "").replace("\t", "").strip()
    if not ip:
        return None
    if not port and default_port:
        port = str(int(default_port))
    if not port:
        # IP 文本里本身就带端口
        return _normalize_proxy(ip, default_port)
    match = re.search(r"((?:\d{1,3}\.){3}\d{1,3})", ip)
    if not match:
        return None
    return _normalize_proxy("%s:%s" % (match.group(1), port), default_port)


def _extract_by_regex(text, pattern_text, default_port=0):
    """按正则提取代理；有捕获组时取前两组拼 ip:port。"""
    if not text:
        return []
    if not pattern_text or not _redos_safe(pattern_text):
        pattern_text = STRICT_PROXY_REGEX
    try:
        matches = re.findall(pattern_text, text)
    except re.error:
        matches = []
    results = []
    for match in matches:
        if isinstance(match, tuple):
            parts = [str(part).strip() for part in match if str(part).strip()]
            if len(parts) >= 2:
                results.append(_split_proxy_fields(parts[0], parts[1], default_port))
            elif parts:
                results.append(_normalize_proxy(parts[0], default_port))
        else:
            results.append(_normalize_proxy(match, default_port))
    if not results:
        results = [_normalize_proxy(item, default_port) for item in _PROXY_RE.findall(text)]
    return [item for item in results if item]


def _flatten_json(value):
    """收集 JSON 中所有字符串/数字叶子节点。"""
    result = []
    if isinstance(value, dict):
        for sub in value.values():
            result.extend(_flatten_json(sub))
    elif isinstance(value, (list, tuple)):
        for sub in value:
            result.extend(_flatten_json(sub))
    elif isinstance(value, str):
        result.append(value)
    elif isinstance(value, (int, float)):
        result.append(str(value))
    return result


def _json_path_get(data, path):
    if not path:
        return data
    current = data
    for token in str(path).split("."):
        if token == "":
            continue
        if isinstance(current, list):
            try:
                current = current[int(token)]
            except (ValueError, IndexError):
                return None
        elif isinstance(current, dict):
            current = current.get(token)
        else:
            return None
        if current is None:
            return None
    return current


DEFAULT_ANONYMITY_MAP = {
    "elite": 2, "high": 2, "高匿": 2, "高匿名": 2,
    "anonymous": 1, "anon": 1, "匿名": 1,
    "transparent": 0, "trans": 0, "透明": 0,
}


def _metadata_level(meta, raw):
    """把源自带匿名级别字符串映射为 0/1/2；无法识别返回 None。"""
    if raw is None:
        return None
    key = str(raw).strip().lower()
    mapping = meta.get("anonymity_map")
    value = None
    if isinstance(mapping, dict):
        for map_key, map_value in mapping.items():
            if str(map_key).strip().lower() == key:
                value = map_value
                break
    if value is None:
        value = DEFAULT_ANONYMITY_MAP.get(key)
    try:
        value = int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return value if value in (0, 1, 2) else None


def _metadata_entry(record, proxy, item):
    """按源配置的 metadata 抽取匿名额/地区，返回 "ip:port" 或 {proxy, anonymous, region}。"""
    meta = record.get("metadata")
    if not isinstance(meta, dict) or not meta:
        return proxy
    entry = {"proxy": proxy}
    if isinstance(item, dict):
        field = meta.get("anonymity_field")
        if field:
            level = _metadata_level(meta, _json_path_get(item, field))
            if level is not None:
                entry["anonymous"] = level
        fields = meta.get("region_fields")
        if not fields and meta.get("region_field"):
            fields = [meta.get("region_field")]
        parts = []
        if isinstance(fields, list):
            for region_field in fields:
                if not region_field:
                    continue
                value = _json_path_get(item, str(region_field))
                if isinstance(value, (dict, list)) or value is None:
                    continue
                text_value = str(value).strip()
                if text_value and text_value not in ("0", "null", "None"):
                    parts.append(text_value)
        if parts:
            entry["region"] = " ".join(parts)
    return entry if len(entry) > 1 else proxy


def _parse_json_value(record, data):
    """按 json_path/json_*_field 从 JSON 数据中提取代理（支持 metadata 元数据）。"""
    selected = _json_path_get(data, record.get("json_path"))
    if selected is None:
        return []
    default_port = int(record.get("default_port") or 0)
    pairs = []
    proxy_field = record.get("json_proxy_field") or ""
    ip_field = record.get("json_ip_field") or ""
    port_field = record.get("json_port_field") or ""
    items = selected if isinstance(selected, list) else [selected]
    for item in items:
        if isinstance(item, dict):
            proxy = ""
            if proxy_field and item.get(proxy_field):
                proxy = _normalize_proxy(item.get(proxy_field), default_port)
            elif ip_field and item.get(ip_field) is not None:
                proxy = _split_proxy_fields(item.get(ip_field), item.get(port_field), default_port)
            if proxy:
                pairs.append((proxy, item))
        elif isinstance(item, str):
            if ip_field and re.match(r"^[\d\.]+$", item.strip()) and port_field:
                proxy = _split_proxy_fields(item, "", default_port)
            else:
                proxy = _normalize_proxy(item, default_port)
            if proxy:
                pairs.append((proxy, item))
    if not pairs:
        return [proxy for proxy in (_normalize_proxy(text, default_port)
                                    for text in _flatten_json(selected)) if proxy]
    results = []
    for proxy, item in pairs:
        results.append(_metadata_entry(record, proxy, item))
    return results


def _decode_atob(js_code):
    """把 JS 中的 atob("base64") 还原成字符串字面量。"""
    pattern = re.compile(r'atob\("([^"]+)"\)')

    def _repl(match):
        try:
            return '"%s"' % base64.b64decode(match.group(1)).decode("utf-8")
        except Exception:
            return match.group(0)

    return pattern.sub(_repl, js_code)


def _eval_js(expression):
    """执行页面内 JS 表达式：先还原 atob，优先 quickjs，失败时回退字符串拼接解析。"""
    expression = _decode_atob(str(expression or "").strip())
    if _js_ctx is not None:
        try:
            return _js_ctx.eval(expression)
        except Exception as exc:
            logger.debug("quickjs 执行失败，尝试本地降级: %s", exc)
    parts = [part.strip() for part in expression.split("+") if part.strip()]
    values = []
    for part in parts:
        try:
            values.append(str(ast.literal_eval(part)))
        except (ValueError, SyntaxError):
            raise RuntimeError("quickjs 不可用，无法解析 JS 表达式: %s" % expression[:80])
    return "".join(values)


def _extract_js_expr(js_text):
    """取出脚本里第一个括号表达式（如 (atob("...")) 或 ("a"+"b")）。"""
    text = str(js_text or "")
    start = text.find("(")
    end = text.rfind(")")
    if start == -1 or end == -1 or end <= start:
        return text.strip()
    return text[start + 1:end]


# ---------------------------------------------------------------------- #
# 请求与解析
# ---------------------------------------------------------------------- #
def _request_config(record, conf):
    # 单源 use_proxy 与全局 USE_PROXY 同时开启时才使用上游代理
    use_proxy = bool(record.get("use_proxy", True))
    proxies = None
    if use_proxy:
        try:
            if bool(getattr(conf, "useProxy", False)):
                raw = conf.proxies
                if isinstance(raw, dict) and raw:
                    proxies = raw
        except Exception:
            proxies = None
    try:
        timeout = max(3, min(int(record.get("timeout") or conf.verifyTimeout or 15), 120))
    except Exception:
        timeout = 15
    headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Connection": "keep-alive",
    }
    if isinstance(record.get("headers"), dict):
        for key, value in record["headers"].items():
            if isinstance(key, str) and isinstance(value, str):
                headers[key] = value
    return {
        "method": str(record.get("method") or "GET").upper(),
        "proxies": proxies,
        "timeout": timeout,
        "verify": bool(record.get("verify_tls")),
        "headers": headers,
    }


def _do_request(record, url, request_config, session, post_body=None):
    config = request_config
    response = None
    if config["method"] == "POST":
        body = post_body if post_body is not None else record.get("post_json")
        if isinstance(body, dict):
            response = session.post(url, json=body, headers=config["headers"],
                                    proxies=config["proxies"], timeout=(10, config["timeout"]),
                                    verify=config["verify"], allow_redirects=True)
        else:
            response = session.post(url, data=body, headers=config["headers"],
                                    proxies=config["proxies"], timeout=(10, config["timeout"]),
                                    verify=config["verify"], allow_redirects=True)
    else:
        response = session.get(url, headers=config["headers"], proxies=config["proxies"],
                               timeout=(10, config["timeout"]), verify=config["verify"],
                               allow_redirects=True)
    response.raise_for_status()
    raw = response.content or b""
    try:
        max_bytes = int(record.get("max_response_bytes") or 0)
    except (TypeError, ValueError):
        max_bytes = 0
    if max_bytes <= 0:
        max_bytes = MAX_RESPONSE_BYTES
    max_bytes = max(1024, min(max_bytes, 20 * 1024 * 1024))
    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    encoding = record.get("encoding") or response.encoding or response.apparent_encoding or "utf-8"
    try:
        return raw.decode(encoding, "replace")
    except (LookupError, TypeError):
        return raw.decode("utf-8", "replace")


def _parse_xpath(record, text):
    default_port = int(record.get("default_port") or 0)
    try:
        tree = etree.HTML(text)
    except Exception:
        return []
    if tree is None:
        return []
    rows_expr = record.get("xpath_rows") or ""
    if not rows_expr:
        return []
    try:
        rows = tree.xpath(rows_expr)
    except Exception:
        return []
    results = []
    is_js = (record.get("parser") == "xpath_js")
    for row in rows:
        try:
            ip_nodes = row.xpath(record.get("xpath_ip") or "")
            port_nodes = row.xpath(record.get("xpath_port") or "") if record.get("xpath_port") else []
        except Exception:
            continue
        ip_text = "".join(str(node) for node in ip_nodes).strip() if ip_nodes else ""
        port_text = "".join(str(node) for node in port_nodes).strip() if port_nodes else ""
        if not ip_text:
            proxy = ""
        elif is_js:
            try:
                ip_text = _eval_js(_extract_js_expr(ip_text))
            except Exception:
                continue
            proxy = _split_proxy_fields(ip_text, port_text, default_port)
        else:
            proxy = _split_proxy_fields(ip_text, port_text, default_port)
        if not proxy:
            # XPath 列偏移/页面结构微调时的防御：从整行文本中兜底提取「IP 端口」两列
            row_text = " ".join(str(text_part) for text_part in row.itertext())
            fallback = _extract_by_regex(
                row_text, r"(\d{1,3}(?:\.\d{1,3}){3})\s+(\d{1,5})", default_port)
            proxy = fallback[0] if fallback else ""
        if proxy:
            results.append(proxy)
    return results


def _parse_text_response(record, text):
    parser = (record.get("parser") or "regex").lower()
    default_port = int(record.get("default_port") or 0)
    regex = record.get("regex") or ""
    if parser == "regex":
        return _extract_by_regex(text, regex, default_port)
    if parser == "base64_regex":
        pattern = regex or r"([A-Za-z0-9+/=]{8,})"
        results = []
        try:
            matches = re.findall(pattern, text)
        except re.error:
            matches = []
        for match in matches:
            value = match if isinstance(match, str) else (match[0] if match else "")
            try:
                decoded = base64.b64decode(value).decode("utf-8", "replace")
            except Exception:
                continue
            results.extend(_extract_by_regex(decoded, "", default_port))
        return results
    if parser == "json":
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return _extract_by_regex(text, regex, default_port)
        return _parse_json_value(record, data)
    if parser == "json_embed":
        pattern = regex or r"(\{[\s\S]*\}|\[[\s\S]*\])"
        try:
            match = re.search(pattern, text)
        except re.error:
            match = None
        if not match:
            return _extract_by_regex(text, "", default_port)
        payload = match.group(1)
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            return []
        return _parse_json_value(record, data)
    if parser == "xpath":
        return _parse_xpath(record, text)
    if parser == "xpath_js":
        return _parse_xpath(record, text)
    if parser == "text":
        results = []
        for line in str(text or "").splitlines():
            line = line.strip()
            if not line:
                continue
            results.extend(_extract_by_regex(line, regex, default_port) or [])
        return results
    return _extract_by_regex(text, regex, default_port)


def _fetch_one_url(record, url, request_config, post_body=None):
    """抓取单个 URL（含 follow 二次请求）并解析出代理列表。"""
    try:
        delay = float(record.get("delay") or 0)
    except (TypeError, ValueError):
        delay = 0
    if delay > 0:
        time.sleep(min(delay, 10))
    session = _session()
    text = _do_request(record, url, request_config, session, post_body)
    follow = record.get("follow")
    if isinstance(follow, dict):
        link_regex = follow.get("link_regex") or ""
        prefix = follow.get("prefix") or ""
        match = re.search(link_regex, text) if link_regex else None
        if match:
            link = match.group(1)
            second_url = link if link.startswith("http") else prefix + link
            text = _do_request(record, second_url, request_config, session)
    return _parse_text_response(record, text)


def _expand_urls(record):
    """展开 URL 列表与分页模板，返回 [(url, post_body_override)]。"""
    urls = record.get("urls") or []
    if isinstance(urls, str):
        urls = [line.strip() for line in urls.splitlines() if line.strip()]
    expanded = []
    pages = max(1, int(record.get("pages") or 1))
    raw_page_start = record.get("page_start")
    page_start = 1 if raw_page_start is None or raw_page_start == "" else int(raw_page_start)
    page_size = int(record.get("page_size") or 0)
    post_json = record.get("post_json")
    for url in urls:
        url = str(url).strip()
        if not url:
            continue
        if "{page}" in url or "{offset}" in url:
            for index in range(pages):
                page = page_start + index
                offset = index * page_size if page_size else page
                target = url.replace("{page}", str(page)).replace("{offset}", str(offset))
                body = None
                if isinstance(post_json, dict):
                    body = json.loads(json.dumps(post_json, ensure_ascii=False)
                                      .replace('"{offset}"', str(offset)))
                expanded.append((target, body))
        else:
            expanded.append((url, None))
    return expanded


def fetch_source(record, limit=None):
    """
    抓取一个配置化抓取源，逐条 yield "ip:port"。
    :param record: SourceHandler 返回的源记录（含 urls/parser/... 配置）
    :param limit: 最多产出条数（None 时使用源配置/全局配置）
    """
    if not isinstance(record, dict):
        return
    try:
        conf = ConfigHandler()
    except Exception:
        conf = None
    urls = _expand_urls(record)
    if not urls:
        logger.warning("抓取源 [%s] 未配置 URL，跳过", record.get("name"))
        return
    request_config = _request_config(record, conf)
    try:
        concurrency = int(record.get("concurrency") or getattr(conf, "fetchSourceConcurrency", 5) or 5)
    except Exception:
        concurrency = 5
    concurrency = max(1, min(concurrency, 20))
    max_items = limit or int(record.get("max_items") or 0) or (
        int(getattr(conf, "fetchMaxProxiesPerSource", 0) or 0))
    seen = set()
    produced = 0
    name = record.get("name")

    def _entry_proxy(entry):
        if isinstance(entry, dict):
            return str(entry.get("proxy") or "").strip()
        return str(entry or "").strip()

    if len(urls) == 1:
        try:
            for proxy in _fetch_one_url(record, urls[0][0], request_config, urls[0][1]):
                key = _entry_proxy(proxy)
                if key and key not in seen:
                    seen.add(key)
                    produced += 1
                    yield proxy
                    if max_items and produced >= max_items:
                        return
        except Exception as exc:
            logger.warning("抓取源 [%s] 抓取失败 %s: %s", name, urls[0][0], exc)
        return

    executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="source-%s" % name)
    try:
        futures = {
            executor.submit(_fetch_one_url, record, url, request_config, body): url
            for url, body in urls
        }
        for future in as_completed(futures):
            url = futures[future]
            try:
                proxies = future.result()
            except Exception as exc:
                logger.warning("抓取源 [%s] 抓取失败 %s: %s", name, url, exc)
                continue
            for proxy in proxies:
                key = _entry_proxy(proxy)
                if not key or key in seen:
                    continue
                seen.add(key)
                produced += 1
                yield proxy
                if max_items and produced >= max_items:
                    for pending in futures:
                        pending.cancel()
                    return
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
