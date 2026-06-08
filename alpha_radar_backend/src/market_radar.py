"""
AlphaRadar V1 — 大盘红绿灯模块 (盘后火控雷达)
===================================================
从 SQLite market_breadth 读取今日市场宽度,
从 Tushare 缓存读取中证全指/双创50/中证2000 历史 → MA + Delta,
输出: 红绿灯状态 + 风格偏移 + 写入 SQLite market_macro_daily

状态矩阵 (6 种):
  绿灯-共振向上: MA20↑ + MA60↑ + count_250y > MA10 → 重拳出击 (100%)
  绿灯-良性轮动: MA20↑ + MA60↑ + count_250y <= MA10 → 防守主线 (50%)
  黄灯-恶性背离: MA20↑ + count_250y 暴跌 + width_50 极端 → 只持股不进攻 (30%)
  黄灯-局部抱团: MA20 flat + count_250y > 300 → 控仓游击 (30%)
  黄灯-全面退潮: MA20↓ + count_250y < 200 → 全面防守 (0%)
  红灯-关停交易: MA20↓ + MA60↓ + count_250y < 100 → 关停交易 (0%)

数据源: 纯 Tushare 盘后收盘数据
定时: 每日 17:00 由 pipeline.py 自动调度

用法:
    python market_radar.py              # 正常运行
    python market_radar.py --dry        # 干跑模式: 只打印不写库
"""

import sys
import json
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from db import get_connection, upsert_market_macro_daily
from data_fetcher import get_index_data, INDEX_CACHE_DIR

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
        df = get_index_data(index_code, "20220101", TRADE_DATE)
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
        "SELECT date, count_250y, width_50, valid_count, advance_count, decline_count "
        "FROM market_breadth WHERE date = ? "
        "ORDER BY date DESC LIMIT 1",
        (TRADE_DATE,),
    ).fetchone()

    if row:
        return {
            "date": row[0], "count_250y": row[1] or 0, "width_50": row[2] or 0,
            "valid_count": row[3] or 0, "advance": row[4] or 0, "decline": row[5] or 0,
        }

    # 降级: 取最新一条
    row = conn.execute(
        "SELECT date, count_250y, width_50, valid_count, advance_count, decline_count "
        "FROM market_breadth ORDER BY date DESC LIMIT 1"
    ).fetchone()

    if row:
        print(f"[RADAR] 今日({TRADE_DATE})宽度数据缺失, 降级使用 {row[0]} 数据")
        return {
            "date": row[0], "count_250y": row[1] or 0, "width_50": row[2] or 0,
            "valid_count": row[3] or 0, "advance": row[4] or 0, "decline": row[5] or 0,
        }

    print("[RADAR] 警告: market_breadth 表为空!")
    return {"date": TRADE_DATE, "count_250y": 0, "width_50": 0,
            "valid_count": 0, "advance": 0, "decline": 0}


def get_count_250y_ma10(conn, days: int = 10) -> float:
    """从 SQLite market_breadth 表读取近 N 天 count_250y 的 MA10。"""
    rows = conn.execute(
        "SELECT count_250y FROM market_breadth ORDER BY date DESC LIMIT ?",
        (days,),
    ).fetchall()

    if not rows:
        return 0

    values = [r[0] for r in rows if r[0] is not None]
    return round(sum(values) / len(values), 1) if values else 0


def get_width_50_history(conn, days: int = 20) -> list:
    """获取近 N 天 width_50 历史值。"""
    rows = conn.execute(
        "SELECT date, width_50 FROM market_breadth ORDER BY date DESC LIMIT ?",
        (days,),
    ).fetchall()
    return [{"date": r[0], "width_50": r[1] or 0} for r in rows]


# ═══════════════════════════════════════════════════════════════════════════════
#  3c: 红绿灯状态机
# ═══════════════════════════════════════════════════════════════════════════════

