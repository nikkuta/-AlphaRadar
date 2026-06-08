"""
AlphaRadar V1 — 青山五阶段交易模式识别
==========================================
[DEPRECATED] 此模块已停用，不再被任何模块引用。
青山五阶段模式信号过松（OVERSOLD_BOUNCE 占 89%），已统一为 MomentumCoarseFilter。
保留代码供将来参考，如需重新启用需重新调优阈值。

基于青山策略体系，对个股日线数据判定五种交易模式：

  1. CONTINUATION    — 上涨中继（大阳线后波动收缩，高点创新高）
  2. EMA5_SMALL      — EMA5 小平台回踩（2~4 天横盘）
  3. EMA5_LARGE      — EMA5 大平台回踩（5~7 天横盘）
  4. EMA13_PULL      — EMA13 回踩（首次回踩 EMA13 后回升）
  5. OVERSOLD_BOUNCE — 超跌企稳（跌破 EMA13 后出现止跌 K 线）
"""

import pandas as pd


def _get_ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _is_big_yang(row: pd.Series) -> bool:
    """大阳线: pct_chg >= 5% 或 (收盘接近最高 + 实体占振幅 80%)"""
    pct = row.get("pct_chg", 0)
    if pct >= 5.0:
        return True
    amp = row["high"] - row["low"]
    body = abs(row["close"] - row["open"])
    if amp > 0 and abs(row["close"] - row["high"]) < 0.01 and body > amp * 0.8:
        return True
    return False


def _is_doji(row: pd.Series) -> bool:
    """十字星: 实体 < 振幅/3 且上下影差值 < 振幅/3"""
    amp = row["high"] - row["low"]
    if amp <= 0:
        return False
    body = abs(row["close"] - row["open"])
    upper = row["high"] - max(row["close"], row["open"])
    lower = min(row["close"], row["open"]) - row["low"]
    return body < amp / 3 and abs(upper - lower) < amp / 3


def _is_hammer(row: pd.Series) -> bool:
    """锤子线: 阳线 + 下影线 > 实体*2 + 上影线 < 实体*0.3"""
    body = abs(row["close"] - row["open"])
    if body <= 0:
        return False
    upper = row["high"] - max(row["close"], row["open"])
    lower = min(row["close"], row["open"]) - row["low"]
    return row["close"] > row["open"] and lower > body * 2 and upper < body * 0.3


