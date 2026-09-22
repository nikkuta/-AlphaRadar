"""
AlphaRadar AI 概念标签生成 - 20 只样本测试
============================================
用 DeepSeek 给 20 只股票打概念标签，写入 SQLite 并导出 CSV 供人工验证。

用法:
    python scripts/tag_20_stocks_sample.py

输出:
    - SQLite: stock_concept_tags 表
    - CSV: exports/concept_tags_sample_YYYYMMDD_HHMMSS.csv
"""

import sys
import csv
import json
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "config"))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import tushare as ts
from settings import TUSHARE_TOKEN
from core.db import get_connection, init_db
from ai.concept_tagger import tag_stock


def get_sample_stocks(n: int = 20) -> list[dict]:
    """从 Tushare 获取样本股票。"""
    ts.set_token(TUSHARE_TOKEN)
    pro = ts.pro_api()

    # 获取 A 股基础信息，排除 ST、退市、B 股
    df = pro.stock_basic(
        exchange="",
        list_status="L",
        fields="ts_code,name,industry",
    )
    if df is None or df.empty:
        return []

    # 过滤：排除 ST、*ST、退、B 股
    df = df[
        ~df["name"].str.contains("ST|退|B", na=False)
        & df["ts_code"].str.endswith((".SH", ".SZ"))
    ]

    # 优先选近期可能有概念的股票：行业非空、名称有科技感的
    # 简单策略：先选有行业的，再随机采样
    df = df[df["industry"].notna() & (df["industry"] != "")]

    # 为了样本多样性，按行业分组后每组取 1-2 只
    selected = []
    for industry, group in df.groupby("industry"):
        sample = group.head(2)
        selected.extend(sample.to_dict("records"))
        if len(selected) >= n * 2:
            break

    # 最终取前 n 只
    return selected[:n]


def save_tags_to_sqlite(stock_tags: list[dict]) -> None:
    """将标签写入 stock_concept_tags 表。"""
    conn = get_connection()
    generated_at = datetime.now().isoformat()
    count = 0

    for item in stock_tags:
        ts_code = item["ts_code"]
        name = item["name"]
        tags = item.get("tags", [])

        if not tags:
            # 兜底标签
            tags = [{"tag": "其他/无明确概念", "confidence": 0.3, "reason": "AI未识别出明确概念"}]

        for t in tags:
            conn.execute(
                """
                INSERT OR REPLACE INTO stock_concept_tags
                (ts_code, name, tag, raw_tag, confidence, source, generated_at, version, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts_code,
                    name,
                    t["tag"],
                    t["tag"],
                    t["confidence"],
                    "ai",
                    generated_at,
                    1,
                    t.get("reason", ""),
                ),
            )
            count += 1

    conn.commit()
    conn.close()
    print(f"[SAMPLE] Saved {count} tags to SQLite")


def export_to_csv(stock_tags: list[dict]) -> str:
    """导出标签到 CSV。"""
    export_dir = PROJECT_ROOT / "exports"
    export_dir.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = export_dir / f"concept_tags_sample_{timestamp}.csv"

    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["ts_code", "name", "tag", "confidence", "reason"])
        for item in stock_tags:
            ts_code = item["ts_code"]
            name = item["name"]
            tags = item.get("tags", [])
            if not tags:
                tags = [{"tag": "其他/无明确概念", "confidence": 0.3, "reason": "AI未识别出明确概念"}]
            for t in tags:
                writer.writerow([
                    ts_code,
                    name,
                    t["tag"],
                    f"{t['confidence']:.2f}",
                    t.get("reason", ""),
                ])

    print(f"[SAMPLE] Exported to {csv_path}")
    return str(csv_path)


def main():
    print("[SAMPLE] Initializing database...")
    init_db()
    print("[SAMPLE] Fetching 20 sample stocks from Tushare...")
    stocks = get_sample_stocks(20)
    if not stocks:
        print("[SAMPLE] Failed to fetch stocks")
        return

    print(f"[SAMPLE] Fetched {len(stocks)} stocks")

    stock_tags = []
    for i, stock in enumerate(stocks, 1):
        ts_code = stock["ts_code"]
        name = stock["name"]
        industry = stock.get("industry", "")
        print(f"[SAMPLE] {i}/{len(stocks)} Tagging {ts_code} {name}...")

        try:
            tags = tag_stock(ts_code, name, industry)
            print(f"[SAMPLE]   -> {len(tags)} tags: {[t['tag'] for t in tags]}")
            stock_tags.append({"ts_code": ts_code, "name": name, "tags": tags})
        except Exception as e:
            print(f"[SAMPLE] ERROR {ts_code}: {e}")
            stock_tags.append({"ts_code": ts_code, "name": name, "tags": []})

    save_tags_to_sqlite(stock_tags)
    csv_path = export_to_csv(stock_tags)

    print(f"\n[SAMPLE] Done. CSV: {csv_path}")
    print("[SAMPLE] Please open the CSV and review the tags manually.")


if __name__ == "__main__":
    main()
