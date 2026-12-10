"""
AlphaRadar V1 — 大盘宽度闸门模块 (盘后火控雷达)
===================================================
从 SQLite market_breadth 读取今日市场宽度,
从 Tushare 缓存读取中证全指/双创50/中证2000 历史 → MA + Delta,
输出: 宽度闸门 + 风格偏移 + 写入 SQLite market_macro_daily

宽度闸门 (V3.15 — 双指标严格判定, 替代 V3.8-L 红绿灯状态机):
  c250_strong = count_250y >= count_250y_ma10  (含当日, 等价于前9日均值)
  w50_strong  = width_50  >= width_50_ma10     (同口径)
  双强 → OPEN   (允许开新仓)
  其余 → CLOSED (禁止开新仓, 一强一弱也关门)

设计依据 (2026-06/07 回测, 295 条信号):
  - 闸门 7 月大跌期整月 CLOSED, 避开信号 T+5 平均 -12.14%
  - 闸门 6 月 OPEN 组 T+5 +3.04%, 区分度优于红绿灯 (其绿灯组反向 -3.83%)
  - 一强一弱是退潮初期死亡陷阱 (T+5 -7.65%), 必须关门
  - MA10 类指标物理性错过 V 型反转启动段, 属已知代价不打补丁

红绿灯字段 (traffic_climate/momentum_state/action_instruction/max_position_pct)
自 V3.15 起停写, 列保留兼容, 历史数据不动。

数据源: 纯 Tushare 盘后收盘数据
定时: 每日 17:00 由 pipeline.py 自动调度

用法:
    python market_radar.py              # 正常运行
    python market_radar.py --dry        # 干跑模式: 只打印不写库
"""

import sys
import json
import time
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from core.db import get_connection, upsert_market_macro_daily
from core.data_fetcher import get_index_data, INDEX_CACHE_DIR, pro, TUSHARE_API_SLEEP
from config.settings import LOCAL_DATA_START_DATE, GATE_MIN_TOTAL_AMOUNT

# 默认交易日期
if len(sys.argv) > 1 and len(sys.argv[1]) == 8 and sys.argv[1].isdigit():
    TRADE_DATE = sys.argv[1]
else:
    TRADE_DATE = datetime.now().strftime("%Y%m%d")

DRY_RUN = "--dry" in sys.argv


# ═══════════════════════════════════════════════════════════════════════════════
#  3a: 中证全指分析 (大气候)
# ═══════════════════════════════════════════════════════════════════════════════

def analyze_index_ma(index_code: str = "000985.CSI") -> dict:
    """从 Tushare 缓存读取中证全指历史数据，计算 MA20/MA60 方向及偏离度。

    返回: {
        "close": float, "ma20": float, "ma60": float,
        "ma20_direction": "up"/"flat"/"down",
        "ma60_direction": "up"/"flat"/"down",
        "ma20_deviation": float (%),
        "below_ma20_days": int,
    }
    """
    # 读取缓存 CSV
    cache_file = INDEX_CACHE_DIR / f"{index_code}.csv"
    if not cache_file.exists():
        print(f"[RADAR] 警告: {index_code} 缓存不存在, 尝试拉取...")
        df = get_index_data(index_code, LOCAL_DATA_START_DATE, TRADE_DATE)
    else:
        df = pd.read_csv(cache_file, dtype={"trade_date": str})
        df = df[df["trade_date"] <= TRADE_DATE]

    if df.empty or len(df) < 60:
        print(f"[RADAR] 警告: {index_code} 数据不足 ({len(df)} 行)")
        return {
            "close": 0, "ma20": 0, "ma60": 0,
            "ma20_direction": "flat", "ma60_direction": "flat",
            "ma20_deviation": 0, "below_ma20_days": 0,
        }

    df = df.sort_values("trade_date").reset_index(drop=True)
    close = df["close"]

    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()

    cur_close = close.iloc[-1]
    cur_ma20 = ma20.iloc[-1]
    cur_ma60 = ma60.iloc[-1]

    # MA 方向: 今日 vs 昨日
    prev_ma20 = ma20.iloc[-2] if len(ma20) > 1 else cur_ma20
    prev_ma60 = ma60.iloc[-2] if len(ma60) > 1 else cur_ma60

    def _direction(cur, prev, threshold=0.001):
        """判定方向: 涨幅>0.1%=up, <-0.1%=down, 其余=flat"""
        if prev == 0:
            return "flat"
        change = (cur - prev) / prev
        if change > threshold:
            return "up"
        elif change < -threshold:
            return "down"
        return "flat"

    ma20_dir = _direction(cur_ma20, prev_ma20)
    ma60_dir = _direction(cur_ma60, prev_ma60)

    # 偏离度
    ma20_dev = round((cur_close - cur_ma20) / cur_ma20 * 100, 2) if cur_ma20 > 0 else 0

    # 连续在 MA20 下方天数
    below_days = 0
    for i in range(len(df) - 1, -1, -1):
        if pd.notna(ma20.iloc[i]) and close.iloc[i] < ma20.iloc[i]:
            below_days += 1
        else:
            break

    return {
        "close": round(cur_close, 2),
        "ma20": round(cur_ma20, 2),
        "ma60": round(cur_ma60, 2),
        "ma20_direction": ma20_dir,
        "ma60_direction": ma60_dir,
        "ma20_deviation": ma20_dev,
        "below_ma20_days": below_days,
    }


