"""
AlphaRadar V1 — 量化特征提取引擎 V2.2 (向下兼容重构版)
========================================================
基于 Mark Minervini 的 VCP 理论与 Wyckoff 资金分析法，对日线
DataFrame 进行深度形态特征提取。输出 Flat Dict，与主项目
compute_indicators() + extract_vcp_features() 的输出规范完全对齐。

V2.2 重构变更:
  1. 乖离率: MA-based → EMA-based (bias_ema5 / bias_ema13)
  2. 涨停判定: 单一 9.5% → 主板 9.8% / 科创创业板 19.5% 双轨
  3. 输出格式: 嵌套 JSON → Flat Dict (align with signals 表字段)
  4. 鲁棒性: 数据不足 → 全 0 兜底 | 全链路 NaN 防御

输入: 日线 DataFrame (open/high/low/close/vol/amount/pct_chg，正序)
输出: dict — 包含 16 个量化特征字段，可直接 merge 到 signals 表
"""

import pandas as pd
import numpy as np


def extract_quant_features(df: pd.DataFrame, ts_code: str = "") -> dict:
    """对单只股票的日线 DataFrame 提取完整量化特征。

    参数:
        df: 时间正序的日线 DataFrame，至少 100 行。
            列名兼容大小写 (Open/High/Low/Close/Volume → 内部归一化)。
        ts_code: 股票代码 (如 "000001.SZ")，用于涨停双轨判断。

    返回:
        dict — 16 字段 Flat Dict (与项目 signals 表 + VCP 特征完全兼容)
    """
    # ═════════════════════════════════════════════════════════════════════
    #  0. 默认值 (数据不足 / 异常时兜底，全部安全 0 值)
    # ═════════════════════════════════════════════════════════════════════
    default = {
        # ── VCP 形态特征 (对齐 src/engine/feature_extractor.py) ──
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
        # ── 技术指标 (对齐 src/engine/indicators.py) ──
        "bias_ema5": 0.0,
        "bias_ema13": 0.0,
        "is_limit_up": 0,
        # ── 辅助字段 (供 Prompt 盈亏比计算) ──
        "vol_surge_vs_ma20_ratio": 0.0,
        "current_close": 0.0,
        "day_0_low": 0.0,
    }

    if len(df) < 100:
        return default

    # ═════════════════════════════════════════════════════════════════════
    #  1. 列名归一化 (兼容大小写)
    # ═════════════════════════════════════════════════════════════════════
    df = df.copy()
    df = df.reset_index(drop=True)

    col_map = {}
    for std_name in ["open", "high", "low", "close", "vol", "amount", "pct_chg"]:
        for col in df.columns:
            if col.lower() == std_name:
                col_map[std_name] = col
                break
        if std_name not in col_map:
            # 列缺失 → 无法计算，返回默认值
            return default

    rename_map = {v: k for k, v in col_map.items()}
    df.rename(columns=rename_map, inplace=True)

    close = df["close"]
    high = df["high"]
    low = df["low"]
    open_p = df["open"]
    vol = df["vol"]
    pct_chg = df["pct_chg"]

    d0 = df.iloc[-1]

    # ═════════════════════════════════════════════════════════════════════
    #  2. EMA + 乖离率 (替换旧版 distance_to_ma5/ma20)
    #     公式: bias = (close - ema) / ema × 100
    # ═════════════════════════════════════════════════════════════════════
    ema5 = close.ewm(span=5, adjust=False).mean()
    ema13 = close.ewm(span=13, adjust=False).mean()

    ema5_val = ema5.iloc[-1] if (len(ema5) > 0 and not pd.isna(ema5.iloc[-1])) else 0.0
    ema13_val = ema13.iloc[-1] if (len(ema13) > 0 and not pd.isna(ema13.iloc[-1])) else 0.0

    bias_ema5 = round((float(d0["close"]) - ema5_val) / ema5_val * 100, 2) if ema5_val > 0 else 0.0
    bias_ema13 = round((float(d0["close"]) - ema13_val) / ema13_val * 100, 2) if ema13_val > 0 else 0.0

    # ═════════════════════════════════════════════════════════════════════
    #  3. 真实波幅 (True Range → ATR5 / ATR20 / ATR60)
    #     TR = max(H, PrevC) - min(L, PrevC)
    # ═════════════════════════════════════════════════════════════════════
    prev_close = close.shift(1)
    tr = pd.concat([high, prev_close], axis=1).max(axis=1) - \
         pd.concat([low, prev_close], axis=1).min(axis=1)

    atr_5 = tr.rolling(window=5).mean()
    atr_20 = tr.rolling(window=20).mean()
    atr_60 = tr.rolling(window=60).mean()

    # 当日 ATR 值 (用于展示)
    atr_5_val = float(atr_5.iloc[-1]) if (len(atr_5) > 0 and not pd.isna(atr_5.iloc[-1])) else 0.0
    atr_20_val = float(atr_20.iloc[-1]) if (len(atr_20) > 0 and not pd.isna(atr_20.iloc[-1])) else 0.0
    atr_60_val = float(atr_60.iloc[-1]) if (len(atr_60) > 0 and not pd.isna(atr_60.iloc[-1])) else 0.0

    # 波动率收敛比: ATR5[-2] / ATR60[-2]
    # 取突破前一天，避免突破当日放量/大阳线污染
    compression_ratio = 1.0
    if len(atr_60) > 1:
        a5 = atr_5.iloc[-2]
        a60 = atr_60.iloc[-2]
        if (not pd.isna(a5)) and (not pd.isna(a60)) and a60 > 0:
            compression_ratio = float(a5 / a60)

    # ═════════════════════════════════════════════════════════════════════
    #  4. 威科夫资金流 (Wyckoff Volume Ratio)
    #     过去 20 天 (排除今日) 上涨日成交量 / 下跌日成交量
    # ═════════════════════════════════════════════════════════════════════
    lookback_20d = df.iloc[-21:-1]
    up_vol = lookback_20d.loc[lookback_20d["close"] > lookback_20d["open"], "vol"].sum()
    down_vol = lookback_20d.loc[lookback_20d["close"] < lookback_20d["open"], "vol"].sum()
    wyckoff_ratio = round(float(up_vol / down_vol), 2) if down_vol > 0 else 99.9

    # ═════════════════════════════════════════════════════════════════════
    #  5. 形态基底 (Base Structure) — 阻力位 / 深度 / 底部抬高
    # ═════════════════════════════════════════════════════════════════════
    lookback_60d = df.iloc[-61:-1] if len(df) >= 61 else df.iloc[:-1]
    base_high_price = float(lookback_60d["high"].max()) if len(lookback_60d) > 0 else 0.0
    base_low_price = float(lookback_60d["low"].min()) if len(lookback_60d) > 0 else 0.0
    base_depth_pct = (base_high_price - base_low_price) / base_high_price if base_high_price > 0 else 0.0

    # 底部抬高 (Higher Lows): 60 天切左右两半 (各 30 天)
    is_higher_lows = 0
    if len(df) >= 61:
        left_low = float(df.iloc[-61:-31]["low"].min()) if len(df.iloc[-61:-31]) > 0 else 0.0
        right_low = float(df.iloc[-31:-1]["low"].min()) if len(df.iloc[-31:-1]) > 0 else 0.0
        is_higher_lows = 1 if right_low > left_low else 0

    # 枢轴低点 (Pivot Low): 近 15 个交易日最低价
    pivot_low = float(low.iloc[-16:-1].min()) if len(low) >= 16 else float(low.iloc[:-1].min())

    # ═════════════════════════════════════════════════════════════════════
    #  6. 锁仓缩量 (Vol Dry-up Days)
    #     突破前 10 天，成交量 < vol_ma20 × 0.65 的天数
    # ═════════════════════════════════════════════════════════════════════
    vol_ma20 = vol.rolling(window=20).mean()
    pre_breakout_10d = df.iloc[-11:-1]
    vol_ma20_slice = vol_ma20.iloc[-11:-1]

    dry_up_mask = pre_breakout_10d["vol"].values < (vol_ma20_slice.values * 0.65)
    vol_dry_up_days = int(np.sum(dry_up_mask)) if len(dry_up_mask) > 0 else 0

    # ═════════════════════════════════════════════════════════════════════
    #  7. 涨停双轨判断 (主板 9.8% | 科创/创业板 19.5%)
    #     对齐 src/engine/indicators.py:86-90
    # ═════════════════════════════════════════════════════════════════════
    ts_code_str = str(ts_code) if ts_code else str(d0.get("ts_code", ""))
    limit_threshold = 19.5 if ts_code_str.startswith(("30", "68")) else 9.8
    is_limit_up = 1 if float(d0.get("pct_chg", 0)) >= limit_threshold else 0

    # ═════════════════════════════════════════════════════════════════════
    #  8. 收盘强度 (Closing Range %)
    #     (Close - Low) / (High - Low) × 100
    #     一字涨停板修复: High=Low 时分母为 0
    # ═════════════════════════════════════════════════════════════════════
    range_t0 = float(d0["high"] - d0["low"])

    if range_t0 == 0:
        # 一字板判定: 涨幅 >= 涨停阈值 × 0.95
        pct = float(d0.get("pct_chg", 0))
        if pct >= limit_threshold * 0.95:
            closing_range_pct = 100.0      # 一字涨停 = 最强动能
        else:
            closing_range_pct = 0.0        # 一字跌停 / 停牌
    else:
        closing_range_pct = (float(d0["close"]) - float(d0["low"])) / range_t0 * 100

    # ═════════════════════════════════════════════════════════════════════
    #  9. 量能爆发倍数 (Vol Surge vs MA20)
    #     当日成交量 / 20 日均量
    # ═════════════════════════════════════════════════════════════════════
    vol_ma20_d0 = float(vol_ma20.iloc[-1]) if (len(vol_ma20) > 0 and not pd.isna(vol_ma20.iloc[-1])) else 1.0
    vol_surge_vs_ma20_ratio = round(float(d0["vol"]) / vol_ma20_d0, 2) if vol_ma20_d0 > 0 else 0.0

    # ═════════════════════════════════════════════════════════════════════
    #  10. 构建 Flat Dict 输出
    # ═════════════════════════════════════════════════════════════════════
    return {
        # VCP 形态特征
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
        # 技术指标
        "bias_ema5": bias_ema5,
        "bias_ema13": bias_ema13,
        "is_limit_up": is_limit_up,
        # 辅助字段
        "vol_surge_vs_ma20_ratio": vol_surge_vs_ma20_ratio,
        "current_close": round(float(d0["close"]), 2),
        "day_0_low": round(float(d0["low"]), 2),
    }


