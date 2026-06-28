"""
东财行业分类导入脚本
========================
只读取东财 Excel 中的行业分类，写入 stock_industries 表。
不导入概念标签。

用法:
    python scripts/import_eastmoney_industries.py
    python scripts/import_eastmoney_industries.py --excel "C:/Users/.../xxx.xlsx"
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT / "config") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "config"))
if str(_PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from core.db import get_connection, init_db

DEFAULT_EXCEL_PATH = Path(r"C:\Users\yang\Desktop\股票和概念和行业板块.xlsx")


def code_to_ts_code(code: str | int) -> Optional[str]:
    s = str(int(code)).zfill(6)
    if not s.isdigit() or len(s) != 6:
        return None
    first = s[0]
    if first in ("0", "3"):
        return f"{s}.SZ"
    if first == "6":
        return f"{s}.SH"
    if first in ("4", "8", "9"):
        return f"{s}.BJ"
    return None


def parse_industry(industry_text: str) -> tuple[str, str, str, str]:
    parts = [p.strip() for p in industry_text.split("-") if p.strip()]
    l1 = parts[0] if len(parts) > 0 else ""
    l2 = parts[1] if len(parts) > 1 else ""
    l3 = parts[2] if len(parts) > 2 else ""
    return l1, l2, l3, industry_text.strip()


def import_industries(excel_path: Path, dry_run: bool = False, source: str = "eastmoney") -> dict:
    print(f"[INDUSTRY] Reading Excel: {excel_path}")
    df = pd.read_excel(excel_path)
    df.columns = ["code", "name", "concepts", "industry"]

    df["code"] = df["code"].astype(str).str.strip().str.zfill(6)
    df["name"] = df["name"].astype(str).str.strip()
    df["industry"] = df["industry"].fillna("").astype(str)
    df["ts_code"] = df["code"].apply(code_to_ts_code)
    df = df.dropna(subset=["ts_code"])

    records = []
    updated_at = datetime.now().isoformat(timespec="seconds")
    for _, row in df.iterrows():
        l1, l2, l3, full = parse_industry(row["industry"])
        records.append({
            "ts_code": row["ts_code"],
            "name": row["name"],
            "industry_l1": l1,
            "industry_l2": l2,
            "industry_l3": l3,
            "industry_full": full,
            "source": source,
            "updated_at": updated_at,
        })

    print(f"[INDUSTRY] Total stocks: {len(records)}")

    if dry_run:
        print("[INDUSTRY] Dry run mode, skipping database write.")
        return {"total_stocks": len(records), "total_records": len(records)}

    print("[INDUSTRY] Writing to SQLite")
    init_db()
    conn = get_connection()
    try:
        cursor = conn.execute("DELETE FROM stock_industries WHERE source = ?", (source,))
        print(f"[INDUSTRY] Deleted {cursor.rowcount} old records")
        conn.executemany(
            """
            INSERT OR REPLACE INTO stock_industries
                (ts_code, name, industry_l1, industry_l2, industry_l3, industry_full, source, updated_at)
            VALUES
                (:ts_code, :name, :industry_l1, :industry_l2, :industry_l3, :industry_full, :source, :updated_at)
            """,
            records,
        )
        conn.commit()
        print(f"[INDUSTRY] Inserted {len(records)} records")
    finally:
        conn.close()

    return {"total_stocks": len(records), "total_records": len(records)}


def main():
    parser = argparse.ArgumentParser(description="Import Eastmoney industry data into SQLite")
    parser.add_argument("--excel", type=Path, default=DEFAULT_EXCEL_PATH, help="东财 Excel 路径")
    parser.add_argument("--dry-run", action="store_true", help="仅预览，不写入数据库")
    args = parser.parse_args()

    import_industries(excel_path=args.excel, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