def detect_pattern(df: pd.DataFrame) -> str:
    """对单只股票日线数据判定交易模式。

    参数:
        df: 时间正序日线 DataFrame，至少 30 行

    返回:
        str — 模式名称，或 None（无信号）
    """
    if len(df) < 30:
        return None

    df = df.reset_index(drop=True)
    close = df["close"]
    high = df["high"]
    low = df["low"]
    ema5 = _get_ema(close, 5)
    ema13 = _get_ema(close, 13)

    d0 = df.iloc[-1]
    n = len(df)

    # ── 查找近 N 日内最近一根大阳线 ────────────────────────────────────────
    def find_last_big_yang(lookback: int) -> int:
        """返回大阳线在 df 中的 index，未找到返回 -1"""
        for i in range(n - 2, max(n - lookback - 1, -1), -1):
            if _is_big_yang(df.iloc[i]):
                return i
        return -1

    # ── 1. 上涨中继 (CONTINUATION) ─────────────────────────────────────────
    by_idx = find_last_big_yang(10)
    if by_idx >= 0:
        days_after = n - 1 - by_idx  # 大阳线之后的天数（不含大阳线）
        if 1 <= days_after <= 3:
            by_row = df.iloc[by_idx]
            by_high = by_row["high"]
            by_close = by_row["close"]

            # 检查中继条件：波动收缩 + 最高价创新高 + 收盘维持高位
            all_contracted = True
            all_new_high = True
            all_close_high = True

            for j in range(by_idx + 1, n):
                row_j = df.iloc[j]
                amp_j = row_j["high"] - row_j["low"]
                # 波动收缩：振幅 < 大阳线振幅的 60%
                by_amp = by_row["high"] - by_row["low"]
                if by_amp > 0 and amp_j > by_amp * 0.6:
                    all_contracted = False
                # 最高价创新高
                if row_j["high"] < by_high:
                    all_new_high = False
                # 收盘维持高位 (> 大阳线收盘价的 95%)
                if row_j["close"] < by_close * 0.95:
                    all_close_high = False

            # Day 0 十字星或阳十字星
            if all_contracted and all_new_high and _is_doji(d0):
                return "CONTINUATION"

    # ── 2. EMA5 小平台 (EMA5_SMALL) ──────────────────────────────────────
    by_idx = find_last_big_yang(15)
    if by_idx >= 0:
        days_after = n - 1 - by_idx
        if 2 <= days_after <= 4:
            by_close = df.iloc[by_idx]["close"]
            touches_ema5 = False
            close_above_count = 0

            for j in range(by_idx + 1, n):
                row_j = df.iloc[j]
                ema5_j = ema5.iloc[j]
                # 回踩 EMA5
                if row_j["low"] <= ema5_j * 1.01:
                    touches_ema5 = True
                if row_j["close"] > by_close:
                    close_above_count += 1

            bias = abs(d0["close"] - ema5.iloc[-1]) / ema5.iloc[-1] * 100 if ema5.iloc[-1] > 0 else 999

            if touches_ema5 and close_above_count >= days_after / 2 and bias < 2.0:
                if _is_doji(d0):
                    return "EMA5_SMALL"

    # ── 3. EMA5 大平台 (EMA5_LARGE) ──────────────────────────────────────
    by_idx = find_last_big_yang(20)
    if by_idx >= 0:
        days_after = n - 1 - by_idx
        if 5 <= days_after <= 7:
            by_low = df.iloc[by_idx]["low"]
            by_close = df.iloc[by_idx]["close"]
            close_above_count = 0
            long_upper = 0  # 长上影天数

            for j in range(by_idx + 1, n):
                row_j = df.iloc[j]
                # 最低价不低于大阳线低点
                if row_j["low"] < by_low:
                    break
                if row_j["close"] > by_close:
                    close_above_count += 1
                body_j = abs(row_j["close"] - row_j["open"])
                upper_j = row_j["high"] - max(row_j["close"], row_j["open"])
                if body_j > 0 and upper_j >= body_j:
                    long_upper += 1

            if close_above_count >= days_after / 2 and long_upper < days_after / 2:
                if _is_doji(d0):
                    return "EMA5_LARGE"

    # ── 4. EMA13 回踩 (EMA13_PULL) ───────────────────────────────────────
    # 上涨趋势: ema5 > ema13 且 ema13 斜率 > 0
    if ema5.iloc[-1] > ema13.iloc[-1] and ema13.iloc[-1] > ema13.iloc[-5]:
        # 近20日有大阳线（辨识度）
        by_idx = find_last_big_yang(20)
        if by_idx >= 0:
            # 检查是否是首次回踩 EMA13
            ever_above = False  # 曾经站上 EMA13
            touch_count = 0

            for j in range(max(by_idx, n - 30), n - 1):
                if close.iloc[j] > ema13.iloc[j]:
                    ever_above = True
                if low.iloc[j] <= ema13.iloc[j] * 1.01 and close.iloc[j] > ema13.iloc[j]:
                    touch_count += 1

            # Day 0 回踩 EMA13 并收回
            if ever_above and touch_count <= 1:
                if d0["low"] <= ema13.iloc[-1] * 1.01 and d0["close"] > ema13.iloc[-1]:
                    if _is_doji(d0):
                        return "EMA13_PULL"

    # ── 5. 超跌企稳 (OVERSOLD_BOUNCE) ────────────────────────────────────
    # 近30日内有大阳线（前期强势）
    by_idx = find_last_big_yang(30)
    if by_idx >= 0:
        # 连续3天以上 close < ema13
        below_ema13_count = 0
        for j in range(max(n - 10, 0), n - 1):
            if close.iloc[j] < ema13.iloc[j]:
                below_ema13_count += 1
            else:
                below_ema13_count = 0

        if below_ema13_count >= 3:
            # Day 0 出现止跌信号：十字星 或 锤子线
            if _is_doji(d0) or _is_hammer(d0):
                # 近期创新低
                recent_low = low.iloc[-10:].min()
                if d0["low"] <= recent_low * 1.01:
                    return "OVERSOLD_BOUNCE"

    return None
