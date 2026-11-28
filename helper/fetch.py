# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     fetch
   Author :        jingting
   date：          2026/11/27
   Description :   抓取调度（多线程并发抓取 + 统一汇总）

   相对旧版改动：
     1. 抓取源来自 SourceHandler（支持管理后台动态启用/禁用与自定义源）
     2. 中间结果只保存 "ip:port -> 来源列表" 字符串，不再为每条代理创建 Proxy 对象，
        降低大批量抓取（数十万条）时的内存峰值
     3. 单源抓取超时保护（FETCH_SOURCE_TIMEOUT），避免个别源阻塞整轮抓取
     4. 抓取完成写入统计（抓取耗时/各源产出/格式合法数），供管理后台图表使用
-------------------------------------------------
   Change Activity:
                   2021/11/18: 多线程采集
                   2026/11/27: v3.0.0 动态源 + 内存/超时优化 + 统计
-------------------------------------------------
"""
__author__ = 'jingting'

import threading
import time
from collections import Counter
from datetime import datetime

from helper.proxy import Proxy
from helper.upstream import check_upstream
from helper.check import DoValidator
from handler.logHandler import LogHandler
from handler.proxyHandler import ProxyHandler
from handler.sourceHandler import SourceError, SourceHandler
from handler.configHandler import ConfigHandler


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class _ThreadFetcher(threading.Thread):
    """单源抓取线程：只收集字符串与来源，不构造 Proxy。"""

    def __init__(self, source_name, proxy_sources, proxy_total, limit=None,
                 timeout=None, log=None, proxy_meta=None):
        threading.Thread.__init__(self, name="fetch-%s" % source_name, daemon=True)
        self.fetch_source = source_name
        self.proxy_sources = proxy_sources
        self.proxy_total = proxy_total
        self.proxy_meta = proxy_meta if proxy_meta is not None else {}
        self.limit = limit
        self.timeout = timeout
        self.log = log or LogHandler("fetcher")
        self.error = None
        self.timeout_hit = False

    def run(self):
        self.log.info("ProxyFetch - %s: start" % self.fetch_source)
        started = time.time()
        count = 0
        try:
            fetcher = SourceHandler().resolve_fetcher(self.fetch_source)
            for item in fetcher():
                meta = {}
                if isinstance(item, dict):
                    proxy = str(item.get("proxy") or "").strip()
                    for meta_key in ("anonymous", "region"):
                        value = item.get(meta_key)
                        if value not in (None, ""):
                            meta[meta_key] = value
                else:
                    proxy = str(item or "").strip()
                if not proxy:
                    continue
                count += 1
                self.proxy_total['total'] += 1
                self.proxy_total[self.fetch_source] += 1
                if meta:
                    existing_meta = self.proxy_meta.get(proxy)
                    if existing_meta is None:
                        self.proxy_meta[proxy] = dict(meta)
                    else:
                        for meta_key, value in meta.items():
                            if existing_meta.get(meta_key) in (None, ""):
                                existing_meta[meta_key] = value
                sources = self.proxy_sources.get(proxy)
                if sources is None:
                    self.proxy_sources[proxy] = [self.fetch_source]
                elif self.fetch_source not in sources:
                    sources.append(self.fetch_source)
                if self.limit and count >= self.limit:
                    break
                if self.timeout and time.time() - started > self.timeout:
                    self.timeout_hit = True
                    self.log.warning("ProxyFetch - %s: 抓取超时（>%ss），已抓取 %s 条",
                                     self.fetch_source, self.timeout, count)
                    break
        except Exception as exc:  # noqa: BLE001 - 单源异常不影响其它源
            self.error = str(exc)
            self.log.error("ProxyFetch - %s: error %s" % (self.fetch_source, exc))
        finally:
            self.log.info("ProxyFetch - %s: done, %s proxies in %.1fs",
                          self.fetch_source, count, time.time() - started)


class Fetcher(object):
    name = "fetcher"

    def __init__(self):
        self.log = LogHandler(self.name)
        self.conf = ConfigHandler()
        self.source_handler = SourceHandler()

    def _resolve_sources(self, requested=None):
        """读取抓取源（默认全部启用源）；requested 指定时只抓这些源。"""
        names = requested if requested else (self.conf.fetchers or [])
        valid = []
        for name in names:
            try:
                self.source_handler.resolve_fetcher(name)
            except SourceError as exc:
                self.log.error("ProxyFetch - %s: %s" % (name, exc.message))
                continue
            valid.append(name)
        return valid

    def run(self, trigger="schedule", limit=None, sources=None):
        """
        抓取已启用源并逐条 yield 通过格式校验的 Proxy。
        :param trigger: schedule | manual | api
        :param limit: 单源最多抓取条数（联调/测试用），None 不限
        :param sources: 只抓指定源名列表（按源立即抓取）；None=全部启用源
        """
        started_at = _now()
        started_epoch = time.time()
        pool_before = self._pool_size()
        proxy_sources = {}
        proxy_meta = {}
        proxy_total = Counter()
        source_list = self._resolve_sources(sources)

        # 上游代理不可用时跳过需要代理的源（国外源直连不通），避免整轮抓取无意义失败
        upstream_skipped = []
        upstream = check_upstream()
        if upstream.get("enabled") and not upstream.get("ok"):
            kept = []
            for name in source_list:
                record = self.source_handler.get_source(name) or {}
                if record.get("use_proxy", True):
                    upstream_skipped.append(name)
                else:
                    kept.append(name)
            if upstream_skipped:
                self.log.warning("ProxyFetch : 上游代理不可用（%s），跳过 %s 个需要代理的源: %s",
                                 upstream.get("error") or "连接失败", len(upstream_skipped),
                                 ", ".join(upstream_skipped))
            source_list = kept

        self.log.info("ProxyFetch : start, %s sources enabled%s", len(source_list),
                      " (requested: %s)" % ", ".join(sources) if sources else "")
        threads = []
        per_source_timeout = int(self.conf.fetchSourceTimeout or 180)
        for name in source_list:
            try:
                thread = _ThreadFetcher(name, proxy_sources, proxy_total,
                                        limit=limit, timeout=per_source_timeout, log=self.log,
                                        proxy_meta=proxy_meta)
            except Exception as exc:  # pragma: no cover - 构造异常兜底
                self.log.error("ProxyFetch - %s: 初始化失败 %s" % (name, exc))
                continue
            threads.append(thread)
            thread.start()

        for thread in threads:
            # 多等 15 秒给内部的 requests 超时留余量；超时线程为守护线程，不会阻塞退出
            thread.join(timeout=per_source_timeout + 15)
            if thread.is_alive():
                self.log.warning("ProxyFetch - %s: 线程未在超时时间内退出，跳过等待", thread.fetch_source)

        fetched_total = int(proxy_total.get('total', 0))
        self.log.info("ProxyFetch : fetched %s proxies (raw)", fetched_total)

        # 兼容旧的统计接口（/count 中的总抓取数）
        # 按源抓取（sources 指定）或上游不可用导致部分源跳过时，不能用部分结果覆盖全局「累计抓取」计数
        if sources or upstream_skipped:
            self.log.info("ProxyFetch : partial fetch (%s), 保留全局累计抓取计数",
                          ", ".join(str(item) for item in (sources or upstream_skipped)))
        else:
            try:
                self._pool_size(save_counter=proxy_total)
            except Exception as exc:
                self.log.error("ProxyFetch : 保存抓取总数失败 %s" % exc)

        saved = 0
        save_error = ""
        try:
            fetched_at = _now()
            for proxy, sources_list in proxy_sources.items():
                if not DoValidator.preValidator(proxy):
                    continue
                saved += 1
                meta = proxy_meta.get(proxy) or {}
                yield Proxy(proxy, source="/".join(sources_list),
                            anonymous=meta.get("anonymous", -1),
                            region=meta.get("region", ""),
                            anonymous_time=fetched_at if "anonymous" in meta else "",
                            region_time=fetched_at if meta.get("region") else "")
        except Exception as exc:  # 消费端异常（如 Redis 写入失败）
            save_error = str(exc)
            self.log.error("ProxyFetch : 输出代理时异常 %s" % exc)
        finally:
            self._record_run(started_at, started_epoch, fetched_total, saved,
                             dict(proxy_total), trigger, save_error, pool_before)
            self.log.info("ProxyFetch : all complete! raw=%s valid=%s", fetched_total, saved)

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _pool_size(self, save_counter=None):
        try:
            db = ProxyHandler().db
            if save_counter is not None:
                db.putTotalProxyCount(dict(save_counter))
                return 0
            return int(db.getCount().get("total", 0))
        except Exception as exc:
            self.log.warning("ProxyFetch : 读取代理池数量失败 %s" % exc)
            return 0

    def _record_run(self, started_at, started_epoch, fetched, saved, per_source,
                    trigger, error, pool_before):
        try:
            from helper.stats import Stats
            finished_epoch = time.time()
            Stats().record_fetch_run({
                "started_at": started_at,
                "finished_at": _now(),
                "epoch": finished_epoch,
                "duration_ms": int((finished_epoch - started_epoch) * 1000),
                "fetched": int(fetched),
                "saved": int(saved),
                "sources": {name: int(count) for name, count in per_source.items() if name != "total"},
                "trigger": trigger,
                "error": error or None,
                "pool_before": int(pool_before),
            })
        except Exception as exc:
            self.log.warning("ProxyFetch : 记录抓取统计失败 %s" % exc)