# ==========================================
# 测试运行
# ==========================================
if __name__ == "__main__":
    import json

    # 模拟 120 天日线数据 (000001.SZ 平安银行)
    np.random.seed(42)
    n_days = 120
    dates = pd.date_range(end="2026-06-08", periods=n_days, freq="B")

    # 模拟价格走势: 前 80 天盘整 + 后 40 天缓慢上升
    base_price = 16.0
    trend = np.linspace(0, 1, n_days)
    noise = np.random.randn(n_days) * 0.3
    close_prices = base_price + trend * 2.5 + noise

    highs = close_prices + np.abs(np.random.randn(n_days) * 0.4)
    lows = close_prices - np.abs(np.random.randn(n_days) * 0.4)
    opens = lows + np.random.rand(n_days) * (highs - lows)

    # 最后一天模拟放量突破
    highs[-1] = close_prices[-1] * 1.02
    lows[-1] = close_prices[-2] * 0.995

    volumes = np.random.randint(5000000, 15000000, n_days)
    volumes[-1] = volumes[-1] * 3  # 突破日放量

    df = pd.DataFrame({
        "open": opens,
        "high": highs,
        "low": lows,
        "close": close_prices,
        "vol": volumes,
        "amount": volumes * close_prices / 100,
        "pct_chg": np.diff(close_prices, prepend=close_prices[0]) / close_prices * 100,
    })

    # 最后一天涨幅 4.2% (非涨停，但强势)
    df.iloc[-1, df.columns.get_loc("pct_chg")] = 4.2

    features = extract_quant_features(df, ts_code="000001.SZ")
    print("=" * 55)
    print("V2.2 量化特征提取引擎 — 输出 Flat Dict")
    print("=" * 55)
    for k, v in features.items():
        print(f"  {k:<30s} = {v}")
    print("=" * 55)
    print(f"字段数: {len(features)} | 对齐: project signals + VCP")
    print()

    # 交叉验证: 确认 Prompt 所需字段全部存在
    prompt_required = [
        "compression_ratio", "wyckoff_ratio", "is_higher_lows",
        "vol_dry_up_days", "base_high_resistance", "base_max_depth_pct",
        "pivot_low", "atr_5", "atr_20", "atr_60", "closing_range_pct",
        "bias_ema5", "bias_ema13", "is_limit_up",
        "vol_surge_vs_ma20_ratio", "current_close", "day_0_low",
    ]
    missing = [f for f in prompt_required if f not in features]
    if missing:
        print(f"⚠️ 字段缺失: {missing}")
    else:
        print("✅ 全部 17 个 Prompt 所需字段已就绪")
