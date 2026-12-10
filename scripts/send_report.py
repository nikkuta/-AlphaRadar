"""
AlphaRadar V3.16 — 飞书每日复盘推送
==========================================
从 SQLite 读取指定日期数据，组装成 4 条飞书卡片消息推送。

用法:
    python scripts/send_report.py 20260820
    python scripts/send_report.py 20260820 --dry   # 只打印不发送
"""

import sys
import json
import argparse
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config.settings  # noqa: F401, E402  确保独立运行时加载 config/.env
from core.db import get_connection, init_db, load_recent_theme_stock_map  # noqa: E402
from core.notify import send_daily_report  # noqa: E402
from radar.gate_logic import compute_freezing_point_alert  # noqa: E402


# ═══════════════════════════════════════════════════════════════════════════════
#  数据读取
# ═══════════════════════════════════════════════════════════════════════════════

def _read_macro(conn, date: str) -> dict | None:
    row = conn.execute("SELECT * FROM market_macro_daily WHERE date = ?", (date,)).fetchone()
    if not row:
        return None
    cols = [d[1] for d in conn.execute("PRAGMA table_info(market_macro_daily)").fetchall()]
    return dict(zip(cols, row))


def _read_prev_macro(conn, date: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM market_macro_daily "
        "WHERE date < ? AND (breadth_gate IS NOT NULL OR index_close IS NOT NULL) "
        "ORDER BY date DESC LIMIT 1",
        (date,)
    ).fetchone()
    if not row:
        return None
    cols = [d[1] for d in conn.execute("PRAGMA table_info(market_macro_daily)").fetchall()]
    return dict(zip(cols, row))


def _read_recent_widths(conn, date: str, limit: int = 5) -> list[float]:
    rows = conn.execute(
        "SELECT width_50 FROM market_breadth WHERE date <= ? AND width_50 IS NOT NULL "
        "ORDER BY date DESC LIMIT ?",
        (date, limit),
    ).fetchall()
    return [float(r[0]) for r in reversed(rows)]


_INDEX_DISPLAY_ORDER = {
    "000985.CSI": 0,  # 中证全指
    "000001.SH": 1,   # 上证指数
    "399006.SZ": 2,   # 创业板指
    "000688.SH": 3,   # 科创50
    "399303.SZ": 4,   # 国证2000
    "931643.CSI": 5,  # 科创创业50
}


def _read_indices(conn, date: str) -> list:
    rows = conn.execute(
        "SELECT ts_code, name, close, pct_chg FROM index_summary WHERE date = ?",
        (date,)
    ).fetchall()
    items = [{"ts_code": r[0], "name": r[1], "close": r[2], "pct_chg": r[3]} for r in rows]
    items.sort(key=lambda x: _INDEX_DISPLAY_ORDER.get(x["ts_code"], 99))
    return items


def _read_ai_radar(conn, date: str) -> dict:
    row = conn.execute(
        "SELECT market_summary, theme_clusters FROM ai_radar_reports WHERE date = ?",
        (date,)
    ).fetchone()
    if not row:
        return {"market_summary": "AI 总结暂未生成", "theme_clusters": None}
    return {"market_summary": row[0] or "AI 总结暂未生成", "theme_clusters": row[1]}


def _read_signal_pool_summary(conn, date: str) -> str:
    row = conn.execute("SELECT summary FROM signal_pool_summaries WHERE date = ?", (date,)).fetchone()
    return row[0] if row else "信号池 AI 总结暂未生成"


def _read_signals(
    conn,
    date: str,
    strategy: str = "MomentumCoarseFilter",
    limit: int = 15,
    theme_map: dict | None = None,
) -> list:
    rows = conn.execute(
        "SELECT ts_code, name, industry, close, pct_chg, amount, strategy, "
        "       flagpole_gain, ma10_ratio, vol_ratio_to_ma5, scoring_json "
        "FROM signals WHERE date = ? AND strategy = ? AND is_hidden = 0 "
        "ORDER BY amount DESC",
        (date, strategy),
    ).fetchall()
    cols = ["ts_code", "name", "industry", "close", "pct_chg", "amount", "strategy",
            "flagpole_gain", "ma10_ratio", "vol_ratio_to_ma5", "scoring_json"]
    items = [dict(zip(cols, r)) for r in rows]
    # 与 Web 端保持一致：先按近 3 日主线优先级排序（真主线 > 雷达 > 其余），再按成交额/旗杆涨幅降序，最后截断
    if theme_map:
        def _sort_key(s):
            code6 = str(s.get("ts_code") or "").split(".")[0]
            tm = theme_map.get(code6)
            tier = 0 if (tm and tm.get("is_main_theme")) else (1 if tm else 2)
            secondary = -(float(s.get("flagpole_gain") or 0)) if strategy == "ma10_golden_pit" else -(float(s.get("amount") or 0))
            return (tier, secondary)
        items.sort(key=_sort_key)
    elif strategy == "ma10_golden_pit":
        items.sort(key=lambda s: -(float(s.get("flagpole_gain") or 0)))
    return items[:limit]


