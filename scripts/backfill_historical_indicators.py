"""
AlphaRadar V3.0 — 历史指标回填脚本
====================================
从本地 CSV 缓存反算 daily_indicators 和 rs_daily 表的历史数据。
零 API 调用，纯本地计算，为前端 100 天 K 线/RS 趋势线准备数据。

背景：
  - scan_market.py 每次只写当天的 daily_indicators / rs_daily
  - 新环境首次运行 scan 后，这两个表只有 1 天数据
  - 前端需要 ~100 天历史来绘制 K 线图和 RS 趋势线
  - 本地已有 5296 个 CSV 缓存（2022-01-04 ~ 当天），本脚本直接读出反算

输入：cache/daily/{ts_code}.csv + cache/index_daily/000001.SH.csv
输出：daily_indicators 表 (date, ts_code, OHLCV, MA5/10/20, vol_ma5)
      rs_daily 表 (date, ts_code, rs_strength)

用法：
    python backfill_historical_indicators.py          # 默认最近 100 个交易日
    python backfill_historical_indicators.py 200      # 最近 200 个交易日
    python backfill_historical_indicators.py 0        # 全部历史（~1072 天，较慢）

运行时机：
    - 新机器首次 clone 后，跑完 scan_market.py 再做回填
    - 或者任何时候前端 K 线数据不够时补充
"""

import sys
import time
from pathlib import Path

