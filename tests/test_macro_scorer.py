"""
宏观面打分单元测试 —— 重点校验市值风格匹配与文案标签
==========================================================

覆盖点:
  1. _compute_style_match_score 在不同市值分位下给出正确 cap_label 与分数
  2. score_single_stock 生成的 macro_breakdown / macro_reason 携带市值标签
  3. 前端文案映射逻辑（translateScoreReason）可正确区分大盘/中盘/小盘
"""

import sys
import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from engine.macro_scorer import _compute_style_match_score, _is_a_share
from engine.scoring_engine import score_single_stock


class TestStyleMatchScore(unittest.TestCase):
    """风格匹配分核心逻辑测试。"""

    @classmethod
    def setUpClass(cls):
        # 准备内存数据库 schema + 种子数据；每个测试独立连接，避免 close() 互相影响
        cls.seed_sql = """
            CREATE TABLE market_macro_daily (
                date TEXT PRIMARY KEY,
                traffic_climate TEXT,
                momentum_state TEXT,
                action_instruction TEXT,
                style_direction TEXT
            );
            INSERT INTO market_macro_daily
                (date, traffic_climate, momentum_state, action_instruction, style_direction)
            VALUES
                ('20260626', 'green', '趋势延续', '重拳出击', '中大市值'),
                ('20260627', 'green', '趋势延续', '重拳出击', '中小盘'),
                ('20260628', 'yellow', '震荡', '控仓游击', '均衡'),
                ('20260629', 'yellow', '震荡', '控仓游击', '撕裂');
        """

        def _make_conn():
            conn = sqlite3.connect(":memory:")
            conn.executescript(cls.seed_sql)
            return conn

        cls._make_conn = _make_conn

        # macro_scorer 内部使用的是 from core.db import get_connection 后绑定的名称
        cls.patcher = patch("engine.macro_scorer.get_connection", side_effect=_make_conn)
        cls.patcher.start()

        # 主线匹配降级为空，避免依赖 ai_radar_reports 表
        cls.theme_patcher = patch("engine.macro_scorer._get_theme_clusters", return_value=[])
        cls.theme_patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls.theme_patcher.stop()
        cls.patcher.stop()

    def _make_cap_df(self, n: int = 101) -> pd.DataFrame:
        """构造 101 只股票的市值分布，百分位可预期。"""
        return pd.DataFrame({
            "ts_code": [f"{i:06d}.SZ" for i in range(1, n + 1)],
            "trade_date": ["20260626"] * n,
            "total_mv": [float(i * 1000) for i in range(1, n + 1)],  # 1k ~ 101k 万元
        })

    def test_large_cap_in_large_style_gets_30(self):
        """大盘股 + 中大市值风格 = 30 分，cap_label=大盘股。"""
        df = self._make_cap_df()
        result = _compute_style_match_score("000095.SZ", "20260626", df)
        self.assertEqual(result["cap_label"], "大盘股")
        self.assertEqual(result["score"], 30)
        self.assertIn("大盘股", result["reason"])

    def test_mid_cap_in_large_style_gets_15(self):
        """中盘股 + 中大市值风格 = 15 分（中庸补偿），cap_label=中盘股。"""
        df = self._make_cap_df()
        # 选第 70 只，p_rank 约 69%，属于中盘股
        result = _compute_style_match_score("000070.SZ", "20260626", df)
        self.assertEqual(result["cap_label"], "中盘股")
        self.assertEqual(result["score"], 15)
        self.assertIn("中盘股", result["reason"])

    def test_small_cap_in_large_style_gets_0(self):
        """小盘股 + 中大市值风格 = 0 分，cap_label=小盘股。"""
        df = self._make_cap_df()
        result = _compute_style_match_score("000010.SZ", "20260626", df)
        self.assertEqual(result["cap_label"], "小盘股")
        self.assertEqual(result["score"], 0)
        self.assertIn("小盘股", result["reason"])

    def test_small_cap_in_small_style_gets_30(self):
        """小盘股 + 中小盘风格 = 30 分。"""
        df = self._make_cap_df()
        result = _compute_style_match_score("000010.SZ", "20260627", df)
        self.assertEqual(result["cap_label"], "小盘股")
        self.assertEqual(result["score"], 30)

    def test_mid_cap_in_small_style_gets_15(self):
        """中盘股 + 中小盘风格 = 15 分（中庸补偿）。"""
        df = self._make_cap_df()
        result = _compute_style_match_score("000070.SZ", "20260627", df)
        self.assertEqual(result["cap_label"], "中盘股")
        self.assertEqual(result["score"], 15)

    def test_large_cap_in_small_style_gets_0(self):
        """大盘股 + 中小盘风格 = 0 分。"""
        df = self._make_cap_df()
        result = _compute_style_match_score("000095.SZ", "20260627", df)
        self.assertEqual(result["cap_label"], "大盘股")
        self.assertEqual(result["score"], 0)

    def test_equivalent_style_gets_15(self):
        """均衡风格无论市值都得 15 分。"""
        df = self._make_cap_df()
        for code in ["000010.SZ", "000070.SZ", "000095.SZ"]:
            result = _compute_style_match_score(code, "20260628", df)
            self.assertEqual(result["score"], 15)
            self.assertEqual(result["style"], "均衡")

    def test_torn_style_gets_10(self):
        """撕裂风格无论市值都得 10 分。"""
        df = self._make_cap_df()
        for code in ["000010.SZ", "000070.SZ", "000095.SZ"]:
            result = _compute_style_match_score(code, "20260629", df)
            self.assertEqual(result["score"], 10)
            self.assertEqual(result["style"], "撕裂")


