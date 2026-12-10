"""
AlphaRadar V1 — 全市场扫描主引擎
===================================
项目根目录运行入口。

功能：
  1. 全市场扫描 + 策略筛选（MomentumCoarseFilter）
  2. 计算全量技术指标，写入 SQLite signals 表
  3. 计算市场温度计，写入 market_breadth 表
  4. 保存 TOP100 成交额快照 (供 theme_radar 读取)

数据源: 纯 Tushare 盘后收盘数据
定时: 每日 17:00 由 pipeline.py 自动调度

用法：
    python scan_market.py                # 扫描到今天
    python scan_market.py 20240409       # 回溯模式
"""

import sys
import time
import json
import pandas as pd
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter

# ── 将项目根目录和 src/ 加入模块搜索路径 ───────────────────────────────────────
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
_SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from config.settings import LOCAL_DATA_START_DATE  # noqa: E402
from core.data_fetcher import (  # noqa: E402
    get_stock_basic,
    get_daily_data,
    get_daily_data_fast,
    fetch_daily_batch_snapshot,
    fetch_all_indices,
    get_index_data,
    save_adj_meta,
    atomic_write_csv,
    atomic_write_json,
)
from engine.strategies import MomentumCoarseFilter  # noqa: E402
from engine.strategy_ma10_pit import MA10GoldenPitFilter, MIN_MARKET_CAP as MA10_MIN_MARKET_CAP  # noqa: E402
from engine.indicators import compute_indicators, compute_market_breadth, calculate_original_rs  # noqa: E402
from engine.feature_extractor import extract_vcp_features  # noqa: E402
from core.db import init_db, get_connection, upsert_market_breadth, upsert_signals, upsert_index_summary, upsert_daily_indicators, upsert_rs_daily  # noqa: E402
from core.data_fetcher import INDEX_LIST as _INDEX_NAMES  # noqa: E402

# ── 扫描参数 ────────────────────────────────────────────────────────────────────
SCAN_LIMIT = 0           # 0 = 全量扫描，>0 则只扫前 N 只（调试用）
OFFSET = 0               # 配合 SCAN_LIMIT 使用，跳过前 OFFSET 只
START_DATE = LOCAL_DATA_START_DATE  # 拉取 K 线起始日期

# 快照文件路径 (供 theme_radar 读取)
SNAPSHOT_FILE = Path(__file__).resolve().parent.parent / "cache" / "snapshot_today.csv"


def get_snapshot_file_for_date(date: str) -> Path:
    """返回指定交易日的快照文件路径。

    scan_market.py 会同时写入 snapshot_today.csv 与 snapshot_YYYYMMDD.csv。
    theme_radar.py 优先按日期读取，避免手动补历史时snapshot_today.csv被覆盖导致日期错配。
    """
    return Path(__file__).resolve().parent.parent / "cache" / f"snapshot_{date}.csv"

# pending 目录 (记录当日无 Tushare 数据的股票, 供次日回填)
PENDING_DIR = Path(__file__).resolve().parent.parent / "cache" / "pending"

# 回溯模式 / --scan-limit：命令行参数解析
_date_arg = None
for _a in sys.argv[1:]:
    if _a.startswith("--scan-limit="):
        SCAN_LIMIT = int(_a.split("=")[1])
    elif _a.startswith("--offset="):
        OFFSET = int(_a.split("=")[1])
    elif not _a.startswith("--") and len(_a) == 8 and _a.isdigit():
        _date_arg = _a

if _date_arg:
    END_DATE = _date_arg
else:
    END_DATE = datetime.now().strftime("%Y%m%d")

# ── 市值过滤 ────────────────────────────────────────────────────────────────
# Tushare daily_basic.total_mv 单位为万元，100亿 = 1,000,000 万元
MIN_MARKET_CAP = 1_000_000  # 万元

# SACRED: 市值门槛 ≥ 100亿（total_mv >= 1,000,000 万元）
# 数据源: Tushare daily_basic.total_mv
# 设计意图: 不满足门槛仅跳过五关筛选，K线/MA/RS/宽度计算照常
# 降级: API 失败返回 (None, None) → 全线放行，不阻断管线

