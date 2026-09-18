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

from core.db import get_connection, init_db  # noqa: E402
from core.notify import send_daily_report  # noqa: E402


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
        "SELECT * FROM market_macro_daily WHERE date < ? ORDER BY date DESC LIMIT 1",
        (date,)
    ).fetchone()
    if not row:
        return None
    cols = [d[1] for d in conn.execute("PRAGMA table_info(market_macro_daily)").fetchall()]
    return dict(zip(cols, row))


def _read_indices(conn, date: str) -> list:
    rows = conn.execute(
        "SELECT ts_code, name, close, pct_chg FROM index_summary WHERE date = ?",
        (date,)
    ).fetchall()
    return [{"ts_code": r[0], "name": r[1], "close": r[2], "pct_chg": r[3]} for r in rows]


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


def _read_signals(conn, date: str, strategy: str = "MomentumCoarseFilter", limit: int = 15) -> list:
    rows = conn.execute(
        "SELECT ts_code, name, industry, close, pct_chg, amount, strategy, "
        "       flagpole_gain, ma10_ratio, vol_ratio_to_ma5, scoring_json "
        "FROM signals WHERE date = ? AND strategy = ? AND is_hidden = 0 "
        "ORDER BY amount DESC LIMIT ?",
        (date, strategy, limit)
    ).fetchall()
    cols = ["ts_code", "name", "industry", "close", "pct_chg", "amount", "strategy",
            "flagpole_gain", "ma10_ratio", "vol_ratio_to_ma5", "scoring_json"]
    return [dict(zip(cols, r)) for r in rows]


def _count_signals(conn, date: str, strategy: str = "MomentumCoarseFilter") -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM signals WHERE date = ? AND strategy = ? AND is_hidden = 0",
        (date, strategy)
    ).fetchone()
    return row[0] if row else 0


def _read_xueqiu_summaries(conn, date: str) -> list:
    # 注意: xueqiu_summaries.date 存的是 ISO 格式 (YYYY-MM-DD)，而本函数入参是
    # YYYYMMDD（与其它表一致）。必须先归一化，否则恒查不到数据 → 大V卡片永远空白。
    # 归一化写法与 scripts/preflight.py 保持一致。
    iso_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 and date.isdigit() else date
    rows = conn.execute(
        "SELECT user_name, summary, key_points, post_count "
        "FROM xueqiu_summaries WHERE date = ? ORDER BY user_name",
        (iso_date,)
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


def _build_market_section(date: str, macro: dict | None, prev_macro: dict | None, indices: list) -> str:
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
        sign = "+" if idx["pct_chg"] and idx["pct_chg"] >= 0 else ""
        idx_lines.append(f"{idx['name']} {idx['close']:.2f} {sign}{idx['pct_chg']:.2f}%")
    idx_text = " | ".join(idx_lines[:4]) if idx_lines else "—"

    return f"""**闸门状态**: {gate}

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
        # theme_radar 写入的键是 cluster_name（cluster_type/core_logic/stocks），
        # 而 signal_pool_summarizer 的概念簇用的是 name。两者都要兼容，
        # 否则主线卡片会渲染成「[今日绝对主线] —」（聚类名丢失）。
        name = c.get("cluster_name") or c.get("name") or "—"
        stocks = c.get("stocks", [])
        stock_names = [f"{s.get('name', '')}({s.get('code', '')})" for s in stocks[:5]]
        tags = c.get("tags", [])

        block = f"**[{ctype}] {name}**\n"
        if stock_names:
            block += "  ".join(stock_names) + "\n"
        if tags:
            block += f"标签: {', '.join(tags[:3])}"
        cluster_blocks.append(block)

    clusters_md = "\n\n".join(cluster_blocks)

    return f"""**AI 市场总结**
{summary}

**主线雷达**
{clusters_md}"""


def _build_signals_section(date: str, signals: list, ma10_signals: list,
                            total_signals: int, total_ma10: int,
                            signal_pool_summary: str) -> str:
    summary_text = signal_pool_summary

    signal_lines = []
    for i, s in enumerate(signals, 1):
        concepts = ""
        if s.get("scoring_json"):
            try:
                sj = json.loads(s["scoring_json"]) if isinstance(s["scoring_json"], str) else s["scoring_json"]
                concepts = " / ".join(sj.get("scoring_engine", {}).get("ai_concepts_text", "").split(",")[:2])
            except Exception:
                pass
        signal_lines.append(
            f"{i}. {s['ts_code']} {s['name']} {s['pct_chg']:+.2f}% | {s.get('industry', '—')} | {concepts or '—'}"
        )

    signals_text = "\n".join(signal_lines) if signal_lines else "今日无信号"
    if total_signals > len(signals):
        signals_text += f"\n...等 {total_signals} 只，详见本地 HTML"

    ma10_lines = []
    for i, s in enumerate(ma10_signals, 1):
        ma10_lines.append(
            f"{i}. {s['ts_code']} {s['name']} {s['pct_chg']:+.2f}% | "
            f"MA10比值 {s.get('ma10_ratio', 0):.2f} | 旗杆 {s.get('flagpole_gain', 0):.1f}% | "
            f"量比 {s.get('vol_ratio_to_ma5', 0):.2f}"
        )
    ma10_text = "\n".join(ma10_lines) if ma10_lines else "今日无 MA10 黄金坑候选"
    if total_ma10 > len(ma10_signals):
        ma10_text += f"\n...等 {total_ma10} 只，详见本地 HTML"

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
        signals = _read_signals(conn, date, "MomentumCoarseFilter", limit=15)
        ma10_signals = _read_signals(conn, date, "ma10_golden_pit", limit=15)
        total_signals = _count_signals(conn, date, "MomentumCoarseFilter")
        total_ma10 = _count_signals(conn, date, "ma10_golden_pit")
        xueqiu = _read_xueqiu_summaries(conn, date)

        return {
            "market": _build_market_section(date, macro, prev_macro, indices),
            "theme": _build_theme_section(date, ai_radar),
            "signals": _build_signals_section(date, signals, ma10_signals, total_signals, total_ma10, signal_pool_summary),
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
