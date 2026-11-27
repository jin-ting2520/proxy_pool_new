# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     proxy_pool
   Description :   proxy pool 启动入口 / 运维 CLI
   Author :        jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2020/6/19:
                   2026/11/27: v3.0.0 新增 fetch/check/source-check/config/sources 命令
-------------------------------------------------
"""
__author__ = 'jingting'

import click

from helper.launcher import (
    showConfig,
    showSources,
    startAnonymityBackfill,
    startCheck,
    startFetch,
    startRegionBackfill,
    startScheduler,
    startServer,
    startSourceCheck,
)
from setting import BANNER, VERSION

CONTEXT_SETTINGS = dict(help_option_names=['-h', '--help'])


@click.group(context_settings=CONTEXT_SETTINGS)
@click.version_option(version=VERSION)
def cli():
    """ProxyPool cli工具"""


@cli.command(name="schedule")
def schedule():
    """ 启动调度程序（抓取/检测/源检测/统计） """
    click.echo(BANNER)
    startScheduler()


@cli.command(name="server")
def server():
    """ 启动 API 服务（含管理后台 /admin） """
    click.echo(BANNER)
    startServer()


@cli.command(name="fetch")
@click.option("--limit", default=None, type=int, help="单源最多抓取条数（调试用）")
def fetch(limit):
    """ 立即执行一次代理抓取（调试用，建议先停止 schedule 进程） """
    click.echo(BANNER)
    startFetch(limit=limit)


@cli.command(name="check")
def check():
    """ 立即执行一次代理存活检测（调试用） """
    click.echo(BANNER)
    startCheck()


@cli.command(name="source-check")
@click.option("--name", multiple=True, help="只检测指定抓取源，可重复传入")
def source_check(name):
    """ 立即检测抓取源可用性 """
    click.echo(BANNER)
    result = startSourceCheck(names=list(name) or None)
    if result:
        click.echo("检测完成: total=%s ok=%s degraded=%s fail=%s" % (
            result.get("total"), result.get("ok"), result.get("degraded"), result.get("fail")))


@cli.command(name="region-backfill")
@click.option("--limit", default=None, type=int, help="本轮最多处理的代理数量")
def region_backfill(limit):
    """ 立即执行一次代理地区回填 """
    click.echo(BANNER)
    result = startRegionBackfill(limit)
    if result:
        click.echo("地区回填: checked=%s resolved=%s failed=%s" % (
            result.get("checked"), result.get("resolved"), result.get("failed")))


@cli.command(name="anonymity-backfill")
@click.option("--limit", default=None, type=int, help="本轮最多处理的代理数量")
def anonymity_backfill(limit):
    """ 立即执行一次匿名级别回填 """
    click.echo(BANNER)
    result = startAnonymityBackfill(limit)
    if result:
        click.echo("匿名回填: checked=%s resolved=%s failed=%s" % (
            result.get("checked"), result.get("resolved"), result.get("failed")))


@cli.command(name="config")
def config():
    """ 查看当前生效配置 """
    showConfig()


@cli.command(name="sources")
def sources():
    """ 查看抓取源列表与可用性 """
    showSources()


if __name__ == '__main__':
    cli()
