"""
AlphaRadar V1 — Supabase 数据同步脚本
========================================
将本地 SQLite 数据批量同步到 Supabase 云数据库。
幂等设计：基于 PRIMARY KEY 做 upsert，可重复执行。

用法：
    python sync_to_supabase.py                    # 全量同步所有表
    python sync_to_supabase.py 20260606           # 同步指定日期数据
    python sync_to_supabase.py --table signals    # 只同步 signals 表

前置条件：
    1. pip install supabase
    2. .env 中已配置 SUPABASE_URL 和 SUPABASE_KEY
    3. 已在 Supabase Dashboard 执行 supabase_schema.sql 建表
"""

import sys
import json
import time
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent
_SRC_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from db import get_connection, DB_PATH
from settings import SUPABASE_URL, SUPABASE_KEY, NEWS_CACHE_DIR

# ── 可同步的表 ─────────────────────────────────────────────────────────────────
TABLES = ["signals", "market_breadth", "sector_strength", "index_summary", "star_posts",
          "market_macro_daily", "top_100_history", "ai_radar_reports"]

# 知识星球全量帖子 JSON 路径
STAR_POSTS_FILE = NEWS_CACHE_DIR / "star_posts_all.json"

# 批量写入大小（Supabase 单次请求上限约 1000 行）
BATCH_SIZE = 500


# ═══════════════════════════════════════════════════════════════════════════════
#  Supabase 客户端
# ═══════════════════════════════════════════════════════════════════════════════

def get_supabase_client():
    """初始化 Supabase 客户端。"""
    if not SUPABASE_URL or not SUPABASE_KEY:
        print("[ERROR] Supabase 未配置")
        print("  请在 alpha_radar_backend/config/.env 中设置：")
        print("    SUPABASE_URL=https://your-project.supabase.co")
        print("    SUPABASE_KEY=eyJhbGciOiJIUzI1NiIs...")
        return None

    try:
        from supabase import create_client
        client = create_client(SUPABASE_URL, SUPABASE_KEY)
        print(f"[OK] Supabase 连接成功: {SUPABASE_URL[:40]}...")
        return client
    except ImportError:
        print("[ERROR] 缺少 supabase 库，请安装：")
        print("  pip install supabase")
        return None
    except Exception as e:
        print(f"[ERROR] Supabase 连接失败: {e}")
        return None


# ═══════════════════════════════════════════════════════════════════════════════
#  数据读取与同步
# ═══════════════════════════════════════════════════════════════════════════════

def read_table(table_name: str, date: str = None) -> pd.DataFrame:
    """从 SQLite 读取指定表数据。"""
    conn = get_connection()
    try:
        query = f"SELECT * FROM {table_name}"
        params = []
        if date:
            query += " WHERE date = ?"
            params.append(date)
        query += " ORDER BY date DESC"
        df = pd.read_sql(query, conn, params=params)
    finally:
        conn.close()
    return df


