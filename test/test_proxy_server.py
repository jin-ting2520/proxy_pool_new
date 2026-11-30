# -*- coding: utf-8 -*-
"""代理网关测试（helper/proxy_server.py，v3.5）

覆盖：
  - 协议类型匹配、负载均衡策略（低延迟/轮询/随机/冷却）
  - 状态结构
  - HTTP CONNECT 转发（本地假上游代理）
  - SOCKS5 CONNECT 转发（本地假上游 SOCKS5）
"""

import socket
import threading
import time
import unittest
from unittest import mock

import pp_test_support as support

support.configure_env()

import helper.proxy_server as ps  # noqa: E402


def recv_until(sock, marker, limit=65536):
    data = b""
    while marker not in data and len(data) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


class FakeHTTPProxy(threading.Thread):
    """极简 HTTP 代理：接受 CONNECT 后回 200，并原样回显后续数据。"""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.stopped = False

    def run(self):
        try:
            conn, _ = self.sock.accept()
            header = recv_until(conn, b"\r\n\r\n")
            if header.startswith(b"CONNECT"):
                conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            while not self.stopped:
                data = conn.recv(4096)
                if not data:
                    break
                conn.sendall(data)
            conn.close()
        except Exception:
            pass

    def close(self):
        self.stopped = True
        try:
            self.sock.close()
        except Exception:
            pass


class FakeSOCKS5Proxy(threading.Thread):
    """极简 SOCKS5 代理：无认证，接受 CONNECT 后回成功并回显。"""

    def __init__(self):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]

    def run(self):
        try:
            conn, _ = self.sock.accept()
            conn.recv(4)  # ver, nmethods, methods...
            conn.sendall(b"\x05\x00")
            head = conn.recv(4)
            atyp = head[3]
            if atyp == 1:
                conn.recv(4 + 2)
            elif atyp == 3:
                length = conn.recv(1)[0]
                conn.recv(length + 2)
            elif atyp == 4:
                conn.recv(16 + 2)
            conn.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                conn.sendall(data)
            conn.close()
        except Exception:
            pass

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.manager = ps.ProxyServerManager()
        self.manager._max_candidates = 100

    def test_match_type(self):
        self.assertTrue(ps.ProxyServerManager._match_type(["http", "socks4"], "http"))
        self.assertTrue(ps.ProxyServerManager._match_type(["httptohttps"], "http"))
        self.assertFalse(ps.ProxyServerManager._match_type(["socks5"], "http"))
        self.assertTrue(ps.ProxyServerManager._match_type(["socks5", "socks5tohttps"], "socks5"))
        self.assertFalse(ps.ProxyServerManager._match_type(None, "socks5"))

    def test_pick_prefers_lowest_latency(self):
        self.manager._candidates = {"http": [
            {"proxy": "slow", "latency_ms": 300, "cooldown": 0},
            {"proxy": "fast", "latency_ms": 50, "cooldown": 0},
        ]}
        self.assertEqual(self.manager._pick("http")["proxy"], "fast")

    def test_pick_ignores_search_ok(self):
        """搜索引擎可用性仅展示，不参与负载均衡排序。"""
        self.manager._candidates = {"http": [
            {"proxy": "fast-no-search", "latency_ms": 20, "cooldown": 0,
             "search_ok": {"https://www.baidu.com": False, "https://www.google.com": False}},
            {"proxy": "slow-search", "latency_ms": 900, "cooldown": 0,
             "search_ok": {"https://www.baidu.com": True, "https://www.google.com": True}},
        ]}
        self.assertEqual(self.manager._pick("http")["proxy"], "fast-no-search")

    def test_pick_skips_cooldown(self):
        self.manager._candidates = {"http": [
            {"proxy": "cool", "latency_ms": 1, "cooldown": time.time() + 300},
            {"proxy": "ok", "latency_ms": 100, "cooldown": 0},
        ]}
        self.assertEqual(self.manager._pick("http")["proxy"], "ok")

    def test_pick_round_robin(self):
        self.manager._strategy = "round_robin"
        self.manager._candidates = {"http": [
            {"proxy": "a", "latency_ms": 10, "cooldown": 0},
            {"proxy": "b", "latency_ms": 20, "cooldown": 0},
        ]}
        first = self.manager._pick("http")["proxy"]
        second = self.manager._pick("http")["proxy"]
        self.assertNotEqual(first, second)

    def test_pick_returns_none_when_empty(self):
        self.manager._candidates = {"http": []}
        self.assertIsNone(self.manager._pick("http"))

    def test_load_candidates_keeps_region(self):
        class FakeProxy(object):
            def __init__(self, addr, proxy_type, region):
                self.proxy = addr
                self.proxy_type = proxy_type
                self.region = region

        class FakeHandler(object):
            def getAll(self):
                return [FakeProxy("1.1.1.1:8000", ["http"], "中国 北京"),
                        FakeProxy("2.2.2.2:1080", ["socks5"], "美国")]

        with mock.patch.object(ps, "ProxyHandler", FakeHandler):
            loaded = self.manager._load_candidates("http")
        self.assertIn("1.1.1.1:8000", loaded)
        self.assertNotIn("2.2.2.2:1080", loaded)
        self.assertEqual(self.manager._region_map.get("1.1.1.1:8000"), "中国 北京")

    def test_search_qualified_requires_all_urls(self):
        self.manager._search_urls = ["https://www.baidu.com", "https://www.google.com"]
        self.assertTrue(self.manager._search_qualified(
            {"search_ok": {"https://www.baidu.com": True, "https://www.google.com": True}}))
        self.assertFalse(self.manager._search_qualified(
            {"search_ok": {"https://www.baidu.com": True, "https://www.google.com": False}}))
        self.assertFalse(self.manager._search_qualified({"search_ok": {}}))
        self.manager._search_urls = []
        self.assertTrue(self.manager._search_qualified({"search_ok": {}}))

    def test_country_filter_and_summary(self):
        entries = [
            {"proxy": "a", "country_code": "US", "country_name": "美国", "latency_ms": 10},
            {"proxy": "b", "country_code": "JP", "country_name": "日本", "latency_ms": 20},
            {"proxy": "c", "country_code": "US", "country_name": "美国", "latency_ms": 30},
        ]
        summary = ps.ProxyServerManager._country_summary(entries)
        self.assertEqual(summary[0], {"code": "US", "name": "美国", "count": 2})
        filtered = ps.ProxyServerManager._filter_by_countries(entries, ["jp"])
        self.assertEqual([item["proxy"] for item in filtered], ["b"])
        self.assertEqual(len(ps.ProxyServerManager._filter_by_countries(entries, [])), 3)

    def test_reapply_country_filter_uses_qualified_candidates(self):
        self.manager._qualified_candidates = {"http": [
            {"proxy": "us-1", "country_code": "US", "latency_ms": 10},
            {"proxy": "jp-1", "country_code": "JP", "latency_ms": 20},
        ], "socks5": []}
        self.manager._selected_countries = ["US"]
        self.manager._reapply_country_filter()
        self.assertEqual([item["proxy"] for item in self.manager._candidates["http"]], ["us-1"])
        self.manager._selected_countries = []
        self.manager._reapply_country_filter()
        self.assertEqual(len(self.manager._candidates["http"]), 2)

    def test_telegram_qualified_for_socks5(self):
        self.manager._telegram_test_url = "https://api.telegram.org"
        self.assertTrue(self.manager._telegram_qualified(
            {"protocol": "socks5", "telegram_ok": True}))
        self.assertFalse(self.manager._telegram_qualified(
            {"protocol": "socks5", "telegram_ok": False}))
        self.assertFalse(self.manager._telegram_qualified(
            {"protocol": "socks5"}))
        self.assertTrue(self.manager._telegram_qualified(
            {"protocol": "http", "telegram_ok": None}))
        self.manager._telegram_test_url = ""
        self.assertTrue(self.manager._telegram_qualified({"protocol": "socks5"}))

    def test_status_shape(self):
        self.manager._read_config()
        status = self.manager.status()
        for field in ("enabled", "running", "listeners", "ports", "strategy",
                      "test_urls", "search_urls", "candidates_count", "stats", "candidates",
                      "countries", "selected_countries", "telegram_required"):
            self.assertIn(field, status)
        self.assertIn("http", status["listeners"])
        self.assertIn("socks5", status["listeners"])
        self.assertIn("connections", status["stats"])


