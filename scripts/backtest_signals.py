"""
AlphaRadar V1 — 历史信号回测脚本
=====================================
读取 signals 表历史记录，计算每个信号在 T+1/T+3/T+5/T+10 的收益，
按策略分组统计胜率、平均收益、盈亏比。

用法:
    python scripts/backtest_signals.py                # 回测全部历史信号
    python scripts/backtest_signals.py 20260701       # 只回测该日期之后的信号
"""

import sys
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [str(_PROJECT_ROOT), _SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from core.db import get_connection, DB_PATH


def load_daily_close(ts_code: str) -> pd.Series:
    """从 cache/daily 读取单只股票收盘价序列。"""
    csv_path = Path(_PROJECT_ROOT) / "cache" / "daily" / f"{ts_code}.csv"
    if not csv_path.exists():
        return pd.Series(dtype=float)
    df = pd.read_csv(csv_path)
    df["trade_date"] = df["trade_date"].astype(str)
    df = df.sort_values("trade_date").reset_index(drop=True)
    return df.set_index("trade_date")["close"]


def get_forward_return(close_series: pd.Series, entry_date: str, days: int) -> float | None:
    """计算 entry_date 之后第 days 个交易日的收益率（%）。"""
    if entry_date not in close_series.index:
        return None
    entry_idx = close_series.index.get_loc(entry_date)
    target_idx = entry_idx + days
    if target_idx >= len(close_series):
        return None
    entry_price = close_series.iloc[entry_idx]
    exit_price = close_series.iloc[target_idx]
    if entry_price <= 0:
        return None
    return (exit_price / entry_price - 1) * 100


def backtest_signals(start_date: str = None):
    conn = get_connection()
    try:
        query = "SELECT date, ts_code, name, strategy, close FROM signals"
        params = []
        if start_date:
            query += " WHERE date >= ?"
            params.append(start_date)
        query += " ORDER BY date, ts_code"
        signals = pd.read_sql(query, conn, params=params)
    finally:
        conn.close()

    if signals.empty:
        print("[BACKTEST] 无信号数据")
        return

    print(f"\n{'='*70}")
    print(f"[BACKTEST] 历史信号回测")
    print(f"  信号总数: {len(signals)}")
    print(f"  日期范围: {signals['date'].min()} ~ {signals['date'].max()}")
    print(f"  策略分布: {signals['strategy'].value_counts().to_dict()}")
    print(f"{'='*70}\n")

    results = []
    for _, row in signals.iterrows():
        ts_code = row["ts_code"]
        entry_date = row["date"]
        strategy = row["strategy"] or "unknown"

        close_series = load_daily_close(ts_code)
        if close_series.empty:
            continue

        record = {
            "date": entry_date,
            "ts_code": ts_code,
            "name": row["name"],
            "strategy": strategy,
        }
        for days in [1, 3, 5, 10]:
            ret = get_forward_return(close_series, entry_date, days)
            record[f"ret_{days}d"] = ret
        results.append(record)

    if not results:
        print("[BACKTEST] 无有效回测结果")
        return

    df = pd.DataFrame(results)

    # 按策略分组统计
    for strategy in sorted(df["strategy"].unique()):
        sub = df[df["strategy"] == strategy]
        print(f"\n{'─'*70}")
        print(f"策略: {strategy} | 样本数: {len(sub)}")
        print(f"{'─'*70}")
        print(f"{'周期':>6} | {'胜率':>8} | {'平均收益':>10} | {'盈亏比':>8} | {'最大盈利':>10} | {'最大亏损':>10}")
        print(f"{'-'*70}")
        for days in [1, 3, 5, 10]:
            col = f"ret_{days}d"
            valid = sub[col].dropna()
            if len(valid) == 0:
                continue
            win_rate = (valid > 0).mean() * 100
            avg_ret = valid.mean()
            avg_win = valid[valid > 0].mean() if (valid > 0).any() else 0
            avg_loss = abs(valid[valid < 0].mean()) if (valid < 0).any() else 1
            pl_ratio = avg_win / avg_loss if avg_loss > 0 else 0
            max_win = valid.max()
            max_loss = valid.min()
            print(f"T+{days:>2} | {win_rate:7.1f}% | {avg_ret:9.2f}% | {pl_ratio:8.2f} | {max_win:9.2f}% | {max_loss:9.2f}%")

    # 按日期分组看近期表现
    print(f"\n{'─'*70}")
    print("近期每日信号表现（T+5）:")
    print(f"{'─'*70}")
    recent = df.dropna(subset=["ret_5d"]).tail(30)
    for _, r in recent.iterrows():
        ret = r["ret_5d"]
        mark = "[+]" if ret > 0 else "[-]"
        print(f"{mark} {r['date']} {r['ts_code']} {r['name'][:6]:6s} {r['strategy'][:20]:20s} T+5={ret:6.2f}%")

    # 最佳/最差信号
    print(f"\n{'─'*70}")
    print("T+5 收益 TOP 10:")
    top10 = df.dropna(subset=["ret_5d"]).nlargest(10, "ret_5d")
    for _, r in top10.iterrows():
        print(f"  {r['date']} {r['ts_code']} {r['name'][:8]:8s} {r['strategy'][:20]:20s} +{r['ret_5d']:6.2f}%")

    print(f"\nT+5 收益 BOTTOM 10:")
    bottom10 = df.dropna(subset=["ret_5d"]).nsmallest(10, "ret_5d")
    for _, r in bottom10.iterrows():
        print(f"  {r['date']} {r['ts_code']} {r['name'][:8]:8s} {r['strategy'][:20]:20s} {r['ret_5d']:6.2f}%")


if __name__ == "__main__":
    start = sys.argv[1] if len(sys.argv) > 1 else None
    backtest_signals(start)
