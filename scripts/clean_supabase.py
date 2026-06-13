"""清理 Supabase 中 SQLite 不存在的行 —— 使 Supabase 成为 SQLite 的精确镜像。
"""
import os, sys
from pathlib import Path
from dotenv import load_dotenv
from supabase import create_client
import sqlite3

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / "config" / ".env")
DB_PATH = PROJECT_ROOT / "cache" / "alpha_radar.db"

sb = create_client(os.environ['SUPABASE_URL'], os.environ['SUPABASE_KEY'])
conn = sqlite3.connect(str(DB_PATH))

# 表定义: (table_name, pk_columns, is_composite)
TABLES = [
    ("market_breadth",       ["date"],                        False),
    ("market_macro_daily",   ["date"],                        False),
    ("ai_radar_reports",     ["date"],                        False),
    ("signals",              ["date", "ts_code"],              True),
    ("index_summary",        ["date", "ts_code"],              True),
    ("top_100_history",      ["date", "ts_code"],              True),
    ("daily_indicators",     ["date", "ts_code"],              True),
    ("rs_daily",             ["date", "ts_code"],              True),
]

total_deleted = 0

for table, pk_cols, is_composite in TABLES:
    # 1. SQLite 主键集合
    if is_composite:
        rows = conn.execute(f"SELECT DISTINCT {', '.join(pk_cols)} FROM {table}").fetchall()
        sqlite_keys = {tuple(r) for r in rows}
    else:
        rows = conn.execute(f"SELECT DISTINCT {pk_cols[0]} FROM {table}").fetchall()
        sqlite_keys = {r[0] for r in rows}

    if not sqlite_keys:
        # SQLite 空表 → 清空 Supabase 对应表
        try:
            sb.table(table).delete().neq('date', '__IMPOSSIBLE__').execute()
            print(f"[CLEAN] {table}: SQLite 空表 → Supabase 已清空")
        except Exception as e:
            print(f"[CLEAN] {table}: 清空失败 {e}")
        continue

    # 2. Supabase 主键集合
    sb_rows = []
    try:
        result = sb.table(table).select(', '.join(pk_cols)).execute()
        sb_rows = result.data or []
    except Exception as e:
        print(f"[SKIP] {table}: Supabase 查询失败 {e}")
        continue

    if is_composite:
        sb_keys = {tuple(r[c] for c in pk_cols) for r in sb_rows}
    else:
        sb_keys = {r[pk_cols[0]] for r in sb_rows}

    # 3. 找出 Supabase 多余的行
    extra = sb_keys - sqlite_keys

    if not extra:
        print(f"[OK] {table}: 一致 ({len(sqlite_keys)} rows)")
        continue

    # 4. 逐行删除
    deleted = 0
    for key in extra:
        try:
            if is_composite:
                q = sb.table(table).delete()
                for i, col in enumerate(pk_cols):
                    q = q.eq(col, key[i])
                q.execute()
            else:
                sb.table(table).delete().eq(pk_cols[0], key).execute()
            deleted += 1
        except Exception as e:
            print(f"  [ERR] 删除 {table} {key}: {e}")

    print(f"[CLEAN] {table}: 删除 {deleted} 行 (SQLite={len(sqlite_keys)}, Supabase={len(sb_keys)})")
    total_deleted += deleted

conn.close()
print(f"\n{'='*50}")
print(f"[DONE] 总计清理: {total_deleted} 行")
