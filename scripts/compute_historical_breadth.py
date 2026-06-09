"""
AlphaRadar V1 — 历史市场宽度时序导出
======================================
从 SQLite market_breadth + index_summary 表读取已计算好的每日宽度数据，
导出 JSON + CSV 供前端绘制趋势图。

本质：模块四每日已将 width_50 / count_250y 写入 market_breadth 表，
      本脚本仅做 JOIN 查询 + 格式化导出，零重算。

输出：
  • width_50    — 50日均线上方占比（%）
  • count_250y  — 接近250日新高家数
  • index_close — 中证全指 (000985.CSI) 收盘价

用法：
    python compute_historical_breadth.py            # 导出全部历史
    python compute_historical_breadth.py 300        # 最近 300 个交易日
"""

import sys
import json
from pathlib import Path

import pandas as pd

# ── 将 src/ 加入模块搜索路径 ────────────────────────────────────────────────────
_SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from core.db import get_connection

# ── 常量 ────────────────────────────────────────────────────────────────────────
INDEX_CODE = "000985.CSI"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "exports"


def main():
    lookback = int(sys.argv[1]) if len(sys.argv) > 1 else None

    print("=" * 60)
    print("AlphaRadar V1 — 历史市场宽度时序导出 (SQL 直读)")
    print("=" * 60)

    conn = get_connection()
    try:
        # ── JOIN 查询：market_breadth + 中证全指收盘价 ──
        query = """
            SELECT mb.date, mb.width_50, mb.count_250y,
                   idx.close AS index_close
            FROM market_breadth mb
            LEFT JOIN index_summary idx
                ON mb.date = idx.date AND idx.ts_code = ?
            ORDER BY mb.date
        """
        df = pd.read_sql(query, conn, params=(INDEX_CODE,))
    finally:
        conn.close()

    if df.empty:
        print("[ERROR] market_breadth 表为空，请先运行 scan_market.py")
        return

    # ── 可选：截取最近 N 天 ──
    if lookback:
        df = df.tail(lookback)

    # ── 日期格式化 ──
    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d").dt.strftime("%Y-%m-%d")

    print(f"  日期范围: {df['date'].iloc[0]} ~ {df['date'].iloc[-1]} ({len(df)} 个交易日)")
    print(f"  width_50  : {df['width_50'].min():.1f}% ~ {df['width_50'].max():.1f}%")
    print(f"  count_250y: {df['count_250y'].min()} ~ {df['count_250y'].max()}")

    # ── JSON 导出 ──
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    records = df.to_dict(orient="records")
    json_path = OUTPUT_DIR / "historical_breadth.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)

    # ── CSV 导出 ──
    csv_path = OUTPUT_DIR / "historical_breadth.csv"
    df.to_csv(csv_path, index=False, encoding="utf-8-sig")

    print(f"\n{'='*60}")
    print(f"[DONE] 历史宽度时间序列已导出")
    print(f"  JSON: {json_path}")
    print(f"  CSV:  {csv_path}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
