"""
T+10 MA10 动量守恒追踪器 — 单元测试
=====================================
修复 tracker_alert_log 漏写问题时的增量测试。

覆盖：
1. 提交后校验 `_verify_alert_log` 能发现 log 缺失。
2. `--force` 参数能覆盖 tracker_eval_date 幂等保护。
3. 完整 BOUNCE 判定链路正确写入 tracker_alert_log 并通过校验。
"""

import sys
import unittest
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timedelta

import pandas as pd
import numpy as np

# ── 路径注入 ──────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_SCRIPTS_DIR = str(_PROJECT_ROOT / "scripts")
for _p in [_SRC_DIR, str(_PROJECT_ROOT), _SCRIPTS_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import init_db, DB_PATH as _ORIGINAL_DB_PATH  # noqa: E402
import core.db as db  # noqa: E402

from tracker_engine import (  # noqa: E402
    _verify_alert_log,
    main,
    TRACKING_DAYS_LIMIT,
)


# ═══════════════════════════════════════════════════════════════════════
#  辅助函数
# ═══════════════════════════════════════════════════════════════════════


def _make_temp_db() -> sqlite3.Connection:
    """在临时文件上创建一套完整的测试库表结构，并替换全局 DB_PATH。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db.DB_PATH = Path(tmp.name)
    init_db()
    return sqlite3.connect(str(db.DB_PATH))


def _reset_db_path():
    """测试结束后恢复原始 DB_PATH（防止影响其他测试）。"""
    db.DB_PATH = _ORIGINAL_DB_PATH


def _make_bounce_ohlcv(eval_date: str = "20260629", ts_code: str = "300903.SZ") -> pd.DataFrame:
    """构造满足 BOUNCE（网球弹跳）条件的 30 天 OHLCV 数据。"""
    start = datetime.strptime(eval_date, "%Y%m%d") - timedelta(days=29)
    dates = [(start + timedelta(days=i)).strftime("%Y%m%d") for i in range(30)]

    closes = []
    for i in range(30):
        if i < 20:
            closes.append(100.0 + i * 0.2)
        elif i < 28:
            closes.append(104.0 + (i - 20) * 0.5)
        elif i == 28:
            closes.append(107.0)  # 昨日缩量阴线
        else:
            closes.append(108.5)  # 今日反弹

    opens = []
    highs = []
    lows = []
    vols = []
    for i in range(30):
        c = closes[i]
        if i == 29:
            o = 108.0
            h = 109.0
            l = 105.5
            v = 12000
        elif i == 28:
            o = 107.5
            h = 107.8
            l = 106.8
            v = 5000  # 缩量，满足 BOUNCE 前置条件
        else:
            o = c + np.random.uniform(-0.3, 0.3)
            h = max(o, c) + np.random.uniform(0.2, 0.8)
            l = min(o, c) - np.random.uniform(0.2, 0.8)
            v = 10000
        opens.append(round(o, 2))
        highs.append(round(h, 2))
        lows.append(round(l, 2))
        vols.append(v)

    return pd.DataFrame({
        "date": dates,
        "ts_code": [ts_code] * 30,
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "vol": vols,
    })


def _insert_signal_and_data(
    conn: sqlite3.Connection,
    eval_date: str,
    ts_code: str = "300903.SZ",
    name: str = "雷赛智能",
    signal_date: str = "20260624",
    tracker_days: int = 1,
    tracker_eval_date: str | None = None,
    create_ohlcv: bool = True,
):
    """在测试库中插入一条信号记录及其日线数据。"""
    conn.execute(
        """INSERT OR REPLACE INTO signals
           (date, ts_code, name, tracker_status, tracker_days,
            tracker_alert, tracker_warning, tracker_eval_date)
           VALUES (?, ?, ?, 'TRACKING', ?, NULL, NULL, ?)""",
        (signal_date, ts_code, name, tracker_days, tracker_eval_date),
    )

    if create_ohlcv:
        df = _make_bounce_ohlcv(eval_date, ts_code)
        for _, row in df.iterrows():
            conn.execute(
                """INSERT OR REPLACE INTO daily_indicators
                   (date, ts_code, open, high, low, close, vol)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (row["date"], row["ts_code"], row["open"],
                 row["high"], row["low"], row["close"], row["vol"]),
            )
    conn.commit()


# ═══════════════════════════════════════════════════════════════════════
#  测试用例
# ═══════════════════════════════════════════════════════════════════════


