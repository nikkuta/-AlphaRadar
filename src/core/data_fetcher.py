"""
AlphaRadar V1 — 数据拉取模块
==============================
核心原则：
  ① 严守"极简容灾"—— 优先读本地 CSV 缓存，最大限度规避 Tushare 1次/小时 限流。
  ② 坚决不碰复杂爬虫，只走官方 API。
  ③ 所有函数职责单一，便于后续接入 Multi-Agent 管线。

依赖：
  pip install tushare pandas python-dotenv
"""

import json
import os
import time
from datetime import datetime
import pandas as pd
import tushare as ts

# ── 引入 settings.py 中的全局配置 ──────────────────────────────────────────────
# 将 config/ 目录加入 sys.path，使 settings 可被直接 import
import sys
from pathlib import Path

_CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"
if str(_CONFIG_DIR) not in sys.path:
    sys.path.insert(0, str(_CONFIG_DIR))

from settings import TUSHARE_TOKEN, CACHE_DIR, TUSHARE_API_SLEEP, LOCAL_DATA_START_DATE  # noqa: E402

try:
    from core.ex_div_logic import is_ex_dividend_event, is_stale_ohlc_row, is_valid_ohlc_row  # noqa: E402
except ImportError:
    from ex_div_logic import is_ex_dividend_event, is_stale_ohlc_row, is_valid_ohlc_row  # noqa: E402

# ── 轻量复权因子元数据缓存（零改动现有 CSV 列结构）──────────────────────────────
ADJ_META_FILE = CACHE_DIR / "adj_meta.json"
_ADJ_META_CACHE: dict | None = None


def atomic_write_csv(df: pd.DataFrame, path: Path) -> None:
    """原子写入 CSV：先写同目录临时文件再 os.replace，避免中断留下半成品文件。"""
    tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    df.to_csv(tmp_path, index=False, encoding="utf-8-sig")
    os.replace(tmp_path, path)


def atomic_write_json(obj: dict | list, path: Path) -> None:
    """原子写入 JSON：先写同目录临时文件再 os.replace。"""
    tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
    os.replace(tmp_path, path)


