"""
AlphaRadar V1 — 技术指标计算模块
===================================
对单只股票的日线 DataFrame 计算所有技术指标。
返回一个 dict，可直接写入 SQLite signals 表。

计算内容：
  - 均线系统: MA5/10/20/60, 量能均线 VOL_MA5
  - EMA 系统: EMA5/EMA13, 乖离率 BIAS_EMA5/EMA13
  - 量比
  - 通达信原始相对强度: RS
  - K 线形态: 实体/上影/下影/振幅/十字星/大阳线/涨停/波动收缩
"""

import pandas as pd
import numpy as np


def get_limit_up_threshold(ts_code: str, name: str = "") -> float:
    """统一的 A 股涨停判定阈值（%）：
      - ST / *ST：4.8%
      - 北交所（.BJ 或 8/4/92 开头）：29.5%
      - 创业板 / 科创板（30/68 开头）：19.5%
      - 主板默认：9.8%
    """
    code = str(ts_code or "").strip().upper()
    sname = str(name or "").strip().upper()
    if "ST" in sname or "ST" in code:
        return 4.8
    if code.endswith(".BJ") or code.startswith(("8", "4", "92")):
        return 29.5
    if code.startswith(("30", "68")):
        return 19.5
    return 9.8


# ═══════════════════════════════════════════════════════════════════════════════
#  通达信/同花顺风格原始相对强度 (RS) 指标
# ═══════════════════════════════════════════════════════════════════════════════

def calculate_original_rs(stock_df: pd.DataFrame, sh_index_df: pd.DataFrame) -> pd.DataFrame:
    """计算通达信/同花顺风格原始相对强度 (RS) 指标。

    公式 (完全对齐通达信):
        RS1 := CLOSE / INDEXC;         // 个股收盘价 ÷ 上证指数收盘价
        RSS := SUM(RS1, 20) / 20;      // RS1 的 20 日简单移动平均
        RS  := ((RS1 / RSS) - 1) * 10; // 当前比值偏离 20 日均值的百分比，放大 10 倍

    指标含义:
        RS 曲线向上 → 个股持续跑赢大盘
        RS 曲线向下 → 个股输给大盘
        正值表示个股当前相对强度高于 20 日平均，负值表示低于平均

    参数:
        stock_df:   个股日线 DataFrame，含 ['trade_date', 'close'] 列，时间正序
        sh_index_df: 上证指数日线 DataFrame，含 ['trade_date', 'close'] 列，时间正序

    返回:
        DataFrame — 含 ['date', 'rs'] 列。前 19 天 RS 为 NaN（滚动窗口未满足）。
    """
    stock = stock_df[["trade_date", "close"]].copy()
    stock["trade_date"] = stock["trade_date"].astype(str)
    stock = stock.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date", ascending=True)
    stock.rename(columns={"close": "stock_close"}, inplace=True)

    index = sh_index_df[["trade_date", "close"]].copy()
    index["trade_date"] = index["trade_date"].astype(str)
    index = index.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date", ascending=True)
    index.rename(columns={"close": "index_close"}, inplace=True)

    merged = pd.merge(stock, index, on="trade_date", how="inner")

    if merged.empty:
        return pd.DataFrame(columns=["date", "rs"])

    # SACRED: 通达信原始 RS 公式，禁止修改。
    # 公式: RS = ((CLOSE/INDEXC) / SMA(RS1,20) - 1) × 10
    # 审计: 禁止添加 250日新高/行业比较等优化。公式即规范。
    rs1 = merged["stock_close"] / merged["index_close"].replace(0, np.nan)
    rss = rs1.rolling(window=20, min_periods=20).mean()
    rs = ((rs1 / rss.replace(0, np.nan)) - 1.0) * 10.0

    result = merged[["trade_date"]].rename(columns={"trade_date": "date"})
    finite_mask = np.isfinite(rs.to_numpy(dtype=float, na_value=np.nan))
    result["rs"] = np.where(finite_mask, rs.round(2), None)

    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  技术指标计算主函数
# ═══════════════════════════════════════════════════════════════════════════════


