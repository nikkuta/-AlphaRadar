"""
AlphaRadar — feishu_essays.published_at 历史回填脚本
=====================================================
背景：
    V2.0 之前 feishu_essays 只存抓取时间（created_at），真实发布时间丢失。
    但 JSON 日缓存 cache/news/feishu_essays_{date}.json 中一直保留
    飞书消息的真实发布时间（datetime 字段）。

本脚本：
    遍历全部 JSON 日缓存，按 essay_id（= content_hash）匹配 SQLite 行，
    回填 published_at（真实发布时间，北京时间 YYYY-MM-DD HH:MM:SS）。

用法：
    python scripts/backfill_essay_published_at.py
    python scripts/backfill_essay_published_at.py --dry   # 只统计不写入
"""
import sys
import json
import argparse
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection, init_db, DB_PATH  # noqa: E402

CACHE_GLOB = "feishu_essays_2*.json"


def main():
    parser = argparse.ArgumentParser(description="回填 feishu_essays.published_at")
    parser.add_argument("--dry", action="store_true", help="只统计不写入")
    args = parser.parse_args()

    init_db()

    cache_dir = _PROJECT_ROOT / "cache" / "news"
    cache_files = sorted(cache_dir.glob(CACHE_GLOB))
    # 排除全量累积文件，只处理日缓存
    cache_files = [f for f in cache_files if f.name != "feishu_essays_all.json"]
    if not cache_files:
        print("[BACKFILL] 未找到任何日缓存文件")
        return

    # content_hash -> published_at（后出现的文件不覆盖先出现的，内容哈希相同则发布时间必然相同）
    hash_to_time = {}
    for cf in cache_files:
        try:
            data = json.loads(cf.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[BACKFILL] [WARN] 缓存读取失败 {cf.name}: {e}")
            continue
        for item in data:
            h = item.get("content_hash", "")
            dt = item.get("datetime", "")
            if h and dt:
                hash_to_time.setdefault(h, dt)

    print(f"[BACKFILL] 从 {len(cache_files)} 个日缓存中收集到 {len(hash_to_time)} 条发布时间")

    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT date, essay_id, published_at FROM feishu_essays"
        ).fetchall()
        total = len(rows)
        already = sum(1 for r in rows if r[2])
        matched = 0
        unmatched = 0
        updates = []
        for date, essay_id, published_at in rows:
            if published_at:
                continue
            dt = hash_to_time.get(essay_id)
            if dt:
                matched += 1
                updates.append((dt, date, essay_id))
            else:
                unmatched += 1

        print(f"[BACKFILL] 库中共 {total} 行：已有发布时间 {already} 行，"
              f"可回填 {matched} 行，缓存缺失 {unmatched} 行")

        if args.dry:
            print("[BACKFILL] --dry 模式，未写入")
            return

        if updates:
            conn.executemany(
                "UPDATE feishu_essays SET published_at = ? WHERE date = ? AND essay_id = ?",
                updates,
            )
            conn.commit()
        print(f"[BACKFILL] [OK] 已回填 {len(updates)} 行")

        # 覆盖率报告
        covered = conn.execute(
            "SELECT COUNT(*) FROM feishu_essays WHERE published_at IS NOT NULL AND published_at != ''"
        ).fetchone()[0]
        print(f"[BACKFILL] 覆盖率: {covered}/{total} ({covered / total * 100:.1f}%)")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
