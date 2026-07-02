"""
AlphaRadar — 信号历史回测脚本
==============================

对公司/家里的 signals 做简单历史回测，评估不同分数区间的后续收益表现。

支持两种数据源：
  1. local  : 读取本地 SQLite (cache/alpha_radar.db)
  2. supabase: 通过 REST API 读取云端 Supabase

用法示例：
    python scripts/backtest_signals.py --source local --start-date 20250611
    python scripts/backtest_signals.py --source supabase --start-date 20250611
    python scripts/backtest_signals.py --source local --start-date 20250611 --end-date 20260630

环境变量（仅 supabase 模式需要）：
    SUPABASE_URL
    SUPABASE_KEY

输出：
    - 终端打印分桶统计表
    - cache/backtest_signals_{start}_{end}.csv
    - cache/backtest_signals_{start}_{end}.md
"""

import argparse
import os
import sys
import sqlite3
import statistics
from pathlib import Path
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd
import requests


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_ROOT / "cache"
DB_PATH = CACHE_DIR / "alpha_radar.db"

HORIZONS = [1, 5, 10, 20]
BUCKETS = [(0, 60), (60, 70), (70, 80), (80, 90), (90, 100)]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AlphaRadar 信号回测")
    parser.add_argument(
        "--source",
        choices=["local", "supabase"],
        default="local",
        help="数据源：local（本地 SQLite）或 supabase（云端）",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default="20250611",
        help="起始日期 YYYYMMDD",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default=None,
        help="结束日期 YYYYMMDD（默认最新可用日期）",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        default=0,
        help="最低总分过滤",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=str(CACHE_DIR),
        help="输出目录",
    )
    return parser.parse_args()


def load_signals_local(start_date: str, end_date: Optional[str], min_score: float) -> pd.DataFrame:
    """从本地 SQLite 读取 signals 表。"""
    if not DB_PATH.exists():
        raise FileNotFoundError(f"本地数据库不存在: {DB_PATH}")

    conn = sqlite3.connect(str(DB_PATH))
    try:
        sql = """
            SELECT date, ts_code, name, close, total_score, scoring_json
            FROM signals
            WHERE date >= ? AND total_score >= ?
        """
        params = [start_date, min_score]
        if end_date:
            sql += " AND date <= ?"
            params.append(end_date)
        sql += " ORDER BY date, ts_code"
        df = pd.read_sql_query(sql, conn, params=params)
    finally:
        conn.close()

    return df


def load_prices_local(ts_codes: List[str], start_date: str) -> pd.DataFrame:
    """从本地 SQLite 读取 daily_indicators。"""
    conn = sqlite3.connect(str(DB_PATH))
    try:
        placeholders = ",".join("?" * len(ts_codes))
        sql = f"""
            SELECT date, ts_code, close
            FROM daily_indicators
            WHERE ts_code IN ({placeholders}) AND date >= ?
            ORDER BY ts_code, date
        """
        df = pd.read_sql_query(sql, conn, params=ts_codes + [start_date])
    finally:
        conn.close()

    return df


def _supabase_headers() -> Dict[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_KEY", "").strip()
    if not url or not key:
        raise EnvironmentError(
            "supabase 模式需要环境变量 SUPABASE_URL 和 SUPABASE_KEY"
        )
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
    }


def _supabase_get(table: str, params: Dict[str, str]) -> List[Dict]:
    url = os.getenv("SUPABASE_URL", "").strip()
    headers = _supabase_headers()
    api_url = f"{url}/rest/v1/{table}"
    # 手动构造查询字符串，避免 requests 把逗号等字符编码导致 Supabase 解析异常
    from urllib.parse import urlencode
    query = urlencode(params, safe=",().")
    resp = requests.get(f"{api_url}?{query}", headers=headers, timeout=60)
    resp.raise_for_status()
    return resp.json()


def load_signals_supabase(start_date: str, end_date: Optional[str], min_score: float) -> pd.DataFrame:
    """从 Supabase 读取 signals 表。"""
    params = {
        "select": "date,ts_code,name,close,total_score,scoring_json",
        "date": f"gte.{start_date}",
        "total_score": f"gte.{min_score}",
        "order": "date.asc,ts_code.asc",
    }

    rows = _supabase_get("signals", params)
    if not rows:
        return pd.DataFrame(columns=["date", "ts_code", "name", "close", "total_score", "scoring_json"])

    df = pd.DataFrame(rows)
    if end_date:
        df = df[df["date"] <= end_date]
    return df


def load_prices_supabase(ts_codes: List[str], start_date: str) -> pd.DataFrame:
    """从 Supabase 读取 daily_indicators，按 ts_code 分批。"""
    all_rows = []
    chunk_size = 100
    for i in range(0, len(ts_codes), chunk_size):
        chunk = ts_codes[i:i + chunk_size]
        codes_str = ",".join(chunk)
        params = {
            "select": "date,ts_code,close",
            "ts_code": f"in.({codes_str})",
            "date": f"gte.{start_date}",
            "order": "ts_code.asc,date.asc",
        }
        rows = _supabase_get("daily_indicators", params)
        all_rows.extend(rows)

    if not all_rows:
        return pd.DataFrame(columns=["date", "ts_code", "close"])
    return pd.DataFrame(all_rows)


