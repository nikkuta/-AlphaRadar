"""
AlphaRadar Daily Briefing Agent — 工具封装模块
================================================
为 Agent 提供读取系统已有数据和按需调用 Tushare 概念工具的能力。
"""

import sys
import json
from pathlib import Path
from datetime import datetime, timedelta

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection


# ═══════════════════════════════════════════════════════════════════════════════
#  系统已有数据读取
# ═══════════════════════════════════════════════════════════════════════════════

def get_market_context(date: str) -> dict:
    """读取大盘上下文：闸门、宽度、成交额、指数。

    V2.0 增补：两市成交额及其 MA10、中证全指收盘/涨跌幅/MA10。
    """
    conn = get_connection()
    try:
        macro_cols = [d[1] for d in conn.execute("PRAGMA table_info(market_macro_daily)").fetchall()]
        breadth_cols = [d[1] for d in conn.execute("PRAGMA table_info(market_breadth)").fetchall()]

        macro = conn.execute(
            "SELECT * FROM market_macro_daily WHERE date = ?",
            (date,),
        ).fetchone()
        breadth = conn.execute(
            "SELECT * FROM market_breadth WHERE date = ?",
            (date,),
        ).fetchone()

        # 两市成交额 MA10：用 market_macro_daily 历史 total_amount 现算
        amount_rows = conn.execute(
            "SELECT total_amount FROM market_macro_daily "
            "WHERE date <= ? AND total_amount IS NOT NULL "
            "ORDER BY date DESC LIMIT 10",
            (date,),
        ).fetchall()
        # 中证全指收盘/涨跌幅（index_summary 000985.CSI）
        csi = conn.execute(
            "SELECT close, pct_chg FROM index_summary WHERE date = ? AND ts_code = '000985.CSI'",
            (date,),
        ).fetchone()
    finally:
        conn.close()

    result = {"macro": None, "breadth": None}
    if macro:
        m = dict(zip(macro_cols, macro))
        amounts = [r[0] for r in amount_rows if r[0]]
        m["total_amount_ma10"] = round(sum(amounts) / len(amounts), 2) if amounts else None
        if csi:
            m["index_close"] = csi[0]
            m["index_pct_chg"] = csi[1]
        m["index_ma10"] = _compute_index_ma10(date)
        result["macro"] = m
    if breadth:
        result["breadth"] = dict(zip(breadth_cols, breadth))
    return result


def _compute_index_ma10(date: str) -> float | None:
    """用指数日线缓存计算中证全指 MA10（收盘价的 10 日均值）。"""
    csv_path = _PROJECT_ROOT / "cache" / "index_daily" / "000985.CSI.csv"
    if not csv_path.exists():
        return None
    try:
        import pandas as pd
        df = pd.read_csv(csv_path, dtype={"trade_date": str})
        df = df[df["trade_date"] <= date].sort_values("trade_date")
        closes = df["close"].tail(10)
        if closes.empty:
            return None
        return round(float(closes.mean()), 2)
    except Exception as e:
        print(f"[AGENT-TOOLS] [WARN] 指数 MA10 计算失败: {e}")
        return None


