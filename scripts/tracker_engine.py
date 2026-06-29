"""
AlphaRadar V3.11 — T+10 MA10 动量守恒追踪器
==============================================
对 signals 表中的突破信号进行盘后持续追踪，识别二次买点与破位风险。

逻辑：
  1. 将当日新产生的 signals 记录初始化为 TRACKING。
  2. 对已有 TRACKING 记录逐日判定：
     - 条件 A：收盘价跌破 MA10 × 0.97 → DEAD
     - 条件 B：连续两日收盘 < MA10 且至少一日放量 → DEAD
     - 条件 C：|PctChg| > 2×ATR_20_pct 且放量 → tracker_warning（辅助预警）
     - 买点一：MA10 网球弹跳 → BOUNCE
     - 买点二：口袋支点 → POCKET
  3. 满 10 天未 DEAD → EXPIRED。

用法：
    python scripts/tracker_engine.py              # 默认今天
    python scripts/tracker_engine.py 20260623     # 指定日期
"""

import sys
import argparse
from pathlib import Path
from datetime import datetime

import pandas as pd
import numpy as np

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection, init_db  # noqa: E402


# ═══════════════════════════════════════════════════════════════════════════════
#  参数与常量
# ═══════════════════════════════════════════════════════════════════════════════

TRACKING_DAYS_LIMIT = 10      # 追踪窗口满 10 天转 EXPIRED
DATA_LOOKBACK_DAYS = 30       # 读取近 30 日 OHLCV，确保 SMA(V,20)/ATR20 有足够数据
MIN_DATA_ROWS = 20            # 至少需要 20 行才能计算 SMA(V,20) 与 ATR20

# 条件 A：收盘价跌破 MA10 达 3%
CONDITION_A_THRESHOLD = 0.97

# 条件 B：连续 2 日收盘 < MA10，且至少一日成交量 >= SMA(V,20) × 0.8
CONDITION_B_VOL_THRESHOLD = 0.8

# 条件 C：|PctChg| > 2 × ATR_20_pct，且成交量 >= SMA(V,20) × 1.0
CONDITION_C_ATR_MULTIPLIER = 2.0
CONDITION_C_VOL_THRESHOLD = 1.0

# 买点一
BOUNCE_MA10_TOLERANCE = 1.015         # Low <= MA10 × 1.015
BOUNCE_CLOSING_RANGE = 55.0           # Closing Range >= 55%
BOUNCE_PREV_VOL_THRESHOLD = 0.9       # V_{t-1} <= SMA(V,20)_{t-1} × 0.9

# 买点二
POCKET_MA10_TOLERANCE = 1.03          # Low <= MA10 × 1.03
POCKET_ATR_MULTIPLIER = 1.5           # PctChg >= 1.5 × ATR_20_pct
POCKET_BODY_RATIO = 0.6               # (Close - Open) / (High - Low) >= 0.6
POCKET_PREV_VOL_THRESHOLD = 0.8       # V_{t-1} <= SMA(V,20)_{t-1} × 0.8


# ═══════════════════════════════════════════════════════════════════════════════
#  数据库操作
# ═══════════════════════════════════════════════════════════════════════════════


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="T+10 MA10 动量守恒追踪器")
    parser.add_argument(
        "date",
        nargs="?",
        default=datetime.now().strftime("%Y%m%d"),
        help="目标日期 YYYYMMDD，默认今天",
    )
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="强制重新判定（覆盖 tracker_eval_date 幂等保护，用于修复数据不一致）",
    )
    return parser.parse_args()


def _pool_new_signals(conn, date: str) -> int:
    """将当日 signals 中 tracker_status IS NULL 的记录初始化为 TRACKING。

    同一只票如果已有活跃 TRACKING 记录，则新 signals 记录不再初始化。
    """
    cursor = conn.execute(
        "SELECT date, ts_code FROM signals WHERE date = ? AND tracker_status IS NULL",
        (date,),
    )
    new_signals = cursor.fetchall()
    if not new_signals:
        return 0

    # 已存在活跃追踪的标的
    cursor = conn.execute("SELECT DISTINCT ts_code FROM signals WHERE tracker_status = 'TRACKING'")
    active_codes = {r[0] for r in cursor.fetchall()}

    inserted = 0
    for sig_date, ts_code in new_signals:
        if ts_code in active_codes:
            continue
        conn.execute(
            """UPDATE signals
               SET tracker_status = 'TRACKING',
                   tracker_days = 0,
                   tracker_alert = NULL,
                   tracker_warning = NULL
               WHERE date = ? AND ts_code = ?""",
            (sig_date, ts_code),
        )
        active_codes.add(ts_code)
        inserted += 1

    return inserted


