# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     sourceHandler
   Description :   抓取源注册表（v3.1：内置源全部配置化）

   存储结构（Redis）：
       proxy_pool:sources             hash  name -> 完整源配置 JSON（内置 + 自定义）
       proxy_pool:sources:seed_version     内置源种子版本（用于升级时自动补充新内置源）
       proxy_pool:source_overrides    hash  旧版内置源覆盖项（仅迁移用，迁移后保留兼容）

   v3.1 变化：
     - 内置源不再写死在代码里，而是由 fetcher/sourceMeta.py 的种子定义初始化到 Redis，
       之后与自定义源完全一致：可在管理后台修改 URL、解析规则、请求头、启停等；
       PUT 接口不再限制内置源字段（仅名称不可改），并提供「恢复默认」能力。
     - 所有源统一由 fetcher/sourceFetcher.py 按配置抓取。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
                   2026/11/27: v3.1 内置源配置化 + 统一源配置模型 + 恢复默认
-------------------------------------------------
"""

import ipaddress
import json
import logging
import re
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

from db.kvStore import get_store
from fetcher.sourceMeta import (
    BUILTIN_INDEX,
    BUILTIN_SOURCES,
    DEFAULT_SOURCE_INTERVAL,
    PARSER_TYPES,
    REQUEST_METHODS,
    SOURCE_CATEGORIES,
    SOURCE_SEED_VERSION,
)

logger = logging.getLogger(__name__)

SOURCES_HASH = "proxy_pool:sources"
SEED_VERSION_KEY = "proxy_pool:sources:seed_version"
LEGACY_OVERRIDES_HASH = "proxy_pool:source_overrides"

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,31}$")

_PRIVATE_HOSTNAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}
_UNSAFE_REGEX_PATTERNS = [
    # 内层含无界量词的捕获组再被无界量词修饰：(a+)+、(.*)*
    re.compile(r"\([^()]*(?:\*|\+)[^()]*\)\s*(?:[*+]|\{\d+,\})"),
    # 含交替的捕获组被无界量词修饰：(a|a?)+、(a|ab)*
    re.compile(r"\([^()]*\|[^()]*\)\s*(?:[*+]|\{\d+,\})"),
    # 交替分支存在前缀包含且整体重复：(a|a?)+ 已覆盖；(a|ab)+ 同类风险
    re.compile(r"\([^()]*\|[^()]*\)[+*]"),
]
_MAX_REGEX_LENGTH = 500

# 缓存（跨进程修改靠 TTL 生效）
_CACHE_TTL = 2.0
_cache = {"ts": 0.0, "data": None}
_cache_lock = threading.RLock()
_seed_lock = threading.Lock()

# 新建自定义源的默认请求/解析字段
DEFAULT_REQUEST_FIELDS = {
    "method": "GET",
    "use_proxy": False,
    "timeout": 15,
    "verify_tls": False,
    "headers": {},
    "post_json": None,
    "delay": 0,
}
DEFAULT_PARSE_FIELDS = {
    "urls": [],
    "pages": 1,
    "page_start": 1,
    "page_size": 0,
    "follow": None,
    "parser": "regex",
    "regex": "",
    "json_path": "",
    "json_ip_field": "ip",
    "json_port_field": "port",
    "json_proxy_field": "",
    "xpath_rows": "",
    "xpath_ip": "",
    "xpath_port": "",
    "default_port": 0,
    "encoding": "",
    "concurrency": 0,
    "max_items": 0,
    "max_response_bytes": 0,
    "metadata": {},
}
EDITABLE_FIELDS = set(DEFAULT_REQUEST_FIELDS) | set(DEFAULT_PARSE_FIELDS) | {
    "label", "category", "description", "enabled", "interval", "priority",
}


class SourceError(ValueError):
    """抓取源操作错误，field 用于前端定位表单字段。"""

    def __init__(self, message, field=None, code="invalid_source"):
        super(SourceError, self).__init__(message)
        self.message = message
        self.field = field
        self.code = code


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _is_private_url(url):
    """判断 URL 是否指向内网/本机地址（SSRF 防护）。"""
    try:
        hostname = (urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    if not hostname:
        return False
    if hostname in _PRIVATE_HOSTNAMES or hostname.endswith(".local") or hostname.endswith(".internal"):
        return True
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return bool(address.is_private or address.is_loopback or address.is_link_local
                or address.is_reserved or address.is_unspecified)


def _private_url_allowed():
    try:
        from handler.configHandler import ConfigHandler
        return bool(ConfigHandler().sourceAllowPrivateUrl)
    except Exception:
        return False


def _seed_record(seed):
    """把种子定义转换成完整源记录。"""
    record = dict(DEFAULT_REQUEST_FIELDS)
    record.update(DEFAULT_PARSE_FIELDS)
    record.update(seed)
    record.setdefault("label", record.get("name", ""))
    record.setdefault("category", "其他")
    record.setdefault("description", "")
    record.setdefault("enabled", True)
    record.setdefault("interval", DEFAULT_SOURCE_INTERVAL)
    record.setdefault("priority", 0)
    record.update({
        "type": "builtin",
        "builtin": True,
        "seed_version": SOURCE_SEED_VERSION,
        "created_at": "",
        "updated_at": "",
        "updated_by": "",
    })
    return record


def _normalize_record(record, builtin=False):
    """补齐旧版本记录缺失的请求/解析字段（兼容旧自定义源）。"""
    normalized = dict(DEFAULT_REQUEST_FIELDS)
    normalized.update(DEFAULT_PARSE_FIELDS)
    normalized.update(record or {})
    normalized["builtin"] = bool(record.get("builtin", builtin))
    normalized["type"] = "builtin" if normalized["builtin"] else "custom"
    normalized.setdefault("name", "")
    normalized.setdefault("label", normalized["name"])
    normalized.setdefault("category", "其他")
    normalized.setdefault("description", "")
    normalized.setdefault("enabled", True)
    normalized.setdefault("interval", DEFAULT_SOURCE_INTERVAL)
    normalized.setdefault("priority", 0)
    normalized.setdefault("created_at", "")
    normalized.setdefault("updated_at", "")
    normalized.setdefault("updated_by", "")
    # 旧版自定义源没有 method/timeout 等字段，默认值已由上面补齐
    if normalized.get("parser") not in PARSER_TYPES:
        normalized["parser"] = "regex"
    if str(normalized.get("method") or "GET").upper() not in REQUEST_METHODS:
        normalized["method"] = "GET"
    return normalized


class SourceHandler(object):
    """抓取源 CRUD 与查询（内置源与自定义源统一管理）"""

    def __init__(self):
        self.store = get_store()
        self._ensure_seeded()

    # ------------------------------------------------------------------ #
    # 内置源种子初始化 / 迁移
    # ------------------------------------------------------------------ #
    def _ensure_seeded(self):
        if not self.available:
            return
        try:
            if self.store.get(SEED_VERSION_KEY) == SOURCE_SEED_VERSION:
                return
        except Exception:
            return
        with _seed_lock:
            try:
                current = self.store.get(SEED_VERSION_KEY)
                if current == SOURCE_SEED_VERSION:
                    return
                existing = self.store.hgetall_json(SOURCES_HASH) or {}
                legacy_overrides = {}
                try:
                    legacy_overrides = self.store.hgetall_json(LEGACY_OVERRIDES_HASH) or {}
                except Exception:
                    legacy_overrides = {}
                for seed in BUILTIN_SOURCES:
                    name = seed["name"]
                    record = _seed_record(seed)
                    if name in existing and isinstance(existing[name], dict):
                        current = existing[name]
                        updated_by = str(current.get("updated_by") or "")
                        # system/system:auto 等自动动作（如连续失败自动禁用）不算用户编辑，
                        # 否则内置源会永久停留在旧配置；仅真正的人工修改（api/cli/...) 才保留。
                        user_edited = bool(updated_by) and not updated_by.startswith("system")
                        if user_edited:
                            # 用户改过的源：保留用户配置，仅补全新增字段与种子版本
                            merged = dict(record)
                            merged.update(current)
                            merged["builtin"] = True
                            merged["type"] = "builtin"
                            merged["seed_version"] = SOURCE_SEED_VERSION
                            record = merged
                    else:
                        override = legacy_overrides.get(name)
                        if isinstance(override, dict):
                            for field in ("enabled", "label", "description", "category",
                                          "interval", "priority"):
                                if field in override:
                                    record[field] = override[field]
                            record["updated_at"] = override.get("updated_at", "") or ""
                            record["updated_by"] = override.get("updated_by", "") or ""
                    self.store.hset_json(SOURCES_HASH, name, record)
                # 清理新版本中已下线/改名的内置源（仅影响旧的 builtin 记录，自定义源不受影响）
                removed_names = []
                for old_name, old_record in (existing or {}).items():
                    if old_name in BUILTIN_INDEX:
                        continue
                    if not isinstance(old_record, dict):
                        continue
                    if old_record.get("builtin") or old_record.get("type") == "builtin":
                        removed_names.append(old_name)
                for old_name in removed_names:
                    try:
                        self.store.hdel(SOURCES_HASH, old_name)
                        logger.info("已移除下线内置抓取源: %s", old_name)
                    except Exception:
                        pass
                if removed_names:
                    try:
                        from helper.stats import Stats
                        stats = Stats()
                        for old_name in removed_names:
                            stats.remove_source_stat(old_name)
                    except Exception:
                        pass
                self.store.set(SEED_VERSION_KEY, SOURCE_SEED_VERSION)
                self._invalidate_cache()
                logger.info("内置抓取源种子已初始化/升级: version=%s total=%s",
                            SOURCE_SEED_VERSION, len(BUILTIN_SOURCES))
            except Exception as exc:
                logger.warning("初始化内置抓取源种子失败: %s", exc)

    # ------------------------------------------------------------------ #
    # 基础读取
    # ------------------------------------------------------------------ #
    @property
    def available(self):
        return self.store.available

    def _load_all(self):
        try:
            records = self.store.hgetall_json(SOURCES_HASH) or {}
        except Exception as exc:
            logger.warning("读取抓取源失败: %s", exc)
            return []
        result = []
        seed_order = {name: index for index, name in enumerate(BUILTIN_INDEX)}
        for name, record in records.items():
            if not isinstance(record, dict):
                continue
            item = _normalize_record(record, builtin=(name in BUILTIN_INDEX))
            item["name"] = name
            result.append(item)
        result.sort(key=lambda item: (
            0 if item["builtin"] else 1,
            seed_order.get(item["name"], 999),
            item.get("created_at") or "",
            item["name"],
        ))
        return result

    def _cached_records(self):
        now = time.time()
        with _cache_lock:
            if _cache["data"] is not None and now - _cache["ts"] < _CACHE_TTL:
                return _cache["data"]
        records = self._load_all()
        with _cache_lock:
            _cache["data"] = records
            _cache["ts"] = time.time()
        return records

    @staticmethod
    def _invalidate_cache():
        with _cache_lock:
            _cache["data"] = None
            _cache["ts"] = 0.0

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    def all_sources(self):
        return [dict(record) for record in self._cached_records()]

    def all_names(self):
        return [record["name"] for record in self._cached_records()]

    def enabled_names(self):
        names = []
        for record in self._cached_records():
            if not record.get("enabled", True):
                continue
            if not record.get("urls"):
                continue
            names.append(record["name"])
        return names

    def builtin_names(self):
        return list(BUILTIN_INDEX.keys())

    def source_type(self, name):
        return "builtin" if name in BUILTIN_INDEX else "custom"

    def get_source(self, name):
        for record in self._cached_records():
            if record.get("name") == name:
                return dict(record)
        return None

    def list_sources(self, include_stats=True):
        """返回带可用性统计的源列表（管理后台接口用）。"""
        sources = self.all_sources()
        stats_map = {}
        if include_stats:
            try:
                from helper.stats import Stats
                stats_map = Stats().source_stats() or {}
            except Exception as exc:
                logger.debug("读取抓取源统计失败: %s", exc)
        for record in sources:
            stat = stats_map.get(record["name"]) or {}
            record["stats"] = {
                "status": stat.get("status") or "unknown",
                "last_check": stat.get("checked_at") or "",
                "count": stat.get("count") or 0,
                "valid": stat.get("valid") or 0,
                "duration_ms": stat.get("duration_ms") or 0,
                "error": stat.get("error") or "",
                "consecutive_failures": stat.get("consecutive_failures") or 0,
                "check_count": stat.get("check_count") or 0,
                "success_rate": stat.get("success_rate") or 0.0,
                "last_ok": stat.get("last_ok") or "",
            }
        return sources

    def summary(self):
        sources = self.list_sources()
        stats = [record["stats"] for record in sources]
        return {
            "total": len(sources),
            "enabled": sum(1 for record in sources if record.get("enabled")),
            "builtin": sum(1 for record in sources if record.get("builtin")),
            "custom": sum(1 for record in sources if not record.get("builtin")),
            "ok": sum(1 for stat in stats if stat["status"] == "ok"),
            "degraded": sum(1 for stat in stats if stat["status"] == "degraded"),
            "fail": sum(1 for stat in stats if stat["status"] == "fail"),
            "unknown": sum(1 for stat in stats if stat["status"] in ("unknown", "running")),
            "last_check": max([stat["last_check"] for stat in stats if stat["last_check"]] or [""]),
        }

    # ------------------------------------------------------------------ #
    # 抓取逻辑解析
    # ------------------------------------------------------------------ #
    def resolve_fetcher(self, name):
        """返回该源的抓取可调用对象（调用后返回 ip:port 生成器）。"""
        record = self.get_source(name)
        if not record:
            raise SourceError("抓取源不存在: %s" % name, code="source_not_found")
        if not record.get("urls"):
            raise SourceError("抓取源未配置 URL: %s" % name, code="source_missing_urls")
        from fetcher.sourceFetcher import fetch_source
        return lambda: fetch_source(record)

    # ------------------------------------------------------------------ #
    # 校验
    # ------------------------------------------------------------------ #
    @staticmethod
    def _validate_regex(regex):
        if len(regex) > _MAX_REGEX_LENGTH:
            raise SourceError("正则表达式不能超过 %s 个字符" % _MAX_REGEX_LENGTH, field="regex")
        for pattern in _UNSAFE_REGEX_PATTERNS:
            if pattern.search(regex):
                raise SourceError("正则表达式存在嵌套无界量词，可能引发灾难性回溯，请改写", field="regex")
        try:
            re.compile(regex)
        except re.error as exc:
            raise SourceError("正则表达式不合法: %s" % exc, field="regex")

    @classmethod
    def _validate_fields(cls, payload, partial=False, check_url_security=True):
        """校验源配置字段，返回规整后的 dict。"""
        cleaned = {}
        # ---- 展示 / 开关 ----
        if "label" in payload:
            label = str(payload.get("label") or "").strip()
            if not label:
                raise SourceError("展示名称不能为空", field="label")
            if len(label) > 64:
                raise SourceError("展示名称不能超过 64 个字符", field="label")
            cleaned["label"] = label
        if "description" in payload:
            description = str(payload.get("description") or "").strip()
            if len(description) > 512:
                raise SourceError("描述不能超过 512 个字符", field="description")
            cleaned["description"] = description
        if "category" in payload:
            category = str(payload.get("category") or "其他").strip()
            if category not in SOURCE_CATEGORIES:
                raise SourceError("分类只能是: %s" % "/".join(SOURCE_CATEGORIES), field="category")
            cleaned["category"] = category
        if "enabled" in payload:
            if not isinstance(payload.get("enabled"), bool):
                raise SourceError("enabled 必须是布尔值", field="enabled")
            cleaned["enabled"] = payload["enabled"]
        if "interval" in payload:
            try:
                interval = int(payload.get("interval") or 0)
            except (TypeError, ValueError):
                raise SourceError("interval 必须是整数", field="interval")
            if interval < 0 or interval > 10080:
                raise SourceError("interval 必须在 0-10080 之间", field="interval")
            cleaned["interval"] = interval
        if "priority" in payload:
            try:
                priority = int(payload.get("priority") or 0)
            except (TypeError, ValueError):
                raise SourceError("priority 必须是整数", field="priority")
            if priority < -100 or priority > 100:
                raise SourceError("priority 必须在 -100 到 100 之间", field="priority")
            cleaned["priority"] = priority

        # ---- 请求 ----
        if "method" in payload:
            method = str(payload.get("method") or "GET").upper()
            if method not in REQUEST_METHODS:
                raise SourceError("请求方式只能是 GET 或 POST", field="method")
            cleaned["method"] = method
        if "use_proxy" in payload:
            if not isinstance(payload.get("use_proxy"), bool):
                raise SourceError("use_proxy 必须是布尔值", field="use_proxy")
            cleaned["use_proxy"] = payload["use_proxy"]
        if "timeout" in payload:
            try:
                timeout = int(payload.get("timeout") or 15)
            except (TypeError, ValueError):
                raise SourceError("timeout 必须是整数", field="timeout")
            if timeout < 3 or timeout > 120:
                raise SourceError("timeout 必须在 3-120 秒之间", field="timeout")
            cleaned["timeout"] = timeout
        if "verify_tls" in payload:
            if not isinstance(payload.get("verify_tls"), bool):
                raise SourceError("verify_tls 必须是布尔值", field="verify_tls")
            cleaned["verify_tls"] = payload["verify_tls"]
        if "delay" in payload:
            try:
                delay = float(payload.get("delay") or 0)
            except (TypeError, ValueError):
                raise SourceError("delay 必须是数字", field="delay")
            if delay < 0 or delay > 10:
                raise SourceError("delay 必须在 0-10 秒之间", field="delay")
            cleaned["delay"] = round(delay, 2)
        if "max_response_bytes" in payload:
            try:
                max_bytes = int(payload.get("max_response_bytes") or 0)
            except (TypeError, ValueError):
                raise SourceError("max_response_bytes 必须是整数", field="max_response_bytes")
            if max_bytes < 0 or max_bytes > 20 * 1024 * 1024:
                raise SourceError("max_response_bytes 必须在 0-20971520 之间",
                                  field="max_response_bytes")
            cleaned["max_response_bytes"] = max_bytes
        if "metadata" in payload:
            meta = payload.get("metadata")
            if meta in (None, "", "null"):
                cleaned["metadata"] = {}
            elif isinstance(meta, dict):
                allowed = {"anonymity_field", "anonymity_map", "region_field",
                           "region_fields", "proxy_type_field"}
                unknown = set(meta) - allowed
                if unknown:
                    raise SourceError("metadata 不支持字段: %s" % ", ".join(sorted(unknown)),
                                      field="metadata")
                normalized = {}
                for key in ("anonymity_field", "region_field", "proxy_type_field"):
                    if key in meta and meta[key] not in (None, ""):
                        if not isinstance(meta[key], str):
                            raise SourceError("metadata.%s 必须是字符串" % key, field="metadata")
                        normalized[key] = meta[key].strip()
                if "region_fields" in meta:
                    fields = meta["region_fields"]
                    if not isinstance(fields, list) or len(fields) > 5:
                        raise SourceError("metadata.region_fields 必须是最多 5 项的数组",
                                          field="metadata")
                    normalized["region_fields"] = [str(item) for item in fields if str(item).strip()]
                if "anonymity_map" in meta:
                    mapping = meta["anonymity_map"]
                    if not isinstance(mapping, dict):
                        raise SourceError("metadata.anonymity_map 必须是对象", field="metadata")
                    normalized["anonymity_map"] = mapping
                cleaned["metadata"] = normalized
            else:
                raise SourceError("metadata 必须是 JSON 对象", field="metadata")
        if "headers" in payload:
            headers = payload.get("headers") or {}
            if isinstance(headers, str):
                try:
                    headers = json.loads(headers)
                except (TypeError, ValueError):
                    raise SourceError("headers 必须是 JSON 对象", field="headers")
            if not isinstance(headers, dict):
                raise SourceError("headers 必须是 JSON 对象", field="headers")
            if len(headers) > 20:
                raise SourceError("自定义请求头不能超过 20 个", field="headers")
            normalized = {}
            for key, value in headers.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    raise SourceError("headers 的键和值都必须是字符串", field="headers")
                if "\r" in key or "\n" in key or "\r" in value or "\n" in value or "\0" in key + value:
                    raise SourceError("headers 不允许包含换行/空字符（防止请求头注入）", field="headers")
                normalized[key.strip()] = value
            cleaned["headers"] = normalized
        if "post_json" in payload:
            post_json = payload.get("post_json")
            if post_json in (None, "", {}):
                cleaned["post_json"] = None
            elif isinstance(post_json, str):
                try:
                    post_json = json.loads(post_json)
                except (TypeError, ValueError):
                    raise SourceError("post_json 必须是合法 JSON 对象", field="post_json")
                if not isinstance(post_json, dict):
                    raise SourceError("post_json 必须是 JSON 对象", field="post_json")
                cleaned["post_json"] = post_json
            elif isinstance(post_json, dict):
                cleaned["post_json"] = post_json
            else:
                raise SourceError("post_json 必须是 JSON 对象", field="post_json")

        # ---- URL / 分页 ----
        if "urls" in payload:
            urls = payload.get("urls") or []
            if isinstance(urls, str):
                urls = [line.strip() for line in urls.splitlines() if line.strip()]
            if not isinstance(urls, list) or not urls:
                raise SourceError("至少需要一个抓取链接", field="urls")
            if len(urls) > 30:
                raise SourceError("抓取链接不能超过 30 个", field="urls")
            allow_private = _private_url_allowed()
            normalized_urls = []
            for url in urls:
                url = str(url).strip()
                if not url:
                    continue
                if not url.startswith(("http://", "https://")):
                    raise SourceError("抓取链接必须以 http:// 或 https:// 开头: %s" % url, field="urls")
                if check_url_security and not allow_private and _is_private_url(url):
                    raise SourceError(
                        "抓取链接不允许指向内网/本机地址（如确需访问，请在实时配置中开启 SOURCE_ALLOW_PRIVATE_URL）: %s"
                        % url, field="urls")
                normalized_urls.append(url)
            if not normalized_urls:
                raise SourceError("至少需要一个抓取链接", field="urls")
            cleaned["urls"] = normalized_urls
        if "pages" in payload:
            try:
                pages = int(payload.get("pages") or 1)
            except (TypeError, ValueError):
                raise SourceError("pages 必须是整数", field="pages")
            if pages < 1 or pages > 50:
                raise SourceError("pages 必须在 1-50 之间", field="pages")
            cleaned["pages"] = pages
        if "page_start" in payload:
            try:
                page_start = int(payload.get("page_start") or 0)
            except (TypeError, ValueError):
                raise SourceError("page_start 必须是整数", field="page_start")
            if page_start < 0 or page_start > 1000:
                raise SourceError("page_start 必须在 0-1000 之间", field="page_start")
            cleaned["page_start"] = page_start
        if "page_size" in payload:
            try:
                page_size = int(payload.get("page_size") or 0)
            except (TypeError, ValueError):
                raise SourceError("page_size 必须是整数", field="page_size")
            if page_size < 0 or page_size > 1000:
                raise SourceError("page_size 必须在 0-1000 之间", field="page_size")
            cleaned["page_size"] = page_size
        if "follow" in payload:
            follow = payload.get("follow")
            if follow in (None, "", {}):
                cleaned["follow"] = None
            elif isinstance(follow, str):
                try:
                    follow = json.loads(follow)
                except (TypeError, ValueError):
                    raise SourceError("follow 必须是 JSON 对象", field="follow")
                cleaned["follow"] = follow
            elif isinstance(follow, dict):
                if not follow.get("link_regex"):
                    raise SourceError("follow.link_regex 不能为空", field="follow")
                try:
                    cls._validate_regex(str(follow["link_regex"]))
                except SourceError as exc:
                    raise SourceError("follow.link_regex %s" % exc.message, field="follow")
                cleaned["follow"] = {
                    "link_regex": str(follow["link_regex"]),
                    "prefix": str(follow.get("prefix") or ""),
                }
            else:
                raise SourceError("follow 必须是 JSON 对象", field="follow")

        # ---- 解析规则 ----
        if "parser" in payload:
            parser = str(payload.get("parser") or "regex").lower()
            if parser not in PARSER_TYPES:
                raise SourceError("解析方式只能是: %s" % "/".join(PARSER_TYPES), field="parser")
            cleaned["parser"] = parser
        if "regex" in payload:
            regex = str(payload.get("regex") or "")
            if regex:
                cls._validate_regex(regex)
            cleaned["regex"] = regex
        for field in ("json_path", "json_ip_field", "json_port_field", "json_proxy_field",
                      "xpath_rows", "xpath_ip", "xpath_port", "encoding"):
            if field in payload:
                value = payload.get(field)
                text = "" if value is None else str(value).strip()
                if len(text) > 500:
                    raise SourceError("%s 过长" % field, field=field)
                cleaned[field] = text
        if "default_port" in payload:
            try:
                default_port = int(payload.get("default_port") or 0)
            except (TypeError, ValueError):
                raise SourceError("default_port 必须是整数", field="default_port")
            if default_port < 0 or default_port > 65535:
                raise SourceError("default_port 必须在 0-65535 之间", field="default_port")
            cleaned["default_port"] = default_port
        for field, maximum in (("concurrency", 20), ("max_items", 1000000)):
            if field in payload:
                try:
                    value = int(payload.get(field) or 0)
                except (TypeError, ValueError):
                    raise SourceError("%s 必须是整数" % field, field=field)
                if value < 0 or value > maximum:
                    raise SourceError("%s 必须在 0-%s 之间" % (field, maximum), field=field)
                cleaned[field] = value

        if not partial:
            if not cleaned.get("urls"):
                raise SourceError("至少需要一个抓取链接", field="urls")
            parser = cleaned.get("parser", "regex")
            if parser == "regex" and not cleaned.get("regex"):
                raise SourceError("正则解析必须填写正则表达式", field="regex")
            if parser in ("xpath", "xpath_js"):
                if not cleaned.get("xpath_rows") or not cleaned.get("xpath_ip"):
                    raise SourceError("XPath 解析必须填写 xpath_rows 与 xpath_ip", field="xpath_rows")
            if parser == "json_embed" and not cleaned.get("regex"):
                raise SourceError("json_embed 解析必须填写用于提取 JSON 的正则", field="regex")
        return cleaned

    @classmethod
    def _validate_name(cls, name):
        name = str(name or "").strip()
        if not _NAME_RE.match(name):
            raise SourceError("名称必须为 3-32 位字母/数字/下划线，且以字母开头", field="name")
        if name in BUILTIN_INDEX:
            raise SourceError("名称与内置抓取源冲突，请换一个名称", field="name")
        return name

    # ------------------------------------------------------------------ #
    # 写入
    # ------------------------------------------------------------------ #
    def add_source(self, payload, updated_by="api"):
        if not self.available:
            raise SourceError("数据库不支持运行期抓取源管理（需要 Redis）", code="unsupported")
        if not isinstance(payload, dict):
            raise SourceError("请求体必须是 JSON 对象")
        name = self._validate_name(payload.get("name"))
        cleaned = self._validate_fields(payload)
        existing = self.store.hgetall_json(SOURCES_HASH) or {}
        if name in existing:
            raise SourceError("抓取源已存在: %s" % name, field="name", code="source_exists")
        now = _now()
        record = dict(DEFAULT_REQUEST_FIELDS)
        record.update(DEFAULT_PARSE_FIELDS)
        record.update(cleaned)
        record.update({
            "name": name,
            "type": "custom",
            "builtin": False,
            "seed_version": "",
            "enabled": cleaned.get("enabled", True),
            "label": cleaned.get("label") or name,
            "created_at": now,
            "updated_at": now,
            "updated_by": str(updated_by or "api"),
        })
        try:
            self.store.hset_json(SOURCES_HASH, name, record)
        except Exception as exc:
            raise SourceError("保存抓取源失败: %s" % exc, code="storage_error")
        self._invalidate_cache()
        logger.info("新增自定义抓取源 %s by=%s", name, updated_by)
        return _normalize_record(record)

    def update_source(self, name, payload, updated_by="api"):
        if not isinstance(payload, dict):
            raise SourceError("请求体必须是 JSON 对象")
        if not self.available:
            raise SourceError("数据库不支持运行期抓取源管理（需要 Redis）", code="unsupported")
        record = self.get_source(name)
        if not record:
            raise SourceError("抓取源不存在: %s" % name, code="source_not_found")
        if "name" in payload and str(payload.get("name")) != name:
            raise SourceError("抓取源名称不可修改", field="name", code="name_immutable")
        # 未显式修改 URL 时跳过私网校验，避免开关切换后已有源被锁死
        url_security = "urls" in payload
        cleaned = self._validate_fields(payload, partial=True, check_url_security=url_security)
        merged = dict(record)
        merged.update(cleaned)
        # 更新后整体校验必填规则（URL/解析器）
        validate_payload = {
            "urls": merged.get("urls") or [],
            "parser": merged.get("parser") or "regex",
            "regex": merged.get("regex") or "",
            "xpath_rows": merged.get("xpath_rows") or "",
            "xpath_ip": merged.get("xpath_ip") or "",
        }
        merged_cleaned = self._validate_fields(validate_payload, partial=False,
                                              check_url_security=False)
        merged.update(merged_cleaned)
        merged["name"] = name
        merged["type"] = record.get("type", "custom")
        merged["builtin"] = bool(record.get("builtin"))
        merged["updated_at"] = _now()
        merged["updated_by"] = str(updated_by or "api")
        try:
            self.store.hset_json(SOURCES_HASH, name, merged)
        except Exception as exc:
            raise SourceError("保存抓取源失败: %s" % exc, code="storage_error")
        self._invalidate_cache()
        logger.info("更新抓取源 %s by=%s fields=%s", name, updated_by, sorted(cleaned.keys()))
        return _normalize_record(merged)

    def reset_source(self, name, updated_by="api"):
        """把内置源恢复为默认种子定义（自定义源不支持）。"""
        if name not in BUILTIN_INDEX:
            raise SourceError("仅内置抓取源支持恢复默认配置", code="not_builtin")
        if not self.available:
            raise SourceError("数据库不支持运行期抓取源管理（需要 Redis）", code="unsupported")
        record = _seed_record(BUILTIN_INDEX[name])
        record["updated_at"] = _now()
        record["updated_by"] = str(updated_by or "api")
        try:
            self.store.hset_json(SOURCES_HASH, name, record)
        except Exception as exc:
            raise SourceError("恢复默认配置失败: %s" % exc, code="storage_error")
        self._invalidate_cache()
        logger.info("恢复内置抓取源默认配置 %s by=%s", name, updated_by)
        return _normalize_record(record)

    def delete_source(self, name):
        if name in BUILTIN_INDEX:
            raise SourceError("内置抓取源不可删除，可禁用或恢复默认配置", code="builtin_readonly")
        if not self.available:
            raise SourceError("数据库不支持运行期抓取源管理（需要 Redis）", code="unsupported")
        try:
            removed = self.store.hdel(SOURCES_HASH, name)
        except Exception as exc:
            raise SourceError("删除抓取源失败: %s" % exc, code="storage_error")
        if not removed:
            raise SourceError("抓取源不存在: %s" % name, code="source_not_found")
        self._invalidate_cache()
        try:
            from helper.stats import Stats
            Stats().remove_source_stat(name)
        except Exception:
            pass
        logger.info("删除自定义抓取源 %s", name)
        return True

    def set_enabled(self, name, enabled):
        return self.update_source(name, {"enabled": bool(enabled)}, updated_by="system")

    # ------------------------------------------------------------------ #
    # 自检
    # ------------------------------------------------------------------ #
    @staticmethod
    def discover_builtin_methods():
        """返回种子定义中缺少 URL 的内置源名称（启动自检用）。"""
        return [seed["name"] for seed in BUILTIN_SOURCES if not seed.get("urls")]