def get_top_100_and_themes(date: str) -> dict:
    """读取主线数据：完整聚类结果 + AI 市场总结。

    V2.0：与前端战情室展示一致，包含每个簇的名称、类型、核心逻辑、
    簇内股票名单及涨幅；不再提供成交额股票列表。
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT theme_clusters, market_summary FROM ai_radar_reports WHERE date = ?",
            (date,),
        ).fetchone()
    finally:
        conn.close()

    clusters = []
    market_summary = ""
    if row:
        if row[0]:
            try:
                clusters = json.loads(row[0])
            except Exception:
                clusters = []
        market_summary = row[1] or ""

    return {
        "theme_clusters": clusters,
        "market_summary": market_summary,
    }


def get_breakout_signals(date: str) -> dict:
    """读取选股信号，按策略分两组。

    返回:
        {
          "breakout": [突破信号（MomentumCoarseFilter）：代码/名称/涨幅/行业/概念],
          "golden_pit": [MA10 黄金坑信号：代码/名称/涨幅/MA10比值/旗杆涨幅/量比],
          "all": [全部信号（供概念验证等内部使用）],
        }
    """
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT ts_code, name, industry, close, pct_chg, strategy,
                   pattern_stage, confidence_score,
                   flagpole_gain, ma10_ratio, vol_ratio_to_ma5
            FROM signals
            WHERE date = ?
            ORDER BY confidence_score DESC
            """,
            (date,),
        ).fetchall()

        # 突破组关联概念标签（stock_concept_tags 为快照表，无日期列）
        tag_rows = conn.execute(
            "SELECT ts_code, tag FROM stock_concept_tags"
        ).fetchall()
    finally:
        conn.close()

    tag_map = {}
    for ts_code, tag in tag_rows:
        if ts_code and tag:
            tag_map.setdefault(ts_code, []).append(tag)

    breakout = []
    golden_pit = []
    all_signals = []
    for r in rows:
        item = {
            "ts_code": r[0],
            "name": r[1],
            "industry": r[2],
            "close": r[3],
            "pct_chg": r[4],
            "strategy": r[5],
            "pattern_stage": r[6],
            "confidence_score": r[7],
            "flagpole_gain": r[8],
            "ma10_ratio": r[9],
            "vol_ratio_to_ma5": r[10],
        }
        all_signals.append(item)
        if r[5] == "MomentumCoarseFilter":
            item["concepts"] = tag_map.get(r[0], [])
            breakout.append(item)
        elif r[5] == "ma10_golden_pit":
            golden_pit.append(item)

    return {"breakout": breakout, "golden_pit": golden_pit, "all": all_signals}


def get_signal_pool_summary(date: str) -> str:
    """读取信号池 AI 总结文本。"""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT summary FROM signal_pool_summaries WHERE date = ?",
            (date,),
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row and row[0] else ""


def get_essay_digest(date: str) -> dict | None:
    """读取小作文分析 Agent 的结构化摘要。"""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT total_essays, digest_json FROM essay_daily_digest WHERE date = ?",
            (date,),
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[1]:
        return None
    try:
        digest = json.loads(row[1])
        digest["total_essays"] = row[0]
        return digest
    except Exception:
        return None


def get_xueqiu_summaries(date: str) -> list:
    """读取 6 位大 V 当日摘要。

    兼容两种日期格式：xueqiu_summaries 表实际存储为 '2026-07-24'，
    但调用方传入可能为 '20260724'，需要同时尝试两种格式。
    """
    conn = get_connection()
    # 标准化为 YYYY-MM-DD
    if len(date) == 8 and date.isdigit():
        date_alt = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    else:
        date_alt = date.replace("-", "")
    try:
        rows = conn.execute(
            """
            SELECT user_id, user_name, summary, key_points, mentions_stocks,
                   mentions_sectors, action_signals, post_count
            FROM xueqiu_summaries
            WHERE date IN (?, ?)
            """,
            (date, date_alt),
        ).fetchall()
    finally:
        conn.close()

    result = []
    for r in rows:
        key_points = []
        stocks = []
        sectors = []
        actions = []
        try:
            key_points = json.loads(r[3]) if r[3] else []
        except Exception:
            pass
        try:
            stocks = json.loads(r[4]) if r[4] else []
        except Exception:
            pass
        try:
            sectors = json.loads(r[5]) if r[5] else []
        except Exception:
            pass
        try:
            actions = json.loads(r[6]) if r[6] else []
        except Exception:
            pass

        result.append({
            "user_id": r[0],
            "user_name": r[1],
            "summary": r[2],
            "key_points": key_points,
            "mentions_stocks": stocks,
            "mentions_sectors": sectors,
            "action_signals": actions,
            "post_count": r[7],
        })
    return result


