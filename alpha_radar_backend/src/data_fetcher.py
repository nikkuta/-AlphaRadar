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

import os
import time
import pandas as pd
import tushare as ts

# ── 引入 settings.py 中的全局配置 ──────────────────────────────────────────────
# 将 config/ 目录加入 sys.path，使 settings 可被直接 import
import sys
from pathlib import Path

_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
if str(_CONFIG_DIR) not in sys.path:
    sys.path.insert(0, str(_CONFIG_DIR))

from settings import TUSHARE_TOKEN, CACHE_DIR  # noqa: E402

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

    ⚠️  Tushare 免费账户限流：每分钟 1 次、每小时 200 次。
         本缓存机制确保同一日内只触发 1 次真实请求。
    """
    cache_file = CACHE_DIR / "stocks.csv"

    # ── Step 1: 命中本地缓存 ──────────────────────────────────────────────────
    if cache_file.exists():
        print(f"[CACHE HIT] 从本地缓存读取：{cache_file}")
        return pd.read_csv(cache_file, dtype={"ts_code": str, "symbol": str})

    # ── Step 2: 缓存未命中，调用 Tushare API（含自动重试）────────────────────────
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
                return pd.DataFrame()
    else:
        print("[ERROR] 重试次数耗尽，请稍后手动再试。")
        return pd.DataFrame()

    # ── Step 3: 写入本地缓存 ──────────────────────────────────────────────────
    if df is not None and not df.empty:
        df.to_csv(cache_file, index=False, encoding="utf-8-sig")
        print(f"[CACHE SAVED] 已写入本地缓存：{cache_file}，共 {len(df)} 条记录。")
    else:
        print("[WARNING] API 返回数据为空，未写入缓存。")

    return df if df is not None else pd.DataFrame()


# ─────────────────────────────────────────────────────────────────────────────
#  日K线 / 指数 / 基本面
# ─────────────────────────────────────────────────────────────────────────────


# 日 K 线缓存目录
DAILY_CACHE_DIR = CACHE_DIR / "daily"
DAILY_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 大盘指数缓存目录
INDEX_CACHE_DIR = CACHE_DIR / "index_daily"
INDEX_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 市值基本面缓存目录
DAILY_BASIC_CACHE_DIR = CACHE_DIR / "daily_basic"
DAILY_BASIC_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 财务指标缓存目录
FINA_CACHE_DIR = CACHE_DIR / "fina_indicator"
FINA_CACHE_DIR.mkdir(parents=True, exist_ok=True)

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

    # ── Step 1: 命中本地缓存 ──────────────────────────────────────────────────
    if cache_file.exists():
        df = pd.read_csv(cache_file, dtype={"ts_code": str, "trade_date": str})
        cache_max = df["trade_date"].max()

        # 缓存未覆盖 end_date → 增量拉取缺失日期
        if cache_max < end_date:
            try:
                new_df = pro.daily(
                    ts_code=ts_code,
                    start_date=(pd.to_datetime(cache_max) + pd.Timedelta(days=1)).strftime("%Y%m%d"),
                    end_date=end_date,
                )
                if new_df is not None and not new_df.empty:
                    new_df.sort_values("trade_date", ascending=True, inplace=True)
                    new_df.reset_index(drop=True, inplace=True)
                    df = pd.concat([df, new_df], ignore_index=True)
                    df.drop_duplicates(subset=["trade_date"], keep="last", inplace=True)
                    df.sort_values("trade_date", ascending=True, inplace=True)
                    df.reset_index(drop=True, inplace=True)
                    df.to_csv(cache_file, index=False, encoding="utf-8-sig")
                    time.sleep(0.3)  # 限流: Tushare 2000积分 = 200次/分钟
            except Exception as e:
                pass  # 增量失败不阻塞，使用已有缓存数据

        # 按日期范围过滤
        df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)]
        df.reset_index(drop=True, inplace=True)
        return df

    # ── Step 2: 缓存未命中，调用 Tushare API ──────────────────────────────────
    try:
        df = pro.daily(ts_code=ts_code, start_date=start_date, end_date=end_date)
    except Exception as e:
        print(f"[ERROR] daily({ts_code}) API 调用失败：{e}")
        return pd.DataFrame()

    if df is None or df.empty:
        return pd.DataFrame()

    # ── 关键：Tushare 返回默认时间倒序，必须转为正序，否则后续计算全错 ────
    df.sort_values("trade_date", ascending=True, inplace=True)
    df.reset_index(drop=True, inplace=True)

    # ── Step 3: 写入本地缓存 ──────────────────────────────────────────────────
    df.to_csv(cache_file, index=False, encoding="utf-8-sig")
    time.sleep(0.3)  # 限流: Tushare 2000积分 = 200次/分钟

    return df


def get_index_data(
    ts_code: str,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    """
    获取单只指数的日线行情数据（含本地缓存）。

    缓存策略：
      - 每只指数一个 CSV：cache/index_daily/{ts_code}.csv
      - 缓存命中 → 直接读取
      - 缓存未命中 → 调 API 下载并缓存
    """
    cache_file = INDEX_CACHE_DIR / f"{ts_code}.csv"

    # Step 1: 缓存命中
    if cache_file.exists():
        df = pd.read_csv(cache_file, dtype={"ts_code": str, "trade_date": str})
        cache_max = df["trade_date"].max()

        # 缓存未覆盖 end_date → 增量拉取缺失日期
        if cache_max < end_date:
            try:
                new_df = pro.index_daily(
                    ts_code=ts_code,
                    start_date=(pd.to_datetime(cache_max) + pd.Timedelta(days=1)).strftime("%Y%m%d"),
                    end_date=end_date,
                )
                if new_df is not None and not new_df.empty:
                    new_df.sort_values("trade_date", ascending=True, inplace=True)
                    new_df.reset_index(drop=True, inplace=True)
                    df = pd.concat([df, new_df], ignore_index=True)
                    df.drop_duplicates(subset=["trade_date"], keep="last", inplace=True)
                    df.sort_values("trade_date", ascending=True, inplace=True)
                    df.reset_index(drop=True, inplace=True)
                    df.to_csv(cache_file, index=False, encoding="utf-8-sig")
            except Exception:
                pass  # 增量失败不阻塞

        df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)]
        df.reset_index(drop=True, inplace=True)
        return df

    # Step 2: API 调用
    try:
        df = pro.index_daily(ts_code=ts_code, start_date=start_date, end_date=end_date)
    except Exception as e:
        print(f"[ERROR] index_daily({ts_code}) API 调用失败：{e}")
        return pd.DataFrame()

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


def get_daily_basic(
    ts_code: str,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    """
    [FUTURE-USE] 获取单只股票每日基本面数据（市值、换手率、PE、PB）。
    当前未被任何模块调用，保留供后续扩展使用。

    缓存策略：
      - 每只股票一个 CSV：cache/daily_basic/{ts_code}.csv
      - 缓存命中 → 直接读取
      - 缓存未命中 → 调 API 下载并缓存

    字段：ts_code, trade_date, total_mv, circ_mv, turnover_rate, pe, pb
    """
    cache_file = DAILY_BASIC_CACHE_DIR / f"{ts_code}.csv"

    # Step 1: 缓存命中
    if cache_file.exists():
        df = pd.read_csv(cache_file, dtype={"ts_code": str, "trade_date": str})
        df = df[(df["trade_date"] >= start_date) & (df["trade_date"] <= end_date)]
        df.reset_index(drop=True, inplace=True)
        return df

    # Step 2: API 调用
    try:
        df = pro.daily_basic(
            ts_code=ts_code,
            start_date=start_date,
            end_date=end_date,
            fields="ts_code,trade_date,total_mv,circ_mv,turnover_rate,pe,pb",
        )
    except Exception as e:
        print(f"[ERROR] daily_basic({ts_code}) API 调用失败：{e}")
        return pd.DataFrame()

    if df is None or df.empty:
        return pd.DataFrame()

    # 时间正序
    df.sort_values("trade_date", ascending=True, inplace=True)
    df.reset_index(drop=True, inplace=True)

    # 写入缓存
    df.to_csv(cache_file, index=False, encoding="utf-8-sig")

    return df


# ─────────────────────────────────────────────────────────────────────────────
#  财务指标（fina_indicator）
# ─────────────────────────────────────────────────────────────────────────────


def get_fina_indicator(ts_code: str) -> dict:
    """
    获取单只股票最新一期财务指标（按需延迟加载）。

    仅对命中信号的股票调用，不预加载全市场。

    缓存策略：
      - 每只股票一个 CSV：cache/fina_indicator/{ts_code}.csv
      - 缓存命中 → 直接读取
      - 缓存未命中 → 调 API 下载并缓存

    返回:
        dict — 包含关键财务指标，或 {"error": "..."}
    """
    cache_file = FINA_CACHE_DIR / f"{ts_code}.csv"

    # Step 1: 缓存命中
    if cache_file.exists():
        try:
            df = pd.read_csv(cache_file, dtype={"ts_code": str})
            if df.empty:
                return {"error": "cache empty"}
            # 取最新一期
            latest = df.iloc[0]
            return latest.to_dict()
        except Exception as e:
            return {"error": str(e)}

    # Step 2: API 调用
    try:
        df = pro.fina_indicator(
            ts_code=ts_code,
            fields=(
                "ts_code,ann_date,end_date,"
                "revenue_yoy,profit_yoy,roe,grossprofit_margin,"
                "rd_exp,inv_turn,ar_turn,current_ratio,quick_ratio,"
                "debt_to_assets,op_yoy"
            ),
        )
    except Exception as e:
        return {"error": f"API error: {e}"}

    if df is None or df.empty:
        return {"error": "no data"}

    # 按报告期降序，取最新
    df.sort_values("end_date", ascending=False, inplace=True)
    df.reset_index(drop=True, inplace=True)

    # 写入缓存（保存最近4期，供趋势分析）
    df.head(4).to_csv(cache_file, index=False, encoding="utf-8-sig")

    # 返回最新一期
    return df.iloc[0].to_dict()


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
