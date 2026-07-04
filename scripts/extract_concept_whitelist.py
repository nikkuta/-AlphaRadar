#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 ai_radar_reports + signals 提取概念白名单种子。

由于 DB 中部分中文字段存在编码损坏，本脚本会：
1. 尝试从 ai_radar_reports.theme_clusters 的 cluster_name 提取概念
2. 尝试从 signals.scoring_json 的 theme_concept 提取概念
3. 与内置的 A 股常用概念种子白名单合并
4. 输出 config/concept_whitelist.json 供人工审阅

用法:
    python scripts/extract_concept_whitelist.py
    python scripts/extract_concept_whitelist.py --output config/concept_whitelist.json
"""

import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import List, Set

# ── 路径注入 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.core.db import DB_PATH

# ── 内置种子白名单（A 股常见市场概念）──────────────────────────────────────────
# 当 DB 提取失败或不足时，用这份列表兜底。后续可由用户增删。
SEED_CONCEPTS: List[str] = [
    # AI 算力 / 硬件
    "CPO",
    "光模块",
    "光通信",
    "AI算力",
    "算力芯片",
    "算力租赁",
    "液冷服务器",
    "铜连接",
    "高速铜缆",
    "PCB",
    "覆铜板",
    "服务器",
    "数据中心",
    "云计算",
    "边缘计算",

    # 半导体
    "半导体设备",
    "半导体材料",
    "存储芯片",
    "HBM",
    "先进封装",
    "Chiplet",
    "光刻机",
    "光刻胶",
    "EDA",
    "国产替代",
    "晶圆代工",
    "封测",
    "功率半导体",
    "第三代半导体",
    "碳化硅",
    "氮化镓",

    # 前沿材料 / 新能源
    "玻璃基板",
    "固态电池",
    "锂电池",
    "钠电池",
    "钙钛矿",
    "碳纤维",
    "稀土永磁",
    "超导",

    # 智能制造 / 汽车
    "机器人",
    "人形机器人",
    "工业母机",
    "减速器",
    "电机",
    "汽车零部件",
    "智能驾驶",
    "无人驾驶",
    "激光雷达",
    "飞行汽车",
    "低空经济",
    "充电桩",
    "换电",

    # 医药 / 消费
    "创新药",
    "CXO",
    "中药",
    "减肥药",
    "医疗器械",
    "白酒",
    "食品饮料",
    "免税",
    "医美",
    "宠物经济",

    # 周期 / 能源
    "黄金",
    "铜",
    "铝",
    "稀土",
    "煤炭",
    "电力",
    "核电",
    "光伏",
    "风电",
    "储能",
    "氢能源",
    "电网设备",
    "特高压",

    # 科技 / 通信
    "信创",
    "数据要素",
    "网络安全",
    "卫星互联网",
    "6G",
    "5G",
    "消费电子",
    "苹果产业链",
    "华为产业链",
    "小米产业链",
    "折叠屏",
    "MR头显",
    "AIGC",
    "ChatGPT",
    "大模型",
    "多模态",

    # 金融 / 政策
    "券商",
    "银行",
    "保险",
    "中特估",
    "国企改革",
    "央企改革",
    "高股息",
    "红利",
    "地产链",
    "基建",
    "一带一路",
]


# ── 文本清洗工具 ──────────────────────────────────────────────────────────────

def is_garbled(text: str) -> bool:
    """检测文本是否包含 Unicode 替换字符或严重乱码。"""
    if not text:
        return True
    # U+FFFD 是替换字符，说明原始编码已丢失
    if "\ufffd" in text:
        return True
    # 如果文本里一个中文字符都没有，且不是纯英文概念，也视为无效
    if not re.search(r"[\u4e00-\u9fff]", text) and not re.match(r"^[A-Za-z0-9\s\-/]+$", text):
        return True
    return False


def clean_concept(text: str) -> str:
    """
    清洗单个概念文本：
    - 去掉前后空白
    - 去掉无意义前缀（如 "今日绝对主线："）
    - 按常见分隔符拆分为多个候选概念
    """
    if not text:
        return ""

    text = text.strip()

    # 去掉常见前缀
    prefixes = [
        "今日绝对主线：", "新主线发车：", "防守阵地：", "轮动/诱多噪音：",
        "绝对主线：", "主线：", "概念：", "主题：", "板块：",
    ]
    for p in prefixes:
        if text.startswith(p):
            text = text[len(p):].strip()

    # 去掉尾缀噪声
    text = re.sub(r"[板块概念题材主题]+$", "", text).strip()

    # 去掉尾部标点或闭合括号（如 "钨）"、"光伏）"）
    text = re.sub(r"[）)】\]]$", "", text).strip()

    return text


def is_valid_concept(text: str) -> bool:
    """严格校验一个候选概念是否可用。"""
    if not text:
        return False

    # 过短或过长都弃用
    if len(text) < 2 or len(text) > 12:
        return False

    # 必须包含中文，或是全英文/数字缩写（如 CPO、HBM、PCB）
    has_chinese = bool(re.search(r"[\u4e00-\u9fff]", text))
    is_ascii_like = bool(re.match(r"^[A-Za-z0-9\s\-]+$", text))
    if not has_chinese and not is_ascii_like:
        return False

    # 中文概念至少 3 个字（避免 "面"、"靶" 这种被截断的碎片）
    if has_chinese and len(re.findall(r"[\u4e00-\u9fff]", text)) < 3:
        return False

    # 不能全是常见停用词
    stopwords = {"概念", "板块", "题材", "主题", "行业", "产业", "概念板块", "其他"}
    if text in stopwords:
        return False

    # 不能以无意义单字结尾
    if text[-1] in "的的":
        return False

    # 不能有未闭合的括号（DB 乱码常导致 "新能源（锂电" 这种截断）
    if text.count("(") != text.count(")") or text.count("（") != text.count("）"):
        return False

    # 不能包含说明性前缀残留（如 "防守阵地（银行）"）
    if re.search(r"^(防守阵地|轮动噪音|绝对主线|新主线|今日主线)", text):
        return False

    return True


def split_concepts(text: str) -> List[str]:
    """按常见分隔符拆分概念字符串，并过滤无效项。"""
    if not text:
        return []
    # 先统一分隔符
    normalized = re.sub(r"[/\\、，；|]+", "|", text)
    parts = [clean_concept(p) for p in normalized.split("|")]
    return [p for p in parts if is_valid_concept(p)]


# ── DB 提取 ───────────────────────────────────────────────────────────────────

def extract_from_ai_radar_reports(conn: sqlite3.Connection, lookback_days: int = 30) -> Set[str]:
    """从 ai_radar_reports.theme_clusters 提取 cluster_name。"""
    concepts: Set[str] = set()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT date, theme_clusters FROM ai_radar_reports "
        "WHERE theme_clusters IS NOT NULL AND theme_clusters != '' "
        "ORDER BY date DESC LIMIT ?",
        (lookback_days,),
    )

    garbled_count = 0
    for date, raw_json in cursor.fetchall():
        try:
            data = json.loads(raw_json or "{}")
        except json.JSONDecodeError:
            continue

        clusters = data.get("clusters") or data.get("theme_clusters") or []
        if not isinstance(clusters, list):
            continue

        for cluster in clusters:
            if not isinstance(cluster, dict):
                continue
            name = cluster.get("cluster_name") or cluster.get("name") or ""
            if is_garbled(name):
                garbled_count += 1
                continue
            for concept in split_concepts(name):
                concepts.add(concept)

    if garbled_count:
        print(f"  [ai_radar_reports] 跳过 {garbled_count} 个乱码 cluster_name")

    return concepts


def extract_from_signals(conn: sqlite3.Connection, lookback_days: int = 30) -> Set[str]:
    """从 signals.scoring_json 的 theme_concept 提取概念。"""
    concepts: Set[str] = set()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT date, ts_code, scoring_json FROM signals "
        "WHERE scoring_json IS NOT NULL AND scoring_json != '' "
        "ORDER BY date DESC"
    )

    garbled_count = 0
    seen_dates: Set[str] = set()
    for date, ts_code, raw_json in cursor.fetchall():
        if len(seen_dates) >= lookback_days and date not in seen_dates:
            continue
        seen_dates.add(date)

        try:
            data = json.loads(raw_json or "{}")
        except json.JSONDecodeError:
            continue

        engine = data.get("scoring_engine") or {}
        theme_concept = engine.get("theme_concept") or ""

        if is_garbled(theme_concept):
            garbled_count += 1
            continue

        for concept in split_concepts(theme_concept):
            concepts.add(concept)

    if garbled_count:
        print(f"  [signals] 跳过 {garbled_count} 个乱码 theme_concept")

    return concepts


def extract_from_stock_industries(conn: sqlite3.Connection) -> Set[str]:
    """从 stock_industries 的 industry_l3 提取行业名（仅作参考，不直接作为概念）。"""
    concepts: Set[str] = set()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT DISTINCT industry_l3 FROM stock_industries "
            "WHERE industry_l3 IS NOT NULL AND industry_l3 != ''"
        )
        for (industry,) in cursor.fetchall():
            if is_garbled(industry):
                continue
            # 行业名通常粒度太粗，只取长度适中的
            if 2 <= len(industry) <= 10:
                concepts.add(industry)
    except sqlite3.OperationalError:
        pass
    return concepts


# ── 主流程 ────────────────────────────────────────────────────────────────────

def main() -> None:
    output_path = Path(_PROJECT_ROOT) / "config" / "concept_whitelist.json"

    if len(sys.argv) > 1 and not sys.argv[1].startswith("--"):
        output_path = Path(sys.argv[1])
    elif "--output" in sys.argv:
        idx = sys.argv.index("--output")
        if idx + 1 < len(sys.argv):
            output_path = Path(sys.argv[idx + 1])

    print(f"数据库路径: {DB_PATH}")
    print(f"输出路径: {output_path}")
    print()

    conn = sqlite3.connect(DB_PATH)

    print("正在从 ai_radar_reports 提取概念...")
    radar_concepts = extract_from_ai_radar_reports(conn, lookback_days=30)
    print(f"  提取到 {len(radar_concepts)} 个有效概念")

    print("正在从 signals 提取概念...")
    signal_concepts = extract_from_signals(conn, lookback_days=30)
    print(f"  提取到 {len(signal_concepts)} 个有效概念")

    print("正在从 stock_industries 提取行业名（参考）...")
    industry_concepts = extract_from_stock_industries(conn)
    print(f"  提取到 {len(industry_concepts)} 个有效行业名")

    conn.close()

    # 合并所有来源
    all_concepts: Set[str] = set()
    all_concepts.update(SEED_CONCEPTS)
    all_concepts.update(radar_concepts)
    all_concepts.update(signal_concepts)

    # 行业名作为 reference，不直接加入白名单（粒度太粗）
    reference_concepts = sorted(industry_concepts - all_concepts)

    # 排序：英文/缩写在前，中文按拼音长度
    def sort_key(c: str) -> tuple:
        is_ascii = 1 if c.isascii() else 0
        return (-is_ascii, len(c), c)

    whitelist = sorted(all_concepts, key=sort_key)

    # 构造输出结构
    result = {
        "version": "1.0.0-seed",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": {
            "seed_manual_count": len(SEED_CONCEPTS),
            "from_ai_radar_reports_count": len(radar_concepts),
            "from_signals_count": len(signal_concepts),
            "from_industries_reference_count": len(reference_concepts),
            "total_whitelist_count": len(whitelist),
        },
        "notes": [
            "本白名单为概念标签 MVP 初稿，需人工审阅后锁定。",
            "AI 从白名单中为股票选择标签，不再自由生成，保证稳定性。",
            "reference_industries 仅作参考，不建议直接作为概念标签。",
        ],
        "whitelist": whitelist,
        "reference_industries": reference_concepts,
        "aliases": {},  # 待人工维护：{"规范名": ["别名1", "别名2"]}
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print()
    print(f"[OK] 已生成白名单初稿：{output_path}")
    print(f"     白名单概念总数：{len(whitelist)}")
    print(f"     其中种子概念：{len(SEED_CONCEPTS)}")
    print(f"     来自 ai_radar_reports：{len(radar_concepts)}")
    print(f"     来自 signals：{len(signal_concepts)}")
    print()
    print("前 30 个概念预览：")
    for i, c in enumerate(whitelist[:30], 1):
        print(f"  {i:2d}. {c}")


if __name__ == "__main__":
    main()