def compute_indicators(df: pd.DataFrame, sh_index_df: pd.DataFrame = None) -> dict:
    """对单只股票的日线 DataFrame 计算全部技术指标，返回信号 dict。

    参数:
        df: 时间正序的日线 DataFrame，至少 60 行，含 open/high/low/close/vol/amount/pct_chg
        sh_index_df: 上证指数日线 DataFrame（可选，用于计算 RS 指标），含 trade_date/close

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
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()

    # ── 量能均线 ─────────────────────────────────────────────────────────────
    vol_ma5 = vol.rolling(5).mean()

    # ── EMA + 乖离率 ────────────────────────────────────────────────────────
    ema5 = close.ewm(span=5, adjust=False).mean()
    ema13 = close.ewm(span=13, adjust=False).mean()

    bias_ema5 = round((d0["close"] - ema5.iloc[-1]) / ema5.iloc[-1] * 100, 2) if ema5.iloc[-1] > 0 else 0
    bias_ema13 = round((d0["close"] - ema13.iloc[-1]) / ema13.iloc[-1] * 100, 2) if ema13.iloc[-1] > 0 else 0

    # ── 量比 ────────────────────────────────────────────────────────────────
    vol_ratio = round(d0["vol"] / vol_ma5.iloc[-2], 2) if len(vol_ma5) > 1 and vol_ma5.iloc[-2] > 0 else 0

    # ── 通达信原始相对强度 RS ──────────────────────────────────────────────
    rs_strength = None
    if sh_index_df is not None and not sh_index_df.empty:
        rs_df = calculate_original_rs(df, sh_index_df)
        if not rs_df.empty:
            target_dt = str(d0.get("trade_date", ""))
            if not target_dt or str(rs_df["date"].iloc[-1]) == target_dt:
                latest_rs = rs_df["rs"].iloc[-1]
                if pd.notna(latest_rs) and np.isfinite(float(latest_rs)):
                    rs_strength = round(float(latest_rs), 2)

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

    # 大阳线: 涨幅 >= 5% 或 (阳线 + 收盘=最高 + 实体占振幅80%以上)
    is_big_yang = 1 if (
        d0["pct_chg"] >= 5.0
        or (
            d0["close"] > d0["open"]
            and amplitude > 0
            and abs(d0["close"] - d0["high"]) < 0.01
            and body > amplitude * 0.8
        )
    ) else 0

    # 涨停: 统一走板块/ST 阈值函数
    ts_code = str(d0.get("ts_code") or "")
    sname = str(d0.get("name") or "")
    limit_threshold = get_limit_up_threshold(ts_code, sname)
    is_limit_up = 1 if d0["pct_chg"] >= limit_threshold else 0

    # 波动收缩: 近5日振幅均值 < 近20日振幅均值的50%（排除连续一字板 avg_amp_5==0）
    daily_amp = high - low
    avg_amp_5 = daily_amp.iloc[-5:].mean()
    avg_amp_20 = daily_amp.iloc[-20:].mean()
    volatility_contraction = 1 if (avg_amp_20 > 0 and avg_amp_5 > 0 and avg_amp_5 < avg_amp_20 * 0.5) else 0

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
        "ma20": round(ma20.iloc[-1], 2) if pd.notna(ma20.iloc[-1]) else 0,
        "ma60": round(ma60.iloc[-1], 2) if pd.notna(ma60.iloc[-1]) else 0,
        "vol_ma5": round(vol_ma5.iloc[-1], 2) if pd.notna(vol_ma5.iloc[-1]) else 0,
        # EMA + 乖离率
        "ema5": round(ema5.iloc[-1], 2),
        "ema13": round(ema13.iloc[-1], 2),
        "bias_ema5": bias_ema5,
        "bias_ema13": bias_ema13,
        # 量比
        "vol_ratio": vol_ratio,
        # 通达信原始相对强度
        "rs_strength": rs_strength,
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
    }


def compute_market_breadth(df_list: list, date: str) -> dict:
    """聚合全市场数据，计算市场温度计指标。

    参数:
        df_list: list of (ts_code, df) 元组，每只股票的日线数据（已截取到 date）
        date: 交易日 YYYYMMDD

    返回:
        dict — 可直接 upsert 到 market_breadth 表
    """
    total_stocks = 0
    valid_50_stocks = 0
    advance = 0
    decline = 0

    # 宽度指标（前复权 + 向量化）
    width_50_count = 0
    count_250y = 0

    for ts_code, df in df_list:
        if df.empty:
            continue

        # 截取到 date，并严格校验当日有成交（剔除历史回算时的停牌股污染）
        df = df[df["trade_date"] <= date]
        if len(df) < 1:
            continue

        d0 = df.iloc[-1]
        if str(d0.get("trade_date", "")) != str(date):
            continue

        total_stocks += 1

        # 涨跌统计
        pct = d0.get("pct_chg", 0)
        if pd.notna(pct):
            if pct > 0:
                advance += 1
            elif pct < 0:
                decline += 1

        # ── 宽度指标（数据源已切换为前复权，直接使用 close）──
        priced = df["close"]

        # width_50: 收盘 > SMA50 (= above_ma50)，分母仅计入上市满 50 日的有效样本
        if len(priced) >= 50:
            sma50_ref = priced.rolling(50, min_periods=50).mean().iloc[-1]
            if pd.notna(sma50_ref) and pd.notna(priced.iloc[-1]):
                valid_50_stocks += 1
                if priced.iloc[-1] > sma50_ref:
                    width_50_count += 1

        # count_250y: 收盘 >= 250日滚动最高 * 0.98
        if len(priced) >= 60:
            high_250_ref = priced.rolling(250, min_periods=60).max().iloc[-1]
            if pd.notna(high_250_ref) and high_250_ref > 0 and pd.notna(priced.iloc[-1]):
                if priced.iloc[-1] >= high_250_ref * 0.98:
                    count_250y += 1

    return {
        "date": date,
        "advance_count": advance,
        "decline_count": decline,
        "advance_ratio": round(advance / (advance + decline) * 100, 2) if (advance + decline) > 0 else 0,
        "width_50": round(width_50_count / valid_50_stocks * 100, 2) if valid_50_stocks > 0 else 0,
        "count_250y": count_250y,
    }


# ── 圣域自检 ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    def _sacred_check_rs_formula():
        """验证 RS 公式未被篡改：恒定比例输入应输出 RS≈0。"""
        import pandas as pd
        closes = pd.DataFrame({"trade_date": ["202401{:02d}".format(i) for i in range(1, 26)], "close": [10.0] * 25})
        index_closes = pd.DataFrame({"trade_date": ["202401{:02d}".format(i) for i in range(1, 26)], "close": [100.0] * 25})
        rs_result = calculate_original_rs(closes, index_closes)
        # 第 20 天起 RS 应接近 0（因比例恒定，SMA=比值本身）
        valid_rs = rs_result["rs"].dropna().astype(float)
        assert len(valid_rs) == 6, f"期望 6 个有效 RS 值，实际 {len(valid_rs)}"
        assert all(abs(v) < 0.01 for v in valid_rs), f"恒定比例下 RS 应≈0，实际 {valid_rs.tolist()}"
        print("[OK] RS 公式圣域自检通过")

    _sacred_check_rs_formula()