# ═══════════════════════════════════════════════════════════════════════════════
#  3b: 市场宽度 (从 SQLite 读取)
# ═══════════════════════════════════════════════════════════════════════════════

def get_today_breadth(conn) -> dict:
    """从 SQLite market_breadth 表读取今日 count_250y, width_50。"""
    row = conn.execute(
        "SELECT date, count_250y, width_50, advance_count, decline_count "
        "FROM market_breadth WHERE date = ? "
        "ORDER BY date DESC LIMIT 1",
        (TRADE_DATE,),
    ).fetchone()

    if row:
        return {
            "date": row[0], "count_250y": row[1] or 0, "width_50": row[2] or 0,
            "advance": row[3] or 0, "decline": row[4] or 0,
        }

    # 降级: 取 TRADE_DATE 及之前的最新一条（避免历史回跑时混入未来数据）
    row = conn.execute(
        "SELECT date, count_250y, width_50, advance_count, decline_count "
        "FROM market_breadth WHERE date <= ? ORDER BY date DESC LIMIT 1",
        (TRADE_DATE,),
    ).fetchone()

    if row:
        print(f"[RADAR] 今日({TRADE_DATE})宽度数据缺失, 降级使用 {row[0]} 数据")
        return {
            "date": row[0], "count_250y": row[1] or 0, "width_50": row[2] or 0,
            "advance": row[3] or 0, "decline": row[4] or 0,
        }

    print("[RADAR] 警告: market_breadth 表为空!")
    return {"date": TRADE_DATE, "count_250y": 0, "width_50": 0,
            "advance": 0, "decline": 0}


def get_count_250y_ma10(conn, days: int = 10, trade_date: str = None) -> float | None:
    """从 SQLite market_breadth 表读取截止 trade_date 近 N 天 count_250y 的 MA10。
    样本不足 days 天时返回 None，防止冷启动第 1 天出现 x >= x 误判 OPEN。
    """
    cutoff = trade_date or TRADE_DATE
    rows = conn.execute(
        "SELECT count_250y FROM market_breadth WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (cutoff, days),
    ).fetchall()

    values = [r[0] for r in rows if r[0] is not None]
    if len(values) < days:
        return None
    return round(sum(values) / len(values), 1)


def get_width_50_ma10(conn, days: int = 10, trade_date: str = None) -> float | None:
    """从 SQLite market_breadth 表读取截止 trade_date 近 N 天 width_50 的 MA10（与 count_250y_ma10 同口径）。
    样本不足 days 天时返回 None，防止冷启动第 1 天出现 x >= x 误判 OPEN。
    """
    cutoff = trade_date or TRADE_DATE
    rows = conn.execute(
        "SELECT width_50 FROM market_breadth WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (cutoff, days),
    ).fetchall()

    values = [r[0] for r in rows if r[0] is not None]
    if len(values) < days:
        return None
    return round(sum(values) / len(values), 1)


# ═══════════════════════════════════════════════════════════════════════════════
#  3c: 宽度闸门 (V3.15 双指标严格判定, 替代 V3.8-L 红绿灯状态机)
# ═══════════════════════════════════════════════════════════════════════════════

