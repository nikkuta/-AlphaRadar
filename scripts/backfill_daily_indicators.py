"""
回填 daily_indicators 全量历史数据
从 cache/daily/*.csv 批量计算 OHLCV + MA5/MA10/MA20/vol_ma5，写入 SQLite。
"""

import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [str(_PROJECT_ROOT), _SRC_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from core.db import get_connection

DAILY_DIR = _PROJECT_ROOT / "cache" / "daily"
KEEP_DAYS = 250  # 保留最近 250 个交易日（约 1 年）

BATCH_SIZE = 5000  # 每批写入行数


def compute_indicators(csv_path: Path) -> list[dict]:
    """读取一只股票的 CSV，计算全部历史日期的指标。"""
    df = pd.read_csv(csv_path, dtype={"trade_date": str})
    if df.empty or len(df) < 5:
        return []

    # 只保留需要的列，按日期排序
    df = df.sort_values("trade_date")
    ts_code = df["ts_code"].iloc[0]

    # 计算滚动均线
    close_s = df["close"].astype(float)
    vol_s = df["vol"].astype(float)

    df["ma5"] = close_s.rolling(5, min_periods=5).mean().round(2)
    df["ma10"] = close_s.rolling(10, min_periods=10).mean().round(2)
    df["ma20"] = close_s.rolling(20, min_periods=20).mean().round(2)
    df["vol_ma5"] = vol_s.rolling(5, min_periods=5).mean().round(2)

    # 只保留最近 KEEP_DAYS 行
    df = df.tail(KEEP_DAYS)

    rows = []
    for _, row in df.iterrows():
        rows.append({
            "date": row["trade_date"],
            "ts_code": ts_code,
            "open": round(float(row["open"]), 2),
            "high": round(float(row["high"]), 2),
            "low": round(float(row["low"]), 2),
            "close": round(float(row["close"]), 2),
            "vol": round(float(row["vol"]), 2),
            "ma5": float(row["ma5"]) if pd.notna(row["ma5"]) else None,
            "ma10": float(row["ma10"]) if pd.notna(row["ma10"]) else None,
            "ma20": float(row["ma20"]) if pd.notna(row["ma20"]) else None,
            "vol_ma5": float(row["vol_ma5"]) if pd.notna(row["vol_ma5"]) else None,
        })
    return rows


def main():
    csv_files = sorted(DAILY_DIR.glob("*.csv"))
    total_stocks = len(csv_files)
    print(f"发现 {total_stocks} 只股票的 CSV 缓存")
    print(f"保留最近 {KEEP_DAYS} 个交易日")

    conn = get_connection()

    # 先清空旧数据
    conn.execute("DELETE FROM daily_indicators")
    conn.commit()
    print("已清空 daily_indicators 旧数据")

    all_rows = []
    processed = 0
    t0 = time.time()

    for csv_path in csv_files:
        rows = compute_indicators(csv_path)
        all_rows.extend(rows)
        processed += 1

        if processed % 500 == 0:
            elapsed = time.time() - t0
            rate = processed / elapsed
            eta = (total_stocks - processed) / rate if rate > 0 else 0
            print(f"  进度: {processed}/{total_stocks} "
                  f"({processed*100//total_stocks}%) "
                  f"| {rate:.0f} 只/秒 | 预计剩余 {eta:.0f}s")

    # 批量写入
    print(f"\n计算完成，共 {len(all_rows)} 行，写入 SQLite...")
    for i in range(0, len(all_rows), BATCH_SIZE):
        batch = all_rows[i:i + BATCH_SIZE]
        conn.executemany(
            """INSERT OR REPLACE INTO daily_indicators
               (date, ts_code, open, high, low, close, vol, ma5, ma10, ma20, vol_ma5)
               VALUES (:date, :ts_code, :open, :high, :low, :close, :vol,
                       :ma5, :ma10, :ma20, :vol_ma5)""",
            batch,
        )
        conn.commit()
        print(f"  写入 {i + len(batch)}/{len(all_rows)}")

    conn.close()
    elapsed = time.time() - t0
    print(f"\n完成！{total_stocks} 只股票, {len(all_rows)} 行, 耗时 {elapsed:.1f}s")


if __name__ == "__main__":
    main()