class TestScoringEngineMacroBreakdown(unittest.TestCase):
    """校验 scoring_engine 输出的 macro_breakdown 携带市值标签。"""

    @classmethod
    def setUpClass(cls):
        cls.seed_sql = """
            CREATE TABLE market_macro_daily (
                date TEXT PRIMARY KEY,
                traffic_climate TEXT,
                momentum_state TEXT,
                action_instruction TEXT,
                style_direction TEXT
            );
            INSERT INTO market_macro_daily
                (date, traffic_climate, momentum_state, action_instruction, style_direction)
            VALUES
                ('20260626', 'green', '趋势延续', '重拳出击', '中大市值');
        """

        def _make_conn():
            conn = sqlite3.connect(":memory:")
            conn.executescript(cls.seed_sql)
            return conn

        cls.patcher = patch("engine.macro_scorer.get_connection", side_effect=_make_conn)
        cls.patcher.start()

        cls.theme_patcher = patch("engine.macro_scorer._get_theme_clusters", return_value=[])
        cls.theme_patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls.theme_patcher.stop()
        cls.patcher.stop()

    def _make_cap_df(self) -> pd.DataFrame:
        """构造参照分布，使 301349.SZ 位于中盘、688432.SH 位于大盘。"""
        # 100 只参照股，市值 1~100 万元，避免 0 被过滤导致分母减小
        refs = pd.DataFrame({
            "ts_code": [f"R{i:03d}.SZ" for i in range(100)],
            "trade_date": ["20260626"] * 100,
            "total_mv": [float((i + 1) * 10000) for i in range(100)],
        })
        targets = pd.DataFrame({
            "ts_code": ["301349.SZ", "688432.SH"],
            "trade_date": ["20260626", "20260626"],
            "total_mv": [700000.0, 900000.0],  # 万元，对应中盘/大盘分位
        })
        return pd.concat([refs, targets], ignore_index=True)

    def test_macro_breakdown_includes_cap_label(self):
        """macro_breakdown 的 reason 必须包含（市值标签）。"""
        signal = {
            "ts_code": "301349.SZ",
            "name": "信德新材",
            "industry": "电池材料",
        }
        market_cap_df = self._make_cap_df()
        result = score_single_stock(signal, "20260626", market_cap_df=market_cap_df)

        macro = result["scoring_engine"]["macro_breakdown"]
        self.assertTrue(any("市值匹配今日" in item["reason"] for item in macro),
                        f"macro_breakdown 缺少风格匹配项: {macro}")

        style_item = next(item for item in macro if "市值匹配今日" in item["reason"])
        self.assertIn("（", style_item["reason"])
        self.assertIn("）", style_item["reason"])
        self.assertIn("中盘股", style_item["reason"])
        self.assertEqual(style_item["points"], 15)

        # macro_reason 也要带标签
        macro_reason = result["scoring_engine"]["structural_reasons"]["macro_reason"]
        self.assertIn("（中盘股）", macro_reason)

    def test_large_cap_breakdown(self):
        """大盘股生成的 reason 带（大盘股）。"""
        signal = {
            "ts_code": "688432.SH",
            "name": "有研硅",
            "industry": "半导体",
        }
        market_cap_df = self._make_cap_df()
        result = score_single_stock(signal, "20260626", market_cap_df=market_cap_df)
        style_item = next(
            item for item in result["scoring_engine"]["macro_breakdown"]
            if "市值匹配今日" in item["reason"]
        )
        self.assertIn("（大盘股）", style_item["reason"])
        self.assertEqual(style_item["points"], 30)


