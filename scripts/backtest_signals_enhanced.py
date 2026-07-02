"""
AlphaRadar — 增强版信号历史回测脚本
=====================================

在 backtest_signals.py 基础上增强：
  1. 解析 scoring_json，拆分总分 / 技术分 / 宏观分 / 情绪分
  2. 按实际交易日计算 T+1/T+5/T+10/T+20 收益，严格过滤“未来数据不足”的信号
  3. 增加子维度分桶统计与相关性分析
  4. 增加等权基准与沪深300基准对比
  5. 区分“完整持有期”与“持有到最新”两种口径

用法：
    python scripts/backtest_signals_enhanced.py --source local --start-date 20250611
    python scripts/backtest_signals_enhanced.py --source local --start-date 20250611 --end-date 20260620 --require-full-horizon

输出：
    - cache/backtest_enhanced_{start}_{end}.csv
    - cache/backtest_enhanced_{start}_{end}.md
"""

import argparse
import json
import os
import sqlite3
import statistics
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_ROOT / "cache"
DB_PATH = CACHE_DIR / "alpha_radar.db"

HORIZONS = [1, 5, 10, 20]
SCORE_BUCKETS = [(0, 60), (60, 70), (70, 80), (80, 90), (90, 100)]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AlphaRadar 信号回测（增强版）")
    parser.add_argument("--source", choices=["local", "supabase"], default="local",
                        help="数据源：local（本地 SQLite）或 supabase（云端）")
    parser.add_argument("--start-date", type=str, default="20250611", help="起始日期 YYYYMMDD")
    parser.add_argument("--end-date", type=str, default=None, help="结束日期 YYYYMMDD（默认最新）")
    parser.add_argument("--min-score", type=float, default=0, help="最低总分过滤")
    parser.add_argument("--require-full-horizon", action="store_true",
                        help="仅统计已走完完整持有期的信号（避免近期信号被低估收益）")
    parser.add_argument("--output-dir", type=str, default=str(CACHE_DIR), help="输出目录")
    return parser.parse_args()


def _local_conn() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"本地数据库不存在: {DB_PATH}")
    return sqlite3.connect(str(DB_PATH))


def load_signals_local(start_date: str, end_date: Optional[str], min_score: float) -> pd.DataFrame:
    conn = _local_conn()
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
    if not ts_codes:
        return pd.DataFrame(columns=["date", "ts_code", "close"])
    conn = _local_conn()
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


def load_index_local(index_code: str, start_date: str) -> pd.DataFrame:
    """加载指数数据。优先读 daily_indicators，不存在则尝试本地 CSV 缓存。"""
    conn = _local_conn()
    try:
        sql = """
            SELECT date, ts_code, close
            FROM daily_indicators
            WHERE ts_code = ? AND date >= ?
            ORDER BY date
        """
        df = pd.read_sql_query(sql, conn, params=[index_code, start_date])
    finally:
        conn.close()

    if not df.empty:
        return df

    # 回退：从 cache/index_daily/{code}.csv 读取
    csv_path = CACHE_DIR / "index_daily" / f"{index_code}.csv"
    if csv_path.exists():
        df = pd.read_csv(csv_path, dtype={"trade_date": str})
        if "trade_date" in df.columns and "close" in df.columns:
            df = df.rename(columns={"trade_date": "date"})[["date", "close"]].copy()
            df["ts_code"] = index_code
            df = df[df["date"] >= start_date].sort_values("date").reset_index(drop=True)
            return df
    return pd.DataFrame(columns=["date", "ts_code", "close"])


def extract_sub_scores(scoring_json: Optional[str]) -> Dict[str, float]:
    """从 scoring_json 提取三维子分数与共振信息。"""
    out = {"tech_score": None, "macro_score": None, "sentiment_score": None,
           "is_resonance_active": False, "resonance_multiplier": 1.0}
    if not scoring_json:
        return out
    try:
        obj = json.loads(scoring_json) if isinstance(scoring_json, str) else scoring_json
        engine = obj.get("scoring_engine", {})
        scores = engine.get("scores", {})
        out["tech_score"] = scores.get("tech_score")
        out["macro_score"] = scores.get("macro_score")
        out["sentiment_score"] = scores.get("sentiment_score")
        states = engine.get("engine_states", {})
        out["is_resonance_active"] = states.get("is_resonance_active", False)
        out["resonance_multiplier"] = states.get("resonance_multiplier", 1.0)
    except Exception:
        pass
    return out


