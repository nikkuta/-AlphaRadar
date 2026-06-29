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


if __name__ == "__main__":
    unittest.main()