def sync_table(client, table_name: str, df: pd.DataFrame) -> dict:
    """将 DataFrame 批量 upsert 到 Supabase 指定表。

    返回: {"success": int, "failed": int}
    """
    if df.empty:
        return {"success": 0, "failed": 0}

    # 转换 NaN 为 None（Supabase SDK 要求）
    df = df.where(pd.notna(df), None)

    # 布尔字段转换
    if "is_hidden" in df.columns:
        df["is_hidden"] = df["is_hidden"].apply(lambda x: bool(x) if x is not None else False)

    # 整数布尔字段转换
    for col in ["is_doji", "is_yang_doji", "is_big_yang", "is_limit_up", "volatility_contraction", "is_higher_lows"]:
        if col in df.columns:
            df[col] = df[col].apply(lambda x: int(x) if x is not None else 0)

    records = df.to_dict(orient="records")
    total = len(records)
    success = 0
    failed = 0

    # 分批写入
    for i in range(0, total, BATCH_SIZE):
        batch = records[i:i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE

        try:
            # Supabase upsert: 基于主键冲突时更新
            client.table(table_name).upsert(batch, on_conflict=None).execute()
            success += len(batch)
            print(f"  [{batch_num}/{total_batches}] {len(batch)} 行 OK")
        except Exception as e:
            failed += len(batch)
            print(f"  [{batch_num}/{total_batches}] {len(batch)} 行 FAIL: {e}")
            # 单行重试（定位问题行）
            if len(batch) > 1:
                for j, row in enumerate(batch):
                    try:
                        client.table(table_name).upsert(row).execute()
                        success += 1
                        failed -= 1
                    except Exception as row_e:
                        print(f"    行 {i+j+1} 失败: {row_e}")

        # 限流保护
        if i + BATCH_SIZE < total:
            time.sleep(0.3)

    return {"success": success, "failed": failed}


def sync_star_posts(client) -> dict:
    """同步知识星球帖子到 Supabase，按 content_hash (MD5) 去重。

    从本地 star_posts_all.json 读取全量帖子，
    利用 Supabase upsert + content_hash 主键冲突自动跳过重复行。

    返回: {"success": int, "failed": int}
    """
    if not STAR_POSTS_FILE.exists():
        print("  无星球帖子文件，跳过")
        return {"success": 0, "failed": 0}

    try:
        with open(STAR_POSTS_FILE, "r", encoding="utf-8") as f:
            posts = json.load(f)
    except Exception as e:
        print(f"  [WARN] 星球帖子文件读取失败: {e}")
        return {"success": 0, "failed": 0}

    if not posts:
        print("  星球帖子文件为空，跳过")
        return {"success": 0, "failed": 0}

    # 提取 Supabase 需要的字段
    records = []
    for p in posts:
        records.append({
            "content_hash": p.get("content_hash", ""),
            "content": p.get("content", ""),
            "datetime": p.get("datetime", ""),
        })

    total = len(records)
    success = 0
    failed = 0

    for i in range(0, total, BATCH_SIZE):
        batch = records[i:i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE

        try:
            client.table("star_posts").upsert(
                batch,
                on_conflict="content_hash"
            ).execute()
            success += len(batch)
            print(f"  [{batch_num}/{total_batches}] {len(batch)} 行 OK")
        except Exception as e:
            print(f"  [{batch_num}/{total_batches}] 批量失败: {e}，逐行重试...")
            for row in batch:
                try:
                    client.table("star_posts").upsert(
                        row,
                        on_conflict="content_hash"
                    ).execute()
                    success += 1
                except Exception as row_e:
                    failed += 1
                    print(f"    帖子 {row.get('content_hash','?')[:8]}... 失败: {row_e}")

        if i + BATCH_SIZE < total:
            time.sleep(0.3)

    return {"success": success, "failed": failed}


def sync_all(date: str = None, table_filter: str = None):
    """同步全部或指定表到 Supabase。"""
    # 检查数据库
    if not DB_PATH.exists():
        print(f"[ERROR] SQLite 数据库不存在: {DB_PATH}")
        print("  请先运行 python scan_market.py 生成数据。")
        return

    # 连接 Supabase
    client = get_supabase_client()
    if client is None:
        return

    # 确定同步范围
    tables = [table_filter] if table_filter else TABLES
    target = date or "全量"

    print(f"\n{'='*60}")
    print(f"AlphaRadar V1 — Supabase 数据同步")
    print(f"  目标日期: {target}")
    print(f"  同步表:   {tables}")
    print(f"{'='*60}\n")

    total_success = 0
    total_failed = 0

    for table_name in tables:
        if table_name not in TABLES:
            print(f"[WARN] 未知表: {table_name}，跳过")
            continue

        print(f"[SYNC] {table_name}...")

        # star_posts 从 JSON 文件读取，不走 SQLite
        if table_name == "star_posts":
            result = sync_star_posts(client)
            total_success += result["success"]
            total_failed += result["failed"]
            print(f"  完成: 成功 {result['success']} | 失败 {result['failed']}\n")
            continue

        df = read_table(table_name, date)

        if df.empty:
            print(f"  无数据可同步\n")
            continue

        print(f"  读取 {len(df)} 行")
        result = sync_table(client, table_name, df)
        total_success += result["success"]
        total_failed += result["failed"]
        print(f"  完成: 成功 {result['success']} | 失败 {result['failed']}\n")

    print(f"{'='*60}")
    print(f"[DONE] 同步完成 | 总计成功: {total_success} | 总计失败: {total_failed}")
    print(f"{'='*60}")


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    date = None
    table_filter = None

    i = 0
    while i < len(args):
        if args[i] == "--table" and i + 1 < len(args):
            table_filter = args[i + 1]
            i += 2
        elif args[i] in ("--help", "-h"):
            print(__doc__)
            sys.exit(0)
        elif len(args[i]) == 8 and args[i].isdigit():
            date = args[i]
            i += 1
        else:
            print(f"未知参数: {args[i]}")
            i += 1

    sync_all(date=date, table_filter=table_filter)