def _load_adj_meta() -> dict:
    """加载每只股票的缓存复权因子元数据 {ts_code: {date, adj_factor}}。"""
    global _ADJ_META_CACHE
    if _ADJ_META_CACHE is not None:
        return _ADJ_META_CACHE
    if ADJ_META_FILE.exists():
        try:
            with open(ADJ_META_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _ADJ_META_CACHE = data
                return _ADJ_META_CACHE
        except (OSError, json.JSONDecodeError):
            pass
    _ADJ_META_CACHE = {}
    return _ADJ_META_CACHE


def save_adj_meta() -> None:
    """将内存中的复权因子元数据原子落盘。"""
    if _ADJ_META_CACHE is None:
        return
    try:
        ADJ_META_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(_ADJ_META_CACHE, ADJ_META_FILE)
    except OSError as e:
        print(f"[WARN] adj_meta.json 落盘失败: {e}")


def _update_adj_meta(ts_code: str, trade_date: str, adj_factor: float | None) -> None:
    if adj_factor is None:
        return
    meta = _load_adj_meta()
    meta[str(ts_code)] = {"date": str(trade_date), "adj_factor": float(adj_factor)}

# ── 初始化 Tushare Pro API ─────────────────────────────────────────────────────
ts.set_token(TUSHARE_TOKEN)
pro = ts.pro_api()


# ─────────────────────────────────────────────────────────────────────────────
#  核心函数
# ─────────────────────────────────────────────────────────────────────────────


def get_stock_basic() -> pd.DataFrame:
    """
    获取 A 股全市场股票基本信息（含上市状态、行业等）。

    缓存策略（严格执行）：
      1. 检查 cache/stocks.csv 是否存在 → 存在则直接 pandas 读取返回。
      2. 不存在 → 调用 Tushare pro.stock_basic() 下载全量数据。
      3. 下载成功后立即写入 cache/stocks.csv，供后续复用。
      4. 若 API 调用失败（限流/网络异常），打印错误并返回空 DataFrame。

    [WARN]  Tushare 免费账户限流：每分钟 1 次、每小时 200 次。
         本缓存机制确保同一日内只触发 1 次真实请求。
    """
    cache_file = CACHE_DIR / "stocks.csv"

    # ── Step 1: 命中本地缓存（当日有效，跨日自动刷新防新股漏扫/ST 老化）──────────
    today_str = datetime.now().strftime("%Y%m%d")
    stale_cache = False
    if cache_file.exists():
        mtime_str = datetime.fromtimestamp(cache_file.stat().st_mtime).strftime("%Y%m%d")
        if mtime_str == today_str:
            print(f"[CACHE HIT] 从本地缓存读取：{cache_file}")
            return pd.read_csv(cache_file, dtype={"ts_code": str, "symbol": str})
        stale_cache = True
        print(f"[CACHE REFRESH] stocks.csv 缓存日期 {mtime_str} != {today_str}，尝试刷新股票列表...")

    # ── Step 2: 缓存未命中或过期，调用 Tushare API（含自动重试）──────────────────
    if not stale_cache:
        print("[CACHE MISS] 本地缓存不存在，正在调用 Tushare API 下载全市场股票列表...")
    max_retries = 3
    df = None
    for attempt in range(1, max_retries + 1):
        try:
            df = pro.stock_basic(
                exchange="",
                list_status="L",
                fields=(
                    "ts_code,symbol,name,area,industry,market,"
                    "list_date,fullname,enname,is_hs"
                ),
            )
            break  # 成功则跳出重试循环
        except Exception as e:
            err_msg = str(e)
            if "频次" in err_msg or "频率" in err_msg:
                wait = 60 * attempt  # 第1次等60s，第2次120s，第3次180s
                print(f"[RATE LIMIT] 触发限流，{wait}秒后第{attempt}次重试...")
                time.sleep(wait)
            else:
                print(f"[ERROR] Tushare API 调用失败：{e}")
                df = None
                break
    else:
        print("[ERROR] 重试次数耗尽，请稍后手动再试。")
        df = None

    # ── Step 3: 写入本地缓存（刷新失败时降级复用旧缓存）──────────────────────────
    if df is not None and not df.empty:
        atomic_write_csv(df, cache_file)
        print(f"[CACHE SAVED] 已写入本地缓存：{cache_file}，共 {len(df)} 条记录。")
        return df

    if cache_file.exists():
        print(f"[WARN] stocks.csv 刷新失败，降级继续使用旧缓存：{cache_file}")
        return pd.read_csv(cache_file, dtype={"ts_code": str, "symbol": str})

    print("[WARNING] API 返回数据为空，未写入缓存。")
    return pd.DataFrame()


# ─────────────────────────────────────────────────────────────────────────────
#  日K线 / 指数 / 基本面
# ─────────────────────────────────────────────────────────────────────────────


# 日 K 线缓存目录
DAILY_CACHE_DIR = CACHE_DIR / "daily"
DAILY_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 大盘指数缓存目录
INDEX_CACHE_DIR = CACHE_DIR / "index_daily"
INDEX_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 核心指数
INDEX_LIST = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000688.SH": "科创50",
    "931643.CSI": "科创创业50",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000985.CSI": "中证全指",
    "000852.SH": "中证1000",
    "399303.SZ": "国证2000",
}


