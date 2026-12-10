"""
AlphaRadar V1 — 策略引擎
=========================
粗筛火控雷达：专为 AI 视觉终审提供高质量的 Day 0 起爆样本。

五道关卡（大幅放宽版）：
  1. 多头生命线 — MA20 上升通道
  2. 流动性门槛 — 20 日均成交额 > 5 亿
  3. 百日海拔   — Day 0 创 100 日新高
  4. 坚实度     — 实体阳线 + 上影线 < 实体 + 涨幅 >= 3%
  5. 温和爆量   — 1.2x ~ 3.0x 量比

推荐调用方式：
    from strategies import MomentumCoarseFilter
    result = MomentumCoarseFilter.scan(df)
"""

import pandas as pd

try:
    from engine.indicators import get_limit_up_threshold
except ImportError:
    from indicators import get_limit_up_threshold


# ═════════════════════════════════════════════════════════════════════════════
#  MomentumCoarseFilter — 粗筛火控雷达
# ═════════════════════════════════════════════════════════════════════════════


class MomentumCoarseFilter:
    """
    粗筛火控雷达：为 AI 视觉终审提供高质量的 Day 0 起爆样本。
    条件大幅放宽，宁可多选交由人工/AI 终审，也不漏掉潜力标的。
    """

    @staticmethod
    def scan(df: pd.DataFrame) -> dict:
        """对单只股票的日线 DataFrame 执行五道关卡筛查。"""
        result = {
            "is_vcp": False,
            "is_breakout": False,
            "rs_rating": 0.0,
            "details": {"step_failed": None, "reason": "Passed"},
        }

        # 数据量防呆校验（最少 101 天）
        if len(df) < 101:
            result["details"] = {
                "step_failed": "Data Length",
                "reason": f"Need 101 rows, got {len(df)}",
            }
            return result

        # 防御性重置索引
        df = df.reset_index(drop=True)

        # 入口完整性守卫：防 NaN 穿透与异常零价/负价
        required_cols = ("open", "high", "low", "close", "vol", "amount", "pct_chg")
        for col in required_cols:
            if col not in df.columns:
                result["details"] = {
                    "step_failed": "Data Integrity",
                    "reason": f"Missing column: {col}",
                }
                return result
        if df.iloc[-1][list(required_cols)].isna().any():
            result["details"] = {
                "step_failed": "Data Integrity",
                "reason": "Latest row contains NaN",
            }
            return result

        close = df["close"]
        high = df["high"]
        low = df["low"]
        open_p = df["open"]
        vol = df["vol"]
        amount = df["amount"]

        if not (open_p.iloc[-1] > 0 and high.iloc[-1] > 0 and low.iloc[-1] > 0 and close.iloc[-1] > 0 and vol.iloc[-1] > 0):
            result["details"] = {
                "step_failed": "Data Integrity",
                "reason": "Latest OHLCV must be positive",
            }
            return result

        ma20 = close.rolling(window=20).mean()
        ma5_vol = vol.rolling(window=5).mean()

        # ── 1. 多头生命线 (MA20) ──────────────────────────────────────────
        if not (
            pd.notna(ma20.iloc[-1])
            and pd.notna(ma20.iloc[-2])
            and close.iloc[-1] > ma20.iloc[-1]
            and ma20.iloc[-1] > ma20.iloc[-2]
        ):
            result["details"] = {
                "step_failed": "Trend",
                "reason": "MA20 is broken or pointing down",
            }
            return result

        # ── 2. 流动性门槛 (近 20 日均额 >= 5 亿，amount 单位千元 → 500000) ──
        avg_amount_20 = amount.iloc[-20:].mean()
        if not (pd.notna(avg_amount_20) and avg_amount_20 >= 500000):
            result["details"] = {
                "step_failed": "Liquidity",
                "reason": f"Avg amount {avg_amount_20:.0f} < 500,000" if pd.notna(avg_amount_20) else "Avg amount is NaN",
            }
            return result

        # ── 3. 百日海拔 (Day 0 创 100 日新高，且昨日未创新高) ────────────
        # 今天最高价必须是过去 100 天的最高价
        high_100 = high.iloc[-100:].max()
        if not (pd.notna(high_100) and high.iloc[-1] >= high_100):
            result["details"] = {
                "step_failed": "Altitude",
                "reason": "Not a 100-day high",
            }
            return result

        # 昨天最高价不能是昨天往前 100 天的最高价（确认为首日突破）
        prev_100_max = high.iloc[-101:-1].max()
        if not (pd.notna(high.iloc[-2]) and pd.notna(prev_100_max) and high.iloc[-2] < prev_100_max):
            result["details"] = {
                "step_failed": "Altitude",
                "reason": "Yesterday was already a 100-day high (not fresh breakout)",
            }
            return result

        # ── 4. 坚实度与动量跨越 ───────────────────────────────────────────
        upper_shadow = high.iloc[-1] - max(open_p.iloc[-1], close.iloc[-1])
        body = close.iloc[-1] - open_p.iloc[-1]

        if not (body > 0):
            result["details"] = {
                "step_failed": "Candle",
                "reason": "Not a red candle",
            }
            return result

        if not (upper_shadow < body):
            result["details"] = {
                "step_failed": "Candle",
                "reason": "Upper shadow too long",
            }
            return result

        if not (df["pct_chg"].iloc[-1] >= 3.0):
            result["details"] = {
                "step_failed": "Momentum",
                "reason": f"Pct change < 3%: {df['pct_chg'].iloc[-1]}%",
            }
            return result

        # ── 5. 温和爆量引擎 (1.2x ~ 3.0x) ────────────────────────────────
        # 涨停封死例外：早盘即涨停会导致成交量被制度锁死，不能因此判定无资金认可。
        # 若收盘接近最高价（收盘强度 ≥ 90%）且涨幅已达涨停阈值×0.95，量比下限放宽至 1.0。
        ts_code = str(df["ts_code"].iloc[-1]) if "ts_code" in df.columns else ""
        sname = str(df["name"].iloc[-1]) if "name" in df.columns else ""
        limit_threshold = get_limit_up_threshold(ts_code, sname)
        range_t0 = high.iloc[-1] - low.iloc[-1]
        if range_t0 > 0:
            closing_range = (close.iloc[-1] - low.iloc[-1]) / range_t0 * 100
        else:
            closing_range = 100.0 if df["pct_chg"].iloc[-1] >= limit_threshold * 0.95 else 0.0

        is_locked_limit_up = (
            df["pct_chg"].iloc[-1] >= limit_threshold * 0.95
            and closing_range >= 90.0
        )
        vol_ratio_min = 1.0 if is_locked_limit_up else 1.2

        if pd.isna(ma5_vol.iloc[-2]) or ma5_vol.iloc[-2] <= 0:
            result["details"] = {
                "step_failed": "Volume",
                "reason": "prev ma5_vol unavailable or zero",
            }
            return result

        vol_ratio = vol.iloc[-1] / ma5_vol.iloc[-2]
        if not (vol_ratio_min <= vol_ratio <= 3.0):
            result["details"] = {
                "step_failed": "Volume",
                "reason": f"Vol ratio {vol_ratio:.2f} out of [{vol_ratio_min}, 3.0]",
            }
            return result

        # ── 全部通过 ──
        result["is_vcp"] = True
        result["is_breakout"] = True
        result["details"]["step_failed"] = "None"
        result["details"]["reason"] = "Passed coarse filter, ready for AI vision inspection"

        return result

