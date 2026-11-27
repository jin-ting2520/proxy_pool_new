# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     dynamicFetcher
   Author :        jingting
   date：          2026/11/27
   Description :   自定义抓取源通用抓取器

   管理后台新增的抓取源不需要写代码，通过「URL + 解析规则」拉取：
      - parser=regex: 对响应文本执行正则，默认按 ip:port 提取
      - parser=json : 按 json_path 取值（支持 a.b.0.list 形式），再按正则/纯文本提取
   仅依赖 requests，任何异常都记录日志后跳过当前 URL，不影响其它源。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

import json
import logging
import re

import requests
import urllib3

from handler.configHandler import ConfigHandler

urllib3.disable_warnings()

logger = logging.getLogger(__name__)

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 单次响应最多解析 2MB，避免超大响应/恶意页面拖慢解析（也降低 ReDoS 影响面）
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

# 默认 ip:port 提取正则（端口 1-65535）
DEFAULT_REGEX = r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d):(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}|[1-5]\d{4}|[1-9]\d{3}|[1-9]\d{2}|[1-9]\d|[1-9])(?![0-9])"

_IP_PORT_RE = re.compile(DEFAULT_REGEX)


def _proxies_for(record, conf):
    """按源配置决定是否使用上游代理。"""
    if not record.get("use_proxy"):
        return None
    proxies = conf.proxies
    if isinstance(proxies, dict) and proxies:
        return proxies
    return None


def _flatten_json(value):
    """把任意 JSON 结构中的字符串叶子节点收集为列表。"""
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
    """按 a.b.0.c 形式取值；路径为空时返回原数据。"""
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


def _extract_candidates(text, regex):
    """从文本中提取候选代理字符串。"""
    pattern = re.compile(regex or DEFAULT_REGEX)
    matches = pattern.findall(text or "")
    candidates = []
    for match in matches:
        if isinstance(match, tuple):
            parts = [str(part).strip() for part in match if str(part).strip()]
            if len(parts) >= 2:
                candidates.append("%s:%s" % (parts[0], parts[1]))
            elif parts:
                candidates.append(parts[0])
        else:
            candidates.append(str(match).strip())
    # 正则有捕获组时可能只给出 ip，这里再补充扫描完整 ip:port
    if not candidates:
        candidates = _IP_PORT_RE.findall(text or "")
    return candidates


def _normalize_proxy(token):
    """把候选字符串规整成 ip:port，非法返回 None。"""
    if not token:
        return None
    token = str(token).strip()
    found = _IP_PORT_RE.findall(token)
    if found:
        return found[0]
    # 兼容 "\"1.2.3.4\",\"8080\"" 之类格式
    numbers = re.findall(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b[^\d]{0,4}(\d{1,5})\b", token)
    if numbers:
        ip, port = numbers[0]
        if 1 <= int(port) <= 65535:
            return "%s:%s" % (ip, port)
    return None


def _request_text(url, headers, proxies, timeout=15):
    """请求单个 URL，返回响应文本；失败抛异常（由调用方降级）。"""
    merged_headers = {
        "User-Agent": DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Connection": "keep-alive",
    }
    if isinstance(headers, dict):
        merged_headers.update(headers)
    last_error = None
    for attempt in range(2):
        try:
            response = requests.get(
                url,
                headers=merged_headers,
                proxies=proxies,
                timeout=(10, timeout),
                verify=False,
                allow_redirects=True,
            )
            response.raise_for_status()
            raw = response.content or b""
            if len(raw) > MAX_RESPONSE_BYTES:
                logger.info("自定义源响应过大，截断到 %s 字节: %s", MAX_RESPONSE_BYTES, url)
                raw = raw[:MAX_RESPONSE_BYTES]
            encoding = response.encoding or response.apparent_encoding or "utf-8"
            try:
                return raw.decode(encoding, "replace")
            except (LookupError, TypeError):
                return raw.decode("utf-8", "replace")
        except Exception as exc:  # 网络/HTTP 错误：重试一次
            last_error = exc
            logger.info("自定义源请求失败(第 %s 次) %s: %s", attempt + 1, url, exc)
    raise RuntimeError("请求失败: %s (%s)" % (url, last_error))


def fetch_custom_source(record, limit=None):
    """
    抓取自定义源，yield "ip:port"。
    :param record: SourceHandler 中的自定义源记录
    :param limit: 最多产出条数，None 表示不限
    """
    if not isinstance(record, dict):
        return
    urls = record.get("urls") or []
    parser = (record.get("parser") or "regex").lower()
    regex = record.get("regex") or ""
    json_path = record.get("json_path") or ""
    headers = record.get("headers") or {}
    conf = ConfigHandler()
    proxies = _proxies_for(record, conf)
    timeout = max(int(conf.verifyTimeout or 10), 10)

    seen = set()
    produced = 0
    for url in urls:
        try:
            text = _request_text(url, headers, proxies, timeout=timeout)
        except Exception as exc:
            logger.warning("自定义源 [%s] 抓取失败 %s: %s", record.get("name"), url, exc)
            continue

        if parser == "json":
            try:
                data = json.loads(text)
            except (TypeError, ValueError):
                logger.warning("自定义源 [%s] JSON 解析失败，回退按文本处理: %s", record.get("name"), url)
                data = None
            if data is not None:
                selected = _json_path_get(data, json_path)
                source_strings = _flatten_json(selected)
                candidates = []
                for item in source_strings:
                    candidates.extend(_extract_candidates(item, regex) if regex else _IP_PORT_RE.findall(item))
                    if not regex:
                        normalized = _normalize_proxy(item)
                        if normalized:
                            candidates.append(normalized)
            else:
                candidates = _extract_candidates(text, regex)
        else:
            candidates = _extract_candidates(text, regex)

        for candidate in candidates:
            proxy = _normalize_proxy(candidate)
            if not proxy or proxy in seen:
                continue
            seen.add(proxy)
            produced += 1
            yield proxy
            if limit and produced >= int(limit):
                logger.info("自定义源 [%s] 达到单次抓取上限 %s", record.get("name"), limit)
                return
