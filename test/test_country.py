# -*- coding: utf-8 -*-
"""国家归一化测试（代理网关国家多选筛选）。"""

import unittest

import pp_test_support as support

support.configure_env()

from helper.country import resolve_country


class CountryResolveTest(unittest.TestCase):
    def test_english_country_codes_and_names(self):
        cases = {
            "US Santa Clara": "US",
            "JP Tokyo": "JP",
            "DE Frankfurt am Main": "DE",
            "Germany Falkenstein": "DE",
            "Vietnam Hanoi": "VN",
            "SG Singapore": "SG",
            "United States North Bergen": "US",
            "Pakistan Sindh": "PK",
        }
        for region, expected in cases.items():
            self.assertEqual(resolve_country(region)["code"], expected, region)

    def test_chinese_regions(self):
        cases = {
            "德国 黑森州 法兰克福": "DE",
            "越南 Hanoi 河内市": "VN",
            "美国 新泽西州 克利夫顿": "US",
            "巴基斯坦 信德省 Tando Adam": "PK",
            "俄罗斯联邦 Moscow 莫斯科": "RU",
            "印度 马哈拉施特拉邦 孟买": "IN",
            "香港 Kowloon 香港": "HK",
        }
        for region, expected in cases.items():
            self.assertEqual(resolve_country(region)["code"], expected, region)

    def test_fallback_to_ip_lookup(self):
        self.assertEqual(resolve_country("", "161.35.70.249")["code"], "US")
        self.assertEqual(resolve_country("", "139.162.78.109")["code"], "JP")

    def test_unknown_region(self):
        self.assertEqual(resolve_country("", ""), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
