"""
AlphaRadar V3.18 - 历史信号回测脚本 (真实可交易口径)
========================================================
读取 signals 表历史记录，按盘后信号实盘可交易口径回测：
  - 入场价: 信号日 (T) 次日 (T+1) 开盘价 (盘后 17:00 出信号，最早 T+1 开盘买入)
  - 不可成交过滤: T+1 一字涨停 (open == high == low 且涨幅达涨停板) 剔除并单独统计
  - 交易成本: 默认扣除双边 0.20% (手续费 + 滑点，可通过 --cost 调整)
  - 退出价: T+1 / T+3 / T+5 / T+10 收盘价，同时计算 T+5 持有期内最大回撤
  - 闸门分组: 关联 market_macro_daily.breadth_gate，按策略 x 闸门 (OPEN / CLOSED) 对比

用法:
    python scripts/backtest_signals.py                    # 回测全部历史信号
    python scripts/backtest_signals.py 20260701           # 只回测该日期之后的信号
    python scripts/backtest_signals.py --cost 0.3         # 自定义双边成本 0.3%
"""

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [str(_PROJECT_ROOT), _SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from core.db import get_connection


_OHLC_CACHE: dict[str, pd.DataFrame] = {}


def load_daily_ohlc(ts_code: str) -> pd.DataFrame:
    """从 cache/daily 读取单只股票完整日线 OHLC（带内存缓存）。"""
    if ts_code in _OHLC_CACHE:
        return _OHLC_CACHE[ts_code]

    csv_path = _PROJECT_ROOT / "cache" / "daily" / f"{ts_code}.csv"
    if not csv_path.exists():
        _OHLC_CACHE[ts_code] = pd.DataFrame()
        return _OHLC_CACHE[ts_code]

    df = pd.read_csv(csv_path, dtype={"trade_date": str})
    df = df.sort_values("trade_date").reset_index(drop=True)
    _OHLC_CACHE[ts_code] = df
    return df


def _limit_up_threshold(ts_code: str) -> float:
    """返回不同板块的涨停近似阈值（用于识别一字涨停买不进）。"""
    code = str(ts_code)
    if code.startswith(("30", "68")):
        return 19.5
    if code.startswith(("8", "4", "92")):
        return 29.5
    return 9.5


def evaluate_signal(
    df: pd.DataFrame,
    ts_code: str,
    signal_date: str,
    cost_pct: float = 0.2,
    horizons: tuple[int, ...] = (1, 3, 5, 10),
) -> dict | None:
    """按 T+1 开盘价入场评估单条信号。

    返回 dict:
      - unbuyable: bool (T+1 一字涨停无法买入)
      - entry_date: str (T+1 交易日)
      - ret_1d / ret_3d / ret_5d / ret_10d: float | None (扣成本净收益 %)
      - mdd_5d: float | None (T+1 ~ T+5 持有期最低价相对入场价最大回撤 %)
    """
    if df.empty or "trade_date" not in df.columns:
        return None

    matches = df.index[df["trade_date"] == signal_date].tolist()
    if not matches:
        return None

    sig_idx = matches[0]
    entry_idx = sig_idx + 1
    if entry_idx >= len(df):
        return None

    prev_close = float(df.loc[sig_idx, "close"])
    entry_row = df.loc[entry_idx]
    entry_open = float(entry_row["open"])
    entry_high = float(entry_row["high"])
    entry_low = float(entry_row["low"])
    entry_date = str(entry_row["trade_date"])

    if prev_close <= 0 or entry_open <= 0:
        return None

    open_pct = (entry_open / prev_close - 1.0) * 100.0
    is_one_word_limit_up = (
        abs(entry_high - entry_low) < 1e-6
        and open_pct >= _limit_up_threshold(ts_code)
    )
    if is_one_word_limit_up:
        return {
            "unbuyable": True,
            "entry_date": entry_date,
            "open_pct": open_pct,
        }

    result = {
        "unbuyable": False,
        "entry_date": entry_date,
        "open_pct": open_pct,
    }

    for h in horizons:
        # h=1 表示 T+1 当日收盘，h=5 表示 T+5 收盘
        exit_idx = sig_idx + h
        if exit_idx >= len(df):
            result[f"ret_{h}d"] = None
            continue
        exit_close = float(df.loc[exit_idx, "close"])
        raw_ret = (exit_close / entry_open - 1.0) * 100.0
        result[f"ret_{h}d"] = raw_ret - cost_pct

    # T+1 ~ T+5 持有期内最大回撤（最低价相对 T+1 开盘价）
    end_5 = min(sig_idx + 5, len(df) - 1)
    min_low_5 = float(df.loc[entry_idx:end_5, "low"].min())
    result["mdd_5d"] = min(0.0, (min_low_5 / entry_open - 1.0) * 100.0)

    return result


def _print_stats_table(title: str, sub: pd.DataFrame, horizons: tuple[int, ...] = (1, 3, 5, 10)) -> None:
    print(f"\n{'-' * 84}")
    print(f"{title} | 有效样本: {len(sub)}")
    print(f"{'-' * 84}")
    print(
        f"{'周期':>6} | {'样本':>5} | {'胜率':>7} | {'平均净收益':>10} | "
        f"{'盈亏比':>7} | {'最大盈利':>9} | {'最大亏损':>9}"
    )
    print(f"{'-' * 84}")
    for days in horizons:
        col = f"ret_{days}d"
        valid = sub[col].dropna()
        if len(valid) == 0:
            continue
        win_rate = (valid > 0).mean() * 100.0
        avg_ret = valid.mean()
        avg_win = valid[valid > 0].mean() if (valid > 0).any() else 0.0
        avg_loss = abs(valid[valid < 0].mean()) if (valid < 0).any() else 0.0
        pl_ratio = (avg_win / avg_loss) if avg_loss > 0 else 0.0
        max_win = valid.max()
        max_loss = valid.min()
        print(
            f"T+{days:>2} | {len(valid):5d} | {win_rate:6.1f}% | {avg_ret:9.2f}% | "
            f"{pl_ratio:7.2f} | {max_win:8.2f}% | {max_loss:8.2f}%"
        )

    if "mdd_5d" in sub.columns:
        valid_mdd = sub["mdd_5d"].dropna()
        if len(valid_mdd) > 0:
            print(
                f"  T+5 持有期最大回撤: 平均 {valid_mdd.mean():.2f}% | "
                f"中位数 {valid_mdd.median():.2f}% | 最差 {valid_mdd.min():.2f}%"
            )


def backtest_signals(
    start_date: str | None = None,
    cost_pct: float = 0.2,
    strategy_filter: str | None = None,
) -> None:
    conn = get_connection()
    try:
        query = """
            SELECT s.date, s.ts_code, s.name, s.strategy, s.close,
                   COALESCE(m.breadth_gate, 'UNKNOWN') AS breadth_gate
            FROM signals s
            LEFT JOIN market_macro_daily m ON s.date = m.date
            WHERE COALESCE(s.is_hidden, 0) = 0
        """
        params: list = []
        if start_date:
            query += " AND s.date >= ?"
            params.append(start_date)
        if strategy_filter:
            query += " AND s.strategy = ?"
            params.append(strategy_filter)
        query += " ORDER BY s.date, s.ts_code"
        signals = pd.read_sql(query, conn, params=params)
    finally:
        conn.close()

    if signals.empty:
        print("[BACKTEST] 无信号数据")
        return

    print(f"\n{'=' * 84}")
    print("[BACKTEST] 历史信号回测 (T+1 开盘入场 | 剔除一字涨停 | 扣双边成本)")
    print(f"  信号总数: {len(signals)} | 双边交易成本: {cost_pct:.2f}%")
    print(f"  日期范围: {signals['date'].min()} ~ {signals['date'].max()}")
    print(f"  策略分布: {signals['strategy'].value_counts().to_dict()}")
    print(f"  闸门分布: {signals['breadth_gate'].value_counts().to_dict()}")
    print(f"{'=' * 84}")

    results = []
    unbuyable_count = 0
    missing_data_count = 0

    for _, row in signals.iterrows():
        ts_code = row["ts_code"]
        signal_date = str(row["date"])
        strategy = row["strategy"] or "unknown"
        gate = row["breadth_gate"] or "UNKNOWN"

        df_ohlc = load_daily_ohlc(ts_code)
        ev = evaluate_signal(df_ohlc, ts_code, signal_date, cost_pct=cost_pct)
        if ev is None:
            missing_data_count += 1
            continue
        if ev["unbuyable"]:
            unbuyable_count += 1
            continue

        results.append(
            {
                "date": signal_date,
                "entry_date": ev["entry_date"],
                "ts_code": ts_code,
                "name": row["name"] or "",
                "strategy": strategy,
                "breadth_gate": gate,
                "open_pct": ev["open_pct"],
                "ret_1d": ev.get("ret_1d"),
                "ret_3d": ev.get("ret_3d"),
                "ret_5d": ev.get("ret_5d"),
                "ret_10d": ev.get("ret_10d"),
                "mdd_5d": ev.get("mdd_5d"),
            }
        )

    print(
        f"\n[BACKTEST] 可成交样本: {len(results)} | "
        f"T+1 一字涨停剔除: {unbuyable_count} | 缺次日行情跳过: {missing_data_count}"
    )

    if not results:
        print("[BACKTEST] 无有效可成交回测结果")
        return

    df = pd.DataFrame(results)

    # 1. 按策略总体统计
    for strategy in sorted(df["strategy"].unique()):
        sub = df[df["strategy"] == strategy]
        _print_stats_table(f"策略: {strategy} (全量)", sub)

        # 2. 按宽度闸门拆分对比 (OPEN vs CLOSED vs UNKNOWN)
        for gate in ["OPEN", "CLOSED", "UNKNOWN"]:
            gate_sub = sub[sub["breadth_gate"] == gate]
            if not gate_sub.empty:
                _print_stats_table(f"  └─ {strategy} | 闸门={gate}", gate_sub)

    # 3. 近期每日信号表现（T+5）
    print(f"\n{'-' * 84}")
    print("近期信号表现 (T+5 净收益, T+1 开盘入场):")
    print(f"{'-' * 84}")
    recent = df.dropna(subset=["ret_5d"]).tail(20)
    for _, r in recent.iterrows():
        ret = r["ret_5d"]
        mark = "[+]" if ret > 0 else "[-]"
        print(
            f"{mark} {r['date']} [{r['breadth_gate']:6s}] {r['ts_code']} "
            f"{str(r['name'])[:6]:6s} {r['strategy'][:20]:20s} "
            f"T+5={ret:6.2f}% (MDD={r['mdd_5d']:5.2f}%)"
        )

    # 4. 最佳 / 最差信号
    valid_5 = df.dropna(subset=["ret_5d"])
    if not valid_5.empty:
        print(f"\n{'-' * 84}")
        print("T+5 净收益 TOP 10:")
        for _, r in valid_5.nlargest(10, "ret_5d").iterrows():
            print(
                f"  {r['date']} [{r['breadth_gate']:6s}] {r['ts_code']} "
                f"{str(r['name'])[:8]:8s} {r['strategy'][:20]:20s} +{r['ret_5d']:6.2f}%"
            )

        print("\nT+5 净收益 BOTTOM 10:")
        for _, r in valid_5.nsmallest(10, "ret_5d").iterrows():
            print(
                f"  {r['date']} [{r['breadth_gate']:6s}] {r['ts_code']} "
                f"{str(r['name'])[:8]:8s} {r['strategy'][:20]:20s} {r['ret_5d']:6.2f}%"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="AlphaRadar 历史信号回测 (T+1 开盘入场)")
    parser.add_argument("start_date", nargs="?", default=None, help="起始日期 YYYYMMDD（可选）")
    parser.add_argument("--cost", type=float, default=0.2, help="双边交易成本 %%（默认 0.2）")
    parser.add_argument("--strategy", default=None, help="仅回测指定策略名（可选）")
    args = parser.parse_args()

    backtest_signals(
        start_date=args.start_date,
        cost_pct=args.cost,
        strategy_filter=args.strategy,
    )


if __name__ == "__main__":
    main()
