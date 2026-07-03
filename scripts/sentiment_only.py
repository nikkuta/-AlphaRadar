"""
AlphaRadar V3.13 — 轻量情绪匹配脚本
=====================================
默认管线步骤。仅保留小作文匹配与摘要能力，不打技术/宏观/情绪数字分。

用法:
    python scripts/sentiment_only.py 20260702
    python scripts/sentiment_only.py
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

# LLM 摘要限流（与 scoring_engine.py 保持一致）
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


def _build_sentiment_json(
    ts_code: str,
    stock_name: str,
    trade_date: str,
    sentiment_summary: str,
    matched_essays: List[Dict[str, Any]],
    recent_matched_essays: List[Dict[str, Any]],
    mention_count: int,
    sentiment_reason: str,
) -> Dict[str, Any]:
    """构造与 scoring_engine.py 兼容的 sentiment-only scoring_json。"""

    sentiment_breakdown = []
    total_essays = len(matched_essays)

    if mention_count > 0:
        sentiment_breakdown.append({
            "reason": f"近7日捕捉到{mention_count}篇独立私域提及",
            "points": 0,  # V3.13 不打数字分
        })
        if sentiment_summary:
            sentiment_breakdown.append({
                "reason": f"{sentiment_summary}",
                "points": None,
            })
    elif total_essays > mention_count:
        sentiment_breakdown.append({
            "reason": f"近7日无私域提及，历史关联 {total_essays} 篇小作文保留展示",
            "points": 0,
        })
        if sentiment_summary:
            sentiment_breakdown.append({
                "reason": f"{sentiment_summary}",
                "points": None,
            })
    else:
        sentiment_breakdown.append({
            "reason": "近7日无私域提及",
            "points": 0,
        })

    return {
        "ts_code": ts_code,
        "stock_name": stock_name,
        "trade_date": trade_date,
        "sentiment_summary": sentiment_summary,
        "matched_essays": matched_essays,
        "recent_matched_essays": recent_matched_essays,
        "scoring_engine": {
            "version": "3.13-sentiment-only",
            "weights": {
                "w_tech": 0.5,
                "w_macro": 0.3,
                "w_sent": 0.2,
            },
            "scores": {
                "total_score": 0,
                "tech_score": 0,
                "macro_score": 0,
                "sentiment_score": 0,
            },
            "engine_states": {
                "is_resonance_active": False,
                "resonance_strength": "none",
                "resonance_multiplier": 1.0,
            },
            "theme_concept": "",
            "structural_reasons": {
                "tech_reason": "",
                "macro_reason": "",
                "sentiment_reason": sentiment_reason,
            },
            "tech_breakdown": {
                "A_筹码与结构": {},
                "B_爆发与表态": {},
                "C_风险与阻尼": {},
                "D_趋势与动量": {},
                "_bonus_items": [],
                "_penalty_items": [],
            },
            "macro_breakdown": [],
            "sentiment_breakdown": sentiment_breakdown,
        },
    }


def run_sentiment_only(date: str = None, dry_run: bool = False) -> bool:
    """对指定日期的 signals 执行轻量情绪匹配与摘要。"""
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    print(f"\n{'='*60}")
    print(f"[SENTIMENT-ONLY] V3.13 轻量情绪匹配")
    print(f"[SENTIMENT-ONLY] 日期: {date}")
    print(f"{'='*60}\n")

    db_path = Path(DB_PATH)
    if not db_path.exists():
        print(f"[ERROR] 数据库不存在: {db_path}")
        return False

    conn = get_connection()
    conn.row_factory = sqlite3.Row

    try:
        rows = conn.execute(
            "SELECT ts_code, name FROM signals WHERE date = ? ORDER BY ts_code",
            (date,),
        ).fetchall()

        if not rows:
            print(f"[WARN] {date} 无信号记录")
            return True

        signals = [dict(r) for r in rows]
        print(f"[SENTIMENT-ONLY] 读取到 {len(signals)} 条信号记录")

        # 批量计算情绪匹配
        print("[SENTIMENT-ONLY] 批量匹配小作文...")
        from engine.sentiment_scorer import batch_compute_sentiment
        sent_batch = batch_compute_sentiment(signals, date)
        sent_hits = sum(1 for v in sent_batch.values() if v.get("mention_count", 0) > 0)
        print(f"  [SENT] 匹配: {sent_hits}/{len(signals)} 只有私域提及")

        # 导入摘要模块
        try:
            from ai.sentiment_summarizer import summarize_sentiment
        except Exception as e:
            print(f"[WARN] 摘要模块导入失败: {e}")
            summarize_sentiment = None

        processed = 0
        errors = 0

        for i, sig in enumerate(signals, 1):
            ts_code = sig.get("ts_code", "")
            stock_name = sig.get("name", "")
            pct = round(i / len(signals) * 100, 1)

            try:
                sent_result = sent_batch.get(ts_code, {
                    "score": 0,
                    "mention_count": 0,
                    "matched_essays": [],
                    "recent_matched_essays": [],
                    "reason": "近7日无私域提及",
                })

                mention_count = sent_result.get("mention_count", 0)
                matched_essays = sent_result.get("matched_essays", []) or []
                recent_matched_essays = sent_result.get("recent_matched_essays", []) or []

                # 生成摘要：优先用近7日，否则用全部
                summary_essays = recent_matched_essays or matched_essays
                sentiment_summary = ""
                if summarize_sentiment and summary_essays:
                    try:
                        sentiment_summary = summarize_sentiment(summary_essays, stock_name)
                    except Exception as e:
                        print(f"  [WARN] {ts_code} 摘要生成失败: {e}")
                        sentiment_summary = ""

                # 构造情绪原因
                total_essays = len(matched_essays)
                if sentiment_summary:
                    if mention_count == 0 and total_essays > 0:
                        sentiment_reason = f"近7日无私域发酵，历史关联 {total_essays} 篇小作文；核心逻辑：【{sentiment_summary}】"
                    else:
                        sentiment_reason = f"近7日捕捉到{mention_count}篇独立私域发酵。核心逻辑：【{sentiment_summary}】"
                else:
                    sentiment_reason = sent_result.get("reason", "近7日无私域提及")

                # 构造 scoring_json
                result = _build_sentiment_json(
                    ts_code=ts_code,
                    stock_name=stock_name,
                    trade_date=date,
                    sentiment_summary=sentiment_summary,
                    matched_essays=matched_essays,
                    recent_matched_essays=recent_matched_essays,
                    mention_count=mention_count,
                    sentiment_reason=sentiment_reason,
                )

                if not dry_run:
                    scoring_json = json.dumps(result, ensure_ascii=False)
                    matched_essays_json = json.dumps(matched_essays, ensure_ascii=False)

                    _execute_with_retry(
                        conn,
                        """UPDATE signals SET
                           scoring_json = ?,
                           total_score = 0,
                           confidence_score = 0,
                           master_confidence = 0,
                           ai_reason = '',
                           private_sentiment = ?,
                           matched_essays = ?
                           WHERE date = ? AND ts_code = ?""",
                        (
                            scoring_json,
                            sentiment_summary,
                            matched_essays_json,
                            date,
                            ts_code,
                        ),
                    )
                    conn.commit()

                processed += 1
                print(f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {stock_name} "
                      f"近7日={mention_count} 历史={total_essays} "
                      f"摘要={'有' if sentiment_summary else '无'}")

            except Exception as e:
                errors += 1
                print(f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {stock_name} ERROR: {e}")
                import traceback
                traceback.print_exc()

            # 限流：摘要 API 调用间隔
            if summarize_sentiment and i < len(signals):
                time.sleep(RATE_LIMIT_SLEEP)

        print(f"\n{'='*60}")
        print(f"[SENTIMENT-ONLY] 完成")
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

    success = run_sentiment_only(date=date, dry_run=dry_run)
    sys.exit(0 if success else 1)