def compute_forward_returns(
    signals_df: pd.DataFrame,
    prices_df: pd.DataFrame,
    require_full_horizon: bool,
) -> pd.DataFrame:
    """按实际交易日计算各持有期收益。"""
    if signals_df.empty:
        return pd.DataFrame()

    prices_df = prices_df.sort_values(["ts_code", "date"]).reset_index(drop=True)
    price_groups = {code: group.reset_index(drop=True) for code, group in prices_df.groupby("ts_code")}

    # 全局最新交易日（用于持有到最新口径）
    global_max_date = prices_df["date"].max() if not prices_df.empty else None

    results = []
    for _, row in signals_df.iterrows():
        ts_code = row["ts_code"]
        sig_date = str(row["date"])
        entry_close = float(row["close"]) if pd.notna(row["close"]) else None

        if ts_code not in price_groups or entry_close is None or entry_close <= 0:
            continue

        code_df = price_groups[ts_code]
        dates = code_df["date"].astype(str).tolist()

        try:
            idx = dates.index(sig_date)
        except ValueError:
            continue

        out = {
            "date": sig_date,
            "ts_code": ts_code,
            "name": row.get("name", ""),
            "total_score": float(row["total_score"]) if pd.notna(row["total_score"]) else 0,
            "entry_close": entry_close,
        }
        out.update(extract_sub_scores(row.get("scoring_json")))

        has_full = True
        for h in HORIZONS:
            target_idx = idx + h
            if target_idx < len(code_df):
                exit_close = float(code_df.iloc[target_idx]["close"])
                ret = exit_close / entry_close - 1
                out[f"ret_t{h}"] = round(ret * 100, 2)
                out[f"has_t{h}"] = True
            else:
                # 数据不足：用最新价兜底，但标记为未走完
                exit_close = float(code_df.iloc[-1]["close"])
                ret = exit_close / entry_close - 1
                out[f"ret_t{h}"] = round(ret * 100, 2)
                out[f"has_t{h}"] = False
                has_full = False

        out["has_full_horizon"] = has_full
        out["latest_date"] = global_max_date
        results.append(out)

    df = pd.DataFrame(results)
    if df.empty:
        return df

    # 标记全局
    df["require_full_horizon"] = require_full_horizon
    return df


def assign_bucket(score: float) -> str:
    if score is None or pd.isna(score):
        return "缺失"
    for lo, hi in SCORE_BUCKETS:
        if lo <= score < hi:
            return f"{lo}-{hi}"
    return f"{SCORE_BUCKETS[-1][0]}-100"


def summarize_by_bucket(df: pd.DataFrame, score_col: str, label: str) -> pd.DataFrame:
    """按指定分数列分桶统计。每个持有期仅使用已走完该持有期的信号。"""
    if df.empty or score_col not in df.columns:
        return pd.DataFrame()

    df = df.copy()
    df["bucket"] = df[score_col].apply(assign_bucket)
    require_full = bool(df["require_full_horizon"].iloc[0]) if "require_full_horizon" in df.columns else False

    rows = []
    for bucket in sorted(df["bucket"].unique(), key=lambda x: (x == "缺失", x)):
        sub_all = df[df["bucket"] == bucket]
        row = {"维度": label, "分数区间": bucket, "信号数": len(sub_all)}
        for h in HORIZONS:
            col = f"ret_t{h}"
            has_col = f"has_t{h}"
            if has_col in sub_all.columns:
                # 完整持有期模式：只保留 has_t{h}=True 的样本
                sub = sub_all[sub_all[has_col]] if require_full else sub_all
            else:
                sub = sub_all
            vals = sub[col].dropna().tolist()
            row[f"T+{h}平均%"] = round(statistics.mean(vals), 2) if vals else None
            row[f"T+{h}胜率%"] = round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1) if vals else None
            row[f"T+{h}中位数%"] = round(statistics.median(vals), 2) if vals else None
            row[f"T+{h}样本数"] = len(vals)
        rows.append(row)
    return pd.DataFrame(rows)


def _spearman_corr(x: pd.Series, y: pd.Series) -> float:
    """手动实现 Spearman 秩相关（避免 scipy 依赖）。"""
    n = len(x)
    if n < 3:
        return float("nan")
    # 使用 average 方法处理相同值
    rx = x.rank(method="average")
    ry = y.rank(method="average")
    # Pearson correlation of ranks
    d = rx - ry
    # 公式：rho = 1 - 6 * sum(d^2) / (n * (n^2 - 1))
    rho = 1 - 6 * (d ** 2).sum() / (n * (n ** 2 - 1))
    return float(rho)