class HTTPGatewayTest(unittest.TestCase):
    def test_connect_relay(self):
        upstream = FakeHTTPProxy()
        upstream.start()
        client, server = socket.socketpair()
        manager = ps.ProxyServerManager()
        manager._candidates = {"http": [
            {"proxy": "127.0.0.1:%s" % upstream.port, "latency_ms": 1,
             "search_hits": 1, "cooldown": 0, "failures": 0},
        ]}
        thread = threading.Thread(target=manager.handle_http_client, args=(server,), daemon=True)
        thread.start()
        try:
            client.settimeout(5)
            client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
            response = recv_until(client, b"\r\n\r\n")
            self.assertIn(b"200 Connection Established", response)
            client.sendall(b"hello-through-gateway")
            echoed = b""
            while len(echoed) < len(b"hello-through-gateway"):
                echoed += client.recv(4096)
            self.assertEqual(echoed, b"hello-through-gateway")
        finally:
            client.close()
            server.close()
            upstream.close()
            thread.join(timeout=3)


class SOCKS5GatewayTest(unittest.TestCase):
    def test_socks5_connect_relay(self):
        upstream = FakeSOCKS5Proxy()
        upstream.start()
        client, server = socket.socketpair()
        manager = ps.ProxyServerManager()
        manager._candidates = {"socks5": [
            {"proxy": "127.0.0.1:%s" % upstream.port, "latency_ms": 1,
             "search_hits": 1, "cooldown": 0, "failures": 0},
        ]}
        thread = threading.Thread(target=manager.handle_socks5_client, args=(server,), daemon=True)
        thread.start()
        try:
            client.settimeout(5)
            client.sendall(b"\x05\x01\x00")
            self.assertEqual(client.recv(2), b"\x05\x00")
            host = b"example.com"
            client.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + (443).to_bytes(2, "big"))
            reply = b""
            while len(reply) < 10:
                reply += client.recv(10 - len(reply))
            self.assertEqual(reply[1], 0)
            client.sendall(b"ping-via-socks5")
            echoed = b""
            while len(echoed) < len(b"ping-via-socks5"):
                echoed += client.recv(4096)
            self.assertEqual(echoed, b"ping-via-socks5")
        finally:
            client.close()
            server.close()
            upstream.close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
