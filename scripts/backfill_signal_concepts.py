"""
AlphaRadar V3.13 — 历史信号 AI 概念补打脚本
==============================================
为指定日期范围内的 signals 补打/覆盖 AI 概念标签。
用途：信号池 AI 总结需要近 5 天概念数据，而 20250626–20250702 未跑 concept_only。

用法:
    python scripts/backfill_signal_concepts.py 20250626 20250702
    python scripts/backfill_signal_concepts.py 20250626 20250702 --dry

说明:
    - 只对 signals 表中已有记录的日期进行处理
    - 20250703 默认跳过（已存在且不覆盖）
    - 其他日期若已有概念，覆盖重写
    - 调用 src/ai/concept_tagger.py，和 0703 的生成方式一致
"""
import sys
import os
import io
import json
import sqlite3
import time
import argparse
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from core.db import DB_PATH, get_connection  # noqa: E402

# API 限流
RATE_LIMIT_SLEEP = 0.5

# 默认不覆盖的日期（已手工确认生成完毕）
DEFAULT_SKIP_DATES = {"20250703"}


def _execute_with_retry(
    conn: sqlite3.Connection,
    sql: str,
    parameters: tuple,
    max_retries: int = 5,
    base_delay: float = 0.5,
) -> None:
    """执行单条 SQL，遇到 database is locked 时指数退避重试。"""
    for attempt in range(max_retries):
        try:
            conn.execute(sql, parameters)
            return
        except sqlite3.OperationalError as e:
            if "database is locked" in str(e) and attempt < max_retries - 1:
                delay = base_delay * (2 ** attempt)
                print(f"  [WARN] DB locked, retry {attempt + 1}/{max_retries} after {delay:.1f}s")
                time.sleep(delay)
            else:
                raise


def _format_concepts(tags: List[Dict[str, Any]]) -> str:
    """把标签对象列表格式化为前端展示字符串。"""
    if not tags:
        return ""
    names = [str(t.get("tag", "")).strip() for t in tags if str(t.get("tag", "")).strip()]
    return " / ".join(names[:4])


def _update_scoring_json(scoring_json: str, ai_concepts: List[Dict[str, Any]]) -> str:
    """在现有 scoring_json 中写入 ai_concepts，保留其他字段。"""
    data = {}
    if scoring_json:
        try:
            data = json.loads(scoring_json)
        except Exception:
            pass
    if "scoring_engine" not in data or not isinstance(data["scoring_engine"], dict):
        data["scoring_engine"] = {}
    data["scoring_engine"]["ai_concepts"] = ai_concepts
    data["scoring_engine"]["ai_concepts_text"] = _format_concepts(ai_concepts)
    return json.dumps(data, ensure_ascii=False)


def _get_signal_dates(conn: sqlite3.Connection, start_date: str, end_date: str, skip_dates: set) -> List[str]:
    """获取指定范围内有 signals 的日期列表，升序。"""
    rows = conn.execute(
        "SELECT DISTINCT date FROM signals WHERE date >= ? AND date <= ? ORDER BY date",
        (start_date, end_date),
    ).fetchall()
    dates = [r[0] for r in rows]
    filtered = [d for d in dates if d not in skip_dates]
    skipped = [d for d in dates if d in skip_dates]
    if skipped:
        print(f"[BACKFILL] 跳过日期（已确认不覆盖）: {', '.join(skipped)}")
    return filtered


def _backfill_date(conn: sqlite3.Connection, date: str, dry_run: bool = False) -> Dict[str, int]:
    """补打单日的 AI 概念。"""
    print(f"\n[BACKFILL] ======== 处理 {date} ========")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT ts_code, name, industry, scoring_json FROM signals WHERE date = ? ORDER BY ts_code",
        (date,),
    ).fetchall()
    signals = [dict(r) for r in rows]
    print(f"[BACKFILL] {date} 共 {len(signals)} 条信号")

    if not signals:
        return {"processed": 0, "errors": 0}

    from ai.concept_tagger import tag_stocks_batch

    stocks_for_tagging = [
        {"ts_code": s["ts_code"], "name": s["name"], "industry": s["industry"] or ""}
        for s in signals
    ]
    tagged = tag_stocks_batch(stocks_for_tagging, sleep_seconds=RATE_LIMIT_SLEEP)
    tag_map = {item["ts_code"]: item.get("tags", []) for item in tagged}

    processed = 0
    errors = 0
    for i, sig in enumerate(signals, 1):
        ts_code = sig.get("ts_code", "")
        stock_name = sig.get("name", "")
        pct = round(i / len(signals) * 100, 1)
        try:
            tags = tag_map.get(ts_code, []) or []
            new_scoring_json = _update_scoring_json(sig.get("scoring_json") or "{}", tags)
            concepts_text = _format_concepts(tags)

            if not dry_run:
                _execute_with_retry(
                    conn,
                    "UPDATE signals SET scoring_json = ? WHERE date = ? AND ts_code = ?",
                    (new_scoring_json, date, ts_code),
                )
                conn.commit()

            processed += 1
            print(f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {stock_name} 概念={concepts_text or '—'}")
        except Exception as e:
            errors += 1
            print(f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {stock_name} ERROR: {e}")
            import traceback
            traceback.print_exc()

    print(f"[BACKFILL] {date} 完成: 成功 {processed} | 失败 {errors}")
    return {"processed": processed, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description="历史信号 AI 概念补打")
    parser.add_argument("start_date", help="起始日期，如 20250626")
    parser.add_argument("end_date", help="结束日期，如 20250702")
    parser.add_argument("--dry", action="store_true", help="干跑模式，只打印不写入")
    parser.add_argument("--skip-dates", nargs="+", default=[], help="额外跳过的日期列表")
    args = parser.parse_args()

    start_date = args.start_date
    end_date = args.end_date
    dry_run = args.dry
    skip_dates = DEFAULT_SKIP_DATES | set(args.skip_dates)

    db_path = Path(DB_PATH)
    if not db_path.exists():
        print(f"[ERROR] 数据库不存在: {db_path}")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"[BACKFILL] 历史信号 AI 概念补打")
    print(f"[BACKFILL] 范围: {start_date} ~ {end_date}")
    print(f"[BACKFILL] 干跑: {dry_run}")
    print(f"{'='*60}\n")

    conn = get_connection()
    try:
        dates = _get_signal_dates(conn, start_date, end_date, skip_dates)
        if not dates:
            print("[BACKFILL] 无需要处理的日期")
            sys.exit(0)

        print(f"[BACKFILL] 待处理日期: {', '.join(dates)}")
        total_processed = 0
        total_errors = 0
        for date in dates:
            res = _backfill_date(conn, date, dry_run=dry_run)
            total_processed += res["processed"]
            total_errors += res["errors"]

        print(f"\n{'='*60}")
        print(f"[BACKFILL] 全部完成")
        print(f"  处理日期: {len(dates)}")
        print(f"  成功: {total_processed} | 失败: {total_errors}")
        print(f"{'='*60}\n")

        sys.exit(1 if total_errors > 0 else 0)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
