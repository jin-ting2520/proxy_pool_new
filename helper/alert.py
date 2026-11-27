# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     alert
   Author :        jingting
   date：          2026/11/27
   Description :   Webhook 告警（代理池过小 / 抓取源连续失败）

   通过 ALERT_WEBHOOK_URL 以 POST JSON 推送，兼容企业微信、钉钉、飞书群机器人
   与自建接收端；带冷却时间，避免同一问题重复刷屏。
-------------------------------------------------
   Change Activity:
                   2026/11/27: 新增
-------------------------------------------------
"""

import json
import logging
import time
from datetime import datetime

import requests

from db.kvStore import get_store
from handler.configHandler import ConfigHandler

logger = logging.getLogger(__name__)

COOLDOWN_KEY = "proxy_pool:alert:cooldown"


def send_alert(title, content, key=None, cooldown=3600, level="warning"):
    """
    发送告警（失败不影响主流程）。
    :param key: 告警去重标识，同一 key 在 cooldown 秒内只发一次
    :return: bool 是否真正发出
    """
    try:
        conf = ConfigHandler()
        if not bool(conf.alertEnabled):
            return False
        webhook = str(conf.alertWebhookUrl or "").strip()
        if not webhook:
            return False
        store = get_store()
        if key:
            try:
                last = store.hget(COOLDOWN_KEY, key)
                if last and time.time() - float(last) < cooldown:
                    return False
            except Exception:
                pass
        message = "【ProxyPool 告警】%s\n%s\n时间: %s" % (
            title, content, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        payload = {
            "msgtype": "text",
            "text": {"content": message},
            "title": title,
            "content": content,
            "level": level,
            "source": "proxy_pool",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        response = requests.post(webhook, json=payload, timeout=(5, 10))
        ok = 200 <= response.status_code < 300
        if not ok:
            logger.warning("告警发送失败 HTTP %s: %s", response.status_code, response.text[:200])
        if ok and key:
            try:
                store.hset(COOLDOWN_KEY, key, str(time.time()))
            except Exception:
                pass
        if ok:
            logger.info("已发送告警: %s", title)
        return ok
    except Exception as exc:  # noqa: BLE001 - 告警失败不能影响主流程
        logger.warning("告警发送异常: %s", exc)
        return False


def alert_pool_too_small(total, threshold, cooldown=1800):
    if not threshold or total >= threshold:
        return False
    return send_alert(
        "代理池数量不足",
        "当前可用代理 %s 条，低于阈值 %s 条，请检查抓取源与校验任务。" % (total, threshold),
        key="pool_min",
        cooldown=cooldown,
        level="error",
    )


def alert_source_failing(name, fails, threshold=3, cooldown=3600):
    if not threshold or fails < threshold:
        return False
    return send_alert(
        "抓取源连续失败",
        "抓取源 %s 已连续失败 %s 次，请检查网络或配置。" % (name, fails),
        key="source_fail:%s" % name,
        cooldown=cooldown,
        level="warning",
    )
