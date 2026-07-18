"""
AlphaRadar V3.13 — 信号池 AI 总结 CLI
======================================
生成指定日期的信号池 AI 总结并写入 SQLite。

用法:
    python scripts/signal_pool_summary.py 20260703
    python scripts/signal_pool_summary.py 20260703 --dry
    python scripts/signal_pool_summary.py 20260703 --lookback 5
"""
import sys
import os
import io
import json
import argparse
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from core.db import DB_PATH, get_connection, upsert_signal_pool_summary, init_db  # noqa: E402


def run_signal_pool_summary(date: str = None, lookback_days: int = 5, dry_run: bool = False) -> bool:
    """生成并保存信号池 AI 总结。"""
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    # 确保表已创建（兼容已有数据库）
    init_db()

    print(f"\n{'='*60}")
    print(f"[SIGNAL_POOL_SUMMARY] V3.13 信号池 AI 总结")
    print(f"[SIGNAL_POOL_SUMMARY] 日期: {date} | 回看: {lookback_days} 个交易日")
    print(f"{'='*60}\n")

    db_path = Path(DB_PATH)
    if not db_path.exists():
        print(f"[ERROR] 数据库不存在: {db_path}")
        return False

    # 提前检查是否有信号数据：0 只信号是正常的无选股结果，不应视为失败
    conn_check = get_connection()
    try:
        signal_count = conn_check.execute(
            "SELECT COUNT(*) FROM signals WHERE date = ? AND strategy = 'MomentumCoarseFilter'", (date,)
        ).fetchone()[0]
    finally:
        conn_check.close()

    if signal_count == 0:
        print(f"[OK] {date} 无信号数据，无需生成信号池总结")
        return True

    from ai.signal_pool_summarizer import summarize_signal_pool

    result = summarize_signal_pool(trade_date=date, lookback_days=lookback_days)
    if not result:
        print(f"[WARN] 未能生成 {date} 的总结")
        return False

    print(f"\n[SIGNAL_POOL_SUMMARY] 生成总结:\n{result['summary']}\n")
    clusters = json.loads(result.get("clusters", "[]"))
    if clusters:
        print(f"[SIGNAL_POOL_SUMMARY] 概念簇 ({len(clusters)}):")
        for c in clusters:
            merged = ", ".join(c.get("merged_concepts", []))
            stocks = ", ".join(c.get("stocks", []))
            print(f"  - {c.get('name', '')}")
            if merged:
                print(f"    合并概念: {merged}")
            if stocks:
                print(f"    代表股: {stocks}")
            print(f"    {c.get('trend', '')}")

    if dry_run:
        print("\n[DRY-RUN] 未写入数据库")
        return True

    conn = get_connection()
    try:
        upsert_signal_pool_summary(conn, result)
        conn.commit()
        print(f"\n[OK] 已写入 signal_pool_summaries: {date}")
        return True
    except Exception as e:
        print(f"\n[ERROR] 写入数据库失败: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="信号池 AI 总结")
    parser.add_argument("date", nargs="?", help="目标日期，如 20260703；默认今天")
    parser.add_argument("--lookback", type=int, default=5, help="回看交易日数，默认 5")
    parser.add_argument("--dry", action="store_true", help="干跑模式，只打印不写入")
    args = parser.parse_args()

    date = args.date
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    success = run_signal_pool_summary(date=date, lookback_days=args.lookback, dry_run=args.dry)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
