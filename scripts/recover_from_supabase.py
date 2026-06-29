"""从 Supabase 恢复 daily_indicators 和 rs_daily 到本地 SQLite"""
import sys, time
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))
from config.settings import SUPABASE_URL, SUPABASE_KEY
from supabase import create_client
import sqlite3

sb = create_client(SUPABASE_URL, SUPABASE_KEY)
conn = sqlite3.connect('cache/alpha_radar.db')

# ── Step 1: 恢复 daily_indicators ──
print("[RECOVER] 从 Supabase 拉取 daily_indicators...")
total = 0
offset = 0
batch = 1000

while True:
    r = sb.table('daily_indicators').select('*').range(offset, offset + batch - 1).order('date').execute()
    rows = r.data or []
    if not rows: break
    
    for row in rows:
        conn.execute("""INSERT OR REPLACE INTO daily_indicators 
            (date,ts_code,open,high,low,close,vol,vol_ma5,ma5,ma10,ma20)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (row['date'],row['ts_code'],row.get('open'),row.get('high'),row.get('low'),
             row.get('close'),row.get('vol'),row.get('vol_ma5'),row.get('ma5'),
             row.get('ma10'),row.get('ma20')))
    
    total += len(rows)
    offset += batch
    if offset % 50000 == 0:
        print(f"  daily_indicators: {total:,} rows...")
        conn.commit()
    time.sleep(0.1)

conn.commit()
print(f"  [OK] daily_indicators: {total:,} rows")

# ── Step 2: 恢复 rs_daily ──
print("[RECOVER] 从 Supabase 拉取 rs_daily...")
total2 = 0
offset = 0

while True:
    r = sb.table('rs_daily').select('*').range(offset, offset + batch - 1).order('date').execute()
    rows = r.data or []
    if not rows: break
    
    for row in rows:
        conn.execute("""INSERT OR REPLACE INTO rs_daily (date,ts_code,rs)
            VALUES (?,?,?)""",
            (row['date'],row['ts_code'],row.get('rs')))
    
    total2 += len(rows)
    offset += batch
    if offset % 50000 == 0:
        print(f"  rs_daily: {total2:,} rows...")
        conn.commit()
    time.sleep(0.1)

conn.commit()
conn.close()
print(f"  [OK] rs_daily: {total2:,} rows")
print(f"\n[DONE] 恢复完成: daily_indicators={total} rs_daily={total2}")