from radar.gate_logic import compute_breadth_gate


# ═══════════════════════════════════════════════════════════════════════════════
#  3d: 风格 Delta (大小盘测谎仪)
# ═══════════════════════════════════════════════════════════════════════════════

def compute_style_delta(trade_date: str) -> dict:
    """
    双创50 vs 中证2000 风格 Delta (纯 Tushare 盘后)。

    1. 从 Tushare 缓存读双创50、中证2000 近 3 日历史, 计算 3 日累计涨幅
    2. 从 Tushare 缓存读今日收盘涨跌幅
    3. Delta = |双创50今日涨跌幅 - 中证2000今日涨跌幅|
    4. 3日累计涨幅高的一方 = 当前基准风格

    输出: {
        "style": "中大市值" | "中小盘" | "撕裂",
        "delta": 0.45,
        "stable": True/False (Delta < 0.8%),
        "cum_return_cy50_3d": 2.5,
        "cum_return_2000_3d": 1.8,
    }
    """
    result = {
        "style": "撕裂", "delta": 0, "stable": False,
        "cum_return_cy50_3d": 0, "cum_return_2000_3d": 0,
        "today_cy50": 0, "today_2000": 0,
    }

    # ── Tushare 缓存读取 ──
    cy50_code = "931643.CSI"   # 科创创业50
    csi2000_code = "399303.SZ"  # 国证2000 (代理中证2000)

    def _get_recent_return(code, days=3):
        """从缓存读近 N 日累计涨幅 (含今日)；严格校验最新日期与非 NaN。"""
        cache_file = INDEX_CACHE_DIR / f"{code}.csv"
        if not cache_file.exists():
            return None, None
        df = pd.read_csv(cache_file, dtype={"trade_date": str})
        df = df[df["trade_date"] <= trade_date].sort_values("trade_date")
        if len(df) < days + 1 or str(df["trade_date"].iloc[-1]) != str(trade_date):
            return None, None
        base_close = df["close"].iloc[-(days + 1)]
        last_close = df["close"].iloc[-1]
        if pd.isna(base_close) or pd.isna(last_close) or base_close <= 0:
            return None, None
        cum_ret = round((float(last_close) / float(base_close) - 1) * 100, 2)
        return cum_ret, float(last_close)

    def _get_today_pct(code):
        """从 Tushare 缓存读今日涨跌幅；缺失或 NaN 返回 None。"""
        cache_file = INDEX_CACHE_DIR / f"{code}.csv"
        if not cache_file.exists():
            return None
        df = pd.read_csv(cache_file, dtype={"trade_date": str})
        today = df[df["trade_date"] == trade_date]
        if today.empty or pd.isna(today["pct_chg"].iloc[0]):
            return None
        return float(today["pct_chg"].iloc[0])

    cum_cy50, _ = _get_recent_return(cy50_code, 3)
    cum_2000, _ = _get_recent_return(csi2000_code, 3)
    today_cy50 = _get_today_pct(cy50_code)
    today_2000 = _get_today_pct(csi2000_code)

    if today_cy50 is None or today_2000 is None:
        print(f"[RADAR] [WARN] 风格指数缓存缺失当日数据 ({trade_date})，标记为数据缺失")
        return {
            "style": "数据缺失", "delta": None, "stable": False,
            "cum_return_cy50_3d": cum_cy50 or 0.0,
            "cum_return_2000_3d": cum_2000 or 0.0,
            "today_cy50": round(today_cy50, 2) if today_cy50 is not None else 0.0,
            "today_2000": round(today_2000, 2) if today_2000 is not None else 0.0,
        }

    cum_cy50 = cum_cy50 if cum_cy50 is not None else 0.0
    cum_2000 = cum_2000 if cum_2000 is not None else 0.0

    result["cum_return_cy50_3d"] = cum_cy50
    result["cum_return_2000_3d"] = cum_2000
    result["today_cy50"] = round(today_cy50, 2)
    result["today_2000"] = round(today_2000, 2)

    # ── Delta 计算 ──
    delta = abs(today_cy50 - today_2000)
    result["delta"] = round(delta, 2)
    result["stable"] = delta < 0.8

    # ── 风格判定 ──
    if delta >= 2.0:
        result["style"] = "撕裂"
    elif cum_cy50 > cum_2000 + 1.0:
        result["style"] = "中大市值"
    elif cum_2000 > cum_cy50 + 1.0:
        result["style"] = "中小盘"
    elif today_cy50 > today_2000 + 0.5:
        result["style"] = "中大市值"
    elif today_2000 > today_cy50 + 0.5:
        result["style"] = "中小盘"
    else:
        result["style"] = "均衡"

    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  3e: 量价共振 — 两市成交额与 Ratio 计算
