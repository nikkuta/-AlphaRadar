"""
AlphaRadar V3.16 — 本地历史数据查询
==========================================
从本地 SQLite 查询指定日期的复盘数据，输出到控制台或生成临时 HTML。

用法:
    python scripts/query_history.py 20260811
    python scripts/query_history.py 20260811 --html
"""

import sys
import json
import argparse
import subprocess
import webbrowser
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection, init_db  # noqa: E402
from scripts.send_report import build_report_data  # noqa: E402
from scripts.generate_report_html import generate_html  # noqa: E402


def _format_number(num: float | int | None, decimals: int = 0) -> str:
    if num is None:
        return "—"
    if isinstance(num, float):
        return f"{num:.{decimals}f}"
    return str(num)


def _format_amount(amount_yi: float | None) -> str:
    if amount_yi is None:
        return "—"
    if amount_yi >= 10000:
        return f"{amount_yi / 10000:.2f}万亿"
    return f"{amount_yi:.0f}亿"


def print_text_report(date: str, data: dict) -> None:
    """在控制台打印文本格式的复盘报告。"""
    print(f"\n{'='*60}")
    print(f"  AlphaRadar 历史复盘 — {date}")
    print(f"{'='*60}\n")

    print("【大盘】")
    print(data.get("market", "无数据"))
    print()

    print("【主线】")
    print(data.get("theme", "无数据"))
    print()

    print("【选股】")
    print(data.get("signals", "无数据"))
    print()

    print("【大V动态】")
    print(data.get("xueqiu", "无数据"))
    print()

    print(f"{'='*60}")
    print(f"  查询完成: {date}")
    print(f"{'='*60}\n")


def main():
    parser = argparse.ArgumentParser(description="AlphaRadar 本地历史数据查询")
    parser.add_argument("date", help="交易日期 YYYYMMDD")
    parser.add_argument("--html", action="store_true", help="生成临时 HTML 并自动打开浏览器")
    args = parser.parse_args()

    date = args.date
    if len(date) != 8 or not date.isdigit():
        print(f"[ERROR] 日期格式错误: {date}，应为 YYYYMMDD")
        sys.exit(1)

    # 检查该日期是否有数据
    init_db()
    conn = get_connection()
    try:
        has_data = conn.execute(
            "SELECT COUNT(*) FROM market_macro_daily WHERE date = ?", (date,)
        ).fetchone()[0]
        if has_data == 0:
            # 检查是否为交易日
            has_breadth = conn.execute(
                "SELECT COUNT(*) FROM market_breadth WHERE date = ?", (date,)
            ).fetchone()[0]
            if has_breadth == 0:
                print(f"[QUERY] {date} 无数据（可能非交易日或管线未运行）")
                sys.exit(0)
    finally:
        conn.close()

    # 组装数据
    print(f"[QUERY] 查询 {date} 复盘数据...")
    report_data = build_report_data(date)

    if args.html:
        # 生成临时 HTML 并打开
        try:
            out_file = generate_html(date, output_dir="reports")
            print(f"[QUERY] [OK] 已生成: {out_file}")
            webbrowser.open(f"file://{out_file}")
        except Exception as e:
            print(f"[QUERY] [ERROR] 生成 HTML 失败: {e}")
            sys.exit(1)
    else:
        # 控制台输出文本
        print_text_report(date, report_data)


if __name__ == "__main__":
    main()