def _calc_trading_days(conn, ts_code: str, signal_date: str, eval_date: str) -> int:
    """计算信号日到评估日之间的交易日数（含评估日，不含信号日）。

    从 daily_indicators 统计该股票在 (signal_date, eval_date] 范围内的数据行数，
    由于 daily_indicators 只在交易日写入且已被假数据防护保证，行数即交易日数。
    """
    cursor = conn.execute(
        "SELECT COUNT(*) FROM daily_indicators "
        "WHERE ts_code = ? AND date > ? AND date <= ?",
        (ts_code, signal_date, eval_date),
    )
    return cursor.fetchone()[0]


def _verify_alert_log(conn, date: str, expected_alerts: list[tuple[str, str]]) -> bool:
    """提交后校验：确认预期写入 tracker_alert_log 的记录真实落盘。

    返回 True 表示一致；False 表示有 signals 已判定为买点但 log 缺失/不一致。
    """
    if not expected_alerts:
        return True

    cursor = conn.execute(
        "SELECT ts_code, alert FROM tracker_alert_log WHERE date = ?",
        (date,),
    )
    actual = {r[0]: r[1] for r in cursor.fetchall()}

    missing = []
    for ts_code, alert in expected_alerts:
        if actual.get(ts_code) != alert:
            missing.append((ts_code, alert, actual.get(ts_code)))

    if missing:
        print(f"\n[WARN] tracker_alert_log 校验失败：{len(missing)} 条预期买点未正确写入")
        for ts_code, exp, got in missing:
            print(f"  {ts_code}: expected {exp}, got {got}")
        return False

    print(f"\n[OK] tracker_alert_log 校验通过：{len(expected_alerts)} 条买点已落盘")
    return True


def _load_daily_data(conn, date: str, ts_codes: list) -> pd.DataFrame:
    """从 daily_indicators 读取指定标的近 30 日 OHLCV（含 date 当日）。"""
    if not ts_codes:
        return pd.DataFrame(columns=["date", "ts_code", "open", "high", "low", "close", "vol"])

    placeholders = ",".join("?" * len(ts_codes))
    query = f"""
        SELECT date, ts_code, open, high, low, close, vol
        FROM daily_indicators
        WHERE ts_code IN ({placeholders})
          AND date <= ?
        ORDER BY ts_code, date
    """
    params = ts_codes + [date]
    cursor = conn.execute(query, params)
    rows = cursor.fetchall()
    return pd.DataFrame(rows, columns=["date", "ts_code", "open", "high", "low", "close", "vol"])


# ═══════════════════════════════════════════════════════════════════════════════
#  指标计算
# ═══════════════════════════════════════════════════════════════════════════════


def _compute_indicators(code_df: pd.DataFrame) -> pd.DataFrame:
    """对单只股票的日线 DataFrame 计算 MA10/SMA(V,20)/ATR/PctChg/Closing Range。"""
    df = code_df.sort_values("date").reset_index(drop=True).copy()

    # 价格指标
    df["ma10"] = df["close"].rolling(window=10, min_periods=10).mean()

    # 量能指标
    df["sma_v_20"] = df["vol"].rolling(window=20, min_periods=20).mean()

    # 涨跌幅（daily_indicators 不存 pct_chg，本地计算）
    df["pct_chg"] = (df["close"] - df["close"].shift(1)) / df["close"].shift(1) * 100

    # ATR20（真实波幅 → 20 日均值 → 转百分比）
    prev_close = df["close"].shift(1)
    tr_high = pd.concat([df["high"], prev_close], axis=1).max(axis=1)
    tr_low = pd.concat([df["low"], prev_close], axis=1).min(axis=1)
    df["atr_20_price"] = (tr_high - tr_low).rolling(window=20, min_periods=20).mean()
    df["atr_20_pct"] = df["atr_20_price"] / df["close"] * 100

    # Closing Range（百分比，0~100）
    range_t = df["high"] - df["low"]
    df["closing_range_pct"] = np.where(
        range_t == 0,
        0.0,
        (df["close"] - df["low"]) / range_t * 100,
    )

    return df


# ═══════════════════════════════════════════════════════════════════════════════
#  判定逻辑
# ═══════════════════════════════════════════════════════════════════════════════