def get_daily_data(
    ts_code: str,
    start_date: str,
    end_date: str,
    ex_div_tracker: set | None = None,
) -> pd.DataFrame:
    """
    获取单只股票指定日期范围的日线行情数据（含本地缓存）。

    缓存策略：
      - 每只股票一个 CSV：cache/daily/{ts_code}.csv
      - 缓存命中 → 直接读取，不调 API
      - 缓存未命中 → 调 API 下载并缓存

    参数：
        ts_code    : 股票代码，如 '000001.SZ'
        start_date : 开始日期，格式 'YYYYMMDD'
        end_date   : 结束日期，格式 'YYYYMMDD'

    返回：
        pd.DataFrame — 时间正序，包含 trade_date, open, high, low, close, vol 等字段。
        若调用失败或无数据，返回空 DataFrame。
    """
    cache_file = DAILY_CACHE_DIR / f"{ts_code}.csv"

    def _fetch_pro_bar(start: str, end: str, max_retries: int = 3) -> pd.DataFrame:
        """带限流重试的 pro_bar 调用。"""
        for attempt in range(1, max_retries + 1):
            try:
                result = ts.pro_bar(ts_code=ts_code, adj='qfq', start_date=start, end_date=end)
                time.sleep(TUSHARE_API_SLEEP)  # 限流: Tushare 积分越高频次越高
                return result if result is not None else pd.DataFrame()
            except Exception as e:
                err_msg = str(e)
                if "频次" in err_msg or "频率" in err_msg or "rate" in err_msg.lower():
                    wait = 60 * attempt
                    print(f"[RATE LIMIT] {ts_code} 触发限流，{wait}秒后第{attempt}次重试...")
                    time.sleep(wait)
                else:
                    print(f"[ERROR] pro_bar({ts_code}) API 调用失败：{e}")
                    return pd.DataFrame()
        print(f"[ERROR] {ts_code} 重试次数耗尽")
        return pd.DataFrame()

    # ── Step 1: 命中本地缓存 ──────────────────────────────────────────────────
    if cache_file.exists():
        try:
            df = pd.read_csv(cache_file, dtype={"ts_code": str, "trade_date": str})
            if df.empty:
                raise ValueError("empty cache")
            df.sort_values("trade_date", ascending=True, inplace=True)
            df.reset_index(drop=True, inplace=True)
            cache_max = str(df["trade_date"].iloc[-1])
        except (pd.errors.EmptyDataError, pd.errors.ParserError, ValueError, OSError) as e:
            # EmptyDataError / 解析错误 / 空缓存 / 无效 CSV 统一视为缓存未命中，删除后走全量拉取
            print(f"[CACHE EMPTY/INVALID] {cache_file}: {e}，删除后重新全量拉取")
            try:
                cache_file.unlink()
            except OSError:
                pass
            # 不 return，继续走 Step 2
        else:
            # 缓存未覆盖 end_date → 增量拉取缺失日期
            if cache_max < end_date:
                next_date = (pd.to_datetime(cache_max) + pd.Timedelta(days=1)).strftime("%Y%m%d")
                new_df = _fetch_pro_bar(next_date, end_date)
                if new_df is not None and not new_df.empty:
                    new_df.sort_values("trade_date", ascending=True, inplace=True)
                    new_df.reset_index(drop=True, inplace=True)

                    # ── 假数据与合法性过滤：拦截 NaN/零价/OHLC+vol 全等行 ──
                    cache_last = df.iloc[-1] if not df.empty else None
                    if cache_last is not None and not new_df.empty:
                        clean_rows = []
                        prev_row = cache_last.to_dict()
                        for _, r in new_df.iterrows():
                            curr_row = r.to_dict()
                            if not is_valid_ohlc_row(curr_row):
                                print(f"[CACHE-GUARD] {ts_code} {r['trade_date']} OHLC 非法，丢弃异常行")
                                continue
                            if is_stale_ohlc_row(curr_row, prev_row):
                                print(f"[CACHE-GUARD] {ts_code} {r['trade_date']}"
                                      f" OHLC 与前一日全等，丢弃假数据行")
                            else:
                                clean_rows.append(r)
                                prev_row = curr_row
                        if clean_rows:
                            new_df = pd.DataFrame(clean_rows).reset_index(drop=True)
                        else:
                            new_df = pd.DataFrame()  # 全部是假数据

                    if not new_df.empty:
                        # 除权自愈检测：优先比对 adj_meta.json 中的复权因子，再辅以 pre_close 0.5% 偏差
                        ex_div_detected = False
                        adj_meta = _load_adj_meta()
                        cached_adj = adj_meta.get(ts_code, {}).get("adj_factor")
                        if cached_adj is not None:
                            try:
                                adj_df = pro.adj_factor(
                                    ts_code=ts_code,
                                    start_date=str(new_df["trade_date"].iloc[-1]),
                                    end_date=str(new_df["trade_date"].iloc[-1]),
                                    fields="ts_code,trade_date,adj_factor",
                                )
                                time.sleep(TUSHARE_API_SLEEP)
                                if adj_df is not None and not adj_df.empty:
                                    latest_adj = float(adj_df["adj_factor"].iloc[0])
                                    if abs(latest_adj - float(cached_adj)) > 1e-6:
                                        ex_div_detected = True
                                    else:
                                        _update_adj_meta(ts_code, str(new_df["trade_date"].iloc[-1]), latest_adj)
                            except Exception:
                                pass

                        if not ex_div_detected and cache_last is not None and "pre_close" in new_df.columns:
                            try:
                                prev_c = float(cache_last["close"])
                                first_pre_c = float(new_df.iloc[0]["pre_close"])
                                if prev_c > 0 and first_pre_c > 0 and abs(first_pre_c - prev_c) / prev_c > 0.005:
                                    ex_div_detected = True
                            except (TypeError, ValueError):
                                pass

                        if ex_div_detected:
                            full_start = min(start_date, LOCAL_DATA_START_DATE)
                            print(f"[EX-DIV] {ts_code} 检测到除权断层，全量重拉 qfq ({full_start}~{end_date})")
                            full_df = _fetch_pro_bar(full_start, end_date)
                            if full_df is not None and not full_df.empty:
                                full_df = full_df[full_df.apply(lambda r: is_valid_ohlc_row(r.to_dict()), axis=1)]
                                full_df.sort_values("trade_date", ascending=True, inplace=True)
                                full_df.reset_index(drop=True, inplace=True)
                                if not full_df.empty:
                                    atomic_write_csv(full_df, cache_file)
                                    if ex_div_tracker is not None:
                                        ex_div_tracker.add(ts_code)
                                    return full_df[(full_df["trade_date"] >= start_date) & (full_df["trade_date"] <= end_date)].reset_index(drop=True)
                        else:
                            df = pd.concat([df, new_df], ignore_index=True)
                            df.drop_duplicates(subset=["trade_date"], keep="last", inplace=True)
                            df.sort_values("trade_date", ascending=True, inplace=True)
                            df.reset_index(drop=True, inplace=True)
                            atomic_write_csv(df, cache_file)

            # 按日期范围过滤
            df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)]
            df.reset_index(drop=True, inplace=True)
            return df

    # ── Step 2: 缓存未命中或缓存无效，调用 Tushare API 全量拉取 ─────────────────
    full_start = min(start_date, LOCAL_DATA_START_DATE)
    df = _fetch_pro_bar(full_start, end_date)

    if df is None or df.empty:
        return pd.DataFrame()

    # 过滤非法 OHLC 行并转为时间正序
    df = df[df.apply(lambda r: is_valid_ohlc_row(r.to_dict()), axis=1)]
    if df.empty:
        return pd.DataFrame()
    df.sort_values("trade_date", ascending=True, inplace=True)
    df.reset_index(drop=True, inplace=True)

    # ── Step 3: 原子写入本地缓存 ──────────────────────────────────────────────
    atomic_write_csv(df, cache_file)

    return df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)].reset_index(drop=True)


