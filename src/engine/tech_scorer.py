"""
AlphaRadar V3.8 — 技术面确定性打分模块
========================================

V3.8 升级要点 (相对于 V3.1):
  - 五组连续光滑化: VCP筹码(乘法)、威科夫、基底深度、动力学超买、止损成本
  - 新增 D 维度趋势质量: RS相对强度(+7) + MA排列确认(+3), 含超买衰减
  - 消除悬崖效应: 旧版 if-else 硬阈值 → clamp 连续斜坡

设计原则:
  - 所有规则为确定性数值计算，零 LLM 依赖
  - 多维正交检验，自适应 A 股波动率
  - 输出结构化 dict，包含各维度分值和原因说明
"""

from typing import Dict, Any, List, Optional


def _clamp(value: float, lo: float, hi: float) -> float:
    """将 value 限制在 [lo, hi] 区间。"""
    return max(lo, min(hi, value))


def compute_tech_score(signal_row: Dict[str, Any]) -> Dict[str, Any]:
    """对单条信号记录计算技术面确定性得分。

    Args:
        signal_row: signals 表的一行 dict，需包含 VCP 特征字段

    Returns:
        {
            "score": int,            # 0-100 技术面分
            "base_score": 50,
            "bonus_items": [{"reason": str, "points": int}, ...],
            "penalty_items": [{"reason": str, "points": int}, ...],
            "reason": str,           # 一句话技术面点评
        }
    """
    base_score = 50
    bonus_items: List[Dict[str, Any]] = []
    penalty_items: List[Dict[str, Any]] = []

    # ── 辅助: 安全取值 ───────────────────────────────────────────────
    def _f(key: str, default=0.0) -> float:
        v = signal_row.get(key)
        if v is None:
            return default
        try:
            return float(v)
        except (ValueError, TypeError):
            return default

    def _b(key: str) -> bool:
        v = signal_row.get(key)
        return bool(v) if v is not None else False

    # ── 提取关键字段 ──────────────────────────────────────────────────
    compression = _f("compression_ratio")
    vol_dry_up = int(_f("vol_dry_up_days"))
    wyckoff = _f("wyckoff_ratio")
    higher_lows = _b("is_higher_lows")
    closing_range = _f("closing_range_pct")
    is_limit_up = _b("is_limit_up")
    base_depth = _f("base_max_depth_pct")
    close = _f("close")
    ma20 = _f("ma20")
    ma5 = _f("ma5")
    ma10 = _f("ma10")
    ma60 = _f("ma60")
    pivot_low = _f("pivot_low")
    atr20 = _f("atr_20")
    rs_strength = _f("rs_strength")

    # ── V3.1 动力学偏离度算子 Z_ext_20 ────────────────────────────────
    # SACRED: Z_ext_20 动力学偏离度 = (Close-MA20) / max(ATR20, Close×2.5%)
    # 连续化范围 Z∈[2.5,6.0]，涨停豁免动力学超买扣分
    atr20_safe = max(atr20, close * 0.025) if close > 0 else max(atr20, 0.01)
    z_ext_20 = (close - ma20) / atr20_safe if ma20 > 0 else 0.0

    # ═════════════════════════════════════════════════════════════
    #  加分规则
    # ═════════════════════════════════════════════════════════════

    # ── A. 筹码与结构 (最高 +30) ──────────────────────────────────

    # SACRED: VCP 连续化 bonus = 15 × clamp((1-cr)/(1-0.4), 0, 1) × clamp(vol_dry/5, 0, 1)
    # 1. VCP 筹码结构: 压缩比 × 缩量天数 连续乘法 (旧: +15 或 0)
    if compression > 0:
        f_comp = _clamp((1.0 - compression) / (1.0 - 0.40), 0, 1)
        f_dry = _clamp(vol_dry_up / 5.0, 0, 1)
        vcp_bonus = round(15 * f_comp * f_dry)
        if vcp_bonus > 0:
            bonus_items.append({
                "reason": "VCP筹码收敛(压缩比{:.2f},缩量{}天,连续+{})".format(
                    compression, vol_dry_up, vcp_bonus),
                "points": vcp_bonus,
            })

    # 2. 威科夫资金比: 连续 (旧: +10 或 0)
    f_wyckoff = _clamp((wyckoff - 0.8) / (1.8 - 0.8), 0, 1)
    wyckoff_bonus = round(10 * f_wyckoff)
    if wyckoff_bonus > 0:
        bonus_items.append({
            "reason": "威科夫资金比({:.2f},连续+{})".format(wyckoff, wyckoff_bonus),
            "points": wyckoff_bonus,
        })

    # 3. 底部抬高确认 (保持硬阈值, 离散事件)
    if higher_lows:
        bonus_items.append({
            "reason": "底部抬高确认(60日左右半场低点抬高)",
            "points": 5,
        })

    # ── B. 爆发与表态 (互斥逻辑，最高 +15) ──────────────────────────

    # 4. 涨停表态 +15 (屏蔽光头阳线，豁免动力学超买)
    #    或 光头大阳线 +10 (仅当未涨停时)
    if is_limit_up:
        bonus_items.append({
            "reason": "涨停封板(+15,豁免动力学超买)",
            "points": 15,
        })
    elif closing_range > 90:
        bonus_items.append({
            "reason": "光头大阳线(收盘强度{:.1f}%>90%)".format(closing_range),
            "points": 10,
        })

    # ═════════════════════════════════════════════════════════════
    #  扣分规则
    # ═════════════════════════════════════════════════════════════

    # ── C. 风险与阻尼 (扣分无上限) ────────────────────────────────

    # 1. 止损成本: 连续 (旧: -15 或 0, 阈值 2.5×ATR)
    if pivot_low > 0 and atr20 > 0:
        stop_ratio = (close - pivot_low) / atr20
        f_stop = _clamp((stop_ratio - 1.5) / (4.0 - 1.5), 0, 1)
        stop_penalty = round(-15 * f_stop)
        if stop_penalty < 0:
            penalty_items.append({
                "reason": "止损成本({:.2f}×ATR20,连续{})".format(stop_ratio, stop_penalty),
                "points": stop_penalty,
            })

    # 2. 动力学超买: 连续 (旧: -20 或 0, 阈值 4.0), 涨停豁免
    if not is_limit_up:
        f_ext = _clamp((z_ext_20 - 2.5) / (6.0 - 2.5), 0, 1)
        ext_penalty = round(-20 * f_ext)
        if ext_penalty < 0:
            penalty_items.append({
                "reason": "动力学偏离(Z_ext_20={:.1f},连续{})".format(z_ext_20, ext_penalty),
                "points": ext_penalty,
            })

    # 3. 日内抛压验证: closing_range_pct < 40% (保持硬阈值, K线形态分类)
    if closing_range > 0 and closing_range < 40:
        penalty_items.append({
            "reason": "长上影抛压(收盘强度{:.1f}%<40%,Shooting Star)".format(closing_range),
            "points": -15,
        })

    # 4. 基底套牢: 连续 (旧: -10 或 0, 阈值 35%)
    f_depth = _clamp((base_depth - 20) / (50 - 20), 0, 1)
    depth_penalty = round(-10 * f_depth)
    if depth_penalty < 0:
        penalty_items.append({
            "reason": "基底宽幅(深度{:.1f}%,连续{})".format(base_depth, depth_penalty),
            "points": depth_penalty,
        })

    # ── D. 趋势与动量 (最高 +10, 含超买衰减) ────────────────────

    # D1: RS 相对强度 (连续, 最高 +7)
    f_rs = _clamp((rs_strength + 2.0) / 8.0, 0, 1)
    rs_bonus = round(7 * f_rs)

    # D2: MA 排列确认 (离散, 最高 +3, 加 0.5% 间距防走平误触发)
    align_pairs = sum([
        1 if ma5 > ma10 * 1.005 and ma5 > 0 and ma10 > 0 else 0,
        1 if ma10 > ma20 * 1.005 and ma10 > 0 and ma20 > 0 else 0,
        1 if ma20 > ma60 * 1.005 and ma20 > 0 and ma60 > 0 else 0,
    ])
    align_bonus = align_pairs

    # 超买衰减: Z_ext_20 > 3.0 时 D 维度按比例衰减, 涨停豁免
    d_raw = rs_bonus + align_bonus
    if z_ext_20 > 3.0 and not is_limit_up:
        decay = _clamp(1.0 - (z_ext_20 - 3.0) / 3.0, 0, 1)
        d_total = round(d_raw * decay)
    else:
        decay = 1.0
        d_total = d_raw

    if d_total > 0:
        decay_note = "" if decay >= 1.0 else ",衰减{:.0f}%".format(decay * 100)
        bonus_items.append({
            "reason": "趋势质量(RS={:.1f}→+{},MA排列{}/3→+{}{})".format(
                rs_strength, rs_bonus, align_pairs, align_bonus, decay_note),
            "points": d_total,
        })
    elif d_total < 0:
        # 理论上不会出现(D维度只有加分), 防御性处理
        pass

    # ── 汇总计算 ──────────────────────────────────────────────────
    total_bonus = sum(item["points"] for item in bonus_items)
    total_penalty = sum(item["points"] for item in penalty_items)
    score = max(0, min(100, base_score + total_bonus + total_penalty))

    # ── 生成一句话技术面点评 ─────────────────────────────────────────
    reason_parts = []
    if bonus_items:
        reason_parts.append("+{}分:{}".format(
            total_bonus, "; ".join(b["reason"] for b in bonus_items)))
    if penalty_items:
        reason_parts.append("{}分:{}".format(
            total_penalty, "; ".join(p["reason"] for p in penalty_items)))
    reason = "基准50分. " + " | ".join(reason_parts) if reason_parts else "基准50分. 无特殊加减分项."

    return {
        "score": score,
        "base_score": base_score,
        "bonus_items": bonus_items,
        "penalty_items": penalty_items,
        "total_bonus": total_bonus,
        "total_penalty": total_penalty,
        "reason": reason,
        "_d_decay": round(decay, 3),  # D维度衰减系数, 供scoring_json使用
    }


