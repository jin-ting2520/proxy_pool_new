# -*- coding: utf-8 -*-
"""Proxy 数据模型测试（helper/proxy.py，v3.1）

覆盖：
  - anonymous 默认 -1 与历史字符串归一化（"非HTTP代理" → -1）
  - 新增 anonymous_time / region_time 字段（to_dict / createFromJson / setter）
  - source 多来源拆分去重、setter、add_source
  - to_dict / to_json 结构与 roundtrip
"""

import json
import unittest

import pp_test_support as support

support.configure_env()

from helper.proxy import Proxy  # noqa: E402


class AnonymousNormalizeTest(unittest.TestCase):
    def test_default_anonymous_is_unknown(self):
        self.assertEqual(Proxy("1.2.3.4:80").anonymous, -1)
        # 历史“非HTTP代理”/None/越界值经 createFromJson 入库路径归一为 -1
        for value in ("非HTTP代理", None, 3, -2):
            with self.subTest(value=value):
                proxy = Proxy.createFromJson({"proxy": "1.2.3.4:80", "anonymous": value})
                self.assertEqual(proxy.anonymous, -1)

    def test_known_levels_preserved(self):
        for value in (0, 1, 2):
            self.assertEqual(Proxy("1.2.3.4:80", anonymous=value).anonymous, value)

    def test_string_levels_normalized_to_int(self):
        # Redis 存储/读取路径（createFromJson）与 setter 会把字符串级别归一为 int
        for text, expected in (("0", 0), ("1", 1), ("2", 2), ("高匿", -1)):
            with self.subTest(text=text):
                proxy = Proxy.createFromJson({"proxy": "1.2.3.4:80", "anonymous": text})
                self.assertEqual(proxy.anonymous, expected)

    def test_anonymous_setter_normalizes(self):
        proxy = Proxy("1.2.3.4:80")
        proxy.anonymous = "2"
        self.assertEqual(proxy.anonymous, 2)
        proxy.anonymous = "非HTTP代理"
        self.assertEqual(proxy.anonymous, -1)
        proxy.anonymous = 1
        self.assertEqual(proxy.anonymous, 1)


class NewFieldsTest(unittest.TestCase):
    def test_default_new_fields_empty(self):
        proxy = Proxy("1.2.3.4:80")
        self.assertEqual(proxy.anonymous_time, "")
        self.assertEqual(proxy.region_time, "")

    def test_new_fields_setters(self):
        proxy = Proxy("1.2.3.4:80")
        proxy.anonymous_time = "2026-11-27 17:00:00"
        proxy.region_time = "2026-11-27 18:00:00"
        self.assertEqual(proxy.anonymous_time, "2026-11-27 17:00:00")
        self.assertEqual(proxy.region_time, "2026-11-27 18:00:00")

    def test_to_dict_contains_new_fields(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], anonymous=2,
                      region="浙江省", source="srcA", check_count=3,
                      fail_count=1, last_status=True,
                      last_time="2026-11-27 17:00:00",
                      anonymous_time="2026-11-27 16:00:00",
                      region_time="2026-11-27 15:00:00")
        data = proxy.to_dict
        for field in ("proxy", "proxy_type", "fail_count", "region", "region_time",
                      "anonymous", "anonymous_time", "source", "check_count",
                      "last_status", "last_time"):
            self.assertIn(field, data)
        self.assertEqual(data["anonymous"], 2)
        self.assertEqual(data["anonymous_time"], "2026-11-27 16:00:00")
        self.assertEqual(data["region_time"], "2026-11-27 15:00:00")
        self.assertNotIn("https", data)

    def test_to_json_roundtrip(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http", "httptohttps"], anonymous=1,
                      region="香港", source="srcA/srcB", check_count=2,
                      last_status=True, anonymous_time="2026-11-27 10:00:00",
                      region_time="2026-11-27 11:00:00")
        data = json.loads(proxy.to_json)
        restored = Proxy.createFromJson(proxy.to_json)
        self.assertEqual(restored.to_dict, data)
        self.assertEqual(restored.anonymous_time, "2026-11-27 10:00:00")
        self.assertEqual(restored.region_time, "2026-11-27 11:00:00")
        self.assertEqual(restored.proxy_type, ["http", "httptohttps"])
        self.assertEqual(restored.source, "srcA/srcB")

    def test_create_from_json_legacy_record(self):
        # v3.0 历史数据：anonymous="非HTTP代理"、无新字段
        legacy = json.dumps({"proxy": "1.2.3.4:80", "proxy_type": ["http"],
                             "region": "", "anonymous": "非HTTP代理",
                             "source": "srcA", "last_status": ""})
        proxy = Proxy.createFromJson(legacy)
        self.assertEqual(proxy.anonymous, -1)
        self.assertEqual(proxy.anonymous_time, "")
        self.assertEqual(proxy.region_time, "")

    def test_create_from_dict(self):
        proxy = Proxy.createFromJson({"proxy": "1.2.3.4:80", "anonymous": "2"})
        self.assertEqual(proxy.anonymous, 2)
        self.assertEqual(proxy.proxy, "1.2.3.4:80")

    def test_create_from_json_invalid_type(self):
        with self.assertRaises(TypeError):
            Proxy.createFromJson(123)


class SourceAndReprTest(unittest.TestCase):
    def test_source_string_split_and_dedup(self):
        proxy = Proxy("1.2.3.4:80", source="a/b/a//c")
        self.assertEqual(proxy.source, "a/b/c")
        self.assertEqual(proxy.to_dict["source"], "a/b/c")

    def test_source_list_and_add(self):
        proxy = Proxy("1.2.3.4:80", source=["a", "b"])
        proxy.add_source("b/c")
        self.assertEqual(proxy.source, "a/b/c")
        proxy.source = ["x", "y"]
        self.assertEqual(proxy.source, "x/y")
        proxy.add_source(None)
        self.assertEqual(proxy.source, "x/y")

    def test_repr(self):
        proxy = Proxy("1.2.3.4:80", proxy_type=["http"], source="srcA",
                      last_status=True, fail_count=1)
        text = repr(proxy)
        self.assertIn("1.2.3.4:80", text)
        self.assertIn("http", text)
        self.assertIn("srcA", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
