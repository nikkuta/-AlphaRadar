"""
AlphaRadar V3.17 - 本地 Web 复盘服务
==========================================
基于 Python 标准库 ThreadingHTTPServer 的轻量本地服务，
直接读取本地 SQLite 数据库为 frontend/index.html 提供动态数据接口，
无需生成每日静态 HTML 文件。

接口:
    GET /                                        -> frontend/index.html
    GET /api/dates                               -> 已有复盘数据的交易日列表 (降序)
    GET /api/report?date=YYYYMMDD                -> 指定日期完整复盘数据 JSON
    GET /api/kline?ts_code=000001.SZ&date=...    -> 单只股票近 N 日 K 线与 RS 数据

用法:
    python scripts/serve_local.py                # 默认监听 http://127.0.0.1:8765
    python scripts/serve_local.py --open         # 启动后自动打开浏览器
    python scripts/serve_local.py --port 9000    # 指定端口
"""

import argparse
import json
import sys
import threading
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# -- 路径设置 ------------------------------------------------------------------
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection, init_db, load_recent_theme_stock_map  # noqa: E402
from radar.gate_logic import compute_freezing_point_alert  # noqa: E402


# ==============================================================================
#  SQLite 数据读取
# ==============================================================================

def _read_available_dates(conn) -> list[str]:
    """读取已有复盘数据的交易日列表（降序）。"""
    rows = conn.execute(
        """
        SELECT date FROM (
            SELECT DISTINCT date FROM market_macro_daily
            WHERE breadth_gate IS NOT NULL OR index_close IS NOT NULL
            UNION
            SELECT DISTINCT date FROM market_breadth
            UNION
            SELECT DISTINCT date FROM signals WHERE is_hidden = 0
        )
        WHERE date IS NOT NULL AND length(date) = 8
        ORDER BY date DESC
        """
    ).fetchall()
    return [r[0] for r in rows]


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
        (date,),
    ).fetchall()
    return [
        {"ts_code": r[0], "name": r[1], "close": r[2], "pct_chg": r[3]}
        for r in rows
    ]


def _read_breadth(conn, date: str, limit: int = 60) -> list:
    rows = conn.execute(
        "SELECT date, count_250y, width_50 FROM market_breadth "
        "WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (date, limit),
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
        (date, limit),
    ).fetchall()
    return [
        {"date": r[0], "amount": r[1] or 0}
        for r in reversed(rows)
    ]