class TestFrontendTranslationMapping(unittest.TestCase):
    """用 Python 复现前端正则映射，确保新增/旧版 reason 都能被正确翻译。"""

    @staticmethod
    def translate(reason: str) -> str:
        """复现 frontend/index.html 中的 translateScoreReason 关键映射。"""
        mappings = [
            # 新版（携带市值标签）
            (r"^市值匹配今日中大市值风格（大盘股）$", "大票行情，你也是大票 \u2713"),
            (r"^市值匹配今日中大市值风格（中盘股）$", "大票行情，你是中盘（中庸补偿）"),
            (r"^市值匹配今日中大市值风格（小盘股）$", "大票行情，你是小票 \u2717"),
            (r"^市值不匹配今日中大市值风格（大盘股）$", "大票行情，你是大票（方向错配）"),
            (r"^市值不匹配今日中大市值风格（中盘股）$", "大票行情，你是中盘（方向错配）"),
            (r"^市值不匹配今日中大市值风格（小盘股）$", "大票行情，你是小票 \u2717"),
            (r"^市值匹配今日中小盘风格（小盘股）$", "小票行情，你也是小票 \u2713"),
            (r"^市值匹配今日中小盘风格（中盘股）$", "小票行情，你是中盘（中庸补偿）"),
            (r"^市值匹配今日中小盘风格（大盘股）$", "小票行情，你是大票 \u2717"),
            (r"^市值不匹配今日中小盘风格（小盘股）$", "小票行情，你是小票（方向错配）"),
            (r"^市值不匹配今日中小盘风格（中盘股）$", "小票行情，你是中盘（方向错配）"),
            (r"^市值不匹配今日中小盘风格（大盘股）$", "小票行情，你是大票 \u2717"),
            (r"^市值匹配今日均衡风格（.+?）$", "大小票同步，无方向加分"),
            (r"^市值匹配今日撕裂风格（.+?）$", "市场两极分化，方向不明"),
            # 旧版兼容
            (r"^市值匹配今日中大市值风格$", "大票行情，你也是大票 \u2713"),
            (r"^市值不匹配今日中大市值风格$", "大票行情，你是小票 \u2717"),
            (r"^市值匹配今日中小盘风格$", "小票行情，你也是小票 \u2713"),
            (r"^市值不匹配今日中小盘风格$", "小票行情，你是大票 \u2717"),
            (r"^市值匹配今日均衡风格$", "大小票同步，无方向加分"),
            (r"^市值匹配今日撕裂风格$", "市场两极分化，方向不明"),
        ]
        import re
        for pattern, text in mappings:
            if re.search(pattern, reason):
                return text
        return reason

    def test_new_large_cap_labels(self):
        self.assertEqual(
            self.translate("市值匹配今日中大市值风格（大盘股）"),
            "大票行情，你也是大票 \u2713"
        )
        self.assertEqual(
            self.translate("市值匹配今日中大市值风格（中盘股）"),
            "大票行情，你是中盘（中庸补偿）"
        )
        self.assertEqual(
            self.translate("市值匹配今日中大市值风格（小盘股）"),
            "大票行情，你是小票 \u2717"
        )

    def test_new_small_cap_labels(self):
        self.assertEqual(
            self.translate("市值匹配今日中小盘风格（小盘股）"),
            "小票行情，你也是小票 \u2713"
        )
        self.assertEqual(
            self.translate("市值匹配今日中小盘风格（中盘股）"),
            "小票行情，你是中盘（中庸补偿）"
        )
        self.assertEqual(
            self.translate("市值匹配今日中小盘风格（大盘股）"),
            "小票行情，你是大票 \u2717"
        )

    def test_legacy_reasons_still_work(self):
        """旧版无标签数据仍能正确显示。"""
        self.assertEqual(
            self.translate("市值匹配今日中大市值风格"),
            "大票行情，你也是大票 \u2713"
        )
        self.assertEqual(
            self.translate("市值不匹配今日中小盘风格"),
            "小票行情，你是大票 \u2717"
        )