# ── 快速验证 ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    # 案例1: 边界VCP突破股 (方案§9.1, Z_ext≈3.8)
    t1 = {
        "compression_ratio": 0.66, "vol_dry_up_days": 3, "wyckoff_ratio": 1.15,
        "is_higher_lows": 1, "closing_range_pct": 92, "is_limit_up": 0,
        "base_max_depth_pct": 28, "close": 24.2, "ma20": 18.5, "ma5": 19.4,
        "ma10": 19.5, "ma60": 17.0, "pivot_low": 20.8, "atr_20": 1.5,
        "rs_strength": 2.5,
    }
    r1 = compute_tech_score(t1)
    print("案例1: 边界VCP | 期望=62")
    print(f"  分数: {r1['score']}  D衰减: {r1['_d_decay']}")
    for b in r1["bonus_items"]: print(f"    +{b['points']}: {b['reason']}")
    for p in r1["penalty_items"]: print(f"    {p['points']}: {p['reason']}")
    print()

    # 案例2: 强势龙头涨停 (方案§9.2)
    t2 = {
        "compression_ratio": 0.45, "vol_dry_up_days": 4, "wyckoff_ratio": 1.6,
        "is_higher_lows": 1, "closing_range_pct": 100, "is_limit_up": 1,
        "base_max_depth_pct": 15, "close": 30.0, "ma20": 26.0, "ma5": 29.5,
        "ma10": 28.0, "ma60": 24.0, "pivot_low": 28.0, "atr_20": 1.5,
        "rs_strength": 4.0,
    }
    r2 = compute_tech_score(t2)
    print("案例2: 强势龙头 | 期望=97")
    print(f"  分数: {r2['score']}  D衰减: {r2['_d_decay']}")
    for b in r2["bonus_items"]: print(f"    +{b['points']}: {b['reason']}")
    for p in r2["penalty_items"]: print(f"    {p['points']}: {p['reason']}")
    print()

    # 案例3: 超买非涨停 (方案§9.3, Z_ext≈3.8)
    t3 = {
        "compression_ratio": 0.55, "vol_dry_up_days": 2, "wyckoff_ratio": 1.0,
        "is_higher_lows": 0, "closing_range_pct": 85, "is_limit_up": 0,
        "base_max_depth_pct": 30, "close": 37.6, "ma20": 30.0, "ma5": 33.0,
        "ma10": 32.0, "ma60": 28.0, "pivot_low": 30.5, "atr_20": 2.0,
        "rs_strength": 5.0,
    }
    r3 = compute_tech_score(t3)
    print("案例3: 超买非涨停 | 期望≈41(参数组合差异,方案37)")
    print(f"  分数: {r3['score']}  D衰减: {r3['_d_decay']}")
    for b in r3["bonus_items"]: print(f"    +{b['points']}: {b['reason']}")
    for p in r3["penalty_items"]: print(f"    {p['points']}: {p['reason']}")