# ═══════════════════════════════════════════════════════════════════════════════

def _get_daily_amount(trade_date: str) -> float:
    """调用 Tushare daily_info 接口，获取当日两市合计成交额（亿元）。

    分别拉取上证市场(SH)和深证市场(SZ)的每日交易统计，
    提取 SH_MARKET 和 SZ_MARKET 的成交金额并求和。
    失败返回 0.0。
    """
    try:
        df_sh = pro.daily_info(
            exchange='SH', trade_date=trade_date,
            fields='trade_date,ts_code,amount'
        )
        time.sleep(TUSHARE_API_SLEEP)
        df_sz = pro.daily_info(
            exchange='SZ', trade_date=trade_date,
            fields='trade_date,ts_code,amount'
        )
    except Exception as e:
        print(f"[RADAR] daily_info 拉取失败 ({trade_date}): {e}")
        return 0.0

    if df_sh is None or df_sh.empty or df_sz is None or df_sz.empty:
        print(f"[RADAR] daily_info 返回空数据 ({trade_date})")
        return 0.0

    try:
        sh_amount = float(df_sh[df_sh['ts_code'] == 'SH_MARKET']['amount'].iloc[0])
        sz_amount = float(df_sz[df_sz['ts_code'] == 'SZ_MARKET']['amount'].iloc[0])
        total = sh_amount + sz_amount
        return total
    except (IndexError, KeyError, ValueError) as e:
        print(f"[RADAR] daily_info 数据解析失败 ({trade_date}): {e}")
        return 0.0


def _backfill_amount_history(conn, trade_date: str):
    """首次回填：拉取过去 ~100 个自然日（约 70 个交易日）的 daily_info，
    逐日计算 total_amount 并写入 market_macro_daily。

    仅在 DB 中 total_amount 历史不足 60 天时触发。
    """
    from datetime import datetime as dt, timedelta

    # 检查截止 trade_date 的已有数据量（防止补跑早期历史被未来记录误导）
    existing = conn.execute(
        "SELECT COUNT(*) FROM market_macro_daily WHERE date < ? AND total_amount IS NOT NULL",
        (trade_date,),
    ).fetchone()[0]
    if existing >= 60:
        print(f"[RADAR] total_amount 历史充足 ({existing} 天)，跳过回填")
        return

    print(f"[RADAR] total_amount 历史不足 ({existing} 天)，启动首次回填...")
    end_dt = dt.strptime(trade_date, "%Y%m%d")
    start_dt = end_dt - timedelta(days=120)

    # 获取 Tushare 交易日历
    try:
        trade_cal = pro.trade_cal(
            exchange='SSE',
            start_date=start_dt.strftime("%Y%m%d"),
            end_date=end_dt.strftime("%Y%m%d"),
            fields='cal_date,is_open'
        )
        if trade_cal is None or trade_cal.empty:
            print("[RADAR] 交易日历拉取失败，跳过回填")
            return
        trade_dates = sorted(
            trade_cal[trade_cal['is_open'] == 1]['cal_date'].tolist()
        )
    except Exception as e:
        print(f"[RADAR] 交易日历拉取异常: {e}，跳过回填")
        return

    # 逐日拉取 + 写入（跳过已存在的日期）
    existing_dates = set()
    for row in conn.execute(
        "SELECT date FROM market_macro_daily WHERE total_amount IS NOT NULL"
    ).fetchall():
        existing_dates.add(row[0])

    new_count = 0
    for d in trade_dates:
        if d in existing_dates:
            continue
        if d > trade_date:
            continue
        amount = _get_daily_amount(d)
        if amount <= 0:
            continue
        try:
            conn.execute(
                "INSERT INTO market_macro_daily (date, total_amount) "
                "VALUES (?, ?) ON CONFLICT(date) DO UPDATE SET total_amount = excluded.total_amount",
                (d, amount),
            )
            new_count += 1
            print(f"  [BACKFILL] {d}: total_amount={amount:.0f} 亿")
        except Exception as e:
            print(f"  [BACKFILL] {d} 写入失败: {e}")
        time.sleep(TUSHARE_API_SLEEP)

    conn.commit()
    print(f"[RADAR] 回填完成：新增 {new_count} 天")