def _fetch_cap_sets(date: str) -> tuple[set | None, set | None]:
    """从 Tushare daily_basic 一次性拉取当日 >=100亿（五关）和 >=300亿（MA10黄金坑）股票集合。"""
    try:
        import tushare as ts
        from config.settings import TUSHARE_TOKEN
        ts.set_token(TUSHARE_TOKEN)
        pro = ts.pro_api()
        df = pro.daily_basic(trade_date=date, fields='ts_code,total_mv')
        if df is None or df.empty:
            print("[CAP-FILTER] daily_basic 返回空数据，跳过市值过滤")
            return None, None
        cap_100 = set(df[df['total_mv'] >= MIN_MARKET_CAP]['ts_code'].tolist())
        cap_300 = set(df[df['total_mv'] >= MA10_MIN_MARKET_CAP]['ts_code'].tolist())
        print(f"[CAP-FILTER] 全市场: {len(df)} 只 | >=100亿: {len(cap_100)} 只 | >=300亿: {len(cap_300)} 只")
        return cap_100, cap_300
    except Exception as e:
        print(f"[CAP-FILTER] daily_basic API 失败: {e}，跳过市值过滤（全线放行）")
        return None, None


from core.ex_div_logic import is_stale_ohlc_row  # noqa: E402


def is_stale_ohlc(curr: dict, prev: dict, tolerance: float = 0.001) -> bool:
    """检测 Tushare 返回的假数据（委托至统一纯函数 is_stale_ohlc_row）。

    SACRED: 这是 Tushare 跨周末假数据拦截的二级防御（一级为 trade_cal 校验）。
    """
    return is_stale_ohlc_row(curr, prev, tolerance=tolerance)


