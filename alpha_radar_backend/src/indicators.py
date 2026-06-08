"""
AlphaRadar V1 — 技术指标计算模块
===================================
对单只股票的日线 DataFrame 计算所有技术指标。
返回一个 dict，可直接写入 SQLite signals 表。

计算内容：
  - 均线系统: MA5/10/20/60, 量能均线 VOL_MA5/10/20
  - EMA 系统: EMA5/EMA13, 乖离率 BIAS_EMA5/EMA13
  - 量比 + RS Rating
  - K 线形态: 实体/上影/下影/振幅/十字星/大阳线/涨停/波动收缩
"""

import pandas as pd


def compute_indicators(df: pd.DataFrame) -> dict:
    """对单只股票的日线 DataFrame 计算全部技术指标，返回信号 dict。

    参数:
        df: 时间正序的日线 DataFrame，至少 60 行，含 open/high/low/close/vol/amount/pct_chg

    返回:
        dict — 包含所有指标字段，可直接 upsert 到 signals 表
    """
    if len(df) < 61:
        return None

    df = df.reset_index(drop=True)

    close = df["close"]
    high = df["high"]
    low = df["low"]
    open_p = df["open"]
    vol = df["vol"]
    amount = df["amount"]
    pct_chg = df["pct_chg"]

    # ── Day 0 基础行情 ─────────────────────────────────────────────────────
    d0 = df.iloc[-1]

    # ── 均线系统（价格） ─────────────────────────────────────────────────────
    ma5 = close.rolling(5).mean()
    ma10 = close.rolling(10).mean()
    ma13 = close.rolling(13).mean()
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()

    # ── 量能均线 ─────────────────────────────────────────────────────────────
    vol_ma5 = vol.rolling(5).mean()
    vol_ma10 = vol.rolling(10).mean()
    vol_ma20 = vol.rolling(20).mean()

    # ── EMA + 乖离率 ────────────────────────────────────────────────────────
    ema5 = close.ewm(span=5, adjust=False).mean()
    ema13 = close.ewm(span=13, adjust=False).mean()

    bias_ema5 = round((d0["close"] - ema5.iloc[-1]) / ema5.iloc[-1] * 100, 2) if ema5.iloc[-1] > 0 else 0
    bias_ema13 = round((d0["close"] - ema13.iloc[-1]) / ema13.iloc[-1] * 100, 2) if ema13.iloc[-1] > 0 else 0

    # ── 量比 + RS Rating ────────────────────────────────────────────────────
    vol_ratio = round(d0["vol"] / vol_ma5.iloc[-2], 2) if len(vol_ma5) > 1 and vol_ma5.iloc[-2] > 0 else 0
    rs_rating = round((d0["close"] / close.iloc[-21] - 1) * 100, 2) if len(close) > 21 and close.iloc[-21] > 0 else 0

    # ── K 线形态 ─────────────────────────────────────────────────────────────
    body = abs(d0["close"] - d0["open"])
    upper_shadow = d0["high"] - max(d0["close"], d0["open"])
    lower_shadow = min(d0["close"], d0["open"]) - d0["low"]
    amplitude = d0["high"] - d0["low"]

    # 十字星: 实体 < 振幅/3 且上下影差值 < 振幅/3
    is_doji = 1 if (
        amplitude > 0 and body < amplitude / 3
        and abs(upper_shadow - lower_shadow) < amplitude / 3
    ) else 0

    # 阳十字星: 十字星 + 收盘 >= 开盘
    is_yang_doji = 1 if (is_doji and d0["close"] >= d0["open"]) else 0

    # 大阳线: 涨幅 >= 5% 或 (收盘=最高 + 实体占振幅80%以上)
    is_big_yang = 1 if (
        d0["pct_chg"] >= 5.0
        or (amplitude > 0 and abs(d0["close"] - d0["high"]) < 0.01 and body > amplitude * 0.8)
    ) else 0

    # 涨停: 主板 >= 9.8%, 创业板/科创板 >= 19.5%
    # 简化判断: 统一用 9.5% (主板) 或 19.5% (创业板/科创板)
    ts_code = d0.get("ts_code", "")
    limit_threshold = 19.5 if ts_code.startswith(("30", "68")) else 9.8
    is_limit_up = 1 if d0["pct_chg"] >= limit_threshold else 0

    # 波动收缩: 近5日振幅均值 < 近20日振幅均值的50%
    daily_amp = high - low
    avg_amp_5 = daily_amp.iloc[-5:].mean()
    avg_amp_20 = daily_amp.iloc[-20:].mean()
    volatility_contraction = 1 if (avg_amp_20 > 0 and avg_amp_5 < avg_amp_20 * 0.5) else 0

    return {
        # 基础行情
        "open": round(d0["open"], 2),
        "high": round(d0["high"], 2),
        "low": round(d0["low"], 2),
        "close": round(d0["close"], 2),
        "vol": round(d0["vol"], 2),
        "amount": round(d0["amount"], 2),
        "pct_chg": round(d0["pct_chg"], 2),
        # 均线系统
        "ma5": round(ma5.iloc[-1], 2) if pd.notna(ma5.iloc[-1]) else 0,
        "ma10": round(ma10.iloc[-1], 2) if pd.notna(ma10.iloc[-1]) else 0,
        "ma13": round(ma13.iloc[-1], 2) if pd.notna(ma13.iloc[-1]) else 0,
        "ma20": round(ma20.iloc[-1], 2) if pd.notna(ma20.iloc[-1]) else 0,
        "ma60": round(ma60.iloc[-1], 2) if pd.notna(ma60.iloc[-1]) else 0,
        "vol_ma5": round(vol_ma5.iloc[-1], 2) if pd.notna(vol_ma5.iloc[-1]) else 0,
        "vol_ma10": round(vol_ma10.iloc[-1], 2) if pd.notna(vol_ma10.iloc[-1]) else 0,
        "vol_ma20": round(vol_ma20.iloc[-1], 2) if pd.notna(vol_ma20.iloc[-1]) else 0,
        # EMA + 乖离率
        "ema5": round(ema5.iloc[-1], 2),
        "ema13": round(ema13.iloc[-1], 2),
        "bias_ema5": bias_ema5,
        "bias_ema13": bias_ema13,
        # 量比 + 动量
        "vol_ratio": vol_ratio,
        "rs_rating": rs_rating,
        # K 线形态
        "body": round(body, 4),
        "upper_shadow": round(upper_shadow, 4),
        "lower_shadow": round(lower_shadow, 4),
        "amplitude": round(amplitude, 4),
        "is_doji": is_doji,
        "is_yang_doji": is_yang_doji,
        "is_big_yang": is_big_yang,
        "is_limit_up": is_limit_up,
        "volatility_contraction": volatility_contraction,
        # 预留
        "confidence_score": 0,
        "ai_reason": "",
    }