def _compute_ratio(conn, trade_date: str, today_amount: float) -> float:
    """计算当日成交额与 SMA60 的比值。

    从 market_macro_daily 读取最近 60 个交易日的 total_amount，
    计算算术平均作为 SMA60。
    如果历史不足 60 天，触发回填后再试。
    返回 ratio = today_amount / SMA60，数据不足时返回 1.0（中性）。
    """
    rows = conn.execute(
        "SELECT total_amount FROM market_macro_daily "
        "WHERE date < ? AND total_amount IS NOT NULL "
        "ORDER BY date DESC LIMIT 60",
        (trade_date,),
    ).fetchall()

    if len(rows) < 60:
        print(f"[RADAR] SMA60 数据不足 ({len(rows)}/60)，触发回填...")
        _backfill_amount_history(conn, trade_date)
        # 回填后重读（严格取 trade_date 之前 60 个交易日，保证首次跑与重跑完全幂等）
        rows = conn.execute(
            "SELECT total_amount FROM market_macro_daily "
            "WHERE date < ? AND total_amount IS NOT NULL "
            "ORDER BY date DESC LIMIT 60",
            (trade_date,),
        ).fetchall()

    if len(rows) < 10:
        print(f"[RADAR] SMA60 仍不足 ({len(rows)} 天)，ratio 退守中性 1.0")
        return 1.0

    amounts = [r[0] for r in rows if r[0] is not None]
    if len(amounts) < 10:
        return 1.0

    sma60 = sum(amounts) / len(amounts)
    if sma60 <= 0:
        return 1.0

    ratio = today_amount / sma60
    return round(ratio, 4)


# ═══════════════════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════════════════