class TestVerifyAlertLog(unittest.TestCase):
    """校验 `_verify_alert_log` 对 log 缺失/一致的检测能力。"""

    def setUp(self):
        self.conn = _make_temp_db()

    def tearDown(self):
        self.conn.close()
        _reset_db_path()

    def test_detects_missing_log_entries(self):
        """预期有 2 条买点，log 只写了 1 条，应返回 False 并指出缺失。"""
        date = "20260629"
        self.conn.execute(
            "INSERT INTO tracker_alert_log (date, ts_code, alert, signal_date, name, tracker_days, pct_chg) "
            "VALUES (?, '000001.SZ', 'BOUNCE', '20260615', '平安银行', 3, 1.5)",
            (date,),
        )
        self.conn.commit()

        expected = [("000001.SZ", "BOUNCE"), ("300903.SZ", "POCKET")]
        ok = _verify_alert_log(self.conn, date, expected)
        self.assertFalse(ok)

    def test_passes_when_all_present(self):
        """预期买点全部落盘，应返回 True。"""
        date = "20260629"
        for ts_code, alert in [("000001.SZ", "BOUNCE"), ("300903.SZ", "POCKET")]:
            self.conn.execute(
                "INSERT INTO tracker_alert_log (date, ts_code, alert, signal_date, name, tracker_days, pct_chg) "
                "VALUES (?, ?, ?, '20260615', 'test', 3, 1.5)",
                (date, ts_code, alert),
            )
        self.conn.commit()

        expected = [("000001.SZ", "BOUNCE"), ("300903.SZ", "POCKET")]
        self.assertTrue(_verify_alert_log(self.conn, date, expected))

    def test_empty_expected_is_always_ok(self):
        """没有预期买点时，无论 log 是否有数据都应返回 True。"""
        date = "20260629"
        self.conn.execute(
            "INSERT INTO tracker_alert_log (date, ts_code, alert, signal_date, name, tracker_days, pct_chg) "
            "VALUES (?, '000001.SZ', 'BOUNCE', '20260615', '平安银行', 3, 1.5)",
            (date,),
        )
        self.conn.commit()
        self.assertTrue(_verify_alert_log(self.conn, date, []))


class TestForceFlag(unittest.TestCase):
    """校验 `--force` 覆盖幂等保护的行为。"""

    def setUp(self):
        self.conn = _make_temp_db()
        _insert_signal_and_data(
            self.conn,
            eval_date="20260629",
            tracker_days=1,
            tracker_eval_date="20260629",  # 已评估过
        )
        self.conn.close()

    def tearDown(self):
        _reset_db_path()

    def _run_main(self, argv_extra: list[str]):
        old_argv = sys.argv
        try:
            sys.argv = ["tracker_engine.py", "20260629"] + argv_extra
            main()
        finally:
            sys.argv = old_argv

    def test_normal_run_skips_already_evaluated(self):
        """无 --force 时，tracker_eval_date 已设置则跳过判定。"""
        self._run_main([])
        conn = sqlite3.connect(str(db.DB_PATH))
        try:
            row = conn.execute(
                "SELECT tracker_days FROM signals WHERE ts_code='300903.SZ'"
            ).fetchone()
            self.assertEqual(row[0], 1)  # 未重新判定，days 不变
        finally:
            conn.close()

    def test_force_run_re_evaluates(self):
        """--force 时，应重新判定并递增 tracker_days。"""
        self._run_main(["--force"])
        conn = sqlite3.connect(str(db.DB_PATH))
        try:
            row = conn.execute(
                "SELECT tracker_days, tracker_eval_date FROM signals WHERE ts_code='300903.SZ'"
            ).fetchone()
            self.assertEqual(row[0], 5)  # 从 signal_date(20260624) 到 eval_date 共 5 个交易日
            self.assertEqual(row[1], "20260629")
        finally:
            conn.close()


class TestBounceEndToEnd(unittest.TestCase):
    """完整 BOUNCE 判定链路：从信号入池到 log 写入与校验。"""

    def setUp(self):
        self.conn = _make_temp_db()
        _insert_signal_and_data(
            self.conn,
            eval_date="20260629",
            tracker_days=1,
            tracker_eval_date=None,
        )
        self.conn.close()

    def tearDown(self):
        _reset_db_path()

    def test_bounce_writes_log_and_passes_verification(self):
        """满足 BOUNCE 条件的股票应写入 tracker_alert_log 并通过提交后校验。"""
        old_argv = sys.argv
        try:
            sys.argv = ["tracker_engine.py", "20260629"]
            main()
        finally:
            sys.argv = old_argv

        conn = sqlite3.connect(str(db.DB_PATH))
        try:
            # signals 表应更新
            sig = conn.execute(
                "SELECT tracker_status, tracker_days, tracker_alert, tracker_eval_date "
                "FROM signals WHERE ts_code='300903.SZ'"
            ).fetchone()
            self.assertEqual(sig[0], "TRACKING")
            self.assertEqual(sig[1], 5)
            self.assertEqual(sig[2], "BOUNCE")
            self.assertEqual(sig[3], "20260629")

            # tracker_alert_log 应有记录
            log = conn.execute(
                "SELECT alert, signal_date, tracker_days FROM tracker_alert_log "
                "WHERE date='20260629' AND ts_code='300903.SZ'"
            ).fetchone()
            self.assertIsNotNone(log)
            self.assertEqual(log[0], "BOUNCE")
            self.assertEqual(log[1], "20260624")
            self.assertEqual(log[2], 5)
        finally:
            conn.close()

    def test_idempotent_second_run_does_not_duplicate_log(self):
        """同一日多次运行（无 --force）不应重复写入 log。"""
        old_argv = sys.argv
        try:
            sys.argv = ["tracker_engine.py", "20260629"]
            main()
            main()  # 第二次运行，应被幂等 guard 跳过
        finally:
            sys.argv = old_argv

        conn = sqlite3.connect(str(db.DB_PATH))
        try:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM tracker_alert_log WHERE date='20260629' AND ts_code='300903.SZ'"
            ).fetchone()[0]
            self.assertEqual(cnt, 1)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
