"""
AlphaRadar V1 — MA10 极致缩量黄金坑（稳健低吸版）
=====================================================
对已有 breakout 信号池的二次筛选策略，盘后运行。

逻辑：
  1. 只筛最近 15 个交易日内被 MomentumCoarseFilter 选中的股票
  2. 市值 >= 300 亿
  3. 近 15 日最大累计涨幅 >= 20%（30/68 开头 >= 25%）
  4. 收盘价在 MA10 上下 3% 区间（0.97 <= close/ma10 <= 1.03）
  5. 当日成交量 < 0.9 * 前一日 MA5（与五关突破同一基准）
  6. MA10 走平或向上
  7. 非涨停
"""

import pandas as pd

try:
    from engine.indicators import get_limit_up_threshold
except ImportError:
    from indicators import get_limit_up_threshold


# ── 阈值配置 ──────────────────────────────────────────────────────────────────
FLAGPOLE_LOOKBACK = 15          # 旗杆回望天数
FLAGPOLE_GAIN_MAIN = 20.0       # 主板最小涨幅 %
FLAGPOLE_GAIN_CHINEXT = 25.0    # 创业/科创最小涨幅 %
MA10_BAND = 0.03                # MA10 上下容忍 ±3%
VOLUME_MA5_FACTOR = 0.9         # 缩量因子
MIN_MARKET_CAP = 3_000_000      # 300 亿（万元）


def _is_limit_up(ts_code: str, pct_chg: float, name: str = "") -> bool:
    """判断是否涨停（统一板块/ST 阈值）。"""
    if pd.isna(pct_chg):
        return True
    threshold = get_limit_up_threshold(ts_code, name)
    return float(pct_chg) >= threshold


class MA10GoldenPitFilter:
    """MA10 极致缩量黄金坑二次筛选器。"""

    @staticmethod
    def scan(df: pd.DataFrame) -> dict:
        """对单只股票的日线 DataFrame 执行黄金坑筛选。

        参数:
            df: 时间正序的日线 DataFrame，至少 20 行，
                含 open/high/low/close/vol/amount/pct_chg/ts_code

        返回:
            dict — {"is_golden_pit": bool, "details": {...}}
        """
        result = {
            "is_golden_pit": False,
            "details": {"step_failed": None, "reason": "Passed"},
        }

        # 数据量防呆（至少 20 天，需要 MA10 + MA5 + 15 日旗杆窗口）
        if len(df) < 20:
            result["details"] = {
                "step_failed": "Data Length",
                "reason": f"Need >=20 rows, got {len(df)}",
            }
            return result

        df = df.reset_index(drop=True)

        close = df["close"]
        high = df["high"]
        low = df["low"]
        vol = df["vol"]
        pct_chg = df["pct_chg"]

        d0 = df.iloc[-1]
        ts_code = str(d0.get("ts_code") or "")
        sname = str(d0.get("name") or "")

        if pd.isna(d0.get("close")) or pd.isna(d0.get("vol")) or pd.isna(d0.get("pct_chg")):
            result["details"] = {
                "step_failed": "Data Integrity",
                "reason": "Latest row contains NaN",
            }
            return result

        ma10 = close.rolling(window=10).mean()
        vol_ma5 = vol.rolling(window=5).mean()

        # ── 1. 旗杆前置：近 15 日时间正序最大先低后高涨幅（cummin 算法）──
        lookback = min(FLAGPOLE_LOOKBACK, len(df))
        recent_close = close.iloc[-lookback:].dropna()
        if len(recent_close) < 2:
            result["details"] = {
                "step_failed": "Flagpole",
                "reason": "No valid upward flagpole in recent 15d",
            }
            return result
        running_min = recent_close.cummin()
        valid_mask = running_min > 0
        if not valid_mask.any():
            result["details"] = {
                "step_failed": "Flagpole",
                "reason": "No valid upward flagpole in recent 15d",
            }
            return result
        gains = (recent_close[valid_mask] / running_min[valid_mask] - 1.0) * 100.0
        flagpole_gain = float(gains.max()) if not gains.empty else 0.0
        if not (pd.notna(flagpole_gain) and flagpole_gain > 0):
            result["details"] = {
                "step_failed": "Flagpole",
                "reason": "No valid upward flagpole in recent 15d",
            }
            return result
        gain_threshold = FLAGPOLE_GAIN_CHINEXT if ts_code.startswith(("30", "68")) else FLAGPOLE_GAIN_MAIN
        if flagpole_gain < gain_threshold:
            result["details"] = {
                "step_failed": "Flagpole",
                "reason": f"15d gain {flagpole_gain:.1f}% < {gain_threshold}%",
            }
            return result

        # ── 2. 回踩 MA10：收盘价在 MA10 ±3% 区间 ─────────────────────────────
        if pd.isna(ma10.iloc[-1]) or ma10.iloc[-1] <= 0:
            result["details"] = {
                "step_failed": "MA10",
                "reason": "MA10 unavailable",
            }
            return result

        ma10_ratio = close.iloc[-1] / ma10.iloc[-1]
        if not (1 - MA10_BAND <= ma10_ratio <= 1 + MA10_BAND):
            result["details"] = {
                "step_failed": "MA10",
                "reason": f"close/MA10={ma10_ratio:.3f} outside [{1-MA10_BAND}, {1+MA10_BAND}]",
            }
            return result

        # ── 3. 冰点缩量：当日量 < 0.9 * 前一日 MA5 ────────────────────────────
        # SACRED: 与五关突破保持一致，分母用前一日 MA5，避免当日量拉低基准线导致失真
        if len(vol_ma5) < 2 or pd.isna(vol_ma5.iloc[-2]) or vol_ma5.iloc[-2] <= 0:
            result["details"] = {
                "step_failed": "Volume",
                "reason": "prev vol_ma5 unavailable",
            }
            return result

        if pd.isna(vol.iloc[-1]) or vol.iloc[-1] <= 0 or vol.iloc[-1] >= VOLUME_MA5_FACTOR * vol_ma5.iloc[-2]:
            result["details"] = {
                "step_failed": "Volume",
                "reason": f"vol {vol.iloc[-1]} invalid or >= {VOLUME_MA5_FACTOR}*prev_MA5 {vol_ma5.iloc[-2]:.0f}",
            }
            return result

        # ── 4. 趋势保护：MA10 走平或向上 ─────────────────────────────────────
        if pd.isna(ma10.iloc[-2]) or ma10.iloc[-1] < ma10.iloc[-2]:
            result["details"] = {
                "step_failed": "Trend",
                "reason": "MA10 pointing down",
            }
            return result

        # ── 5. 非涨停（涨停说明仍在主升浪，不是回踩）─────────────────────────
        today_pct = float(d0["pct_chg"])
        if _is_limit_up(ts_code, today_pct, sname):
            result["details"] = {
                "step_failed": "Brake",
                "reason": "Limit-up today (still in flagpole, not pullback)",
            }
            return result

        # ── 全部通过 ──
        result["is_golden_pit"] = True
        result["details"]["step_failed"] = "None"
        result["details"]["reason"] = "Passed MA10 golden pit filter"
        result["details"]["flagpole_gain"] = round(flagpole_gain, 2)
        result["details"]["ma10_ratio"] = round(ma10_ratio, 4)
        result["details"]["vol_ratio_to_ma5"] = round(vol.iloc[-1] / vol_ma5.iloc[-2], 3)

        return result