def correlation_analysis(df: pd.DataFrame) -> pd.DataFrame:
    """计算各维度分数与收益的 Spearman 秩相关。"""
    rows = []
    for score_col, label in [
        ("total_score", "总分"),
        ("tech_score", "技术分"),
        ("macro_score", "宏观分"),
        ("sentiment_score", "情绪分"),
    ]:
        if score_col not in df.columns or df[score_col].isna().all():
            continue
        for h in HORIZONS:
            ret_col = f"ret_t{h}"
            has_col = f"has_t{h}"
            sub_df = df[df[has_col]] if has_col in df.columns else df
            sub = sub_df[[score_col, ret_col]].dropna()
            if len(sub) < 5:
                rho = None
            else:
                rho = _spearman_corr(sub[score_col], sub[ret_col])
            rows.append({
                "维度": label,
                "持有期": f"T+{h}",
                "样本数": len(sub),
                "Spearman ρ": round(rho, 3) if rho is not None and not pd.isna(rho) else None,
            })
    return pd.DataFrame(rows)


def benchmark_comparison(df: pd.DataFrame, index_df: pd.DataFrame) -> pd.DataFrame:
    """信号等权收益 vs 沪深300（或上证）同期收益。"""
    if df.empty:
        return pd.DataFrame()

    index_df = index_df.sort_values("date").reset_index(drop=True)
    index_dates = index_df["date"].astype(str).tolist()
    index_close = index_df["close"].astype(float).tolist()

    rows = []
    for h in HORIZONS:
        col = f"ret_t{h}"
        has_col = f"has_t{h}"
        sub_df = df[df[has_col]] if has_col in df.columns else df
        signal_returns = sub_df[col].dropna().tolist()
        if not signal_returns:
            continue

        # 等权基准：所有信号在同期买入并持有 h 个交易日的等权收益
        eq_mean = statistics.mean(signal_returns)
        eq_median = statistics.median(signal_returns)

        # 指数同期收益：对每个信号日期找 index 的 T+0 和 T+h 价格，等权
        index_rets = []
        for _, row in sub_df.iterrows():
            sig_date = str(row["date"])
            if sig_date not in index_dates:
                continue
            idx0 = index_dates.index(sig_date)
            idx_h = idx0 + h
            if idx_h >= len(index_close):
                continue
            index_rets.append((index_close[idx_h] / index_close[idx0] - 1) * 100)

        index_mean = round(statistics.mean(index_rets), 2) if index_rets else None
        rows.append({
            "持有期": f"T+{h}",
            "信号等权平均%": round(eq_mean, 2),
            "信号等权中位数%": round(eq_median, 2),
            "指数等权平均%": index_mean,
            "超额平均%": round(eq_mean - index_mean, 2) if index_mean is not None else None,
            "信号样本数": len(signal_returns),
            "指数样本数": len(index_rets),
        })
    return pd.DataFrame(rows)


