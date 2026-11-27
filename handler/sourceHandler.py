# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     sourceHandler
   Author :        jingting
   date：          2026/11/27
   Description :   抓取源注册表（内置源 + 管理后台动态新增的自定义源）

   存储结构（Redis）：
       proxy_pool:sources             hash  name -> 自定义源 JSON
       proxy_pool:source_overrides    hash  name -> 内置源覆盖项 JSON
                                      （enabled/label/description/category/interval/priority）

   内置源的抓取逻辑固定在 fetcher/proxyFetcher.py；管理后台只允许修改启用状态、
   展示信息与抓取间隔。自定义源由 fetcher/dynamicFetcher.py 按 URL + 解析规则抓取。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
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
    SOURCE_CATEGORIES,
)

logger = logging.getLogger(__name__)

SOURCES_HASH = "proxy_pool:sources"
OVERRIDES_HASH = "proxy_pool:source_overrides"

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,31}$")

# 内网/本机地址判定（除非显式开启 SOURCE_ALLOW_PRIVATE_URL，否则禁止自定义源访问）
_PRIVATE_HOSTNAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}

# 常见灾难性回溯（ReDoS）形态：无界量词的捕获组再被无界量词修饰，如 (a+)+、(.*)*
_UNSAFE_REGEX_PATTERNS = [
    re.compile(r"\([^()]*(?:\*|\+)[^()]*\)\s*(?:[*+]|\{\d+,\})"),
]
_MAX_REGEX_LENGTH = 500

# 内置源允许被覆盖的字段
BUILTIN_EDITABLE_FIELDS = {"enabled", "label", "description", "category", "interval", "priority"}

# 缓存（跨进程修改靠 TTL 生效）
_CACHE_TTL = 2.0
_cache = {"ts": 0.0, "data": None}
_cache_lock = threading.RLock()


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
    """判断 URL 是否指向内网/本机地址（SSRF 防护，域名仅做常见本机名判断）。"""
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


def _default_builtin_record(meta):
    return {
        "name": meta["name"],
        "label": meta.get("label", meta["name"]),
        "type": "builtin",
        "enabled": True,
        "category": meta.get("category", "其他"),
        "description": meta.get("description", ""),
        "urls": [],
        "parser": "builtin",
        "regex": "",
        "json_path": "",
        "headers": {},
        "use_proxy": False,
        "interval": DEFAULT_SOURCE_INTERVAL,
        "priority": 0,
        "created_at": "",
        "updated_at": "",
    }


