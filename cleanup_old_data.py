"""
清理 2024-05-01 之前的本地数据
================================
1. 裁剪 cache/daily/*.csv 和 cache/index_daily/*.csv
2. 删除 SQLite 中旧日期数据

用法：
    python cleanup_old_data.py
"""
import sys
import sqlite3
from pathlib import Path
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent
CACHE_DIR = PROJECT_ROOT / "cache"
DAILY_DIR = CACHE_DIR / "daily"
INDEX_DIR = CACHE_DIR / "index_daily"
DB_PATH = CACHE_DIR / "alpha_radar.db"
CUTOFF = "20240501"


def trim_csv_files(directory: Path, label: str):
    if not directory.exists():
        return 0, 0
    files = list(directory.glob("*.csv"))
    print(f"[TRIM] {label}: {len(files)} 个文件")
    trimmed = 0
    removed_rows = 0
    for f in files:
        try:
            df = pd.read_csv(f, dtype={"trade_date": str})
            before = len(df)
            df = df[df["trade_date"] >= CUTOFF]
            after = len(df)
            if after == 0:
                f.unlink()
                trimmed += 1
            elif after < before:
                df.to_csv(f, index=False, encoding="utf-8-sig")
                removed_rows += (before - after)
                trimmed += 1
        except Exception as e:
            print(f"  [WARN] {f.name} 处理失败: {e}")
    print(f"  完成: 修改 {trimmed} 个文件, 删除 {removed_rows} 行")
    return trimmed, removed_rows


def clean_sqlite():
    if not DB_PATH.exists():
        print("[DB] 数据库不存在，跳过")
        return
    conn = sqlite3.connect(str(DB_PATH))
    c = conn.cursor()

    tables = [
        "daily_indicators",
        "rs_daily",
        "signals",
        "market_breadth",
        "index_summary",
        "market_macro_daily",
        "top_100_history",
    ]

    for table in tables:
        try:
            c.execute(f"SELECT COUNT(*) FROM {table}")
            before = c.fetchone()[0]
            c.execute(f"DELETE FROM {table} WHERE date < ?", (CUTOFF,))
            deleted = c.rowcount
            print(f"[DB] {table}: 删除 {deleted} 行 (原 {before} 行)")
        except Exception as e:
            print(f"  [WARN] {table} 清理失败: {e}")

    conn.commit()
    conn.execute("VACUUM")
    conn.close()


if __name__ == "__main__":
    print(f"=== 清理 {CUTOFF} 之前的数据 ===\n")
    trim_csv_files(DAILY_DIR, "个股日线缓存")
    print()
    trim_csv_files(INDEX_DIR, "指数日线缓存")
    print()
    clean_sqlite()
    print("\n=== 清理完成 ===")
