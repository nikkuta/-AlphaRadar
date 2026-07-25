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
    """读取大盘上下文：闸门、宽度、指数。"""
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
    finally:
        conn.close()

    result = {"macro": None, "breadth": None}
    if macro:
        result["macro"] = dict(zip(macro_cols, macro))
    if breadth:
        result["breadth"] = dict(zip(breadth_cols, breadth))
    return result


def get_top_100_and_themes(date: str) -> dict:
    """读取主线数据：TOP100 和 AI 聚类。"""
    conn = get_connection()
    try:
        top100 = conn.execute(
            "SELECT ts_code, name, amount, pct_chg FROM top_100_history WHERE date = ? ORDER BY amount DESC LIMIT 50",
            (date,),
        ).fetchall()
        themes = conn.execute(
            "SELECT theme_clusters FROM ai_radar_reports WHERE date = ?",
            (date,),
        ).fetchone()
    finally:
        conn.close()

    clusters = []
    if themes and themes[0]:
        try:
            clusters = json.loads(themes[0])
        except Exception:
            clusters = []

    return {
        "top100": [{"ts_code": r[0], "name": r[1], "amount": r[2], "pct_chg": r[3]} for r in top100],
        "theme_clusters": clusters,
    }


def get_breakout_signals(date: str) -> list:
    """读取选股信号：突破信号 + MA10 黄金坑信号。"""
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
    finally:
        conn.close()

    return [
        {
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
        for r in rows
    ]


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


def lookup_concept(name: str) -> dict | None:
    """根据概念名称模糊匹配同花顺概念指数代码。

    返回: {"ts_code": str, "name": str} 或 None
    """
    pro = _get_tushare_pro()
    if pro is None:
        return None

    try:
        df = pro.ths_index(type="N")
        # 先精确包含匹配
        matched = df[df["name"].str.contains(name, na=False, regex=False)]
        if len(matched) > 0:
            # 优先选包含且名称最短的（最贴近）
            best = matched.iloc[matched["name"].str.len().argmin()]
            return {"ts_code": best["ts_code"], "name": best["name"]}
        return None
    except Exception as e:
        print(f"[AGENT-TOOLS] [WARN] 概念查询失败({name}): {e}")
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


def get_recent_dates(date: str, days: int = 5) -> list:
    """获取 date 之前 days 个自然日的日期字符串列表（YYYYMMDD）。"""
    d = datetime.strptime(date, "%Y%m%d")
    return [(d - timedelta(days=i)).strftime("%Y%m%d") for i in range(days - 1, -1, -1)]
