"""
AlphaRadar V1 — 全自动管线 (Pipeline)
============================================
纯盘后 Tushare 模式, 每日 17:00 定时执行。

流程:
  Step 1/5: scan_market.py           (全市场 Tushare 扫描 + 策略筛选)
  Step 2/5: feishu_adapter.py        (飞书私域小作文拉取)
  Step 2b/5: xueqiu_adapter.py       (雪球大V动态抓取 — V2.1 新增)
  Step 2c/5: xueqiu_summarizer.py    (雪球大V AI 摘要 — V2.1 新增)
  Step 3/5: market_radar.py          (大盘趋势 — V3.0 新接入)
  Step 4/5: theme_radar.py           (主线雷达 TOP100+AI聚类 — V3.0 新接入)
  Step 4b/5: sentiment_only.py       (V3.13 轻量情绪匹配 + 小作文摘要)
  Step 4c/5: concept_only.py         (V3.13 AI 概念聚类)
  Step 4d/5: signal_pool_summary.py  (V3.13 信号池 AI 总结)
  Step 5/5: sync_to_supabase.py      (Supabase 数据同步)
  Step 5b/5: sync_to_supabase.py --table signals  (signals 全量同步兜底)
  Step 5b-essay/5: essay_summarizer.py     (小作文分析 Agent — 降噪器)
  Step 5c/5: daily_briefing_agent.py       (Daily Briefing Agent)
  Step 5d/5: sync_to_supabase.py --table essay_daily_digest/agent_memory  (补同步 Agent 产出表)
用法:
    python pipeline.py                          # 盘后全面板
    python pipeline.py --skip-feishu            # 跳过私域情绪拉取
    python pipeline.py --skip-xueqiu            # 跳过雪球大V抓取与摘要
    python pipeline.py --skip-radar             # 跳过趋势判定
    python pipeline.py --skip-theme             # 跳过主线雷达
    python pipeline.py --skip-signal-summary    # 跳过信号池 AI 总结
    python pipeline.py --skip-sync              # 跳过 Supabase 同步
    python pipeline.py --skip-backfill          # 跳过 pending 历史回填
    python pipeline.py --backfill-days 5        # 只回填最近 5 个交易日的 pending
    python pipeline.py --start-chat             # 本地启动对话代理（ECS 已接管，通常无需此步）
    python pipeline.py --scan-limit 100         # 调试: 只扫前100只
"""

import sys
import os
import io
import json
import signal
import time
import subprocess
import platform
import atexit
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import psutil
import pandas as pd

# Windows GBK 控制台兼容：强制 stdout/stderr 使用 UTF-8，无法编码字符用替换符
# 避免子进程输出中的异常字节导致 print 时崩溃
if sys.platform == "win32":
    # line_buffering=True 保证重定向到文件/管道时也能实时逐行刷新，避免后台日志 0 字节
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)

# ── 项目根目录 ─────────────────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ── 管线进程锁 ─────────────────────────────────────────────────────────────────
# 防止多个 pipeline 实例并发运行导致通知重复、Supabase 主键冲突、缓存污染
PIPELINE_LOCK_FILE = PROJECT_ROOT / "cache" / ".pipeline.lock"
PIPELINE_LOCK_MAX_AGE_SECONDS = 4 * 3600  # 4 小时，超过视为僵尸锁


def _read_lock() -> tuple[int, float] | None:
    """读取锁文件，返回 (pid, timestamp)，不存在或格式错误返回 None。"""
    if not PIPELINE_LOCK_FILE.exists():
        return None
    try:
        content = PIPELINE_LOCK_FILE.read_text(encoding="utf-8").strip()
        pid_str, ts_str = content.split(",")
        return int(pid_str), float(ts_str)
    except Exception:
        return None


def _write_lock() -> None:
    """写入当前进程 PID 和时间戳。"""
    PIPELINE_LOCK_FILE.write_text(f"{os.getpid()},{time.time()}", encoding="utf-8")


def _clear_lock() -> None:
    """清除锁文件（幂等）。"""
    try:
        if PIPELINE_LOCK_FILE.exists():
            PIPELINE_LOCK_FILE.unlink()
    except OSError:
        pass


def acquire_pipeline_lock() -> bool:
    """尝试获取管线锁。若已有实例在运行，返回 False。"""
    lock = _read_lock()
    if lock is not None:
        pid, ts = lock
        age = time.time() - ts
        if age < PIPELINE_LOCK_MAX_AGE_SECONDS and psutil.pid_exists(pid):
            print(f"[PIPELINE] [LOCK] 已有管线实例在运行 (PID={pid}), 本次启动被拒绝")
            return False
        print(f"[PIPELINE] [LOCK] 发现僵尸锁 (PID={pid}, age={age:.0f}s), 清理后继续")
        _clear_lock()
    _write_lock()
    print(f"[PIPELINE] [LOCK] 已获取管线锁 (PID={os.getpid()})")
    return True


def release_pipeline_lock() -> None:
    """释放管线锁。"""
    lock = _read_lock()
    if lock is None:
        return
    pid, _ = lock
    if pid == os.getpid():
        _clear_lock()
        print("[PIPELINE] [LOCK] 已释放管线锁")


# ── 管线启动审计日志 ───────────────────────────────────────────────────────────
# 用于排查 pipeline 被谁/什么重复触发
PIPELINE_RUNS_LOG = PROJECT_ROOT / "cache" / "pipeline_runs.log"


