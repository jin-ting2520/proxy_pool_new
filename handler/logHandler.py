# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     LogHandler.py
   Description :  日志操作模块
   Author :       jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2017/03/06: log handler
                   2017/09/21: 屏幕输出/文件输出 可选(默认屏幕和文件均输出)
                   2020/07/13: Windows下TimedRotatingFileHandler线程不安全, 不再使用
                   2026/11/27: 支持 LOG_LEVEL 配置，日志目录统一
-------------------------------------------------
"""
__author__ = 'jingting'

import logging
import os
import platform

from logging.handlers import TimedRotatingFileHandler

from handler.configHandler import ConfigHandler

# 日志级别
CRITICAL = 50
FATAL = CRITICAL
ERROR = 40
WARNING = 30
WARN = WARNING
INFO = 20
DEBUG = 10
NOTSET = 0

LEVELS = {
    "CRITICAL": CRITICAL, "FATAL": FATAL, "ERROR": ERROR, "WARNING": WARNING,
    "WARN": WARN, "INFO": INFO, "DEBUG": DEBUG, "NOTSET": NOTSET,
}

CURRENT_PATH = os.path.dirname(os.path.abspath(__file__))
ROOT_PATH = os.path.join(CURRENT_PATH, os.pardir)
LOG_PATH = os.path.join(ROOT_PATH, 'log')

if not os.path.exists(LOG_PATH):
    try:
        os.mkdir(LOG_PATH)
    except FileExistsError:
        pass

conf = ConfigHandler()


def _default_level():
    """读取 LOG_LEVEL 配置，非法值回退 DEBUG。"""
    try:
        return LEVELS.get(str(conf.logLevel or "DEBUG").upper(), DEBUG)
    except Exception:
        return DEBUG


class LogHandler(logging.Logger):
    """
    LogHandler
    """

    def __init__(self, name, level=None, stream=True, file=None):
        self.name = name
        self.level = level if level is not None else _default_level()
        logging.Logger.__init__(self, self.name, level=self.level)
        if stream:
            self.__setStreamHandler__()
        if file is None:
            file = bool(conf.inputLogFile)
        if file:
            if platform.system() != "Windows":
                self.__setFileHandler__()

    def __setFileHandler__(self, level=None):
        """
        set file handler
        :param level:
        :return:
        """
        file_name = os.path.join(LOG_PATH, '{name}.log'.format(name=self.name))
        # 设置日志回滚, 保存在log目录, 一天保存一个文件, 保留 LOG_FILE_SAVE_DATE 天
        file_handler = TimedRotatingFileHandler(
            filename=file_name, when='D', interval=1,
            backupCount=int(conf.logFileSaveDate or 1), encoding='utf-8')
        file_handler.suffix = '%Y%m%d.log'
        if not level:
            file_handler.setLevel(self.level)
        else:
            file_handler.setLevel(level)
        formatter = logging.Formatter('%(asctime)s %(filename)s[line:%(lineno)d] %(levelname)s %(message)s')

        file_handler.setFormatter(formatter)
        self.file_handler = file_handler
        self.addHandler(file_handler)

    def __setStreamHandler__(self, level=None):
        """
        set stream handler
        :param level:
        :return:
        """
        stream_handler = logging.StreamHandler()
        formatter = logging.Formatter('%(asctime)s %(filename)s[line:%(lineno)d] %(levelname)s %(message)s')
        stream_handler.setFormatter(formatter)
        if not level:
            stream_handler.setLevel(self.level)
        else:
            stream_handler.setLevel(level)
        self.addHandler(stream_handler)


if __name__ == '__main__':
    log = LogHandler('test')
    log.info('this is a test msg')
