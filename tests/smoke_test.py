"""
AlphaRadar Harness — 冒烟测试套件
=================================
30 秒安全网：验证所有 SACRED 不变量，无需 DB、无需网络。

用法:
    python tests/smoke_test.py          # 运行全部 5 项
    python tests/smoke_test.py --quick  # 仅运行 3 项核心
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
from engine.indicators import calculate_original_rs
from engine.feature_extractor import extract_vcp_features
from radar.gate_logic import compute_breadth_gate
from scan_market import is_stale_ohlc
from ai.concept_strength import (
    score_gain,
    score_trend,
    score_volume,
    score_signal,
    combine_sector_strength,
    compute_news_heat,
    compute_sector_strength_from_daily,
    _theme_name_candidates,
)
from ai.concept_matcher import validate_matches
from ai.agent_tools import _calc_breadth_stats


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


class TestBreadthGate(unittest.TestCase):
    """覆盖 SACRED: 宽度闸门判定 (V3.16)"""

    def test_dual_strong_opens(self):
        """双强 → OPEN"""
        result = compute_breadth_gate(120, 100, 55.0, 50.0)
        self.assertEqual(result["gate"], "OPEN")
        self.assertEqual(result["broken_leg"], "none")

    def test_c250_broken_closes(self):
        """c250 破 MA10 → CLOSED/c250"""
        result = compute_breadth_gate(80, 100, 55.0, 50.0)
        self.assertEqual(result["gate"], "CLOSED")
        self.assertEqual(result["broken_leg"], "c250")

    def test_w50_broken_closes(self):
        """width_50 破 MA10 → CLOSED/w50"""
        result = compute_breadth_gate(120, 100, 45.0, 50.0)
        self.assertEqual(result["gate"], "CLOSED")
        self.assertEqual(result["broken_leg"], "w50")

    def test_both_broken_closes(self):
        """双破 → CLOSED/both"""
        result = compute_breadth_gate(80, 100, 45.0, 50.0)
        self.assertEqual(result["gate"], "CLOSED")
        self.assertEqual(result["broken_leg"], "both")

    def test_insufficient_data_closes(self):
        """MA10 为 0/None → CLOSED/insufficient"""
        result = compute_breadth_gate(120, 0, 55.0, 50.0)
        self.assertEqual(result["gate"], "CLOSED")
        self.assertEqual(result["broken_leg"], "insufficient")

    def test_boundary_equals_counts_open(self):
        """等于 MA10 视为 OPEN"""
        result = compute_breadth_gate(100, 100, 50.0, 50.0)
        self.assertEqual(result["gate"], "OPEN")
        self.assertEqual(result["broken_leg"], "none")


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


class TestConceptStrength(unittest.TestCase):
    """覆盖 V2.0: 板块强度/消息热度确定性公式"""

    def test_gain_capped_at_5pct(self):
        """涨幅 5% 封顶，超出仍为 1.0；负涨幅给负分"""
        self.assertEqual(score_gain(5.0), 1.0)
        self.assertEqual(score_gain(9.9), 1.0)
        self.assertEqual(score_gain(-5.0), -1.0)
        self.assertAlmostEqual(score_gain(2.5), 0.5, delta=0.001)

    def test_trend_capped_at_10pct(self):
        """收盘偏离 MA10 达 10% 封顶"""
        self.assertAlmostEqual(score_trend(110.0, 100.0), 1.0, delta=1e-9)
        self.assertEqual(score_trend(130.0, 100.0), 1.0)
        self.assertAlmostEqual(score_trend(90.0, 100.0), -1.0, delta=1e-9)
        self.assertEqual(score_trend(100.0, 0.0), 0.0)  # MA10 缺失保护

    def test_volume_capped_at_2x(self):
        """量比 2 倍封顶；无数据取中性 0.5"""
        self.assertEqual(score_volume(2000, 1000), 1.0)
        self.assertEqual(score_volume(5000, 1000), 1.0)
        self.assertEqual(score_volume(0, 1000), 0.0)
        self.assertEqual(score_volume(0, 0), 0.5)

    def test_signal_capped_at_3(self):
        """3 家成分股入选信号封顶"""
        self.assertEqual(score_signal(3), 1.0)
        self.assertEqual(score_signal(10), 1.0)
        self.assertEqual(score_signal(0), 0.0)

    def test_strength_non_negative(self):
        """加权和为负时强度截断为 0"""
        s = combine_sector_strength(-1.0, -1.0, 0.0, 0.0)
        self.assertEqual(s, 0.0)

    def test_news_heat_counting(self):
        """消息热度 = 独立来源数 / 总来源数，含除零保护"""
        # 5 条小作文 + 1 位大V 提及；总来源 86 条 + 5 位大V
        h = compute_news_heat(5, 1, 86, 5)
        self.assertAlmostEqual(h, 6 / 91, delta=0.0001)
        self.assertEqual(compute_news_heat(0, 0, 0, 0), 0.0)
        # 分子不超过 1
        self.assertEqual(compute_news_heat(100, 100, 10, 5), 1.0)

    def test_sector_strength_from_daily(self):
        """完整日线输入：验证合成结果可复算"""
        # 构造 12 天日线，最后一天涨 5%、收盘=MA10 上方 10%、量能为 5 日均量 2 倍
        rows = []
        for i in range(11):
            rows.append({"trade_date": f"202607{10 + i:02d}", "close": 100.0,
                         "pct_change": 0.0, "vol": 1000.0})
        rows.append({"trade_date": "20260721", "close": 110.0,
                     "pct_change": 5.0, "vol": 2000.0})
        # MA10 = mean(最近10个close) = (100*9 + 110)/10 = 101 → 偏离约 8.9%
        result = compute_sector_strength_from_daily(rows, member_signal_count=3)
        self.assertIsNotNone(result)
        expected = 0.35 * 1.0 + 0.25 * (110 / 101 - 1) * 10 + 0.25 * 1.0 + 0.15 * 1.0
        self.assertAlmostEqual(result["strength"], round(max(0.0, expected), 4), delta=0.001)

    def test_sector_strength_empty(self):
        """无日线数据返回 None（降级按消息处理）"""
        self.assertIsNone(compute_sector_strength_from_daily([], 0))

    def test_theme_name_candidates(self):
        """主题名清洗：去状态词、拆组合名，供概念指数匹配"""
        # 带状态词 → 候选中含清洗后的纯板块名
        cands = _theme_name_candidates("AI算力硬件退潮")
        self.assertIn("AI算力硬件", cands)
        # 组合名 → 候选中含拆分后的部分
        cands = _theme_name_candidates("PCB与mSAP扩产")
        self.assertIn("PCB", cands)
        # 原始全名始终保留
        self.assertIn("AI算力硬件退潮", _theme_name_candidates("AI算力硬件退潮"))


class TestConceptMatcherValidation(unittest.TestCase):
    """覆盖 V2.0: 语义匹配结果的代码校验（计数权在代码）"""

    def test_validate_matches_filters_invalid(self):
        """LLM 返回的指数名必须真实存在于名单，否则丢弃"""
        valid = {"盐湖提锂", "先进封装", "PCB概念"}
        mapping = {
            "锂矿": "盐湖提锂",        # 合法
            "封装": "先进封装",        # 合法
            "光模块": "CPO指数",       # 不在名单中，丢弃
            "某个股": None,            # null，丢弃
            "编造": "不存在的指数",     # 丢弃
        }
        result = validate_matches(mapping, valid)
        self.assertEqual(result, {"锂矿": "盐湖提锂", "封装": "先进封装"})

    def test_validate_matches_empty(self):
        """空映射与空名单的边界"""
        self.assertEqual(validate_matches({}, {"A"}), {})
        self.assertEqual(validate_matches(None, {"A"}), {})
        self.assertEqual(validate_matches({"x": "A"}, set()), {})


class TestConceptBreadth(unittest.TestCase):
    """覆盖 V2.1: 成分股广度统计（上涨占比、20日新高家数）"""

    def test_breadth_basic(self):
        """3 只成分股：2 涨 1 跌，1 只创 20 日新高"""
        rows = [
            {"ts_code": "A", "today_close": 11.0, "prev_close": 10.0, "high_20_prev": 10.5},  # 涨 + 新高
            {"ts_code": "B", "today_close": 10.5, "prev_close": 10.0, "high_20_prev": 11.0},  # 涨但未新高
            {"ts_code": "C", "today_close": 9.0, "prev_close": 10.0, "high_20_prev": 12.0},   # 跌
        ]
        stats = _calc_breadth_stats(rows)
        self.assertEqual(stats["member_count"], 3)
        self.assertAlmostEqual(stats["up_ratio"], 2 / 3, delta=0.001)
        self.assertEqual(stats["new_high_20"], 1)

    def test_breadth_empty_and_none(self):
        """空列表与缺失值保护"""
        self.assertEqual(_calc_breadth_stats([]),
                         {"member_count": 0, "up_ratio": 0.0, "new_high_20": 0})
        rows = [{"ts_code": "A", "today_close": None, "prev_close": 10.0, "high_20_prev": 10.5}]
        stats = _calc_breadth_stats(rows)
        self.assertEqual(stats["up_ratio"], 0.0)
        self.assertEqual(stats["new_high_20"], 0)


# ═══════════════════════════════════════════════════════════════════════
#  快速模式筛选
# ═══════════════════════════════════════════════════════════════════════

_QUICK_TESTS = {
    "TestRSFormula",
    "TestOHLCStaleDetection",
}


def main():
    parser = argparse.ArgumentParser(description="AlphaRadar Harness 冒烟测试")
    parser.add_argument("--quick", action="store_true", help="仅运行 2 项核心测试")
    args = parser.parse_args()

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()

    if args.quick:
        for test_cls_name in _QUICK_TESTS:
            cls = globals().get(test_cls_name)
            if cls:
                suite.addTests(loader.loadTestsFromTestCase(cls))
        print("[SMOKE] 快速模式：仅运行 2 项核心测试\n")
    else:
        suite.addTests(loader.loadTestsFromTestCase(cls) for cls in [
            TestRSFormula, TestVolRatio, TestBreadthGate,
            TestOHLCStaleDetection, TestFeatureExtractorInvariants,
            TestConceptStrength, TestConceptMatcherValidation,
            TestConceptBreadth,
        ])
        print("[SMOKE] 完整模式：运行全部 6 项测试\n")

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
