"""
AlphaRadar V3.13 — AI 概念聚类脚本
==================================
单独复用 src/ai/concept_tagger.py，为每日信号生成 AI 市场概念标签。
不打分、不参与三维权重，仅作为表格"概念"列的数据源。

用法:
    python scripts/concept_only.py 20260703
    python scripts/concept_only.py 20260703 --dry
"""
import sys
import os
import io
import json
import sqlite3
import time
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
    # 只取 tag 文本，用 / 分隔；最多取前 4 个避免表格过长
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


def run_concept_only(date: str = None, dry_run: bool = False) -> bool:
    """对指定日期的 signals 执行 AI 概念聚类。"""
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    print(f"\n{'='*60}")
    print(f"[CONCEPT-ONLY] V3.13 AI 概念聚类")
    print(f"[CONCEPT-ONLY] 日期: {date}")
    print(f"{'='*60}\n")

    db_path = Path(DB_PATH)
    if not db_path.exists():
        print(f"[ERROR] 数据库不存在: {db_path}")
        return False

    conn = get_connection()
    conn.row_factory = sqlite3.Row

    try:
        rows = conn.execute(
            "SELECT ts_code, name, industry, scoring_json FROM signals WHERE date = ? AND strategy = 'MomentumCoarseFilter' ORDER BY ts_code",
            (date,),
        ).fetchall()

        if not rows:
            print(f"[WARN] {date} 无信号记录")
            return True

        signals = [dict(r) for r in rows]
        print(f"[CONCEPT-ONLY] 读取到 {len(signals)} 条信号记录")

        # 批量调用概念标签生成
        print("[CONCEPT-ONLY] 批量生成 AI 概念标签...")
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

                processed += 1
                print(f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {stock_name} 概念={concepts_text or '—'}")

            except Exception as e:
                errors += 1
                print(f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {stock_name} ERROR: {e}")
                import traceback
                traceback.print_exc()

        if not dry_run and processed > 0:
            conn.commit()

        print(f"\n{'='*60}")
        print(f"[CONCEPT-ONLY] 完成")
        print(f"  成功: {processed} | 失败: {errors} | 总计: {len(signals)}")
        print(f"{'='*60}\n")

        return errors == 0

    finally:
        conn.close()


if __name__ == "__main__":
    args = sys.argv[1:]
    date = None
    dry_run = "--dry" in args

    for a in args:
        if len(a) == 8 and a.isdigit():
            date = a
            break

    success = run_concept_only(date=date, dry_run=dry_run)
    sys.exit(0 if success else 1)