def _read_ai_radar(conn, date: str) -> dict:
    row = conn.execute(
        "SELECT market_summary, theme_clusters FROM ai_radar_reports WHERE date = ?",
        (date,),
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
        (date, strategy),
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
    iso_date = f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 and date.isdigit() else date
    rows = conn.execute(
        "SELECT user_id, user_name, summary, key_points, post_count, generated_at "
        "FROM xueqiu_summaries WHERE date IN (?, ?) ORDER BY user_name",
        (iso_date, date),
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
    """读取指定股票的近 N 天 K 线数据。"""
    if not ts_codes:
        return {}

    placeholders = ",".join("?" * len(ts_codes))
    rows = conn.execute(
        f"SELECT ts_code, date, open, high, low, close, vol, vol_ma5, ma5, ma10, ma20 "
        f"FROM daily_indicators "
        f"WHERE ts_code IN ({placeholders}) AND date <= ? "
        f"ORDER BY ts_code, date",
        (*ts_codes, date),
    ).fetchall()

    kline: dict[str, list[dict]] = {}
    for r in rows:
        ts_code = r[0]
        kline.setdefault(ts_code, []).append(
            {
                "date": r[1],
                "open": r[2],
                "high": r[3],
                "low": r[4],
                "close": r[5],
                "vol": r[6],
                "vol_ma5": r[7],
                "ma5": r[8],
                "ma10": r[9],
                "ma20": r[10],
            }
        )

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
        (*ts_codes, date),
    ).fetchall()

    rs: dict[str, list[dict]] = {}
    for r in rows:
        ts_code = r[0]
        rs.setdefault(ts_code, []).append({"date": r[1], "rs": r[2]})

    for code in rs:
        rs[code] = rs[code][-days:]

    return rs


def _read_signal_feedback(conn, date: str, window_days: int = 15) -> dict:
    """计算截至 date 近 N 个交易日信号池的 T+1 / T+3 真实赚钱效应（含样本数 N）。"""
    date_rows = conn.execute(
        "SELECT date FROM market_macro_daily WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (date, window_days),
    ).fetchall()
    dates = [r[0] for r in reversed(date_rows)]
    if len(dates) < 2:
        return {"window_days": len(dates), "start_date": dates[0] if dates else date, "end_date": date, "strategies": {}}

    ph = ",".join("?" for _ in dates)
    sigs = conn.execute(
        f"""
        SELECT date, ts_code, close, strategy
        FROM signals
        WHERE date IN ({ph}) AND is_hidden = 0
        """,
        dates,
    ).fetchall()

    codes = sorted({r[1] for r in sigs})
    close_map: dict[tuple[str, str], float] = {}
    if codes:
        c_ph = ",".join("?" for _ in codes)
        di_rows = conn.execute(
            f"SELECT date, ts_code, close FROM daily_indicators WHERE date IN ({ph}) AND ts_code IN ({c_ph})",
            dates + codes,
        ).fetchall()
        close_map = {(r[0], r[1]): r[2] for r in di_rows}

    idx_rows = conn.execute(
        f"SELECT date, close FROM index_summary WHERE date IN ({ph}) AND ts_code = '000985.CSI'",
        dates,
    ).fetchall()
    idx_close = {r[0]: r[1] for r in idx_rows}
    date_idx = {d: i for i, d in enumerate(dates)}

    buckets: dict[str, dict] = {}
    for d, code, entry_close, strat in sigs:
        if d == date or not entry_close or entry_close <= 0:
            continue
        i = date_idx.get(d)
        if i is None:
            continue
        if strat not in buckets:
            buckets[strat] = {"t1_ret": [], "t1_ex": [], "t3_ret": [], "t3_ex": []}
        b0 = idx_close.get(d)
        if i + 1 < len(dates):
            d1 = dates[i + 1]
            c1 = close_map.get((d1, code))
            b1 = idx_close.get(d1)
            if c1 is not None:
                r1 = (c1 / entry_close - 1.0) * 100.0
                buckets[strat]["t1_ret"].append(r1)
                if b0 and b1:
                    buckets[strat]["t1_ex"].append(r1 - (b1 / b0 - 1.0) * 100.0)
        if i + 3 < len(dates):
            d3 = dates[i + 3]
            c3 = close_map.get((d3, code))
            b3 = idx_close.get(d3)
            if c3 is not None:
                r3 = (c3 / entry_close - 1.0) * 100.0
                buckets[strat]["t3_ret"].append(r3)
                if b0 and b3:
                    buckets[strat]["t3_ex"].append(r3 - (b3 / b0 - 1.0) * 100.0)

    def _agg(rets: list[float], exs: list[float]) -> dict:
        n = len(rets)
        if n == 0:
            return {"count": 0, "win_rate": None, "avg_ret": None, "avg_excess": None, "low_sample": True}
        return {
            "count": n,
            "win_rate": round(sum(1 for x in rets if x > 0) / n * 100.0, 1),
            "avg_ret": round(sum(rets) / n, 2),
            "avg_excess": round(sum(exs) / len(exs), 2) if exs else None,
            "low_sample": n < 5,
        }

    strategies = {
        strat: {"t1": _agg(b["t1_ret"], b["t1_ex"]), "t3": _agg(b["t3_ret"], b["t3_ex"])}
        for strat, b in buckets.items()
    }
    return {
        "window_days": len(dates),
        "start_date": dates[0],
        "end_date": dates[-1],
        "strategies": strategies,
    }


def _read_top100_continuity(conn, date: str, window_days: int = 5) -> dict:
    """计算近 5 日 TOP100 跨日重合度与东财 L3 行业连续霸榜矩阵（确定性，不依赖 AI 命名）。"""
    date_rows = conn.execute(
        "SELECT DISTINCT date FROM top_100_history WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (date, window_days),
    ).fetchall()
    dates = [r[0] for r in reversed(date_rows)]
    if not dates:
        return {"dates": [], "overlaps": [], "industries": [], "persistent_core": []}

    ph = ",".join("?" for _ in dates)
    rows = conn.execute(
        f"""
        SELECT t.date, t.ts_code, t.name, t.amount, t.pct_chg,
               COALESCE(NULLIF(si.industry_l3, ''), NULLIF(si.industry_l2, ''), NULLIF(si.industry_l1, ''), '未知') AS ind,
               COALESCE(
                   (SELECT sct.tag FROM stock_concept_tags sct
                    WHERE sct.ts_code = t.ts_code AND sct.source = 'top100_fixed' LIMIT 1),
                   '未归类'
               ) AS concept
        FROM top_100_history t
        LEFT JOIN stock_industries si ON t.ts_code = si.ts_code
        WHERE t.date IN ({ph})
        ORDER BY t.date ASC, t.amount DESC
        """,
        dates,
    ).fetchall()

    by_date: dict[str, list[tuple]] = {d: [] for d in dates}
    for r in rows:
        by_date[r[0]].append(r)

    overlaps = []
    prev_codes: set[str] | None = None
    ind_day_counts: dict[str, dict[str, int]] = {}
    concept_day_counts: dict[str, dict[str, int]] = {}
    freq_map: dict[str, dict] = {}

    for d in dates:
        items = by_date.get(d, [])
        codes = {x[1] for x in items}
        ov = len(codes & prev_codes) if prev_codes is not None else None
        prev_codes = codes
        overlaps.append({"date": d, "overlap": ov, "total": len(items)})

        for _, code, name, amt, pct, ind, concept in items:
            if ind not in ind_day_counts:
                ind_day_counts[ind] = {}
            ind_day_counts[ind][d] = ind_day_counts[ind].get(d, 0) + 1

            if concept and concept != "未归类":
                if concept not in concept_day_counts:
                    concept_day_counts[concept] = {}
                concept_day_counts[concept][d] = concept_day_counts[concept].get(d, 0) + 1

            if code not in freq_map:
                freq_map[code] = {
                    "ts_code": code,
                    "name": name,
                    "ind": concept if (concept and concept != "未归类") else ind,
                    "days": 0,
                    "pct_chg": pct,
                    "amount": amt or 0.0,
                }
            freq_map[code]["days"] += 1
            freq_map[code]["pct_chg"] = pct
            freq_map[code]["amount"] = amt or 0.0

    def _build_matrix(day_counts: dict[str, dict[str, int]], limit: int = 8) -> list[dict]:
        last_d = dates[-1]
        prev_d = dates[-2] if len(dates) >= 2 else None
        out = []
        for label, dmap in day_counts.items():
            counts = [dmap.get(d, 0) for d in dates]
            today_cnt = dmap.get(last_d, 0)
            prev_cnt = dmap.get(prev_d, 0) if prev_d else 0
            out.append(
                {
                    "name": label,
                    "counts": counts,
                    "total": sum(counts),
                    "today_count": today_cnt,
                    "delta": today_cnt - prev_cnt if prev_d else 0,
                }
            )
        out.sort(key=lambda x: (x["today_count"], x["total"]), reverse=True)
        return out[:limit]

    industries = _build_matrix(ind_day_counts, limit=8)
    concepts = _build_matrix(concept_day_counts, limit=10)

    min_days = min(4, len(dates))
    persistent_core = sorted(
        [v for v in freq_map.values() if v["days"] >= min_days],
        key=lambda x: (x["days"], x["amount"]),
        reverse=True,
    )[:8]

    return {
        "dates": dates,
        "overlaps": overlaps,
        "concepts": concepts,
        "industries": industries,
        "persistent_core": persistent_core,
    }


def get_available_dates() -> list[str]:
    """返回 SQLite 中已有数据的全部交易日列表（降序）。"""
    conn = get_connection()
    try:
        return _read_available_dates(conn)
    finally:
        conn.close()


def build_report_payload(date: str) -> dict:
    """从 SQLite 读取指定日期的全部复盘数据。"""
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
        signal_feedback = _read_signal_feedback(conn, date, window_days=15)
        top100_continuity = _read_top100_continuity(conn, date, window_days=5)

        # 打通近 3 日主线雷达 -> 信号池（只读展示字段，不参与打分）
        theme_map = load_recent_theme_stock_map(conn, date, lookback_days=3)
        for sig_list, is_ma10 in ((signals, False), (ma10_signals, True)):
            for s in sig_list:
                code6 = str(s.get("ts_code") or "").split(".")[0]
                s["theme_match"] = theme_map.get(code6)
            # 同策略内：真主线命中优先，其次普通主线命中；五关按成交额降序，MA10 按旗杆涨幅降序
            sig_list.sort(
                key=lambda x: (
                    1 if (x.get("theme_match") and x["theme_match"].get("is_main_theme")) else 0,
                    1 if x.get("theme_match") else 0,
                    float(x.get("flagpole_gain") or 0) if is_ma10 else float(x.get("amount") or 0),
                ),
                reverse=True,
            )

        signal_codes = list({s["ts_code"] for s in signals + ma10_signals})
        kline_data = _read_kline_data(conn, signal_codes, date)
        rs_data = _read_rs_data(conn, signal_codes, date)

        cy50 = next((i for i in indices if i["ts_code"] == "931643.CSI"), None)
        csi2k = next((i for i in indices if i["ts_code"] == "399303.SZ"), None)
        csi_all = next((i for i in indices if i["ts_code"] == "000985.CSI"), None)

        has_exact_breadth = any(b["date"] == date for b in breadth)
        has_exact_macro = bool(
            macro and (macro.get("breadth_gate") is not None or macro.get("index_close") is not None)
        )
        has_data = bool(has_exact_macro or has_exact_breadth or indices or signals or ma10_signals)

        recent_widths = [b.get("width_50") for b in breadth[-5:] if b.get("width_50") is not None]
        freezing_alert = compute_freezing_point_alert(
            macro.get("breadth_gate") if macro else None,
            macro.get("width_50") if macro else None,
            recent_widths=recent_widths,
        )

        return {
            "date": date,
            "has_data": has_data,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "traffic": {
                "breadth_gate": macro.get("breadth_gate") if macro else None,
                "count_250y": macro.get("count_250y") if macro else None,
                "count_250y_ma10": macro.get("count_250y_ma10") if macro else None,
                "width_50": macro.get("width_50") if macro else None,
                "width_50_ma10": macro.get("width_50_ma10") if macro else None,
                "width_50_extreme": macro.get("width_50_extreme") if macro else "",
                "freezing_alert": freezing_alert,
                "index_close": macro.get("index_close") if macro else 0,
                "index_pct_chg": (csi_all or {}).get("pct_chg", 0) if csi_all else 0,
            },
            "indices": indices,
            "breadth": breadth,
            "amountHistory": amount_history,
            "style": {
                "cy50_pct_chg": cy50.get("pct_chg", 0) if cy50 else 0,
                "csi2000_pct_chg": csi2k.get("pct_chg", 0) if csi2k else 0,
                "style_delta": macro.get("style_delta", 0) if macro else 0,
                "style_direction": macro.get("style_direction", "-") if macro else "-",
                "style_stable": macro.get("style_stable") == 1 if macro else False,
            },
            "market_summary": ai_radar["market_summary"],
            "theme_clusters": ai_radar["theme_clusters"],
            "top100_continuity": top100_continuity,
            "signal_feedback": signal_feedback,
            "signal_pool_summary": signal_pool_summary,
            "signals": signals,
            "ma10_signals": ma10_signals,
            "xueqiu_summaries": xueqiu,
            "kline_data": kline_data,
            "rs_data": rs_data,
        }
    finally:
        conn.close()


def build_kline_payload(ts_code: str, date: str, days: int = 250) -> dict:
    """按需读取单只股票的 K 线与 RS 数据。"""
    conn = get_connection()
    try:
        kline = _read_kline_data(conn, [ts_code], date, days=days).get(ts_code, [])
        rs = _read_rs_data(conn, [ts_code], date, days=days).get(ts_code, [])
        return {"ts_code": ts_code, "date": date, "kline": kline, "rs": rs}
    finally:
        conn.close()


# ==============================================================================
#  HTTP Handler
# ==============================================================================

_FRONTEND_DIR = (_PROJECT_ROOT / "frontend").resolve()
_INDEX_HTML_PATH = _FRONTEND_DIR / "index.html"
_STATIC_MIME = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


class AlphaRadarHandler(BaseHTTPRequestHandler):
    """本地复盘前端与 JSON API 处理器。"""

    def log_message(self, format: str, *args) -> None:
        # 仅打印简洁访问日志，避免刷屏
        msg = format % args
        print(f"[WEB] {self.address_string()} - {msg}")

    def _send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, file_path: Path, content_type: str) -> None:
        if not file_path.exists() or not file_path.is_file():
            self._send_json({"error": f"File not found: {file_path.name}"}, HTTPStatus.NOT_FOUND)
            return
        body = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_path: Path) -> None:
        self._send_static(html_path, "text/html; charset=utf-8")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                self._send_html(_INDEX_HTML_PATH)
                return

            if path.startswith(("/js/", "/vendor/", "/css/")):
                rel = path.lstrip("/")
                target = (_FRONTEND_DIR / rel).resolve()
                # 防止路径穿越
                if _FRONTEND_DIR in target.parents:
                    mime = _STATIC_MIME.get(target.suffix.lower(), "application/octet-stream")
                    self._send_static(target, mime)
                    return
                self._send_json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return

            if path == "/api/dates":
                dates = get_available_dates()
                self._send_json({"dates": dates, "latest": dates[0] if dates else None})
                return

            if path == "/api/report":
                date = (params.get("date") or [""])[0].strip()
                if not date:
                    dates = get_available_dates()
                    if not dates:
                        self._send_json(
                            {"error": "数据库中尚无复盘数据，请先运行管线"},
                            HTTPStatus.NOT_FOUND,
                        )
                        return
                    date = dates[0]
                elif len(date) != 8 or not date.isdigit():
                    self._send_json(
                        {"error": f"日期格式错误: {date}，应为 YYYYMMDD"},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return

                payload = build_report_payload(date)
                self._send_json(payload)
                return

            if path == "/api/kline":
                ts_code = (params.get("ts_code") or [""])[0].strip()
                date = (params.get("date") or [""])[0].strip()
                days_raw = (params.get("days") or ["250"])[0].strip()
                if not ts_code:
                    self._send_json({"error": "缺少 ts_code 参数"}, HTTPStatus.BAD_REQUEST)
                    return
                if not date:
                    dates = get_available_dates()
                    date = dates[0] if dates else datetime.now().strftime("%Y%m%d")
                elif len(date) != 8 or not date.isdigit():
                    self._send_json(
                        {"error": f"日期格式错误: {date}，应为 YYYYMMDD"},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
                try:
                    days = max(20, min(500, int(days_raw)))
                except ValueError:
                    days = 250

                payload = build_kline_payload(ts_code, date, days=days)
                self._send_json(payload)
                return

            self._send_json({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            print(f"[WEB] [ERROR] {path}: {exc}")
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


# ==============================================================================
#  CLI 入口
# ==============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(description="AlphaRadar 本地 Web 复盘服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    parser.add_argument("--open", action="store_true", dest="open_browser", help="启动后自动打开浏览器")
    args = parser.parse_args()

    init_db()
    server = ThreadingHTTPServer((args.host, args.port), AlphaRadarHandler)
    url = f"http://{args.host}:{args.port}/"
    print(f"[WEB] [OK] AlphaRadar 本地复盘服务已启动: {url}")
    print("[WEB] 按 Ctrl+C 停止服务")

    if args.open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[WEB] 服务已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