def get_all_essays(date: str) -> list:
    """读取当日全量小作文。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT essay_id, source, content, raw_text, created_at FROM feishu_essays WHERE date = ?",
            (date,),
        ).fetchall()
    finally:
        conn.close()

    return [
        {"essay_id": r[0], "source": r[1], "content": r[2], "raw_text": r[3], "created_at": r[4]}
        for r in rows
    ]


# ═══════════════════════════════════════════════════════════════════════════════
#  Tushare 概念工具（按需调用）
# ═══════════════════════════════════════════════════════════════════════════════

_tushare_pro = None
_ths_concept_cache = None   # 同花顺概念指数列表缓存（type='N'）
_ths_industry_cache = None  # 同花顺行业指数列表缓存（type='I'）


def _get_tushare_pro():
    """延迟初始化 Tushare pro_api。"""
    global _tushare_pro
    if _tushare_pro is not None:
        return _tushare_pro

    try:
        import tushare as ts
        from config.settings import TUSHARE_TOKEN
        _tushare_pro = ts.pro_api(TUSHARE_TOKEN)
        return _tushare_pro
    except Exception as e:
        print(f"[AGENT-TOOLS] [WARN] Tushare 初始化失败: {e}")
        return None


def _get_ths_index(index_type: str):
    """获取同花顺指数列表（带进程内缓存）。index_type: 'N'=概念, 'I'=行业。"""
    global _ths_concept_cache, _ths_industry_cache
    pro = _get_tushare_pro()
    if pro is None:
        return None
    try:
        if index_type == "N":
            if _ths_concept_cache is None:
                _ths_concept_cache = pro.ths_index(type="N")
            return _ths_concept_cache
        if _ths_industry_cache is None:
            _ths_industry_cache = pro.ths_index(type="I")
        return _ths_industry_cache
    except Exception as e:
        print(f"[AGENT-TOOLS] [WARN] 同花顺指数列表获取失败({index_type}): {e}")
        return None


def lookup_concept(name: str) -> dict | None:
    """直接匹配：名称包含 name 的同花顺指数（先概念后行业，取名称最短者）。

    返回: {"ts_code": str, "name": str, "index_type": "concept"|"industry"} 或 None
    """
    for index_type, label in (("N", "concept"), ("I", "industry")):
        df = _get_ths_index(index_type)
        if df is None:
            continue
        matched = df[df["name"].str.contains(name, na=False, regex=False)]
        if len(matched) > 0:
            best = matched.iloc[matched["name"].str.len().argmin()]
            return {"ts_code": best["ts_code"], "name": best["name"], "index_type": label}
    return None


def _theme_name_candidates(theme_name: str) -> list:
    """为主题名生成概念匹配候选（按优先级排序）。

    LLM 归纳的主题名常带状态词或组合词（如「AI算力硬件退潮」「PCB与mSAP扩产」），
    直接全名匹配同花顺概念指数会失败。依次尝试：
      1. 原始全名
      2. 去掉状态词后的名称
      3. 按分隔符（与 / 、 / 和 / 空格 / 斜杠）拆分后的各部分（去状态词）
    """
    stop_words = [
        "退潮", "回调", "异军突起", "持续发酵", "发酵", "新出现", "走强", "走弱",
        "崛起", "爆发", "扩产", "上市", "传闻", "动态", "集体", "持续", "板块",
        "概念", "主题", "方向", "异动", "升温", "降温", "回落", "反弹", "股",
    ]
    candidates = [theme_name]

    cleaned = theme_name
    for w in stop_words:
        cleaned = cleaned.replace(w, "")
    cleaned = cleaned.strip()
    if cleaned and cleaned != theme_name:
        candidates.append(cleaned)

    import re
    parts = re.split(r"[与和、/／\s]+", cleaned)
    for p in parts:
        p = p.strip()
        if p and p not in candidates:
            candidates.append(p)

    # 长的优先（更具体），去重
    seen = set()
    result = []
    for c in sorted(candidates, key=len, reverse=True):
        if c and c not in seen:
            seen.add(c)
            result.append(c)
    return result


def fuzzy_lookup_concept(name: str) -> dict | None:
    """增强版概念/行业指数匹配（大V观点验证与板块强度共用）。

    匹配顺序：
      1. 主题名清洗候选逐个直接匹配（先概念指数，后行业指数）
      2. 兜底：候选名 ≤4 字时，单字行业指数反向匹配（如「锂矿」→ 行业「锂」）
    """
    for candidate in _theme_name_candidates(name):
        hit = lookup_concept(candidate)
        if hit:
            return hit

    # 单字行业反向兜底
    df = _get_ths_index("I")
    if df is not None:
        for candidate in _theme_name_candidates(name):
            if len(candidate) > 4:
                continue
            matched = df[df["name"].apply(
                lambda n: isinstance(n, str) and len(n) == 1 and n in candidate
            )]
            if len(matched) > 0:
                best = matched.iloc[0]
                return {"ts_code": best["ts_code"], "name": best["name"], "index_type": "industry"}
    return None


def get_concept_daily(ts_code: str, start_date: str, end_date: str) -> list:
    """查询概念指数日线数据。"""
    pro = _get_tushare_pro()
    if pro is None:
        return []

    try:
        df = pro.ths_daily(ts_code=ts_code, start_date=start_date, end_date=end_date)
        return df.to_dict("records")
    except Exception as e:
        print(f"[AGENT-TOOLS] [WARN] 概念指数日线查询失败({ts_code}): {e}")
        return []


def get_concept_members(ts_code: str) -> list:
    """查询概念成分股。"""
    pro = _get_tushare_pro()
    if pro is None:
        return []

    try:
        df = pro.ths_member(ts_code=ts_code)
        return df.to_dict("records")
    except Exception as e:
        print(f"[AGENT-TOOLS] [WARN] 概念成分股查询失败({ts_code}): {e}")
        return []


def _calc_breadth_stats(rows: list) -> dict:
    """由成分股日线窗口数据计算板块广度（纯函数，便于测试）。

    rows: [{ts_code, today_close, prev_close, high_20_prev}]，每只成分股一行
    返回: {"member_count", "up_ratio"(0~1 上涨家数占比), "new_high_20"(创20日新高家数)}
    """
    member_count = len(rows)
    if member_count == 0:
        return {"member_count": 0, "up_ratio": 0.0, "new_high_20": 0}
    up = sum(1 for r in rows
             if r.get("today_close") is not None and r.get("prev_close") is not None
             and r["today_close"] > r["prev_close"])
    new_high = sum(1 for r in rows
                   if r.get("today_close") is not None and r.get("high_20_prev") is not None
                   and r["today_close"] >= r["high_20_prev"])
    return {
        "member_count": member_count,
        "up_ratio": round(up / member_count, 4),
        "new_high_20": new_high,
    }


def get_concept_breadth(member_codes: list, date: str, max_members: int = 60) -> dict:
    """计算概念成分股的板块广度（确定性数据，供观点验证）。

    member_codes: 成分股代码列表（任意后缀格式，函数内统一处理）
    date: 交易日 YYYYMMDD
    返回: {"member_count": 成分股数, "up_ratio": 当日上涨家数占比(0~1),
           "new_high_20": 当日收盘创近20日新高的家数}
    """
    codes = [str(c).split(".")[0] for c in member_codes if c][:max_members]
    if not codes:
        return {"member_count": 0, "up_ratio": 0.0, "new_high_20": 0}

    placeholders = ",".join("?" for _ in codes)
    conn = get_connection()
    try:
        rows = conn.execute(
            f"""
            WITH ranked AS (
                SELECT ts_code, date, close, high,
                       ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY date DESC) AS rn
                FROM daily_indicators
                WHERE date <= ? AND substr(ts_code, 1, 6) IN ({placeholders})
            )
            SELECT ts_code,
                   MAX(CASE WHEN rn = 1 THEN close END) AS today_close,
                   MAX(CASE WHEN rn = 2 THEN close END) AS prev_close,
                   MAX(CASE WHEN rn BETWEEN 2 AND 20 THEN high END) AS high_20_prev
            FROM ranked
            WHERE rn <= 20
            GROUP BY ts_code
            """,
            [date, *codes],
        ).fetchall()
    finally:
        conn.close()

    stats = _calc_breadth_stats([
        {"ts_code": r[0], "today_close": r[1], "prev_close": r[2], "high_20_prev": r[3]}
        for r in rows
    ])
    return stats


def get_recent_dates(date: str, days: int = 5) -> list:
    """获取 date 之前 days 个自然日的日期字符串列表（YYYYMMDD）。"""
    d = datetime.strptime(date, "%Y%m%d")
    return [(d - timedelta(days=i)).strftime("%Y%m%d") for i in range(days - 1, -1, -1)]