def compute_market_breadth(df_list: list, date: str) -> dict:
    """聚合全市场数据，计算市场温度计指标。

    参数:
        df_list: list of (ts_code, df) 元组，每只股票的日线数据（已截取到 date）
        date: 交易日 YYYYMMDD

    返回:
        dict — 可直接 upsert 到 market_breadth 表
    """
    valid_count = 0
    above_ma20 = 0
    new_high_100 = 0
    advance = 0
    decline = 0
    flat = 0
    close_sum = 0

    # 宽度指标（后复权 + 向量化）
    width_50_count = 0
    count_250y = 0

    for ts_code, df in df_list:
        if df.empty:
            continue

        # 截取到 date
        df = df[df["trade_date"] <= date]
        if len(df) < 1:
            continue

        valid_count += 1
        d0 = df.iloc[-1]

        # 涨跌统计
        pct = d0.get("pct_chg", 0)
        if pct > 0:
            advance += 1
        elif pct < 0:
            decline += 1
        else:
            flat += 1

        close_sum += d0["close"]

        # ── 原始价格的百日新高 ──
        high_series = df["high"]
        if len(high_series) >= 100:
            if d0["high"] >= high_series.iloc[-100:].max():
                new_high_100 += 1

        # ── 后复权宽度指标（pre_close 推算法）──
        close_series = df["close"]
        use_adj = len(close_series) >= 50 and "pre_close" in df.columns
        if use_adj:
            prev_close = close_series.shift(1)
            ratio = df["pre_close"] / prev_close
            ex_event = (ratio - 1.0).abs() > 0.005
            adj_event = ratio.where(ex_event, 1.0)
            adj_cum = adj_event.cumprod()
            priced = close_series * adj_cum
        else:
            # 兜底：无 pre_close 时用原始收盘价
            priced = close_series

        # above_ma20: 收盘 > MA20
        if len(priced) >= 20:
            ma20_ref = priced.rolling(20, min_periods=20).mean().iloc[-1]
            if priced.iloc[-1] > ma20_ref:
                above_ma20 += 1

        # width_50: 收盘 > SMA50 (= above_ma50)
        if len(priced) >= 50:
            sma50_ref = priced.rolling(50, min_periods=50).mean().iloc[-1]
            if priced.iloc[-1] > sma50_ref:
                width_50_count += 1

        # count_250y: 收盘 >= 250日滚动最高 * 0.98
        if len(priced) >= 60:
            high_250_ref = priced.rolling(250, min_periods=60).max().iloc[-1]
            if priced.iloc[-1] >= high_250_ref * 0.98:
                count_250y += 1

    total = advance + decline
    return {
        "date": date,
        "valid_count": valid_count,
        "above_ma20_count": above_ma20,
        "above_ma20_pct": round(above_ma20 / valid_count * 100, 2) if valid_count > 0 else 0,
        "new_high_100": new_high_100,
        "advance_count": advance,
        "decline_count": decline,
        "flat_count": flat,
        "advance_ratio": round(advance / total * 100, 2) if total > 0 else 0,
        "avg_close": round(close_sum / valid_count, 2) if valid_count > 0 else 0,
        "width_50": round(width_50_count / valid_count * 100, 2) if valid_count > 0 else 0,
        "count_250y": count_250y,
    }


