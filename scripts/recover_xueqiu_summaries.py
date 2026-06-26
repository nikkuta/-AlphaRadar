"""
从 Supabase 恢复 xueqiu_summaries 到本地 SQLite

用法: python scripts/recover_xueqiu_summaries.py 2026-06-25
      python scripts/recover_xueqiu_summaries.py           # 默认恢复 2026-06-25

场景: 多电脑协作时，公司电脑生成的摘要 sync 到 Supabase 后，
      家里电脑本地 SQLite 没有对应日期的摘要数据，
      用此脚本从云端拉回补齐。
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from config.settings import SUPABASE_URL, SUPABASE_KEY
from supabase import create_client
from core.db import get_connection
import json


def recover(date_str: str):
    if not SUPABASE_URL or not SUPABASE_KEY:
        print("[ERROR] SUPABASE_URL / SUPABASE_KEY 未配置，请在 config/.env 中设置")
        return

    try:
        sb = create_client(SUPABASE_URL, SUPABASE_KEY)
    except Exception as e:
        print(f"[ERROR] Supabase 连接失败: {e}")
        return

    conn = get_connection()
    try:
        res = sb.table('xueqiu_summaries').select('*').eq('date', date_str).execute()
        rows = res.data or []
        if not rows:
            print(f"Supabase 中无 {date_str} 的大V摘要")
            return

        records = []
        for r in rows:
            records.append({
                "date": r["date"],
                "user_id": r["user_id"],
                "user_name": r["user_name"],
                "summary": r.get("summary", ""),
                "key_points": json.dumps(r.get("key_points", []), ensure_ascii=False),
                "mentions_stocks": json.dumps(r.get("mentions_stocks", []), ensure_ascii=False),
                "mentions_sectors": json.dumps(r.get("mentions_sectors", []), ensure_ascii=False),
                "action_signals": json.dumps(r.get("action_signals", []), ensure_ascii=False),
                "post_count": r.get("post_count", 0),
                "posts_hash": r.get("posts_hash", ""),
                "model": r.get("model", ""),
                "generated_at": r.get("generated_at", ""),
            })

        # 先删旧数据避免主键冲突
        conn.execute("DELETE FROM xueqiu_summaries WHERE date = ?", (date_str,))
        for rec in records:
            conn.execute(
                """INSERT INTO xueqiu_summaries
                   (date, user_id, user_name, summary, key_points, mentions_stocks,
                    mentions_sectors, action_signals, post_count, posts_hash,
                    model, generated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (rec["date"], rec["user_id"], rec["user_name"], rec["summary"],
                 rec["key_points"], rec["mentions_stocks"], rec["mentions_sectors"],
                 rec["action_signals"], rec["post_count"], rec["posts_hash"],
                 rec["model"], rec["generated_at"]),
            )
        conn.commit()
        print(f"已恢复 {len(records)} 条 {date_str} 大V摘要到本地 SQLite")
    except Exception as e:
        print(f"[ERROR] 恢复 {date_str} 大V摘要失败: {e}")
    finally:
        conn.close()


if __name__ == "__main__":
    date_str = sys.argv[1] if len(sys.argv) > 1 else "2026-06-25"
    recover(date_str)
