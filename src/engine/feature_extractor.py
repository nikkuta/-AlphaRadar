"""
AlphaRadar V1 — VCP 量化特征提取引擎
======================================
基于 Mark Minervini 的 VCP (Volatility Contraction Pattern) 理论
与 Wyckoff 资金分析法，对候选信号股进行深度形态特征提取。

核心特征维度:
  1. 波动率收敛 (ATR Compression Ratio)
  2. 威科夫资金流 (Wyckoff Volume Ratio)
  3. 底部抬高验证 (Higher Lows)
  4. 锁仓缩量特征 (Vol Dry-up Days)
  5. 基底结构与阻力 (Base Structure & Resistance)
  6. 突破日动能 (Breakout Strength)

输入: AlphaRadar 日线 DataFrame (open/high/low/close/vol/amount/pct_chg, 正序)
输出: dict，包含 11 个 VCP 特征字段，可直接 merge 到 signals 表

用法:
    from feature_extractor import extract_vcp_features
    vcp = extract_vcp_features(df)
    signal_row.update(vcp)
"""

import pandas as pd
import numpy as np


def extract_vcp_features(df: pd.DataFrame) -> dict:
    """对单只股票的日线 DataFrame 提取 VCP 形态特征。

    参数:
        df: 时间正序的日线 DataFrame，至少 100 行，含 open/high/low/close/vol/amount/pct_chg

    返回:
        dict — 包含 11 个 VCP 特征字段
    """
    # 默认值（数据不足时返回）
    default = {
        "compression_ratio": 0.0,
        "wyckoff_ratio": 0.0,
        "is_higher_lows": 0,
        "vol_dry_up_days": 0,
        "base_high_resistance": 0.0,
        "base_max_depth_pct": 0.0,
        "pivot_low": 0.0,
        "atr_5": 0.0,
        "atr_20": 0.0,
        "atr_60": 0.0,
        "closing_range_pct": 0.0,
    }

    if len(df) < 100:
        return default

    df = df.reset_index(drop=True)

    close = df["close"]
    high = df["high"]
    low = df["low"]
    open_p = df["open"]
    vol = df["vol"]
    pct_chg = df["pct_chg"]

    d0 = df.iloc[-1]

    # ═══════════════════════════════════════════════════════════════════════════
    #  1. 真实波幅 (ATR) 与 波动率收敛比 (Compression Ratio)
    # ═══════════════════════════════════════════════════════════════════════════

    # True Range = max(High, Prev_Close) - min(Low, Prev_Close)
    prev_close = close.shift(1)
    tr = pd.concat([high, prev_close], axis=1).max(axis=1) - \
         pd.concat([low, prev_close], axis=1).min(axis=1)

    atr_5 = tr.rolling(window=5).mean()
    atr_20 = tr.rolling(window=20).mean()
    atr_60 = tr.rolling(window=60).mean()

    # SACRED: compression_ratio 取突破前一天 (iloc[-2])，非当日 (iloc[-1])
    # 原因: 突破日伴随放量大阳线，ATR5 会被瞬时拉高，不能反映真实波动收敛
    atr_5_val = atr_5.iloc[-1] if not pd.isna(atr_5.iloc[-1]) else 0
    atr_20_val = atr_20.iloc[-1] if not pd.isna(atr_20.iloc[-1]) else 0
    atr_60_val = atr_60.iloc[-1] if not pd.isna(atr_60.iloc[-1]) else 0

    compression_ratio = (atr_5.iloc[-2] / atr_60.iloc[-2]) if (len(atr_60) > 1 and atr_60.iloc[-2] > 0) else 1.0

    # ═══════════════════════════════════════════════════════════════════════════
    #  2. 威科夫资金流 (Wyckoff Volume Ratio)
    #  逻辑: 过去 20 天内，上涨日总成交量 vs 下跌日总成交量
    # ═══════════════════════════════════════════════════════════════════════════

    # SACRED: wyckoff_ratio = 上涨日总成交量 / 下跌日总成交量（近20日，排除今日）
    # 判定: Close > Open 为上涨日，Close < Open 为下跌日
    # 边界: DownVol = 0 时返回 99.9（连续涨停等极端情况）
    lookback_20d = df.iloc[-21:-1]  # 排除突破当天
    up_days_vol = lookback_20d[lookback_20d["close"] > lookback_20d["open"]]["vol"].sum()
    down_days_vol = lookback_20d[lookback_20d["close"] < lookback_20d["open"]]["vol"].sum()
    if down_days_vol > 0:
        wyckoff_ratio = up_days_vol / down_days_vol
    elif up_days_vol > 0:
        wyckoff_ratio = 99.9
    else:
        wyckoff_ratio = 1.0

    # ═══════════════════════════════════════════════════════════════════════════
    #  3. 形态基底 (Base Structure) — 阻力位、深度、底部抬高
    # ═══════════════════════════════════════════════════════════════════════════

    lookback_60d = df.iloc[-61:-1] if len(df) >= 61 else df.iloc[:-1]
    base_high_price = float(lookback_60d["high"].max())
    base_low_price = float(lookback_60d["low"].min())
    base_depth_pct = (base_high_price - base_low_price) / base_high_price if base_high_price > 0 else 0

    # 底部抬高 (Higher Lows): 60 天切为左右两半
    if len(df) >= 61:
        left_base_low = float(df.iloc[-61:-31]["low"].min())
        right_base_low = float(df.iloc[-31:-1]["low"].min())
        is_higher_lows = 1 if right_base_low > left_base_low else 0
    else:
        is_higher_lows = 0

    # 近期枢轴低点 (Pivot Low): 近 15 个交易日最低价
    pivot_low = float(low.iloc[-16:-1].min()) if len(low) >= 16 else float(low.iloc[:-1].min())

    # ═══════════════════════════════════════════════════════════════════════════
    #  4. 锁仓缩量特征 (Vol Dry-up Days)
    #  突破前 10 天内，成交量萎缩至 vol_ma20 * 0.65 以下的天数
    # ═══════════════════════════════════════════════════════════════════════════

    vol_ma20 = vol.rolling(window=20).mean()
    pre_breakout_10d = df.iloc[-11:-1]
    vol_ma20_slice = vol_ma20.iloc[-11:-1]

    # SACRED: vol_dry_up_days 缩量系数 = 0.65
    # 逐日判定: Vol_i < MA20Vol_i × 0.65，统计突破前10日内满足天数
    dry_up_mask = pre_breakout_10d["vol"] < (vol_ma20_slice * 0.65)
    vol_dry_up_days = int(dry_up_mask.sum()) if len(dry_up_mask) > 0 else 0

    # ═══════════════════════════════════════════════════════════════════════════
    #  5. 收盘强度 (Closing Range %)
    #  (Close - Low) / (High - Low) * 100, 接近 100 为光头大阳线
    # ═══════════════════════════════════════════════════════════════════════════

    range_t0 = d0["high"] - d0["low"]

    # A 股一字涨停板修复: High = Low 时分母为 0
    if range_t0 <= 0:
        # 判断是否停牌/一字板
        try:
            from engine.indicators import get_limit_up_threshold
        except ImportError:
            from indicators import get_limit_up_threshold
        ts_code = str(d0.get("ts_code") or "")
        sname = str(d0.get("name") or "")
        limit_threshold = get_limit_up_threshold(ts_code, sname)
        if pd.notna(d0.get("pct_chg")) and d0["pct_chg"] >= limit_threshold * 0.95:
            closing_range_pct = 100.0  # 一字涨停 = 最强收盘
        else:
            closing_range_pct = 0.0    # 停牌或异常
    else:
        raw_cr = (d0["close"] - d0["low"]) / range_t0 * 100
        closing_range_pct = max(0.0, min(100.0, float(raw_cr)))

    # ═══════════════════════════════════════════════════════════════════════════
    #  6. 构建输出 dict
    # ═══════════════════════════════════════════════════════════════════════════

    return {
        "compression_ratio": round(float(compression_ratio), 3),
        "wyckoff_ratio": round(float(wyckoff_ratio), 2),
        "is_higher_lows": is_higher_lows,
        "vol_dry_up_days": vol_dry_up_days,
        "base_high_resistance": round(base_high_price, 2),
        "base_max_depth_pct": round(base_depth_pct * 100, 2),
        "pivot_low": round(pivot_low, 2),
        "atr_5": round(float(atr_5_val), 3),
        "atr_20": round(float(atr_20_val), 3),
        "atr_60": round(float(atr_60_val), 3),
        "closing_range_pct": round(float(closing_range_pct), 2),
    }
