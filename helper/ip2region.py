# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     ip2region
   Description :   ip2region xdb 离线 IP 归属地查询（v3.2 地区查询第四降级）

   纯 Python 实现（无第三方依赖），按官方 xdb v2/v3 结构读取：
     - 256 字节 header（version / ipVersion / startIndexPtr / endIndexPtr）
     - 512KB vector index（256 行 × 256 列 × 8 字节，小端 uint32 s_ptr/e_ptr）
     - segment index（每段 14 字节：startIP 4 + endIP 4 + dataLen 2 + dataPtr 4）
     - data（region 文本 UTF-8，字段：国家|区域|省份|城市|ISP|iso-code）

   使用方式：进程内单例 + 全量加载（约 10.6MB），查询为纯内存二分，10 微秒级。
   文件缺失/损坏时安全降级（返回空字符串），不影响其它地区查询服务。

   数据来源：https://github.com/lionsoul2014/ip2region（Apache-2.0），
   文件 data/ip2region_v4.xdb（约 10.6MB）。
-------------------------------------------------
   Change Activity:
                   2026/11/27: v3.2 新增
-------------------------------------------------
"""

import ipaddress
import logging
import os
import re
import threading

logger = logging.getLogger(__name__)

HEADER_INFO_LENGTH = 256
VECTOR_INDEX_ROWS = 256
VECTOR_INDEX_COLS = 256
VECTOR_INDEX_SIZE = 8
VECTOR_INDEX_LENGTH = VECTOR_INDEX_ROWS * VECTOR_INDEX_COLS * VECTOR_INDEX_SIZE
SEGMENT_INDEX_SIZE_V4 = 14

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB_PATH = os.path.join(PROJECT_ROOT, "data", "ip2region_v4.xdb")


def _le_uint32(buff, offset):
    return (buff[offset] | (buff[offset + 1] << 8)
            | (buff[offset + 2] << 16) | (buff[offset + 3] << 24))


def _le_uint16(buff, offset):
    return buff[offset] | (buff[offset + 1] << 8)


def _v4_sub_compare(ip_bytes, buff, offset):
    """xdb 段索引中的 IPv4 采用小端存储（兼容旧 Litten 格式）。"""
    j = offset + len(ip_bytes) - 1
    for index in range(len(ip_bytes)):
        left = ip_bytes[index]
        right = buff[j]
        if left < right:
            return -1
        if left > right:
            return 1
        j -= 1
    return 0


def format_region(raw):
    """把 `中国|0|江苏省|南京市|电信|CN` 转成可读地区字符串。"""
    if not raw:
        return ""
    parts = [str(part).strip() for part in str(raw).split("|")]
    if parts and re.fullmatch(r"[A-Za-z]{2}", parts[-1] or ""):
        parts = parts[:-1]  # 末尾为 iso-alpha2 国家码，展示时去掉
    meaningful = []
    for part in parts:
        if not part or part == "0":
            continue
        if part == "中国" and not meaningful:
            meaningful.append(part)
        elif part != "中国":
            meaningful.append(part)
    text = " ".join(meaningful).strip()
    return text or str(raw).strip()


class XdbSearcher(object):
    """ip2region xdb 只读查询器（线程安全：加载后内容不可变）。"""

    def __init__(self, db_path=None):
        self.db_path = db_path or DEFAULT_DB_PATH
        self._buffer = None
        self._lock = threading.Lock()
        self._header = {}
        self._error = ""

    @property
    def available(self):
        try:
            self._ensure_loaded()
        except Exception as exc:  # noqa: BLE001
            self._error = str(exc)
            return False
        return self._buffer is not None

    @property
    def error(self):
        return self._error

    def _ensure_loaded(self):
        if self._buffer is not None:
            return
        with self._lock:
            if self._buffer is not None:
                return
            if not os.path.exists(self.db_path):
                raise FileNotFoundError("ip2region 数据库不存在: %s" % self.db_path)
            with open(self.db_path, "rb") as file_obj:
                content = file_obj.read()
            if len(content) < HEADER_INFO_LENGTH + VECTOR_INDEX_LENGTH:
                raise ValueError("ip2region 数据库文件不完整: %s" % self.db_path)
            version = _le_uint16(content, 0)
            ip_version = _le_uint16(content, 16)
            if ip_version != 4 and version < 3:
                raise ValueError("仅支持 IPv4 xdb，当前 ipVersion=%s version=%s" % (ip_version, version))
            self._header = {
                "version": version,
                "ip_version": ip_version,
                "start_index_ptr": _le_uint32(content, 8),
                "end_index_ptr": _le_uint32(content, 12),
            }
            self._buffer = content
            logger.info("ip2region xdb 已加载: %s (%.2fMB, version=%s)",
                        self.db_path, len(content) / 1024.0 / 1024.0, version)

    def search_raw(self, ip):
        """查询 IP 原始地区串（国家|区域|省份|城市|ISP|ISO2），失败返回空字符串。"""
        try:
            ip_bytes = ipaddress.ip_address(str(ip).strip()).packed
        except ValueError:
            return ""
        if len(ip_bytes) != 4:
            return ""
        self._ensure_loaded()
        buff = self._buffer
        index = ip_bytes[0] * VECTOR_INDEX_COLS * VECTOR_INDEX_SIZE + ip_bytes[1] * VECTOR_INDEX_SIZE
        offset = HEADER_INFO_LENGTH + index
        start_ptr = _le_uint32(buff, offset)
        end_ptr = _le_uint32(buff, offset + 4)
        if start_ptr == 0 or end_ptr == 0:
            return ""
        data_len = 0
        data_ptr = 0
        low = 0
        high = int((end_ptr - start_ptr) / SEGMENT_INDEX_SIZE_V4)
        while low <= high:
            mid = (low + high) >> 1
            ptr = int(start_ptr + mid * SEGMENT_INDEX_SIZE_V4)
            if _v4_sub_compare(ip_bytes, buff, ptr) < 0:
                high = mid - 1
            elif _v4_sub_compare(ip_bytes, buff, ptr + 4) > 0:
                low = mid + 1
            else:
                data_len = _le_uint16(buff, ptr + 8)
                data_ptr = _le_uint32(buff, ptr + 10)
                break
        if data_len <= 0:
            return ""
        raw = buff[data_ptr:data_ptr + data_len].decode("utf-8", "replace")
        return raw

    def search(self, ip):
        """查询 IP 地区（可读文本），失败返回空字符串。"""
        return format_region(self.search_raw(ip))


_searcher = None
_searcher_lock = threading.Lock()


def get_searcher(db_path=None):
    global _searcher
    if _searcher is None:
        with _searcher_lock:
            if _searcher is None:
                _searcher = XdbSearcher(db_path)
    return _searcher


def lookup_country(ip, db_path=None):
    """查询 IP 所属国家：返回 {"code": ISO2, "name": 中文国家名}，失败返回空 dict。"""
    try:
        raw = get_searcher(db_path).search_raw(ip)
    except Exception as exc:  # noqa: BLE001
        logger.debug("ip2region 国家查询失败 %s: %s", ip, exc)
        return {}
    if not raw:
        return {}
    parts = [str(item).strip() for item in str(raw).split("|")]
    name = parts[0] if parts else ""
    if not name or name == "0":
        return {}
    code = ""
    if parts and re.fullmatch(r"[A-Za-z]{2}", parts[-1] or ""):
        code = parts[-1].upper()
    return {"code": code, "name": name}


def lookup_region(ip, db_path=None):
    """便捷函数：查询单 IP 地区（失败/文件缺失返回空字符串）。"""
    try:
        return get_searcher(db_path).search(ip)
    except Exception as exc:  # noqa: BLE001
        logger.debug("ip2region 查询失败 %s: %s", ip, exc)
        return ""
