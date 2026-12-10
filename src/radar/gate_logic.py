"""
AlphaRadar V1 — 宽度闸门纯逻辑
================================
与 I/O 无关的纯函数，供 market_radar.py 与 tests/smoke_test.py 共用。
"""


def compute_breadth_gate(
    count_250y,
    count_250y_ma10,
    width_50,
    width_50_ma10,
    total_amount: float | None = None,
    min_total_amount: float = 0.0,
) -> dict:
    """宽度闸门判定（纯函数）。

    规则:
      c250_strong = count_250y >= count_250y_ma10  (含当日 MA10, 等价于前 9 日均值)
      w50_strong  = width_50  >= width_50_ma10     (同口径)
      amount_ok   = min_total_amount <= 0 或 total_amount 缺失/0(接口降级) 或 total_amount >= min_total_amount
      双强且流动性达标 -> OPEN (允许开新仓)
      其余 -> CLOSED (禁止开新仓, 一强一弱或缩量均关门)
      MA10 为 0/None (无历史) -> CLOSED, broken_leg="insufficient"

    返回: {
        "gate": "OPEN" | "CLOSED",
        "broken_leg": "none" | "c250" | "w50" | "both" | "amount" | "insufficient",
    }
    """
    if not count_250y_ma10 or not width_50_ma10:
        return {"gate": "CLOSED", "broken_leg": "insufficient"}

    c250_strong = (count_250y or 0) >= count_250y_ma10
    w50_strong = (width_50 or 0) >= width_50_ma10

    if not c250_strong and not w50_strong:
        return {"gate": "CLOSED", "broken_leg": "both"}
    if not c250_strong or not w50_strong:
        return {"gate": "CLOSED", "broken_leg": "c250" if not c250_strong else "w50"}

    amount_degraded = False
    if min_total_amount and min_total_amount > 0:
        if total_amount is None or float(total_amount) <= 0:
            amount_degraded = True
        elif float(total_amount) < float(min_total_amount):
            return {"gate": "CLOSED", "broken_leg": "amount", "amount_degraded": False}

    return {"gate": "OPEN", "broken_leg": "none", "amount_degraded": amount_degraded}


def compute_freezing_point_alert(
    breadth_gate: str | None,
    width_50: float | None,
    recent_widths: list[float] | None = None,
) -> dict:
    """熊市情绪冰点左侧观察提示（纯展示，不改变 breadth_gate 开仓规则）。

    规则:
      - 仅在 breadth_gate == "CLOSED" 时评估
      - width_50 <= 15%                    -> deep_freeze (深度冰点观察区)
      - 近 5 日最低 width_50 <= 15% 且回升 -> rebound_watch (冰点回升观察期)
      - width_50 <= 30%                    -> cold (弱市低位区)
    """
    if breadth_gate != "CLOSED" or width_50 is None:
        return {"active": False, "level": "none", "label": "", "hint": ""}

    w = float(width_50)
    if w <= 15.0:
        return {
            "active": True,
            "level": "deep_freeze",
            "label": "深度冰点观察区",
            "hint": (
                f"50日线上占比 {w:.1f}% 已落入 <=15% 极端冰点；"
                "仍禁止追突破，重点观察宽度底背离与逆势抗跌主线"
            ),
        }

    valid_recent = [float(x) for x in (recent_widths or []) if x is not None]
    if valid_recent:
        window = valid_recent[-5:]
        min_recent = min(window)
        # 要求当日宽度较前一交易日确实在回升，避免二次探底日误判为“冰点回升”
        prev_day = window[-2] if len(window) >= 2 else None
        rising_today = prev_day is None or w > prev_day
        if min_recent <= 15.0 and w > min_recent and rising_today:
            return {
                "active": True,
                "level": "rebound_watch",
                "label": "冰点回升观察期",
                "hint": (
                    f"宽度由近5日低点 {min_recent:.1f}% 回升至 {w:.1f}%，但闸门仍 CLOSED；"
                    "禁止提前追高，等待新高家数同步站上 MA10"
                ),
            }

    if w <= 30.0:
        return {
            "active": True,
            "level": "cold",
            "label": "弱市低位区",
            "hint": f"宽度 {w:.1f}% 处于 30% 以下且闸门关闭，保持空仓/轻仓耐心等待",
        }

    return {"active": False, "level": "none", "label": "", "hint": ""}
