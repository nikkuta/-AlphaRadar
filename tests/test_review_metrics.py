"""
复盘指标与固定概念表 — 单元测试
==============================
覆盖：
1. top100_fixed_concepts 独立表与 stock_concept_tags(source='ai') 同名标签零冲突及幂等迁移
2. sync_top100_fixed_concepts(retag_other=True) 仅重标“其他/独立逻辑”而不覆盖已定性概念
3. compute_signal_feedback 严格过滤 is_hidden=1，并准确区分隔日溢价与次日开盘实盘接力
4. compute_top100_continuity 优先读取独立表 top100_fixed_concepts
"""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import core.db as db  # noqa: E402
from core.db import DB_PATH as _ORIGINAL_DB_PATH, init_db  # noqa: E402
from radar.review_metrics import compute_signal_feedback, compute_top100_continuity  # noqa: E402
from radar import theme_radar  # noqa: E402


def _make_temp_db() -> sqlite3.Connection:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db.DB_PATH = Path(tmp.name)
    init_db()
    return sqlite3.connect(str(db.DB_PATH))


def _reset_db_path():
    db.DB_PATH = _ORIGINAL_DB_PATH


class TestTop100FixedConceptsIsolation(unittest.TestCase):
    def setUp(self):
        self.conn = _make_temp_db()

    def tearDown(self):
        self.conn.close()
        _reset_db_path()

    def test_no_pk_conflict_with_ai_concept_tags_and_migration(self):
        # 1) stock_concept_tags 已有 source='ai' 的同名标签 "存储芯片"
        self.conn.execute(
            """
            INSERT INTO stock_concept_tags (ts_code, name, tag, raw_tag, confidence, source, generated_at)
            VALUES ('688012.SH', '中微公司', '存储芯片', '存储芯片', 0.8, 'ai', '2026-12-01 00:00:00')
            """
        )
        # 2) 旧数据 source='top100_fixed' 存在另一只票
        self.conn.execute(
            """
            INSERT INTO stock_concept_tags (ts_code, name, tag, raw_tag, confidence, source, generated_at)
            VALUES ('300308.SZ', '中际旭创', '北美AI算力/光模块', '北美AI算力/光模块', 0.9, 'top100_fixed', '2026-12-01 00:00:00')
            """
        )
        self.conn.commit()

        # 再次 init_db 应幂等迁移旧 top100_fixed 数据
        init_db()
        migrated = self.conn.execute(
            "SELECT concept FROM top100_fixed_concepts WHERE ts_code = '300308.SZ'"
        ).fetchone()
        self.assertIsNotNone(migrated)
        self.assertEqual(migrated[0], "北美AI算力/光模块")

        # 模拟 DeepSeek 返回与 ai 标签同名的 "存储芯片"，写入 top100_fixed_concepts 不应冲突
        fake_resp = MagicMock()
        fake_resp.read.return_value = json.dumps(
            {"choices": [{"message": {"content": '{"688012.SH": "存储芯片"}'}}]}
        ).encode("utf-8")
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        with patch.object(theme_radar, "DEEPSEEK_API_KEY", "test-key"), patch(
            "urllib.request.urlopen", return_value=fake_resp
        ):
            written = theme_radar.sync_top100_fixed_concepts(
                self.conn, [("688012.SH", "中微公司")]
            )

        self.assertEqual(written, 1)
        row = self.conn.execute(
            "SELECT concept FROM top100_fixed_concepts WHERE ts_code = '688012.SH'"
        ).fetchone()
        self.assertEqual(row[0], "存储芯片")

    def test_retag_other_only_updates_other_bucket(self):
        self.conn.executemany(
            """
            INSERT INTO top100_fixed_concepts (ts_code, name, concept, raw_concept, updated_at)
            VALUES (?, ?, ?, ?, '2026-12-01 00:00:00')
            """,
            [
                ("300308.SZ", "中际旭创", "北美AI算力/光模块", "北美AI算力/光模块"),
                ("000001.SZ", "测试股", "其他/独立逻辑", "未知"),
            ],
        )
        self.conn.commit()

        fake_resp = MagicMock()
        fake_resp.read.return_value = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": '{"000001.SZ": "银行/保险/高股息", "300308.SZ": "化工与新材料"}'
                        }
                    }
                ]
            }
        ).encode("utf-8")
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        with patch.object(theme_radar, "DEEPSEEK_API_KEY", "test-key"), patch(
            "urllib.request.urlopen", return_value=fake_resp
        ):
            written = theme_radar.sync_top100_fixed_concepts(
                self.conn, stocks=[], retag_other=True
            )

        self.assertEqual(written, 1)
        rows = dict(
            self.conn.execute("SELECT ts_code, concept FROM top100_fixed_concepts").fetchall()
        )
        # 已有非“其他”概念绝不被覆盖
        self.assertEqual(rows["300308.SZ"], "北美AI算力/光模块")
        # “其他/独立逻辑”被成功重标
        self.assertEqual(rows["000001.SZ"], "银行/保险/高股息")