import pandas as pd
import numpy as np

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [str(_PROJECT_ROOT), _SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import init_db, get_connection, upsert_daily_indicators, upsert_rs_daily
from engine.indicators import calculate_original_rs

# ── 常量 ──────────────────────────────────────────────────────────────────────
DAILY_DIR = _PROJECT_ROOT / "cache" / "daily"
INDEX_FILE = _PROJECT_ROOT / "cache" / "index_daily" / "000001.SH.csv"
BATCH_SIZE = 500  # 每攒 500 行提交一次 SQLite（过大易锁冲突）
RS_MIN_DAYS = 21   # RS 计算最少需要 21 天数据

# 默认回填最近 100 个交易日
_DEFAULT_LOOKBACK = 250  # 最近 250 个交易日（约 1 年）


def main():
    lookback_arg = int(sys.argv[1]) if len(sys.argv) > 1 else _DEFAULT_LOOKBACK
    # 0 表示全部历史
    lookback = lookback_arg if lookback_arg > 0 else 99999

    init_db()
    conn = get_connection()
    # 连接级超时：避免锁冲突立即失败
    conn.execute("PRAGMA busy_timeout=10000")

    # ── 读取上证指数缓存 ───────────────────────────────────────────────────
    print("[INDEX] 读取上证指数缓存...")
    if not INDEX_FILE.exists():
        print(f"[FATAL] 上证指数缓存不存在：{INDEX_FILE}")
        print("  → 请先运行 scan_market.py 下载指数数据")
        return

    sh_index = pd.read_csv(INDEX_FILE, dtype={"trade_date": str})
    sh_index["trade_date"] = sh_index["trade_date"].astype(str).str.strip()
    sh_index = sh_index.sort_values("trade_date").reset_index(drop=True)
    print(f"  [OK] {len(sh_index)} 天上证指数数据\n")

    # ── 列出所有 CSV ──────────────────────────────────────────────────────
    csv_files = sorted(DAILY_DIR.glob("*.csv"))
    total = len(csv_files)
    print(f"[SCAN] 发现 {total} 个 CSV 缓存文件")
    print(f"[CONFIG] 回填范围: 最近 {lookback} 个交易日 | 批次大小: {BATCH_SIZE} 行\n")

    daily_batch = []
    rs_batch = []
    total_daily = 0
    total_rs = 0
    skipped = 0
    no_data = 0
    t0 = time.time()

    for i, csv_path in enumerate(csv_files, 1):
        ts_code = csv_path.stem

        try:
            df = pd.read_csv(csv_path, dtype={"trade_date": str})
        except Exception:
            skipped += 1
            continue

        if df.empty or "close" not in df.columns:
            no_data += 1
            continue

        df["trade_date"] = df["trade_date"].astype(str).str.strip()
        df = df.sort_values("trade_date").reset_index(drop=True)

        # 限制回填范围
        if len(df) > lookback:
            df = df.tail(lookback).reset_index(drop=True)

        n_rows = len(df)
        if n_rows < 1:
            no_data += 1
            continue

        # ── 逐日计算 daily_indicators ──
        for idx, row in df.iterrows():
            trade_date = row["trade_date"]

            # 当日 OHLCV
            daily_item = {
                "date": trade_date,
                "ts_code": ts_code,
                "open": round(float(row.get("open", 0)), 2),
                "high": round(float(row.get("high", 0)), 2),
                "low": round(float(row.get("low", 0)), 2),
                "close": round(float(row.get("close", 0)), 2),
                "vol": round(float(row.get("vol", 0)), 2),
            }

            # 滑动均线（需要前 N 天数据，用当前行的位置往前看）
            pos = idx  # 当前行在 df 中的位置 (iloc)

            if pos >= 4:
                daily_item["vol_ma5"] = round(float(df["vol"].iloc[pos-4:pos+1].mean()), 2)
            else:
                daily_item["vol_ma5"] = None

            if pos >= 4:
                daily_item["ma5"] = round(float(df["close"].iloc[pos-4:pos+1].mean()), 2)
            else:
                daily_item["ma5"] = None

            if pos >= 9:
                daily_item["ma10"] = round(float(df["close"].iloc[pos-9:pos+1].mean()), 2)
            else:
                daily_item["ma10"] = None

            if pos >= 19:
                daily_item["ma20"] = round(float(df["close"].iloc[pos-19:pos+1].mean()), 2)
            else:
                daily_item["ma20"] = None

            daily_batch.append(daily_item)
            total_daily += 1

        # ── 计算 RS（需 >=21 天数据）──
        if n_rows >= RS_MIN_DAYS:
            stock_for_rs = df[["trade_date", "close"]].copy()
            stock_for_rs.rename(columns={"close": "stock_close"}, inplace=True)
            stock_for_rs = stock_for_rs.sort_values("trade_date").reset_index(drop=True)

            # 调用标准 RS 计算函数
            rs_result = calculate_original_rs(
                df[["trade_date", "close"]].copy(),
                sh_index[["trade_date", "close"]].copy(),
            )
            if not rs_result.empty:
                for _, rs_row in rs_result.iterrows():
                    rs_val = rs_row.get("rs")
                    if pd.notna(rs_val):
                        rs_batch.append({
                            "date": rs_row["date"],
                            "ts_code": ts_code,
                            "rs": round(float(rs_val), 2),
                        })
                        total_rs += 1

        # ── 批次提交（带重试，避免 WAL 锁冲突）──
        if len(daily_batch) >= BATCH_SIZE:
            for attempt in range(3):
                try:
                    upsert_daily_indicators(conn, daily_batch)
                    conn.commit()
                    daily_batch = []
                    break
                except Exception:
                    if attempt < 2:
                        time.sleep(0.5)
                    else:
                        raise

        if len(rs_batch) >= BATCH_SIZE:
            for attempt in range(3):
                try:
                    upsert_rs_daily(conn, rs_batch)
                    conn.commit()
                    rs_batch = []
                    break
                except Exception:
                    if attempt < 2:
                        time.sleep(0.5)
                    else:
                        raise

        # 进度报告 (每 500 只)
        if i % 500 == 0 or i == total:
            elapsed = time.time() - t0
            stock_s = elapsed / i if i > 0 else 0
            remain = (total - i) * stock_s
            print(
                f"  进度: {i}/{total} ({i/total*100:.1f}%) | "
                f"每日行: {total_daily} | RS: {total_rs} | "
                f"已用: {elapsed:.0f}s | 预计剩余: {remain:.0f}s"
            )

    # ── 提交剩余批次 ───────────────────────────────────────────────────────
    if daily_batch:
        upsert_daily_indicators(conn, daily_batch)
        conn.commit()
    if rs_batch:
        upsert_rs_daily(conn, rs_batch)
        conn.commit()

    elapsed = time.time() - t0

    # ── 汇总 ──────────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("AlphaRadar V3.0 — 历史指标回填完成")
    print("=" * 60)
    print(f"  处理 CSV:   {total} 个 (跳过: {skipped}, 无数据: {no_data})")
    print(f"  daily_indicators: {total_daily} 行")
    print(f"  rs_daily:        {total_rs} 行")
    print(f"  总耗时:   {elapsed:.0f}s ({elapsed/60:.1f}分钟)")
    print(f"  平均速度: {elapsed/total:.2f}s/只")

    # ── 验证 ──────────────────────────────────────────────────────────────
    cur = conn.execute("SELECT COUNT(*), COUNT(DISTINCT date) FROM daily_indicators")
    di_rows, di_dates = cur.fetchone()
    cur = conn.execute("SELECT COUNT(*), COUNT(DISTINCT date) FROM rs_daily")
    rs_rows, rs_dates = cur.fetchone()
    print(f"\n  数据库当前状态:")
    print(f"    daily_indicators: {di_rows} 行, {di_dates} 个交易日")
    print(f"    rs_daily:         {rs_rows} 行, {rs_dates} 个交易日")
    print("=" * 60)

    conn.close()


if __name__ == "__main__":
    main()