def _evaluate_single(
    indicators: pd.DataFrame,
    tracker_days: int,
    yesterday_warning: str | None,
) -> tuple[str | None, str | None, str | None]:
    """对单只股票执行一日判定。

    返回：(new_status, alert, warning)。
    new_status 为 None 表示数据不足，当日判定跳过，tracker_days 不递增。
    """
    if len(indicators) < MIN_DATA_ROWS:
        # 数据不足，跳过当日判定，保持原状态
        return None, None, None

    today = indicators.iloc[-1]
    yesterday = indicators.iloc[-2] if len(indicators) >= 2 else None

    status = "TRACKING"
    alert = None
    warning = None

    # ── 条件 A：绝对破位 ──
    if today["close"] < today["ma10"] * CONDITION_A_THRESHOLD:
        status = "DEAD"

    # ── 条件 B：连续弱势 + 放量 ──
    elif yesterday is not None and _condition_b(today, yesterday):
        status = "DEAD"

    # ── 跨日预警检查：昨日 C + 今日 B → DEAD ──
    if status == "TRACKING" and yesterday_warning == "DISTRIBUTION" and yesterday is not None:
        if _condition_b(today, yesterday):
            status = "DEAD"

    # ── 条件 C：放量异常波动（辅助预警）──
    if status == "TRACKING":
        if _condition_c(today):
            warning = "DISTRIBUTION"

    # SACRED: T0 仅入池+剔除，不判定买点。买点从 T1 开始。
    # 规则来源: "10天回踩观察期"原始需求
    # 注意：条件A/B/C的剔除逻辑在上方已执行，此处仅控制买点判定
    if status == "TRACKING" and tracker_days >= 1:
        if _buy_point_bounce(indicators):
            alert = "BOUNCE"
        elif _buy_point_pocket(indicators):
            alert = "POCKET"

    return status, alert, warning


def _condition_b(today: pd.Series, yesterday: pd.Series) -> bool:
    """连续两日收盘 < MA10，且至少一日成交量 >= SMA(V,20) × 0.8。"""
    if today["close"] >= today["ma10"]:
        return False
    if yesterday["close"] >= yesterday["ma10"]:
        return False
    max_vol = max(today["vol"], yesterday["vol"])
    return max_vol >= today["sma_v_20"] * CONDITION_B_VOL_THRESHOLD


def _condition_c(today: pd.Series) -> bool:
    """|PctChg| > 2 × ATR_20_pct 且成交量 >= SMA(V,20) × 1.0。"""
    if pd.isna(today["atr_20_pct"]) or today["atr_20_pct"] <= 0:
        return False
    if abs(today["pct_chg"]) <= CONDITION_C_ATR_MULTIPLIER * today["atr_20_pct"]:
        return False
    return today["vol"] >= today["sma_v_20"] * CONDITION_C_VOL_THRESHOLD


def _buy_point_bounce(indicators: pd.DataFrame) -> bool:
    """买点一：MA10 网球弹跳。"""
    today = indicators.iloc[-1]
    yesterday = indicators.iloc[-2]

    # ① 触碰或逼近 MA10
    if today["low"] > today["ma10"] * BOUNCE_MA10_TOLERANCE:
        return False
    # ② 收盘站回 MA10
    if today["close"] <= today["ma10"]:
        return False
    # ③ 收盘位于日振幅上半区（停牌/一字板跳过）
    if today["high"] != today["low"] and today["closing_range_pct"] < BOUNCE_CLOSING_RANGE:
        return False
    # ④ 昨日缩量
    if yesterday["vol"] > yesterday["sma_v_20"] * BOUNCE_PREV_VOL_THRESHOLD:
        return False
    return True


def _buy_point_pocket(indicators: pd.DataFrame) -> bool:
    """买点二：口袋支点。"""
    today = indicators.iloc[-1]
    yesterday = indicators.iloc[-2]

    # ① 均线依托
    if today["low"] > today["ma10"] * POCKET_MA10_TOLERANCE:
        return False
    # ② 实体表态：涨幅 + 阳线 + 实体占比
    if today["pct_chg"] < POCKET_ATR_MULTIPLIER * today["atr_20_pct"]:
        return False
    if today["close"] <= today["open"]:
        return False
    if today["high"] != today["low"]:
        body_ratio = (today["close"] - today["open"]) / (today["high"] - today["low"])
        if body_ratio < POCKET_BODY_RATIO:
            return False
    # ③ 近 3 日量能突围
    recent_vols = indicators["vol"].iloc[-4:-1]
    if today["vol"] <= recent_vols.max():
        return False
    # ④ 昨日缩量
    if yesterday["vol"] > yesterday["sma_v_20"] * POCKET_PREV_VOL_THRESHOLD:
        return False
    return True


# ═══════════════════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════════════════


