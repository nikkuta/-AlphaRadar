"""
AlphaRadar V3.0 — 技术面确定性打分模块
========================================

VCP 加减分规则从 master_agent.py Prompt 中提取，代码化为确定性算法。
基准分 50，通过加分/扣分规则调整，最终 clamp 到 [0, 100]。

设计原则:
  - 所有规则为确定性数值计算，零 LLM 依赖
  - 每个计分项有明确的设计意图注释
  - 输出结构化 dict，包含各维度分值和原因说明
"""

from typing import Dict, Any, List, Optional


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
    bias_ema5 = _f("bias_ema5")
    base_depth = _f("base_max_depth_pct")
    close = _f("close")
    pivot_low = _f("pivot_low")
    atr20 = _f("atr_20")

    # ═════════════════════════════════════════════════════════════
    #  加分规则
    # ═════════════════════════════════════════════════════════════

    # 1. 筹码极度干净: compression_ratio < 0.6 且缩量天数 >= 3
    if compression > 0 and compression < 0.6 and vol_dry_up >= 3:
        bonus_items.append({
            "reason": "筹码极度干净(波动收敛比{:.2f}<0.6,缩量{}天)".format(compression, vol_dry_up),
            "points": 15,
        })

    # 2. 机构吸筹: wyckoff_ratio > 1.2
    if wyckoff > 1.2:
        bonus_items.append({
            "reason": "机构吸筹(威科夫资金比{:.2f}>1.2)".format(wyckoff),
            "points": 10,
        })

    # 3. 底部抬高确认
    if higher_lows:
        bonus_items.append({
            "reason": "底部抬高确认(60日左右半场低点抬高)",
            "points": 5,
        })

    # 4. 光头大阳线: closing_range_pct > 90%
    if closing_range > 90:
        bonus_items.append({
            "reason": "光头大阳线(收盘强度{:.1f}%>90%)".format(closing_range),
            "points": 10,
        })

    # 5. 涨停即正义: 涨停 +10, 豁免乖离扣分
    if is_limit_up:
        bonus_items.append({
            "reason": "涨停封板(豁免乖离扣分)",
            "points": 10,
        })

    # ═════════════════════════════════════════════════════════════
    #  扣分规则
    # ═════════════════════════════════════════════════════════════

    # 1. 乖离反噬: BIAS_EMA5 > 8% 且未涨停
    if bias_ema5 > 8 and not is_limit_up:
        penalty_items.append({
            "reason": "乖离反噬(BIAS_EMA5={:.1f}%>8%,追高风险)".format(bias_ema5),
            "points": -15,
        })

    # 2. 长上影抛压: closing_range_pct < 60%
    if closing_range > 0 and closing_range < 60:
        penalty_items.append({
            "reason": "长上影抛压(收盘强度{:.1f}%<60%)".format(closing_range),
            "points": -15,
        })

    # 3. 套牢盘太重: base_max_depth_pct > 35%
    if base_depth > 35:
        penalty_items.append({
            "reason": "套牢盘太重(基底深度{:.1f}%>35%)".format(base_depth),
            "points": -10,
        })

    # 4. 止损成本过高: (close - pivot_low) > 2 * ATR20
    if pivot_low > 0 and atr20 > 0:
        stop_distance = close - pivot_low
        if stop_distance > 2 * atr20:
            penalty_items.append({
                "reason": "止损成本过高(距枢轴低点{:.2f}>2×ATR20={:.2f})".format(
                    stop_distance, 2 * atr20),
                "points": -15,
            })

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
    }


# ── 快速验证 ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    # 模拟一条高分信号
    test_row_high = {
        "compression_ratio": 0.45,
        "vol_dry_up_days": 4,
        "wyckoff_ratio": 1.5,
        "is_higher_lows": 1,
        "closing_range_pct": 95.0,
        "is_limit_up": 1,
        "bias_ema5": 12.0,
        "base_max_depth_pct": 20.0,
        "close": 25.0,
        "pivot_low": 22.0,
        "atr_20": 1.5,
    }
    result = compute_tech_score(test_row_high)
    print("高分信号测试:")
    print(f"  分数: {result['score']}")
    print(f"  原因: {result['reason']}")
    print()

    # 模拟一条低分信号
    test_row_low = {
        "compression_ratio": 0.8,
        "vol_dry_up_days": 1,
        "wyckoff_ratio": 0.9,
        "is_higher_lows": 0,
        "closing_range_pct": 35.0,
        "is_limit_up": 0,
        "bias_ema5": 10.0,
        "base_max_depth_pct": 40.0,
        "close": 10.0,
        "pivot_low": 8.0,
        "atr_20": 0.5,
    }
    result = compute_tech_score(test_row_low)
    print("低分信号测试:")
    print(f"  分数: {result['score']}")
    print(f"  原因: {result['reason']}")
