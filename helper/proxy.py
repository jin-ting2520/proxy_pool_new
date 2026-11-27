# -*- coding: utf-8 -*-
"""
-------------------------------------------------
   File Name：     Proxy
   Description :   代理对象类型封装
   Author :        jingting
   date：          2026/11/27
-------------------------------------------------
   Change Activity:
                   2019/7/11: 代理对象类型封装
-------------------------------------------------
"""
__author__ = 'jingting'

import json


class Proxy(object):

    def __init__(self, proxy, proxy_type="", fail_count=0, region="", anonymous=-1,
                 source="", check_count=0, last_status="", last_time="",
                 anonymous_time="", region_time=""):
        self._proxy = proxy
        self._proxy_type = proxy_type
        self._fail_count = fail_count
        self._region = region
        self._anonymous = self._normalize_anonymous(anonymous)
        self._source = self._split_source(source)
        self._check_count = check_count
        self._last_status = last_status
        self._last_time = last_time
        self._anonymous_time = anonymous_time
        self._region_time = region_time

    @staticmethod
    def _normalize_anonymous(value):
        """统一匿名级别：0/1/2 保留，历史"非HTTP代理"等字符串一律视为未知(-1)。"""
        if value in (0, 1, 2, "0", "1", "2"):
            try:
                return int(value)
            except (TypeError, ValueError):
                return -1
        return -1

    @staticmethod
    def _split_source(source):
        """ 拆分来源字符串：支持 'a/b' 字符串或列表，过滤空串并去重 """
        if not source:
            return []
        if isinstance(source, (list, tuple, set)):
            parts = [str(item).strip() for item in source if item]
        else:
            parts = [item.strip() for item in str(source).split('/')]
        result = []
        for part in parts:
            if part and part not in result:
                result.append(part)
        return result

    @classmethod
    def createFromJson(cls, proxy_json):
        if isinstance(proxy_json, (bytes, str)):
            _dict = json.loads(proxy_json)
        elif isinstance(proxy_json, dict):
            _dict = proxy_json
        else:
            raise TypeError(f"Unsupported type for createFromJson: {type(proxy_json)}")
        return cls(proxy=_dict.get("proxy", ""),
                   proxy_type=_dict.get("proxy_type", ""),
                   fail_count=_dict.get("fail_count", 0),
                   region=_dict.get("region", ""),
                   anonymous=cls._normalize_anonymous(_dict.get("anonymous", -1)),
                   source=_dict.get("source", ""),
                   check_count=_dict.get("check_count", 0),
                   last_status=_dict.get("last_status", ""),
                   last_time=_dict.get("last_time", ""),
                   anonymous_time=_dict.get("anonymous_time", ""),
                   region_time=_dict.get("region_time", ""),
                   # https=_dict.get("https", False)
                   )

    @property
    def proxy(self):
        """ 代理 ip:port """
        return self._proxy

    @property
    def proxy_type(self):
        """ 代理 ip:port """
        return self._proxy_type

    @property
    def fail_count(self):
        """ 检测失败次数 """
        return self._fail_count

    @property
    def region(self):
        """ 地理位置(国家/城市) """
        return self._region

    @property
    def anonymous(self):
        """ 匿名 """
        return self._anonymous

    @property
    def source(self):
        """ 代理来源 """
        return '/'.join(self._source)

    @property
    def check_count(self):
        """ 代理检测次数 """
        return self._check_count

    @property
    def last_status(self):
        """ 最后一次检测结果  True -> 可用; False -> 不可用"""
        return self._last_status

    @property
    def last_time(self):
        """ 最后一次检测时间 """
        return self._last_time

    @property
    def anonymous_time(self):
        """ 最后一次匿名级别检测时间（用于复检策略） """
        return self._anonymous_time

    @property
    def region_time(self):
        """ 最后一次地区查询时间（用于回填优先级） """
        return self._region_time

    # @property
    # def https(self):
    #     """ 是否支持https """
    #     return self._https

    @property
    def to_dict(self):
        """ 属性字典 """
        return {"proxy": self.proxy,
                "proxy_type": self.proxy_type,
                # "https": self.https,
                "fail_count": self.fail_count,
                "region": self.region,
                "region_time": self.region_time,
                "anonymous": self.anonymous,
                "anonymous_time": self.anonymous_time,
                "source": self.source,
                "check_count": self.check_count,
                "last_status": self.last_status,
                "last_time": self.last_time}

    @property
    def to_json(self):
        """ 属性json格式 """
        return json.dumps(self.to_dict, ensure_ascii=False)

    def __repr__(self):
        """ 便于日志输出 """
        return "<Proxy {proxy} type={proxy_type} region={region} anonymous={anonymous} " \
               "source={source} status={last_status} fail={fail_count}>".format(
                   proxy=self._proxy,
                   proxy_type=self._proxy_type,
                   region=self._region,
                   anonymous=self._anonymous,
                   source='/'.join(self._source),
                   last_status=self._last_status,
                   fail_count=self._fail_count)

    @proxy_type.setter
    def proxy_type(self, value):
        self._proxy_type = value

    @fail_count.setter
    def fail_count(self, value):
        self._fail_count = value

    @check_count.setter
    def check_count(self, value):
        self._check_count = value

    @last_status.setter
    def last_status(self, value):
        self._last_status = value

    @last_time.setter
    def last_time(self, value):
        self._last_time = value

    # @https.setter
    # def https(self, value):
    #     self._https = value

    @region.setter
    def region(self, value):
        self._region = value

    @anonymous_time.setter
    def anonymous_time(self, value):
        self._anonymous_time = value

    @region_time.setter
    def region_time(self, value):
        self._region_time = value

    @anonymous.setter
    def anonymous(self, value):
        self._anonymous = self._normalize_anonymous(value)

    @source.setter
    def source(self, value):
        """ 兼容直接赋值 source（字符串或列表） """
        self._source = self._split_source(value)

    def add_source(self, source_str):
        """ 新增来源，自动去重（多个抓取源抓到同一代理时调用） """
        for part in self._split_source(source_str):
            if part not in self._source:
                self._source.append(part)