def main():
    args = _parse_args()
    date = args.date
    if len(date) != 8 or not date.isdigit():
        print(f"[ERROR] 日期格式错误: {date}，应为 YYYYMMDD")
        sys.exit(1)

    init_db()
    conn = get_connection()

    try:
        print(f"\n{'='*60}")
        print(f"AlphaRadar V3.11 — T+10 MA10 动量守恒追踪器")
        print(f"  目标日期: {date}")
        print(f"{'='*60}\n")

        # ── Step 1: 入池 ──
        pooled = _pool_new_signals(conn, date)
        print(f"[POOL] 新入池 {pooled} 只信号")

        force = args.force
        if force:
            print("[MODE] 强制重新判定 (--force)")

        # ── Step 2: 查询所有 TRACKING 记录 ──
        # SACRED: tracker_eval_date != date 保证同日幂等——同一交易日多次运行 tracker
        # 不会重复累积 tracker_days 或提前触发买点判定。删除此条件将导致 T0 股票被
        # 第二次运行时误判为 T1 而产生虚假买点信号。
        # --force 参数仅在人工修复数据不一致时使用。
        cursor = conn.execute(
            """SELECT date, ts_code, tracker_days, tracker_warning, name
               FROM signals
               WHERE tracker_status = 'TRACKING' AND tracker_days < ?
                 AND (? OR tracker_eval_date IS NULL OR tracker_eval_date != ?)
               ORDER BY date, ts_code""",
            (TRACKING_DAYS_LIMIT, force, date),
        )
        tracking = cursor.fetchall()
        if not tracking:
            print("[EVAL] 无 TRACKING 记录，无需判定")
            conn.commit()
            return

        print(f"[EVAL] 待判定 TRACKING 记录: {len(tracking)} 条")

        # ── Step 3: 批量读取 daily_indicators ──
        ts_codes = sorted({r[1] for r in tracking})
        df_all = _load_daily_data(conn, date, ts_codes)

        # ── Step 4: 逐只判定 ──
        stats = {"dead": 0, "expired": 0, "bounce": 0, "pocket": 0, "warning": 0, "skip": 0}
        expected_alerts: list[tuple[str, str]] = []

        for t0_date, ts_code, tracker_days, yesterday_warning, name in tracking:
            code_df = df_all[df_all["ts_code"] == ts_code].copy()
            indicators = _compute_indicators(code_df)

            new_status, alert, warning = _evaluate_single(
                indicators, tracker_days, yesterday_warning
            )

            # 数据不足跳过，不递增 tracker_days
            if new_status is None:
                stats["skip"] += 1
                continue

            # 交易日数：从 daily_indicators 计算（信号日之后到当日的交易日数）
            new_days = _calc_trading_days(conn, ts_code, t0_date, date)

            # 触发日涨幅
            today_pct_chg = float(indicators.iloc[-1]["pct_chg"]) if not indicators.empty else None

            # 满 10 天到期
            if new_days >= TRACKING_DAYS_LIMIT and new_status == "TRACKING":
                new_status = "EXPIRED"
                stats["expired"] += 1

            # 统计
            if new_status == "DEAD":
                stats["dead"] += 1
            elif alert == "BOUNCE":
                stats["bounce"] += 1
            elif alert == "POCKET":
                stats["pocket"] += 1
            if warning == "DISTRIBUTION":
                stats["warning"] += 1

            # 写入
            # SACRED: alert 为 None 时不覆盖 tracker_alert——保留历史买点记录。
            # 删除此 CASE 会导致每日重写所有信号为 NULL，所有日期显示相同数据。
            conn.execute(
                """UPDATE signals
                   SET tracker_status = ?,
                       tracker_days = ?,
                       tracker_alert = CASE WHEN ? IS NOT NULL THEN ? ELSE tracker_alert END,
                       tracker_warning = ?,
                       tracker_eval_date = ?
                   WHERE date = ? AND ts_code = ?""",
                (new_status, new_days, alert, alert, warning, date, t0_date, ts_code),
            )
            # SACRED: alert_log 按 date+ts_code 去重写入，保证每个交易日仅一条快照
            # 删除此 INSERT 将导致追踪提醒无法按日期回溯历史买点
            if alert is not None:
                expected_alerts.append((ts_code, alert))
                cursor = conn.execute(
                    "SELECT 1 FROM tracker_alert_log WHERE date = ? AND ts_code = ?",
                    (date, ts_code),
                )
                if cursor.fetchone() is None:
                    conn.execute(
                        "INSERT INTO tracker_alert_log (date, ts_code, alert, signal_date, name, tracker_days, pct_chg) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (date, ts_code, alert, t0_date, name, new_days, today_pct_chg),
                    )
                else:
                    print(f"[WARN] tracker_alert_log 记录已存在，跳过写入: {date} {ts_code}")

        conn.commit()

        # ── Step 5b: 提交后校验 ──
        _verify_alert_log(conn, date, expected_alerts)

        # ── Step 6: 汇总 ──
        print(f"\n{'='*60}")
        print("[DONE] 追踪判定完成")
        print(f"  DEAD:     {stats['dead']}")
        print(f"  EXPIRED:  {stats['expired']}")
        print(f"  BOUNCE:   {stats['bounce']}")
        print(f"  POCKET:   {stats['pocket']}")
        print(f"  WARNING:  {stats['warning']}")
        print(f"  SKIP:     {stats['skip']}")
        print(f"{'='*60}\n")

    finally:
        conn.close()


if __name__ == "__main__":
    main()