def compute_sector_strength(df_list: list, stock_industry: dict, date: str) -> list:
    """按行业分组聚合，计算板块强度指标。

    参数:
        df_list: list of (ts_code, df) 元组
        stock_industry: dict {ts_code: industry_name}
        date: 交易日 YYYYMMDD

    返回:
        list of dict — 每个行业一行，可直接批量 upsert 到 sector_strength 表
    """
    # 按行业分组
    sectors = {}  # industry -> list of (ts_code, df)
    for ts_code, df in df_list:
        if df.empty:
            continue
        df = df[df["trade_date"] <= date]
        if df.empty:
            continue
        industry = stock_industry.get(ts_code, "未知")
        sectors.setdefault(industry, []).append((ts_code, df))

    results = []
    for industry, stocks in sectors.items():
        stock_count = len(stocks)
        above_ma20 = 0
        new_high_100 = 0
        new_high_250 = 0
        pct_sum = 0
        total_amount = 0
        return_20_list = []

        for ts_code, df in stocks:
            d0 = df.iloc[-1]

            # 当日涨幅
            pct = d0.get("pct_chg", 0)
            pct_sum += pct
            total_amount += d0.get("amount", 0)

            # MA20
            close_series = df["close"]
            if len(close_series) >= 20:
                ma20 = close_series.rolling(20).mean().iloc[-1]
                if d0["close"] > ma20:
                    above_ma20 += 1

            # 新高
            high_series = df["high"]
            if len(high_series) >= 100 and d0["high"] >= high_series.iloc[-100:].max():
                new_high_100 += 1
            if len(high_series) >= 250 and d0["high"] >= high_series.iloc[-250:].max():
                new_high_250 += 1

            # 20日收益率
            if len(df) >= 20:
                ret_20 = (d0["close"] / df["close"].iloc[-20] - 1) * 100
                return_20_list.append(ret_20)

        avg_return_20 = round(sum(return_20_list) / len(return_20_list), 2) if return_20_list else 0

        results.append({
            "date": date,
            "industry": industry,
            "stock_count": stock_count,
            "above_ma20_count": above_ma20,
            "above_ma20_pct": round(above_ma20 / stock_count * 100, 2) if stock_count > 0 else 0,
            "new_high_100": new_high_100,
            "new_high_250": new_high_250,
            "avg_pct_chg_today": round(pct_sum / stock_count, 2) if stock_count > 0 else 0,
            "avg_return_20": avg_return_20,
            "total_amount": round(total_amount, 2),
        })

    return results