def compute_traffic_light(
    index_info: dict,
    breadth_today: dict,
    count_250y_ma10: float,
    width_50_history: list,
) -> dict:
    """
    红绿灯状态机, 输出:
    {
        "climate": "green" | "yellow" | "red",
        "momentum": "共振向上" | "良性轮动" | "恶性背离" | "局部抱团" | "全面退潮",
        "action": "重拳出击" | "防守主线" | "只持股不进攻" | "控仓游击" | "全面防守" | "关停交易",
        "max_position": 100 | 50 | 30 | 0,
        "width_50_extreme": "高潮" | "冰点" | None,
    }
    """
    ma20_dir = index_info.get("ma20_direction", "flat")
    ma60_dir = index_info.get("ma60_direction", "flat")
    count_250y = breadth_today.get("count_250y", 0)
    width_50 = breadth_today.get("width_50", 0)
    below_ma20_days = index_info.get("below_ma20_days", 0)

    # width_50 极端值检测
    width_50_extreme = None
    if width_50_history:
        recent_w50 = [h["width_50"] for h in width_50_history[:10]]
        if recent_w50:
            avg_w50 = sum(recent_w50) / len(recent_w50)
            if width_50 > avg_w50 * 1.5 and width_50 > 70:
                width_50_extreme = "高潮"
            elif width_50 < avg_w50 * 0.5 and width_50 < 30:
                width_50_extreme = "冰点"

    # ── 红灯: 关停交易 ──
    # MA20↓ + MA60↓ + count_250y < 100
    if ma20_dir == "down" and ma60_dir == "down" and count_250y < 100:
        return {
            "climate": "red",
            "momentum": "关停交易",
            "action": "关停交易",
            "max_position": 0,
            "width_50_extreme": width_50_extreme,
        }

    # ── 黄灯: 全面退潮 ──
    # MA20↓ + count_250y < 200
    if ma20_dir == "down" and count_250y < 200:
        return {
            "climate": "yellow",
            "momentum": "全面退潮",
            "action": "全面防守",
            "max_position": 0,
            "width_50_extreme": width_50_extreme,
        }

    # ── 黄灯: 恶性背离 ──
    # MA20↑ 但 count_250y 暴跌 (< MA10 * 0.6) 或 width_50 极端
    if ma20_dir == "up" and (
        (count_250y_ma10 > 0 and count_250y < count_250y_ma10 * 0.6)
        or width_50_extreme == "冰点"
    ):
        return {
            "climate": "yellow",
            "momentum": "恶性背离",
            "action": "只持股不进攻",
            "max_position": 30,
            "width_50_extreme": width_50_extreme,
        }

    # ── 黄灯: 局部抱团 ──
    # MA20 flat + count_250y > 300 (少数权重股撑场面)
    if ma20_dir == "flat" and count_250y > 300:
        return {
            "climate": "yellow",
            "momentum": "局部抱团",
            "action": "控仓游击",
            "max_position": 30,
            "width_50_extreme": width_50_extreme,
        }

    # ── 绿灯: 共振向上 ──
    # MA20↑ + MA60↑ + count_250y > MA10
    if ma20_dir == "up" and count_250y > count_250y_ma10:
        return {
            "climate": "green",
            "momentum": "共振向上",
            "action": "重拳出击",
            "max_position": 100,
            "width_50_extreme": width_50_extreme,
        }

    # ── 绿灯: 良性轮动 ──
    # MA20↑ + count_250y <= MA10 (但非暴跌)
    if ma20_dir in ("up", "flat"):
        return {
            "climate": "green",
            "momentum": "良性轮动",
            "action": "防守主线",
            "max_position": 50,
            "width_50_extreme": width_50_extreme,
        }

    # ── 兜底: 黄灯 ──
    return {
        "climate": "yellow",
        "momentum": "全面退潮",
        "action": "全面防守",
        "max_position": 0,
        "width_50_extreme": width_50_extreme,
    }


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
        """从缓存读近 N 日累计涨幅 (不含今日)。"""
        cache_file = INDEX_CACHE_DIR / f"{code}.csv"
        if not cache_file.exists():
            return 0, 0  # cum_return, last_close

        df = pd.read_csv(cache_file, dtype={"trade_date": str})
        df = df[df["trade_date"] < trade_date].sort_values("trade_date")
        if len(df) < days + 1:
            return 0, 0

        base_close = df["close"].iloc[-(days + 1)]
        last_close = df["close"].iloc[-1]
        cum_ret = round((last_close / base_close - 1) * 100, 2) if base_close > 0 else 0
        return cum_ret, last_close

    def _get_today_pct(code):
        """从 Tushare 缓存读今日涨跌幅。"""
        cache_file = INDEX_CACHE_DIR / f"{code}.csv"
        if not cache_file.exists():
            return 0
        df = pd.read_csv(cache_file, dtype={"trade_date": str})
        today = df[df["trade_date"] == trade_date]
        if today.empty:
            return 0
        return float(today["pct_chg"].iloc[0])

    cum_cy50, _ = _get_recent_return(cy50_code, 3)
    cum_2000, _ = _get_recent_return(csi2000_code, 3)

    result["cum_return_cy50_3d"] = cum_cy50
    result["cum_return_2000_3d"] = cum_2000

    # ── 今日涨跌幅 (Tushare 盘后缓存) ──
    today_cy50 = _get_today_pct(cy50_code)
    today_2000 = _get_today_pct(csi2000_code)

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
        result["style"] = "撕裂" if delta >= 1.5 else "均衡"

    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════════════════