def compute_forward_returns(signals_df: pd.DataFrame, prices_df: pd.DataFrame) -> pd.DataFrame:
    """计算每个信号在 T+1/T+5/T+10/T+20 的收益率。"""
    if signals_df.empty:
        return signals_df

    prices_df = prices_df.sort_values(["ts_code", "date"]).reset_index(drop=True)
    price_groups = {
        code: group.reset_index(drop=True)
        for code, group in prices_df.groupby("ts_code")
    }

    results = []
    for _, row in signals_df.iterrows():
        ts_code = row["ts_code"]
        sig_date = str(row["date"])
        entry_close = float(row["close"]) if pd.notna(row["close"]) else None

        if ts_code not in price_groups:
            continue

        code_df = price_groups[ts_code]
        dates = code_df["date"].astype(str).tolist()

        try:
            idx = dates.index(sig_date)
        except ValueError:
            # 信号日当天没有 daily_indicators 记录，跳过
            continue

        if entry_close is None or entry_close <= 0:
            continue

        out = {
            "date": sig_date,
            "ts_code": ts_code,
            "name": row.get("name", ""),
            "total_score": float(row["total_score"]) if pd.notna(row["total_score"]) else 0,
            "entry_close": entry_close,
        }

        for h in HORIZONS:
            target_idx = idx + h
            if target_idx < len(code_df):
                exit_close = float(code_df.iloc[target_idx]["close"])
                ret = exit_close / entry_close - 1
            else:
                # 数据不够，用最新可用价格
                exit_close = float(code_df.iloc[-1]["close"])
                ret = exit_close / entry_close - 1
            out[f"ret_t{h}"] = round(ret * 100, 2)

        results.append(out)

    return pd.DataFrame(results)


def assign_bucket(score: float) -> str:
    for lo, hi in BUCKETS:
        if lo <= score < hi:
            return f"{lo}-{hi}"
    return f"{BUCKETS[-1][0]}-100"


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    """按分数区间汇总收益统计。"""
    if df.empty:
        return pd.DataFrame()

    df["bucket"] = df["total_score"].apply(assign_bucket)

    rows = []
    for bucket in sorted(df["bucket"].unique()):
        sub = df[df["bucket"] == bucket]
        row = {"分数区间": bucket, "信号数": len(sub)}
        for h in HORIZONS:
            col = f"ret_t{h}"
            vals = sub[col].dropna().tolist()
            row[f"T+{h}平均收益%"] = round(statistics.mean(vals), 2) if vals else None
            row[f"T+{h}胜率%"] = round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1) if vals else None
            row[f"T+{h}中位数%"] = round(statistics.median(vals), 2) if vals else None
        rows.append(row)

    # 整体统计
    overall = {"分数区间": "全部", "信号数": len(df)}
    for h in HORIZONS:
        col = f"ret_t{h}"
        vals = df[col].dropna().tolist()
        overall[f"T+{h}平均收益%"] = round(statistics.mean(vals), 2) if vals else None
        overall[f"T+{h}胜率%"] = round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1) if vals else None
        overall[f"T+{h}中位数%"] = round(statistics.median(vals), 2) if vals else None
    rows.append(overall)

    return pd.DataFrame(rows)


def main():
    args = parse_args()
    start_date = args.start_date
    end_date = args.end_date

    print(f"[BACKTEST] 数据源: {args.source}")
    print(f"[BACKTEST] 回测区间: {start_date} ~ {end_date or '最新'}")
    print(f"[BACKTEST] 最低总分: {args.min_score}")

    # 1. 加载信号
    if args.source == "local":
        signals_df = load_signals_local(start_date, end_date, args.min_score)
        prices_df = load_prices_local(signals_df["ts_code"].unique().tolist(), start_date)
    else:
        signals_df = load_signals_supabase(start_date, end_date, args.min_score)
        prices_df = load_prices_supabase(signals_df["ts_code"].unique().tolist(), start_date)

    print(f"[BACKTEST] 信号数量: {len(signals_df)}")
    if signals_df.empty:
        print("[BACKTEST] 没有信号，退出")
        return

    # 2. 计算收益率
    returns_df = compute_forward_returns(signals_df, prices_df)
    print(f"[BACKTEST] 可计算收益的信号数: {len(returns_df)}")
    if returns_df.empty:
        print("[BACKTEST] 没有匹配到价格数据，请检查 daily_indicators 是否存在")
        return

    # 3. 汇总统计
    summary_df = summarize(returns_df)
    print("\n" + "=" * 80)
    print("按总分区间统计:")
    print("=" * 80)
    print(summary_df.to_string(index=False))

    # 4. 保存结果
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    end_label = end_date or datetime.now().strftime("%Y%m%d")
    csv_path = output_dir / f"backtest_signals_{start_date}_{end_label}.csv"
    md_path = output_dir / f"backtest_signals_{start_date}_{end_label}.md"

    returns_df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(f"# AlphaRadar 信号回测报告\n\n")
        f.write(f"- 数据源: {args.source}\n")
        f.write(f"- 回测区间: {start_date} ~ {end_label}\n")
        f.write(f"- 信号总数: {len(returns_df)}\n\n")
        f.write(summary_df.to_markdown(index=False))
        f.write("\n")

    print(f"\n[BACKTEST] 明细已保存: {csv_path}")
    print(f"[BACKTEST] 报告已保存: {md_path}")


if __name__ == "__main__":
    main()
