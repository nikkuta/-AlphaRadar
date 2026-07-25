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
import time
import json
import random
import sqlite3
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [str(_PROJECT_ROOT), _SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from core.db import get_connection, DB_PATH
from config.settings import SUPABASE_URL, SUPABASE_KEY

# ── 可同步的表 ─────────────────────────────────────────────────────────────────
# 覆盖式（先删后插）：业务核心表，确保 SQLite ↔ Supabase 精确一致
OVERWRITE_TABLES = ["signals", "market_breadth", "index_summary",
                    "market_macro_daily", "top_100_history", "ai_radar_reports",
                    "xueqiu_summaries", "xueqiu_posts", "signal_pool_summaries",
                    "agent_memory", "essay_daily_digest"]
# Upsert 式（保留原行为）：大表（65万+行），删后重插太慢，会导致查询窗口期数据缺失
UPSERT_TABLES = ["daily_indicators", "rs_daily"]
TABLES = OVERWRITE_TABLES + UPSERT_TABLES

# 批量写入大小（Supabase 单次请求上限约 1000 行）
BATCH_SIZE = 500

# 主线雷达价格一致性校验阈值（%）
AI_RADAR_PRICE_TOLERANCE = 0.1

# 重试配置（用于 PGRST002 等 schema cache / 瞬断错误）
MAX_RETRIES = 5
BASE_RETRY_DELAY = 1.0  # 秒
MAX_RETRY_DELAY = 30.0  # 秒
BATCH_INTERVAL = 0.3    # 批次间休息秒数（0.3s 为 Free Plan 安全间隔）

# 大表空间控制：只同步最近 N 个交易日（前端 K 线查询 LIMIT 250，约 1 年）
RECENT_TRADING_DAYS = 250


# ═══════════════════════════════════════════════════════════════════════════════
#  Supabase 客户端
# ═══════════════════════════════════════════════════════════════════════════════

def get_supabase_client():
    """初始化 Supabase 客户端。"""
    if not SUPABASE_URL or not SUPABASE_KEY:
        print("[ERROR] Supabase 未配置")
        print("  请在 config/.env 中设置：")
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


def _is_retryable_error(e: Exception) -> bool:
    """判断异常是否值得重试（schema cache / 连接 / 服务端过载）。"""
    msg = str(e).lower()
    retry_codes = [
        "pgrst002",      # Could not query the database for the schema cache
        "timeout",
        "connection",
        "server disconnected",
        "502", "503", "504",
    ]
    return any(code in msg for code in retry_codes)


def call_with_retry(callable_fn, label: str = ""):
    """带指数退避 + 抖动的重试包装器。"""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return callable_fn()
        except Exception as e:
            if not _is_retryable_error(e):
                raise
            if attempt == MAX_RETRIES:
                raise
            delay = min(BASE_RETRY_DELAY * (2 ** (attempt - 1)), MAX_RETRY_DELAY)
            delay = delay * (0.8 + random.random() * 0.4)  # jitter 0.8~1.2x
            if label:
                print(f"    [RETRY {attempt}/{MAX_RETRIES}] {label} 失败，{delay:.1f}s 后重试: {e}")
            else:
                print(f"    [RETRY {attempt}/{MAX_RETRIES}] {delay:.1f}s 后重试: {e}")
            time.sleep(delay)


# ═══════════════════════════════════════════════════════════════════════════════
#  数据读取与同步
# ═══════════════════════════════════════════════════════════════════════════════

def read_table(table_name: str, date: str = None) -> pd.DataFrame:
    """从 SQLite 读取指定表数据。"""
    # 雪球系表使用 2026-06-26 格式，与其他表的 20260626 格式不同
    _XUEQIU_TABLES = {"xueqiu_summaries", "xueqiu_posts"}
    _query_date = date
    if date and table_name in _XUEQIU_TABLES and len(date) == 8:
        _query_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}"

    conn = get_connection()
    try:
        query = f"SELECT * FROM {table_name}"
        params = []
        if _query_date:
            query += " WHERE date = ?"
            params.append(_query_date)
        query += " ORDER BY date DESC"
        df = pd.read_sql(query, conn, params=params)
    finally:
        conn.close()
    return df