def run_market_radar(trade_date: str = None, dry_run: bool = False):
    """大盘趋势判定主流程。"""
    global TRADE_DATE, DRY_RUN
    if trade_date:
        TRADE_DATE = trade_date
    DRY_RUN = bool(dry_run)

    print(f"\n{'='*60}")
    print(f"AlphaRadar V1 — 大盘趋势  [{TRADE_DATE}]")
    if DRY_RUN:
        print("[DRY RUN] 干跑模式, 不写库")
    print(f"{'='*60}")

    # ── 交易日校验（防止单独运行时在非交易日产生脏数据）──
    try:
        cal = pro.trade_cal(exchange='SSE', start_date=TRADE_DATE, end_date=TRADE_DATE,
                            fields='cal_date,is_open')
        if cal is not None and not cal.empty and cal['is_open'].iloc[0] != 1:
            print(f"[SKIP] {TRADE_DATE} 非交易日（周末或节假日），不执行大盘趋势判定。")
            return None
    except Exception as e:
        print(f"[WARN] 交易日历查询失败: {e}，继续执行")

    conn = get_connection()
    try:
        # 1. 中证全指 MA 分析
        print("\n[RADAR] Step 1: 中证全指 MA 分析...")
        index_info = analyze_index_ma("000985.CSI")
        print(f"  收盘: {index_info['close']} | MA20: {index_info['ma20']} ({index_info['ma20_direction']})")
        print(f"  MA60: {index_info['ma60']} ({index_info['ma60_direction']})")
        print(f"  偏离MA20: {index_info['ma20_deviation']}% | MA20下方: {index_info['below_ma20_days']}天")

        # 2. 市场宽度
        print("\n[RADAR] Step 2: 市场宽度...")
        breadth = get_today_breadth(conn)
        count_250y_ma10 = get_count_250y_ma10(conn)
        width_50_ma10 = get_width_50_ma10(conn)
        print(f"  count_250y: {breadth['count_250y']} (MA10: {count_250y_ma10})")
        print(f"  width_50: {breadth['width_50']}% (MA10: {width_50_ma10})")

        # 2b. 两市成交额 & Ratio
        print("\n[RADAR] Step 2b: 两市成交额 & Ratio...")
        today_amount = _get_daily_amount(TRADE_DATE)
        if today_amount > 0:
            amount_ratio = _compute_ratio(conn, TRADE_DATE, today_amount)
        else:
            amount_ratio = 1.0
        print(f"  两市成交额: {today_amount:.0f} 亿 | ratio: {amount_ratio:.2f}")

        # 3. 宽度闸门判定
        print("\n[RADAR] Step 3: 宽度闸门...")
        gate = compute_breadth_gate(
            breadth["count_250y"], count_250y_ma10,
            breadth["width_50"], width_50_ma10,
            total_amount=today_amount,
            min_total_amount=GATE_MIN_TOTAL_AMOUNT,
        )
        leg_text = {
            "none": "双强且量能达标",
            "c250": "新高家数破MA10",
            "w50": "50日线占比破MA10",
            "both": "双弱",
            "amount": f"两市成交额不足{GATE_MIN_TOTAL_AMOUNT/10000:.1f}万亿",
            "insufficient": "宽度历史不足",
        }.get(gate["broken_leg"], gate["broken_leg"])
        print(f"  [*] 闸门: {gate['gate']} ({leg_text})")

        # width_50 极端值标记 (保留原安全阀思想, 仅作展示信息)
        width_50_extreme = ""
        if breadth["width_50"] >= 75:
            width_50_extreme = "高潮"
        elif breadth["width_50"] <= 30:
            width_50_extreme = "冰点"
        if width_50_extreme:
            print(f"  [*] width_50 极端: {width_50_extreme}")

        # 4. 风格 Delta
        print("\n[RADAR] Step 4: 风格 Delta...")
        style = compute_style_delta(TRADE_DATE)
        print(f"  风格: {style['style']}")
        print(f"  Delta: {style['delta']}% ({'稳定' if style['stable'] else '不稳定'})")
        print(f"  科创创业50 今日: {style['today_cy50']:+.2f}% | 3日: {style['cum_return_cy50_3d']:+.2f}%")
        print(f"  国证2000 今日: {style['today_2000']:+.2f}% | 3日: {style['cum_return_2000_3d']:+.2f}%")

        # 5. 写入 SQLite
        if not DRY_RUN:
            print("\n[RADAR] Step 5: 写入 SQLite...")
            macro_row = {
                "date": TRADE_DATE,
                "index_close": index_info["close"],
                "index_ma20": index_info["ma20"],
                "index_ma60": index_info["ma60"],
                "ma20_direction": index_info["ma20_direction"],
                "ma60_direction": index_info["ma60_direction"],
                "count_250y": breadth["count_250y"],
                "count_250y_ma10": count_250y_ma10,
                "width_50": breadth["width_50"],
                "total_amount": today_amount,
                "amount_ratio": amount_ratio,
                "breadth_gate": gate["gate"],
                "width_50_ma10": width_50_ma10,
                "style_delta": style["delta"],
                "style_direction": style["style"],
                "style_stable": 1 if style["stable"] else 0,
                "width_50_extreme": width_50_extreme,
            }
            upsert_market_macro_daily(conn, macro_row)
            conn.commit()
            print(f"  [OK] market_macro_daily 已写入 ({TRADE_DATE})")
        else:
            print("\n[RADAR] Step 5: [SKIP] 干跑模式不写库")

        # 汇总
        print(f"\n{'='*60}")
        print(f"[RADAR] 宽度闸门汇总:")
        gate_marker = "[OPEN]" if gate["gate"] == "OPEN" else "[CLOSED]"
        print(f"  {gate_marker} 闸门 {gate['gate']} — {leg_text}")
        print(f"  新高家数 {breadth['count_250y']}/MA10 {count_250y_ma10} | "
              f"50日线 {breadth['width_50']}%/MA10 {width_50_ma10}%")
        print(f"  风格: {style['style']} (Delta={style['delta']}%)")
        print(f"{'='*60}")

        return {
            "gate": gate,
            "style": style,
            "index_info": index_info,
            "breadth": breadth,
        }

    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    run_market_radar(dry_run=DRY_RUN)
