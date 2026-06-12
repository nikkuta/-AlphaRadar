"""
同步信号股历史 K 线数据到 Supabase
=====================================
只同步出现在 signals 表中的股票的历史数据（而非全市场 5500 只），
用于前端 K 线弹窗渲染。

用法：
    python scripts/sync_signal_klines.py
"""

import sys
import os
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(_PROJECT_ROOT / "config"))

import sqlite3
import pandas as pd
from config.settings import SUPABASE_URL, SUPABASE_KEY

DB_PATH = _PROJECT_ROOT / "cache" / "alpha_radar.db"


def get_supabase_client():
    if not SUPABASE_URL or not SUPABASE_KEY:
        print("[ERROR] Supabase 未配置")
        return None
    from supabase import create_client
    client = create_client(SUPABASE_URL, SUPABASE_KEY)
    print(f"[OK] Supabase: {SUPABASE_URL}")
    return client


def main():
    print("=" * 60)
    print("AlphaRadar — 信号股历史 K 线同步")
    print("=" * 60)

    client = get_supabase_client()
    if not client:
        return

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    # 1. 获取所有出现过的信号股 ts_code
    signal_codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM signals"
    ).fetchall()]
    print(f"\n[INFO] 信号股数量: {len(signal_codes)}")

    # 2. 读取这些股票的全量历史 daily_indicators
    if signal_codes:
        placeholders = ",".join(["?"] * len(signal_codes))
        query = f"""
            SELECT * FROM daily_indicators
            WHERE ts_code IN ({placeholders})
            ORDER BY date ASC
        """
        df_ind = pd.read_sql(query, conn, params=signal_codes)
        print(f"[INFO] daily_indicators: {len(df_ind)} 行")

        # NaN → None
        df_ind = df_ind.astype(object).where(pd.notna(df_ind), None)
        records = df_ind.to_dict(orient="records")

        # 分批上传
        BATCH = 500
        success = 0
        for i in range(0, len(records), BATCH):
            batch = records[i:i + BATCH]
            try:
                client.table("daily_indicators").upsert(batch, on_conflict=None).execute()
                success += len(batch)
                print(f"  [{i//BATCH + 1}] {len(batch)} 行 OK")
            except Exception as e:
                print(f"  [{i//BATCH + 1}] {len(batch)} 行 FAIL: {e}")
            if i + BATCH < len(records):
                time.sleep(0.3)

        print(f"[OK] daily_indicators 同步完成: {success}/{len(records)}")

    # 3. 读取 rs_daily
    if signal_codes:
        query_rs = f"""
            SELECT * FROM rs_daily
            WHERE ts_code IN ({placeholders})
            ORDER BY date ASC
        """
        df_rs = pd.read_sql(query_rs, conn, params=signal_codes)
        print(f"\n[INFO] rs_daily: {len(df_rs)} 行")

        if not df_rs.empty:
            df_rs = df_rs.astype(object).where(pd.notna(df_rs), None)
            records_rs = df_rs.to_dict(orient="records")

            success_rs = 0
            for i in range(0, len(records_rs), BATCH):
                batch = records_rs[i:i + BATCH]
                try:
                    client.table("rs_daily").upsert(batch, on_conflict=None).execute()
                    success_rs += len(batch)
                    print(f"  [{i//BATCH + 1}] {len(batch)} 行 OK")
                except Exception as e:
                    print(f"  [{i//BATCH + 1}] {len(batch)} 行 FAIL: {e}")
                if i + BATCH < len(records_rs):
                    time.sleep(0.3)

            print(f"[OK] rs_daily 同步完成: {success_rs}/{len(records_rs)}")

    conn.close()
    print(f"\n{'=' * 60}")
    print("[DONE] 信号股历史数据同步完成")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
