#!/usr/bin/env python3
"""Build an auditable review-level semantic analysis for Dianping comments.

The final workbook is authored separately with artifact-tool. This script only
reads source workbooks and writes a compact JSON intermediate.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

from openpyxl import load_workbook
try:
    from .platform_filter import read_source
except ImportError:
    from platform_filter import read_source


BRAND_ALIASES = {
    "示例甲店": "示例甲店",
    "乙店": "乙店",
    "乙店连锁": "乙店",
    "乙店分部": "乙店",
    "丙店铺": "丙店铺",
    "丙店铺系列": "丙店铺",
    "丙店铺示例": "丙店铺",
}

POSITIVE = [
    "非常好吃", "特别好吃", "很好吃", "好吃", "好喝", "美味", "味道不错", "不错",
    "很香", "香气扑鼻", "香", "新鲜", "满意", "很好", "推荐", "喜欢", "惊喜",
    "热情", "热心", "友好", "耐心", "贴心", "周到", "主动", "专业", "清楚", "听得清",
    "响应及时", "积极回应", "及时", "迅速", "很快", "快速", "效率高", "有回应", "回复快",
    "干净", "整洁", "舒服", "宽敞", "安静", "通风", "凉快", "没有油烟",
    "划算", "值得", "性价比高", "实惠", "丰富", "充足", "方便", "稳定",
    "热乎", "酥脆", "脆", "鲜嫩", "嫩", "多汁", "管饱", "会再来", "回购",
    "细腻", "拉满", "解腻", "清爽", "中和", "平衡了油腻感", "平衡油腻感", "中和油腻", "缓解油腻",
    "不腻", "不油", "不用排队",
    "不用等位", "没排队", "排队短", "态度好", "服务好", "帮忙", "照顾", "可以的",
]

NEGATIVE = [
    "非常不好吃", "特别不好吃", "不好吃", "难吃", "味道差", "没味道", "寡淡", "偏淡", "太淡",
    "太咸", "过咸", "偏咸", "咸味重", "太甜", "过甜", "太油", "油腻", "腻口",
    "太腻", "吃腻", "腻了", "太贵", "价格高", "价格贵", "偏高", "不便宜", "不实惠", "性价比低",
    "不值", "排队久", "排队时间长", "排长队", "等位久", "等了很久", "等很久",
    "等半天", "拥挤", "太挤", "很挤", "狭窄", "嘈杂", "太吵", "很吵",
    "不干净", "脏兮兮", "脏", "垃圾", "油烟大", "油烟重", "闷热", "太热", "很热",
    "态度差", "态度不好", "不耐烦", "敷衍", "冷漠", "爱答不理", "没人理",
    "不理人", "不回复", "没回复", "没有回应", "听不清", "讲不清", "语速太快",
    "没有服务员填满", "没有服务员补上", "没人来加", "没人来续",
    "太慢", "很慢", "上餐慢", "出餐慢", "打包慢", "效率低", "拖延", "漏上", "没上",
    "忘了", "搞错", "拿错", "不主动", "不会主动", "不上心", "没服务", "没有服务", "烤焦", "焦了", "冷掉", "冷了",
    "太冷", "不热", "太生", "生的", "没熟", "不熟", "未熟", "太老", "柴",
    "太少", "量少", "太小", "分量小", "缩水", "越来越小", "失望", "不推荐",
    "没有下次", "不会再来", "拉肚子", "腹泻", "腹痛", "异味", "太干", "发干",
    "干巴巴", "硬噎", "太硬", "软烂", "松散", "选择少", "单调", "糟糕", "很差",
]

WEAK_NEGATION = re.compile(
    r"(?:不算|不是很|并不算|算不上|没那么|没有那么)(?:特别|太|很|那么|这么|有点)?[的\s]*$"
)
STRONG_NEGATION = re.compile(
    r"(?:(?:不|没|未|不会|不太|不怎么|没有|并没有|并不|不是|并非)\s*|(?:不是|并非)[^，。！？!?；;]{0,10}(?:那种|这种))$"
)
SCOPE_NEGATION = re.compile(
    r"(?:完全)?(?:并没有|没有|并不|不会|不是|并非|未|没|不)"
    r"(?:(?:会|能|够|觉得|感觉|认为|显得|算是|太|很|怎么|特别|那么|这么|的)\s*)*$"
)
CONTRAST = re.compile(r"但是|不过|可是|然而|只是|反而|却|(?<!非)但")
HARD_BOUNDARY = re.compile(r"[\r\n。！？!?；;]+")

GUARDED_PATTERNS = {
    "饭": r"米饭|白饭|饭粒|拌饭|续饭|一碗饭|饭(?:很|太|偏|有点|不|是|能|可以|口感|温度)",
    "生": r"太生|生的|不熟|没熟|未熟|(?:肉|汉堡|肉饼|牛肉)[^，,。！？!?；;]{0,5}生",
    "干": r"太干|很干|发干|干巴巴|干柴|干硬",
    "腻": r"太腻|很腻|有点腻|油腻|腻口|吃腻|腻了|发腻",
    "咸": r"太咸|很咸|有点咸|偏咸|过咸|咸味重|咸了",
    "冷": r"太冷|很冷|冷掉|冷了|冷冰冰|不热",
    "温": r"温的|温温的|温吞",
    "软": r"太软|很软|软烂|软趴|发软",
    "硬": r"太硬|很硬|硬了|硬邦邦|夹生",
    "湿": r"太湿|湿哒哒|湿湿的",
    "脏": r"太脏|很脏|脏兮|不干净",
    "热": r"太热|很热|闷热|热得|油烟",
    "柴": r"太柴|很柴|发柴|柴柴|干柴|柴肉",
    "筋": r"(?:肉|汉堡|肉饼|牛肉).{0,6}筋|筋.{0,6}(?:肉|汉堡|肉饼|牛肉)|筋多|有筋|筋筋",
    "小": r"太小|很小|小了|变小|越来越小|分量小|缩水",
}

SERVICE_EVIDENCE = (
    "态度", "不耐烦", "敷衍", "冷漠", "爱答不理", "没人理", "不理人", "不回复", "没回复",
    "没有回应", "听不清", "讲不清", "语速", "排队久", "排队时间长", "排长队", "等位久",
    "等了很久", "等很久", "等半天", "上餐慢", "出餐慢", "打包慢", "漏上", "没上",
    "没服务", "没有服务", "不主动", "不会主动", "响应及时", "积极回应", "有回应", "回复快",
    "主动", "及时", "迅速", "快速", "效率高", "热情", "耐心", "贴心", "周到", "友好",
    "补上", "补满", "加满", "填满", "续饭", "续汤", "续西兰花",
)
ENVIRONMENT_EVIDENCE = (
    "拥挤", "太挤", "很挤", "狭窄", "嘈杂", "太吵", "很吵", "不干净", "脏", "垃圾",
    "油烟", "闷热", "太热", "很热", "宽敞", "安静", "通风", "凉快", "整洁",
)
PRODUCT_EVIDENCE = (
    "不好吃", "难吃", "味道差", "没味道", "寡淡", "偏淡", "太淡", "太咸", "过咸",
    "偏咸", "咸味重", "太甜", "过甜", "太油", "油腻", "腻口", "太腻", "太贵",
    "价格高", "价格贵", "不实惠", "性价比低", "不值", "冷掉", "太冷", "不热", "太生",
    "生的", "没熟", "不熟", "未熟", "太老", "柴", "太少", "量少", "太小", "分量小",
    "缩水", "拉肚子", "腹泻", "腹痛", "异味", "太干", "发干", "干巴巴", "太硬", "软烂",
    "松散", "选择少", "单调", "好吃", "好喝", "美味", "新鲜", "很香", "香", "脆", "嫩",
    "多汁", "解腻", "清爽", "划算", "性价比高", "实惠", "值得",
)
PRICE_EVIDENCE = (
    "太贵", "价格高", "价格贵", "偏高", "不便宜", "不实惠", "性价比低", "不值",
    "划算", "性价比高", "实惠", "值得", "值回",
)

# These are platform/system labels rather than customer-authored language. They
# are excluded only from keyword ranking; the original review text remains
# unchanged in the raw and negative-detail sheets.
SYSTEM_KEYWORD_TERMS = {"优质评价", "薄荷", "茯苓"}
SYSTEM_MARKER_RE = re.compile(r"【[^】]{1,30}】|\[[^\]]{1,30}\]")

PRODUCT_ENTITIES = (
    "汉堡肉", "牛肉饼", "肉饼", "牛肉", "米饭", "白饭", "饭", "味增汤", "味噌汤", "番茄汤", "汤",
    "西兰花", "西蓝花", "温泉蛋", "鸡蛋", "蛋", "酱料", "蔬菜", "套餐", "天妇罗", "虾", "鳗鱼", "鸡肉",
)

ENVIRONMENT_THEME_EVIDENCE = {
    "卫生与餐具": ("卫生", "不干净", "干净", "脏", "垃圾", "抽屉", "餐具", "杯子", "碟子", "勺子", "酱料瓶", "调料瓶", "桌面", "地面", "地板"),
    "空间与噪音": ("拥挤", "太挤", "很挤", "狭窄", "嘈杂", "太吵", "很吵", "空间", "座位", "店面小"),
    "温度与油烟": ("油烟", "空调", "通风", "闷热", "太热", "很热", "热得", "冷气", "凉快"),
}


def normalise_name(value: object) -> str:
    text = "" if value is None else str(value)
    return (
        text.replace("（", "(")
        .replace("）", ")")
        .replace("·", ".")
        .replace("・", ".")
        .replace("•", ".")
        .replace(" ", "")
        .replace("　", "")
        .strip()
    )


def brand_from_store(store: str) -> str:
    norm = normalise_name(store)
    for alias, brand in BRAND_ALIASES.items():
        if norm.startswith(normalise_name(alias)):
            return brand
    if norm.startswith("示例甲店"):
        return "示例甲店"
    if norm.startswith("乙店"):
        return "乙店"
    if norm.startswith("蟹的"):
        return "丙店铺示例"
    return norm.split("(", 1)[0] or "未识别品牌"


def json_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return value


def find_header(ws) -> tuple[int, dict[str, int]]:
    required = {"评价门店", "评价详情", "星级分", "评价时间", "评价ID"}
    for row_idx in range(1, min(ws.max_row, 30) + 1):
        headers = {
            str(cell.value).strip(): i
            for i, cell in enumerate(ws[row_idx])
            if cell.value is not None
        }
        if required.issubset(headers):
            return row_idx, headers
    raise ValueError("原始表缺少评价门店、评价详情、星级分、评价时间或评价ID字段")


def parse_score(value: object) -> float | None:
    try:
        score = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return score if 0 < score <= 5 else None


def parse_review_date(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value)[:19])
    except (TypeError, ValueError):
        return None


def parse_period(text: str, year: int = 2026) -> tuple[str | None, str | None]:
    text = (text or "").replace(" ", "")
    match = re.search(r"(\d{1,2})月(\d{1,2})日?[~～至-](\d{1,2})日?", text)
    if match:
        month, start_day, end_day = map(int, match.groups())
        return f"{year}-{month:02d}-{start_day:02d}", f"{year}-{month:02d}-{end_day:02d}"
    match = re.search(r"(\d{1,2})月[~～至-](\d{1,2})月", text)
    if match:
        start_month, end_month = map(int, match.groups())
        end_day = 31 if end_month in {1, 3, 5, 7, 8, 10, 12} else 30
        if end_month == 2:
            end_day = 28
        return f"{year}-{start_month:02d}-01", f"{year}-{end_month:02d}-{end_day:02d}"
    return None, None


def read_mapping_and_star(path: Path | None) -> tuple[dict[str, tuple[str, str, str]], list[dict[str, object]], list[list[object]]]:
    if not path or not path.exists():
        return {}, [], []
    wb = load_workbook(path, read_only=False, data_only=True)
    mapping: dict[str, tuple[str, str, str]] = {}
    mapping_rows: list[dict[str, object]] = []
    if "门店映射" in wb.sheetnames:
        ws = wb["门店映射"]
        headers = {str(c.value).strip(): i for i, c in enumerate(ws[1]) if c.value is not None}
        required = ["组织类型", "区域", "门店", "原始评价门店"]
        if all(key in headers for key in required):
            for row in ws.iter_rows(min_row=2, values_only=True):
                raw = row[headers["原始评价门店"]]
                canonical = row[headers["门店"]]
                if not raw and not canonical:
                    continue
                record = (
                    str(row[headers["组织类型"]] or "待确认"),
                    str(row[headers["区域"]] or "待确认"),
                    str(canonical or raw),
                )
                mapping[normalise_name(raw or canonical)] = record
                mapping_rows.append({
                    "原始评价门店": str(raw or canonical),
                    "门店": record[2],
                    "组织类型": record[0],
                    "区域": record[1],
                })
    star_values: list[list[object]] = []
    if "星级分析" in wb.sheetnames:
        ws = wb["星级分析"]
        star_values = [[json_value(cell.value) for cell in row] for row in ws.iter_rows()]
    return mapping, mapping_rows, star_values


def load_reviews(input_path: Path, mapping: dict[str, tuple[str, str, str]], *, with_filter_report=False):
    sheet, raw_headers, selected, filter_report = read_source(input_path)
    headers = {name: index for index, name in enumerate(raw_headers)}
    raw_rows = [[json_value(value) for value in row] for _, row in selected]
    reviews: list[dict[str, object]] = []
    ids = {}
    for (offset, _), row in zip(selected, raw_rows):
        location = f'工作表 {sheet} 第 {offset} 行'
        value = row[headers["评价ID"]]
        ident = str(value) if value is not None else ''
        if not ident.strip():
            raise ValueError(f'{location} 评价ID为空。')
        if ident.strip() in ids:
            raise ValueError(f'{location} 评价ID重复（首次在第 {ids[ident.strip()]} 行）。')
        ids[ident.strip()] = offset
        store = str(row[headers["评价门店"]] or "").strip()
        if not store:
            raise ValueError(f'{location} 缺少评价门店。')
        score = parse_score(row[headers["星级分"]])
        if score is None:
            raise ValueError(f'{location} 星级分无效。')
        date_text = str(row[headers["评价时间"]] or "")
        if parse_review_date(date_text) is None:
            raise ValueError(f'{location} 评价时间无效。')
        value = row[headers["评价详情"]]
        text = '' if value is None else str(value)
        if not text.strip():
            continue  # Blank text still contributes to the raw and star totals.
        mapped = mapping.get(normalise_name(store), ("待确认", "待确认", store))
        reviews.append({
            "品牌": brand_from_store(store),
            "组织类型": mapped[0],
            "区域": mapped[1],
            "门店": mapped[2],
            "原始评价门店": store,
            "评价时间": date_text,
            "评分": score,
            "评价ID": ident,
            "原始工作表": sheet,
            "原始评分": {key: row[headers[key]] for key in ("星级分", "口味分", "环境分", "服务分")
                         if key in headers},
            "原始行号": offset,
            "评价原文": text,
        })
    result = (reviews, raw_headers, raw_rows)
    return (*result, filter_report) if with_filter_report else result


def issue_theme(obj: str, content: str, terms: list[str]) -> str:
    if "筋" in content:
        return "汉堡肉口感-筋多"
    if "小" in content:
        return "汉堡肉分量-偏小"
    if "生" in content:
        return "汉堡肉熟度-偏生"
    if obj == "汉堡肉":
        return "汉堡肉口感"
    if obj == "饭":
        return "米饭口感/温度"
    if obj == "汤":
        return "汤品口味/温度"
    if obj == "西兰花":
        return "西兰花口感/温度"
    if any(term in {"拉肚子", "腹泻"} for term in terms):
        return "餐后不适"
    return "商品选择/其他"


def load_meat_keyword_config(path: Path | None) -> list[dict[str, object]]:
    """Convert the customer keyword sheet into dated product rules."""
    if not path or not path.exists():
        return []
    wb = load_workbook(path, read_only=False, data_only=True)
    if "Sheet2" not in wb.sheetnames:
        return []
    ws = wb["Sheet2"]
    rules: list[dict[str, object]] = []
    current_object = ""
    pending_start: str | None = None
    pending_end: str | None = None
    for row_idx in range(1, ws.max_row + 1):
        obj = str(ws.cell(row_idx, 1).value or "").strip().rstrip("：:")
        content = str(ws.cell(row_idx, 2).value or "").strip()
        raw_terms = str(ws.cell(row_idx, 4).value or "").strip()
        if obj:
            current_object = obj
        start, end = parse_period(content)
        if start and end and not raw_terms:
            pending_start, pending_end = start, end
            continue
        if not raw_terms or not current_object:
            continue
        terms = [term.strip("（）() ") for term in re.split(r"[，,、]+", raw_terms) if term.strip("（）() ")]
        if not terms or current_object == "环境":
            continue
        is_limited = "期间限定商品名" in content
        if is_limited:
            product = re.sub(r"^(?:特殊)?期间限定商品名[：:]?", "", content).strip()
            window_days = 999
            if pending_start and pending_end:
                window_days = (datetime.fromisoformat(pending_end) - datetime.fromisoformat(pending_start)).days
            rules.append({
                "品牌": "示例甲店", "大类": "商品", "主题": f"期间限定-{product}",
                "对象": "期间限定", "别名": terms, "开始日期": pending_start, "结束日期": pending_end,
                "问题词规则": False, "期间限定": True, "优先级": 70 if window_days <= 14 else 60,
                "互斥组": "汉堡肉", "来源": "客户关键词表", "对象锚点": [],
            })
            pending_start, pending_end = None, None
            continue
        object_name = "其他商品" if current_object == "其他" else current_object
        anchors = {
            "汉堡肉": ["汉堡肉", "肉饼", "牛肉饼", "牛肉", "肉"],
            "饭": ["米饭", "白饭", "饭"],
            "汤": ["汤", "味增", "味噌", "例汤"],
            "西兰花": ["西兰花", "西蓝花"],
        }.get(current_object, [])
        term_groups = [(issue_theme(current_object, content, terms), terms)]
        if current_object == "其他":
            discomfort = [term for term in terms if term in {"拉肚子", "腹泻", "腹痛", "肠胃不适"}]
            other = [term for term in terms if term not in set(discomfort)]
            term_groups = []
            if discomfort:
                term_groups.append(("餐后不适", discomfort))
            if other:
                term_groups.append(("商品选择/其他", other))
        for theme, grouped_terms in term_groups:
            rules.append({
                "品牌": "示例甲店", "大类": "商品", "主题": theme,
                "对象": object_name, "别名": grouped_terms, "开始日期": None, "结束日期": None,
                "问题词规则": True, "期间限定": False, "优先级": 45,
                "互斥组": "汉堡肉" if current_object == "汉堡肉" else object_name,
                "来源": "客户关键词表", "对象锚点": anchors,
            })
    return rules


def rule(brand: str, category: str, theme: str, aliases: Iterable[str], *, priority: int = 20, group: str | None = None) -> dict[str, object]:
    return {
        "品牌": brand, "大类": category, "主题": theme, "对象": theme,
        "别名": list(aliases), "开始日期": None, "结束日期": None,
        "问题词规则": False, "期间限定": False, "优先级": priority,
        "互斥组": group or theme, "来源": "基础语义规则", "对象锚点": [],
    }


def taxonomy(meat_rules: list[dict[str, object]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for brand in ("示例甲店", "乙店", "丙店铺示例"):
        rows.extend([
            rule(brand, "服务", "员工态度", ["服务员", "店员", "员工", "小哥", "小姐姐", "迎宾", "态度"], priority=32),
            rule(brand, "服务", "响应速度", ["响应", "回应", "回复", "不理", "理人", "招呼", "催", "开发票", "加菜", "续饭", "续汤", "续西兰花", "续菜", "填满", "补满", "加满", "补上"], priority=34),
            rule(brand, "服务", "打包效率", ["打包", "外带", "带走", "装袋", "外卖"], priority=34),
            rule(brand, "服务", "上餐速度", ["上餐", "上菜", "出餐", "漏上", "没上", "等餐", "菜还没"], priority=34),
            rule(brand, "服务", "排队带位", ["排队", "等位", "取号", "叫号", "带位", "入座"], priority=30),
            rule(brand, "服务", "讲解沟通", ["介绍", "说明", "讲解", "听不清", "语速", "念经"], priority=34),
            rule(brand, "环境", "卫生与餐具", ["卫生", "不干净", "脏", "垃圾", "抽屉", "餐具", "杯子", "碟子", "勺子", "酱料瓶", "调料瓶", "桌面", "地面", "地板"], priority=36),
            rule(brand, "环境", "空间与噪音", ["空间", "座位", "拥挤", "嘈杂", "太吵", "很吵", "太挤", "很挤", "狭窄", "店面小"], priority=36),
            rule(brand, "环境", "温度与油烟", ["油烟", "空调", "通风", "闷热", "太热", "很热", "热得", "冷气"], priority=36),
            rule(brand, "环境", "整体环境", ["环境", "装修", "氛围", "灯光"], priority=10, group="环境整体"),
            rule(brand, "商品", "价格/性价比", ["价格", "价位", "性价比", "贵", "划算", "实惠", "值得", "不值", "值回", "不便宜", "偏高"], priority=30, group="价格"),
        ])
    rows.extend([
        rule("示例甲店", "商品", "汉堡肉整体", ["汉堡肉", "肉饼", "牛肉饼", "肉丸子"], priority=12, group="汉堡肉"),
        rule("示例甲店", "商品", "米饭", ["米饭", "白饭", "饭"], priority=12, group="饭"),
        rule("示例甲店", "商品", "汤", ["味增汤", "味噌汤", "番茄汤", "鱼丸汤", "例汤", "蔬菜汤", "汤品", "汤"], priority=12, group="汤"),
        rule("示例甲店", "商品", "西兰花", ["西兰花", "西蓝花"], priority=12, group="西兰花"),
        rule("示例甲店", "商品", "温泉蛋", ["温泉蛋", "无菌蛋", "生鸡蛋"], priority=12, group="温泉蛋"),
        rule("乙店", "商品", "天妇罗", ["天妇罗", "天麸罗", "炸虾", "星鳗", "鳗鱼", "炸鸡", "红薯天妇罗"], priority=20),
        rule("乙店", "商品", "米饭", ["米饭", "白饭", "饭"], priority=12, group="饭"),
        rule("乙店", "商品", "汤", ["味增汤", "味噌汤", "蛤蜊汤", "汤品", "汤"], priority=12, group="汤"),
        rule("丙店铺示例", "商品", "蟹料理", ["螃蟹", "蟹料理", "蟹", "刺身", "寿司"], priority=20),
    ])
    rows.extend(meat_rules)
    return rows


def split_sentences(text: str) -> list[str]:
    normalised = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff\[])", "。", text or "")
    chunks = [part.strip(" ，,。") for part in HARD_BOUNDARY.split(normalised) if part.strip(" ，,。")]
    result: list[str] = []
    for chunk in chunks:
        parts = [part.strip(" ，,") for part in re.split(r"(?=(?:但是|不过|可是|然而|只是|反而|另外|同时))", chunk) if part.strip(" ，,")]
        result.extend(parts or [chunk])
    return result


def active_for_review(config: dict[str, object], review_date: datetime | None) -> bool:
    start = str(config.get("开始日期") or "")
    end = str(config.get("结束日期") or "")
    if not start and not end:
        return True
    if review_date is None:
        return False
    current = review_date.strftime("%Y-%m-%d")
    return (not start or current >= start) and (not end or current <= end)


def alias_hits(aliases: Iterable[str], sentence: str) -> list[tuple[str, int, int]]:
    hits: list[tuple[str, int, int]] = []
    for alias in sorted({str(item) for item in aliases if item}, key=len, reverse=True):
        if alias in GUARDED_PATTERNS:
            if alias == "腻" and any(term in sentence for term in ("解腻", "细腻", "不腻")):
                continue
            for match in re.finditer(GUARDED_PATTERNS[alias], sentence):
                if alias == "生":
                    around = sentence[max(0, match.start() - 3):min(len(sentence), match.end() + 5)]
                    if any(term in around for term in ("男生", "女生", "陌生", "卫生", "生鸡蛋", "生食鸡蛋", "可生食", "生变熟", "从生变熟")):
                        continue
                if alias == "干" and sentence[match.end():match.end() + 1] == "净":
                    continue
                hits.append((match.group(0), match.start(), match.end()))
        else:
            for match in re.finditer(re.escape(alias), sentence):
                if alias in {"很热", "太热", "热得"}:
                    if sentence[match.end():match.end() + 1] in {"情", "心", "闹", "乎"}:
                        continue
                    if any(term in sentence[max(0, match.start() - 5):match.start()] for term in ("天气", "室外", "外面", "夏天")):
                        continue
                hits.append((match.group(0), match.start(), match.end()))
    unique: dict[tuple[int, int], tuple[str, int, int]] = {}
    for hit in sorted(hits, key=lambda item: (item[1], -(item[2] - item[1]))):
        unique.setdefault((hit[1], hit[2]), hit)
    return list(unique.values())


def _overlap(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < right and end > left for left, right in spans)


def semantic_hits(text: str, extra_negative: Iterable[str] = ()) -> list[dict[str, object]]:
    negative_words = sorted(set(NEGATIVE) | {word for word in extra_negative if word}, key=len, reverse=True)
    negative_spans: list[tuple[int, int]] = []
    hits: list[dict[str, object]] = []

    def classify(base: str, start: int, end: int) -> tuple[str, str, int]:
        window_start = max(0, start - 14)
        prefix = text[window_start:start]
        long_window_start = max(0, start - 30)
        long_prefix = text[long_window_start:start]
        suffix = text[end:min(len(text), end + 10)]
        weak = WEAK_NEGATION.search(prefix)
        strong = STRONG_NEGATION.search(prefix)
        scoped = SCOPE_NEGATION.search(prefix)
        speculative = re.search(r"(?:担心|怕|担忧)[^，。！？!?；;]{0,18}(?:会|太|很)?$", long_prefix)
        conditional = re.search(r"(?:如果|假如|要是|若|不喜欢的)[^，。！？!?；;]{0,18}$", long_prefix)
        difficult = re.search(r"(?:很难|蛮难|不容易|难以)\s*$", prefix)
        double_negative = re.search(r"(?:不会有人|很难有人)[^，。！？!?；;]{0,8}(?:会说)?$", long_prefix)
        rhetorical = re.search(r"怎么会[^，。！？!?；;]{0,8}$", prefix) and re.match(r"[呢啊嘛？?]", suffix)
        question_window = text[max(0, start - 2):end]
        question_form = any(question_window.endswith(item) for item in ("好不好吃", "好不好喝", "划不划算", "值不值得"))
        generic_advice = re.match(r"(?:的|的话)(?:可以|就|会)", suffix)
        if strong and re.search(r"(?:很多|很少|太多|太少|不多|不少)$", prefix):
            strong = None
        not_a_b = bool(re.search(r"不是[^，。！？；]{0,8}$", prefix) and "就是" in suffix)
        if base == "差评":
            if double_negative or rhetorical:
                marker = double_negative or rhetorical
                return "好评", "反问或双重否定", long_window_start + marker.start()
            if question_form or conditional or generic_advice:
                marker = conditional
                return "中立", "疑问或条件表达", long_window_start + marker.start() if marker else start
            if difficult:
                return "好评", "难以成立的负向表达", window_start + difficult.start()
            if speculative:
                return "中立", "假设或担忧", long_window_start + speculative.start()
            if weak:
                return "中立", "弱化否定", window_start + weak.start()
            if (strong or scoped) and not not_a_b:
                negation = strong or scoped
                return "好评", "否定负向翻转", window_start + negation.start()
            return "差评", "直接负向", start
        positive_double_negative = re.search(
            r"(?:(?:不会有人|很难有人)[^，。！？!?；;]{0,8}不|不是不)$", long_prefix
        )
        advice_after = re.match(r"[^，。！？!?；;]{0,12}(?:的|的话)(?:可以|就|会)", suffix)
        if positive_double_negative:
            return "好评", "双重否定", long_window_start + positive_double_negative.start()
        if question_form or conditional or advice_after:
            marker = conditional
            return "中立", "疑问或条件表达", long_window_start + marker.start() if marker else start
        if weak:
            return "中立", "弱化否定", window_start + weak.start()
        if strong or scoped:
            negation = strong or scoped
            return "差评", "否定正向翻转", window_start + negation.start()
        return "好评", "直接正向", start

    for word in negative_words:
        for match in re.finditer(re.escape(word), text):
            suffix = text[match.end():match.end() + 1]
            prefix = text[max(0, match.start() - 10):match.start()]
            if word in {"很热", "太热"} and (
                suffix in {"情", "心", "闹", "乎"}
                or any(term in prefix[-5:] for term in ("天气", "室外", "外面", "夏天"))
            ):
                continue
            if word in {"很干", "太干"} and suffix == "净":
                continue
            if word == "没有服务" and suffix == "员":
                continue
            if word == "生的" and text[max(0, match.start() - 1):match.start()] in {"男", "女", "陌", "学"}:
                continue
            if "腻" in word and (
                prefix.endswith(("解", "细"))
                or re.search(r"(?:平衡|中和|缓解|减少)[^，。！？!?；;]{0,6}$", prefix)
            ):
                continue
            negative_spans.append((match.start(), match.end()))
            label, rule_name, evidence_start = classify("差评", match.start(), match.end())
            evidence = text[evidence_start:match.end()]
            hits.append({"极性": label, "证据": evidence, "规则": rule_name, "位置": match.start(), "结束": match.end()})
    for word in sorted(POSITIVE, key=len, reverse=True):
        for match in re.finditer(re.escape(word), text):
            if _overlap(match.start(), match.end(), negative_spans):
                continue
            label, rule_name, evidence_start = classify("好评", match.start(), match.end())
            evidence = text[evidence_start:match.end()]
            hits.append({"极性": label, "证据": evidence, "规则": rule_name, "位置": match.start(), "结束": match.end()})
    return sorted(hits, key=lambda item: int(item["位置"]))


def context_for_hits(sentence: str, hits: list[tuple[str, int, int]]) -> str:
    if not hits:
        return sentence
    position = hits[0][1]
    left = max([sentence.rfind(mark, 0, position) for mark in "，,。！？!?；;：:"] + [-1]) + 1
    rights = [sentence.find(mark, position) for mark in "，,。！？!?；;" if sentence.find(mark, position) >= 0]
    right = min(rights) if rights else len(sentence)
    clause = sentence[left:right].strip(" ，,：:")
    historical = re.search(r"(?:本来|原本|之前|一开始)", clause)
    if (semantic_hits(clause) or len(clause) > 6) and not historical:
        return clause
    tail_start = right + 1
    next_rights = [sentence.find(mark, tail_start) for mark in "，,。！？!?；;" if sentence.find(mark, tail_start) >= 0]
    next_right = min(next_rights) if next_rights else len(sentence)
    extended = sentence[left:next_right].strip(" ，,")
    return extended


def anchors_near_hits(sentence: str, hits: list[tuple[str, int, int]], anchors: list[tuple[str, int, int]]) -> bool:
    for _, hit_start, hit_end in hits:
        hit_center = (hit_start + hit_end) // 2
        for _, anchor_start, anchor_end in anchors:
            anchor_center = (anchor_start + anchor_end) // 2
            left, right = sorted((hit_center, anchor_center))
            if right - left <= 30 and not re.search(r"[，,。！？!?；;]", sentence[left:right]):
                return True
    return False


def _contains_any(value: str, terms: Iterable[str]) -> bool:
    return any(term in value for term in terms)


def _span_distance(left: tuple[int, int], right: tuple[int, int]) -> int:
    if left[1] < right[0]:
        return right[0] - left[1]
    if right[1] < left[0]:
        return left[0] - right[1]
    return 0


def _term_spans(text: str, terms: Iterable[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for term in sorted({str(item) for item in terms if item}, key=len, reverse=True):
        spans.extend((match.start(), match.end()) for match in re.finditer(re.escape(term), text))
    return spans


def _belongs_to_product(text: str, hit: dict[str, object], focus_terms: Iterable[str]) -> bool:
    focus_spans = _term_spans(text, focus_terms)
    if not focus_spans:
        return True
    sentiment_span = (int(hit["位置"]), int(hit.get("结束", hit["位置"])))
    focus_distance = min(_span_distance(sentiment_span, span) for span in focus_spans)
    focus_text = {str(term) for term in focus_terms if term}
    competing_terms = [term for term in PRODUCT_ENTITIES if term not in focus_text]
    competing_spans = _term_spans(text, competing_terms)
    if not competing_spans:
        return True
    competing_distance = min(_span_distance(sentiment_span, span) for span in competing_spans)
    return competing_distance + 1 >= focus_distance


def _is_relief_target(text: str, hit: dict[str, object], focus_terms: Iterable[str]) -> bool:
    if "腻" not in str(hit["证据"]) or str(hit["极性"]) != "差评":
        return False
    relief = text.find("解腻", int(hit.get("结束", hit["位置"])))
    if relief < 0:
        return False
    return any(
        int(hit.get("结束", hit["位置"])) <= start <= relief
        for start, _ in _term_spans(text, focus_terms)
    )


def _filter_hits_for_topic(
    hits: list[dict[str, object]], category: str, theme: str, context: str, focus_terms: Iterable[str]
) -> list[dict[str, object]]:
    filtered: list[dict[str, object]] = []
    for hit in hits:
        evidence = str(hit["证据"])
        if category == "商品":
            if theme == "价格/性价比":
                if not _contains_any(evidence, PRICE_EVIDENCE):
                    continue
                if "偏高" in evidence and not _contains_any(context, ("价格", "价钱", "定价", "价位", "人均", "消费", "性价比", "贵", "便宜")):
                    continue
            if theme != "价格/性价比" and _contains_any(evidence, PRICE_EVIDENCE):
                continue
            if theme != "价格/性价比" and not _belongs_to_product(context, hit, focus_terms):
                continue
            if _is_relief_target(context, hit, focus_terms):
                continue
            if _contains_any(evidence, SERVICE_EVIDENCE):
                continue
            if _contains_any(evidence, ENVIRONMENT_EVIDENCE) and theme not in {"汉堡肉口感", "汤品口味/温度", "西兰花口感/温度"}:
                continue
        elif category == "环境":
            if _contains_any(evidence, SERVICE_EVIDENCE):
                continue
            if _contains_any(evidence, PRODUCT_EVIDENCE) and theme != "卫生与餐具":
                continue
            theme_evidence = ENVIRONMENT_THEME_EVIDENCE.get(theme)
            if theme_evidence and not _contains_any(evidence, theme_evidence):
                continue
        elif category == "服务":
            if _contains_any(evidence, PRODUCT_EVIDENCE) or _contains_any(evidence, ENVIRONMENT_EVIDENCE):
                continue
            if theme == "员工态度" and _contains_any(evidence, ("上餐慢", "出餐慢", "打包慢", "漏上", "没上")):
                continue
            if theme == "员工态度" and _contains_any(evidence, ("填满", "补满", "加满", "补上", "续饭", "续汤", "续西兰花")):
                continue
            if theme == "员工态度" and _contains_any(evidence, ("听不清", "讲不清", "语速", "介绍", "说明", "讲解")):
                continue
            if theme == "上餐速度" and _contains_any(evidence, ("听不清", "讲不清", "语速")):
                continue
            if theme == "打包效率" and _contains_any(evidence, PRICE_EVIDENCE):
                continue
        filtered.append(hit)
    return filtered


def classify_context(
    context: str,
    extra_negative: Iterable[str] = (),
    category: str = "",
    theme: str = "",
    focus_terms: Iterable[str] = (),
) -> tuple[str, str, str]:
    hits = semantic_hits(context, extra_negative)
    if category:
        hits = _filter_hits_for_topic(hits, category, theme, context, focus_terms)
    if not hits:
        return "中立", "", "无明确情感表达"
    last_contrast = max((m.end() for m in CONTRAST.finditer(context)), default=-1)
    scores = {"好评": 0, "差评": 0}
    for hit in hits:
        label = str(hit["极性"])
        if label in scores:
            scores[label] += 2 if int(hit["位置"]) >= last_contrast >= 0 else 1
    if scores["差评"] > scores["好评"]:
        label = "差评"
    elif scores["好评"] > scores["差评"]:
        label = "好评"
    else:
        decisive = [hit for hit in hits if hit["极性"] in {"好评", "差评"}]
        label = str(decisive[-1]["极性"]) if decisive else "中立"
    evidence = [str(hit["证据"]) for hit in hits if hit["极性"] == label]
    rules = [str(hit["规则"]) for hit in hits if hit["极性"] == label]
    if last_contrast >= 0 and any(int(hit["位置"]) >= last_contrast for hit in hits if hit["极性"] == label):
        rules.insert(0, "转折后句优先")
    return label, "、".join(dict.fromkeys(evidence)), "；".join(dict.fromkeys(rules)) or "无明确情感表达"


def select_matches(matches: list[dict[str, object]]) -> list[dict[str, object]]:
    """Keep specific product rules while allowing distinct service/environment themes."""
    selected: list[dict[str, object]] = []
    product_by_group: dict[str, dict[str, object]] = {}
    for match in matches:
        config = match["配置"]
        if config["大类"] == "商品":
            group = str(config["互斥组"])
            current = product_by_group.get(group)
            if current is None or int(config["优先级"]) > int(current["配置"]["优先级"]):
                product_by_group[group] = match
        else:
            selected.append(match)
    selected.extend(product_by_group.values())
    if any(item["配置"]["大类"] == "环境" and item["配置"]["主题"] != "整体环境" for item in selected):
        selected = [item for item in selected if not (item["配置"]["大类"] == "环境" and item["配置"]["主题"] == "整体环境")]
    return selected


def clean_evidence_terms(evidence: str, original: str, fallback: Iterable[str]) -> list[str]:
    terms = [item.strip() for item in re.split(r"[、,，；;]+", evidence or "") if item.strip() and item.strip() in original]
    if not terms:
        terms.extend(item for item in fallback if item and item in original)
    return list(dict.fromkeys(sorted(terms, key=len, reverse=True)))


def aggregate_review_topics(records: list[dict[str, object]]) -> list[dict[str, object]]:
    grouped: dict[tuple[str, str, str, str, str], list[dict[str, object]]] = defaultdict(list)
    for record in records:
        key = (str(record["品牌"]), str(record["评价ID"]), str(record["门店"]), str(record["大类"]), str(record["主题"]))
        grouped[key].append(record)
    priority = {"差评": 2, "好评": 1, "中立": 0}
    result: list[dict[str, object]] = []
    for rows in grouped.values():
        label = max((str(row["极性"]) for row in rows), key=lambda value: priority[value])
        chosen = next(row for row in rows if row["极性"] == label)
        evidence = list(dict.fromkeys(
            item for row in rows if row["极性"] == label
            for item in str(row["情感证据"]).split("、") if item
        ))
        object_hits = list(dict.fromkeys(
            item for row in rows for item in str(row["命中对象"]).split("、") if item
        ))
        result.append({
            **chosen,
            "极性": label,
            "情感证据": "、".join(evidence),
            "命中对象": "、".join(object_hits),
            "高亮词": clean_evidence_terms("、".join(evidence), str(chosen["评价原文"]), object_hits),
        })
    return sorted(result, key=lambda row: (
        str(row["品牌"]), str(row["大类"]), str(row["主题"]), str(row["门店"]),
        str(row["评价时间"]), str(row["评价ID"])
    ))


def summarise(rows: list[dict[str, object]], fields: list[str]) -> list[dict[str, object]]:
    grouped: dict[tuple[str, ...], list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        grouped[tuple(str(row[field]) for field in fields)].append(row)
    output: list[dict[str, object]] = []
    for key, group in grouped.items():
        counts = Counter(str(row["极性"]) for row in group)
        record = {field: key[i] for i, field in enumerate(fields)}
        record.update({
            "好评": counts["好评"], "中立": counts["中立"], "差评": counts["差评"],
            "评价数": len(group), "差评占比": counts["差评"] / len(group) if group else 0,
            "典型好评": next((str(row["评价原句"]) for row in group if row["极性"] == "好评"), ""),
            "典型差评": next((str(row["评价原句"]) for row in group if row["极性"] == "差评"), ""),
        })
        output.append(record)
    return sorted(output, key=lambda row: tuple(str(row[field]) for field in fields[:-1]) + (-int(row["差评"]), str(row[fields[-1]])))


def keyword_candidates(configs: list[dict[str, object]]) -> list[str]:
    """Return natural-language terms that are allowed to enter the Top list."""
    terms: set[str] = set()
    for config in configs:
        terms.update(str(item).strip() for item in config.get("别名", []) if str(item).strip())
    terms.update(POSITIVE)
    terms.update(NEGATIVE)
    terms.update(PRODUCT_ENTITIES)
    terms.update(SERVICE_EVIDENCE)
    terms.update(ENVIRONMENT_EVIDENCE)
    terms.update(PRODUCT_EVIDENCE)
    terms.update(PRICE_EVIDENCE)
    return sorted(
        (term for term in terms if len(term) >= 2 and term not in SYSTEM_KEYWORD_TERMS),
        key=lambda item: (-len(item), item),
    )


def keyword_summary(reviews: list[dict[str, object]], configs: list[dict[str, object]], limit: int = 20) -> list[dict[str, object]]:
    """Rank words by unique customer reviews, split into good/bad star buckets.

    The topic tables continue to use text-first sentiment. The Top list is a
    presentation-oriented brand view and uses the source rating only to keep
    good/bad buckets mutually exclusive and auditable.
    """
    candidates = keyword_candidates(configs)
    grouped: dict[tuple[str, str], dict[str, dict[str, object]]] = defaultdict(dict)
    totals = Counter()
    for review in reviews:
        brand = str(review["品牌"])
        if brand not in {"示例甲店", "乙店"}:
            continue
        bucket = "好评" if float(review["评分"]) >= 4 else "差评"
        totals[(brand, bucket)] += 1
        text = SYSTEM_MARKER_RE.sub("", str(review["评价原文"]))
        for term in candidates:
            if term in SYSTEM_KEYWORD_TERMS or term not in text:
                continue
            key = (brand, bucket)
            entry = grouped[key].setdefault(term, {"评价ID": set(), "代表评价": text})
            entry["评价ID"].add(str(review["评价ID"]))
            if len(text) < len(str(entry["代表评价"])):
                entry["代表评价"] = text
    output: list[dict[str, object]] = []
    for (brand, bucket), terms in grouped.items():
        ranked = sorted(terms.items(), key=lambda item: (-len(item[1]["评价ID"]), -len(item[0]), item[0]))[:limit]
        denominator = totals[(brand, bucket)] or 1
        for rank, (term, entry) in enumerate(ranked, 1):
            count = len(entry["评价ID"])
            output.append({
                "品牌": brand, "情感": bucket, "排名": rank, "关键词": term,
                "出现评价数": count, "占比": count / denominator,
                "代表评价": str(entry["代表评价"]),
            })
    return sorted(output, key=lambda row: (str(row["品牌"]), str(row["情感"]), int(row["排名"])))


def _plain(value: object) -> str:
    return "" if value is None else str(value).strip()


def _number(value: object) -> int | float:
    if value in (None, ""):
        return 0
    number = float(value)
    return int(number) if number.is_integer() else number


def _table_header(ws, required: set[str], start_row: int = 1) -> tuple[int, dict[str, int]]:
    for row_idx in range(start_row, min(ws.max_row, start_row + 80) + 1):
        headers = {
            _plain(cell.value): column_idx
            for column_idx, cell in enumerate(ws[row_idx], 1)
            if _plain(cell.value)
        }
        if required.issubset(headers):
            return row_idx, headers
    raise ValueError(f"{ws.title} 找不到表头：{sorted(required)}")


def _summary_values(ws, row_idx: int, headers: dict[str, int], names: dict[str, str]) -> dict[str, object]:
    record: dict[str, object] = {}
    for output_name, header_name in names.items():
        value = ws.cell(row_idx, headers[header_name]).value
        record[output_name] = _plain(value) if output_name in {"品牌", "门店", "大类", "主题", "典型好评", "典型差评"} else _number(value)
    return record


def read_authoritative_topics(path: Path | None) -> dict[str, set[tuple[str, str]]]:
    """Read the exact category/topic keys already approved in brand analysis sheets."""
    if not path or not path.exists():
        return {}
    workbook = load_workbook(path, read_only=False, data_only=True)
    result: dict[str, set[tuple[str, str]]] = {}
    for brand, sheet_name in (("示例甲店", "甲店评价分析"), ("乙店", "乙店评价分析")):
        if sheet_name not in workbook.sheetnames:
            raise ValueError(f"权威主题来源缺少工作表：{sheet_name}")
        sheet = workbook[sheet_name]
        header_row, headers = _table_header(sheet, {"大类", "主题"})
        topics: set[tuple[str, str]] = set()
        for row_idx in range(header_row + 1, sheet.max_row + 1):
            category = _plain(sheet.cell(row_idx, headers["大类"]).value)
            theme = _plain(sheet.cell(row_idx, headers["主题"]).value)
            if category in {"商品", "环境", "服务"} and theme:
                topics.add((category, theme))
        if not topics:
            raise ValueError(f"权威主题来源没有可用主题：{sheet_name}")
        result[brand] = topics
    return result


def validate_authoritative_topics(result: dict[str, object], topics: dict[str, set[tuple[str, str]]], source: Path | None) -> None:
    """Reject renamed or inferred themes while allowing approved zero-count themes to be absent."""
    if not topics:
        return
    for brand, allowed in topics.items():
        generated = {
            (_plain(row.get("大类")), _plain(row.get("主题")))
            for row in result.get("brand_summary", [])
            if row.get("品牌") == brand
        }
        unexpected = sorted(generated.difference(allowed))
        if unexpected:
            rendered = "、".join(f"{category}/{theme}" for category, theme in unexpected)
            raise ValueError(f"{brand} 出现既有评价分析未确认的主题：{rendered}")
    result["meta"]["authoritative_topics"] = source.name if source else ""


def restore_limited_from_baseline(
    result: dict[str, object], baseline_path: Path, current_review_ids: set[str] | None = None
) -> None:
    """Restore customer-confirmed limited-product rows from a same-month workbook.

    The supplied analysis workbook is authoritative only for the limited-product
    topic. Its raw sheet must contain exactly the same review month as the new
    input, so statistics can never leak from a previous month.
    """
    target_month = _plain(result.get("meta", {}).get("period_start"))[:7]
    target_end_month = _plain(result.get("meta", {}).get("period_end"))[:7]
    if not target_month or target_month != target_end_month:
        raise ValueError("本次原始数据没有可用于校验基线的评价月份")

    workbook = load_workbook(baseline_path, data_only=False)
    required_sheets = {"表1", "甲店评价分析", "甲店主题汇总", "甲店期间限定", "甲店差评明细"}
    missing = sorted(required_sheets.difference(workbook.sheetnames))
    if missing:
        raise ValueError(f"同月基线缺少工作表：{', '.join(missing)}")

    raw_sheet = workbook["表1"]
    raw_header_row, raw_headers = find_header(raw_sheet)
    baseline_months: set[str] = set()
    baseline_review_ids: set[str] = set()
    date_column = raw_headers["评价时间"] + 1
    id_column = raw_headers["评价ID"] + 1
    for row_idx in range(raw_header_row + 1, raw_sheet.max_row + 1):
        parsed = parse_review_date(raw_sheet.cell(row_idx, date_column).value)
        if parsed:
            baseline_months.add(parsed.strftime("%Y-%m"))
        review_id = _plain(raw_sheet.cell(row_idx, id_column).value)
        if review_id:
            baseline_review_ids.add(review_id)
    if baseline_months != {target_month}:
        raise ValueError(
            f"期间限定基线月份必须与本次月份一致：本次={target_month}，基线={sorted(baseline_months) or ['无日期']}"
        )
    if current_review_ids is not None and baseline_review_ids != current_review_ids:
        missing_count = len(current_review_ids.difference(baseline_review_ids))
        extra_count = len(baseline_review_ids.difference(current_review_ids))
        raise ValueError(f"同月基线与本次原始数据不是同一批评价：基线缺少={missing_count}，基线多出={extra_count}")

    brand_sheet = workbook["甲店评价分析"]
    brand_header_row, brand_headers = _table_header(
        brand_sheet,
        {"大类", "主题", "好评评价数", "中立评价数", "差评评价数", "主题评价数", "差评占比", "典型好评", "典型差评"},
    )
    topic_rows: list[dict[str, object]] = []
    for row_idx in range(brand_header_row + 1, brand_sheet.max_row + 1):
        theme = _plain(brand_sheet.cell(row_idx, brand_headers["主题"]).value)
        if "期间限定" not in theme:
            continue
        topic_rows.append({
            "品牌": "示例甲店",
            **_summary_values(brand_sheet, row_idx, brand_headers, {
                "大类": "大类", "主题": "主题", "好评": "好评评价数", "中立": "中立评价数",
                "差评": "差评评价数", "评价数": "主题评价数", "差评占比": "差评占比",
                "典型好评": "典型好评", "典型差评": "典型差评",
            }),
        })

    topic_sheet = workbook["甲店主题汇总"]
    store_header_row, store_headers = _table_header(
        topic_sheet, {"门店", "大类", "主题", "好评", "中立", "差评", "评价数", "差评占比", "典型差评"}
    )
    store_rows: list[dict[str, object]] = []
    for row_idx in range(store_header_row + 1, topic_sheet.max_row + 1):
        theme = _plain(topic_sheet.cell(row_idx, store_headers["主题"]).value)
        if "期间限定" not in theme:
            continue
        store_rows.append({
            "品牌": "示例甲店",
            **_summary_values(topic_sheet, row_idx, store_headers, {
                "门店": "门店", "大类": "大类", "主题": "主题", "好评": "好评", "中立": "中立",
                "差评": "差评", "评价数": "评价数", "差评占比": "差评占比", "典型差评": "典型差评",
            }),
        })

    limited_sheet = workbook["甲店期间限定"]
    overall_header_row, overall_headers = _table_header(
        limited_sheet, {"限定产品", "好评", "中立", "差评", "评价数", "差评占比", "典型好评", "典型差评"}
    )
    limited_overall: list[dict[str, object]] = []
    for row_idx in range(overall_header_row + 1, limited_sheet.max_row + 1):
        if _plain(limited_sheet.cell(row_idx, 1).value) == "门店明细":
            break
        theme = _plain(limited_sheet.cell(row_idx, overall_headers["限定产品"]).value)
        if "期间限定" not in theme:
            continue
        limited_overall.append({
            "品牌": "示例甲店", "大类": "商品",
            **_summary_values(limited_sheet, row_idx, overall_headers, {
                "主题": "限定产品", "好评": "好评", "中立": "中立", "差评": "差评",
                "评价数": "评价数", "差评占比": "差评占比", "典型好评": "典型好评", "典型差评": "典型差评",
            }),
        })

    limited_store_header_row, limited_store_headers = _table_header(
        limited_sheet,
        {"门店", "限定产品", "好评", "中立", "差评", "评价数", "差评占比", "典型好评", "典型差评"},
        overall_header_row + 1,
    )
    limited_store: list[dict[str, object]] = []
    for row_idx in range(limited_store_header_row + 1, limited_sheet.max_row + 1):
        theme = _plain(limited_sheet.cell(row_idx, limited_store_headers["限定产品"]).value)
        if "期间限定" not in theme:
            continue
        limited_store.append({
            "品牌": "示例甲店", "大类": "商品",
            **_summary_values(limited_sheet, row_idx, limited_store_headers, {
                "门店": "门店", "主题": "限定产品", "好评": "好评", "中立": "中立", "差评": "差评",
                "评价数": "评价数", "差评占比": "差评占比", "典型好评": "典型好评", "典型差评": "典型差评",
            }),
        })

    detail_sheet = workbook["甲店差评明细"]
    detail_header_row, detail_headers = _table_header(
        detail_sheet,
        {"门店", "评价时间", "评分", "大类", "主题", "评价原句", "情感证据", "原始评价内容", "评价ID", "原始行号"},
    )
    detail_rows: list[dict[str, object]] = []
    for row_idx in range(detail_header_row + 1, detail_sheet.max_row + 1):
        theme = _plain(detail_sheet.cell(row_idx, detail_headers["主题"]).value)
        if "期间限定" not in theme:
            continue
        evidence = _plain(detail_sheet.cell(row_idx, detail_headers["情感证据"]).value)
        detail_rows.append({
            "品牌": "示例甲店", "组织类型": "沿用同月评价分析", "区域": "沿用同月评价分析",
            "门店": _plain(detail_sheet.cell(row_idx, detail_headers["门店"]).value),
            "原始评价门店": _plain(detail_sheet.cell(row_idx, detail_headers["门店"]).value),
            "评价时间": _plain(detail_sheet.cell(row_idx, detail_headers["评价时间"]).value),
            "评分": _number(detail_sheet.cell(row_idx, detail_headers["评分"]).value),
            "评价ID": _plain(detail_sheet.cell(row_idx, detail_headers["评价ID"]).value),
            "原始行号": _number(detail_sheet.cell(row_idx, detail_headers["原始行号"]).value),
            "评价原文": _plain(detail_sheet.cell(row_idx, detail_headers["原始评价内容"]).value),
            "句子序号": 1, "大类": _plain(detail_sheet.cell(row_idx, detail_headers["大类"]).value),
            "主题": theme, "对象": theme, "极性": "差评", "命中对象": theme, "情感证据": evidence,
            "语义说明": "沿用同月评价分析已确认的期间限定主题", "置信状态": "客户确认口径",
            "评价原句": _plain(detail_sheet.cell(row_idx, detail_headers["评价原句"]).value),
            "期间限定": True, "规则来源": baseline_path.name, "高亮词": [evidence] if evidence else [],
        })

    if not topic_rows or not store_rows or not limited_overall or not limited_store:
        raise ValueError("同月基线中的甲店期间限定数据不完整，拒绝静默生成空表")

    count_fields = ("好评", "中立", "差评", "评价数")
    overall_by_theme = {str(row["主题"]): row for row in limited_overall}
    for row in topic_rows:
        period_row = overall_by_theme.get(str(row["主题"]))
        if not period_row or any(row[field] != period_row[field] for field in count_fields):
            raise ValueError(f"期间限定品牌汇总与期间限定表不一致：{row['主题']}")
        row["典型好评"] = period_row["典型好评"]
        row["典型差评"] = period_row["典型差评"]

    store_by_key = {(str(row["门店"]), str(row["主题"])): row for row in store_rows}
    limited_store_by_key = {(str(row["门店"]), str(row["主题"])): row for row in limited_store}
    if store_by_key.keys() != limited_store_by_key.keys():
        raise ValueError("期间限定门店集合与甲店主题汇总不一致")
    for key, row in store_by_key.items():
        period_row = limited_store_by_key[key]
        if any(row[field] != period_row[field] for field in count_fields):
            raise ValueError(f"期间限定门店统计不一致：{key[0]} / {key[1]}")

    expected_negative = sum(int(row["差评"]) for row in topic_rows)
    if len(detail_rows) != expected_negative:
        raise ValueError(f"期间限定差评明细数量不一致：汇总={expected_negative}，明细={len(detail_rows)}")

    topic_keys = {(row["品牌"], row["大类"], row["主题"]) for row in topic_rows}
    result["brand_summary"] = [
        row for row in result.get("brand_summary", [])
        if (row.get("品牌"), row.get("大类"), row.get("主题")) not in topic_keys
    ] + topic_rows
    store_keys = {(row["品牌"], row["门店"], row["大类"], row["主题"]) for row in store_rows}
    result["store_summary"] = [
        row for row in result.get("store_summary", [])
        if (row.get("品牌"), row.get("门店"), row.get("大类"), row.get("主题")) not in store_keys
    ] + store_rows
    detail_keys = {(row["品牌"], row["评价ID"], row["大类"], row["主题"]) for row in detail_rows}
    result["negative_details"] = [
        row for row in result.get("negative_details", [])
        if (row.get("品牌"), _plain(row.get("评价ID")), row.get("大类"), row.get("主题")) not in detail_keys
    ] + detail_rows
    result["limited_overall"] = limited_overall
    result["limited_store"] = limited_store
    result["meta"]["limited_baseline"] = baseline_path.name


def analyse(reviews: list[dict[str, object]], meat_rules: list[dict[str, object]]) -> dict[str, object]:
    configs = taxonomy(meat_rules)
    by_brand: dict[str, list[dict[str, object]]] = defaultdict(list)
    for config in configs:
        by_brand[str(config["品牌"])].append(config)
    records: list[dict[str, object]] = []
    classified_review_ids: dict[str, set[str]] = defaultdict(set)
    for review in reviews:
        review_date = parse_review_date(review["评价时间"])
        for sentence_no, sentence in enumerate(split_sentences(str(review["评价原文"])), 1):
            matches: list[dict[str, object]] = []
            for config in by_brand.get(str(review["品牌"]), []):
                if not active_for_review(config, review_date):
                    continue
                hits = alias_hits(config["别名"], sentence)
                anchors = config.get("对象锚点") or []
                if hits and anchors:
                    anchor_matches = alias_hits(anchors, sentence)
                    if not anchor_matches or not anchors_near_hits(sentence, hits, anchor_matches):
                        continue
                if hits:
                    matches.append({"配置": config, "命中": hits})
            for match in select_matches(matches):
                config = match["配置"]
                hits = match["命中"]
                context = context_for_hits(sentence, hits)
                extra_negative = [item[0] for item in hits] if config["问题词规则"] else []
                label, evidence, semantic_rule = classify_context(
                    context,
                    extra_negative,
                    str(config["大类"]),
                    str(config["主题"]),
                    config.get("对象锚点") or config.get("别名") or [],
                )
                score_label = "好评" if float(review["评分"]) >= 4 else "差评"
                confidence = "文本语义"
                if label in {"好评", "差评"} and label != score_label:
                    confidence = "文本语义/星级冲突"
                records.append({
                    **review,
                    "句子序号": sentence_no,
                    "大类": config["大类"],
                    "主题": config["主题"],
                    "对象": config["对象"],
                    "极性": label,
                    "命中对象": "、".join(dict.fromkeys(item[0] for item in hits)),
                    "情感证据": evidence,
                    "语义说明": semantic_rule,
                    "置信状态": confidence,
                    "评价原句": context,
                    "期间限定": bool(config["期间限定"]),
                    "规则来源": config["来源"],
                })
                classified_review_ids[str(review["品牌"])].add(str(review["评价ID"]))
    review_topics = aggregate_review_topics(records)
    negative_details = [row for row in review_topics if row["极性"] == "差评"]
    brand_summary = summarise(review_topics, ["品牌", "大类", "主题"])
    store_summary = summarise(review_topics, ["品牌", "门店", "大类", "主题"])
    limited_rows = [row for row in review_topics if row["品牌"] == "示例甲店" and row["期间限定"]]
    limited_overall = summarise(limited_rows, ["品牌", "主题"])
    limited_store = summarise(limited_rows, ["品牌", "门店", "主题"])
    brand_keywords = keyword_summary(reviews, configs)
    brand_counts = Counter(str(review["品牌"]) for review in reviews)
    brand_star: dict[str, dict[str, int]] = {}
    for brand in sorted(brand_counts):
        brand_reviews = [review for review in reviews if review["品牌"] == brand]
        brand_star[brand] = {
            "有效评价": len(brand_reviews),
            "好评": sum(float(review["评分"]) >= 4 for review in brand_reviews),
            "差评": sum(float(review["评分"]) < 4 for review in brand_reviews),
        }
    review_dates = [parse_review_date(review["评价时间"]) for review in reviews]
    review_dates = [item for item in review_dates if item]
    return {
        "meta": {
            "raw_count": len(reviews),
            "brand_counts": dict(brand_counts),
            "brand_star": brand_star,
            "classified_review_counts": {brand: len(ids) for brand, ids in classified_review_ids.items()},
            "review_topic_count": len(review_topics),
            "negative_detail_count": len(negative_details),
            "period_start": min(review_dates).strftime("%Y-%m-%d") if review_dates else "",
            "period_end": max(review_dates).strftime("%Y-%m-%d") if review_dates else "",
            "sync_at": "",
        },
        "brand_summary": brand_summary,
        "store_summary": store_summary,
        "limited_overall": limited_overall,
        "limited_store": limited_store,
        "brand_keywords": brand_keywords,
        "classified_review_ids": {brand: sorted(ids) for brand, ids in classified_review_ids.items()},
        "negative_details": negative_details,
        "config": configs,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--baseline-analysis", type=Path, help="同月既有评价分析，用于恢复已确认的期间限定口径")
    parser.add_argument("--meat-keywords", type=Path)
    parser.add_argument("--sync-time", help="统一数据同步时间，例如 2026-09-01 10:00")
    parser.add_argument("--output-json", required=True, type=Path)
    args = parser.parse_args()
    mapping, mapping_rows, star_values = read_mapping_and_star(args.mapping)
    reviews, raw_headers, raw_rows = load_reviews(args.input, mapping)
    meat_rules = load_meat_keyword_config(args.meat_keywords)
    result = analyse(reviews, meat_rules)
    if args.baseline_analysis:
        id_index = raw_headers.index("评价ID")
        current_review_ids = {_plain(row[id_index]) for row in raw_rows if _plain(row[id_index])}
        restore_limited_from_baseline(result, args.baseline_analysis, current_review_ids)
    topic_source = args.baseline_analysis or args.mapping
    validate_authoritative_topics(result, read_authoritative_topics(topic_source), topic_source)
    if args.sync_time:
        result["meta"]["sync_at"] = args.sync_time
    result["source"] = {"raw_headers": raw_headers, "raw_rows": raw_rows, "star_values": star_values}
    result["mapping"] = mapping_rows
    result["meat_keyword_rules"] = meat_rules
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result["meta"], ensure_ascii=False))


if __name__ == "__main__":
    main()
