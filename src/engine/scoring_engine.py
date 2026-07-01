"""
AlphaRadar V3.9 — 三维决策打分融合引擎
========================================

核心公式:
  S_total = min(100, (0.5 × S_tech + 0.3 × S_macro + 0.2 × S_sent) × Φ)

共振乘数 (V3.6 两级分级):
  Φ = 1.15 (强共振) 当 S_macro ≥ 80 且 S_sent ≥ 80
  Φ = 1.08 (弱共振) 当 S_macro ≥ 65 且 S_sent ≥ 65
  否则 Φ = 1.0

设计理念:
  A 股最暴利的股票往往是"图形好 + 逻辑硬 + 情绪热"三者共振。
  用乘数效应把超级牛股的排序拔高到最顶层。

输入:
  - SQLite signals 表（技术面指标 + VCP 特征）
  - 飞书私域缓存（情绪面数据）
  - market_macro_daily 表（宏观环境）
  - ai_radar_reports 表（主线聚类）

输出:
  - 严格定型的 V3.10 JSON 结构写入 signals.scoring_json
  - confidence_score, master_confidence, ai_reason 等兼容字段
  - consistency_check 三维内部一致性检查（确定性公式）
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

# ── 仓位上限映射（对齐 V3.8-L 趋势状态机）──
POSITION_MAP = {
    ("green", "重拳出击"): 100, ("green", "高潮警报"): 0,
    ("green", "防守主线"): 50, ("green", "持守观望"): 30,
    ("yellow", "放量加仓"): 75,
    ("yellow", "控仓游击"): 50, ("yellow", "冰点试错"): 30,
    ("yellow", "全面防守"): 30,
}

# 共振触发条件
RESONANCE_MACRO_THRESHOLD = 80   # 宏观分 ≥ 80 → 强共振
RESONANCE_SENT_THRESHOLD = 80    # 情绪分 ≥ 80 → 强共振
RESONANCE_MULTIPLIER = 1.15      # 强共振加成 15%
WEAK_RESONANCE_MACRO_THRESHOLD = 65  # 宏观分 ≥ 65 → 弱共振
WEAK_RESONANCE_SENT_THRESHOLD = 65   # 情绪分 ≥ 65 → 弱共振
WEAK_RESONANCE_MULTIPLIER = 1.08     # 弱共振加成 8%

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

    # AI 评价: 三维诊断（V3.10 确定性公式）
    con_check = result.get("consistency_check", "")
    reasons = result.get("scoring_engine", {}).get("structural_reasons", {})
    ai_reason = con_check if con_check else (
        f"[V3.10] 总分{total_score}=技术{tech_score}+宏观{macro_score}+情绪{sent_score}. "
        f"技术:{reasons.get('tech_reason', '')[:80]}; "
        f"宏观:{reasons.get('macro_reason', '')[:80]}; "
        f"情绪:{reasons.get('sentiment_reason', '')[:80]}"
    )

    # private_sentiment: 存 Agent D 纯摘要（不含"近5日捕捉到..."前缀）
    private_sentiment = result.get("sentiment_summary", "")

    # matched_essays: 关联的小作文原文 JSON
    matched_essays = json.dumps(result.get("matched_essays", []), ensure_ascii=False)

    conn.execute(
        """UPDATE signals SET
           scoring_json = ?,
           total_score = ?,
           confidence_score = ?,
           master_confidence = ?,
           ai_reason = ?,
           private_sentiment = ?,
           matched_essays = ?
           WHERE date = ? AND ts_code = ?""",
        (
            scoring_json,
            total_score,
            tech_score,
            total_score,  # master_confidence = 综合总分
            ai_reason,
            private_sentiment,
            matched_essays,
            date,
            ts_code,
        ),
    )


def compute_consistency(tech: int, macro: int, sent: int) -> str:
    """三维诊断：技术·宏观·情绪 内部平衡检查。纯确定性，零 LLM 依赖。

    输入三个 0-100 分数，输出自然语言诊断文本。
    核心逻辑：三个维度与均值的偏差 → 识别突出/拖累维度。
    """
    avg = (tech + macro + sent) / 3
    t_diff = tech - avg
    m_diff = macro - avg
    s_diff = sent - avg

    # 完全一致（所有维度与均值偏差 ≤ 10 分）
    if max(abs(t_diff), abs(m_diff), abs(s_diff)) <= 10:
        return "三维高度一致，信号置信度高"

    parts = []

    if t_diff > 15:
        parts.append(f"技术面突出（+{t_diff:.0f}），个股形态显著强于大盘环境和市场情绪")
    elif t_diff < -15:
        parts.append(f"技术面偏弱（{t_diff:.0f}），形态存在瑕疵或突破质量存疑")

    if m_diff > 15:
        parts.append(f"宏观面突出（+{m_diff:.0f}），大盘/主线/风格均有利，环境加成明显")
    elif m_diff < -15:
        parts.append(f"宏观面拖累（{m_diff:.0f}），环境不利，属于'好马配烂路'")

    if s_diff > 15:
        parts.append(f"情绪面突出（+{s_diff:.0f}），私域共识强烈，但需警惕情绪超前于技术确认")
    elif s_diff < -15:
        parts.append(f"情绪面缺失（{s_diff:.0f}），缺乏私域资金关注，属于独立发现")

    return "；".join(parts) if parts else "三维基本均衡，无显著矛盾"


def score_single_stock(
    signal_row: Dict[str, Any],
    date: str,
    market_cap_df=None,
    sent_batch: Dict[str, Dict[str, Any]] = None,
    macro_batch: Dict[str, Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """对单只股票执行 V3.10 三维融合打分。

    Args:
        signal_row: signals 表一行
        date: 目标日期
        market_cap_df: 预加载市值数据
        sent_batch: 预加载情绪批量结果 {ts_code: result}
        macro_batch: 预加载宏观批量结果 {ts_code: result}

    Returns:
        V3.10 定型 JSON dict（含 scoring_engine + consistency_check）
    """
    # SACRED: 三维权重必须满足 W_TECH + W_MACRO + W_SENT == 1.0
    assert abs(W_TECH + W_MACRO + W_SENT - 1.0) < 0.001, \
        f"权重总和偏离: {W_TECH + W_MACRO + W_SENT}"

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

    # ── Agent D 摘要 ──
    # 优先用近5日小作文生成摘要，保证与前端"近5日私域摘要"标签一致；
    # 近5日为空时 fallback 到全部（即历史小作文），对应"历史私域摘要（参考）"。
    summary_essays = sent_result.get("recent_matched_essays") or sent_result.get("matched_essays", [])
    sentiment_summary = ""
    if summary_essays:
        try:
            from ai.sentiment_summarizer import summarize_sentiment
            sentiment_summary = summarize_sentiment(summary_essays, stock_name)
        except Exception:
            sentiment_summary = ""

    # 如果有摘要，更新情绪原因
    if sentiment_summary:
        total_essays = len(sent_result.get("matched_essays", []))
        recent_essays = sent_result.get("mention_count", 0)
        if recent_essays == 0 and total_essays > 0:
            sent_reason = f"近5日无私域发酵，历史关联 {total_essays} 篇小作文；核心逻辑：【{sentiment_summary}】"
        else:
            sent_reason = f"近5日捕捉到{recent_essays}篇独立私域发酵。核心逻辑：【{sentiment_summary}】"
    else:
        sent_reason = sent_result["reason"]

    # ── 共振判定 ────────────────────────────────────────────
    is_strong_resonance = s_macro >= RESONANCE_MACRO_THRESHOLD and s_sent >= RESONANCE_SENT_THRESHOLD
    is_weak_resonance = s_macro >= WEAK_RESONANCE_MACRO_THRESHOLD and s_sent >= WEAK_RESONANCE_SENT_THRESHOLD
    if is_strong_resonance:
        phi = RESONANCE_MULTIPLIER
        resonance_tag = "强共振"
    elif is_weak_resonance:
        phi = WEAK_RESONANCE_MULTIPLIER
        resonance_tag = "弱共振"
    else:
        phi = 1.0
        resonance_tag = ""

    con_check = compute_consistency(s_tech, s_macro, s_sent)

    # ── 融合公式 ────────────────────────────────────────────
    raw_total = (W_TECH * s_tech + W_MACRO * s_macro + W_SENT * s_sent) * phi
    s_total = min(100, round(raw_total))

    # ── 构建宏观原因 ────────────────────────────────────────
    traffic = macro_result.get("traffic_light", {})
    style_match = macro_result.get("style_match", {})
    theme_match = macro_result.get("theme_match", {})
    climate_label = {"green": "多头", "yellow": "震荡", "red": "空头"}.get(traffic.get("climate", ""), traffic.get("climate", "?"))
    style_label = style_match.get("style", "?")
    cap_label = style_match.get("cap_label", "未知")
    macro_reason = (
        f"大盘{climate_label}趋势({traffic.get('score',0)}分)。"
        f"市值匹配今日{style_label}风格（{cap_label}）({style_match.get('score',0)}分)。"
        f"业务与主线【{theme_match.get('matched_theme','无主线')}】相似度{theme_match.get('similarity',0):.2f}({theme_match.get('score',0)}分)。"
    )

    # ── 结构化打分明细 ────────────────────────────────────
    macro_breakdown = [
        {"reason": f"大盘{climate_label}趋势", "points": traffic.get("score", 0)},
        {"reason": f"市值匹配今日{style_label}风格（{cap_label}）", "points": style_match.get("score", 0)},
    ]
    if theme_match.get("matched_theme") and theme_match["matched_theme"] != "无主线":
        macro_breakdown.append({
            "reason": f"与主线【{theme_match['matched_theme']}】相似度{theme_match.get('similarity',0):.2f}",
            "points": theme_match.get("score", 0),
        })
    else:
        macro_breakdown.append({
            "reason": "未匹配任何主线主题",
            "points": 0,
        })

    sentiment_breakdown = []
    N = sent_result.get("mention_count", 0)
    total_essays = len(sent_result.get("matched_essays", []))
    if N > 0:
        sentiment_breakdown.append({
            "reason": f"近5日捕捉到{N}篇独立私域提及",
            "points": s_sent,
        })
        if sentiment_summary:
            sentiment_breakdown.append({
                "reason": f"{sentiment_summary}",
                "points": None,  # 纯信息项，不加分
            })
    elif total_essays > N:
        # 有近 5 日外的历史关联小作文保留展示
        sentiment_breakdown.append({
            "reason": f"近5日无私域提及，历史关联 {total_essays} 篇小作文保留展示",
            "points": 0,
        })
        if sentiment_summary:
            sentiment_breakdown.append({
                "reason": f"{sentiment_summary}",
                "points": None,
            })
    else:
        sentiment_breakdown.append({
            "reason": "近5日无私域提及",
            "points": 0,
        })

    # ── 构建最终 JSON ───────────────────────────────────────
    result = {
        "ts_code": ts_code,
        "stock_name": stock_name,
        "trade_date": date,
        "sentiment_summary": sentiment_summary,          # Agent D 纯摘要
        "matched_essays": sent_result.get("matched_essays", []),  # 全部关联小作文（近期+历史），用于展示
        "recent_matched_essays": sent_result.get("recent_matched_essays", []),  # 仅近5日，用于生成摘要/计分
        "consistency_check": con_check,                   # V3.10 三维内部一致性
        "scoring_engine": {
            "version": "3.10",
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
                "is_resonance_active": bool(is_strong_resonance or is_weak_resonance),
                "resonance_strength": "strong" if is_strong_resonance else ("weak" if is_weak_resonance else "none"),
                "resonance_multiplier": phi,
            },
            "theme_concept": theme_match.get("ai_concept", ""),
            "structural_reasons": {
                "tech_reason": tech_result["reason"],
                "macro_reason": macro_reason,
                "sentiment_reason": sent_reason,
            },
            "tech_breakdown": {                        # A/B/C/D 分类加减分
                "A_筹码与结构": {},
                "B_爆发与表态": {},
                "C_风险与阻尼": {},
                "D_趋势与动量": {},
                "_bonus_items": tech_result.get("bonus_items", []),
                "_penalty_items": tech_result.get("penalty_items", []),
            },
            "macro_breakdown": macro_breakdown,        # 宏观结构化打分项
            "sentiment_breakdown": sentiment_breakdown, # 情绪结构化打分项
        },
    }

    return result


def run_scoring_engine(date: str = None, dry_run: bool = False) -> List[Dict[str, Any]]:
    """V3.10 打分引擎主入口。

    流程:
      1. 从 signals 表读取当日信号
      2. 批量预加载情绪数据 + 宏观市值数据
      3. 逐只执行三维融合打分 + 三维一致性检查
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
    print(f"AlphaRadar V3.10 — 三维决策打分融合引擎")
    print(f"  日期: {date}")
    print(f"  权重: W_tech={W_TECH}, W_macro={W_MACRO}, W_sent={W_SENT}")
    print(f"  共振: 强Φ={RESONANCE_MULTIPLIER} (macro≥{RESONANCE_MACRO_THRESHOLD}&sent≥{RESONANCE_SENT_THRESHOLD}), 弱Φ={WEAK_RESONANCE_MULTIPLIER} (macro≥{WEAK_RESONANCE_MACRO_THRESHOLD}&sent≥{WEAK_RESONANCE_SENT_THRESHOLD})")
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

                resonance_tag = ""
                if result["scoring_engine"]["engine_states"]["resonance_strength"] == "strong":
                    resonance_tag = " [强共振]"
                elif result["scoring_engine"]["engine_states"]["resonance_strength"] == "weak":
                    resonance_tag = " [弱共振]"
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
        print(f"[SCORING] V3.10 打分完成")
        print(f"  成功: {scored} | 失败: {errors} | 总计: {len(signals)}")

        if results:
            total_scores = [r["scoring_engine"]["scores"]["total_score"] for r in results]
            resonance_count = sum(
                1 for r in results
                if r["scoring_engine"]["engine_states"]["resonance_strength"] != "none"
            )
            strong_count = sum(
                1 for r in results
                if r["scoring_engine"]["engine_states"]["resonance_strength"] == "strong"
            )
            print(f"  均分: {sum(total_scores)/len(total_scores):.1f}")
            print(f"  最高: {max(total_scores)} | 最低: {min(total_scores)}")
            print(f"  共振: {resonance_count} 只（强共振 {strong_count} / 弱共振 {resonance_count - strong_count}）")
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