def _count_signals(conn, date: str, strategy: str = "MomentumCoarseFilter") -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM signals WHERE date = ? AND strategy = ? AND is_hidden = 0",
        (date, strategy)
    ).fetchone()
    return row[0] if row else 0


def _read_xueqiu_summaries(conn, date: str) -> list:
    # xueqiu_summaries.date 存储为 YYYY-MM-DD，兼容传入 YYYYMMDD
    iso_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 and date.isdigit() else date
    rows = conn.execute(
        "SELECT user_name, summary, key_points, post_count "
        "FROM xueqiu_summaries WHERE date IN (?, ?) ORDER BY user_name",
        (iso_date, date)
    ).fetchall()
    return [
        {
            "user_name": r[0],
            "summary": r[1] or "",
            "key_points": json.loads(r[2]) if r[2] else [],
            "post_count": r[3] or 0,
        }
        for r in rows
    ]


# ═══════════════════════════════════════════════════════════════════════════════
#  消息组装
# ═══════════════════════════════════════════════════════════════════════════════

def _format_number(num: float | int | None, decimals: int = 0) -> str:
    if num is None:
        return "—"
    if isinstance(num, float):
        return f"{num:.{decimals}f}"
    return str(num)


def _format_amount(amount_yi: float | None) -> str:
    """将成交额（亿）格式化为万亿/亿字符串。"""
    if amount_yi is None:
        return "—"
    if amount_yi >= 10000:
        return f"{amount_yi / 10000:.2f}万亿"
    return f"{amount_yi:.0f}亿"


def _build_market_section(
    date: str,
    macro: dict | None,
    prev_macro: dict | None,
    indices: list,
    freezing_alert: dict | None = None,
) -> str:
    if not macro:
        return "今日无大盘数据"

    gate = macro.get("breadth_gate") or "—"
    c250 = macro.get("count_250y")
    c250ma = macro.get("count_250y_ma10")
    w50 = macro.get("width_50")
    w50ma = macro.get("width_50_ma10")
    amount = macro.get("total_amount")
    style_dir = macro.get("style_direction", "—")
    style_stable = "稳定" if macro.get("style_stable") == 1 else "波动"

    prev_c250 = prev_macro.get("count_250y") if prev_macro else None
    prev_w50 = prev_macro.get("width_50") if prev_macro else None
    prev_amount = prev_macro.get("total_amount") if prev_macro else None

    def _arrow(cur, prev):
        if cur is None or prev is None:
            return ""
        if cur > prev:
            return " ↑"
        if cur < prev:
            return " ↓"
        return " →"

    idx_lines = []
    for idx in indices:
        close_v = idx.get("close")
        pct_v = idx.get("pct_chg")
        close_str = f"{float(close_v):.2f}" if close_v is not None else "—"
        if pct_v is not None:
            pct_f = float(pct_v)
            sign = "+" if pct_f >= 0 else ""
            pct_str = f"{sign}{pct_f:.2f}%"
        else:
            pct_str = "—"
        idx_lines.append(f"{idx.get('name', '—')} {close_str} {pct_str}")
    idx_text = " | ".join(idx_lines[:4]) if idx_lines else "—"

    freeze_line = ""
    if freezing_alert and freezing_alert.get("active"):
        freeze_line = f"\n**观察提示**: [{freezing_alert['label']}] {freezing_alert['hint']}"

    return f"""**闸门状态**: {gate}{freeze_line}

**新高家数**: {_format_number(c250)} 只 (昨日 {_format_number(prev_c250)}, MA10 {_format_number(c250ma)}){_arrow(c250, prev_c250)}
**50日线上**: {_format_number(w50, 1)}% (昨日 {_format_number(prev_w50, 1)}%, MA10 {_format_number(w50ma, 1)}%){_arrow(w50, prev_w50)}
**成交额**: {_format_amount(amount)} (昨日 {_format_amount(prev_amount)}){_arrow(amount, prev_amount)}
**风格**: {style_dir} ({style_stable})

**指数速览**
{idx_text}"""