def _log_pipeline_start(date: str, lock_acquired: bool, lock_owner_pid: int | None = None) -> None:
    """记录 pipeline 启动审计信息。"""
    try:
        proc = psutil.Process()
        parent = proc.parent()
        parent_pid = parent.pid if parent else None
        parent_name = parent.name() if parent else "N/A"
        parent_cmdline = " ".join(parent.cmdline()) if parent else "N/A"
        current_cmdline = " ".join(sys.argv)
        cwd = os.getcwd()
        timestamp = datetime.now().isoformat()

        log_entry = {
            "timestamp": timestamp,
            "date": date,
            "pid": os.getpid(),
            "ppid": parent_pid,
            "parent_name": parent_name,
            "parent_cmdline": parent_cmdline,
            "current_cmdline": current_cmdline,
            "cwd": cwd,
            "lock_acquired": lock_acquired,
            "lock_owner_pid": lock_owner_pid,
        }

        with open(PIPELINE_RUNS_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(log_entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[PIPELINE] [AUDIT] 记录启动日志失败: {e}")

# ── 引入 settings.py 中的全局配置 ──────────────────────────────────────────────
_CONFIG_DIR = str(PROJECT_ROOT / "config")
_SRC_DIR = str(PROJECT_ROOT / "src")
if _CONFIG_DIR not in sys.path:
    sys.path.insert(0, _CONFIG_DIR)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from settings import TUSHARE_TOKEN, LOCAL_DATA_START_DATE  # noqa: E402
from core.notify import send_pipeline_report, send_pipeline_start  # noqa: E402

# ── Daily Briefing Agent 开关 ────────────────────────────────────────────────
# Slice 1 测试期默认关闭，确认输出质量后改为 True
ENABLE_DAILY_BRIEFING = os.getenv("ENABLE_DAILY_BRIEFING", "false").lower() in ("true", "1", "yes")

# ── Pending 回填策略 ──────────────────────────────────────────────────────────
# 默认只处理最近 N 个交易日的 pending，避免历史僵尸 pending 无限拖累管线速度
MAX_BACKFILL_AGE_DAYS = int(os.getenv("MAX_BACKFILL_AGE_DAYS", "3"))
# 单只 pending 股票最大回填重试次数，超过则归档为永久失败
MAX_BACKFILL_RETRIES = int(os.getenv("MAX_BACKFILL_RETRIES", "5"))
# 股票连续 N 个交易日出现在 pending 中，视为停牌/退市，直接归档
# 默认 999（实际禁用），先观察 5000 积分下的真实 pending 情况，再决定是否收紧
MAX_CONSECUTIVE_PENDING_DAYS = int(os.getenv("MAX_CONSECUTIVE_PENDING_DAYS", "999"))

# ── 缺口回填起点 ─────────────────────────────────────────────────────────────
ANCHOR_DATE = "20260610"  # 数据完整性锚点：只补 0610 之后的数据


def _get_trading_days_from_cache(end_date: str) -> list:
    """从样本股票 CSV 中提取 [ANCHOR_DATE, end_date] 范围内的交易日列表。"""
    sample_csv = PROJECT_ROOT / "cache" / "daily" / "000001.SZ.csv"
    if not sample_csv.exists():
        return []
    import pandas as pd
    df = pd.read_csv(sample_csv, dtype={"trade_date": str})
    dates = sorted(set(df["trade_date"].tolist()))
    return [d for d in dates if ANCHOR_DATE <= d <= end_date]


def _fill_pipeline_gaps(target_date: str, **skip_flags):
    """检测 0610 以来 market_breadth 表的交易日缺口，自动补跑完整管线。

    以 market_breadth 为准判断管线是否已跑完（该表每日必产出，不因无信号而缺失），
    避免无信号日被误判为缺口而反复补跑。
    只补 target_date 之前缺失的日期，target_date 本身由主流程处理。
    历史日期自动跳过飞书拉取（无法回溯拉取历史消息）。
    """
    trading_days = _get_trading_days_from_cache(target_date)
    if not trading_days:
        print("[GAP-FILL] 无样本 CSV 缓存，跳过缺口检测")
        return

    # 去掉 target_date 本身
    past_days = [d for d in trading_days if d < target_date]
    if not past_days:
        print(f"[GAP-FILL] {target_date} 是 0610 后首个交易日，无历史缺口")
        return

    from core.db import get_connection
    conn = get_connection()
    # market_breadth 是管线每日必出产物，比 signals 更能代表“管线已跑完”
    cursor = conn.execute(
        "SELECT DISTINCT date FROM market_breadth WHERE date >= ? AND date < ? ORDER BY date",
        (ANCHOR_DATE, target_date),
    )
    existing = set(row[0] for row in cursor.fetchall())
    conn.close()

    missing = [d for d in past_days if d not in existing]

    if not missing:
        print(f"[GAP-FILL] 0610 以来 {len(past_days)} 个历史交易日数据完整，无缺口")
        return

    print(f"\n[GAP-FILL] ========================================")
    print(f"[GAP-FILL] 检测到 {len(missing)} 个缺失交易日需要补跑:")
    print(f"[GAP-FILL] {missing[0]} ~ {missing[-1]}")
    print(f"[GAP-FILL] (0610 以来共 {len(past_days)} 个历史交易日，已覆盖 {len(existing)} 个)")
    print(f"[GAP-FILL] ========================================")

    for i, gap_date in enumerate(missing, 1):
        print(f"\n[GAP-FILL] ======== 补跑 {gap_date} ({i}/{len(missing)}) ========")
        run_pipeline(
            date=gap_date,
            skip_feishu=True,  # 历史日期无法拉取飞书消息
            skip_chat=True,     # 缺口补跑不启动对话服务
            skip_radar=skip_flags.get("skip_radar", False),
            skip_theme=skip_flags.get("skip_theme", False),
            skip_signal_summary=skip_flags.get("skip_signal_summary", False),
            skip_sync=skip_flags.get("skip_sync", False),
            _is_gap_fill=True,
        )


# ═══════════════════════════════════════════════════════════════════════════════
#  待补数据自动回填 (pending 机制)
# ═══════════════════════════════════════════════════════════════════════════════

def _load_pending_file(pf: Path) -> dict:
    """读取 pending 文件，兼容旧版纯数组格式。"""
    import json
    with open(pf, "r", encoding="utf-8") as f:
        payload = json.load(f)
    if isinstance(payload, list):
        return {"version": 1, "retries": 0, "stocks": payload}
    if isinstance(payload, dict):
        return {
            "version": payload.get("version", 2),
            "retries": payload.get("retries", 0),
            "stocks": payload.get("stocks", []),
        }
    return {"version": 2, "retries": 0, "stocks": []}


def _trading_day_distance(target_date: str, pending_date: str) -> int:
    """计算两个日期之间（含端点）的交易日数量差。

    优先使用 000001.SZ 缓存的交易日历；缓存不可用时退化为日历日差。
    """
    trading_days = _get_trading_days_from_cache(target_date)
    if trading_days and pending_date in trading_days and target_date in trading_days:
        start_idx = trading_days.index(pending_date)
        end_idx = trading_days.index(target_date)
        return max(0, end_idx - start_idx)
    # 退化：日历日差（仅作为兜底）
    from datetime import datetime as _dt
    d1 = _dt.strptime(pending_date, "%Y%m%d")
    d2 = _dt.strptime(target_date, "%Y%m%d")
    return abs((d2 - d1).days)


def _find_consecutive_pending_stocks(pending_files: list, n_days: int) -> set:
    """统计在最近 n_days 个 pending 文件中都出现的股票，视为长期无数据。"""
    if len(pending_files) < n_days:
        return set()

    # 按文件名（日期）升序，取最近 n_days 个
    recent_files = sorted(pending_files, key=lambda p: p.stem)[-n_days:]
    if len(recent_files) < n_days:
        return set()

    stock_occurrences: dict[str, int] = {}
    for pf in recent_files:
        meta = _load_pending_file(pf)
        for ts_code in meta.get("stocks", []):
            stock_occurrences[ts_code] = stock_occurrences.get(ts_code, 0) + 1

    return {ts_code for ts_code, count in stock_occurrences.items() if count >= n_days}


def _remove_stocks_from_pending_files(pending_files: list, stale_set: set) -> dict:
    """从 pending 文件中移除顽固股票，返回每个文件移除的数量。"""
    import json
    removed = {}
    for pf in pending_files:
        meta = _load_pending_file(pf)
        stocks = meta.get("stocks", [])
        new_stocks = [s for s in stocks if s not in stale_set]
        removed_count = len(stocks) - len(new_stocks)
        if removed_count:
            removed[pf.name] = removed_count
            if new_stocks:
                meta["stocks"] = new_stocks
                with open(pf, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False)
            else:
                pf.unlink()
    return removed


def _backfill_pending_indicators(target_date: str, max_age_days: int = None, max_retries: int = None):
    """回填历史交易日缺失的 daily_indicators 和 rs_daily 数据。

    - 只处理距 target_date 不超过 max_age_days 个交易日的 pending 文件
    - 超过 age 限制或重试次数的 pending 移动到 cache/pending/archive/
    - 连续 N 个交易日 pending 的股票视为停牌/退市，直接归档
    - 每个 pending 文件独立开/关连接，并执行 WAL checkpoint
    """
    import json
    from datetime import datetime as _dt
    from pathlib import Path

    max_age_days = max_age_days if max_age_days is not None else MAX_BACKFILL_AGE_DAYS
    max_retries = max_retries if max_retries is not None else MAX_BACKFILL_RETRIES

    pending_dir = PROJECT_ROOT / "cache" / "pending"
    if not pending_dir.exists():
        return

    pending_files = sorted(pending_dir.glob("*.json"))
    archive_dir = pending_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    # ── 预处理：归档连续多日 pending 的顽固股票 ────────────────────────────────
    stale_stocks = _find_consecutive_pending_stocks(pending_files, MAX_CONSECUTIVE_PENDING_DAYS)
    if stale_stocks:
        removed = _remove_stocks_from_pending_files(pending_files, stale_stocks)
        stale_archive = archive_dir / f"stale_pending_{target_date}_{len(stale_stocks)}stocks.json"
        with open(stale_archive, "w", encoding="utf-8") as f:
            json.dump({
                "version": 2,
                "stocks": sorted(stale_stocks),
                "archived_at": _dt.now().isoformat(),
                "reason": f"consecutive_pending_{MAX_CONSECUTIVE_PENDING_DAYS}_days",
                "removed_from_files": removed,
            }, f, ensure_ascii=False, indent=2)
        print(f"\n[PENDING-BACKFILL] 发现 {len(stale_stocks)} 只股票连续 {MAX_CONSECUTIVE_PENDING_DAYS} 个交易日 pending")
        print(f"[PENDING-BACKFILL] 视为停牌/退市，已归档: {stale_archive.name}")
        # 重新读取 pending 文件列表
        pending_files = sorted(pending_dir.glob("*.json"))

    # 只处理早于 target_date 的文件（当日的留给本次扫描处理）
    old_files = [f for f in pending_files if f.stem < target_date]

    if not old_files:
        return

    print(f"\n[PENDING-BACKFILL] ========================================")
    print(f"[PENDING-BACKFILL] 发现 {len(old_files)} 个历史待补文件")
    print(f"[PENDING-BACKFILL] 策略: 只处理最近 {max_age_days} 个交易日内的 pending, "
          f"单票最大重试 {max_retries} 次")

    from core.data_fetcher import get_daily_data, get_index_data
    from engine.indicators import calculate_original_rs
    from core.db import get_connection, upsert_daily_indicators, upsert_rs_daily, wal_checkpoint

    for pf in old_files:
        pending_date = pf.stem
        meta = _load_pending_file(pf)
        stocks = meta["stocks"]
        retries = meta.get("retries", 0)

        age_days = _trading_day_distance(target_date, pending_date)
        if age_days > max_age_days:
            archive_name = f"{pending_date}_age_{age_days}d_v{meta.get('version', 2)}.json"
            archive_path = archive_dir / archive_name
            pf.rename(archive_path)
            print(f"\n[PENDING-BACKFILL] {pending_date}: 超期 {age_days} 个交易日, "
                  f"已归档到 {archive_path.name}")
            continue

        if not stocks:
            pf.unlink()
            print(f"\n[PENDING-BACKFILL] {pending_date}: 空列表, 已删除")
            continue

        print(f"\n[PENDING-BACKFILL] {pending_date}: {len(stocks)} 只待补 (已重试 {retries} 次)")

        conn = get_connection()
        try:
            daily_rows = []
            rs_rows = []
            still_pending = []

            # 拉取上证指数用于 RS 计算
            sh_idx = get_index_data("000001.SH", LOCAL_DATA_START_DATE, pending_date)

            for ts_code in stocks:
                df = get_daily_data(ts_code, LOCAL_DATA_START_DATE, pending_date)
                if df.empty or df.iloc[-1]["trade_date"] != pending_date:
                    still_pending.append(ts_code)
                    continue

                # 二次校验：OHLC 全等检测（与 scan_market.py Layer 2 对齐）
                if len(df) >= 2:
                    curr = df.iloc[-1]
                    prev = df.iloc[-2]
                    if (abs(float(curr["open"]) - float(prev["open"])) < 0.001
                            and abs(float(curr["high"]) - float(prev["high"])) < 0.001
                            and abs(float(curr["low"]) - float(prev["low"])) < 0.001
                            and abs(float(curr["close"]) - float(prev["close"])) < 0.001):
                        print(f"  [STALE-DETECT] {ts_code}: {pending_date}"
                              f" OHLC 与前一交易日全等，保留 pending")
                        still_pending.append(ts_code)
                        continue

                # 只取 pending_date 及之前数据
                df = df[df["trade_date"] <= pending_date]
                if len(df) < 5:
                    still_pending.append(ts_code)
                    continue

                last = df.iloc[-1]
                close_s = df["close"]
                vol_s = df["vol"]

                daily_rows.append({
                    "date": pending_date,
                    "ts_code": ts_code,
                    "open": round(float(last.get("open", 0)), 2),
                    "high": round(float(last.get("high", 0)), 2),
                    "low": round(float(last.get("low", 0)), 2),
                    "close": round(float(last.get("close", 0)), 2),
                    "vol": round(float(last.get("vol", 0)), 2),
                    "vol_ma5": round(float(vol_s.rolling(5, min_periods=5).mean().iloc[-1]), 2)
                        if len(close_s) >= 5 else None,
                    "ma5": round(float(close_s.rolling(5, min_periods=5).mean().iloc[-1]), 2)
                        if len(close_s) >= 5 else None,
                    "ma10": round(float(close_s.rolling(10, min_periods=10).mean().iloc[-1]), 2)
                        if len(close_s) >= 10 else None,
                    "ma20": round(float(close_s.rolling(20, min_periods=20).mean().iloc[-1]), 2)
                        if len(close_s) >= 20 else None,
                })

                # RS 回填
                if not sh_idx.empty and len(df) >= 21:
                    rs_result = calculate_original_rs(df, sh_idx)
                    if not rs_result.empty:
                        latest = rs_result[rs_result["date"] == pending_date]
                        if not latest.empty and pd.notna(latest["rs"].iloc[0]):
                            rs_rows.append({
                                "date": pending_date,
                                "ts_code": ts_code,
                                "rs": round(float(latest["rs"].iloc[0]), 2),
                            })

            # 写入 SQLite
            if daily_rows:
                upsert_daily_indicators(conn, daily_rows)
                print(f"  daily_indicators: 回填 {len(daily_rows)} 行")
            if rs_rows:
                upsert_rs_daily(conn, rs_rows)
                print(f"  rs_daily: 回填 {len(rs_rows)} 行")

            conn.commit()
            wal_checkpoint(conn)

            # 更新或删除 pending 文件
            if still_pending:
                retries += 1
                if retries >= max_retries:
                    archive_name = f"{pending_date}_retries_{retries}.json"
                    archive_path = archive_dir / archive_name
                    with open(archive_path, "w", encoding="utf-8") as f:
                        json.dump({
                            "version": 2,
                            "retries": retries,
                            "stocks": still_pending,
                            "archived_at": _dt.now().isoformat(),
                            "reason": "max_retries_exceeded",
                        }, f, ensure_ascii=False)
                    pf.unlink()
                    print(f"  [ARCHIVE] 重试 {retries} 次仍未补齐, 已归档 {archive_path.name}")
                else:
                    with open(pf, "w", encoding="utf-8") as f:
                        json.dump({
                            "version": 2,
                            "retries": retries,
                            "stocks": still_pending,
                        }, f, ensure_ascii=False)
                    print(f"  [WARN] 仍有 {len(still_pending)} 只未补齐, 已更新 {pf.name} (retries={retries})")
            else:
                pf.unlink()
                print(f"  [OK] {pending_date} 全部补齐, 已删除 {pf.name}")

        finally:
            conn.close()

    print(f"[PENDING-BACKFILL] ========================================\n")


# ═══════════════════════════════════════════════════════════════════════════════
#  Tushare 数据就绪检查（盘后 17:00-17:30 窗口）
# ═══════════════════════════════════════════════════════════════════════════════

def _wait_for_tushare_data(
    date_str: str,
    max_retries: int = 3,
    retry_delay_sec: int = 300,
) -> bool:
    """等待 Tushare 日线数据更新到目标日期。

    通过查询 000001.SZ（平安银行）在 target_date 是否有日线数据来判断。
    若数据未就绪，每隔 retry_delay_sec 秒重试一次，最多 max_retries 次。

    返回:
        True  — 数据已就绪
        False — 重试耗尽仍无数据（可能是非交易日或 Tushare 延迟）
    """
    import tushare as ts

    ts.set_token(TUSHARE_TOKEN)
    pro = ts.pro_api()

    for attempt in range(1, max_retries + 1):
        try:
            df = pro.daily(ts_code="000001.SZ", trade_date=date_str)
            if df is not None and len(df) > 0:
                print(f"[PIPELINE] [OK] Tushare 日线数据已更新至 {date_str}（第 {attempt} 次检查）")
                return True
        except Exception as e:
            print(f"[PIPELINE] [WARN] Tushare 查询异常 (attempt {attempt}/{max_retries}): {e}")

        if attempt < max_retries:
            wait_min = retry_delay_sec // 60
            print(
                f"[PIPELINE] [WAIT] {date_str} 日线数据尚未就绪，"
                f"{wait_min} 分钟后重试 (attempt {attempt}/{max_retries})..."
            )
            time.sleep(retry_delay_sec)
        else:
            print(
                f"[PIPELINE] [FAIL] 已等待 {(max_retries * retry_delay_sec) // 60} 分钟，"
                f"{date_str} 数据仍未就绪。可能是非交易日或 Tushare 延迟。"
            )

    return False


# ═══════════════════════════════════════════════════════════════════════════════
#  管线步骤执行器
# ═══════════════════════════════════════════════════════════════════════════════

def _run_step(step_name: str, cmd: list, timeout: int = 3600) -> dict:
    """执行单个管线步骤。

    参数:
        step_name: 步骤名称（日志用）
        cmd: 命令列表，如 ["python", "scan_market.py"]
        timeout: 超时秒数

    返回:
        {"success": bool, "duration": float, "message": str}
    """
    print(f"\n{'='*60}")
    print(f"[PIPELINE] {step_name}")
    print(f"[CMD] {' '.join(cmd)}")
    print(f"{'='*60}")

    start_time = time.time()

    # 统一子进程环境：避免 Windows GBK 控制台因 emoji 抛 UnicodeEncodeError
    step_env = os.environ.copy()
    step_env.setdefault("PYTHONIOENCODING", "utf-8")

    try:
        result = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            timeout=timeout,
            capture_output=False,  # 让输出直接打印到终端
            env=step_env,
        )

        duration = time.time() - start_time
        success = result.returncode == 0

        if success:
            print(f"\n[OK] {step_name} 完成 ({duration:.1f}s)")
            return {"success": True, "duration": duration, "message": "OK"}
        else:
            print(f"\n[FAIL] {step_name} 退出码: {result.returncode} ({duration:.1f}s)")
            return {"success": False, "duration": duration, "message": f"Exit code: {result.returncode}"}

    except subprocess.TimeoutExpired:
        duration = time.time() - start_time
        print(f"\n[TIMEOUT] {step_name} 超时 ({timeout}s)")
        return {"success": False, "duration": duration, "message": f"Timeout ({timeout}s)"}

    except Exception as e:
        duration = time.time() - start_time
        print(f"\n[ERROR] {step_name} 异常: {e}")
        return {"success": False, "duration": duration, "message": str(e)}


def _run_step_capture(step_name: str, cmd: list, timeout: int = 3600) -> dict:
    """执行单个管线步骤并捕获输出，用于并行步骤避免日志交错。

    与 _run_step 的区别：本函数会等子进程结束后统一打印输出，
    适合多个短步骤并发执行的场景。
    """
    start_time = time.time()
    step_env = os.environ.copy()
    step_env.setdefault("PYTHONIOENCODING", "utf-8")

    try:
        result = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=step_env,
        )
        duration = time.time() - start_time
        success = result.returncode == 0

        output_lines = [
            f"\n{'='*60}",
            f"[PIPELINE] {step_name}",
            f"[CMD] {' '.join(cmd)}",
            f"{'='*60}",
        ]
        if result.stdout:
            output_lines.append(result.stdout.rstrip())
        if success:
            output_lines.append(f"\n[OK] {step_name} 完成 ({duration:.1f}s)")
        else:
            output_lines.append(f"\n[FAIL] {step_name} 退出码: {result.returncode} ({duration:.1f}s)")
            if result.stderr:
                output_lines.append(result.stderr.rstrip())
        print("\n".join(output_lines))
        return {"success": success, "duration": duration, "message": "OK" if success else f"Exit code: {result.returncode}"}

    except subprocess.TimeoutExpired:
        duration = time.time() - start_time
        print(f"\n[TIMEOUT] {step_name} 超时 ({timeout}s)")
        return {"success": False, "duration": duration, "message": f"Timeout ({timeout}s)"}

    except Exception as e:
        duration = time.time() - start_time
        print(f"\n[ERROR] {step_name} 异常: {e}")
        return {"success": False, "duration": duration, "message": str(e)}