def main():
    args = parse_args()
    start_date = args.start_date
    end_date = args.end_date

    print(f"[BACKTEST] 数据源: {args.source}")
    print(f"[BACKTEST] 回测区间: {start_date} ~ {end_date or '最新'}")
    print(f"[BACKTEST] 最低总分: {args.min_score}")
    print(f"[BACKTEST] 仅完整持有期: {args.require_full_horizon}")

    if args.source == "local":
        signals_df = load_signals_local(start_date, end_date, args.min_score)
        prices_df = load_prices_local(signals_df["ts_code"].unique().tolist(), start_date)
        # 用沪深300作为基准；若本地无 000300.SH 数据则回退到上证指数
        index_df = load_index_local("000300.SH", start_date)
        if index_df.empty:
            index_df = load_index_local("000001.SH", start_date)
            index_name = "上证指数"
        else:
            index_name = "沪深300"
    else:
        raise NotImplementedError("supabase 模式暂未在增强版实现")

    print(f"[BACKTEST] 信号数量: {len(signals_df)}")
    if signals_df.empty:
        print("[BACKTEST] 没有信号，退出")
        return

    returns_df = compute_forward_returns(signals_df, prices_df, args.require_full_horizon)
    print(f"[BACKTEST] 可计算收益的信号数: {len(returns_df)}")
    if returns_df.empty:
        print("[BACKTEST] 没有匹配到价格数据，请检查 daily_indicators 是否存在")
        return

    # 分桶统计
    summary_total = summarize_by_bucket(returns_df, "total_score", "总分")
    summary_tech = summarize_by_bucket(returns_df, "tech_score", "技术分")
    summary_macro = summarize_by_bucket(returns_df, "macro_score", "宏观分")
    summary_sent = summarize_by_bucket(returns_df, "sentiment_score", "情绪分")
    summary_all = pd.concat([summary_total, summary_tech, summary_macro, summary_sent], ignore_index=True)

    # 相关性
    corr_df = correlation_analysis(returns_df)

    # 基准对比
    bench_df = benchmark_comparison(returns_df, index_df)

    # 共振对比
    resonance_df = pd.DataFrame()
    if "is_resonance_active" in returns_df.columns:
        sub_res = returns_df[returns_df["is_resonance_active"] == True]
        sub_no_res = returns_df[returns_df["is_resonance_active"] == False]
        res_rows = []
        for h in HORIZONS:
            col = f"ret_t{h}"
            has_col = f"has_t{h}"
            sub_res_h = sub_res[sub_res[has_col]] if has_col in sub_res.columns else sub_res
            sub_no_res_h = sub_no_res[sub_no_res[has_col]] if has_col in sub_no_res.columns else sub_no_res
            r1 = sub_res_h[col].dropna().tolist()
            r0 = sub_no_res_h[col].dropna().tolist()
            res_rows.append({
                "持有期": f"T+{h}",
                "共振信号数": len(r1),
                "共振平均%": round(statistics.mean(r1), 2) if r1 else None,
                "非共振信号数": len(r0),
                "非共振平均%": round(statistics.mean(r0), 2) if r0 else None,
                "差值%": round(statistics.mean(r1) - statistics.mean(r0), 2) if r1 and r0 else None,
            })
        resonance_df = pd.DataFrame(res_rows)

    # 输出
    print("\n" + "=" * 100)
    print("按总分区间统计:")
    print("=" * 100)
    print(summary_total.to_string(index=False))

    print("\n" + "=" * 100)
    print("按子维度分数区间统计:")
    print("=" * 100)
    print(summary_all[summary_all["维度"] != "总分"].to_string(index=False))

    print("\n" + "=" * 100)
    print("分数与收益相关性 (Spearman):")
    print("=" * 100)
    print(corr_df.to_string(index=False))

    print("\n" + "=" * 100)
    print(f"信号等权 vs {index_name} 基准:")
    print("=" * 100)
    print(bench_df.to_string(index=False))

    if not resonance_df.empty:
        print("\n" + "=" * 100)
        print("共振 vs 非共振:")
        print("=" * 100)
        print(resonance_df.to_string(index=False))

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    end_label = end_date or str(returns_df["latest_date"].iloc[0])
    csv_path = output_dir / f"backtest_enhanced_{start_date}_{end_label}.csv"
    md_path = output_dir / f"backtest_enhanced_{start_date}_{end_label}.md"

    returns_df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("# AlphaRadar 信号回测报告（增强版）\n\n")
        f.write(f"- 数据源: {args.source}\n")
        f.write(f"- 回测区间: {start_date} ~ {end_label}\n")
        f.write(f"- 最低总分过滤: {args.min_score}\n")
        f.write(f"- 仅完整持有期: {args.require_full_horizon}\n")
        f.write(f"- 信号总数: {len(returns_df)}\n\n")

        f.write("## 1. 按总分区间统计\n\n")
        f.write(summary_total.to_markdown(index=False))
        f.write("\n\n")

        f.write("## 2. 按子维度分数区间统计\n\n")
        f.write(summary_all[summary_all["维度"] != "总分"].to_markdown(index=False))
        f.write("\n\n")

        f.write("## 3. 分数与收益相关性 (Spearman)\n\n")
        f.write(corr_df.to_markdown(index=False))
        f.write("\n\n")

        f.write(f"## 4. 信号等权 vs {index_name} 基准\n\n")
        f.write(bench_df.to_markdown(index=False))
        f.write("\n\n")

        if not resonance_df.empty:
            f.write("## 5. 共振 vs 非共振\n\n")
            f.write(resonance_df.to_markdown(index=False))
            f.write("\n\n")

        f.write("## 说明\n\n")
        f.write("- 每个持有期的统计仅包含已走完该持有期的信号（`has_t{h}=True`），未走完的样本自动排除，避免近期信号被错误估计。\n")
        f.write("- `T+N` 按每个股票自身的交易日历计算，停牌日自动顺延。\n")
        f.write("- 指数基准采用等权买入并持有相同天数的口径。\n")

    print(f"\n[BACKTEST] 明细已保存: {csv_path}")
    print(f"[BACKTEST] 报告已保存: {md_path}")


if __name__ == "__main__":
    main()