class TestA_SHARE_FILTER(unittest.TestCase):
    """验证市值样本过滤 B 股/北交所，仅保留主板/创业板/科创板。"""

    def test_is_a_share_classification(self):
        """_is_a_share 正确识别 A 股与非 A 股。"""
        from engine.macro_scorer import _is_a_share

        a_shares = [
            "600519.SH",  # 上证主板
            "000001.SZ",  # 深证主板
            "300308.SZ",  # 创业板
            "688432.SH",  # 科创板
        ]
        non_a_shares = [
            "900945.SH",  # 上海 B 股
            "200539.SZ",  # 深圳 B 股
            "920178.BJ",  # 北交所
            "835305.BJ",  # 北交所
            "430047.BJ",  # 北交所
            "872925.BJ",  # 北交所
        ]

        for code in a_shares:
            self.assertTrue(_is_a_share(code), f"{code} 应被识别为 A 股")
        for code in non_a_shares:
            self.assertFalse(_is_a_share(code), f"{code} 应被排除")

    @patch("engine.macro_scorer.MARKET_CAP_CACHE_FILE")
    def test_fetch_market_cap_filters_non_a_shares(self, mock_cache_file):
        """Tushare 返回含 B 股/北交所时，_fetch_market_cap 只保留 A 股。"""
        from engine.macro_scorer import _fetch_market_cap

        # mock 缓存文件不存在
        mock_cache_file.exists.return_value = False

        # mock Tushare pro_api
        mock_pro = MagicMock()
        mock_pro.daily_basic.return_value = pd.DataFrame({
            "ts_code": [
                "000001.SZ", "600000.SH", "300001.SZ", "688001.SH",  # A 股
                "900001.SH", "200001.SZ", "920001.BJ", "430001.BJ",  # 非 A 股
            ],
            "trade_date": ["20260626"] * 8,
            "total_mv": [100.0] * 8,
        })
        mock_ts = MagicMock()
        mock_ts.pro_api.return_value = mock_pro

        with patch.dict("sys.modules", {"tushare": mock_ts}), \
             patch.object(pd.DataFrame, "to_csv", lambda *args, **kwargs: None):
            df = _fetch_market_cap("20260626")

        self.assertEqual(len(df), 4)
        self.assertEqual(set(df["ts_code"].tolist()), {
            "000001.SZ", "600000.SH", "300001.SZ", "688001.SH"
        })

    @patch("engine.macro_scorer.MARKET_CAP_CACHE_FILE")
    def test_fetch_market_cap_filters_existing_cache(self, mock_cache_file):
        """读取历史缓存时，自动过滤掉其中混入的 B 股/北交所。"""
        from engine.macro_scorer import _fetch_market_cap

        cache_df = pd.DataFrame({
            "ts_code": [
                "000001.SZ", "600000.SH", "900001.SH", "920001.BJ",
            ],
            "trade_date": ["20260626"] * 4,
            "total_mv": [100.0] * 4,
        })

        # 构造一个模拟 Path 对象
        class FakePath:
            def exists(self):
                return True

            def stat(self):
                class Stat:
                    st_mtime = time.time()
                return Stat()

            def __truediv__(self, other):
                return self

        fake_path = FakePath()
        mock_cache_file.__class__ = type(fake_path)
        mock_cache_file.exists.return_value = True
        mock_cache_file.stat.return_value = FakePath().stat()

        with patch("pandas.read_csv", return_value=cache_df):
            df = _fetch_market_cap("20260626")

        self.assertEqual(len(df), 2)
        self.assertEqual(set(df["ts_code"].tolist()), {"000001.SZ", "600000.SH"})

    def test_style_match_excludes_b_shares_from_percentile(self):
        """百分位计算不应把 B 股/北交所纳入分母。"""
        # A 股 100 只市值 1~100 万（代码用 000 开头）；B 股/北交所 100 只市值 100~199 万
        # 目标股市值 50 万，过滤非 A 股后百分位应明显上升
        a_shares = pd.DataFrame({
            "ts_code": [f"000{i:03d}.SZ" for i in range(100)],
            "trade_date": ["20260626"] * 100,
            "total_mv": [float((i + 1) * 10000) for i in range(100)],
        })
        b_shares = pd.DataFrame({
            "ts_code": [f"900{i:03d}.SH" for i in range(50)] + [f"920{i:03d}.BJ" for i in range(50)],
            "trade_date": ["20260626"] * 100,
            "total_mv": [float((i + 101) * 10000) for i in range(100)],
        })
        targets = pd.DataFrame({
            "ts_code": ["301349.SZ"],
            "trade_date": ["20260626"],
            "total_mv": [600000.0],
        })
        df = pd.concat([a_shares, b_shares, targets], ignore_index=True)

        # 未过滤时，大量大市值 B 股/北交所抬高分母，百分位被压低
        result_all = _compute_style_match_score("301349.SZ", "20260626", df)
        all_p_rank = result_all["cap_percentile"]

        # 过滤后，只和 A 股比
        df_filtered = df[df["ts_code"].apply(lambda x: _is_a_share(x))]
        result_filtered = _compute_style_match_score("301349.SZ", "20260626", df_filtered)
        filtered_p_rank = result_filtered["cap_percentile"]

        self.assertGreater(filtered_p_rank, all_p_rank,
                           "过滤非 A 股后，同一只股票的百分位应上升")
        self.assertGreater(filtered_p_rank, 40.0)
        self.assertEqual(result_filtered["cap_label"], "中盘股")


if __name__ == "__main__":
    unittest.main()
