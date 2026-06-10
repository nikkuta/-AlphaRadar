"""
AlphaRadar V3.0 — 三维决策打分融合引擎
========================================

核心公式:
  S_total = min(100, (0.5 × S_tech + 0.3 × S_macro + 0.2 × S_sent) × Φ)

共振乘数:
  Φ = 1.15 当 S_macro ≥ 80 且 S_sent ≥ 80, 否则 Φ = 1.0

设计理念:
  A 股最暴利的股票往往是"图形好 + 逻辑硬 + 情绪热"三者共振。
  用乘数效应把超级牛股的排序拔高到最顶层。

输入:
  - SQLite signals 表（技术面指标 + VCP 特征）
  - 飞书私域缓存（情绪面数据）
  - market_macro_daily 表（宏观环境）
  - ai_radar_reports 表（主线聚类）

输出:
  - 严格定型的 V3.0 JSON 结构写入 signals.scoring_json
  - 同时更新 confidence_score, master_confidence, ai_reason 等兼容字段
"""

import sys
import json
import time
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection, init_db

# ── 权重配置 ──────────────────────────────────────────────────────────────────
W_TECH = 0.5     # 技术面权重: 地基
W_MACRO = 0.3    # 宏观面权重: 风向
W_SENT = 0.2     # 情绪面权重: 燃料

# 共振触发条件
RESONANCE_MACRO_THRESHOLD = 80   # 宏观分 ≥ 80
RESONANCE_SENT_THRESHOLD = 80    # 情绪分 ≥ 80
RESONANCE_MULTIPLIER = 1.15      # 共振加成 15%

# API 限流
RATE_LIMIT_SLEEP = 1.0           # 每只股票间隔（秒）—— 主要是 Agent D 摘要 API


def _load_signals(conn, date: str) -> List[Dict[str, Any]]:
    """从 signals 表读取指定日期的信号记录。"""
    cursor = conn.execute(
        "SELECT * FROM signals WHERE date = ? ORDER BY ts_code",
        (date,),
    )
    cols = [d[0] for d in cursor.description]
    rows = cursor.fetchall()
    return [dict(zip(cols, r)) for r in rows]


def _update_signal_score(conn, date: str, ts_code: str, result: Dict[str, Any]):
    """更新单条信号的打分结果到 SQLite。"""
    scoring_json = json.dumps(result, ensure_ascii=False)
    total_score = result.get("scoring_engine", {}).get("scores", {}).get("total_score", 0)
    tech_score = result.get("scoring_engine", {}).get("scores", {}).get("tech_score", 0)
    macro_score = result.get("scoring_engine", {}).get("scores", {}).get("macro_score", 0)
    sent_score = result.get("scoring_engine", {}).get("scores", {}).get("sentiment_score", 0)

    # 构建融合 ai_reason
    reasons = result.get("scoring_engine", {}).get("structural_reasons", {})
    ai_reason = (
        f"[V3.0] 总分{total_score}=技术{tech_score}+宏观{macro_score}+情绪{sent_score}. "
        f"技术:{reasons.get('tech_reason', '')[:80]}; "
        f"宏观:{reasons.get('macro_reason', '')[:80]}; "
        f"情绪:{reasons.get('sentiment_reason', '')[:80]}"
    )

    conn.execute(
        """UPDATE signals SET
           scoring_json = ?,
           total_score = ?,
           confidence_score = ?,
           master_confidence = ?,
           ai_reason = ?,
           private_sentiment = ?
           WHERE date = ? AND ts_code = ?""",
        (
            scoring_json,
            total_score,
            tech_score,
            total_score,  # master_confidence = 综合总分
            ai_reason,
            reasons.get("sentiment_reason", ""),
            date,
            ts_code,
        ),
    )