class TestReviewMetrics(unittest.TestCase):
    def setUp(self):
        self.conn = _make_temp_db()
        self.dates = ["20261201", "20261202", "20261203", "20261204", "20261205"]

        # 指数基准（000985.CSI 平盘 1000）
        self.conn.executemany(
            "INSERT INTO index_summary (date, ts_code, open, close) VALUES (?, '000985.CSI', ?, ?)",
            [(d, 1000.0, 1000.0) for d in self.dates],
        )

        # 20261201 发出两只信号：A 正常(is_hidden=0)，B 隐藏(is_hidden=1)
        self.conn.executemany(
            """
            INSERT INTO signals (date, ts_code, name, industry, close, pct_chg, vol_ratio, rs_strength, strategy, is_hidden)
            VALUES (?, ?, ?, '半导体', ?, 5.0, 2.0, 1.5, 'MomentumCoarseFilter', ?)
            """,
            [
                ("20261201", "688001.SH", "正常股", 10.0, 0),
                ("20261201", "688002.SH", "隐藏股", 10.0, 1),
            ],
        )

        # 正常股：T日收 10.0，T+1 高开 10.5 回落收 10.2（隔日溢价 +2%），T+3 收 10.3（3日溢价 +3%，但 T+1开->T+3收 为 -1.90%）
        # 隐藏股：暴跌至 5.0（若未过滤会严重拉低均值）
        self.conn.executemany(
            "INSERT INTO daily_indicators (date, ts_code, open, close) VALUES (?, ?, ?, ?)",
            [
                ("20261202", "688001.SH", 10.5, 10.2),
                ("20261204", "688001.SH", 10.2, 10.3),
                ("20261202", "688002.SH", 6.0, 5.0),
                ("20261204", "688002.SH", 5.0, 5.0),
            ],
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        _reset_db_path()

    def test_signal_feedback_filters_hidden_and_computes_t1o_t3c(self):
        fb = compute_signal_feedback(self.conn, self.dates, "20261205")
        st = fb["strategies"]["MomentumCoarseFilter"]

        self.assertEqual(st["t1"]["count"], 1)
        self.assertAlmostEqual(st["t1"]["avg_ret"], 2.0, places=2)
        self.assertEqual(st["t3"]["count"], 1)
        self.assertAlmostEqual(st["t3"]["avg_ret"], 3.0, places=2)
        # T+1开(10.5) -> T+3收(10.3) = -1.90%
        self.assertEqual(st["t1o_t3c"]["count"], 1)
        self.assertAlmostEqual(st["t1o_t3c"]["avg_ret"], -1.90, places=2)
        self.assertEqual(st["t1o_t3c"]["win_rate"], 0.0)

    def test_top100_continuity_reads_fixed_concepts_table(self):
        self.conn.executemany(
            "INSERT INTO top_100_history (date, ts_code, name, amount, pct_chg) VALUES (?, ?, ?, ?, ?)",
            [
                ("20261204", "688001.SH", "正常股", 100000.0, 2.0),
                ("20261205", "688001.SH", "正常股", 120000.0, 3.0),
            ],
        )
        self.conn.execute(
            "INSERT INTO top100_fixed_concepts (ts_code, name, concept, raw_concept, updated_at) VALUES ('688001.SH', '正常股', '国产AI算力芯片', '国产AI算力芯片', '2026-12-05')"
        )
        self.conn.commit()

        cont = compute_top100_continuity(self.conn, ["20261204", "20261205"])
        self.assertEqual(len(cont["concepts"]), 1)
        self.assertEqual(cont["concepts"][0]["name"], "国产AI算力芯片")
        self.assertEqual(cont["concepts"][0]["counts"], [1, 1])
        self.assertEqual(cont["overlaps"][1]["overlap"], 1)


if __name__ == "__main__":
    unittest.main()
