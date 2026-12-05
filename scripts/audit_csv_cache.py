"""
AlphaRadar — CSV 缓存历史假数据审计脚本
==========================================
扫描 cache/daily/*.csv 和 cache/index_daily/*.csv，检测：
  1. 非交易日行（周六/周日）
  2. 相邻行 OHLC 四位全等（疑似 Tushare 假数据）

用法：
    python scripts/audit_csv_cache.py              # 审计 + 自动清理
    python scripts/audit_csv_cache.py --dry-run    # 仅审计，不修改文件

输出：审计摘要 + 清理统计
"""

import sys
import os
from pathlib import Path
from datetime import datetime

import pandas as pd

# ── 路径 ─────────────────────────────────────────────────────
_PROJECT = Path(__file__).resolve().parent.parent
DAILY_DIR = _PROJECT / "cache" / "daily"
INDEX_DIR = _PROJECT / "cache" / "index_daily"

# OHLC 全等容忍度
OHLC_TOL = 0.001

DRY_RUN = "--dry-run" in sys.argv


def audit_file(csv_path: Path) -> dict:
    """审计单个 CSV 文件，返回问题统计。"""
    result = {
        "file": csv_path.name,
        "rows_before": 0,
        "rows_after": 0,
        "weekend_rows": [],       # [(trade_date, weekday_name), ...]
        "ohlc_dup_rows": [],      # [(trade_date, prev_trade_date), ...]
        "cleaned": False,
    }

    try:
        df = pd.read_csv(csv_path, dtype={"ts_code": str, "trade_date": str})
    except Exception as e:
        print(f"  [ERROR] 无法读取 {csv_path.name}: {e}")
        return result

    if df.empty or len(df) < 2:
        return result

    result["rows_before"] = len(df)

    # 先按 trade_date 排序再计算掩码，避免排序后用旧索引误删正常交易日
    df = df.sort_values("trade_date").reset_index(drop=True)

    # ── 检测 1: 非交易日行（周六 weekday=5, 周日 weekday=6）──
    weekend_mask = pd.to_datetime(df["trade_date"], format="%Y%m%d").dt.weekday >= 5
    if weekend_mask.any():
        weekend_dates = df.loc[weekend_mask, "trade_date"].tolist()
        weekday_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        for d in weekend_dates:
            wd = pd.to_datetime(d).weekday()
            result["weekend_rows"].append((d, weekday_names[wd]))

    # ── 检测 2: 相邻行 OHLC 全等 ──
    dup_indices = []
    for i in range(1, len(df)):
        curr = df.iloc[i]
        prev = df.iloc[i - 1]
        if (abs(float(curr["open"]) - float(prev["open"])) < OHLC_TOL
                and abs(float(curr["high"]) - float(prev["high"])) < OHLC_TOL
                and abs(float(curr["low"]) - float(prev["low"])) < OHLC_TOL
                and abs(float(curr["close"]) - float(prev["close"])) < OHLC_TOL):
            result["ohlc_dup_rows"].append((curr["trade_date"], prev["trade_date"]))
            dup_indices.append(i)

    # ── 清理 ──
    total_issues = len(result["weekend_rows"]) + len(dup_indices)
    if total_issues > 0 and not DRY_RUN:
        # 删除周末行 + OHLC 全等行
        weekend_idx = df.index[weekend_mask].tolist()
        remove_idx = sorted(set(weekend_idx + dup_indices))
        df = df.drop(index=remove_idx).reset_index(drop=True)
        df.to_csv(csv_path, index=False, encoding="utf-8-sig")
        result["cleaned"] = True

    result["rows_after"] = len(df) if not DRY_RUN else result["rows_before"] - total_issues

    return result


def main():
    mode = "DRY-RUN (仅审计)" if DRY_RUN else "审计 + 自动清理"
    print(f"\n{'='*70}")
    print(f"AlphaRadar CSV 缓存假数据审计  [{mode}]")
    print(f"{'='*70}\n")

    total_files = 0
    problem_files = 0
    total_weekend = 0
    total_ohlc_dup = 0
    total_cleaned_rows = 0

    # ── 审计 cache/daily/ ──
    for label, cache_dir in [("个股日线", DAILY_DIR), ("指数日线", INDEX_DIR)]:
        if not cache_dir.exists():
            print(f"[SKIP] {cache_dir} 不存在")
            continue

        csv_files = sorted(cache_dir.glob("*.csv"))
        print(f"── {label}: {cache_dir.name}/ ({len(csv_files)} 个文件) ──")

        for csv_path in csv_files:
            total_files += 1
            r = audit_file(csv_path)

            n_weekend = len(r["weekend_rows"])
            n_dup = len(r["ohlc_dup_rows"])

            if n_weekend == 0 and n_dup == 0:
                continue

            problem_files += 1
            total_weekend += n_weekend
            total_ohlc_dup += n_dup
            removed = n_weekend + n_dup
            total_cleaned_rows += removed

            # 打印详情
            tag = "已清理" if r["cleaned"] else "待清理"
            print(f"\n  [{tag}] {r['file']} ({r['rows_before']} 行)")

            if r["weekend_rows"]:
                dates_str = ", ".join(f"{d}({w})" for d, w in r["weekend_rows"][:10])
                suffix = f" ...共{n_weekend}行" if n_weekend > 10 else ""
                print(f"    非交易日行: {dates_str}{suffix}")

            if r["ohlc_dup_rows"]:
                dates_str = ", ".join(f"{d}(={p})" for d, p in r["ohlc_dup_rows"][:10])
                suffix = f" ...共{n_dup}行" if n_dup > 10 else ""
                print(f"    OHLC全等行: {dates_str}{suffix}")

        print()

    # ── 汇总 ──
    print(f"{'='*70}")
    print(f"审计汇总")
    print(f"{'='*70}")
    print(f"  扫描文件数:    {total_files}")
    print(f"  问题文件数:    {problem_files}")
    print(f"  非交易日假行:  {total_weekend}")
    print(f"  OHLC全等假行:  {total_ohlc_dup}")
    print(f"  合计问题行:    {total_cleaned_rows}")
    if not DRY_RUN:
        print(f"  操作:          已清理")
    else:
        print(f"  操作:          DRY-RUN，未修改任何文件")
        if total_cleaned_rows > 0:
            print(f"  → 去掉 --dry-run 参数即可自动清理")
    print(f"{'='*70}\n")

    if problem_files == 0:
        print("[OK] CSV 缓存干净，未发现假数据。\n")
    elif DRY_RUN:
        print(f"[ACTION] 发现 {total_cleaned_rows} 行假数据，重新运行去掉 --dry-run 即可清理。\n")
    else:
        print(f"[OK] 已清理 {total_cleaned_rows} 行假数据。\n")


if __name__ == "__main__":
    main()