def _build_theme_section(date: str, ai_radar: dict) -> str:
    summary = ai_radar.get("market_summary", "AI 总结暂未生成")
    clusters_text = ai_radar.get("theme_clusters")

    if not clusters_text:
        return f"""**AI 市场总结**
{summary}

**主线雷达**: 今日无聚类数据"""

    try:
        clusters = json.loads(clusters_text) if isinstance(clusters_text, str) else clusters_text
        if isinstance(clusters, dict):
            clusters = clusters.get("clusters", [])
    except Exception:
        clusters = []

    if not clusters:
        return f"""**AI 市场总结**
{summary}

**主线雷达**: 今日无聚类数据"""

    cluster_blocks = []
    for c in clusters[:6]:
        ctype = c.get("cluster_type", "—")
        name = c.get("cluster_name") or c.get("name") or "—"
        core_logic = (c.get("core_logic") or "").strip()
        stocks = c.get("stocks") or []
        stock_names = []
        stock_tags = []
        for s in stocks[:5]:
            if isinstance(s, dict):
                s_name = s.get("name", "")
                s_code = s.get("code", "")
                pct_v = s.get("pct_chg")
                pct_part = f" {float(pct_v):+.1f}%" if pct_v is not None else ""
                stock_names.append(f"{s_name}({s_code}){pct_part}")
                for t in (s.get("tags") or []):
                    if t and t not in stock_tags:
                        stock_tags.append(str(t))
            else:
                stock_names.append(str(s))
        tags = c.get("tags") or stock_tags

        block = f"**[{ctype}] {name}**\n"
        if core_logic:
            block += f"逻辑: {core_logic}\n"
        if stock_names:
            block += "  ".join(stock_names) + "\n"
        if tags:
            block += f"标签: {', '.join(tags[:4])}"
        cluster_blocks.append(block.rstrip())

    clusters_md = "\n\n".join(cluster_blocks)

    return f"""**AI 市场总结**
{summary}

**主线雷达**
{clusters_md}"""


def _build_signals_section(date: str, signals: list, ma10_signals: list,
                            total_signals: int, total_ma10: int,
                            signal_pool_summary: str,
                            theme_map: dict | None = None) -> str:
    summary_text = signal_pool_summary
    theme_map = theme_map or {}

    def _theme_badge(ts_code: str) -> str:
        code6 = str(ts_code or "").split(".")[0]
        tm = theme_map.get(code6)
        if not tm:
            return ""
        tag = "主线" if tm.get("is_main_theme") else "雷达"
        return f" [{tag}:{tm['cluster_name']}]"

    signal_lines = []
    for i, s in enumerate(signals, 1):
        concepts = ""
        if s.get("scoring_json"):
            try:
                sj = json.loads(s["scoring_json"]) if isinstance(s["scoring_json"], str) else s["scoring_json"]
                raw_text = (sj.get("scoring_engine") or {}).get("ai_concepts_text") or ""
                if raw_text:
                    # concept_only.py 使用 " / " 拼接，兼容旧逗号格式
                    parts = [p.strip() for p in raw_text.replace(" / ", ",").split(",") if p.strip()]
                    concepts = " / ".join(parts[:3])
            except Exception:
                pass
        pct_v = s.get("pct_chg")
        pct_str = f"{float(pct_v):+.2f}%" if pct_v is not None else "—"
        signal_lines.append(
            f"{i}. {s['ts_code']} {s['name']} {pct_str}{_theme_badge(s['ts_code'])} | {s.get('industry') or '—'} | {concepts or '—'}"
        )

    signals_text = "\n".join(signal_lines) if signal_lines else "今日无信号"
    if total_signals > len(signals):
        signals_text += f"\n...等 {total_signals} 只，详见本地 Web"

    ma10_lines = []
    for i, s in enumerate(ma10_signals, 1):
        pct_v = s.get("pct_chg")
        pct_str = f"{float(pct_v):+.2f}%" if pct_v is not None else "—"
        ma10_r = s.get("ma10_ratio")
        fg = s.get("flagpole_gain")
        vr = s.get("vol_ratio_to_ma5")
        badge = _theme_badge(s["ts_code"])
        ma10_lines.append(
            f"{i}. {s['ts_code']} {s['name']} {pct_str}{badge} | "
            f"MA10比值 {float(ma10_r):.2f} | 旗杆 {float(fg):.1f}% | "
            f"量比 {float(vr):.2f}"
            if (ma10_r is not None and fg is not None and vr is not None)
            else f"{i}. {s['ts_code']} {s['name']} {pct_str}{badge}"
        )
    ma10_text = "\n".join(ma10_lines) if ma10_lines else "今日无 MA10 黄金坑候选"
    if total_ma10 > len(ma10_signals):
        ma10_text += f"\n...等 {total_ma10} 只，详见本地 Web"

    return f"""**信号池 AI 总结**
{summary_text}

**选股信号({total_signals}只)**
{signals_text}

**MA10 黄金坑候选({total_ma10}只)**
{ma10_text}"""