def filter_recent_trading_days(df: pd.DataFrame, n_days: int) -> pd.DataFrame:
    """只保留 df 中最近 N 个交易日的数据（按全局唯一 date 排序）。

    用于 daily_indicators / rs_daily 等大表，避免 Supabase Free Plan 空间爆掉。
    """
    if df.empty or "date" not in df.columns:
        return df
    unique_dates = df["date"].dropna().unique()
    if len(unique_dates) <= n_days:
        return df
    recent_dates = sorted(unique_dates, reverse=True)[:n_days]
    return df[df["date"].isin(recent_dates)].copy()


def delete_by_dates(client, table_name: str, dates: set):
    """先删除 Supabase 中指定日期的所有行，为全量覆盖做准备。"""
    if not dates:
        return
    for d in sorted(dates):
        try:
            call_with_retry(
                lambda: client.table(table_name).delete().eq("date", d).execute(),
                label=f"清理 {table_name} date={d}"
            )
        except Exception as e:
            print(f"  [WARN] 清理 {table_name} date={d} 最终失败: {e}")


def sync_table(client, table_name: str, df: pd.DataFrame, mode: str = "upsert") -> dict:
    """同步一张表到 Supabase。

    mode: "overwrite" — 先删后插（用于核心业务表，确保镜像一致）
          "upsert"    — 基于主键 upsert（用于大表，避免查询窗口期数据缺失）
    """
    if df.empty:
        return {"success": 0, "failed": 0}

    # 移除本地独有、Supabase 不存在的旧列（schema 演化兼容）
    _LEGACY_DROP = {
        "signals": ["rs_rating"],
    }
    for col in _LEGACY_DROP.get(table_name, []):
        if col in df.columns:
            df = df.drop(columns=[col])

    # ── 修复 pandas 整数列被 None 提升为 float64 的问题 ──
    # SQLite 中整数列含 None 时，pandas read_sql 会将其整体提升为 float64，
    # 导致 1550 → 1550.0，发送到 Supabase INTEGER 列时报 22P02 错误。
    # 解决方案：识别所有"全是整数或 None"的 float64 列，转为 pandas Int64 (nullable)。
    for col in df.select_dtypes(include=["float64"]).columns:
        non_null = df[col].dropna()
        if len(non_null) > 0 and (non_null % 1 == 0).all():
            df[col] = df[col].astype("Int64")

    # 转换 NaN 为 None（Supabase SDK 要求）
    # 先转 object dtype，防止 float 列中 None 被重新转为 NaN
    df = df.astype(object).where(pd.notna(df), None)

    # 布尔字段转换
    if "is_hidden" in df.columns:
        df["is_hidden"] = df["is_hidden"].apply(lambda x: bool(x) if x is not None else False)

    # 整数布尔字段转换
    for col in ["is_doji", "is_yang_doji", "is_big_yang", "is_limit_up", "volatility_contraction", "is_higher_lows"]:
        if col in df.columns:
            df[col] = df[col].apply(lambda x: int(x) if x is not None else 0)

    # JSON 字符串字段解析（SQLite 存字符串 → Supabase JSONB 需要 Python list/dict）
    if table_name == "xueqiu_summaries":
        for col in ["key_points", "mentions_stocks", "mentions_sectors", "action_signals"]:
            if col in df.columns:
                df[col] = df[col].apply(
                    lambda x: json.loads(x) if isinstance(x, str) and x.strip() else []
                )

    records = df.to_dict(orient="records")
    total = len(records)

    # ── Overwrite 模式：先清理对应日期旧数据 ──
    if mode == "overwrite" and "date" in df.columns:
        target_dates = set(df["date"].dropna().unique())
        delete_by_dates(client, table_name, target_dates)

    success = 0
    failed = 0
    use_upsert = (mode == "upsert")

    # 分批写入
    for i in range(0, total, BATCH_SIZE):
        batch = records[i:i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE

        def _upsert_batch():
            return client.table(table_name).upsert(batch, on_conflict=None).execute()

        def _insert_batch():
            return client.table(table_name).insert(batch).execute()

        try:
            if use_upsert:
                call_with_retry(_upsert_batch, label=f"{table_name} upsert [{batch_num}/{total_batches}]")
            else:
                call_with_retry(_insert_batch, label=f"{table_name} insert [{batch_num}/{total_batches}]")
            success += len(batch)
            print(f"  [{batch_num}/{total_batches}] {len(batch)} 行 OK")
        except Exception as e:
            failed += len(batch)
            print(f"  [{batch_num}/{total_batches}] {len(batch)} 行 FAIL: {e}")
            # 单行重试（定位问题行）
            if len(batch) > 1:
                for j, row in enumerate(batch):
                    def _upsert_row():
                        return client.table(table_name).upsert(row).execute()

                    def _insert_row():
                        return client.table(table_name).insert(row).execute()

                    try:
                        if use_upsert:
                            call_with_retry(_upsert_row, label=f"{table_name} 行 {i+j+1}")
                        else:
                            call_with_retry(_insert_row, label=f"{table_name} 行 {i+j+1}")
                        success += 1
                        failed -= 1
                    except Exception as row_e:
                        print(f"    行 {i+j+1} 最终失败: {row_e}")

        # 限流保护：减慢节奏，降低 Supabase schema cache 压力
        if i + BATCH_SIZE < total:
            time.sleep(BATCH_INTERVAL)

    return {"success": success, "failed": failed}




def validate_ai_radar_reports(conn: sqlite3.Connection, date: str = None) -> bool:
    """校验 ai_radar_reports.theme_clusters 中股票价格与 top_100_history 是否一致。

    这是防止 theme_radar.py 读取错配快照后，把错误日期股价同步到云端的前置闸门。
    不一致时返回 False 并打印具体股票和修复命令。
    """
    dates = []
    if date:
        dates = [date]
    else:
        rows = conn.execute(
            "SELECT DISTINCT date FROM ai_radar_reports ORDER BY date"
        ).fetchall()
        dates = [r[0] for r in rows]

    all_ok = True
    for d in dates:
        row = conn.execute(
            "SELECT theme_clusters FROM ai_radar_reports WHERE date = ?", (d,)
        ).fetchone()
        if not row or not row[0]:
            continue

        try:
            report = json.loads(row[0])
        except Exception as e:
            print(f"[VALIDATE] {d} theme_clusters JSON 解析失败: {e}")
            all_ok = False
            continue

        clusters = report.get("clusters", [])
        if not clusters:
            continue

        # 读取当天 top_100_history，建立价格映射（带后缀 + 不带后缀）
        top_rows = conn.execute(
            "SELECT ts_code, pct_chg FROM top_100_history WHERE date = ?", (d,)
        ).fetchall()
        price_map = {}
        for ts_code, pct_chg in top_rows:
            price_map[ts_code] = pct_chg
            # 同时存一份去掉后缀的 key，方便匹配
            if "." in ts_code:
                price_map[ts_code.split(".")[0]] = pct_chg

        mismatches = []
        for c in clusters:
            for s in c.get("stocks", []):
                code = s.get("code", "")
                name = s.get("name", "?")
                cluster_pct = s.get("pct_chg")
                if not code or cluster_pct is None:
                    continue
                expected = price_map.get(code)
                if expected is None:
                    # 该股票不在当天 TOP100（理论上 enrich_clusters 已剔除，但 JSON 可能残留）
                    continue
                if abs(float(cluster_pct) - float(expected)) > AI_RADAR_PRICE_TOLERANCE:
                    mismatches.append({
                        "name": name,
                        "code": code,
                        "cluster_pct": cluster_pct,
                        "top100_pct": expected,
                    })

        if mismatches:
            all_ok = False
            print(f"[VALIDATE-FAILED] {d} ai_radar_reports 与 top_100_history 价格不一致:")
            for m in mismatches[:10]:
                print(f"  {m['name']}({m['code']}): cluster={m['cluster_pct']:+.2f}%, "
                      f"top100={m['top100_pct']:+.2f}%")
            if len(mismatches) > 10:
                print(f"  ... 还有 {len(mismatches) - 10} 只")
            print(f"  修复命令:")
            print(f"    python scripts/scan_market.py {d}")
            print(f"    python src/radar/theme_radar.py {d}")
            print(f"    python scripts/sync_to_supabase.py {d} --table ai_radar_reports")

    if all_ok:
        print(f"[VALIDATE-OK] ai_radar_reports 价格一致性校验通过")
    return all_ok


def sync_all(date: str = None, table_filter: str = None):
    """同步全部或指定表到 Supabase。

    日期质量闸门说明:
    - 股票业务表 (signals/market_breadth/...) 仍受周末/数据量保护,
      防止非交易日假数据污染前端。
    - 雪球大V表 (xueqiu_summaries/xueqiu_posts) 是独立信息源,
      周末/假期也会正常同步, 不受交易日限制。
    - ai_radar_reports 额外增加价格一致性校验闸门,
      防止 theme_radar 错配快照后污染云端。
    """
    # 检查数据库
    if not DB_PATH.exists():
        print(f"[ERROR] SQLite 数据库不存在: {DB_PATH}")
        print("  请先运行 python scan_market.py 生成数据。")
        return

    STOCK_TABLES = {
        "signals", "market_breadth", "index_summary", "market_macro_daily",
        "top_100_history", "ai_radar_reports",
        "daily_indicators", "rs_daily",
    }
    XUEQIU_TABLES = {"xueqiu_summaries", "xueqiu_posts"}

    # ── 日期质量闸门：仅作用于股票业务表 ──
    is_weekend = False
    low_quality = False
    if date:
        dt = datetime.strptime(date, "%Y%m%d")
        is_weekend = dt.weekday() >= 5

        # 交易日数据量校验: daily_indicators 记录数过少则疑似假数据
        if DB_PATH.exists():
            conn = sqlite3.connect(str(DB_PATH))
            try:
                row = conn.execute(
                    "SELECT COUNT(*) FROM daily_indicators WHERE date = ?",
                    (date,)
                ).fetchone()
                cnt = row[0] if row else 0
            except Exception:
                cnt = -1
            finally:
                conn.close()
            if 0 < cnt < 500:
                low_quality = True
                print(f"[GATE-WARN] {date} daily_indicators 仅 {cnt} 条"
                      f" (阈值 500)，股票业务表将跳过同步")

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

        # 周末/低质量数据只跳过股票业务表, 雪球表继续同步
        if is_weekend and table_name in STOCK_TABLES:
            print(f"[SKIP] {table_name} — 周末不同步股票业务表\n")
            continue
        if low_quality and table_name in STOCK_TABLES:
            print(f"[SKIP] {table_name} — 数据量不足不同步股票业务表\n")
            continue

        print(f"[SYNC] {table_name}...")

        # star_posts 已废弃（知识星球 → 飞书迁移），跳过
        if table_name == "star_posts":
            print(f"  已废弃，跳过\n")
            continue

        df = read_table(table_name, date)

        # 大表全量同步时，只保留最近 N 个交易日，控制 Supabase 空间
        if table_name in UPSERT_TABLES and date is None:
            df = filter_recent_trading_days(df, RECENT_TRADING_DAYS)

        if df.empty:
            print(f"  无数据可同步\n")
            continue

        # ── ai_radar_reports 价格一致性校验闸门 ──
        if table_name == "ai_radar_reports":
            vconn = get_connection()
            try:
                if not validate_ai_radar_reports(vconn, date):
                    print(f"[SKIP] {table_name} — 价格一致性校验失败，跳过同步以防污染云端\n")
                    continue
            finally:
                vconn.close()

        print(f"  读取 {len(df)} 行")
        mode = "overwrite" if table_name in OVERWRITE_TABLES else "upsert"
        print(f"  模式: {mode}")
        result = sync_table(client, table_name, df, mode=mode)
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
