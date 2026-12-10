"""
主线雷达模块 — 单元测试
======================
修复燕东微（688172.SH）等非 TOP100 股票无涨跌幅显示问题时的增量测试。

覆盖：
1. daily_indicators 三级回退能正确计算 pct_chg/close
2. _enrich_clusters 对非 TOP100 股票使用 daily_indicators 补全
3. _enrich_clusters 剔除无数据来源的股票
4. 聚类 Prompt 明确限制只能使用 TOP100 列表中的股票
"""

import sys
import unittest
import sqlite3
import tempfile
from pathlib import Path

import pandas as pd  # noqa: E402

# ── 路径注入 ──────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import init_db, DB_PATH as _ORIGINAL_DB_PATH  # noqa: E402
import core.db as db  # noqa: E402

from radar.theme_radar import (  # noqa: E402
    _load_daily_indicators_price_map,
    _enrich_clusters,
    _build_clustering_prompt,
    get_snapshot_file_for_date,
    get_top100_by_amount,
)


# ═══════════════════════════════════════════════════════════════════════
#  辅助函数
# ═══════════════════════════════════════════════════════════════════════


def _make_temp_db() -> sqlite3.Connection:
    """在临时文件上创建完整测试库表结构。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db.DB_PATH = Path(tmp.name)
    init_db()
    return sqlite3.connect(str(db.DB_PATH))


def _reset_db_path():
    """恢复原始 DB_PATH。"""
    db.DB_PATH = _ORIGINAL_DB_PATH


# ═══════════════════════════════════════════════════════════════════════
#  测试用例
# ═══════════════════════════════════════════════════════════════════════


class TestDailyIndicatorsPriceMap(unittest.TestCase):
    """测试 daily_indicators 价格回退。"""

    def setUp(self):
        self.conn = _make_temp_db()

    def tearDown(self):
        self.conn.close()
        _reset_db_path()

    def test_computes_pct_chg_from_two_days(self):
        """用最近两交易日 close 计算涨幅。"""
        self.conn.executemany(
            "INSERT INTO daily_indicators (date, ts_code, close) VALUES (?, ?, ?)",
            [
                ("20260628", "688172.SH", 80.0),
                ("20260629", "688172.SH", 85.97),
            ],
        )
        self.conn.commit()

        result = _load_daily_indicators_price_map(
            self.conn, "20260629", ["688172.SH"]
        )
        self.assertIn("688172.SH", result)
        self.assertAlmostEqual(result["688172.SH"]["close"], 85.97, places=2)
        expected_pct = (85.97 - 80.0) / 80.0 * 100
        self.assertAlmostEqual(
            result["688172.SH"]["pct_chg"], expected_pct, places=2
        )

    def test_returns_empty_for_missing_codes(self):
        """无数据时返回空字典。"""
        result = _load_daily_indicators_price_map(
            self.conn, "20260629", ["999999.SH"]
        )
        self.assertEqual(result, {})


class TestEnrichClusters(unittest.TestCase):
    """测试集群富化与过滤逻辑。"""

    def setUp(self):
        self.conn = _make_temp_db()
        # 构造一个 TOP100 labeled 列表
        self.labeled = [
            {
                "ts_code": "000001.SZ",
                "name": "平安银行",
                "pct_chg": 2.5,
                "close": 10.0,
            }
        ]

    def tearDown(self):
        self.conn.close()
        _reset_db_path()

    def test_top100_stock_uses_labeled_data(self):
        """TOP100 股票应直接使用 labeled 数据。"""
        clusters = [
            {
                "cluster_name": "银行",
                "stocks": [{"code": "000001", "name": "平安银行"}],
            }
        ]
        result = _enrich_clusters(self.conn, "20260629", clusters, self.labeled)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["stocks"][0]["pct_chg"], 2.5)
        self.assertEqual(result[0]["stocks"][0]["close"], 10.0)

    def test_non_top100_is_dropped_even_with_daily_data(self):
        """非 TOP100 股票即使 daily_indicators 有数据也应被剔除（主线雷达只展示 TOP100）。"""
        self.conn.executemany(
            "INSERT INTO daily_indicators (date, ts_code, close) VALUES (?, ?, ?)",
            [
                ("20260628", "688172.SH", 80.0),
                ("20260629", "688172.SH", 85.97),
            ],
        )
        self.conn.commit()

        clusters = [
            {
                "cluster_name": "半导体",
                "stocks": [
                    {"code": "000001", "name": "平安银行"},
                    {"code": "688172", "name": "燕东微"},
                ],
            }
        ]
        result = _enrich_clusters(self.conn, "20260629", clusters, self.labeled)
        self.assertEqual(len(result), 1)
        # 只有 000001.SZ 保留
        self.assertEqual(len(result[0]["stocks"]), 1)
        self.assertEqual(result[0]["stocks"][0]["code"], "000001")

    def test_stock_without_any_data_is_dropped(self):
        """TOP100/快照/daily_indicators 均无数据的股票应被剔除。"""
        clusters = [
            {
                "cluster_name": "虚构板块",
                "stocks": [
                    {"code": "000001", "name": "平安银行"},
                    {"code": "999999", "name": "不存在"},
                ],
            }
        ]
        result = _enrich_clusters(self.conn, "20260629", clusters, self.labeled)
        self.assertEqual(len(result), 1)
        self.assertEqual(len(result[0]["stocks"]), 1)
        self.assertEqual(result[0]["stocks"][0]["code"], "000001")

    def test_cluster_with_all_stocks_dropped_is_removed(self):
        """集群所有股票均被剔除时，整个集群被清空。"""
        clusters = [
            {
                "cluster_name": "全部虚构",
                "stocks": [{"code": "999999", "name": "不存在"}],
            }
        ]
        result = _enrich_clusters(self.conn, "20260629", clusters, self.labeled)
        self.assertEqual(result, [])


class TestClusteringPrompt(unittest.TestCase):
    """测试 AI 聚类 Prompt 的约束性文案。"""

    def test_prompt_forbids_non_top100_stocks(self):
        """Prompt 必须包含限制 AI 只使用 TOP100 股票的指令。"""
        labeled = [
            {
                "rank": 1,
                "ts_code": "000001.SZ",
                "name": "平安银行",
                "pct_chg": 1.0,
                "close": 10.0,
                "amount": 1e9,
                "dominance_label": "新晋",
                "kline_mood": "中性",
                "altitude_label": "中间地带",
            }
        ]
        prompt = _build_clustering_prompt(labeled)
        self.assertIn("TOP 100", prompt)
        self.assertIn("严禁引入列表外的股票", prompt)

    def test_prompt_converts_amount_qianyuan_to_yi(self):
        """Tushare amount 单位为千元，3,000,000 千元应格式化为 30.0亿。"""
        labeled = [
            {
                "rank": 1,
                "ts_code": "300308.SZ",
                "name": "中际旭创",
                "pct_chg": 5.2,
                "close": 120.0,
                "amount": 3_000_000.0,  # 30 亿（千元）
                "dominance_label": "常驻中军",
                "kline_mood": "坚实大阳",
                "altitude_label": "右侧新高附近",
            }
        ]
        prompt = _build_clustering_prompt(labeled)
        self.assertIn("成交额30.0亿", prompt)


# ═══════════════════════════════════════════════════════════════════════
#  日期化快照选择测试
# ═══════════════════════════════════════════════════════════════════════


class TestSnapshotFileForDate(unittest.TestCase):
    """测试日期化快照文件选择逻辑。"""

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_prefers_dated_file(self):
        """存在 snapshot_YYYYMMDD.csv 时优先使用。"""
        dated = self.tmp_dir / "snapshot_20260702.csv"
        today = self.tmp_dir / "snapshot_today.csv"
        dated.write_text("data")
        today.write_text("data")
        result = get_snapshot_file_for_date("20260702", self.tmp_dir)
        self.assertEqual(result.name, "snapshot_20260702.csv")

    def test_falls_back_to_today(self):
        """日期化快照不存在时回退到 snapshot_today.csv。"""
        today = self.tmp_dir / "snapshot_today.csv"
        today.write_text("data")
        result = get_snapshot_file_for_date("20260702", self.tmp_dir)
        self.assertEqual(result.name, "snapshot_today.csv")

    def test_returns_dated_even_if_today_missing(self):
        """即使 snapshot_today.csv 不存在，只要有日期文件就返回日期文件。"""
        dated = self.tmp_dir / "snapshot_20260702.csv"
        dated.write_text("data")
        result = get_snapshot_file_for_date("20260702", self.tmp_dir)
        self.assertEqual(result.name, "snapshot_20260702.csv")


class TestGetTop100ByAmountDateValidation(unittest.TestCase):
    """测试 get_top100_by_amount 的日期校验与日期化快照读取。"""

    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _write_snapshot(self, path: Path, data_date: str):
        df = pd.DataFrame({
            "ts_code": ["000001.SZ", "000002.SZ"],
            "name": ["平安银行", "万科A"],
            "open": [10.0, 20.0],
            "high": [11.0, 21.0],
            "low": [9.0, 19.0],
            "close": [10.5, 20.5],
            "amount": [1_000_000.0, 500_000.0],
            "vol": [100_000.0, 50_000.0],
            "pct_chg": [2.0, 1.0],
            "data_date": [data_date, data_date],
            "is_stale": [False, False],
        })
        df.to_csv(path, index=False, encoding="utf-8-sig")

    def test_reads_dated_snapshot(self):
        """优先读取日期匹配的快照文件。"""
        dated = self.tmp_dir / "snapshot_20260702.csv"
        self._write_snapshot(dated, "20260702")
        result = get_top100_by_amount(dated, "20260702")
        self.assertEqual(len(result), 2)
        self.assertEqual(result.iloc[0]["ts_code"], "000001.SZ")

    def test_rejects_mismatched_today_snapshot(self):
        """回退到 snapshot_today.csv 时，data_date 与目标日期不匹配则返回空。"""
        today = self.tmp_dir / "snapshot_today.csv"
        self._write_snapshot(today, "20260703")
        result = get_top100_by_amount(today, "20260702")
        self.assertTrue(result.empty)

    def test_accepts_matched_today_snapshot(self):
        """回退到 snapshot_today.csv 时，data_date 与目标日期匹配则正常返回。"""
        today = self.tmp_dir / "snapshot_today.csv"
        self._write_snapshot(today, "20260702")
        result = get_top100_by_amount(today, "20260702")
        self.assertEqual(len(result), 2)

    def test_stale_rows_drop_and_penalty_without_nan_crash(self):
        """含 is_stale=True 行时，过期>=2天剔除、延迟1天成交额x0.7，且不得因 NaN 崩溃。"""
        dated = self.tmp_dir / "snapshot_20260705.csv"
        df = pd.DataFrame({
            "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ"],
            "name": ["正常股", "延迟1天股", "过期2天股"],
            "open": [10.0, 20.0, 30.0],
            "high": [11.0, 21.0, 31.0],
            "low": [9.0, 19.0, 29.0],
            "close": [10.5, 20.5, 30.5],
            "amount": [1_000_000.0, 1_000_000.0, 2_000_000.0],
            "vol": [100_000.0, 100_000.0, 200_000.0],
            "pct_chg": [2.0, 1.0, 3.0],
            "data_date": ["20260705", "20260704", "20260702"],
            "is_stale": [False, True, True],
        })
        df.to_csv(dated, index=False, encoding="utf-8-sig")
        result = get_top100_by_amount(dated, "20260705")
        self.assertEqual(len(result), 2)
        self.assertNotIn("000003.SZ", result["ts_code"].tolist())
        penalized = result[result["ts_code"] == "000002.SZ"].iloc[0]
        self.assertAlmostEqual(float(penalized["amount"]), 700_000.0, delta=1.0)


if __name__ == "__main__":
    unittest.main()