def main():
    # ── 交易日校验（周末 + 节假日）- 确保不写入非交易日假数据 ──
    try:
        from core.data_fetcher import pro
        cal = pro.trade_cal(exchange='SSE', start_date=END_DATE, end_date=END_DATE,
                            fields='cal_date,is_open')
        if cal is not None and not cal.empty and cal['is_open'].iloc[0] != 1:
            print(f"[SKIP] {END_DATE} 非交易日（周末或节假日），不执行扫描。")
            return
    except Exception as e:
        print(f"[WARN] 交易日历查询失败: {e}，继续执行（依赖 OHLC 全等检测兜底）")

    # ── 初始化 SQLite ──────────────────────────────────────────────────────
    init_db()

    print("=" * 60)
    print(f"AlphaRadar V1 — 全市场扫描  [截止日: {END_DATE}]")
    if SCAN_LIMIT > 0:
        print(f"扫描范围：前 {SCAN_LIMIT} 只 | K线区间：{START_DATE} ~ {END_DATE}")
    else:
        print(f"扫描范围：全量 | K线区间：{START_DATE} ~ {END_DATE}")
    print("=" * 60)

    # ── Step 1: 获取股票列表 ─────────────────────────────────────────────────
    df_stocks = get_stock_basic()
    if df_stocks.empty:
        print("[ABORT] 股票列表为空，请检查数据源。")
        return

    # 构建 ts_code -> industry / name 映射
    stock_industry = dict(zip(df_stocks["ts_code"], df_stocks["industry"].fillna("未知")))
    stock_name = dict(zip(df_stocks["ts_code"], df_stocks["name"].fillna("")))

    if SCAN_LIMIT > 0:
        scan_list = df_stocks.iloc[OFFSET:OFFSET + SCAN_LIMIT]
    else:
        scan_list = df_stocks
    total = len(scan_list)
    print(f"[INFO] 本次扫描 {total} 只股票 (offset={OFFSET}, limit={SCAN_LIMIT})\n")

    # ── 提前拉取上证指数（用于通达信 RS 指标计算与交易日历基准） ───────────────
    print("[INDEX] 拉取上证指数 (000001.SH) 用于 RS 计算...")
    sh_index_df = get_index_data("000001.SH", START_DATE, END_DATE)
    prev_trade_date = None
    sh_index_tail = pd.DataFrame()
    if not sh_index_df.empty:
        sh_index_df = sh_index_df.sort_values("trade_date", ascending=True).reset_index(drop=True)
        sh_index_tail = sh_index_df.tail(35).reset_index(drop=True)
        prior_dates = sh_index_df[sh_index_df["trade_date"] < END_DATE]["trade_date"].tolist()
        if prior_dates:
            prev_trade_date = str(prior_dates[-1])
        print(f"  [OK] {len(sh_index_df)} 天 (前一交易日: {prev_trade_date or 'N/A'})\n")
    else:
        print(f"  [WARN] 上证指数数据为空，RS 指标将跳过\n")

    # ── 批量快照拉取：全市场 2~3 次 API 替代 5300 次逐股 pro_bar ─────────────
    batch_ctx = None
    if SCAN_LIMIT <= 0:
        batch_ctx = fetch_daily_batch_snapshot(END_DATE, prev_trade_date)

    # ── 市值过滤：一次性拉取 >=100亿（五关）和 >=300亿（MA10黄金坑）集合 ─────
    large_cap_set, ma10_cap_set = _fetch_cap_sets(END_DATE)

    # ── 统计容器 ──────────────────────────────────────────────────────────────
    vcp_hits = []
    breakout_hits = []
    layer_fail_count = Counter()
    no_data_count = 0
    scanned_count = 0
    cap_filtered = 0         # 市值过滤跳过的小盘股
    pending_stocks = []       # 当日无数据的股票, 记录到 cache/pending/ 供次日回填

    # 收集全量数据用于温度计/板块计算
    all_stock_data = []       # list of (ts_code, df) — 所有有效股票
    stock_df_map = {}         # ts_code -> df（供 MA10 二次筛选复用，避免重复读盘）
    signal_rows = []          # 命中股的完整信号记录
    daily_rows = []           # 全市场每日指标 (合并到第一遍)
    rs_rows = []              # 全市场 RS 相对强度 (合并到第一遍)

    # ── Step 2: 逐只扫描 ───────────────────────────────────────────────────
    for i, (idx, row) in enumerate(scan_list.iterrows(), 1):
        ts_code = row["ts_code"]
        name = row.get("name", "")

        # 进度报告
        if i % 200 == 0 or i == 1:
            pct = round(i / total * 100, 1)
            print(f"--- 进度: {i}/{total} ({pct}%) | VCP: {len(vcp_hits)} | 突破: {len(breakout_hits)} ---")

        # ── 拉取日 K 线（优先走批量增量 + 除权自愈）──
        try:
            df = get_daily_data_fast(ts_code, start_date=START_DATE, end_date=END_DATE, batch_ctx=batch_ctx)
        except Exception as e:
            print(f"[FATAL] {ts_code} {name}: get_daily_data 异常: {e}")
            raise

        if df.empty:
            no_data_count += 1
            continue

        # 校验最新数据日期是否匹配 END_DATE，防止 Tushare 未更新时用旧数据冒充
        if df.iloc[-1]["trade_date"] != END_DATE:
            pending_stocks.append(ts_code)
            no_data_count += 1
            continue

        # SACRED: 二级假数据拦截 — OHLC 全等检测（trade_cal 为一级）
        if len(df) >= 2:
            curr = df.iloc[-1]
            prev = df.iloc[-2]
            if is_stale_ohlc(curr, prev):
                print(f"[STALE-DETECT] {ts_code} {name}: {END_DATE}"
                      f" OHLC={curr['open']:.2f}/{curr['high']:.2f}/{curr['low']:.2f}/{curr['close']:.2f}"
                      f" 与前一交易日完全相同，疑似过期数据 -> 跳过，进入 pending 回填队列")
                pending_stocks.append(ts_code)
                no_data_count += 1
                continue

        # 回溯模式：截取到 END_DATE 为止的数据
        df = df[df["trade_date"] <= END_DATE]
        if df.empty:
            no_data_count += 1
            continue

        scanned_count += 1

        # 保存全量数据（用于温度计/板块计算）
        all_stock_data.append((ts_code, df))
        stock_df_map[ts_code] = df

        # ── 全市场每日指标 + RS（尾切片计算，避免 5300 次全序列 rolling/merge）──
        n_rows = len(df)
        if n_rows >= 5:
            close_s = df["close"]
            vol_s = df["vol"]
            last = df.iloc[-1]

            ma5_v = float(close_s.iloc[-5:].mean())
            ma10_v = float(close_s.iloc[-10:].mean()) if n_rows >= 10 else None
            ma20_v = float(close_s.iloc[-20:].mean()) if n_rows >= 20 else None
            vol_ma5_v = float(vol_s.iloc[-5:].mean())

            daily_rows.append({
                "date": END_DATE,
                "ts_code": ts_code,
                "open": round(float(last.get("open", 0)), 2),
                "high": round(float(last.get("high", 0)), 2),
                "low": round(float(last.get("low", 0)), 2),
                "close": round(float(last.get("close", 0)), 2),
                "vol": round(float(last.get("vol", 0)), 2),
                "vol_ma5": round(vol_ma5_v, 2) if pd.notna(vol_ma5_v) else None,
                "ma5": round(ma5_v, 2) if pd.notna(ma5_v) else None,
                "ma10": round(ma10_v, 2) if (ma10_v is not None and pd.notna(ma10_v)) else None,
                "ma20": round(ma20_v, 2) if (ma20_v is not None and pd.notna(ma20_v)) else None,
            })

            # RS 计算（需 20 天窗口，按个股近 30 行最早日期动态切片指数，避免长停牌复牌股交集不足 20 天漏算）
            if not sh_index_df.empty and n_rows >= 21:
                stock_tail = df.tail(30)
                min_dt = str(stock_tail["trade_date"].iloc[0])
                idx_slice = sh_index_df[sh_index_df["trade_date"] >= min_dt]
                rs_result = calculate_original_rs(stock_tail, idx_slice)
                if not rs_result.empty:
                    latest = rs_result[rs_result["date"] == END_DATE]
                    if not latest.empty and pd.notna(latest["rs"].iloc[0]):
                        rs_rows.append({
                            "date": END_DATE,
                            "ts_code": ts_code,
                            "rs": round(float(latest["rs"].iloc[0]), 2),
                        })

        # SACRED: 市值过滤仅控制是否进入五关筛选，不影响上方 K线/指标/RS 写入
        # 喂入策略引擎（仅 >=100亿 大盘股）
        if large_cap_set is not None and ts_code not in large_cap_set:
            cap_filtered += 1
            continue
        result = MomentumCoarseFilter.scan(df)

        # 解析结果
        is_vcp = result.get("is_vcp", False)
        is_breakout = result.get("is_breakout", False)
        detail = result.get("details", {})
        step_failed = detail.get("step_failed", "Unknown")

        # 淘汰层统计
        if not is_breakout and not is_vcp:
            layer_fail_count[step_failed] += 1
        
        # ── 命中股：计算完整技术指标并准备写入 SQLite ──
        if is_breakout or is_vcp:
            ind = compute_indicators(df, sh_index_df if not sh_index_df.empty else None)
            if ind is not None:
                vcp = extract_vcp_features(df)   # VCP 形态特征
                ind.update(vcp)                  # 合并到信号行
                ind["date"] = END_DATE
                ind["ts_code"] = ts_code
                ind["name"] = name
                ind["industry"] = stock_industry.get(ts_code, "\u672a\u77e5")
                ind["strategy"] = "MomentumCoarseFilter"
                ind["pattern_stage"] = ""
                signal_rows.append(ind)

            # 命中统计
            if is_breakout:
                breakout_hits.append(ts_code)
                print(
                    f"[BREAKOUT] {ts_code} {name} "
                    f"| K\u7ebf: {len(df)}\u5929 | \u91cf\u6bd4: {ind.get('vol_ratio', '?')}"
                )
            elif is_vcp:
                vcp_hits.append(ts_code)
                print(
                    f"[VCP] {ts_code} {name} "
                    f"| K\u7ebf: {len(df)}\u5929"
                )

    # ── MA10 黄金坑二次筛选（盘后候选版）─────────────────────────────────────
    # 设计意图：只筛最近 15 个交易日内被五关 breakout 选中、市值 >=300亿、非 ST 的股票，
    # 找出缩量回踩 MA10 附近的低吸候选，strategy='ma10_golden_pit'。
    ma10_pit_hits = []
    if SCAN_LIMIT <= 0 and large_cap_set is None:
        print("\n[MA10-PIT] [WARN] daily_basic 市值数据不可用，跳过 MA10 黄金坑二次筛选")
    if SCAN_LIMIT <= 0 and large_cap_set is not None:
        print("\n[MA10-PIT] 开始黄金坑二次筛选（最近 15 个交易日 breakout 信号池）...")
        try:
            # 用上证指数精确确定最近 15 个交易日的起始日（退化时按 25 自然日估算）
            if not sh_index_df.empty:
                prior_15 = sh_index_df[sh_index_df["trade_date"] < END_DATE]["trade_date"].tolist()[-15:]
                pit_start_date = str(prior_15[0]) if prior_15 else (
                    datetime.strptime(END_DATE, "%Y%m%d") - timedelta(days=25)
                ).strftime("%Y%m%d")
            else:
                pit_start_date = (datetime.strptime(END_DATE, "%Y%m%d") - timedelta(days=25)).strftime("%Y%m%d")

            conn = get_connection()
            try:
                cursor = conn.execute(
                    """
                    SELECT DISTINCT ts_code FROM signals
                    WHERE strategy = 'MomentumCoarseFilter'
                      AND date >= ?
                      AND date < ?
                    """,
                    (pit_start_date, END_DATE),
                )
                pit_candidates = {row[0] for row in cursor.fetchall()}
            finally:
                conn.close()

            # 排除今天已经出信号的票，避免 (date, ts_code) 主键冲突
            today_signal_codes = {row["ts_code"] for row in signal_rows}
            pit_candidates -= today_signal_codes

            # 强制执行 300亿市值门槛 + 非 ST 过滤
            filtered_candidates = []
            for ts_code in sorted(pit_candidates):
                if ma10_cap_set is not None and ts_code not in ma10_cap_set:
                    continue
                sname = stock_name.get(ts_code, "")
                if "ST" in sname.upper() or "ST" in ts_code.upper():
                    continue
                filtered_candidates.append(ts_code)

            print(
                f"[MA10-PIT] 候选池: {len(pit_candidates)} 只 → "
                f"300亿+非ST过滤后: {len(filtered_candidates)} 只（回望起点 {pit_start_date}）"
            )

            for ts_code in filtered_candidates:
                df = stock_df_map.get(ts_code)
                if df is None:
                    try:
                        df = get_daily_data_fast(ts_code, start_date=START_DATE, end_date=END_DATE, batch_ctx=batch_ctx)
                    except Exception as e:
                        print(f"[MA10-PIT] [WARN] {ts_code} 拉取 K 线失败: {e}")
                        continue

                if df.empty or df.iloc[-1]["trade_date"] != END_DATE:
                    continue
                if len(df) >= 2 and is_stale_ohlc(df.iloc[-1], df.iloc[-2]):
                    continue

                result = MA10GoldenPitFilter.scan(df)
                if not result.get("is_golden_pit"):
                    continue

                ind = compute_indicators(df, sh_index_df if not sh_index_df.empty else None)
                if ind is None:
                    continue
                vcp = extract_vcp_features(df)
                ind.update(vcp)
                ind["date"] = END_DATE
                ind["ts_code"] = ts_code
                ind["name"] = stock_name.get(ts_code, "")
                ind["industry"] = stock_industry.get(ts_code, "未知")
                ind["strategy"] = "ma10_golden_pit"
                ind["pattern_stage"] = ""
                detail = result.get("details", {})
                ind["flagpole_gain"] = detail.get("flagpole_gain", 0)
                ind["ma10_ratio"] = detail.get("ma10_ratio", 0)
                ind["vol_ratio_to_ma5"] = detail.get("vol_ratio_to_ma5", 0)
                signal_rows.append(ind)
                ma10_pit_hits.append(ts_code)
                print(
                    f"[MA10-PIT] {ts_code} {stock_name.get(ts_code, '')} "
                    f"| 旗杆 {detail.get('flagpole_gain', '?')}% "
                    f"| MA10比值 {detail.get('ma10_ratio', '?')} "
                    f"| 缩量至 {detail.get('vol_ratio_to_ma5', '?')}"
                )

            print(f"[MA10-PIT] 完成: 命中 {len(ma10_pit_hits)} 只")
        except Exception as e:
            print(f"[MA10-PIT] [WARN] 二次筛选异常: {e}")

    # ── 保存 TOP100 成交额快照 (供 theme_radar 读取) ────────────────────
    # 分批重建时跳过：避免覆盖正确值，等全量扫描最后统一生成
    snap_df = None
    if SCAN_LIMIT <= 0 and all_stock_data:
        snapshot_rows = []
        stale_count = 0
        for ts_code, df in all_stock_data:
            last = df.iloc[-1]
            last_date = str(last.get("trade_date", ""))
            # 标脏：实际数据日期不是目标日期（Tushare 延迟/缺失）
            is_stale = (last_date != END_DATE)
            if is_stale:
                stale_count += 1
            snapshot_rows.append({
                "ts_code": ts_code,
                "name": stock_name.get(ts_code, ""),
                "open": float(last.get("open", 0)),
                "high": float(last.get("high", 0)),
                "low": float(last.get("low", 0)),
                "close": float(last.get("close", 0)),
                "amount": float(last.get("amount", 0)),
                "vol": float(last.get("vol", 0)),
                "pct_chg": float(last.get("pct_chg", 0)),
                "data_date": last_date,
                "is_stale": is_stale,
            })
        snap_df = pd.DataFrame(snapshot_rows).nlargest(100, "amount")
        # [WARN] snapshot_today.csv 在 DB commit 成功之后才写入（见下方 Step 3 之后）
        # 防止 scan 崩溃时 snapshot 已更新但 DB 未更新，导致下游读到陈旧数据

    # ── Step 3: 写入 SQLite ──────────────────────────────────────────────
    print("\n[DB] 正在写入 SQLite...")
    conn = get_connection()
    try:
        # 3a: 市场温度计（含自动缺口回溯）—— 全量扫描时计算
        if SCAN_LIMIT <= 0:
            print("[DB] 计算市场温度计 + 宽度指标...")

            # ── 自动回溯：检测 market_breadth 缺口的交易日并补算（不含 END_DATE 避免重复计算）──
            cursor = conn.execute("SELECT MAX(date) FROM market_breadth")
            last_breadth_date = cursor.fetchone()[0]
            if last_breadth_date and last_breadth_date < END_DATE:
                # 用上证指数交易日作为样本（指数每日都有数据，比单只股票更稳健）
                if not sh_index_df.empty:
                    sample_dates = sorted(set(sh_index_df["trade_date"].astype(str).tolist()))
                else:
                    # 退守: 多只股票取并集（至少前 20 只），避免单只股票 CSV 缺失导致漏补
                    _union = set()
                    for _ts, _df in all_stock_data[:20]:
                        _union.update(_df["trade_date"].astype(str).tolist())
                    sample_dates = sorted(_union)
                missing_dates = [d for d in sample_dates if last_breadth_date < d < END_DATE]
                if missing_dates:
                    print(f"  [AUTO-FILL] 检测到 {len(missing_dates)} 个缺口: {missing_dates[0]} ~ {missing_dates[-1]}")
                    for fd in missing_dates:
                        bd = compute_market_breadth(all_stock_data, fd)
                        upsert_market_breadth(conn, bd)
                    print(f"  [AUTO-FILL] 已补算 {len(missing_dates)} 天 market_breadth")
                    print(
                        "  [AUTO-FILL] [WARN] 仅补算了 market_breadth，"
                        "上述日期仍缺失 daily_indicators / rs_daily / market_macro_daily / signals；"
                        "请运行 python scripts/pipeline.py 触发全链路 gap-fill 补齐"
                    )

            breadth = compute_market_breadth(all_stock_data, END_DATE)
            upsert_market_breadth(conn, breadth)
            print(f"  width_50={breadth['width_50']}% | count_250y={breadth['count_250y']}")

        # 3b: 全市场每日指标 (daily_indicators + rs_daily) — 已在第一遍循环中计算
        # 除权自愈联动：若当日有股票触发前复权全量重拉，同步重算并回写其历史 daily_indicators，
        # 防止 SQLite 中除权日前后出现新旧复权基准断层（K 线伪暴跌跳空 / 主线回退涨幅失真）。
        ex_div_codes = batch_ctx.get("ex_div_codes", set()) if isinstance(batch_ctx, dict) else set()
        if ex_div_codes:
            ex_div_hist_rows = []
            for ex_code in sorted(ex_div_codes):
                ex_df = stock_df_map.get(ex_code)
                if ex_df is None or len(ex_df) < 5:
                    continue
                ex_df = ex_df.sort_values("trade_date", ascending=True).reset_index(drop=True)
                c_s = ex_df["close"]
                v_s = ex_df["vol"]
                ma5_s = c_s.rolling(5, min_periods=5).mean()
                ma10_s = c_s.rolling(10, min_periods=10).mean()
                ma20_s = c_s.rolling(20, min_periods=20).mean()
                vma5_s = v_s.rolling(5, min_periods=5).mean()
                # 只回写 END_DATE 之前的历史行（END_DATE 当日行已在 daily_rows 中）
                hist_slice = ex_df[ex_df["trade_date"] < END_DATE].tail(260)
                for r_idx, r in hist_slice.iterrows():
                    if pd.isna(ma5_s.iloc[r_idx]):
                        continue
                    ex_div_hist_rows.append({
                        "date": str(r["trade_date"]),
                        "ts_code": ex_code,
                        "open": round(float(r.get("open", 0)), 2),
                        "high": round(float(r.get("high", 0)), 2),
                        "low": round(float(r.get("low", 0)), 2),
                        "close": round(float(r.get("close", 0)), 2),
                        "vol": round(float(r.get("vol", 0)), 2),
                        "vol_ma5": round(float(vma5_s.iloc[r_idx]), 2) if pd.notna(vma5_s.iloc[r_idx]) else None,
                        "ma5": round(float(ma5_s.iloc[r_idx]), 2) if pd.notna(ma5_s.iloc[r_idx]) else None,
                        "ma10": round(float(ma10_s.iloc[r_idx]), 2) if pd.notna(ma10_s.iloc[r_idx]) else None,
                        "ma20": round(float(ma20_s.iloc[r_idx]), 2) if pd.notna(ma20_s.iloc[r_idx]) else None,
                    })
            if ex_div_hist_rows:
                upsert_daily_indicators(conn, ex_div_hist_rows)
                print(
                    f"  [EX-DIV-SYNC] {len(ex_div_codes)} 只除权股已同步回写 "
                    f"{len(ex_div_hist_rows)} 条历史 daily_indicators"
                )

        upsert_daily_indicators(conn, daily_rows)
        upsert_rs_daily(conn, rs_rows)
        print(f"  daily_indicators: {len(daily_rows)} 行")
        print(f"  rs_daily: {len(rs_rows)} 行")

        # 3c: 个股信号
        print(f"[DB] 写入 {len(signal_rows)} 条信号记录...")
        upsert_signals(conn, signal_rows)

        # 3c: 指数摘要 —— 全量扫描时拉取
        if SCAN_LIMIT <= 0:
            print("[DB] 拉取核心指数...")
            index_data = fetch_all_indices(START_DATE, END_DATE)
            index_rows = []
            _KEY_INDICES = {"000985.CSI": "中证全指", "399303.SZ": "国证2000", "931643.CSI": "科创创业50"}
            for ts_code, idf in index_data.items():
                if idf.empty:
                    continue
                idf = idf.sort_values("trade_date", ascending=True).reset_index(drop=True)
                latest_idx_date = str(idf["trade_date"].iloc[-1])
                if latest_idx_date != END_DATE:
                    tag = "[KEY-INDEX] " if ts_code in _KEY_INDICES else ""
                    print(
                        f"  [WARN] {tag}{_INDEX_NAMES.get(ts_code, ts_code)} ({ts_code}) "
                        f"最新数据日期为 {latest_idx_date} != {END_DATE}，跳过写入 index_summary"
                    )
                    continue
                ind = compute_indicators(idf)
                if ind is None:
                    continue
                ind["date"] = END_DATE
                ind["ts_code"] = ts_code
                ind["name"] = _INDEX_NAMES.get(ts_code, ts_code)
                index_rows.append(ind)
                pct = ind.get("pct_chg", 0)
                print(f"  {ind['name']}: {ind.get('close', 0):.2f} ({pct:+.2f}%)")
            if index_rows:
                upsert_index_summary(conn, index_rows)
                print(f"  {len(index_rows)} 条指数摘要已写入")

            # 3e: 打印关键指数摘要
            for row in index_rows:
                if row["ts_code"] in _KEY_INDICES:
                    print(f"  [*] {row['name']}: {row.get('close', 0):.2f} | MA60={row.get('ma60', 'N/A')}")

        conn.commit()
        print("[DB] SQLite 写入完成。")
    finally:
        conn.close()
    save_adj_meta()

    # ── 保存 TOP100 快照文件（仅在 DB commit 成功之后）────────────────────────
    # 设计意图：snapshot_today.csv 是 theme_radar 的数据源。
    # 如果在 DB commit 之前写入，scan 崩溃后 snapshot 已更新但 DB 未更新，
    # 下游 theme_radar 会读到不一致的数据。
    # 放在 DB commit 之后确保 snapshot 和 DB 始终一致。
    if SCAN_LIMIT <= 0 and snap_df is not None:
        atomic_write_csv(snap_df, SNAPSHOT_FILE)
        dated_snapshot_file = get_snapshot_file_for_date(END_DATE)
        atomic_write_csv(snap_df, dated_snapshot_file)
        stale_in_top = snap_df["is_stale"].sum()
        print(f"[SNAP] TOP100 快照已保存: {SNAPSHOT_FILE} ({snap_df['amount'].iloc[-1]:.0f} 千元门槛)")
        print(f"[SNAP] 日期化快照已保存: {dated_snapshot_file}")
        if stale_in_top > 0:
            print(f"[SNAP] [WARN] 其中 {stale_in_top} 只数据延迟（非今日），已标脏")
            for _, r in snap_df[snap_df["is_stale"]].iterrows():
                print(f"       {r['ts_code']} {r['name']}: 数据日期={r['data_date']}, 涨幅={r['pct_chg']:.1f}%")

    # ── Step 4: 写入扫描完成状态（供 pipeline 校验完整性）───────────────────────
    SCAN_STATUS_DIR = Path(__file__).resolve().parent.parent / "cache"
    SCAN_STATUS_DIR.mkdir(parents=True, exist_ok=True)
    scan_status_file = SCAN_STATUS_DIR / f"scan_status_{END_DATE}.json"
    scan_status = {
        "date": END_DATE,
        "total": total,
        "scanned_count": scanned_count,
        "no_data_count": no_data_count,
        "cap_filtered": cap_filtered,
        "signal_count": len(signal_rows),
        "vcp_count": len(vcp_hits),
        "breakout_count": len(breakout_hits),
        "ma10_pit_count": len(ma10_pit_hits),
        "complete": True,
        "completed_at": datetime.now().isoformat(),
    }
    atomic_write_json(scan_status, scan_status_file)
    print(f"\n[STATUS] 扫描状态已写入: {scan_status_file}")

    # ── Step 5: 汇总报告 ─────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print(f"[DONE] 扫描完成 | 截止日: {END_DATE}")
    print(f"  股票总数: {total} | 有效扫描: {scanned_count} | 无数据: {no_data_count}")
    if cap_filtered > 0:
        print(f"  市值过滤(<100亿): {cap_filtered} 只跳过")
    print(f"  信号入库: {len(signal_rows)} 只")
    print(f"  VCP 阵地构筑: {len(vcp_hits)} 只 {vcp_hits if vcp_hits else ''}")
    print(f"  终极突破确立: {len(breakout_hits)} 只 {breakout_hits if breakout_hits else ''}")
    print(f"  MA10 黄金坑: {len(ma10_pit_hits)} 只 {ma10_pit_hits if ma10_pit_hits else ''}")
    print("=" * 60)

    # ── 防线淘汰分布 ───────────────────────────────────────────────────────
    print("\n[防线淘汰分布]")
    layer_names = {
        "Data Length": "数据不足 (<101天)",
        "Trend": "关卡1: MA20多头生命线",
        "Liquidity": "关卡2: 流动性门槛 (5亿)",
        "Altitude": "关卡3: 百日海拔",
        "Candle": "关卡4: 坚实度 (阳线/上影线)",
        "Momentum": "关卡4: 动量跨越 (涨幅>=3%)",
        "Volume": "关卡5: 温和爆量 (1.2~3.0x)",
        "None": "全部通过",
    }
    for step, count in layer_fail_count.most_common():
        label = layer_names.get(step, step)
        pct = round(count / scanned_count * 100, 1) if scanned_count > 0 else 0
        bar = "#" * int(pct / 2)
        print(f"  {label}: {count} 只 ({pct}%) {bar}")

    # ── 记录无数据股票到 pending 文件，供后续自动回填 ───────────────────────
    if pending_stocks:
        PENDING_DIR.mkdir(parents=True, exist_ok=True)
        pending_file = PENDING_DIR / f"{END_DATE}.json"
        pending_payload = {
            "version": 2,
            "retries": 0,
            "stocks": pending_stocks,
        }
        with open(pending_file, "w", encoding="utf-8") as f:
            json.dump(pending_payload, f, ensure_ascii=False)
        print(f"\n[PENDING] {len(pending_stocks)} 只股票无 {END_DATE} 数据, 已记录到 {pending_file}")
        print(f"  (后续管线运行时会自动回填，超期/重试耗尽后归档)")
    print()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"\n[FATAL] scan_market.py 崩溃: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