try:
    from core.ex_div_logic import is_ex_dividend_event  # noqa: E402
except ImportError:
    from ex_div_logic import is_ex_dividend_event  # noqa: E402


def fetch_daily_batch_snapshot(trade_date: str, prev_trade_date: str | None = None) -> dict | None:
    """盘后批量拉取全市场当日日线与复权因子（仅 2~3 次 API 调用）。

    用途：
      为全市场日常增量扫描提供零逐股 API 调用的数据源；
      配合 adj_factor 变化检测，未除权个股直接追加当日行，除权/缺失个股回退 pro_bar(adj='qfq') 全量重拉。

    失败时返回 None，调用方自动降级回逐只 get_daily_data()。
    """
    try:
        df_daily = pro.daily(trade_date=trade_date)
        time.sleep(TUSHARE_API_SLEEP)
        if df_daily is None or df_daily.empty:
            print(f"[BATCH-FETCH] pro.daily({trade_date}) 返回空数据，降级为逐股模式")
            return None

        df_adj_today = pro.adj_factor(trade_date=trade_date, fields="ts_code,trade_date,adj_factor")
        time.sleep(TUSHARE_API_SLEEP)
        adj_today = (
            dict(zip(df_adj_today["ts_code"].astype(str), df_adj_today["adj_factor"].astype(float)))
            if df_adj_today is not None and not df_adj_today.empty
            else {}
        )

        adj_prev = {}
        if prev_trade_date:
            df_adj_prev = pro.adj_factor(trade_date=prev_trade_date, fields="ts_code,trade_date,adj_factor")
            time.sleep(TUSHARE_API_SLEEP)
            if df_adj_prev is not None and not df_adj_prev.empty:
                adj_prev = dict(zip(df_adj_prev["ts_code"].astype(str), df_adj_prev["adj_factor"].astype(float)))

        df_daily["ts_code"] = df_daily["ts_code"].astype(str)
        df_daily["trade_date"] = df_daily["trade_date"].astype(str)
        daily_map = {row["ts_code"]: row for row in df_daily.to_dict("records")}

        print(
            f"[BATCH-FETCH] [OK] 批量拉取完成 ({trade_date}): "
            f"daily={len(daily_map)} 只, adj_today={len(adj_today)} 只, adj_prev={len(adj_prev)} 只"
        )
        return {
            "trade_date": trade_date,
            "prev_trade_date": prev_trade_date,
            "daily": daily_map,
            "adj_today": adj_today,
            "adj_prev": adj_prev,
            "ex_div_codes": set(),
        }
    except Exception as e:
        print(f"[BATCH-FETCH] [WARN] 批量拉取失败 ({trade_date}): {e}，降级为逐股模式")
        return None