def score_single_stock(
    signal_row: Dict[str, Any],
    date: str,
    market_cap_df=None,
    sent_batch: Dict[str, Dict[str, Any]] = None,
    macro_batch: Dict[str, Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """对单只股票执行 V3.0 三维融合打分。

    Args:
        signal_row: signals 表一行
        date: 目标日期
        market_cap_df: 预加载市值数据
        sent_batch: 预加载情绪批量结果 {ts_code: result}
        macro_batch: 预加载宏观批量结果 {ts_code: result}

    Returns:
        V3.0 定型 JSON dict（含 scoring_engine 嵌套结构）
    """
    from engine.tech_scorer import compute_tech_score
    from engine.sentiment_scorer import compute_sentiment_score
    from engine.macro_scorer import compute_macro_score

    ts_code = signal_row.get("ts_code", "")
    stock_name = signal_row.get("name", "")
    industry = signal_row.get("industry", "")

    # ── 维度 1: 技术面 ──────────────────────────────────────
    tech_result = compute_tech_score(signal_row)
    s_tech = tech_result["score"]

    # ── 维度 2: 宏观面 ──────────────────────────────────────
    if macro_batch and ts_code in macro_batch:
        macro_result = macro_batch[ts_code]
    else:
        macro_result = compute_macro_score(ts_code, stock_name, industry, date, market_cap_df)
    s_macro = macro_result["score"]

    # ── 维度 3: 情绪面 ──────────────────────────────────────
    if sent_batch and ts_code in sent_batch:
        sent_result = sent_batch[ts_code]
    else:
        sent_result = compute_sentiment_score(ts_code, stock_name, date)
    s_sent = sent_result["score"]

    # ── Agent D 摘要（仅当 N ≥ 1） ───────────────────────────
    sentiment_summary = ""
    if sent_result["mention_count"] >= 1:
        try:
            from ai.sentiment_summarizer import summarize_sentiment
            sentiment_summary = summarize_sentiment(
                sent_result["matched_essays"], stock_name
            )
        except Exception:
            sentiment_summary = ""

    # 如果有摘要，更新情绪原因
    if sentiment_summary:
        sent_reason = f"近5日捕捉到{sent_result['mention_count']}篇独立私域发酵。核心逻辑：【{sentiment_summary}】"
    else:
        sent_reason = sent_result["reason"]

    # ── 共振判定 ────────────────────────────────────────────
    is_resonance = s_macro >= RESONANCE_MACRO_THRESHOLD and s_sent >= RESONANCE_SENT_THRESHOLD
    phi = RESONANCE_MULTIPLIER if is_resonance else 1.0

    # ── 融合公式 ────────────────────────────────────────────
    raw_total = (W_TECH * s_tech + W_MACRO * s_macro + W_SENT * s_sent) * phi
    s_total = min(100, round(raw_total))

    # ── 构建宏观原因 ────────────────────────────────────────
    traffic = macro_result.get("traffic_light", {})
    style_match = macro_result.get("style_match", {})
    theme_match = macro_result.get("theme_match", {})
    macro_reason = (
        f"大盘{traffic.get('climate','?')}灯({traffic.get('score',0)}分)。"
        f"个股市值{style_match.get('cap_label','?')}匹配{style_match.get('style','?')}风格({style_match.get('score',0)}分)。"
        f"业务与【{theme_match.get('matched_theme','无主线')}】相似度{theme_match.get('similarity',0):.2f}({theme_match.get('score',0)}分)。"
    )

    # ── 构建最终 JSON ───────────────────────────────────────
    result = {
        "ts_code": ts_code,
        "stock_name": stock_name,
        "trade_date": date,
        "scoring_engine": {
            "version": "3.0_Final",
            "weights": {
                "w_tech": W_TECH,
                "w_macro": W_MACRO,
                "w_sent": W_SENT,
            },
            "scores": {
                "total_score": s_total,
                "tech_score": s_tech,
                "macro_score": s_macro,
                "sentiment_score": s_sent,
            },
            "engine_states": {
                "is_resonance_active": is_resonance,
                "resonance_multiplier": phi,
            },
            "structural_reasons": {
                "tech_reason": tech_result["reason"],
                "macro_reason": macro_reason,
                "sentiment_reason": sent_reason,
            },
        },
    }

    return result


def run_scoring_engine(date: str = None, dry_run: bool = False) -> List[Dict[str, Any]]:
    """V3.0 打分引擎主入口。

    流程:
      1. 从 signals 表读取当日信号
      2. 批量预加载情绪数据 + 宏观市值数据
      3. 逐只执行三维融合打分
      4. 写入 SQLite（scoring_json + 兼容字段）

    Args:
        date: 目标日期 "YYYYMMDD"，默认今天
        dry_run: 干跑模式，只打印不写库

    Returns:
        打分结果列表
    """
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    init_db()
    conn = get_connection()

    print(f"\n{'='*60}")
    print(f"AlphaRadar V3.0 — 三维决策打分融合引擎")
    print(f"  日期: {date}")
    print(f"  权重: W_tech={W_TECH}, W_macro={W_MACRO}, W_sent={W_SENT}")
    print(f"  共振: Φ={RESONANCE_MULTIPLIER} (触发条件: macro≥{RESONANCE_MACRO_THRESHOLD} & sent≥{RESONANCE_SENT_THRESHOLD})")
    if dry_run:
        print(f"  [DRY RUN] 干跑模式，不写库")
    print(f"{'='*60}\n")

    try:
        # ── Step 1: 读取信号 ────────────────────────────────
        signals = _load_signals(conn, date)
        if not signals:
            print(f"[INFO] {date} 无信号记录（请先运行 scan_market.py）")
            return []

        print(f"[SCORING] 读取到 {len(signals)} 条信号记录\n")

        # ── Step 2: 批量预加载 ──────────────────────────────
        # 2a: 情绪批量计算
        print("[SCORING] 预加载飞书情绪数据...")
        from engine.sentiment_scorer import batch_compute_sentiment
        sent_batch = batch_compute_sentiment(signals, date)
        sent_hits = sum(1 for v in sent_batch.values() if v["mention_count"] > 0)
        print(f"  [SENT] 匹配: {sent_hits}/{len(signals)} 只有私域提及")

        # 2b: 宏观批量计算（含市值数据加载）
        print("[SCORING] 预加载宏观数据...")
        from engine.macro_scorer import batch_compute_macro
        macro_batch = batch_compute_macro(signals, date)

        # ── Step 3: 逐只打分 ────────────────────────────────
        print(f"\n[SCORING] 开始逐只打分...\n")
        results = []
        scored = 0
        errors = 0

        for i, sig in enumerate(signals, 1):
            ts_code = sig.get("ts_code", "")
            name = sig.get("name", "")
            pct = round(i / len(signals) * 100, 1)

            try:
                result = score_single_stock(
                    sig, date,
                    sent_batch=sent_batch,
                    macro_batch=macro_batch,
                )
                scores = result["scoring_engine"]["scores"]

                if not dry_run:
                    _update_signal_score(conn, date, ts_code, result)

                results.append(result)
                scored += 1

                resonance_tag = " ★共振★" if result["scoring_engine"]["engine_states"]["is_resonance_active"] else ""
                print(
                    f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {name} "
                    f"总={scores['total_score']} "
                    f"技={scores['tech_score']} "
                    f"宏={scores['macro_score']} "
                    f"情={scores['sentiment_score']}"
                    f"{resonance_tag}"
                )

            except Exception as e:
                errors += 1
                print(f"  [{i}/{len(signals)}] ({pct}%) {ts_code} {name} ERROR: {e}")
                import traceback
                traceback.print_exc()

            # 限流（Agent D 摘要 API）
            if i < len(signals):
                time.sleep(RATE_LIMIT_SLEEP)

        if not dry_run:
            conn.commit()

        # ── Step 4: 汇总报告 ────────────────────────────────
        print(f"\n{'='*60}")
        print(f"[SCORING] V3.0 打分完成")
        print(f"  成功: {scored} | 失败: {errors} | 总计: {len(signals)}")

        if results:
            total_scores = [r["scoring_engine"]["scores"]["total_score"] for r in results]
            resonance_count = sum(
                1 for r in results
                if r["scoring_engine"]["engine_states"]["is_resonance_active"]
            )
            print(f"  均分: {sum(total_scores)/len(total_scores):.1f}")
            print(f"  最高: {max(total_scores)} | 最低: {min(total_scores)}")
            print(f"  共振: {resonance_count} 只触发共振加成")
            print(f"{'='*60}\n")

        return results

    finally:
        conn.close()


# ── 快速验证 ──────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    args = sys.argv[1:]
    date = None
    dry_run = "--dry" in args

    for a in args:
        if len(a) == 8 and a.isdigit():
            date = a
            break

    results = run_scoring_engine(date=date, dry_run=dry_run)

    if results and len(results) <= 3:
        # 少量结果时打印完整 JSON
        for r in results:
            print(json.dumps(r, ensure_ascii=False, indent=2))
