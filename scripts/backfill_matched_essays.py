"""
回填脚本：为历史 signals 补写 matched_essays 字段。

读取指定日期的 signals 记录，对每只股票重新执行情绪匹配，
将匹配到的小作文原文写入 matched_essays 列。

用途：一次性补齐 0611/0612 等历史数据，不影响已有打分。

运行方式：
    python scripts/backfill_matched_essays.py 20260611 20260612
"""

import sys
import json
import sqlite3
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
sys.path.insert(0, _SRC_DIR)
sys.path.insert(0, str(_PROJECT_ROOT))

from engine.sentiment_matcher import compute_sentiment_match


def backfill(conn: sqlite3.Connection, date: str) -> int:
    """为指定日期的所有 signals 回填 matched_essays。"""
    rows = conn.execute(
        "SELECT ts_code, name FROM signals WHERE date = ? ORDER BY ts_code",
        (date,),
    ).fetchall()

    if not rows:
        print(f"  [{date}] 无记录，跳过")
        return 0

    updated = 0
    for ts_code, name in rows:
        sent = compute_sentiment_match(ts_code, name, date)
        essays = sent.get("matched_essays", [])
        essays_json = json.dumps(essays, ensure_ascii=False) if essays else ""

        conn.execute(
            "UPDATE signals SET matched_essays = ? WHERE date = ? AND ts_code = ?",
            (essays_json, date, ts_code),
        )
        updated += 1
        mention = sent.get("mention_count", 0)
        tag = f"← {mention} 篇" if mention > 0 else "(无匹配)"
        print(f"  {ts_code} {name} {tag}")

    conn.commit()
    return updated


def main():
    dates = sys.argv[1:] if len(sys.argv) > 1 else ["20260611", "20260612"]

    db_path = _PROJECT_ROOT / "cache" / "alpha_radar.db"
    conn = sqlite3.connect(str(db_path))

    print(f"回填 matched_essays → {db_path.name}")
    total = 0
    for date in dates:
        print(f"\n[{date}]")
        total += backfill(conn, date)

    conn.close()
    print(f"\n完成：{total} 条回填")


if __name__ == "__main__":
    main()