def get_daily_data_fast(
    ts_code: str,
    start_date: str,
    end_date: str,
    batch_ctx: dict | None = None,
) -> pd.DataFrame:
    """支持全市场批量增量与除权自愈的日线获取函数。

    当 batch_ctx 可用、缓存恰好滞后 1 个交易日（cache_max == prev_trade_date）且未除权时，
    直接将 batch_ctx 中的当日行追加写入缓存（0 次额外 API 调用）；
    其余场景（除权、缺多日、无缓存）自动走 ts.pro_bar(adj='qfq') 全量重拉或增量补齐。
    """
    if not batch_ctx or batch_ctx.get("trade_date") != end_date:
        return get_daily_data(ts_code, start_date, end_date)

    cache_file = DAILY_CACHE_DIR / f"{ts_code}.csv"
    prev_trade_date = batch_ctx.get("prev_trade_date")
    daily_row = batch_ctx.get("daily", {}).get(ts_code)

    if cache_file.exists():
        try:
            df = pd.read_csv(cache_file, dtype={"ts_code": str, "trade_date": str})
            if df.empty:
                raise ValueError("empty cache")
            df.sort_values("trade_date", ascending=True, inplace=True)
            df.reset_index(drop=True, inplace=True)
            cache_max = str(df["trade_date"].iloc[-1])
        except (pd.errors.EmptyDataError, pd.errors.ParserError, ValueError, OSError):
            return get_daily_data(ts_code, start_date, end_date)

        # 缓存已覆盖 end_date，直接切片返回
        if cache_max >= end_date:
            out = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)].reset_index(drop=True)
            return out

        # 缓存恰好覆盖到前一交易日：优先走零 API 批量追加或除权全量自愈
        if prev_trade_date and cache_max == prev_trade_date:
            if daily_row is None:
                # 当日停牌/无成交，直接返回缓存（调用方会据此标记 pending/跳过）
                return df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)].reset_index(drop=True)

            cache_last = df.iloc[-1]
            if is_ex_dividend_event(
                ts_code,
                float(cache_last["close"]),
                daily_row,
                batch_ctx.get("adj_today", {}),
                batch_ctx.get("adj_prev", {}),
            ):
                # 当日发生除权：先拉全量 qfq 校验非空再原子替换（禁止先 unlink 删缓存）
                full_start = min(start_date, LOCAL_DATA_START_DATE)
                print(f"[EX-DIV] {ts_code} ({end_date}) 发生除权，全量重拉 qfq ({full_start}~{end_date})")
                rebuilt = None
                for attempt in range(1, 4):
                    try:
                        res = ts.pro_bar(ts_code=ts_code, adj="qfq", start_date=full_start, end_date=end_date)
                        time.sleep(TUSHARE_API_SLEEP)
                        if res is not None and not res.empty:
                            rebuilt = res
                            break
                    except Exception as e:
                        if "频次" in str(e) or "频率" in str(e) or "rate" in str(e).lower():
                            time.sleep(60 * attempt)
                        else:
                            print(f"[EX-DIV] [WARN] {ts_code} 全量重拉失败: {e}")
                            break
                if rebuilt is not None and not rebuilt.empty:
                    rebuilt = rebuilt[rebuilt.apply(lambda r: is_valid_ohlc_row(r.to_dict()), axis=1)]
                    rebuilt.sort_values("trade_date", ascending=True, inplace=True)
                    rebuilt.reset_index(drop=True, inplace=True)
                    if not rebuilt.empty:
                        atomic_write_csv(rebuilt, cache_file)
                        _update_adj_meta(ts_code, end_date, batch_ctx.get("adj_today", {}).get(ts_code))
                        batch_ctx.setdefault("ex_div_codes", set()).add(ts_code)
                        return rebuilt[(rebuilt["trade_date"] >= start_date) & (rebuilt["trade_date"] <= end_date)].reset_index(drop=True)
                # 重拉失败则保留原缓存不写入脏当日行，由下游 pending 队列重试
                return df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)].reset_index(drop=True)

            # OHLC 合法性与假数据拦截
            if not is_valid_ohlc_row(daily_row):
                print(f"[CACHE-GUARD] {ts_code} {end_date} OHLC 非法，丢弃异常行")
                return df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)].reset_index(drop=True)
            if is_stale_ohlc_row(daily_row, cache_last.to_dict()):
                print(f"[CACHE-GUARD] {ts_code} {end_date} OHLC 与前一日全等，丢弃假数据行")
                return df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)].reset_index(drop=True)

            # 按现有 CSV 列对齐追加当日行并原子落盘
            aligned_row = {col: daily_row.get(col) for col in df.columns}
            df = pd.concat([df, pd.DataFrame([aligned_row])], ignore_index=True)
            df.drop_duplicates(subset=["trade_date"], keep="last", inplace=True)
            df.sort_values("trade_date", ascending=True, inplace=True)
            df.reset_index(drop=True, inplace=True)
            atomic_write_csv(df, cache_file)
            _update_adj_meta(ts_code, end_date, batch_ctx.get("adj_today", {}).get(ts_code))
            return df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)].reset_index(drop=True)

    # 无缓存或缺多日：回退原有 pro_bar(adj='qfq') 拉取，同时透传除权追踪集合
    return get_daily_data(
        ts_code,
        start_date,
        end_date,
        ex_div_tracker=batch_ctx.setdefault("ex_div_codes", set()),
    )


