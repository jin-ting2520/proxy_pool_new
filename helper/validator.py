# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     _validators
   Description :   定义proxy验证方法  异步
   Author :        jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2023/03/10: 支持带用户认证的代理格式 username:password@ip:port
                   2025/5/16  添加socks代理效验，分别效验http、https网站
                   2025/5/18  修改代理检测方法
                   2025/5/20  异步重构提升性能
                   2026/11/27: 修复代理格式正则（端口 1-65535），新增 is_valid_proxy()
                              连接超时改为失败快速返回，增加全局并发信号量限制 socket 峰值
-------------------------------------------------
"""
__author__ = 'jingting'

import asyncio
import logging
import os
import re
import ssl

from util.six import withMetaclass
from util.singleton import Singleton
from handler.configHandler import ConfigHandler
from util.webRequest import WebRequest
import aiohttp
from aiohttp_socks import ProxyType, ProxyConnector  # 新增SOCKS支持

logger = logging.getLogger(__name__)

conf = ConfigHandler()

HEADER = {'User-Agent': WebRequest().user_agent,
          'Accept': '*/*',
          'Connection': 'keep-alive',
          'Accept-Language': 'zh-CN,zh;q=0.8'}

# 代理格式：ip:port 或 user:pass@ip:port
# - 每段 0-255，不允许前导 0（避免 01.2.3.4 这类非法格式）
# - 端口 1-65535（0 与 65536+ 均非法）
_IP_PART = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_PORT_PART = (r"(?:6553[0-5]|655[0-2]\d|65[0-4]\d{2}|6[0-4]\d{3}"
              r"|[1-5]\d{4}|[1-9]\d{3}|[1-9]\d{2}|[1-9]\d|[1-9])")
IP_REGEX = re.compile(
    r"(?:[^:@\s]+:[^@\s]+@)?"                      # 可选 user:pass@
    + _IP_PART + r"(?:\." + _IP_PART + r"){3}"     # ip 四段
    + r":" + _PORT_PART                            # port
)


def is_valid_proxy(proxy: str) -> bool:
    """
    判断代理字符串格式是否合法（ip:port 或 user:pass@ip:port）。
    纯函数、无副作用，供抓取源检测等模块复用；严格 fullmatch，不做 strip。
    """
    if not isinstance(proxy, str):
        return False
    return IP_REGEX.fullmatch(proxy) is not None


# 校验请求超时：总时长与 verifyTimeout 对齐，连接阶段最多 5 秒（失败快速返回）
try:
    _VERIFY_TIMEOUT = max(1, int(conf.verifyTimeout))
except (TypeError, ValueError):
    _VERIFY_TIMEOUT = 10
SESSION_TIMEOUT = aiohttp.ClientTimeout(total=_VERIFY_TIMEOUT,
                                        connect=min(5, _VERIFY_TIMEOUT),
                                        sock_read=_VERIFY_TIMEOUT)
# 单次校验请求使用同一套超时（避免死代理长时间占用 worker）
REQUEST_TIMEOUT = SESSION_TIMEOUT

# 全局并发上限：所有 worker 的基础校验共享，避免 100 worker × 4 校验时 socket 峰值过高。
# 可用环境变量 CHECK_CONCURRENCY 覆盖（未设置/非法/0 时按 worker 数自动计算）。
try:
    _WORKERS_NUMBER = max(1, int(conf.workersNumber))
except (TypeError, ValueError):
    _WORKERS_NUMBER = 100


def _env_int(name, default):
    """读取正整数环境变量，非法值回退默认值（避免配置错误导致 import 失败）。"""
    try:
        value = int(os.getenv(name, ""))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


CHECK_CONCURRENCY = _env_int("CHECK_CONCURRENCY", max(32, min(256, _WORKERS_NUMBER * 2)))

# 事件循环 -> 信号量（asyncio 原语绑定 loop，scheduler 每次任务都是新 loop，不能跨 loop 复用）
_LOOP_SEM_ATTR = "_proxy_pool_check_semaphore"


def get_check_semaphore():
    """ 获取当前事件循环的全局校验并发信号量（懒创建，按 loop 缓存） """
    loop = asyncio.get_running_loop()
    semaphore = getattr(loop, _LOOP_SEM_ATTR, None)
    if semaphore is None:
        semaphore = asyncio.Semaphore(CHECK_CONCURRENCY)
        setattr(loop, _LOOP_SEM_ATTR, semaphore)
    return semaphore


class ProxyValidator(withMetaclass(Singleton)):
    pre_validator = []
    # http代理连接http网站
    http_validator = []
    # http代理连接https网站
    httptohttps_validator = []
    # https代理连接https网站
    https_validator = []
    # socks4代理连接http网站
    socks4_validator = []
    # socks4代理连接https网站
    socks4tohttps_validator = []
    # socks5代理连接http网站
    socks5_validator = []
    # socks5代理连接https网站
    socks5tohttps_validator = []

    @classmethod
    def addPreValidator(cls, func):
        cls.pre_validator.append(func)
        return func

    @classmethod
    def addHttpValidator(cls, func):
        cls.http_validator.append(func)
        return func

    @classmethod
    def addHttptohttpsValidator(cls, func):
        cls.httptohttps_validator.append(func)
        return func

    @classmethod
    def addHttpsValidator(cls, func):
        cls.https_validator.append(func)
        return func

    @classmethod
    def addSocks4Validator(cls, func):
        cls.socks4_validator.append(func)
        return func

    @classmethod
    def addSocks4tohttpsValidator(cls, func):
        cls.socks4tohttps_validator.append(func)
        return func

    @classmethod
    def addSocks5Validator(cls, func):
        cls.socks5_validator.append(func)
        return func

    @classmethod
    def addSocks5tohttpsValidator(cls, func):
        cls.socks5tohttps_validator.append(func)
        return func


@ProxyValidator.addPreValidator
def formatValidator(proxy):
    """检查代理格式"""
    return is_valid_proxy(proxy)


def _parse_proxy_addr(proxy):
    """
    解析代理字符串为 (host, port, username, password)。
    兼容 ip:port 与 user:pass@ip:port 两种格式。
    """
    proxy = str(proxy).strip()
    username = password = None
    if '@' in proxy:
        auth, proxy = proxy.rsplit('@', 1)
        if ':' in auth:
            username, password = auth.split(':', 1)
        else:
            username = auth
    host, _, port = proxy.rpartition(':')
    if not host or not port.isdigit():
        raise ValueError("invalid proxy addr: %s" % proxy)
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("invalid proxy port: %s" % port)
    return host, port, username, password


# 新增代理连接器创建函数
def create_proxy_connector(proxy, proxy_type, useSsl=False):
    """创建绑定到具体代理的连接器（socks 校验必须使用 ProxyConnector）"""
    try:
        host, port, username, password = _parse_proxy_addr(proxy)
        auth_kwargs = {}
        if username is not None:
            auth_kwargs["username"] = username
            auth_kwargs["password"] = password or ""
        if useSsl:
            return ProxyConnector(proxy_type=proxy_type, host=host, port=port,
                                  proxy_ssl=ssl.create_default_context(), ssl=False, **auth_kwargs)
        else:
            return ProxyConnector(proxy_type=proxy_type, host=host, port=port, **auth_kwargs)
    except Exception as e:
        logger.warning("创建代理连接器失败 %s: %s", proxy, e)
        return None


async def _head_via_proxy(proxy, proxy_type, url, useSsl=False, request_ssl=None):
    """
    通过指定代理发起一次 HEAD 校验，返回状态码是否 200。

    连接器必须绑定具体代理（socks 代理无法像 http 代理一样用 proxy= 参数），
    因此这里只做「单次请求 + 全局并发信号量 + 快速失败」，不再为每个校验创建
    额外可复用的连接池（session 用后即关，避免 100 worker 下连接堆积）。
    """
    connector = create_proxy_connector(proxy, proxy_type, useSsl)
    if connector is None:
        return False
    try:
        async with get_check_semaphore():
            async with aiohttp.ClientSession(connector=connector, timeout=SESSION_TIMEOUT) as session:
                async with session.head(url, headers=HEADER, timeout=REQUEST_TIMEOUT, ssl=request_ssl) as resp:
                    return resp.status == 200
    except Exception as e:
        logger.debug("代理校验失败 %s -> %s: %s", proxy, url, e)
        return False
    finally:
        # ClientSession 正常关闭时会一起关闭 connector；异常路径下兜底关闭，避免连接泄漏
        try:
            if not connector.closed:
                connector.close()
        except Exception:
            pass


@ProxyValidator.addHttpValidator
async def httpTimeOutValidator(proxy):
    """http检测超时 http代理连接http网站"""
    return await _head_via_proxy(proxy, ProxyType.HTTP, conf.httpUrl)


@ProxyValidator.addHttptohttpsValidator
async def httptohttpsTimeOutValidator(proxy):
    """https检测超时  http代理连接https网站"""
    return await _head_via_proxy(proxy, ProxyType.HTTP, conf.httpsUrl, request_ssl=False)


@ProxyValidator.addHttpsValidator
async def httpsTimeOutValidator(proxy):
    """https检测超时  https代理连接https网站"""
    return await _head_via_proxy(proxy, ProxyType.HTTP, conf.httpsUrl, useSsl=True)


@ProxyValidator.addSocks4Validator
async def socks4TimeOutValidator(proxy):
    """socks4检测超时 socks4代理连接http网站"""
    return await _head_via_proxy(proxy, ProxyType.SOCKS4, conf.httpUrl)


@ProxyValidator.addSocks4tohttpsValidator
async def socks4tohttpsTimeOutValidator(proxy):
    """socks4检测超时 socks4代理连接https网站"""
    return await _head_via_proxy(proxy, ProxyType.SOCKS4, conf.httpsUrl, request_ssl=False)


@ProxyValidator.addSocks5Validator
async def socks5TimeOutValidator(proxy):
    """socks5检测超时 socks5代理连接http网站"""
    return await _head_via_proxy(proxy, ProxyType.SOCKS5, conf.httpUrl)


@ProxyValidator.addSocks5tohttpsValidator
async def socks5tohttpsTimeOutValidator(proxy):
    """socks5检测超时  socks5代理连接https网站"""
    return await _head_via_proxy(proxy, ProxyType.SOCKS5, conf.httpsUrl, request_ssl=False)


# 示例自定义校验器 异步
@ProxyValidator.addHttpValidator
async def customValidatorExample(proxy):
    """自定义validator函数，校验代理是否可用, 返回True/False"""
    return True