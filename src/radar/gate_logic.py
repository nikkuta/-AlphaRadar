"""
AlphaRadar V1 — 宽度闸门纯逻辑
================================
与 I/O 无关的纯函数，供 market_radar.py 与 tests/smoke_test.py 共用。
"""


def compute_breadth_gate(count_250y, count_250y_ma10, width_50, width_50_ma10) -> dict:
    """宽度闸门判定（纯函数）。

    规则:
      c250_strong = count_250y >= count_250y_ma10  (含当日 MA10, 等价于前 9 日均值)
      w50_strong  = width_50  >= width_50_ma10     (同口径)
      双强 → OPEN (允许开新仓)
      其余 → CLOSED (禁止开新仓, 一强一弱也关门 — 退潮初期死亡陷阱)
      MA10 为 0/None (无历史) → CLOSED, broken_leg="insufficient"

    返回: {
        "gate": "OPEN" | "CLOSED",
        "broken_leg": "none" | "c250" | "w50" | "both" | "insufficient",
    }
    """
    if not count_250y_ma10 or not width_50_ma10:
        return {"gate": "CLOSED", "broken_leg": "insufficient"}

    c250_strong = (count_250y or 0) >= count_250y_ma10
    w50_strong = (width_50 or 0) >= width_50_ma10

    if c250_strong and w50_strong:
        return {"gate": "OPEN", "broken_leg": "none"}
    if not c250_strong and not w50_strong:
        return {"gate": "CLOSED", "broken_leg": "both"}
    return {"gate": "CLOSED", "broken_leg": "c250" if not c250_strong else "w50"}
