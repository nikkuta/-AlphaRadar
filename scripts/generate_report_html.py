"""
AlphaRadar V3.16 — 离线 HTML 报告生成器
==========================================
从 SQLite 读取指定日期的全部复盘数据，注入 frontend/index.html 模板，
生成完全离线的静态 HTML 报告，双击即可打开，无需网络和 Supabase。

输出目录: reports/YYYYMMDD.html
覆盖规则: 同一天多次运行覆盖旧文件，跨天生新文件。

用法:
    python scripts/generate_report_html.py 20260820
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


# ═══════════════════════════════════════════════════════════════════════════════
#  数据读取
# ═══════════════════════════════════════════════════════════════════════════════

def _read_macro(conn, date: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM market_macro_daily WHERE date = ?", (date,)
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
    return [
        {"ts_code": r[0], "name": r[1], "close": r[2], "pct_chg": r[3]}
        for r in rows
    ]


def _read_breadth(conn, date: str, limit: int = 60) -> list:
    rows = conn.execute(
        "SELECT date, count_250y, width_50 FROM market_breadth "
        "WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (date, limit)
    ).fetchall()
    return [
        {"date": r[0], "count_250y": r[1], "width_50": r[2]}
        for r in reversed(rows)
    ]


def _read_amount_history(conn, date: str, limit: int = 120) -> list:
    rows = conn.execute(
        "SELECT date, total_amount FROM market_macro_daily "
        "WHERE date <= ? AND total_amount IS NOT NULL "
        "ORDER BY date DESC LIMIT ?",
        (date, limit)
    ).fetchall()
    return [
        {"date": r[0], "amount": r[1] or 0}
        for r in reversed(rows)
    ]


def _read_ai_radar(conn, date: str) -> dict:
    row = conn.execute(
        "SELECT market_summary, theme_clusters FROM ai_radar_reports WHERE date = ?",
        (date,)
    ).fetchone()
    if not row:
        return {"market_summary": "AI 总结暂未生成", "theme_clusters": None}
    return {"market_summary": row[0] or "AI 总结暂未生成", "theme_clusters": row[1]}


def _read_signal_pool_summary(conn, date: str) -> str:
    row = conn.execute(
        "SELECT summary FROM signal_pool_summaries WHERE date = ?", (date,)
    ).fetchone()
    return row[0] if row else "信号池 AI 总结暂未生成"


def _extract_ai_concepts_text(scoring_json_raw) -> str:
    """从 signals.scoring_json 中提取 AI 概念展示文本。"""
    if not scoring_json_raw:
        return ""
    try:
        sj = json.loads(scoring_json_raw) if isinstance(scoring_json_raw, str) else scoring_json_raw
        if isinstance(sj, dict):
            se = sj.get("scoring_engine")
            if isinstance(se, dict) and se.get("ai_concepts_text"):
                return str(se["ai_concepts_text"]).strip()
    except Exception:
        pass
    return ""


def _read_signals(conn, date: str, strategy: str = "MomentumCoarseFilter") -> list:
    rows = conn.execute(
        "SELECT * FROM signals WHERE date = ? AND strategy = ? AND is_hidden = 0 "
        "ORDER BY amount DESC",
        (date, strategy)
    ).fetchall()
    if not rows:
        return []
    cols = [d[1] for d in conn.execute("PRAGMA table_info(signals)").fetchall()]
    result = []
    for r in rows:
        item = dict(zip(cols, r))
        if not item.get("ai_concepts"):
            item["ai_concepts"] = _extract_ai_concepts_text(item.get("scoring_json"))
        result.append(item)
    return result


def _read_xueqiu_summaries(conn, date: str) -> list:
    # xueqiu_summaries.date 存储为 YYYY-MM-DD，兼容传入 YYYYMMDD
    iso_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 and date.isdigit() else date
    rows = conn.execute(
        "SELECT user_id, user_name, summary, key_points, post_count, generated_at "
        "FROM xueqiu_summaries WHERE date IN (?, ?) ORDER BY user_name",
        (iso_date, date)
    ).fetchall()
    return [
        {
            "user_id": r[0],
            "user_name": r[1],
            "summary": r[2] or "",
            "key_points": json.loads(r[3]) if r[3] else [],
            "post_count": r[4] or 0,
            "generated_at": r[5] or "",
        }
        for r in rows
    ]


def _read_kline_data(conn, ts_codes: list[str], date: str, days: int = 250) -> dict:
    """读取指定股票的近 N 天 K 线数据，用于前端图表。"""
    if not ts_codes:
        return {}

    placeholders = ",".join("?" * len(ts_codes))
    rows = conn.execute(
        f"SELECT ts_code, date, open, high, low, close, vol, vol_ma5, ma5, ma10, ma20 "
        f"FROM daily_indicators "
        f"WHERE ts_code IN ({placeholders}) AND date <= ? "
        f"ORDER BY ts_code, date",
        (*ts_codes, date)
    ).fetchall()

    kline = {}
    for r in rows:
        ts_code = r[0]
        if ts_code not in kline:
            kline[ts_code] = []
        kline[ts_code].append({
            "date": r[1], "open": r[2], "high": r[3], "low": r[4], "close": r[5],
            "vol": r[6], "vol_ma5": r[7], "ma5": r[8], "ma10": r[9], "ma20": r[10],
        })

    # 每只股票只保留最近 N 天
    for code in kline:
        kline[code] = kline[code][-days:]

    return kline


def _read_rs_data(conn, ts_codes: list[str], date: str, days: int = 250) -> dict:
    """读取指定股票的近 N 天 RS 数据。"""
    if not ts_codes:
        return {}

    placeholders = ",".join("?" * len(ts_codes))
    rows = conn.execute(
        f"SELECT ts_code, date, rs FROM rs_daily "
        f"WHERE ts_code IN ({placeholders}) AND date <= ? "
        f"ORDER BY ts_code, date",
        (*ts_codes, date)
    ).fetchall()

    rs = {}
    for r in rows:
        ts_code = r[0]
        if ts_code not in rs:
            rs[ts_code] = []
        rs[ts_code].append({"date": r[1], "rs": r[2]})

    for code in rs:
        rs[code] = rs[code][-days:]

    return rs


# ═══════════════════════════════════════════════════════════════════════════════
#  数据组装
# ═══════════════════════════════════════════════════════════════════════════════

def build_offline_data(date: str) -> dict:
    """从 SQLite 读取指定日期的全部数据，组装成前端离线数据格式。"""
    init_db()
    conn = get_connection()
    try:
        macro = _read_macro(conn, date)
        indices = _read_indices(conn, date)
        breadth = _read_breadth(conn, date)
        amount_history = _read_amount_history(conn, date)
        ai_radar = _read_ai_radar(conn, date)
        signal_pool_summary = _read_signal_pool_summary(conn, date)
        signals = _read_signals(conn, date, "MomentumCoarseFilter")
        ma10_signals = _read_signals(conn, date, "ma10_golden_pit")
        xueqiu = _read_xueqiu_summaries(conn, date)

        # K 线数据：只读取有信号的股票
        signal_codes = [s["ts_code"] for s in signals + ma10_signals]
        kline_data = _read_kline_data(conn, signal_codes, date)
        rs_data = _read_rs_data(conn, signal_codes, date)

        # 找风格相关指数
        cy50 = next((i for i in indices if i["ts_code"] == "931643.CSI"), None)
        csi2k = next((i for i in indices if i["ts_code"] == "399303.SZ"), None)
        csi_all = next((i for i in indices if i["ts_code"] == "000985.CSI"), None)

        return {
            "date": date,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "traffic": {
                "breadth_gate": macro.get("breadth_gate") if macro else None,
                "count_250y": macro.get("count_250y") if macro else None,
                "count_250y_ma10": macro.get("count_250y_ma10") if macro else None,
                "width_50": macro.get("width_50") if macro else None,
                "width_50_ma10": macro.get("width_50_ma10") if macro else None,
                "index_close": macro.get("index_close") if macro else 0,
                "index_pct_chg": (csi_all or {}).get("pct_chg", 0) if csi_all else (macro.get("index_pct_chg", 0) if macro else 0),
            },
            "indices": indices,
            "breadth": breadth,
            "amountHistory": amount_history,
            "style": {
                "cy50_pct_chg": cy50.get("pct_chg", 0) if cy50 else 0,
                "csi2000_pct_chg": csi2k.get("pct_chg", 0) if csi2k else 0,
                "style_delta": macro.get("style_delta", 0) if macro else 0,
                "style_direction": macro.get("style_direction", "—") if macro else "—",
                "style_stable": macro.get("style_stable") == 1 if macro else False,
            },
            "market_summary": ai_radar["market_summary"],
            "theme_clusters": ai_radar["theme_clusters"],
            "signal_pool_summary": signal_pool_summary,
            "signals": signals,
            "ma10_signals": ma10_signals,
            "xueqiu_summaries": xueqiu,
            "kline_data": kline_data,
            "rs_data": rs_data,
        }
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  HTML 生成
# ═══════════════════════════════════════════════════════════════════════════════

def generate_html(date: str, output_dir: str = "reports") -> Path:
    """生成指定日期的离线 HTML 报告。

    Args:
        date: 交易日期 YYYYMMDD
        output_dir: 输出目录，默认 reports/

    Returns:
        生成的 HTML 文件路径
    """
    print(f"[REPORT] 生成离线 HTML 报告: {date}")

    # 1. 组装数据
    data = build_offline_data(date)

    # 2. 读取模板
    template_path = _PROJECT_ROOT / "frontend" / "index.html"
    if not template_path.exists():
        raise FileNotFoundError(f"前端模板不存在: {template_path}")

    html = template_path.read_text(encoding="utf-8")

    # 3. 注入离线数据（转义 </ 与 <!-- 等字符，防止文本中的 </script> 截断脚本或引发 XSS）
    data_json = (
        json.dumps(data, ensure_ascii=False, indent=None)
        .replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    inject_script = f'<script>window.__OFFLINE_DATA__ = {data_json};</script>'

    # 在 <head> 结束标签前注入
    if "</head>" in html:
        html = html.replace("</head>", f"    {inject_script}\n</head>")
    else:
        # 兜底：在 <body> 前注入
        html = html.replace("<body", f"{inject_script}\n<body", 1)

    # 4. 注入生成时间注释
    generated_comment = f'<!-- generated_at: {data["generated_at"]} -->'
    if "</body>" in html:
        html = html.replace("</body>", f"    {generated_comment}\n</body>")
    else:
        html += f"\n{generated_comment}\n"

    # 5. 输出文件
    out_dir = _PROJECT_ROOT / output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{date}.html"
    out_file.write_text(html, encoding="utf-8")

    file_size = out_file.stat().st_size / 1024 / 1024
    print(f"[REPORT] [OK] 已生成: {out_file} ({file_size:.2f} MB)")
    return out_file


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI 入口
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="AlphaRadar 离线 HTML 报告生成器")
    parser.add_argument("date", nargs="?", help="交易日期 YYYYMMDD，默认为今天")
    parser.add_argument("--output-dir", default="reports", help="输出目录，默认 reports/")
    args = parser.parse_args()

    date = args.date or datetime.now().strftime("%Y%m%d")
    if len(date) != 8 or not date.isdigit():
        print(f"[ERROR] 日期格式错误: {date}，应为 YYYYMMDD")
        sys.exit(1)

    try:
        out_file = generate_html(date, args.output_dir)
        print(f"\n[REPORT] 完成: {out_file}")
    except Exception as e:
        print(f"[ERROR] 生成失败: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
