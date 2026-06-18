"""
AlphaRadar V3.8 — 三维决策打分融合引擎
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
  - 严格定型的 V3.8 JSON 结构写入 signals.scoring_json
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
from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL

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

    # AI 评价: 优先使用 LLM 生成的 ai_evaluation, 降级为公式化摘要
    reasons = result.get("scoring_engine", {}).get("structural_reasons", {})
    ai_eval = result.get("ai_evaluation", "")
    if ai_eval:
        ai_reason = ai_eval
    else:
        ai_reason = (
            f"[V3.8] 总分{total_score}=技术{tech_score}+宏观{macro_score}+情绪{sent_score}. "
            f"技术:{reasons.get('tech_reason', '')[:80]}; "
            f"宏观:{reasons.get('macro_reason', '')[:80]}; "
            f"情绪:{reasons.get('sentiment_reason', '')[:80]}"
        )

    # private_sentiment: 存 Agent D 纯摘要（不含"近5日捕捉到..."前缀）
    private_sentiment = result.get("sentiment_summary", "")

    # trade_plan: AI 生成的交易计划 JSON
    trade_plan = json.dumps(result.get("trade_plan", {}), ensure_ascii=False)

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
           trade_plan = ?,
           matched_essays = ?
           WHERE date = ? AND ts_code = ?""",
        (
            scoring_json,
            total_score,
            tech_score,
            total_score,  # master_confidence = 综合总分
            ai_reason,
            private_sentiment,
            trade_plan,
            matched_essays,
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
    """对单只股票执行 V3.8 三维融合打分。

    Args:
        signal_row: signals 表一行
        date: 目标日期
        market_cap_df: 预加载市值数据
        sent_batch: 预加载情绪批量结果 {ts_code: result}
        macro_batch: 预加载宏观批量结果 {ts_code: result}

    Returns:
        V3.8 定型 JSON dict（含 scoring_engine 嵌套结构）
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

    # ── 融合公式 ────────────────────────────────────────────
    raw_total = (W_TECH * s_tech + W_MACRO * s_macro + W_SENT * s_sent) * phi
    s_total = min(100, round(raw_total))

    # ── 构建宏观原因 ────────────────────────────────────────
    traffic = macro_result.get("traffic_light", {})
    style_match = macro_result.get("style_match", {})
    theme_match = macro_result.get("theme_match", {})
    climate_label = {"green": "多头", "yellow": "震荡", "red": "空头"}.get(traffic.get("climate", ""), traffic.get("climate", "?"))
    macro_reason = (
        f"大盘{climate_label}趋势({traffic.get('score',0)}分)。"
        f"市值匹配今日{style_match.get('style','?')}风格({style_match.get('score',0)}分)。"
        f"业务与主线【{theme_match.get('matched_theme','无主线')}】相似度{theme_match.get('similarity',0):.2f}({theme_match.get('score',0)}分)。"
    )

    # ── 结构化打分明细 ────────────────────────────────────
    macro_breakdown = [
        {"reason": f"大盘{climate_label}趋势", "points": traffic.get("score", 0)},
        {"reason": f"市值匹配今日{style_match.get('style','?')}风格", "points": style_match.get("score", 0)},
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
        "matched_essays": sent_result.get("matched_essays", []),  # 关联小作文原文
        "ai_evaluation": "",                             # LLM 总评（由 run_scoring_engine 回填）
        "trade_plan": {},                                # AI 交易计划（由 run_scoring_engine 回填）
        # ── 大盘上下文（供 AI 交易计划参考）──
        "market_context": {
            "traffic_light": traffic.get("climate", ""),      # red / yellow / green
            "traffic_score": traffic.get("score", 0),
            "momentum": traffic.get("momentum", ""),            # 共振向上 / 动量转移 / 局部抱团 ...
            "action": traffic.get("action", ""),                # 重拳出击 / 防守主线 / 控仓游击 ...
            "market_style": style_match.get("style", ""),       # 本股市值类型: 大盘 / 小盘 / 均衡
            "style_score": style_match.get("score", 0),
            "climate_label": climate_label,                      # 多头 / 震荡 / 空头
            # 主线雷达
            "ai_concept": theme_match.get("ai_concept", ""),
            "theme_name": theme_match.get("matched_theme", ""),
            "theme_similarity": theme_match.get("similarity", 0),
            "theme_score": theme_match.get("score", 0),
            # 仓位上限 (V3.8-L: 对齐趋势状态机 POSITION_MAP)
            "position_limit": 0 if traffic.get("climate", "") == "red" else (
                POSITION_MAP.get((traffic.get("climate", ""), traffic.get("action", "")), 33)
            ),
        },
        "scoring_engine": {
            "version": "3.8",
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


def generate_ai_evaluation(
    signal_row: Dict[str, Any],
    result: Dict[str, Any],
) -> Dict[str, Any]:
    """调用 DeepSeek API，基于结构化打分结果生成 AI 总评 + 交易计划。

    一次 API 调用同时产出：
      - evaluation: 投研风格自然语言评价（100-180 字）
      - trade_plan: 结构化交易计划，含 trader_notes（老兵实战点评）

    Args:
        signal_row: signals 表原始行（含 name, industry, strategy, VCP 字段等）
        result: score_single_stock() 的完整返回（含 scoring_engine 嵌套结构）

    Returns:
        {"evaluation": "...", "trade_plan": {...}}；API 失败时返回 {"evaluation": "", "trade_plan": {}}
    """
    empty = {"evaluation": "", "trade_plan": {}}
    if not DEEPSEEK_API_KEY:
        return empty

    import urllib.request
    import urllib.error

    engine = result.get("scoring_engine", {})
    scores = engine.get("scores", {})
    reasons = engine.get("structural_reasons", {})
    states = engine.get("engine_states", {})

    name = signal_row.get("name", result.get("stock_name", ""))
    industry = signal_row.get("industry", "")
    strategy = signal_row.get("strategy", "")
    ts_code = signal_row.get("ts_code", "")
    is_limit_up = signal_row.get("is_limit_up", 0)
    is_big_yang = signal_row.get("is_big_yang", 0)

    # 区分涨跌幅类型: 688/300 为 20cm, 主板/中小板为 10cm
    is_20cm = ts_code.startswith(("30", "68"))
    limit_pct = 20 if is_20cm else 10
    near_limit_pct = 18 if is_20cm else 9.5

    close_price = signal_row.get("close", 0) or 0
    ma5 = signal_row.get("ma5", 0) or 0
    ma10 = signal_row.get("ma10", 0) or 0
    ma20 = signal_row.get("ma20", 0) or 0
    ma60 = signal_row.get("ma60", 0) or 0
    pivot_low = signal_row.get("pivot_low", 0) or 0
    base_high = signal_row.get("base_high_resistance", 0) or 0
    atr20 = signal_row.get("atr_20", 0) or 0
    base_depth = signal_row.get("base_max_depth_pct", 0) or 0
    pct_chg = signal_row.get("pct_chg", 0) or 0

    # ── 仓位上限 (严格对齐 V3.8-L 趋势状态机 POSITION_MAP) ──
    market_ctx = result.get("market_context", {})
    climate = market_ctx.get("traffic_light", "")
    action = market_ctx.get("action", "")
    if climate == "red":
        max_position = 0
    else:
        max_position = POSITION_MAP.get((climate, action), 33)

    # ── 预计算：MA 偏离度 ──
    ma_lines = []
    dist_ma5 = ((close_price - ma5) / ma5 * 100) if ma5 > 0 else 0
    dist_ma10 = ((close_price - ma10) / ma10 * 100) if ma10 > 0 else 0
    dist_ma20 = ((close_price - ma20) / ma20 * 100) if ma20 > 0 else 0
    dist_ma60 = ((close_price - ma60) / ma60 * 100) if ma60 > 0 else 0
    if ma5 > 0:
        ma_lines.append(f"  MA5={ma5:.2f} (偏离{dist_ma5:+.1f}%)")
    if ma10 > 0:
        ma_lines.append(f"  MA10={ma10:.2f} (偏离{dist_ma10:+.1f}%)")
    if ma20 > 0:
        ma_lines.append(f"  MA20={ma20:.2f} (偏离{dist_ma20:+.1f}%)")
    if ma60 > 0:
        ma_lines.append(f"  MA60={ma60:.2f} (偏离{dist_ma60:+.1f}%)")
    ma_info = "\n".join(ma_lines) if ma_lines else "均线数据缺失"

    # ── 预计算：ATR 参考止损 ──
    atr_stop_conservative = close_price - 2.5 * atr20 if atr20 > 0 else 0
    atr_stop_aggressive = close_price - 1.5 * atr20 if atr20 > 0 else 0
    atr_hint = ""
    if atr20 > 0:
        atr_pct_conservative = (close_price - atr_stop_conservative) / close_price * 100
        atr_pct_aggressive = (close_price - atr_stop_aggressive) / close_price * 100
        atr_hint = f"2.5×ATR止损={atr_stop_conservative:.2f}(-{atr_pct_conservative:.1f}%) | 1.5×ATR止损={atr_stop_aggressive:.2f}(-{atr_pct_aggressive:.1f}%)"

    # ── 20cm 股票反幻觉提示（涨幅5%~18%但非涨停，AI容易误判） ──
    limit_warning = ""
    if is_20cm and not is_limit_up and pct_chg >= 5:
        limit_warning = f"\n⚠️ 重要：该股为{limit_pct}%涨跌幅限制，今日涨幅{pct_chg:.1f}%仅为大阳线，绝非涨停板。禁止使用\"涨停\"\"封板\"\"打板\"等词汇。\n"

    # ── 预计算：追高风险评级 ──
    chase_risk = ""
    if is_limit_up:
        chase_risk = f"🔴 涨停封板({limit_pct}%涨跌幅) — 今日无法买入，只能等次日。若明日高开>3%则放弃，等回踩MA5/MA10再考虑"
    elif pct_chg >= near_limit_pct:
        chase_risk = f"🔴 接近涨停（距{limit_pct}%涨停线仅差{limit_pct-pct_chg:.1f}%）— 今日无法买入，只能等次日。若明日高开>3%则放弃"
    elif dist_ma10 > 12:
        chase_risk = f"🔴 严重乖离MA10（{dist_ma10:+.1f}%）— 短期涨幅过大，追高风险极高。强烈建议等回踩MA10({ma10:.2f})附近再介入"
    elif dist_ma10 > 7:
        chase_risk = f"🟡 偏离MA10较多（{dist_ma10:+.1f}%）— 有一定追高风险，建议分批建仓或等回踩MA5({ma5:.2f})"
    elif dist_ma10 > 3:
        chase_risk = f"🟢 偏离MA10适中（{dist_ma10:+.1f}%）— 价格仍在合理区间，可直接参考当前价入场"
    else:
        chase_risk = f"🟢 贴近MA10（{dist_ma10:+.1f}%）— 价格有安全边际，回踩不破MA10是理想买点"

    # ── VCP 突破状态判断 ──
    breakout_above = close_price > base_high if base_high > 0 else False
    measured_move = (2 * base_high - pivot_low) if (base_high > 0 and pivot_low > 0) else 0
    breakout_status = ""
    if breakout_above:
        breakout_status = f"已突破基底上沿 {base_high:.2f}！量度升幅目标: {measured_move:.2f}"
    elif base_high > 0 and close_price <= base_high:
        pct_to_base = (base_high - close_price) / close_price * 100
        breakout_status = f"未突破，距基底上沿 {base_high:.2f} 还有 {pct_to_base:.1f}% 空间"

    # ── 打分明细保持不变 ──
    tech_breakdown = engine.get("tech_breakdown", {})
    tech_lines = []
    for cat_key in ["A_筹码与结构", "B_爆发与表态", "C_风险与阻尼", "D_趋势与动量"]:
        items = tech_breakdown.get(cat_key, {})
        if isinstance(items, dict):
            for reason_text, score_val in items.items():
                sign = "+" if score_val > 0 else ""
                tech_lines.append(f"  {sign}{score_val}: {reason_text}")
    if not tech_lines:
        for item in tech_breakdown.get("_bonus_items", []):
            tech_lines.append(f"  +{item.get('points',0)}: {item.get('reason','')}")
        for item in tech_breakdown.get("_penalty_items", []):
            tech_lines.append(f"  {item.get('points',0)}: {item.get('reason','')}")
    tech_detail = "\n".join(tech_lines) if tech_lines else reasons.get("tech_reason", "")

    # ── 预计算：VCP 显示的格式化字符串 ──
    base_high_str = f"{base_high:.2f}" if base_high > 0 else "无"
    pivot_low_str = f"{pivot_low:.2f}" if pivot_low > 0 else "无"

    # ── 大盘上下文 ──────────────────────────────────────
    # (climate/action 已在仓位上限处提取，此处补提其余字段)
    momentum = market_ctx.get("momentum", "")
    market_style = market_ctx.get("market_style", "")
    traffic_score = market_ctx.get("traffic_score", 0)

    # 大盘状态锚点 — 严格对齐 V3.0 二级嵌套状态机 (market_radar.py)
    #   多头-共振向上: 重拳出击(100%) 或 高潮警报(0%)
    #   多头-动量转移: 防守主线(50%)
    #   多头-核心破位: 持守观望(30%)
    #   震荡-量价共振: 放量加仓(75%)
    #   震荡-局部抱团: 控仓游击(50%) 或 冰点试错(30%)
    #   震荡-全面退潮: 全面防守(30%)
    #   空头-绝对空头: 关停交易(0%)
    market_narrative = ""
    if climate == "green":
        if action == "高潮警报":
            market_narrative = (
                f"🟢 多头·{momentum} → {action}。"
                f"大盘结构健康但宽度已达高潮，已有仓位需追踪止盈，不开新仓。仓位上限 0%。"
            )
        elif action == "重拳出击":
            market_narrative = (
                f"🟢 多头·{momentum} → {action}。"
                f"大盘 MA60/MA20 多头排列 + 新高数共振向上，安全做多环境。仓位可积极，上限 100%。"
            )
        elif action == "防守主线":
            market_narrative = (
                f"🟢 多头·{momentum} → {action}。"
                f"大盘结构仍在但动量衰减，只做主线方向，仓位减半，上限 50%。"
            )
        elif action == "持守观望":
            market_narrative = (
                f"🟢 多头·{momentum} → {action}。"
                f"大盘结构尚好但核心动量已跌破均线，趋势存疑，轻仓跟踪观察，上限 30%。"
            )
        else:
            market_narrative = f"🟢 大盘多头趋势（{traffic_score}分）— 环境有利，可积极但仍需严格止损。"
    elif climate == "yellow":
        if action == "放量加仓":
            market_narrative = (
                f"🟡 震荡·{momentum} → {action}。"
                f"大盘方向未定但新高持续扩散且成交放量，量价共振确认，"
                f"可加码至 75% 仓位博弈主线。止损严格执行。"
            )
        elif action == "控仓游击":
            market_narrative = (
                f"🟡 震荡·{momentum} → {action}。"
                f"大盘偏弱但局部主线坚挺，缩到主线方向打游击，严格止损。仓位上限 50%。"
            )
        elif action == "冰点试错":
            market_narrative = (
                f"🟡 震荡·{momentum} → {action}。"
                f"市场宽度冰点，只允许 3 成仓博弈极品 VCP 结构。仓位上限 30%。"
            )
        elif action == "全面防守":
            market_narrative = (
                f"🟡 震荡·{momentum} → {action}。"
                f"大盘方向不明且宽度持续收缩，最多 3 成仓，防守为主。仓位上限 30%。"
            )
        else:
            market_narrative = f"🟡 大盘震荡趋势（{traffic_score}分）— 方向不明，收着打。"
    elif climate == "red":
        market_narrative = (
            f"🔴 空头·绝对空头 → 关停交易。"
            f"MA20+MA60 全面压制，市场极度危险，不开任何新仓，建议离场观望。仓位上限 0%。"
        )
    else:
        market_narrative = f"大盘状态未知（{traffic_score}分），偏保守对待。"

    if market_style:
        market_narrative += f" 今日市场风格偏向「{market_style}」。"

    # ── 主线雷达 ──────────────────────────────────────
    ai_concept = market_ctx.get("ai_concept", "") or ""
    theme_name = market_ctx.get("theme_name", "") or ""
    theme_similarity = market_ctx.get("theme_similarity", 0) or 0
    theme_score = market_ctx.get("theme_score", 0) or 0

    theme_block = ""
    if ai_concept:
        theme_block = f"AI概念: {ai_concept}\n"
    if theme_name and theme_name != "无主线":
        theme_block += f"匹配主线: {theme_name}  |  相似度: {theme_similarity:.2f}  |  得分: {theme_score}/30"
    elif theme_name == "无主线" or not theme_name:
        theme_block += "未匹配任何主线主题（市场热点不在这个方向）"

    # ── 市值风格 ──────────────────────────────────────
    stock_style = market_ctx.get("market_style", "") or ""
    style_score = market_ctx.get("style_score", 0) or 0
    style_block = f"本股市值类型: {stock_style}  |  风格匹配得分: {style_score}/30" if stock_style else "市值风格数据缺失"

    # ── 私域情绪 ──────────────────────────────────────
    sentiment_summary_text = result.get("sentiment_summary", "") or ""
    matched_essays = result.get("matched_essays", []) or []
    mention_count = len(matched_essays)
    sent_block = ""
    if mention_count > 0:
        sent_block = f"近5日私域提及: {mention_count} 篇独立发酵"
        if sentiment_summary_text:
            sent_block += f"\n核心逻辑: {sentiment_summary_text}"
    else:
        sent_block = "近5日无私域提及 — 市场关注度不足"

    # ── 特征语义化：VCP 突破场景翻译 ──
    breakout_semantic = ""
    if breakout_above and is_limit_up:
        breakout_semantic = "涨停突破基底 — 强势确认，但溢价较高，次日开板/回踩才是正常入场点"
    elif breakout_above and pct_chg >= near_limit_pct:
        breakout_semantic = f"接近涨停突破基底({limit_pct}%涨跌幅) — 强势确认但接近极限，溢价较高"
    elif breakout_above and base_depth > 0:
        breakout_semantic = f"放量突破{base_depth:.0f}日整理基底 — 结构上属于有效突破，但需次日确认不回落到基底内"
    elif breakout_above:
        breakout_semantic = "突破基底上沿 — 趋势确认信号，关注量能能否持续"
    elif base_high > 0 and close_price <= base_high:
        pct_to_base = (base_high - close_price) / close_price * 100
        if pct_to_base < 3:
            breakout_semantic = f"逼近基底上沿（差{pct_to_base:.1f}%）— 临界点，突破与否就在一根K线，可等确认后再动手"
        else:
            breakout_semantic = f"距基底上沿还有{pct_to_base:.1f}% — 不是追突破的位置，更适合等回踩或突破确认"

    # MA偏离语义化
    ma_narrative = ""
    if dist_ma10 > 12:
        ma_narrative = "严重乖离MA10，K线悬空，统计上短期回踩概率高"
    elif dist_ma10 > 7:
        ma_narrative = "偏离MA10较多，短期有过热嫌疑"
    elif dist_ma10 > 3:
        ma_narrative = "与MA10保持适度距离，趋势健康"
    else:
        ma_narrative = "贴近MA10运行，有安全边际"

    # ── 最终 prompt ──────────────────────────────────────
    prompt = f"""你同时扮演两个角色，请在对应的输出字段中严格区分语气：
- evaluation → 专业投研分析师语气，客观精炼
- trade_plan / trader_notes → 15年A股老兵语气，口语实战

═ 大盘环境 ═
{market_narrative}

═ 股票信息 ═
股票: {name}
行业: {industry or '未知'} | 策略: {strategy or '未分类'}
今日: {'涨停' if is_limit_up else '大阳线' if is_big_yang else '正常波动'}，涨幅 {pct_chg:.2f}%，收盘 {close_price:.2f}  (注: 该股为{limit_pct}%涨跌幅限制)
{limit_warning}
═ 均线位置 ═
{ma_info}
→ 盘面语言: {ma_narrative}
{atr_hint}

═ 追高风险 ═
{chase_risk}

═ 三维得分 ═
  技术面: {scores.get('tech_score',0)}/100  宏观面: {scores.get('macro_score',0)}/100  情绪面: {scores.get('sentiment_score',0)}/100
  总分: {scores.get('total_score',0)}/100  |  共振: {"强共振 Φ=1.15" if states.get("resonance_strength") == "strong" else ("弱共振 Φ=1.08" if states.get("resonance_strength") == "weak" else "未触发")}

═ 技术面加减分 ═
{tech_detail}

═ 主线雷达 ═
{theme_block}

═ 市值风格 ═
{style_block}

═ 私域情绪 ═
{sent_block}

═ VCP 结构 ═
  基底上沿: {base_high_str} | 枢轴低点: {pivot_low_str}
  基底深度: {base_depth:.1f}% | 突破状态: {breakout_status or '无明显基底结构'}
  结构解读: {breakout_semantic or '趋势运行中，无明显基底形态'}
  宏观仓位上限: {max_position}%
  20日ATR: {atr20:.2f}

═ 输出要求 ═
1. evaluation: 100-180字专业投研评价。提炼核心亮点和主要风险，有共振加成点明其意义。用客观分析语气，不要口语化
2. trade_plan 含以下字段（以下部分用老兵实战语气）：
   - entry_price: 建议入场价。如果追高风险高，填回踩均线的价格（如 MA10 附近）；如果涨停，填0并在trader_notes说明
   - stop_loss: 实战止损价。优先参考 ATR 动态止损（close - 1.5~2.5×ATR）或 MA20，取更紧的那个。不要用 pivot_low！
   - target_price: 目标价。已突破→量度升幅目标；未突破→基底上沿。无基底→用 close×(1+基底深度/100) 或前高阻力位
   - position_pct: 建议仓位%。追高风险高→减半；共振加成→上浮10%；涨停买不到→填0
   - risk_reward_ratio: 盈亏比，格式"1:2.5"。计算方式: (target-entry):(entry-stop)。<1:1.5 需在 evaluation 里提示不划算
   - trader_notes: 80-150字老兵实战点评。用口语化中文（如"老铁"、"别上头"），给出具体的操作建议、关键观察点、什么情况下止损/加仓
3. ⚠️ 自我反思（内化执行，不在JSON中输出）：在给出最终 trade_plan 前，先扮演最苛刻的风险审计员，从逻辑上找出这个计划最可能失败的三个漏洞（例如：止损太近会被扫、目标价过于乐观、忽略了XX技术矛盾），然后修正你的计划，输出修正后的最终版本
4. 直接返回 JSON，格式:\n{{"evaluation": "...", "trade_plan": {{"entry_price": 0, "stop_loss": 0, "target_price": 0, "position_pct": 0, "risk_reward_ratio": "", "trader_notes": ""}}}}"""

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是AlphaRadar AI投研助手。evaluation用专业分析师语气，trade_plan/trader_notes用老兵实战语气。只返回JSON，不要markdown包裹，不要任何额外解释。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 1024,
        "thinking": {"type": "disabled"},
    }).encode("utf-8")

    try:
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"].strip()
        # 清理可能的 markdown 代码块包裹
        if content.startswith("```"):
            lines = content.split("\n")
            content = "\n".join(lines[1:]) if len(lines) > 1 else content[3:]
            if content.rstrip().endswith("```"):
                content = content.rstrip()[:-3]
        parsed = json.loads(content)
        return {
            "evaluation": parsed.get("evaluation", ""),
            "trade_plan": parsed.get("trade_plan", {}),
        }
    except Exception as e:
        print(f"    [AI_EVAL] DeepSeek 调用失败: {e}")
        return empty


def run_scoring_engine(date: str = None, dry_run: bool = False) -> List[Dict[str, Any]]:
    """V3.8 打分引擎主入口。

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
    print(f"AlphaRadar V3.8 — 三维决策打分融合引擎")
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

                # ── AI 总评 + 交易计划生成（仅非 dry_run + API 已配置时） ──
                if not dry_run and DEEPSEEK_API_KEY:
                    ai_result = generate_ai_evaluation(sig, result)
                    if ai_result.get("evaluation"):
                        result["ai_evaluation"] = ai_result["evaluation"]
                    if ai_result.get("trade_plan"):
                        result["trade_plan"] = ai_result["trade_plan"]

                if not dry_run:
                    _update_signal_score(conn, date, ts_code, result)

                results.append(result)
                scored += 1

                resonance_tag = ""
                if result["scoring_engine"]["engine_states"]["resonance_strength"] == "strong":
                    resonance_tag = " ★强共振★"
                elif result["scoring_engine"]["engine_states"]["resonance_strength"] == "weak":
                    resonance_tag = " ☆弱共振☆"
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
        print(f"[SCORING] V3.8 打分完成")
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
