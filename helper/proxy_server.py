# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     proxy_server
   Description :   代理网关（HTTP / SOCKS5 代理服务器）

   - 从代理池中筛选有效 HTTP / SOCKS5 代理作为上游，做延迟/搜索引擎可用性测速；
   - 负载均衡策略：least_latency / round_robin / random；
   - 可选「优先搜索引擎可用代理」（百度、Google 等，地址可配置）；
   - HTTP 网关支持普通 HTTP 请求与 CONNECT 隧道；SOCKS5 网关支持 CONNECT；
   - 运行在调度器进程内（单实例），配置由实时配置中心热更新，状态写入 Redis 供管理后台展示。
-------------------------------------------------
   Change Activity:
                   2026/11/30: v3.5 新增
-------------------------------------------------
"""

import asyncio
import base64
import json
import logging
import select
import socket
import socketserver
import threading
import time

import aiohttp
from aiohttp_socks import ProxyConnector, ProxyType

from db.kvStore import get_store
from handler.configHandler import ConfigHandler
from handler.proxyHandler import ProxyHandler

logger = logging.getLogger(__name__)

STATUS_KEY = "proxy_pool:proxy_server:status"
REFRESH_KEY = "proxy_pool:proxy_server:refresh"
STATUS_TTL = 120
MAX_HEADER_BYTES = 64 * 1024
CONNECT_TIMEOUT = 5
RELAY_TIMEOUT = 120
FALLBACK_TEST_URL = "http://www.msftconnecttest.com/connecttest.txt"
HTTP_PORTS = (8890, 8899)
SOCKS5_PORTS = (10890, 10899)
STRATEGIES = ("least_latency", "round_robin", "random")


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _parse_proxy_addr(proxy):
    """ip:port 或 user:pass@ip:port → (host, port, username, password)。"""
    proxy = str(proxy or "").strip()
    username = password = ""
    if "@" in proxy:
        auth, proxy = proxy.rsplit("@", 1)
        if ":" in auth:
            username, password = auth.split(":", 1)
        else:
            username = auth
    host, sep, port = proxy.rpartition(":")
    if not sep or not host or not port.isdigit():
        return None, 0, "", ""
    port = int(port)
    if not 1 <= port <= 65535:
        return None, 0, "", ""
    return host, port, username, password


def _basic_auth(username, password):
    token = ("%s:%s" % (username or "", password or "")).encode("utf-8")
    return "Basic " + base64.b64encode(token).decode("ascii")


def _recv_until(sock, marker, limit=MAX_HEADER_BYTES):
    data = b""
    while marker not in data and len(data) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


def _read_exact(sock, length):
    data = b""
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            break
        data += chunk
    return data


def _relay(left, right):
    socks = [left, right]
    for item in socks:
        try:
            item.settimeout(RELAY_TIMEOUT)
        except Exception:
            pass
    try:
        while True:
            readable, _, exceptional = select.select(socks, [], socks, RELAY_TIMEOUT)
            if exceptional or not readable:
                break
            for source in readable:
                target = right if source is left else left
                try:
                    data = source.recv(65536)
                except BlockingIOError:
                    continue
                if not data:
                    return
                target.sendall(data)
    except Exception:
        return
    finally:
        try:
            left.close()
        except Exception:
            pass
        try:
            right.close()
        except Exception:
            pass


class _ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _HTTPGatewayHandler(socketserver.BaseRequestHandler):
    def handle(self):
        manager.handle_http_client(self.request)


class _SOCKS5GatewayHandler(socketserver.BaseRequestHandler):
    def handle(self):
        manager.handle_socks5_client(self.request)


class ProxyServerManager(object):
    """代理网关管理器（调度器进程内单实例）。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._started = False
        self._thread = None
        self._servers = {}
        self._http_port = 0
        self._socks_port = 0
        self._enabled = False
        self._strategy = "least_latency"
        self._prefer_search = True
        self._test_urls = []
        self._refresh_seconds = 60
        self._max_candidates = 100
        self._listeners = {"http": {"running": False, "port": 0, "error": ""},
                          "socks5": {"running": False, "port": 0, "error": ""}}
        self._candidates = {"http": [], "socks5": []}
        self._scores = {}
        self._rr = {"http": 0, "socks5": 0}
        self._stats = {
            "connections": 0, "http_plain": 0, "http_connect": 0,
            "socks5_connect": 0, "bytes_in": 0, "bytes_out": 0,
            "upstream_errors": 0, "active": 0, "started_at": _now(),
            "last_error": "",
        }
        self._last_refresh = 0
        self._last_status_write = 0
        self._refresh_running = False
        self._load_offset = {"http": 0, "socks5": 0}

    # ------------------------------------------------------------------ #
    # 配置
    # ------------------------------------------------------------------ #
    def _read_config(self):
        conf = ConfigHandler()
        self._enabled = bool(conf.proxyServerEnabled)
        try:
            self._http_port = int(conf.proxyServerHttpPort)
        except Exception:
            self._http_port = HTTP_PORTS[1]
        try:
            self._socks_port = int(conf.proxyServerSocks5Port)
        except Exception:
            self._socks_port = SOCKS5_PORTS[1]
        strategy = str(conf.proxyServerStrategy or "least_latency")
        self._strategy = strategy if strategy in STRATEGIES else "least_latency"
        self._prefer_search = bool(conf.proxyServerPreferSearch)
        try:
            self._refresh_seconds = max(10, int(conf.proxyServerRefreshSeconds or 60))
        except Exception:
            self._refresh_seconds = 60
        try:
            self._max_candidates = max(5, int(conf.proxyServerMaxCandidates or 100))
        except Exception:
            self._max_candidates = 100
        urls = conf.proxyServerTestUrls
        if isinstance(urls, str):
            try:
                urls = json.loads(urls)
            except Exception:
                urls = None
        if isinstance(urls, list) and urls:
            self._test_urls = [str(item).strip() for item in urls
                               if isinstance(item, str) and item.strip()][:6]
        else:
            self._test_urls = ["https://www.baidu.com", "https://www.google.com"]

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def start(self):
        with self._lock:
            if self._started:
                return
            self._started = True
            self._thread = threading.Thread(target=self._run_loop, name="proxy-server", daemon=True)
            self._thread.start()
            logger.info("代理网关管理器已启动")

    def _run_loop(self):
        while self._started:
            try:
                self._read_config()
                self._apply_listeners()
                force = self._consume_refresh_flag()
                if (self._enabled and not self._refresh_running
                        and (force or time.time() - self._last_refresh >= self._refresh_seconds)):
                    self._refresh_running = True
                    threading.Thread(target=self._refresh_worker, name="proxy-server-refresh",
                                     daemon=True).start()
                if time.time() - self._last_status_write >= 2:
                    self._write_status()
                    self._last_status_write = time.time()
            except Exception as exc:  # noqa: BLE001 - 网关故障不能拖垮调度器
                logger.warning("代理网关循环异常: %s", exc)
                self._stats["last_error"] = str(exc)[:200]
            time.sleep(2)

    def _refresh_worker(self):
        """后台测速，避免阻塞监听/状态/配置热更新。"""
        try:
            self._refresh_scores()
            self._last_refresh = time.time()
        except Exception as exc:  # noqa: BLE001
            logger.warning("代理网关测速异常: %s", exc)
            self._stats["last_error"] = str(exc)[:200]
        finally:
            self._refresh_running = False
            try:
                self._write_status()
            except Exception:
                pass

    def _apply_listeners(self):
        with self._lock:
            if not self._enabled:
                self._stop_listeners()
                return
            if self._listeners["http"]["running"] and self._http_port != self._listeners["http"]["port"]:
                self._stop_listener("http")
            if self._listeners["socks5"]["running"] and self._socks_port != self._listeners["socks5"]["port"]:
                self._stop_listener("socks5")
            if not self._listeners["http"]["running"]:
                self._start_listener("http", self._http_port)
            if not self._listeners["socks5"]["running"]:
                self._start_listener("socks5", self._socks_port)

    def _start_listener(self, protocol, port):
        handler = _HTTPGatewayHandler if protocol == "http" else _SOCKS5GatewayHandler
        try:
            server = _ThreadingTCPServer(("0.0.0.0", int(port)), handler)
        except Exception as exc:  # noqa: BLE001
            self._listeners[protocol] = {"running": False, "port": int(port),
                                         "error": "%s: %s" % (type(exc).__name__, exc)}
            logger.warning("代理网关 %s 监听 :%s 失败: %s", protocol, port, exc)
            return
        thread = threading.Thread(target=server.serve_forever,
                                  name="proxy-%s-%s" % (protocol, port), daemon=True)
        thread.start()
        self._servers[protocol] = (server, thread)
        self._listeners[protocol] = {"running": True, "port": int(port), "error": ""}
        logger.info("代理网关 %s 已监听 :%s", protocol, port)

    def _stop_listener(self, protocol):
        entry = self._servers.pop(protocol, None)
        if entry:
            server, thread = entry
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        self._listeners[protocol] = {"running": False,
                                     "port": self._listeners[protocol].get("port", 0),
                                     "error": ""}

    def _stop_listeners(self):
        for protocol in list(self._servers.keys()):
            self._stop_listener(protocol)

    def _consume_refresh_flag(self):
        try:
            store = get_store()
            if store.available and store.delete(REFRESH_KEY):
                return True
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------ #
    # 候选与测速
    # ------------------------------------------------------------------ #
    @staticmethod
    def _match_type(proxy_type, protocol):
        types = proxy_type if isinstance(proxy_type, (list, tuple)) else [proxy_type]
        types = [str(item) for item in types if item]
        if protocol == "http":
            return any(item in ("http", "httptohttps", "https") for item in types)
        return any(item in ("socks5", "socks5tohttps") for item in types)

    def _load_candidates(self, protocol):
        try:
            proxies = ProxyHandler().getAll()
        except Exception as exc:
            logger.warning("读取代理池候选失败: %s", exc)
            return []
        matched = []
        for proxy in proxies:
            if not self._match_type(getattr(proxy, "proxy_type", None), protocol):
                continue
            addr = getattr(proxy, "proxy", "")
            if addr:
                matched.append(addr)
        if not matched:
            return []
        # 每轮从不同位置取样，避免长期只测到代理池开头的一小批代理
        offset = int(self._load_offset.get(protocol, 0)) % len(matched)
        window = min(len(matched), max(self._max_candidates * 2, 80))
        rotated = matched[offset:] + matched[:offset]
        self._load_offset[protocol] = offset + window
        return rotated[:window]

    def _refresh_scores(self):
        for protocol in ("http", "socks5"):
            candidates = self._load_candidates(protocol)
            if not candidates:
                self._candidates[protocol] = []
                continue
            try:
                results = asyncio.run(self._probe_candidates(protocol, candidates))
            except Exception as exc:
                logger.warning("代理网关测速失败 %s: %s", protocol, exc)
                results = {}
            now = time.time()
            with self._lock:
                for addr in candidates:
                    item = results.get(addr) or {}
                    old = self._scores.get(addr) or {}
                    latency = item.get("latency_ms")
                    search_ok = item.get("search_ok") or {}
                    ok = bool(item.get("ok"))
                    failures = 0 if ok else int(old.get("failures") or 0) + 1
                    cooldown = 0 if ok else max(float(old.get("cooldown") or 0),
                                                now + min(300, 30 * failures))
                    score = {
                        "proxy": addr, "protocol": protocol,
                        "latency_ms": latency if latency is not None else old.get("latency_ms"),
                        "ok": ok, "search_ok": search_ok,
                        "search_hits": sum(1 for value in search_ok.values() if value),
                        "failures": failures, "cooldown": cooldown,
                        "checked_at": _now(), "checked_epoch": now,
                    }
                    self._scores[addr] = score
                # 保留最近 15 分钟内测速过的所有候选（轮换采样累积覆盖），而不是只保留本轮样本
                entries = []
                for score in self._scores.values():
                    if score.get("protocol") != protocol:
                        continue
                    if now - float(score.get("checked_epoch") or 0) > 600:
                        continue
                    if float(score.get("cooldown") or 0) > now:
                        continue
                    entries.append(dict(score))
            def sort_key(item):
                search_pref = -int(item.get("search_hits") or 0) if self._prefer_search else 0
                return (search_pref,
                        item.get("latency_ms") or 999999,
                        item.get("failures") or 0)
            entries.sort(key=sort_key)
            self._candidates[protocol] = entries[:self._max_candidates]
            if protocol == "http":
                self._http_candidate_count = len(self._candidates[protocol])
            else:
                self._socks_candidate_count = len(self._candidates[protocol])

    async def _probe_candidates(self, protocol, candidates):
        connector_type = ProxyType.HTTP if protocol == "http" else ProxyType.SOCKS5
        semaphore = asyncio.Semaphore(20)
        urls = self._test_urls or ["http://www.baidu.com"]
        timeout = aiohttp.ClientTimeout(total=6, connect=4)

        async def probe_once(addr):
            host, port, username, password = _parse_proxy_addr(addr)
            if not host:
                return addr, {"ok": False}
            kwargs = {}
            if username:
                kwargs["username"] = username
                kwargs["password"] = password
            started = time.time()
            search_ok = {}
            ok = False
            latency = None
            connector = None
            async with semaphore:
                try:
                    connector = ProxyConnector(proxy_type=connector_type, host=host,
                                               port=port, **kwargs)
                    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                        for url in urls:
                            try:
                                async with session.get(url, allow_redirects=True) as response:
                                    passed = 200 <= response.status < 400
                                    search_ok[url] = passed
                                    if passed:
                                        ok = True
                                        if latency is None:
                                            latency = int((time.time() - started) * 1000)
                            except Exception:
                                search_ok[url] = False
                        # 搜索引擎目标都不可达时，用通用目标兜底判断代理本身是否可用
                        # （仍会保留 search_ok 结果，因此百度/Google 优先级不受影响）
                        if not ok:
                            try:
                                async with session.get(FALLBACK_TEST_URL, allow_redirects=True) as response:
                                    if 200 <= response.status < 400:
                                        ok = True
                                        if latency is None:
                                            latency = int((time.time() - started) * 1000)
                            except Exception:
                                pass
                except Exception:
                    pass
                finally:
                    try:
                        if connector is not None and not connector.closed:
                            connector.close()
                    except Exception:
                        pass
            return addr, {"ok": ok, "latency_ms": latency, "search_ok": search_ok}

        # 单轮最多采样 40 个，保证刷新周期可控（测速在后台线程运行）
        sample = candidates[: min(max(self._max_candidates, 80), 80)]
        tasks = [probe_once(addr) for addr in sample]
        output = {}
        for addr, result in await asyncio.gather(*tasks):
            output[addr] = result
        return output

    # ------------------------------------------------------------------ #
    # 选择与故障
    # ------------------------------------------------------------------ #
    def _pick(self, protocol):
        with self._lock:
            entries = list(self._candidates.get(protocol) or [])
            now = time.time()
            entries = [item for item in entries if (item.get("cooldown") or 0) <= now]
            if not entries:
                return None
            strategy = self._strategy
            if strategy == "random":
                import random
                return random.choice(entries)
            if strategy == "round_robin":
                index = self._rr.get(protocol, 0) % len(entries)
                self._rr[protocol] = index + 1
                return entries[index]
            entries.sort(key=lambda item: (
                -int(item.get("search_hits") or 0) if self._prefer_search else 0,
                item.get("latency_ms") or 999999,
                item.get("failures") or 0,
            ))
            return entries[0]

    def _target_search_urls(self, target):
        """把请求目标主机映射到对应的搜索引擎测速地址（google.com → Google 测试 URL）。"""
        target = str(target or "").split(":")[0].lower()
        if not target:
            return []
        matched = []
        for url in self._test_urls:
            host = str(url).split("://", 1)[-1].split("/", 1)[0].split(":")[0].lower()
            if host and host in target:
                matched.append(url)
        return matched

    def _pick_many(self, protocol, limit=3, target=None):
        """按策略/目标站点返回最多 limit 个候选（用于失败自动换下一个）。

        target 为请求目标主机（如 www.google.com:443）时：优先选择「该目标站点
        可访问」的代理（利用百度/Google 测速结果），再按整体搜索引擎通过数与延迟排序。
        """
        with self._lock:
            entries = list(self._candidates.get(protocol) or [])
            now = time.time()
            entries = [item for item in entries if (item.get("cooldown") or 0) <= now]
            if not entries:
                return []
            target_urls = self._target_search_urls(target) if self._prefer_search else []
            strategy = self._strategy
            if strategy == "random":
                import random
                return [random.choice(entries)]
            if strategy == "round_robin":
                start = self._rr.get(protocol, 0)
                ordered = entries[start:] + entries[:start]
                self._rr[protocol] = start + 1
                return [item["proxy"] for item in ordered[:max(1, limit)]]

            def key(item):
                search_ok = item.get("search_ok") or {}
                if target_urls:
                    target_ok = 0 if any(search_ok.get(url) for url in target_urls) else 1
                else:
                    target_ok = 0
                search_rank = -int(item.get("search_hits") or 0) if self._prefer_search else 0
                return (target_ok, search_rank,
                        item.get("latency_ms") or 999999,
                        item.get("failures") or 0)

            entries.sort(key=key)
            return [item["proxy"] for item in entries[:max(1, limit)]]

    def _mark_failure(self, proxy, reason=""):
        with self._lock:
            score = dict(self._scores.get(proxy) or {})
            score["failures"] = int(score.get("failures") or 0) + 1
            score["cooldown"] = time.time() + min(300, 30 * score["failures"])
            score["proxy"] = proxy
            self._scores[proxy] = score
            self._stats["upstream_errors"] += 1
            if reason:
                self._stats["last_error"] = str(reason)[:200]

    # ------------------------------------------------------------------ #
    # HTTP 网关
    # ------------------------------------------------------------------ #
    def handle_http_client(self, client):
        self._stats["connections"] += 1
        self._stats["active"] += 1
        upstream = None
        try:
            client.settimeout(30)
            head = _recv_until(client, b"\r\n\r\n")
            if not head:
                return
            header_block, _, rest = head.partition(b"\r\n\r\n")
            lines = header_block.decode("latin-1", "replace").split("\r\n")
            if not lines:
                return
            parts = lines[0].split(" ")
            if len(parts) < 3:
                return
            method, target, version = parts[0], parts[1], parts[2]
            headers = lines[1:]
            connect_target = target
            if method.upper() == "CONNECT":
                connect_target = target.split(":")[0]
            else:
                connect_target = target.split("://", 1)[-1].split("/", 1)[0]
            candidates = self._pick_many("http", limit=3, target=connect_target)
            if not candidates:
                self._send_error(client, 502, "No upstream proxy available")
                return
            if not method.upper() == "CONNECT" and not (
                    target.startswith("http://") or target.startswith("https://")):
                self._send_error(client, 400, "This is a proxy server; use absolute URL or CONNECT")
                return
            last_error = ""
            for proxy in candidates:
                host, port, username, password = _parse_proxy_addr(proxy)
                if not host:
                    continue
                upstream = None
                try:
                    upstream = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
                    # 握手阶段用短超时，避免上游代理接受 TCP 但不响应时把客户端拖到 30 秒
                    upstream.settimeout(CONNECT_TIMEOUT)
                    if method.upper() == "CONNECT":
                        lines_out = ["CONNECT %s %s" % (target, version), "Host: %s" % target]
                        if username:
                            lines_out.append("Proxy-Authorization: " + _basic_auth(username, password))
                        upstream.sendall(("\r\n".join(lines_out) + "\r\n\r\n").encode("latin-1"))
                        reply = _recv_until(upstream, b"\r\n\r\n")
                        if not reply:
                            raise ConnectionError("upstream CONNECT no reply")
                        status_line = reply.split(b"\r\n", 1)[0].decode("latin-1", "replace")
                        if " 200 " not in (status_line + " "):
                            raise ConnectionError("upstream CONNECT rejected: %s" % status_line[:100])
                        client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                        upstream.settimeout(RELAY_TIMEOUT)
                        self._stats["http_connect"] += 1
                        if rest:
                            upstream.sendall(rest)
                        _relay(client, upstream)
                        upstream = None
                        return
                    # 普通 HTTP：先读上游响应头，>=400 时尝试下一个候选
                    filtered = []
                    for line in headers:
                        lower = line.lower()
                        if lower.startswith("proxy-connection:") or lower.startswith("proxy-authorization:"):
                            continue
                        filtered.append(line)
                    filtered.append("Connection: close")
                    if username:
                        filtered.append("Proxy-Authorization: " + _basic_auth(username, password))
                    body = rest
                    content_length = 0
                    for line in headers:
                        if line.lower().startswith("content-length:"):
                            try:
                                content_length = int(line.split(":", 1)[1].strip())
                            except Exception:
                                content_length = 0
                            break
                    if content_length > 0 and len(body) < content_length:
                        body += _read_exact(client, content_length - len(body))
                    request = ("%s %s %s\r\n" % (method, target, version)
                               + "\r\n".join(filtered) + "\r\n\r\n").encode("latin-1") + body
                    upstream.sendall(request)
                    response_head = _recv_until(upstream, b"\r\n\r\n")
                    if not response_head:
                        raise ConnectionError("upstream no response")
                    status_part = response_head.split(b"\r\n", 1)[0]
                    try:
                        status_code = int(status_part.split(b" ")[1])
                    except Exception:
                        status_code = 200
                    if status_code >= 400:
                        raise ConnectionError("upstream HTTP %s" % status_code)
                    client.sendall(response_head)
                    self._stats["http_plain"] += 1
                    upstream.settimeout(RELAY_TIMEOUT)
                    while True:
                        try:
                            data = upstream.recv(65536)
                        except socket.timeout:
                            break
                        if not data:
                            break
                        client.sendall(data)
                    upstream = None
                    return
                except Exception as exc:  # noqa: BLE001
                    last_error = "%s: %s" % (type(exc).__name__, exc)
                    self._mark_failure(proxy, last_error)
                    try:
                        if upstream is not None:
                            upstream.close()
                    except Exception:
                        pass
                    upstream = None
                    continue
            self._send_error(client, 502, "All upstream proxies failed: " + last_error[:120])
        except Exception as exc:  # noqa: BLE001
            logger.debug("HTTP 网关连接异常: %s", exc)
            try:
                self._send_error(client, 502, "Gateway error")
            except Exception:
                pass
        finally:
            self._stats["active"] = max(0, self._stats["active"] - 1)
            try:
                if upstream is not None:
                    upstream.close()
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass

    @staticmethod
    def _send_error(client, status, message):
        body = ("%s %s" % (status, message)).encode("utf-8")
        head = ("HTTP/1.1 %s Error\r\nContent-Type: text/plain; charset=utf-8\r\n"
                "Content-Length: %d\r\nConnection: close\r\n\r\n" % (status, len(body)))
        client.sendall(head.encode("latin-1") + body)

    # ------------------------------------------------------------------ #
    # SOCKS5 网关
    # ------------------------------------------------------------------ #
    def handle_socks5_client(self, client):
        self._stats["connections"] += 1
        self._stats["active"] += 1
        upstream = None
        try:
            client.settimeout(30)
            greeting = _read_exact(client, 2)
            if len(greeting) < 2 or greeting[0] != 5:
                return
            methods = _read_exact(client, greeting[1])
            if not methods:
                return
            client.sendall(b"\x05\x00")
            request = _read_exact(client, 4)
            if len(request) < 4 or request[0] != 5 or request[1] != 1:
                client.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            atyp = request[3]
            if atyp == 1:
                host = socket.inet_ntoa(_read_exact(client, 4))
            elif atyp == 3:
                length = _read_exact(client, 1)[0]
                host = _read_exact(client, length).decode("latin-1", "replace")
            elif atyp == 4:
                raw = _read_exact(client, 16)
                host = socket.inet_ntop(socket.AF_INET6, raw)
            else:
                client.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            port = int.from_bytes(_read_exact(client, 2), "big")
            candidates = self._pick_many("socks5", limit=3, target=host)
            upstream = None
            for proxy in candidates:
                upstream = self._socks5_connect_upstream(proxy, host, port)
                if upstream is not None:
                    break
                self._mark_failure(proxy, "socks5 upstream failed")
            if upstream is None:
                client.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            client.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            self._stats["socks5_connect"] += 1
            _relay(client, upstream)
            upstream = None
        except Exception as exc:  # noqa: BLE001
            logger.debug("SOCKS5 网关连接异常: %s", exc)
        finally:
            self._stats["active"] = max(0, self._stats["active"] - 1)
            for sock in (upstream, client):
                try:
                    if sock is not None:
                        sock.close()
                except Exception:
                    pass

    def _socks5_connect_upstream(self, proxy, host, port):
        up_host, up_port, username, password = _parse_proxy_addr(proxy)
        if not up_host:
            return None
        try:
            sock = socket.create_connection((up_host, up_port), timeout=CONNECT_TIMEOUT)
            sock.settimeout(CONNECT_TIMEOUT)
            if username:
                sock.sendall(b"\x05\x02\x00\x02")
            else:
                sock.sendall(b"\x05\x01\x00")
            reply = _read_exact(sock, 2)
            if len(reply) < 2:
                sock.close()
                return None
            method = reply[1]
            if method == 2:
                user = (username or "").encode("utf-8")
                pwd = (password or "").encode("utf-8")
                sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(pwd)]) + pwd)
                auth_reply = _read_exact(sock, 2)
                if len(auth_reply) < 2 or auth_reply[1] != 0:
                    sock.close()
                    return None
            elif method != 0:
                sock.close()
                return None
            try:
                packed = socket.inet_aton(host)
                address = b"\x01" + packed
            except OSError:
                raw = host.encode("idna")[:255]
                address = b"\x03" + bytes([len(raw)]) + raw
            sock.sendall(b"\x05\x01\x00" + address + int(port).to_bytes(2, "big"))
            head = _read_exact(sock, 4)
            if len(head) < 4 or head[1] != 0:
                sock.close()
                return None
            atyp = head[3]
            if atyp == 1:
                _read_exact(sock, 4 + 2)
            elif atyp == 3:
                length = _read_exact(sock, 1)[0]
                _read_exact(sock, length + 2)
            elif atyp == 4:
                _read_exact(sock, 16 + 2)
            return sock
        except Exception:
            return None

    # ------------------------------------------------------------------ #
    # 状态
    # ------------------------------------------------------------------ #
    def status(self):
        with self._lock:
            candidates = []
            for protocol in ("http", "socks5"):
                for item in (self._candidates.get(protocol) or [])[:60]:
                    candidates.append(dict(item))
            return {
                "enabled": self._enabled,
                "running": any(item.get("running") for item in self._listeners.values()),
                "listeners": {key: dict(value) for key, value in self._listeners.items()},
                "ports": {"http": self._http_port, "socks5": self._socks_port,
                          "http_range": list(HTTP_PORTS), "socks5_range": list(SOCKS5_PORTS)},
                "strategy": self._strategy,
                "prefer_search": self._prefer_search,
                "test_urls": list(self._test_urls),
                "refresh_seconds": self._refresh_seconds,
                "candidates_count": {key: len(value) for key, value in self._candidates.items()},
                "stats": dict(self._stats),
                "last_refresh": self._last_refresh,
                "checked_at": _now(),
                "candidates": candidates,
            }

    def _write_status(self):
        try:
            store = get_store()
            if store.available:
                store.set(STATUS_KEY, json.dumps(self.status(), ensure_ascii=False), ex=STATUS_TTL)
        except Exception:
            pass

    def request_refresh(self):
        try:
            store = get_store()
            if store.available:
                store.set(REFRESH_KEY, "1", ex=60)
        except Exception:
            pass


manager = ProxyServerManager()