def _build_xueqiu_section(date: str, summaries: list) -> str:
    if not summaries:
        return "今日无大V摘要数据"

    blocks = []
    for s in summaries:
        points = "\n".join(f"- {p}" for p in s.get("key_points", []))
        block = f"""**{s['user_name']}** ({s['post_count']}条动态)
一句话: {s['summary']}
"""
        if points:
            block += f"要点:\n{points}"
        blocks.append(block)

    return "\n\n".join(blocks)


def build_report_data(date: str) -> dict:
    """从 SQLite 读取指定日期数据，组装成飞书推送内容。"""
    init_db()
    conn = get_connection()
    try:
        macro = _read_macro(conn, date)
        prev_macro = _read_prev_macro(conn, date)
        indices = _read_indices(conn, date)
        ai_radar = _read_ai_radar(conn, date)
        signal_pool_summary = _read_signal_pool_summary(conn, date)
        theme_map = load_recent_theme_stock_map(conn, date, lookback_days=3)
        signals = _read_signals(conn, date, "MomentumCoarseFilter", limit=15, theme_map=theme_map)
        ma10_signals = _read_signals(conn, date, "ma10_golden_pit", limit=15, theme_map=theme_map)
        total_signals = _count_signals(conn, date, "MomentumCoarseFilter")
        total_ma10 = _count_signals(conn, date, "ma10_golden_pit")
        xueqiu = _read_xueqiu_summaries(conn, date)
        recent_widths = _read_recent_widths(conn, date, limit=5)
        freezing_alert = compute_freezing_point_alert(
            macro.get("breadth_gate") if macro else None,
            macro.get("width_50") if macro else None,
            recent_widths=recent_widths,
        )

        return {
            "market": _build_market_section(date, macro, prev_macro, indices, freezing_alert=freezing_alert),
            "theme": _build_theme_section(date, ai_radar),
            "signals": _build_signals_section(
                date, signals, ma10_signals, total_signals, total_ma10,
                signal_pool_summary, theme_map=theme_map
            ),
            "xueqiu": _build_xueqiu_section(date, xueqiu),
        }
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI 入口
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="AlphaRadar 飞书每日复盘推送")
    parser.add_argument("date", nargs="?", help="交易日期 YYYYMMDD，默认为今天")
    parser.add_argument("--dry", action="store_true", help="只打印不发送")
    args = parser.parse_args()

    date = args.date or datetime.now().strftime("%Y%m%d")
    if len(date) != 8 or not date.isdigit():
        print(f"[ERROR] 日期格式错误: {date}，应为 YYYYMMDD")
        sys.exit(1)

    print(f"[SEND_REPORT] 组装 {date} 复盘数据...")
    report_data = build_report_data(date)

    if args.dry:
        for key, content in report_data.items():
            print(f"\n{'='*60}")
            print(f"【{key.upper()}】")
            print(f"{'='*60}")
            print(content)
        print("\n[SEND_REPORT] DRY RUN 完成，未发送")
        return

    print(f"[SEND_REPORT] 发送飞书推送...")
    ok = send_daily_report(date, report_data)
    if ok:
        print(f"[SEND_REPORT] [OK] {date} 复盘推送完成")
    else:
        print(f"[SEND_REPORT] [FAIL] {date} 复盘推送部分失败")
        sys.exit(1)


if __name__ == "__main__":
    main()