def run_market_radar(trade_date: str = None, dry_run: bool = False):
    """大盘红绿灯主流程。"""
    if trade_date:
        global TRADE_DATE
        TRADE_DATE = trade_date
    if dry_run:
        global DRY_RUN
        DRY_RUN = True

    print(f"\n{'='*60}")
    print(f"AlphaRadar V1 — 大盘红绿灯  [{TRADE_DATE}]")
    if DRY_RUN:
        print("[DRY RUN] 干跑模式, 不写库")
    print(f"{'='*60}")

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
        width_history = get_width_50_history(conn)
        print(f"  count_250y: {breadth['count_250y']} (MA10: {count_250y_ma10})")
        print(f"  width_50: {breadth['width_50']}%")

        # 3. 红绿灯
        print("\n[RADAR] Step 3: 红绿灯状态机...")
        light = compute_traffic_light(index_info, breadth, count_250y_ma10, width_history)
        print(f"  ★ 气候: {light['climate'].upper()}")
        print(f"  ★ 动量: {light['momentum']}")
        print(f"  ★ 操作: {light['action']} (仓位上限: {light['max_position']}%)")
        if light.get("width_50_extreme"):
            print(f"  ★ width_50 极端: {light['width_50_extreme']}")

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
                "traffic_climate": light["climate"],
                "momentum_state": light["momentum"],
                "action_instruction": light["action"],
                "max_position_pct": light["max_position"],
                "style_delta": style["delta"],
                "style_direction": style["style"],
                "style_stable": 1 if style["stable"] else 0,
                "width_50_extreme": light.get("width_50_extreme", ""),
            }
            upsert_market_macro_daily(conn, macro_row)
            conn.commit()
            print(f"  [OK] market_macro_daily 已写入 ({TRADE_DATE})")
        else:
            print("\n[RADAR] Step 5: [SKIP] 干跑模式不写库")

        # 汇总
        print(f"\n{'='*60}")
        print(f"[RADAR] 红绿灯汇总:")
        print(f"  {'🟢' if light['climate']=='green' else '🟡' if light['climate']=='yellow' else '🔴'} "
              f"{light['climate'].upper()} — {light['momentum']} — {light['action']}")
        print(f"  风格: {style['style']} (Delta={style['delta']}%)")
        print(f"{'='*60}")

        return {
            "traffic_light": light,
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
