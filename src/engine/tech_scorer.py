"""
AlphaRadar V3.1 — 技术面确定性打分模块
========================================

V3.1 升级要点 (相对于 V3.0):
  - 废除 BIAS_EMA5，引入 Z_ext_20 = (Close - MA20) / max(ATR20, 0.01) 动力学偏离度算子
  - 涨停/光头阳线改为互斥逻辑 (if-else)，消除共线性双重计分
  - 止损距离 2→2.5×ATR，长上影 <60%→<40%
  - 涨停加分 +15 (含豁免动力学超买扣分)

设计原则:
  - 所有规则为确定性数值计算，零 LLM 依赖
  - 多维正交检验，自适应 A 股波动率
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
    base_depth = _f("base_max_depth_pct")
    close = _f("close")
    ma20 = _f("ma20")
    pivot_low = _f("pivot_low")
    atr20 = _f("atr_20")

    # ── V3.1 动力学偏离度算子 Z_ext_20 ────────────────────────────────
    # 动态波动率底线：取 ATR20 和 (股价×2.5%) 的最大值，防止 VCP 收敛
    # 末期 ATR 被压缩后 Z_ext_20 爆炸，误杀完美突破形态
    atr20_safe = max(atr20, close * 0.025) if close > 0 else max(atr20, 0.01)
    z_ext_20 = (close - ma20) / atr20_safe if ma20 > 0 else 0.0

    # ═════════════════════════════════════════════════════════════
    #  加分规则
    # ═════════════════════════════════════════════════════════════

    # ── A. 筹码与结构 (最高 +30) ──────────────────────────────────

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

    # 1. 静力学防线: 止损成本过高 (close - pivot_low) > 2.5 * ATR20
    if pivot_low > 0 and atr20 > 0:
        stop_distance = close - pivot_low
        if stop_distance > 2.5 * atr20:
            penalty_items.append({
                "reason": "止损成本过高(距枢轴低点{:.2f}>2.5×ATR20={:.2f})".format(
                    stop_distance, 2.5 * atr20),
                "points": -15,
            })

    # 2. 动力学防线: Z_ext_20 > 4.0 且未涨停 → 短期赶顶风险
    if z_ext_20 > 4.0 and not is_limit_up:
        penalty_items.append({
            "reason": "动力学超买(Z_ext_20={:.1f}>4.0,短期赶顶风险)".format(z_ext_20),
            "points": -20,
        })

    # 3. 日内抛压验证: closing_range_pct < 40% (Shooting Star)
    if closing_range > 0 and closing_range < 40:
        penalty_items.append({
            "reason": "长上影抛压(收盘强度{:.1f}%<40%,Shooting Star)".format(closing_range),
            "points": -15,
        })

    # 4. 套牢阻力验证: base_max_depth_pct > 35%
    if base_depth > 35:
        penalty_items.append({
            "reason": "套牢盘太重(基底深度{:.1f}%>35%)".format(base_depth),
            "points": -10,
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
    # 模拟一条高分信号 (涨停股，验证互斥逻辑)
    test_row_high = {
        "compression_ratio": 0.45,
        "vol_dry_up_days": 4,
        "wyckoff_ratio": 1.5,
        "is_higher_lows": 1,
        "closing_range_pct": 95.0,
        "is_limit_up": 1,
        "base_max_depth_pct": 20.0,
        "close": 25.0,
        "ma20": 23.0,
        "pivot_low": 22.0,
        "atr_20": 1.5,
    }
    result = compute_tech_score(test_row_high)
    print("V3.1 高分信号测试 (涨停股，验证互斥):")
    print(f"  分数: {result['score']}")
    print(f"  原因: {result['reason']}")
    print(f"  [验证] 涨停+光头阳线互斥: 仅触发涨停+15, 不双重计分")
    print()

    # 模拟一条低分信号 (Z_ext_20 超买 + 长上影)
    test_row_low = {
        "compression_ratio": 0.8,
        "vol_dry_up_days": 1,
        "wyckoff_ratio": 0.9,
        "is_higher_lows": 0,
        "closing_range_pct": 35.0,
        "is_limit_up": 0,
        "base_max_depth_pct": 40.0,
        "close": 30.0,
        "ma20": 25.0,
        "pivot_low": 20.0,
        "atr_20": 1.0,
    }
    result = compute_tech_score(test_row_low)
    print("V3.1 低分信号测试 (Z_ext_20超买+Shooting Star):")
    print(f"  分数: {result['score']}")
    print(f"  原因: {result['reason']}")
    print(f"  [验证] Z_ext_20=(30-25)/1.0=5.0>4.0, 触发动力学超买-20")
    print(f"  [验证] closing_range=35%<40%, 触发Shooting Star-15")
    print()

    # 模拟一条正常中分信号 (无极端情况)
    test_row_mid = {
        "compression_ratio": 0.55,
        "vol_dry_up_days": 3,
        "wyckoff_ratio": 1.3,
        "is_higher_lows": 1,
        "closing_range_pct": 85.0,
        "is_limit_up": 0,
        "base_max_depth_pct": 25.0,
        "close": 15.0,
        "ma20": 14.0,
        "pivot_low": 13.5,
        "atr_20": 0.8,
    }
    result = compute_tech_score(test_row_mid)
    print("V3.1 中分信号测试 (正常VCP突破):")
    print(f"  分数: {result['score']}")
    print(f"  原因: {result['reason']}")
    print(f"  [验证] Z_ext_20=(15-14)/0.8=1.25, 不触发超买")
    print(f"  [验证] 止损距离=(15-13.5)=1.5 < 2.5*0.8=2.0, 不触发止损扣分")
