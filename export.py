"""
AlphaRadar V1 — CSV 导出工具
==============================
将 SQLite 数据表导出为 CSV，方便 Excel 查看。

用法：
    python export.py                          # 导出所有表最新数据
    python export.py signals                  # 导出 signals 表全部
    python export.py signals 20260606         # 导出 signals 指定日期
    python export.py market_breadth           # 导出市场温度计
    python export.py sector_strength 20260606 # 导出板块强度
"""

import sys
from pathlib import Path

# 将 src/ 加入搜索路径
_SRC_DIR = str(Path(__file__).resolve().parent / "alpha_radar_backend" / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import pandas as pd
from db import get_connection, DB_PATH

# 可导出的表
TABLES = ["market_breadth", "sector_strength", "signals", "index_summary"]


def export_table(table_name: str, date: str = None, output_dir: str = "exports"):
    """导出指定表为 CSV。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    conn = get_connection()
    try:
        query = f"SELECT * FROM {table_name}"
        params = []
        if date:
            query += " WHERE date = ?"
            params.append(date)
        query += " ORDER BY date DESC"
        df = pd.read_sql(query, conn, params=params)
    finally:
        conn.close()

    if df.empty:
        print(f"[WARN] {table_name} 无数据可导出")
        return None

    suffix = date or "all"
    path = out_dir / f"{table_name}_{suffix}.csv"
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print(f"[EXPORT] {table_name} -> {path} ({len(df)} rows)")
    return path


def main():
    table = sys.argv[1] if len(sys.argv) > 1 else None
    date = sys.argv[2] if len(sys.argv) > 2 else None

    if not DB_PATH.exists():
        print(f"[ERROR] 数据库不存在: {DB_PATH}")
        print("请先运行 scan_market.py 生成数据。")
        return

    if table and table in TABLES:
        export_table(table, date)
    elif table:
        print(f"[ERROR] 未知表: {table}")
        print(f"可用表: {TABLES}")
    else:
        # 导出全部
        for t in TABLES:
            export_table(t, date)


if __name__ == "__main__":
    main()
