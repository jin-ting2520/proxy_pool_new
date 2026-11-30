# -*- coding: utf-8 -*-
"""国家/地区归一化（代理网关国家多选筛选用）。

代理池 region 文本来源多样（中英文、国家码 + 城市、ip-api/ip2region 等），
这里把常见写法归一化为 ISO alpha-2 国家码 + 中文名；无法从文本判断时回退到
ip2region 离线库按 IP 查询。仅服务于管理后台展示/筛选，不影响代理校验和入池。
"""

import re

from helper.ip2region import lookup_country

# 常见国家/地区别名（小写匹配）→ ISO2
COUNTRY_ALIASES = [
    ("united states", "US"), ("usa", "US"), ("u.s.a", "US"), ("america", "US"), ("美国", "US"),
    ("china", "CN"), ("中国", "CN"), ("中华人民共和国", "CN"),
    ("hong kong", "HK"), ("香港", "HK"),
    ("taiwan", "TW"), ("台湾", "TW"),
    ("macau", "MO"), ("macao", "MO"), ("澳门", "MO"),
    ("japan", "JP"), ("日本", "JP"),
    ("germany", "DE"), ("deutschland", "DE"), ("德国", "DE"),
    ("vietnam", "VN"), ("viet nam", "VN"), ("越南", "VN"),
    ("pakistan", "PK"), ("巴基斯坦", "PK"),
    ("brazil", "BR"), ("巴西", "BR"),
    ("singapore", "SG"), ("新加坡", "SG"),
    ("united kingdom", "GB"), ("england", "GB"), ("英国", "GB"),
    ("france", "FR"), ("法国", "FR"),
    ("russia", "RU"), ("russian federation", "RU"), ("俄罗斯", "RU"),
    ("india", "IN"), ("印度", "IN"),
    ("indonesia", "ID"), ("印度尼西亚", "ID"), ("印尼", "ID"),
    ("thailand", "TH"), ("泰国", "TH"),
    ("turkey", "TR"), ("türkiye", "TR"), ("土耳其", "TR"),
    ("netherlands", "NL"), ("荷兰", "NL"),
    ("canada", "CA"), ("加拿大", "CA"),
    ("australia", "AU"), ("澳大利亚", "AU"),
    ("south korea", "KR"), ("korea", "KR"), ("韩国", "KR"),
    ("poland", "PL"), ("波兰", "PL"),
    ("ukraine", "UA"), ("乌克兰", "UA"),
    ("iran", "IR"), ("伊朗", "IR"),
    ("egypt", "EG"), ("埃及", "EG"),
    ("south africa", "ZA"), ("南非", "ZA"),
    ("argentina", "AR"), ("阿根廷", "AR"),
    ("chile", "CL"), ("智利", "CL"),
    ("colombia", "CO"), ("哥伦比亚", "CO"),
    ("mexico", "MX"), ("墨西哥", "MX"),
    ("spain", "ES"), ("西班牙", "ES"),
    ("italy", "IT"), ("意大利", "IT"),
    ("sweden", "SE"), ("瑞典", "SE"),
    ("switzerland", "CH"), ("瑞士", "CH"),
    ("austria", "AT"), ("奥地利", "AT"),
    ("belgium", "BE"), ("比利时", "BE"),
    ("czech", "CZ"), ("捷克", "CZ"),
    ("romania", "RO"), ("罗马尼亚", "RO"),
    ("bulgaria", "BG"), ("保加利亚", "BG"),
    ("hungary", "HU"), ("匈牙利", "HU"),
    ("greece", "GR"), ("希腊", "GR"),
    ("portugal", "PT"), ("葡萄牙", "PT"),
    ("ireland", "IE"), ("爱尔兰", "IE"),
    ("finland", "FI"), ("芬兰", "FI"),
    ("denmark", "DK"), ("丹麦", "DK"),
    ("norway", "NO"), ("挪威", "NO"),
    ("new zealand", "NZ"), ("新西兰", "NZ"),
    ("malaysia", "MY"), ("马来西亚", "MY"),
    ("philippines", "PH"), ("菲律宾", "PH"),
    ("bangladesh", "BD"), ("孟加拉国", "BD"),
    ("sri lanka", "LK"), ("斯里兰卡", "LK"),
    ("nepal", "NP"), ("尼泊尔", "NP"),
    ("kazakhstan", "KZ"), ("哈萨克斯坦", "KZ"),
    ("saudi arabia", "SA"), ("沙特阿拉伯", "SA"),
    ("united arab emirates", "AE"), ("阿联酋", "AE"),
    ("israel", "IL"), ("以色列", "IL"),
]

CODE_NAMES = {
    "US": "美国", "CN": "中国", "HK": "中国香港", "TW": "中国台湾", "MO": "中国澳门",
    "JP": "日本", "DE": "德国", "VN": "越南", "PK": "巴基斯坦", "BR": "巴西",
    "SG": "新加坡", "GB": "英国", "FR": "法国", "RU": "俄罗斯", "IN": "印度",
    "ID": "印度尼西亚", "TH": "泰国", "TR": "土耳其", "NL": "荷兰", "CA": "加拿大",
    "AU": "澳大利亚", "KR": "韩国", "PL": "波兰", "UA": "乌克兰", "IR": "伊朗",
    "EG": "埃及", "ZA": "南非", "AR": "阿根廷", "CL": "智利", "CO": "哥伦比亚",
    "MX": "墨西哥", "ES": "西班牙", "IT": "意大利", "SE": "瑞典", "CH": "瑞士",
    "AT": "奥地利", "BE": "比利时", "CZ": "捷克", "RO": "罗马尼亚", "BG": "保加利亚",
    "HU": "匈牙利", "GR": "希腊", "PT": "葡萄牙", "IE": "爱尔兰", "FI": "芬兰",
    "DK": "丹麦", "NO": "挪威", "NZ": "新西兰", "MY": "马来西亚", "PH": "菲律宾",
    "BD": "孟加拉国", "LK": "斯里兰卡", "NP": "尼泊尔", "KZ": "哈萨克斯坦",
    "SA": "沙特阿拉伯", "AE": "阿联酋", "IL": "以色列",
}

_CODE_NAME_ALIASES = dict(COUNTRY_ALIASES)


def _normalize_code(code):
    code = str(code or "").strip().upper()
    return code if re.fullmatch(r"[A-Z]{2}", code) else ""


def _match_from_text(text):
    text = str(text or "").strip()
    if not text:
        return ""
    # "US Santa Clara" / "JP Tokyo" / "DE Frankfurt ..." 这类以国家码开头的写法
    match = re.match(r"^([A-Za-z]{2})\b", text)
    if match:
        return _normalize_code(match.group(1))
    lower = text.lower()
    for alias, code in COUNTRY_ALIASES:
        if alias in lower:
            return code
    return ""


def resolve_country(region="", ip=""):
    """返回 {"code": "US", "name": "美国"}；无法判断时 code/name 为空。"""
    code = _match_from_text(region)
    name = CODE_NAMES.get(code, "") if code else ""
    if not code and ip:
        looked = lookup_country(ip)
        if looked:
            code = _normalize_code(looked.get("code"))
            looked_name = str(looked.get("name") or "").strip()
            name = CODE_NAMES.get(code) or looked_name if code else looked_name
    if not code and not name:
        return {}
    return {"code": code, "name": name or code}


def country_name(code, fallback=""):
    return CODE_NAMES.get(_normalize_code(code), "") or fallback