# ═══════════════════════════════════════════════════════════════════════════════
#  主管线
# ═══════════════════════════════════════════════════════════════════════════════

def _kill_port_8000():
    """跨平台释放 8000 端口（停止旧对话代理）。

    - Windows: netstat 找 PID → taskkill
    - Linux:   fuser -k
    """
    try:
        if platform.system() == "Windows":
            # netstat -ano | findstr :8000 → 提取 LISTENING 行的 PID
            result = subprocess.run(
                ["cmd", "/c", 'netstat -ano | findstr :8000 | findstr LISTENING'],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5
            )
            for line in result.stdout.strip().split("\n"):
                parts = line.strip().split()
                if len(parts) >= 5 and parts[1].endswith(":8000"):
                    pid = parts[-1]
                    subprocess.run(
                        ["taskkill", "/PID", pid, "/F"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5
                    )
                    print(f"[CHAT] taskkill 已释放端口 8000 (PID={pid})")
                    time.sleep(1)
                    break
        else:
            result = subprocess.run(
                ["fuser", "-k", "8000/tcp"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5
            )
            if "8000" in (result.stdout + result.stderr):
                print("[CHAT] fuser 已释放端口 8000")
                time.sleep(1)
    except Exception:
        pass


def _start_chat_service() -> dict:
    """后台启动/重启对话代理服务 (app.py FastAPI)。

    - 先尝试停止旧进程（PID 文件 + 端口检查）
    - 后台启动新进程，stdout/stderr 写入 cache/chat_agent.log
    - 等待 2 秒后健康检查确认启动成功

    返回:
        {"success": bool, "duration": float, "message": str}
    """
    pid_file = PROJECT_ROOT / "cache" / "chat_agent.pid"
    log_file = PROJECT_ROOT / "cache" / "chat_agent.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)

    start_time = time.time()

    # ── 1. 停止旧进程 ──
    # 1a. 先尝试 PID 文件
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text().strip())
            try:
                os.kill(old_pid, signal.SIGTERM)
                print(f"[CHAT] 已停止旧服务 PID={old_pid}")
                time.sleep(0.5)
            except (ProcessLookupError, PermissionError):
                pass  # 进程已不存在
        except (ValueError, FileNotFoundError):
            pass
        pid_file.unlink(missing_ok=True)

    # 1b. 端口检查兜底（跨平台）
    _kill_port_8000()

    # ── 2. 后台启动新进程 ──
    try:
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(f"\n{'='*40}\n")
            lf.write(f"启动时间: {datetime.now().isoformat()}\n")
            lf.write(f"平台: {platform.system()}\n")
            lf.write(f"{'='*40}\n")

        # Windows 不支持 start_new_session, 使用 CREATE_NEW_PROCESS_GROUP
        popen_kwargs = dict(
            cwd=str(PROJECT_ROOT),
            stdout=open(log_file, "a", encoding="utf-8"),
            stderr=subprocess.STDOUT,
        )
        if platform.system() == "Windows":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(
            [sys.executable, "-u", str(PROJECT_ROOT / "app.py")],
            **popen_kwargs,
        )

        # 写入新 PID
        pid_file.write_text(str(proc.pid))

        # ── 3. 健康检查 ──
        time.sleep(2)
        try:
            import urllib.request
            req = urllib.request.Request("http://localhost:8000/api/health")
            resp = urllib.request.urlopen(req, timeout=3)
            if resp.status == 200:
                duration = time.time() - start_time
                return {"success": True, "duration": duration, "message": f"OK (PID={proc.pid})"}
        except Exception:
            pass

        duration = time.time() - start_time
        return {"success": True, "duration": duration, "message": f"Started (PID={proc.pid}, 健康检查超时)"}

    except Exception as e:
        duration = time.time() - start_time
        return {"success": False, "duration": duration, "message": str(e)}


def run_pipeline(
    date: str = None,
    skip_feishu: bool = False,
    skip_xueqiu: bool = False,
    skip_radar: bool = False,
    skip_theme: bool = False,
    skip_signal_summary: bool = False,
    skip_sync: bool = False,
    scan_limit: int = 0,
    since_hours: int = None,
    skip_chat: bool = True,
    skip_preflight: bool = False,
    skip_backfill: bool = False,
    backfill_days: int = None,
    _is_gap_fill: bool = False,  # 内部标记：缺口补跑时不递归检测缺口
):
    """执行完整的盘后全自动管线: gap-fill → scan → feishu/xueqiu → radar → theme → sentiment → concept → sync → chat。"""
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    # 主流程获取进程锁；缺口补跑作为子调用，不重复获取/释放锁
    if not _is_gap_fill:
        if not acquire_pipeline_lock():
            lock = _read_lock()
            owner_pid = lock[0] if lock else None
            _log_pipeline_start(date, lock_acquired=False, lock_owner_pid=owner_pid)
            return False
        _log_pipeline_start(date, lock_acquired=True)
        atexit.register(release_pipeline_lock)

    # ── 缺口检测与自动回填（仅主流程触发，缺口补跑时跳过以免递归）──
    if not _is_gap_fill:
        _fill_pipeline_gaps(
            date,
            skip_radar=skip_radar,
            skip_theme=skip_theme,
            skip_signal_summary=skip_signal_summary,
            skip_sync=skip_sync,
        )

    # 无显式日期且未指定 since_hours → 默认 24h 时间窗
    if since_hours is None and not _is_gap_fill:
        since_hours = 24
    elif _is_gap_fill:
        since_hours = 0  # 缺口补跑不等待 Tushare 数据就绪

    # ── 待补数据回填：补齐历史交易日缺失的 daily_indicators / rs_daily ──
    if not _is_gap_fill and not skip_backfill:
        _backfill_pending_indicators(date, max_age_days=backfill_days)
    elif skip_backfill:
        print(f"\n[SKIP] Pending 回填 (--skip-backfill)")

    total_start = time.time()
    results = {}

    print(f"\n{'#'*60}")
    print(f"#  AlphaRadar V1 — 盘后全自动管线")
    print(f"#  日期: {date}")
    print(f"#  选项: skip_feishu={skip_feishu} skip_xueqiu={skip_xueqiu} skip_radar={skip_radar} "
          f"skip_theme={skip_theme} skip_signal_summary={skip_signal_summary} skip_sync={skip_sync} "
          f"skip_backfill={skip_backfill} backfill_days={backfill_days}")
    if scan_limit > 0:
        print(f"#  调试: scan_limit={scan_limit}")
    print(f"{'#'*60}")

    # 发送管线启动通知（可选，不影响管线结果）
    try:
        start_options = {
            "skip_feishu": skip_feishu,
            "skip_xueqiu": skip_xueqiu,
            "skip_radar": skip_radar,
            "skip_theme": skip_theme,
            "skip_signal_summary": skip_signal_summary,
            "skip_sync": skip_sync,
        }
        send_pipeline_start(date, start_options)
    except Exception as e:
        print(f"[NOTIFY] 发送启动通知时出错: {e}")

    # ── 数据就绪预检：确保 Tushare 今天日线已更新 ────────────────────────────
    print(f"\n[PIPELINE] [WAIT] 等待 Tushare 日线数据就绪 ({date})...")
    if not _wait_for_tushare_data(date):
        print(f"[PIPELINE] [WARN] Tushare 数据尚未更新，仍将继续执行（可能使用前一日数据）")
        # 不致命，继续跑——数据可能是非交易日延迟

    # Phase 4: 前置校验
    if not skip_preflight:
        print(f"\n[PIPELINE] [PREFLIGHT] 运行管线前置校验...")
        preflight_cmd = [sys.executable, "-u", "scripts/preflight.py", date]
        preflight_result = subprocess.run(preflight_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        print(preflight_result.stdout)
        if preflight_result.returncode != 0:
            print("[PIPELINE] [PREFLIGHT] [FAIL] 前置校验失败，管线终止")
            if preflight_result.stderr:
                print(preflight_result.stderr)
            return False
        print("[PIPELINE] [PREFLIGHT] [OK] 前置校验通过，继续执行\n")

    # ── WAL checkpoint: 确保前序 backfill/gap-fill 连接已完全释放 ──
    # 避免 scan 子进程在 Windows 下因 WAL 未刷盘而写库被锁 (database is locked)
    try:
        import sqlite3 as _sqlite3
        _wal_conn = _sqlite3.connect(str(PROJECT_ROOT / "cache" / "alpha_radar.db"))
        _wal_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        _wal_conn.close()
        print("[PIPELINE] [WAL] checkpoint 完成，DB 已刷新")
    except Exception as _e:
        print(f"[PIPELINE] [WAL] checkpoint 跳过: {_e}")

    # ── Step 1: 全市场扫描 ────────────────────────────────
    scan_cmd = [sys.executable, "-u", "scripts/scan_market.py", date]
    if scan_limit > 0:
        scan_cmd.append(f"--scan-limit={scan_limit}")
    results["scan"] = _run_step("Step 1/5: 全市场扫描 (Tushare)", scan_cmd)

    scan_ok = results["scan"]["success"]

    # ── scan 完整性二次校验 ──────────────────────────────────────────────────
    # scan 子进程可能因超时/异常退出并留下部分数据，必须确认 scanned_count 达到预期
    MIN_SCAN_RATIO = float(os.getenv("MIN_SCAN_RATIO", "0.90"))
    if scan_ok:
        scan_status_file = PROJECT_ROOT / "cache" / f"scan_status_{date}.json"
        if not scan_status_file.exists():
            print(f"[PIPELINE] [CRITICAL] 未找到 scan 完成标记: {scan_status_file}")
            scan_ok = False
        else:
            try:
                with open(scan_status_file, "r", encoding="utf-8") as f:
                    scan_status = json.load(f)
                total = scan_status.get("total", 0)
                scanned = scan_status.get("scanned_count", 0)
                ratio = scanned / total if total > 0 else 0
                if ratio < MIN_SCAN_RATIO:
                    print(f"[PIPELINE] [CRITICAL] scan 不完整: {scanned}/{total} ({ratio:.1%}) < {MIN_SCAN_RATIO:.0%}")
                    scan_ok = False
                else:
                    print(f"[PIPELINE] scan 完整性校验通过: {scanned}/{total} ({ratio:.1%})")
            except Exception as e:
                print(f"[PIPELINE] [CRITICAL] 读取 scan 状态文件失败: {e}")
                scan_ok = False

    if not scan_ok:
        print("[PIPELINE] [CRITICAL] 全市场扫描失败或未完成！")
        print("[PIPELINE] 下游步骤（market_radar / theme_radar / sentiment_only / concept_only / signal_pool_summary）")
        print("[PIPELINE] 依赖 scan 产出的 snapshot_today.csv + signals + market_breadth，")
        print("[PIPELINE] scan 失败时继续执行会使用陈旧数据，导致前端展示错误数据。")
        print("[PIPELINE] 阻断所有依赖 scan 的下游步骤。")
        print()

    # ── Step 2 + 2b: 飞书私域爬虫 与 雪球大V动态抓取 并行执行 ────────────────
    # 两者均不依赖 scan 产出，仅依赖日期，可以并发以节省总耗时
    parallel_tasks = {}
    if skip_feishu:
        print(f"\n[SKIP] Step 2/7: 飞书私域小作文拉取 (--skip-feishu)")
        results["feishu"] = {"success": True, "duration": 0, "message": "Skipped"}
    else:
        feishu_script = str(PROJECT_ROOT / "src" / "crawlers" / "feishu_adapter.py")
        feishu_cmd = [sys.executable, "-u", feishu_script, date]
        parallel_tasks["feishu"] = ("Step 2/5: 飞书私域小作文拉取", feishu_cmd, 120)

    if skip_xueqiu:
        print(f"\n[SKIP] Step 2b/5: 雪球大V动态抓取 (--skip-xueqiu)")
        results["xueqiu"] = {"success": True, "duration": 0, "message": "Skipped"}
    else:
        xueqiu_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}"  # YYYYMMDD → YYYY-MM-DD
        xueqiu_script = str(PROJECT_ROOT / "src" / "crawlers" / "xueqiu_adapter.py")
        xueqiu_cmd = [sys.executable, "-u", xueqiu_script, xueqiu_date]
        parallel_tasks["xueqiu"] = ("Step 2b/5: 雪球大V动态抓取", xueqiu_cmd, 300)

    if parallel_tasks:
        print(f"\n[PIPELINE] 并行执行: {', '.join(parallel_tasks.keys())}")
        with ThreadPoolExecutor(max_workers=len(parallel_tasks)) as executor:
            futures = {
                key: executor.submit(_run_step_capture, name, cmd, timeout)
                for key, (name, cmd, timeout) in parallel_tasks.items()
            }
            for key, future in futures.items():
                results[key] = future.result()

    # ── Step 2c: 雪球大V AI 摘要（依赖 Step 2b，不依赖 scan）──────────────────
    if skip_xueqiu or not results.get("xueqiu", {}).get("success"):
        print(f"\n[SKIP] Step 2c/5: 雪球大V AI 摘要（抓取未执行或失败）")
        results["xueqiu_summary"] = {"success": True, "duration": 0, "message": "Skipped"}
    else:
        xueqiu_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}"  # YYYYMMDD → YYYY-MM-DD
        summary_script = str(PROJECT_ROOT / "src" / "ai" / "xueqiu_summarizer.py")
        summary_cmd = [sys.executable, "-u", summary_script, xueqiu_date]
        results["xueqiu_summary"] = _run_step("Step 2c/5: 雪球大V AI 摘要", summary_cmd, timeout=300)

    # ── scan 失败阻断检查：以下步骤依赖 scan 产出 ───────────────────────────
    if not scan_ok:
        _ABORT_MSG = "Aborted: scan failed"
        for blocked_step in ["radar", "theme", "sentiment", "concept", "signal_summary"]:
            results[blocked_step] = {
                "success": False, "duration": 0, "message": _ABORT_MSG
            }
        print(f"\n[BLOCKED] Step 3/5: 大盘趋势 — scan 失败，阻断")
        print(f"[BLOCKED] Step 4/5: 主线雷达 — scan 失败，阻断")
        print(f"[BLOCKED] Step 4b/5: 轻量情绪匹配 — scan 失败，阻断")
        print(f"[BLOCKED] Step 4c/5: AI 概念聚类 — scan 失败，阻断")
        print(f"[BLOCKED] Step 4d/5: 信号池 AI 总结 — scan 失败，阻断")
        # sync 不阻断：雪球摘要等独立数据源仍需要同步到云端
        print(f"[WARN] Step 5/5: Supabase 同步 — scan 失败但继续执行，独立数据源（雪球）仍可同步")
    else:
        # ── Step 3: 大盘趋势 ──────────────────────────────────────────────────
        if skip_radar:
            print(f"\n[SKIP] Step 3/5: 大盘趋势 (--skip-radar)")
            results["radar"] = {"success": True, "duration": 0, "message": "Skipped"}
        else:
            radar_cmd = [sys.executable, "-u", "src/radar/market_radar.py", date]
            results["radar"] = _run_step("Step 3/5: 大盘趋势", radar_cmd, timeout=300)

        # ── Step 4: 主线雷达 ────────────────────────────────────────────────────
        if skip_theme:
            print(f"\n[SKIP] Step 4/5: 主线雷达 (--skip-theme)")
            results["theme"] = {"success": True, "duration": 0, "message": "Skipped"}
        else:
            theme_cmd = [sys.executable, "-u", "src/radar/theme_radar.py", date]
            results["theme"] = _run_step("Step 4/5: 主线雷达 TOP100+AI聚类", theme_cmd, timeout=600)

        # ── Step 4b: V3.13 轻量情绪匹配 ─────────────────────────────────────────
        sentiment_cmd = [sys.executable, "-u", "scripts/sentiment_only.py", date]
        results["sentiment"] = _run_step("Step 4b/5: 轻量情绪匹配", sentiment_cmd, timeout=600)

        # ── Step 4c: V3.13 AI 概念聚类 ──────────────────────────────────────────
        concept_cmd = [sys.executable, "-u", "scripts/concept_only.py", date]
        results["concept"] = _run_step("Step 4c/5: AI 概念聚类", concept_cmd, timeout=600)

        # ── Step 4d: V3.13 信号池 AI 总结 ────────────────────────────────────────
        if skip_signal_summary:
            print(f"\n[SKIP] Step 4d/5: 信号池 AI 总结 (--skip-signal-summary)")
            results["signal_summary"] = {"success": True, "duration": 0, "message": "Skipped"}
        else:
            signal_summary_cmd = [sys.executable, "-u", "scripts/signal_pool_summary.py", date]
            results["signal_summary"] = _run_step("Step 4d/5: 信号池 AI 总结", signal_summary_cmd, timeout=300)

    # ── Step 5: Supabase 同步 ──────────────────────────────────────────────
    # 注意：sync 放在 scan 阻断检查之后，确保雪球等独立数据源在 scan 失败时仍可同步
    if skip_sync:
        print(f"\n[SKIP] Step 5/5: Supabase 同步 (--skip-sync)")
        results["sync"] = {"success": True, "duration": 0, "message": "Skipped"}
    else:
        sync_cmd = [sys.executable, "-u", "scripts/sync_to_supabase.py", date]
        results["sync"] = _run_step("Step 5/5: Supabase 数据同步", sync_cmd, timeout=600)
        # sentiment_only / concept_only 会更新历史信号日的 scoring_json 等字段，必须全量同步 signals 表兜底
        if results["sync"]["success"]:
            signals_sync_cmd = [sys.executable, "-u", "scripts/sync_to_supabase.py", "--table", "signals"]
            results["sync_signals"] = _run_step("Step 5b/5: Supabase signals 全量同步", signals_sync_cmd, timeout=300)

    # ── Step 5b-essay: 小作文分析 Agent（降噪器）───────────────────────────────
    if not ENABLE_DAILY_BRIEFING:
        print(f"\n[SKIP] Step 5b-essay/5: 小作文分析 Agent (ENABLE_DAILY_BRIEFING=false)")
        results["essay_digest"] = {"success": True, "duration": 0, "message": "Skipped (disabled)"}
    else:
        essay_script = str(PROJECT_ROOT / "src" / "ai" / "essay_summarizer.py")
        essay_cmd = [sys.executable, "-u", essay_script, date]
        results["essay_digest"] = _run_step("Step 5b-essay/5: 小作文分析 Agent", essay_cmd, timeout=600)
        if not results["essay_digest"]["success"]:
            # 降噪器失败不阻塞 pipeline，主 Agent 会以"摘要未生成"降级运行
            print("[WARN] 小作文分析 Agent 失败，主 Agent 将缺少小作文摘要输入")

    # ── Step 5c: Daily Briefing Agent ────────────────────────────────────────
    if not ENABLE_DAILY_BRIEFING:
        print(f"\n[SKIP] Step 5c/5: Daily Briefing Agent (ENABLE_DAILY_BRIEFING=false)")
        results["agent"] = {"success": True, "duration": 0, "message": "Skipped (disabled)"}
    else:
        agent_script = str(PROJECT_ROOT / "src" / "ai" / "daily_briefing_agent.py")
        agent_cmd = [sys.executable, "-u", agent_script, date]
        results["agent"] = _run_step("Step 5c/5: Daily Briefing Agent", agent_cmd, timeout=600)
        if not results["agent"]["success"]:
            # Agent 失败不阻塞 pipeline，但发送通知
            from core.notify import send_feishu_message
            webhook = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
            if webhook:
                send_feishu_message(
                    webhook,
                    f"[WARN] Daily Briefing Agent failed - {date}\n"
                    f"Message: {results['agent']['message']}"
                )

    # ── Step 5d: 补同步 essay_daily_digest / agent_memory ─────────────────────
    # 这两张表由 Step 5b-essay / 5c 在 Step 5 全量同步之后才写入 SQLite，
    # 必须在此定向补同步，否则前端"盘后分析"tab 当日为空
    if skip_sync or not ENABLE_DAILY_BRIEFING:
        print(f"\n[SKIP] Step 5d/5: 补同步 essay_daily_digest / agent_memory")
        results["sync_agent_tables"] = {"success": True, "duration": 0, "message": "Skipped"}
    elif results["essay_digest"]["success"] or results["agent"]["success"]:
        _sync_fail = []
        for tbl in ("essay_daily_digest", "agent_memory"):
            tbl_cmd = [sys.executable, "-u", "scripts/sync_to_supabase.py", date, "--table", tbl]
            r = _run_step(f"Step 5d/5: 补同步 {tbl}", tbl_cmd, timeout=120)
            if not r["success"]:
                _sync_fail.append(tbl)
        if _sync_fail:
            results["sync_agent_tables"] = {
                "success": False, "duration": 0,
                "message": f"补同步失败: {', '.join(_sync_fail)}",
            }
        else:
            results["sync_agent_tables"] = {"success": True, "duration": 0, "message": "OK"}
    else:
        print(f"\n[SKIP] Step 5d/5: essay/agent 均未成功，无需补同步")
        results["sync_agent_tables"] = {"success": True, "duration": 0, "message": "Skipped"}

    # ── Step 6: 对话代理服务（默认跳过，ECS 已接管；--start-chat 启用本地服务）──
    if skip_chat:
        print(f"\n[SKIP] Step 6/5: 对话代理服务 (ECS 已接管，跳过本地启动)")
        results["chat"] = {"success": True, "duration": 0, "message": "Skipped (ECS running)"}
    else:
        results["chat"] = _start_chat_service()
        status = "OK" if results["chat"]["success"] else "WARN"
        print(f"\n[CHAT] 对话代理服务: {results['chat']['message']}")

    # ── 汇总报告 ──────────────────────────────────────────────────────────
    total_duration = time.time() - total_start

    print(f"\n{'#'*60}")
    print(f"#  AlphaRadar V1 — 管线执行报告")
    print(f"{'#'*60}")
    print(f"  日期: {date}")
    print(f"  总耗时: {total_duration:.1f}s ({total_duration/60:.1f}分钟)")
    print(f"")

    all_ok = True
    for step_name, result in results.items():
        status = "OK" if result["success"] else "FAIL"
        if not result["success"]:
            all_ok = False
        duration_str = f"{result['duration']:.1f}s" if result['duration'] > 0 else "-"
        print(f"  [{status:>4}] {step_name:<12} {duration_str:>8}  {result['message']}")

    print(f"")
    if all_ok:
        print(f"  [DONE] 全部步骤成功完成")
    else:
        failed = [k for k, v in results.items() if not v["success"]]
        blocked = [k for k, v in results.items() if v["message"] == "Aborted: scan failed"]
        real_failed = [k for k in failed if k not in blocked]
        if blocked:
            print(f"  [BLOCKED] 因 scan 失败而阻断: {', '.join(blocked)}")
        if real_failed:
            print(f"  [FAIL] 执行失败: {', '.join(real_failed)}")
        if not blocked:
            print(f"  失败步骤不影响其他步骤的数据，可单独重试。")
        else:
            print(f"  [FIX] 请先修复 scan 失败原因后重新运行管线。")

    print(f"{'#'*60}\n")

    # 发送飞书通知（可选，不影响管线结果）
    try:
        send_pipeline_report(date, total_duration, results)
    except Exception as e:
        print(f"[NOTIFY] 发送通知时出错: {e}")

    # 主流程主动释放锁；atexit 兜底处理异常退出
    if not _is_gap_fill:
        release_pipeline_lock()

    return all_ok


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    date = None
    skip_feishu = "--skip-feishu" in args
    skip_xueqiu = "--skip-xueqiu" in args
    skip_radar = "--skip-radar" in args
    skip_theme = "--skip-theme" in args
    skip_signal_summary = "--skip-signal-summary" in args
    skip_sync = "--skip-sync" in args
    skip_chat = "--start-chat" not in args  # 默认跳过，ECS 已接管；显式 --start-chat 才启动本地服务
    # 兼容旧参数 --skip-chat（效果同默认）
    if "--skip-chat" in args:
        skip_chat = True
    skip_preflight = "--skip-preflight" in args
    skip_backfill = "--skip-backfill" in args
    backfill_days = None
    scan_limit = 0
    since_hours = None

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--scan-limit" and i + 1 < len(args):
            i += 1
            scan_limit = int(args[i])
        elif arg in ("--since", "--since-hours") and i + 1 < len(args):
            i += 1
            try:
                since_hours = int(args[i])
            except ValueError:
                print(f"[ERROR] --since 需要整数参数，收到: {args[i]}")
                sys.exit(1)
        elif arg == "--backfill-days" and i + 1 < len(args):
            i += 1
            try:
                backfill_days = int(args[i])
            except ValueError:
                print(f"[ERROR] --backfill-days 需要整数参数，收到: {args[i]}")
                sys.exit(1)
        elif arg in ("--help", "-h"):
            print(__doc__)
            sys.exit(0)
        elif len(arg) == 8 and arg.isdigit():
            date = arg
        i += 1

    success = run_pipeline(
        date=date,
        skip_feishu=skip_feishu,
        skip_xueqiu=skip_xueqiu,
        skip_radar=skip_radar,
        skip_theme=skip_theme,
        skip_signal_summary=skip_signal_summary,
        skip_sync=skip_sync,
        skip_chat=skip_chat,
        skip_preflight=skip_preflight,
        skip_backfill=skip_backfill,
        backfill_days=backfill_days,
        scan_limit=scan_limit,
        since_hours=since_hours,
    )

    sys.exit(0 if success else 1)