class SourceHandler(object):
    """抓取源 CRUD 与查询"""

    def __init__(self):
        self.store = get_store()

    # ------------------------------------------------------------------ #
    # 基础读取
    # ------------------------------------------------------------------ #
    @property
    def available(self):
        return self.store.available

    def _load_custom(self):
        try:
            return self.store.hgetall_json(SOURCES_HASH) or {}
        except Exception as exc:
            logger.warning("读取自定义抓取源失败: %s", exc)
            return {}

    def _load_overrides(self):
        try:
            return self.store.hgetall_json(OVERRIDES_HASH) or {}
        except Exception as exc:
            logger.warning("读取内置抓取源覆盖配置失败: %s", exc)
            return {}

    def _all_records(self):
        custom = self._load_custom()
        overrides = self._load_overrides()
        records = []
        for meta in BUILTIN_SOURCES:
            record = _default_builtin_record(meta)
            override = overrides.get(meta["name"])
            if isinstance(override, dict):
                for field in BUILTIN_EDITABLE_FIELDS:
                    if field in override:
                        record[field] = override[field]
                record["updated_at"] = override.get("updated_at", "") or ""
                record["updated_by"] = override.get("updated_by", "") or ""
            if meta["name"] in custom:  # 自定义源不允许占用内置名，容错时忽略
                continue
            records.append(record)
        custom_records = [record for record in custom.values() if isinstance(record, dict)]
        custom_records.sort(key=lambda item: (item.get("created_at") or "", item.get("name") or ""))
        for record in custom_records:
            record.setdefault("type", "custom")
            record.setdefault("enabled", True)
            record.setdefault("interval", DEFAULT_SOURCE_INTERVAL)
            record.setdefault("priority", 0)
            record.setdefault("urls", [])
            record.setdefault("headers", {})
            record.setdefault("use_proxy", False)
            record.setdefault("category", "其他")
            record.setdefault("label", record.get("name", ""))
            record.setdefault("description", "")
            record.setdefault("parser", "regex")
            record.setdefault("regex", "")
            record.setdefault("json_path", "")
            records.append(record)
        return records

    def _cached_records(self):
        now = time.time()
        with _cache_lock:
            if _cache["data"] is not None and now - _cache["ts"] < _CACHE_TTL:
                return _cache["data"]
        records = self._all_records()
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
            if record.get("type") == "custom" and not record.get("urls"):
                continue
            names.append(record["name"])
        return names

    def builtin_names(self):
        return list(BUILTIN_INDEX.keys())

    def source_type(self, name):
        if name in BUILTIN_INDEX:
            return "builtin"
        record = self._load_custom().get(name)
        return "custom" if isinstance(record, dict) else None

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
            "custom": sum(1 for record in sources if record.get("type") == "custom"),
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
        """
        返回该源的抓取可调用对象（调用后返回 ip:port 生成器）。
        :raises SourceError: 源不存在或抓取方法缺失
        """
        record = self.get_source(name)
        if not record:
            raise SourceError("抓取源不存在: %s" % name, code="source_not_found")
        if record.get("type") == "builtin":
            try:
                from fetcher.proxyFetcher import ProxyFetcher
            except Exception as exc:  # 依赖缺失时明确报错
                raise SourceError("加载内置抓取器失败: %s" % exc, code="fetcher_unavailable")
            func = getattr(ProxyFetcher, name, None)
            if not callable(func):
                raise SourceError("内置抓取方法不存在: %s" % name, code="fetcher_missing")
            return func
        from fetcher.dynamicFetcher import fetch_custom_source
        return lambda: fetch_custom_source(record)

    # ------------------------------------------------------------------ #
    # 校验
    # ------------------------------------------------------------------ #
    @staticmethod
    def _validate_regex(regex):
        """校验自定义解析正则：可编译、长度受限、拒绝常见 ReDoS 形态。"""
        if len(regex) > _MAX_REGEX_LENGTH:
            raise SourceError("正则表达式不能超过 %s 个字符" % _MAX_REGEX_LENGTH, field="regex")
        for pattern in _UNSAFE_REGEX_PATTERNS:
            if pattern.search(regex):
                raise SourceError("正则表达式存在嵌套无界量词，可能引发灾难性回溯，请改写", field="regex")
        try:
            re.compile(regex)
        except re.error as exc:
            raise SourceError("正则表达式不合法: %s" % exc, field="regex")

    @staticmethod
    def _validate_common(payload, partial=False, check_url_security=True):
        """校验自定义源字段，返回规整后的 dict。

        :param check_url_security: 更新已有源时，未修改的 URL 不需要重新做私网校验，
                                   避免开关关闭后已有源被“锁死”无法禁用/编辑。
        """
        cleaned = {}
        if "label" in payload:
            label = str(payload.get("label") or "").strip()
            if not label:
                raise SourceError("展示名称不能为空", field="label")
            if len(label) > 64:
                raise SourceError("展示名称不能超过 64 个字符", field="label")
            cleaned["label"] = label
        if "description" in payload:
            description = str(payload.get("description") or "").strip()
            if len(description) > 256:
                raise SourceError("描述不能超过 256 个字符", field="description")
            cleaned["description"] = description
        if "category" in payload:
            category = str(payload.get("category") or "其他").strip()
            if category not in SOURCE_CATEGORIES:
                raise SourceError("分类只能是: %s" % "/".join(SOURCE_CATEGORIES), field="category")
            cleaned["category"] = category
        if "enabled" in payload:
            enabled = payload.get("enabled")
            if not isinstance(enabled, bool):
                raise SourceError("enabled 必须是布尔值", field="enabled")
            cleaned["enabled"] = enabled
        if "use_proxy" in payload:
            use_proxy = payload.get("use_proxy")
            if not isinstance(use_proxy, bool):
                raise SourceError("use_proxy 必须是布尔值", field="use_proxy")
            cleaned["use_proxy"] = use_proxy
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
        if "urls" in payload:
            urls = payload.get("urls") or []
            if isinstance(urls, str):
                urls = [line.strip() for line in urls.replace("，", ",").splitlines() if line.strip()]
            if not isinstance(urls, list) or not urls:
                raise SourceError("至少需要一个抓取链接", field="urls")
            if len(urls) > 20:
                raise SourceError("抓取链接不能超过 20 个", field="urls")
            normalized_urls = []
            allow_private = _private_url_allowed()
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
        if "parser" in payload:
            parser = str(payload.get("parser") or "regex").strip().lower()
            if parser not in ("regex", "json"):
                raise SourceError("解析方式只能是 regex 或 json", field="parser")
            cleaned["parser"] = parser
        if "regex" in payload:
            regex = str(payload.get("regex") or "")
            if regex:
                SourceHandler._validate_regex(regex)
            cleaned["regex"] = regex
        if "json_path" in payload:
            cleaned["json_path"] = str(payload.get("json_path") or "").strip()
        if not partial:
            if not cleaned.get("urls"):
                raise SourceError("至少需要一个抓取链接", field="urls")
            if cleaned.get("parser", "regex") == "regex" and not cleaned.get("regex"):
                raise SourceError("正则解析必须填写正则表达式", field="regex")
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
        cleaned = self._validate_common(payload)
        existing = self._load_custom()
        if name in existing:
            raise SourceError("抓取源已存在: %s" % name, field="name", code="source_exists")
        now = _now()
        record = {
            "name": name,
            "label": cleaned.get("label") or name,
            "type": "custom",
            "enabled": cleaned.get("enabled", True),
            "category": cleaned.get("category", "其他"),
            "description": cleaned.get("description", ""),
            "urls": cleaned.get("urls", []),
            "parser": cleaned.get("parser", "regex"),
            "regex": cleaned.get("regex", ""),
            "json_path": cleaned.get("json_path", ""),
            "headers": cleaned.get("headers", {}),
            "use_proxy": cleaned.get("use_proxy", False),
            "interval": cleaned.get("interval", DEFAULT_SOURCE_INTERVAL),
            "priority": cleaned.get("priority", 0),
            "created_at": now,
            "updated_at": now,
            "updated_by": str(updated_by or "api"),
        }
        try:
            self.store.hset_json(SOURCES_HASH, name, record)
        except Exception as exc:
            raise SourceError("保存抓取源失败: %s" % exc, code="storage_error")
        self._invalidate_cache()
        logger.info("新增自定义抓取源 %s by=%s", name, updated_by)
        return record

    def update_source(self, name, payload, updated_by="api"):
        if not isinstance(payload, dict):
            raise SourceError("请求体必须是 JSON 对象")
        source_type = self.source_type(name)
        if source_type is None:
            raise SourceError("抓取源不存在: %s" % name, code="source_not_found")
        if source_type == "builtin":
            illegal = [field for field in payload.keys() if field not in BUILTIN_EDITABLE_FIELDS]
            if illegal:
                raise SourceError(
                    "内置抓取源的抓取逻辑由代码定义，仅可修改启用状态与展示信息（不允许修改: %s）"
                    % ", ".join(sorted(illegal)),
                    field=illegal[0],
                    code="builtin_readonly",
                )
            cleaned = self._validate_common({k: payload[k] for k in payload if k in BUILTIN_EDITABLE_FIELDS},
                                            partial=True)
            overrides = self._load_overrides()
            record = overrides.get(name) if isinstance(overrides.get(name), dict) else {}
            record.update(cleaned)
            record["updated_at"] = _now()
            record["updated_by"] = str(updated_by or "api")
            try:
                self.store.hset_json(OVERRIDES_HASH, name, record)
            except Exception as exc:
                raise SourceError("保存抓取源失败: %s" % exc, code="storage_error")
            self._invalidate_cache()
            logger.info("更新内置抓取源 %s by=%s: %s", name, updated_by, list(cleaned.keys()))
            return self.get_source(name)

        cleaned = self._validate_common(payload, partial=True)
        custom = self._load_custom()
        record = custom.get(name)
        if not isinstance(record, dict):
            raise SourceError("抓取源不存在: %s" % name, code="source_not_found")
        record.update(cleaned)
        record["name"] = name
        record["type"] = "custom"
        record["updated_at"] = _now()
        record["updated_by"] = str(updated_by or "api")
        # 整体校验（更新后仍须满足必填规则）；URL 未变化时跳过私网校验，避免开关切换后已有源被锁死
        merged = self._validate_common({
            "urls": record.get("urls") or [],
            "parser": record.get("parser") or "regex",
            "regex": record.get("regex") or "",
        }, check_url_security=False)
        record.update(merged)
        try:
            self.store.hset_json(SOURCES_HASH, name, record)
        except Exception as exc:
            raise SourceError("保存抓取源失败: %s" % exc, code="storage_error")
        self._invalidate_cache()
        logger.info("更新自定义抓取源 %s by=%s", name, updated_by)
        return record

    def delete_source(self, name):
        if self.source_type(name) == "builtin":
            raise SourceError("内置抓取源不可删除，如不需要请在管理后台禁用", code="builtin_readonly")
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
    # 内置源兜底扫描（用于发现未登记元数据的新方法）
    # ------------------------------------------------------------------ #
    @staticmethod
    def discover_builtin_methods():
        """返回 ProxyFetcher 中新增但未登记元数据的方法名（仅日志/自检用）。"""
        try:
            from fetcher.proxyFetcher import ProxyFetcher
        except Exception:
            return []
        found = []
        for attr in dir(ProxyFetcher):
            if attr.startswith("__"):
                continue
            value = getattr(ProxyFetcher, attr)
            if callable(value) and attr not in BUILTIN_INDEX:
                found.append(attr)
        return found
