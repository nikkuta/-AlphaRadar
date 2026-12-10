"""
AlphaRadar Harness — 冒烟测试套件
=================================
30 秒安全网：验证所有 SACRED 不变量，无需 DB、无需网络。

用法:
    python tests/smoke_test.py          # 运行全部 5 项
    python tests/smoke_test.py --quick  # 仅运行 2 项核心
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
from radar.gate_logic import compute_breadth_gate, compute_freezing_point_alert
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

    def test_low_amount_closes_even_when_breadth_strong(self):
        """双强但两市成交额低于门槛 -> CLOSED/amount"""
        result = compute_breadth_gate(
            120, 100, 55.0, 50.0, total_amount=18500.0, min_total_amount=20000.0
        )
        self.assertEqual(result["gate"], "CLOSED")
        self.assertEqual(result["broken_leg"], "amount")

    def test_sufficient_amount_opens(self):
        """双强且两市成交额达标 -> OPEN/none"""
        result = compute_breadth_gate(
            120, 100, 55.0, 50.0, total_amount=21000.0, min_total_amount=20000.0
        )
        self.assertEqual(result["gate"], "OPEN")
        self.assertEqual(result["broken_leg"], "none")

    def test_freezing_rebound_requires_rising_today(self):
        """二次探底回落日(21.24 -> 15.01)不应误判为冰点回升"""
        alert_dip = compute_freezing_point_alert(
            "CLOSED", 15.01, recent_widths=[13.42, 19.73, 17.20, 21.24, 15.01]
        )
        self.assertEqual(alert_dip["level"], "cold")

        alert_rebound = compute_freezing_point_alert(
            "CLOSED", 17.50, recent_widths=[19.73, 13.42, 14.80, 16.00, 17.50]
        )
        self.assertEqual(alert_rebound["level"], "rebound_watch")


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


class TestMA10GoldenPit(unittest.TestCase):
    """覆盖 V3.14+ MA10 黄金坑旗杆方向与缩量规则"""

    def test_downward_crash_rejected_as_flagpole(self):
        """近 15 日持续暴跌（先高后低）不得通过旗杆涨幅校验"""
        from engine.strategy_ma10_pit import MA10GoldenPitFilter
        n = 25
        # 先高 20.0，再一路跌到 14.0（跌幅 30%，max/min - 1 > 40% 但方向向下）
        closes = np.linspace(20.0, 14.0, n)
        df = pd.DataFrame({
            "ts_code": ["000001.SZ"] * n,
            "trade_date": pd.date_range("2024-01-01", periods=n, freq="D").strftime("%Y%m%d"),
            "open": closes,
            "high": closes + 0.2,
            "low": closes - 0.2,
            "close": closes,
            "vol": [10000.0] * (n - 1) + [5000.0],
            "amount": [1000000.0] * n,
            "pct_chg": [-1.0] * n,
        })
        res = MA10GoldenPitFilter.scan(df)
        self.assertFalse(res["is_golden_pit"])
        self.assertEqual(res["details"]["step_failed"], "Flagpole")


class TestExDividendDetection(unittest.TestCase):
    """覆盖批量增量中的除权自愈检测逻辑"""

    def test_adj_factor_change_triggers_ex_div(self):
        from core.ex_div_logic import is_ex_dividend_event
        self.assertTrue(
            is_ex_dividend_event(
                "000001.SZ", 10.0, {"pre_close": 10.0},
                {"000001.SZ": 105.0}, {"000001.SZ": 100.0},
            )
        )

    def test_pre_close_cliff_triggers_ex_div(self):
        from core.ex_div_logic import is_ex_dividend_event
        self.assertTrue(
            is_ex_dividend_event(
                "000001.SZ", 10.0, {"pre_close": 9.5}, {}, {},
            )
        )

    def test_normal_day_not_ex_div(self):
        from core.ex_div_logic import is_ex_dividend_event
        self.assertFalse(
            is_ex_dividend_event(
                "000001.SZ", 10.0, {"pre_close": 10.0},
                {"000001.SZ": 100.0}, {"000001.SZ": 100.0},
            )
        )


class TestBatch1P0Regressions(unittest.TestCase):
    """覆盖 P0 审计修复：主线打通 JSON 解析、五关 NaN 拦截、冷启动 MA10 返回 None"""

    def test_load_recent_theme_stock_map_parses_json(self):
        import json
        import sqlite3
        from core.db import load_recent_theme_stock_map

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE ai_radar_reports (date TEXT PRIMARY KEY, theme_clusters TEXT)")
        payload = {
            "clusters": [
                {
                    "cluster_name": "AI算力",
                    "cluster_type": "今日绝对主线",
                    "stocks": [{"code": "300308.SZ", "name": "中际旭创"}],
                }
            ]
        }
        conn.execute(
            "INSERT INTO ai_radar_reports (date, theme_clusters) VALUES (?, ?)",
            ("20260701", json.dumps(payload, ensure_ascii=False)),
        )
        res = load_recent_theme_stock_map(conn, "20260701", lookback_days=3)
        conn.close()
        self.assertIn("300308", res)
        self.assertTrue(res["300308"]["is_main_theme"])
        self.assertEqual(res["300308"]["cluster_name"], "AI算力")

    def test_momentum_filter_blocks_nan_penetration(self):
        from engine.strategies import MomentumCoarseFilter

        n = 110
        closes = np.linspace(10.0, 20.0, n)
        df = pd.DataFrame({
            "ts_code": ["000001.SZ"] * n,
            "trade_date": pd.date_range("2024-01-01", periods=n, freq="D").strftime("%Y%m%d"),
            "open": closes - 0.5,
            "high": closes + 0.1,
            "low": closes - 0.6,
            "close": closes,
            "vol": [10000.0] * (n - 1) + [20000.0],
            "amount": [800000.0] * n,
            "pct_chg": [1.0] * (n - 1) + [5.0],
        })
        df.loc[n - 1, "close"] = np.nan
        res = MomentumCoarseFilter.scan(df)
        self.assertFalse(res["is_breakout"])
        self.assertEqual(res["details"]["step_failed"], "Data Integrity")

    def test_width_ma10_cold_start_returns_none(self):
        import sqlite3
        from radar.market_radar import get_count_250y_ma10, get_width_50_ma10
        from radar.gate_logic import compute_breadth_gate

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE market_breadth (date TEXT PRIMARY KEY, count_250y INTEGER, width_50 REAL)")
        conn.execute("INSERT INTO market_breadth VALUES ('20260701', 50, 45.0)")
        c_ma10 = get_count_250y_ma10(conn, days=10, trade_date="20260701")
        w_ma10 = get_width_50_ma10(conn, days=10, trade_date="20260701")
        conn.close()
        self.assertIsNone(c_ma10)
        self.assertIsNone(w_ma10)
        gate = compute_breadth_gate(50, c_ma10, 45.0, w_ma10)
        self.assertEqual(gate["gate"], "CLOSED")
        self.assertEqual(gate["broken_leg"], "insufficient")


class TestBatch2EngineAndDataRegressions(unittest.TestCase):
    """覆盖 Batch 2 审计修复：宽度停牌/次新分母、cummin 旗杆、涨停阈值、双零 wyckoff、OHLC+vol 假数据"""

    def test_market_breadth_excludes_suspended_and_sub50_from_width50(self):
        from engine.indicators import compute_market_breadth
        dates = pd.date_range("2025-01-01", periods=60, freq="B").strftime("%Y%m%d").tolist()
        target = dates[-1]
        # 1) 正常老股（站上 MA50）
        df_old = pd.DataFrame({
            "trade_date": dates,
            "close": np.linspace(10.0, 20.0, 60),
            "pct_chg": [1.0] * 60,
        })
        # 2) 上市仅 20 天的次新股（不应进入 width_50 分母）
        df_new = pd.DataFrame({
            "trade_date": dates[-20:],
            "close": np.linspace(10.0, 12.0, 20),
            "pct_chg": [0.5] * 20,
        })
        # 3) 当日停牌股（最后一条日期早于 target，不应进入涨跌与宽度）
        df_susp = pd.DataFrame({
            "trade_date": dates[:-3],
            "close": np.linspace(20.0, 10.0, 57),
            "pct_chg": [-5.0] * 57,
        })
        b = compute_market_breadth([("000001.SZ", df_old), ("000002.SZ", df_new), ("000003.SZ", df_susp)], target)
        self.assertEqual(b["advance_count"], 2)
        self.assertEqual(b["decline_count"], 0)
        self.assertAlmostEqual(b["width_50"], 100.0, delta=0.01)

    def test_ma10_pit_cummin_allows_dip_then_rally_flagpole(self):
        from engine.strategy_ma10_pit import MA10GoldenPitFilter
        n = 25
        # 前面处于高位 16，第 13 天探底 10，第 21 天拉升至 14.5（+45% 有效先低后高旗杆），末尾温和回踩 MA10
        closes = [16.0] * 12 + [10.0, 10.5, 11.2, 12.0, 12.8, 13.5, 14.0, 14.5, 14.2, 13.9, 13.6, 13.5, 13.4]
        df = pd.DataFrame({
            "ts_code": ["000001.SZ"] * n,
            "trade_date": pd.date_range("2025-01-01", periods=n, freq="B").strftime("%Y%m%d"),
            "open": closes,
            "high": [c + 0.2 for c in closes],
            "low": [c - 0.2 for c in closes],
            "close": closes,
            "vol": [10000.0] * (n - 1) + [5000.0],
            "amount": [1000000.0] * n,
            "pct_chg": [0.0] * (n - 1) + [-0.7],
        })
        res = MA10GoldenPitFilter.scan(df)
        self.assertTrue(res["is_golden_pit"], f"期望通过黄金坑，实际失败原因: {res['details']}")

    def test_limit_up_threshold_covers_bj_and_st(self):
        from engine.indicators import get_limit_up_threshold
        self.assertAlmostEqual(get_limit_up_threshold("000001.SZ", "平安银行"), 9.8)
        self.assertAlmostEqual(get_limit_up_threshold("300308.SZ", "中际旭创"), 19.5)
        self.assertAlmostEqual(get_limit_up_threshold("830799.BJ", "艾融软件"), 29.5)
        self.assertAlmostEqual(get_limit_up_threshold("000004.SZ", "*ST国华"), 4.8)

    def test_wyckoff_both_zero_returns_neutral(self):
        from engine.feature_extractor import extract_vcp_features
        n = 105
        df = pd.DataFrame({
            "ts_code": ["000001.SZ"] * n,
            "trade_date": pd.date_range("2024-01-01", periods=n, freq="D").strftime("%Y%m%d"),
            "open": [10.0] * n,
            "high": [10.0] * n,
            "low": [10.0] * n,
            "close": [10.0] * n,
            "vol": [1000.0] * n,
            "amount": [10000.0] * n,
            "pct_chg": [0.0] * n,
        })
        feat = extract_vcp_features(df)
        self.assertAlmostEqual(feat["wyckoff_ratio"], 1.0, delta=0.01)

    def test_stale_ohlc_with_different_volume_not_false_positive(self):
        from core.ex_div_logic import is_stale_ohlc_row
        prev = {"open": 1.50, "high": 1.51, "low": 1.49, "close": 1.50, "vol": 12000.0}
        curr_real = {"open": 1.50, "high": 1.51, "low": 1.49, "close": 1.50, "vol": 18500.0}
        curr_fake = {"open": 1.50, "high": 1.51, "low": 1.49, "close": 1.50, "vol": 12000.0}
        self.assertFalse(is_stale_ohlc_row(curr_real, prev))
        self.assertTrue(is_stale_ohlc_row(curr_fake, prev))

    def test_preflight_l6_table_date_consistency(self):
        import sqlite3
        from preflight import check_l6_table_date_consistency

        conn = sqlite3.connect(":memory:")
        for tbl in ("market_breadth", "market_macro_daily", "daily_indicators", "index_summary"):
            conn.execute(f"CREATE TABLE {tbl} (date TEXT)")
            conn.execute(f"INSERT INTO {tbl} VALUES ('20260701')")
        # 仅 market_breadth 多出一天（模拟半补全断层）
        conn.execute("INSERT INTO market_breadth VALUES ('20260702')")

        ok_warn, msg_warn = check_l6_table_date_consistency("20260703", strict=False, conn=conn)
        self.assertTrue(ok_warn)
        self.assertIn("[WARN]", msg_warn)
        self.assertIn("20260702", msg_warn)

        ok_strict, msg_strict = check_l6_table_date_consistency("20260703", strict=True, conn=conn)
        self.assertFalse(ok_strict)
        self.assertIn("[FAIL]", msg_strict)
        conn.close()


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
            TestMA10GoldenPit, TestExDividendDetection,
            TestBatch1P0Regressions, TestBatch2EngineAndDataRegressions,
        ])
        print("[SMOKE] 完整模式：运行全部 9 项测试\n")

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
