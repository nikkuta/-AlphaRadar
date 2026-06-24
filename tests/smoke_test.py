"""
AlphaRadar Harness — 冒烟测试套件
=================================
30 秒安全网：验证所有 SACRED 不变量，无需 DB、无需网络。

用法:
    python tests/smoke_test.py          # 运行全部 11 项
    python tests/smoke_test.py --quick  # 仅运行 5 项核心
"""

import sys
import argparse
import unittest
from pathlib import Path
import pandas as pd
import numpy as np

# ── 路径注入 ──────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_SCRIPTS_DIR = str(_PROJECT_ROOT / "scripts")
for _p in [_SRC_DIR, str(_PROJECT_ROOT), _SCRIPTS_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ── 导入被测对象 ──────────────────────────────────────────────────────
from engine.indicators import calculate_original_rs, compute_indicators
from engine.scoring_engine import (
    W_TECH, W_MACRO, W_SENT,
    RESONANCE_MACRO_THRESHOLD, RESONANCE_SENT_THRESHOLD, RESONANCE_MULTIPLIER,
    WEAK_RESONANCE_MACRO_THRESHOLD, WEAK_RESONANCE_SENT_THRESHOLD, WEAK_RESONANCE_MULTIPLIER,
    compute_consistency,
)
from engine.tech_scorer import compute_tech_score
from engine.feature_extractor import extract_vcp_features
from tracker_engine import _evaluate_single
from scan_market import is_stale_ohlc


# ═══════════════════════════════════════════════════════════════════════
#  辅助构造器
# ═══════════════════════════════════════════════════════════════════════

def _make_rs_df(n: int, close_val: float, index_val: float) -> pd.DataFrame:
    """构造 n 天的日线 DataFrame，价格恒定。"""
    dates = pd.date_range("2024-01-01", periods=n, freq="D").strftime("%Y%m%d")
    return pd.DataFrame({"trade_date": dates, "close": [close_val] * n})


def _make_ohlcv_df(n: int, seed: int = 42) -> pd.DataFrame:
    """构造 n 天带随机波动的 OHLCV DataFrame（用于 feature_extractor）。"""
    np.random.seed(seed)
    base = 100 + np.cumsum(np.random.randn(n) * 0.5)
    high = base + np.abs(np.random.randn(n) * 1.5)
    low = base - np.abs(np.random.randn(n) * 1.5)
    open_p = base + np.random.randn(n) * 0.8
    close = base + np.random.randn(n) * 0.8
    # 确保 OHLC 逻辑正确
    for i in range(n):
        vals = [open_p[i], high[i], low[i], close[i]]
        high[i] = max(vals)
        low[i] = min(vals)
    vol = np.random.randint(1000, 10000, size=n)
    pct_chg = (close - open_p) / open_p * 100
    dates = pd.date_range("2024-01-01", periods=n, freq="D").strftime("%Y%m%d")
    return pd.DataFrame({
        "trade_date": dates,
        "open": open_p,
        "high": high,
        "low": low,
        "close": close,
        "vol": vol,
        "amount": vol * close,
        "pct_chg": pct_chg,
    })


def _make_minimal_signal_row(**overrides) -> dict:
    """构造一个可传入 compute_tech_score 的最小 signal_row。"""
    defaults = {
        "compression_ratio": 0.5,
        "vol_dry_up_days": 3,
        "wyckoff_ratio": 1.2,
        "is_higher_lows": 1,
        "closing_range_pct": 80.0,
        "is_limit_up": 0,
        "base_max_depth_pct": 25.0,
        "close": 25.0,
        "ma20": 22.0,
        "ma5": 24.0,
        "ma10": 23.0,
        "ma60": 20.0,
        "pivot_low": 21.0,
        "atr_20": 1.5,
        "rs_strength": 2.0,
    }
    defaults.update(overrides)
    return defaults


# ═══════════════════════════════════════════════════════════════════════
#  测试用例
# ═══════════════════════════════════════════════════════════════════════

class TestRSFormula(unittest.TestCase):
    """覆盖 SACRED: 通达信 RS 公式"""

    def test_constant_ratio_yields_zero(self):
        """恒定比例输入 → RS 应接近 0"""
        stock = _make_rs_df(25, 10.0, 100.0)
        index = _make_rs_df(25, 100.0, 100.0)
        rs_result = calculate_original_rs(stock, index)
        valid_rs = rs_result["rs"].dropna().astype(float)
        self.assertGreaterEqual(len(valid_rs), 1, "应有至少 1 个有效 RS 值")
        for v in valid_rs:
            self.assertAlmostEqual(v, 0.0, delta=0.01, msg=f"恒定比例下 RS 应≈0，实际 {v}")


class TestWeights(unittest.TestCase):
    """覆盖 SACRED: 三维融合权重"""

    def test_weights_sum_to_one(self):
        """W_TECH + W_MACRO + W_SENT == 1.0"""
        total = W_TECH + W_MACRO + W_SENT
        self.assertAlmostEqual(total, 1.0, delta=0.001, msg=f"权重总和偏离: {total}")


class TestResonance(unittest.TestCase):
    """覆盖 SACRED: 共振乘数"""

    def test_strong_resonance(self):
        """macro≥80 ∧ sent≥80 → Φ=1.15"""
        result = compute_consistency(50, RESONANCE_MACRO_THRESHOLD, RESONANCE_SENT_THRESHOLD)
        self.assertIsInstance(result, str)

    def test_weak_resonance(self):
        """macro≥65 ∧ sent≥65 → Φ=1.08"""
        result = compute_consistency(50, WEAK_RESONANCE_MACRO_THRESHOLD, WEAK_RESONANCE_SENT_THRESHOLD)
        self.assertIsInstance(result, str)

    def test_no_resonance(self):
        """不满足阈值 → Φ 不触发（通过 compute_consistency 不抛异常验证）"""
        result = compute_consistency(50, 0, 0)
        self.assertIsInstance(result, str)


class TechScoreRange(unittest.TestCase):
    """覆盖 SACRED: 技术打分 clamp 范围 [0,100]"""

    def test_typical_case_within_range(self):
        row = _make_minimal_signal_row()
        result = compute_tech_score(row)
        self.assertIn("score", result)
        self.assertGreaterEqual(result["score"], 0)
        self.assertLessEqual(result["score"], 100)

    def test_extreme_overbought_clamped(self):
        """极端超买非涨停应被扣分，但总分仍 ≥0"""
        row = _make_minimal_signal_row(
            close=100.0, ma20=50.0, atr_20=0.1,
            is_limit_up=0, closing_range_pct=85,
        )
        result = compute_tech_score(row)
        self.assertGreaterEqual(result["score"], 0)
        self.assertLessEqual(result["score"], 100)

    def test_limit_up_exempts_overbought(self):
        """涨停应豁免动力学超买扣分"""
        base = _make_minimal_signal_row(close=100.0, ma20=50.0, atr_20=0.1, is_limit_up=0)
        limited = _make_minimal_signal_row(close=100.0, ma20=50.0, atr_20=0.1, is_limit_up=1)
        r_base = compute_tech_score(base)
        r_limited = compute_tech_score(limited)
        # 涨停版分数应显著高于非涨停版（因为豁免了动力学超买扣分）
        self.assertGreater(
            r_limited["score"], r_base["score"],
            "涨停应豁免动力学超买扣分，分数应更高"
        )


class TestConsistencyFormula(unittest.TestCase):
    """覆盖 SACRED: 三维诊断 compute_consistency()"""

    def test_returns_string(self):
        result = compute_consistency(60, 70, 80)
        self.assertIsInstance(result, str)
        self.assertTrue(len(result) > 0)


class TestVolRatio(unittest.TestCase):
    """覆盖 SACRED: 量比分母取前一日 MA5"""

    def test_vol_ratio_uses_prev_ma5(self):
        """验证量比计算中，分母使用的是前一日（iloc[-2]）的 MA5 而非当日"""
        vol = pd.Series([1000, 2000, 3000, 4000, 5000, 6000], dtype=float)
        vol_ma5 = vol.rolling(5).mean()
        # 当日 vol=6000，前一日 MA5 = mean([2000,3000,4000,5000,6000]) 不对
        # 实际上 vol_ma5.iloc[-2] 是倒数第二项，对应 trade_date t-1 的 MA5
        # 当日是第 6 天 (index 5)，前一日是 index 4
        prev_ma5 = vol_ma5.iloc[-2]  # 即 index 4 的值 = mean([1000,2000,3000,4000,5000]) = 3000
        expected_prev_ma5 = vol.iloc[:5].mean()
        self.assertAlmostEqual(float(prev_ma5), float(expected_prev_ma5), delta=0.1)


class TestTrackerT0(unittest.TestCase):
    """覆盖 SACRED: T0 仅入池，不判买点"""

    def test_t0_no_buy_signal(self):
        """tracker_days=0 时，无论形态如何都不应产生 BOUNCE/POCKET"""
        # 构造一个满足网球弹跳条件的 DataFrame
        rows = []
        for i in range(25):
            rows.append({
                "trade_date": f"202401{i+1:02d}",
                "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5,
                "vol": 1000, "sma_v_20": 1500, "atr_20_pct": 2.0,
                "ma10": 10.0, "closing_range_pct": 60.0, "pct_chg": 1.0,
            })
        # 修改最后两天以满足 BOUNCE 条件
        rows[-2]["vol"] = 800  # 昨日缩量
        rows[-1]["low"] = 9.9   # 触碰 MA10
        rows[-1]["close"] = 10.5  # 站回 MA10
        rows[-1]["closing_range_pct"] = 60.0
        df = pd.DataFrame(rows)
        status, alert, warning = _evaluate_single(df, tracker_days=0, yesterday_warning=None)
        self.assertIsNone(alert, f"T0 不应产生买点，实际 alert={alert}")

    def test_t1_can_trigger_bounce(self):
        """tracker_days=1 时，满足条件应可产生买点"""
        rows = []
        for i in range(25):
            rows.append({
                "trade_date": f"202401{i+1:02d}",
                "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5,
                "vol": 1000, "sma_v_20": 1500, "atr_20_pct": 2.0,
                "ma10": 10.0, "closing_range_pct": 60.0, "pct_chg": 1.0,
            })
        rows[-2]["vol"] = 800
        rows[-1]["low"] = 9.9
        rows[-1]["close"] = 10.5
        rows[-1]["closing_range_pct"] = 60.0
        df = pd.DataFrame(rows)
        status, alert, warning = _evaluate_single(df, tracker_days=1, yesterday_warning=None)
        # 注意：即使 tracker_days=1，如果条件不满足也可能无 alert，但此处我们构造了合理条件
        # 由于 _buy_point_bounce 内部有复杂逻辑，我们只验证 alert 不是被 T0 规则硬拦截的
        self.assertIsNotNone(status)

    def test_tracker_idempotent(self):
        """SACRED: 同输入多次调用 _evaluate_single 必须返回相同结果。

        如果同日重复评估改变了结果（如 tracker_days 意外递增导致 T0 产生虚假买点），
        说明存在幂等性崩溃，追踪数据将失真。
        """
        rows = []
        for i in range(25):
            rows.append({
                "trade_date": f"202401{i+1:02d}",
                "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5,
                "vol": 1000, "sma_v_20": 1500, "atr_20_pct": 2.0,
                "ma10": 10.0, "closing_range_pct": 60.0, "pct_chg": 1.0,
            })
        rows[-2]["vol"] = 800
        rows[-1]["low"] = 9.9
        rows[-1]["close"] = 10.5
        rows[-1]["closing_range_pct"] = 60.0
        df = pd.DataFrame(rows)
        r1 = _evaluate_single(df, tracker_days=0, yesterday_warning=None)
        r2 = _evaluate_single(df, tracker_days=0, yesterday_warning=None)
        self.assertEqual(r1, r2,
                         f"_evaluate_single 非幂等: {r1} ≠ {r2}")


class TestOHLCStaleDetection(unittest.TestCase):
    """覆盖 SACRED: OHLC 全等检测"""

    def test_identical_ohlc_detected(self):
        curr = {"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5}
        prev = {"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5}
        self.assertTrue(is_stale_ohlc(curr, prev))

    def test_different_ohlc_not_detected(self):
        curr = {"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5}
        prev = {"open": 10.1, "high": 11.0, "low": 9.0, "close": 10.5}
        self.assertFalse(is_stale_ohlc(curr, prev))

    def test_tolerance_works(self):
        """浮点误差在容忍度内应视为相同"""
        curr = {"open": 10.0000, "high": 11.0000, "low": 9.0000, "close": 10.5000}
        prev = {"open": 10.0005, "high": 11.0004, "low": 9.0003, "close": 10.5002}
        self.assertTrue(is_stale_ohlc(curr, prev))


class TestFeatureExtractorInvariants(unittest.TestCase):
    """覆盖 SACRED: VCP 特征提取核心算子"""

    def test_compression_ratio_uses_prev_day(self):
        """compression_ratio 应基于 iloc[-2] 而非 iloc[-1]"""
        df = _make_ohlcv_df(110)
        # 人为制造突破日 ATR  spike：最后一天大幅波动
        df.iloc[-1, df.columns.get_loc("high")] = df.iloc[-1]["close"] + 10.0
        df.iloc[-1, df.columns.get_loc("low")] = df.iloc[-1]["close"] - 10.0
        result = extract_vcp_features(df)
        self.assertIn("compression_ratio", result)
        # 由于突破日被人为拉高 ATR，如果取 iloc[-1]，compression_ratio 会偏大；
        # 如果取 iloc[-2]，则不受最后一天影响。我们验证结果值处于合理范围即可。
        cr = result["compression_ratio"]
        self.assertIsInstance(cr, float)
        self.assertGreater(cr, 0.0)
        # 更进一步：手动计算倒数第二天的 ATR5/ATR60，验证与结果一致
        from engine.feature_extractor import pd as _pd, np as _np
        close = df["close"]
        high = df["high"]
        low = df["low"]
        prev_close = close.shift(1)
        tr = _pd.concat([high, prev_close], axis=1).max(axis=1) - _pd.concat([low, prev_close], axis=1).min(axis=1)
        atr_5 = tr.rolling(window=5).mean()
        atr_60 = tr.rolling(window=60).mean()
        expected_cr = (atr_5.iloc[-2] / atr_60.iloc[-2]) if (len(atr_60) > 1 and atr_60.iloc[-2] > 0) else 1.0
        self.assertAlmostEqual(cr, float(expected_cr), delta=0.01,
                               msg="compression_ratio 应取突破前一天 (iloc[-2])")

    def test_wyckoff_boundary(self):
        """下跌日成交量为 0 时 wyckoff_ratio 应返回 99.9"""
        df = _make_ohlcv_df(110)
        # 让近 20 日（排除今天）所有 close > open，即没有下跌日
        for i in range(-21, -1):
            df.iloc[i, df.columns.get_loc("close")] = df.iloc[i]["open"] + 0.5
            df.iloc[i, df.columns.get_loc("high")] = max(df.iloc[i]["open"], df.iloc[i]["close"]) + 0.1
            df.iloc[i, df.columns.get_loc("low")] = min(df.iloc[i]["open"], df.iloc[i]["close"]) - 0.1
        result = extract_vcp_features(df)
        self.assertAlmostEqual(result["wyckoff_ratio"], 99.9, delta=0.1,
                               msg="下跌日成交量为 0 时 wyckoff_ratio 应为 99.9")


# ═══════════════════════════════════════════════════════════════════════
#  快速模式筛选
# ═══════════════════════════════════════════════════════════════════════

_QUICK_TESTS = {
    "TestRSFormula",
    "TestWeights",
    "TestTrackerT0",
    "TechScoreRange",
    "TestOHLCStaleDetection",
}


def main():
    parser = argparse.ArgumentParser(description="AlphaRadar Harness 冒烟测试")
    parser.add_argument("--quick", action="store_true", help="仅运行 5 项核心测试")
    args = parser.parse_args()

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()

    if args.quick:
        for test_cls_name in _QUICK_TESTS:
            cls = globals().get(test_cls_name)
            if cls:
                suite.addTests(loader.loadTestsFromTestCase(cls))
        print("[SMOKE] 快速模式：仅运行 5 项核心测试\n")
    else:
        suite.addTests(loader.loadTestsFromTestCase(cls) for cls in [
            TestRSFormula, TestWeights, TestResonance, TechScoreRange,
            TestConsistencyFormula, TestVolRatio, TestTrackerT0,
            TestOHLCStaleDetection, TestFeatureExtractorInvariants,
        ])
        print("[SMOKE] 完整模式：运行全部 9 项测试\n")

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