def get_index_data(
    ts_code: str,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    """
    获取单只指数的日线行情数据（含本地缓存、坏缓存恢复与限流重试）。

    缓存策略：
      - 每只指数一个 CSV：cache/index_daily/{ts_code}.csv
      - 缓存命中 → 直接读取
      - 缓存未命中 → 调 API 下载并缓存
    """
    cache_file = INDEX_CACHE_DIR / f"{ts_code}.csv"

    def _fetch_index_daily(start: str, end: str, max_retries: int = 3) -> pd.DataFrame:
        for attempt in range(1, max_retries + 1):
            try:
                res = pro.index_daily(ts_code=ts_code, start_date=start, end_date=end)
                time.sleep(TUSHARE_API_SLEEP)
                return res if res is not None else pd.DataFrame()
            except Exception as e:
                err_msg = str(e)
                if "频次" in err_msg or "频率" in err_msg or "rate" in err_msg.lower():
                    wait = 60 * attempt
                    print(f"[RATE LIMIT] INDEX {ts_code} 触发限流，{wait}秒后第{attempt}次重试...")
                    time.sleep(wait)
                else:
                    print(f"[WARN] index_daily({ts_code}, {start}~{end}) 调用失败: {e}")
                    return pd.DataFrame()
        print(f"[WARN] INDEX {ts_code} 重试次数耗尽")
        return pd.DataFrame()

    # Step 1: 缓存命中
    if cache_file.exists():
        try:
            df = pd.read_csv(cache_file, dtype={"ts_code": str, "trade_date": str})
            if df.empty:
                raise ValueError("empty index cache")
            cache_max = df["trade_date"].max()
        except (pd.errors.EmptyDataError, pd.errors.ParserError, ValueError, OSError) as e:
            print(f"[CACHE EMPTY/INVALID] {cache_file}: {e}，删除后重新全量拉取")
            try:
                cache_file.unlink()
            except OSError:
                pass
        else:
            # 缓存未覆盖 end_date → 增量拉取缺失日期
            if cache_max < end_date:
                next_date = (pd.to_datetime(cache_max) + pd.Timedelta(days=1)).strftime("%Y%m%d")
                new_df = _fetch_index_daily(next_date, end_date)
                if new_df is not None and not new_df.empty:
                    new_df.sort_values("trade_date", ascending=True, inplace=True)
                    new_df.reset_index(drop=True, inplace=True)

                    # ── 假数据过滤：与股票缓存相同的 OHLC 全等检测 ──
                    cache_last = df.iloc[-1] if not df.empty else None
                    if cache_last is not None and not new_df.empty:
                        clean_rows = []
                        prev_ohlc = (
                            float(cache_last["open"]),
                            float(cache_last["high"]),
                            float(cache_last["low"]),
                            float(cache_last["close"]),
                        )
                        for _, r in new_df.iterrows():
                            curr_ohlc = (
                                float(r["open"]),
                                float(r["high"]),
                                float(r["low"]),
                                float(r["close"]),
                            )
                            if all(abs(c - p) < 0.001 for c, p in zip(curr_ohlc, prev_ohlc)):
                                print(f"[CACHE-GUARD] INDEX {ts_code} {r['trade_date']}"
                                      f" OHLC 与前一日全等，丢弃假数据行")
                            else:
                                clean_rows.append(r)
                                prev_ohlc = curr_ohlc
                        if clean_rows:
                            new_df = pd.DataFrame(clean_rows).reset_index(drop=True)
                        else:
                            new_df = pd.DataFrame()

                    if not new_df.empty:
                        df = pd.concat([df, new_df], ignore_index=True)
                        df.drop_duplicates(subset=["trade_date"], keep="last", inplace=True)
                        df.sort_values("trade_date", ascending=True, inplace=True)
                        df.reset_index(drop=True, inplace=True)
                        df.to_csv(cache_file, index=False, encoding="utf-8-sig")

            df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)]
            df.reset_index(drop=True, inplace=True)
            return df

    # Step 2: API 调用
    df = _fetch_index_daily(start_date, end_date)
    if df is None or df.empty:
        return pd.DataFrame()

    # 时间正序
    df.sort_values("trade_date", ascending=True, inplace=True)
    df.reset_index(drop=True, inplace=True)

    # 写入缓存
    df.to_csv(cache_file, index=False, encoding="utf-8-sig")

    return df


def fetch_all_indices(start_date: str, end_date: str) -> dict:
    """
    拉取全部核心指数日线数据。

    返回: dict {ts_code: DataFrame}
    """
    results = {}
    for code, name in INDEX_LIST.items():
        print(f"[INDEX] 拉取 {name} ({code})...")
        df = get_index_data(code, start_date, end_date)
        if not df.empty:
            results[code] = df
            print(f"  [OK] {len(df)} 天")
        else:
            print(f"  [FAIL] 无数据")
        time.sleep(0.3)  # 限流
    return results


# ─────────────────────────────────────────────────────────────────────────────
#  快速验证入口
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 60)
    print("AlphaRadar V1 — 数据拉取模块 · 快速验证")
    print("=" * 60)

    df = get_stock_basic()
    if not df.empty:
        print(f"\n[OK] 成功获取 {len(df)} 条股票记录，前 5 条如下：")
        print(df.head().to_string(index=False))
    else:
        print("\n[FAIL] 未获取到数据，请检查 .env 中的 TUSHARE_TOKEN 是否有效。")
