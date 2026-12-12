"""
AlphaRadar — 多日复盘确定性上下文导出脚本
========================================
纯只读查询 cache/alpha_radar.db，不修改任何数据、不调用 LLM、不参与打分。
用于为工作区复盘 Skill 提供客观的跨日事实（市场温度、信号池真实溢价、
TOP100 资金连续性、持仓/关注股相对基准强弱、雪球大V近3日焦点）。

用法:
    python scripts/export_review_context.py                # 默认取最新交易日
    python scripts/export_review_context.py 20261211       # 指定日期
    python scripts/export_review_context.py 20261211 --days 10 --out cache/review_ctx_20261211.md
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from core.db import DB_PATH  # noqa: E402


BENCHMARK_NAMES = {
    "000985.CSI": "中证全指",
    "000688.SH": "科创50",
    "399006.SZ": "创业板指",
    "000001.SH": "上证指数",
    "000300.SH": "沪深300",
    "000852.SH": "中证1000",
}


def _default_benchmark(ts_code: str) -> str:
    """按股票代码前缀自动匹配基准指数。"""
    if ts_code.startswith("688"):
        return "000688.SH"
    if ts_code.startswith(("300", "301")):
        return "399006.SZ"
    return "000985.CSI"


def _fmt_date_hyphen(yyyymmdd: str) -> str:
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"


def _get_target_dates(conn: sqlite3.Connection, end_date: str | None, days: int) -> list[str]:
    """获取截至 end_date 的最近 N 个交易日（升序）。"""
    if end_date:
        rows = conn.execute(
            "SELECT date FROM market_macro_daily WHERE date <= ? ORDER BY date DESC LIMIT ?",
            (end_date, days),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT date FROM market_macro_daily ORDER BY date DESC LIMIT ?",
            (days,),
        ).fetchall()
    return [r[0] for r in reversed(rows)]


def _fetch_macro_series(conn: sqlite3.Connection, dates: list[str]) -> list[dict]:
    placeholders = ",".join("?" for _ in dates)
    rows = conn.execute(
        f"""
        SELECT m.date, m.index_close, m.total_amount, m.amount_ratio,
               m.width_50, m.count_250y, m.style_delta, m.style_direction,
               m.breadth_gate, m.traffic_climate, b.advance_ratio
        FROM market_macro_daily m
        LEFT JOIN market_breadth b ON m.date = b.date
        WHERE m.date IN ({placeholders})
        ORDER BY m.date ASC
        """,
        dates,
    ).fetchall()

    # 拉取关键指数每日涨跌幅
    idx_rows = conn.execute(
        f"""
        SELECT date, ts_code, pct_chg
        FROM index_summary
        WHERE date IN ({placeholders}) AND ts_code IN ('000985.CSI', '000001.SH', '000688.SH', '399006.SZ')
        """,
        dates,
    ).fetchall()
    idx_map: dict[tuple[str, str], float] = {(r[0], r[1]): r[2] for r in idx_rows}

    result = []
    for r in rows:
        d = r[0]
        result.append(
            {
                "date": d,
                "zz_all_pct": idx_map.get((d, "000985.CSI")),
                "sh_pct": idx_map.get((d, "000001.SH")),
                "kc50_pct": idx_map.get((d, "000688.SH")),
                "cyb_pct": idx_map.get((d, "399006.SZ")),
                "total_amount": r[2],
                "amount_ratio": r[3],
                "advance_ratio": r[10],
                "width_50": r[4],
                "count_250y": r[5],
                "style_delta": r[6],
                "style_direction": r[7],
                "breadth_gate": r[8],
                "traffic_climate": r[9],
            }
        )
    return result


def _fetch_signal_feedback(conn: sqlite3.Connection, dates: list[str], end_date: str) -> dict:
    """计算近 N 日信号池的 T+1 / T+3 真实反馈与当日新出信号。"""
    placeholders = ",".join("?" for _ in dates)
    sigs = conn.execute(
        f"""
        SELECT date, ts_code, name, industry, close, pct_chg, vol_ratio, rs_strength, strategy, scoring_json
        FROM signals
        WHERE date IN ({placeholders})
        ORDER BY date ASC, rs_strength DESC
        """,
        dates,
    ).fetchall()

    # 获取所有涉及交易日（升序）用于算 T+1 / T+3 索引
    date_to_idx = {d: i for i, d in enumerate(dates)}

    # 批量查出相关股票在 dates 内的收盘价
    codes = sorted({r[1] for r in sigs})
    close_map: dict[tuple[str, str], float] = {}
    if codes:
        c_ph = ",".join("?" for _ in codes)
        di_rows = conn.execute(
            f"SELECT date, ts_code, close FROM daily_indicators WHERE date IN ({placeholders}) AND ts_code IN ({c_ph})",
            dates + codes,
        ).fetchall()
        close_map = {(r[0], r[1]): r[2] for r in di_rows}

    # 中证全指收盘价作为超额基准
    idx_rows = conn.execute(
        f"SELECT date, close FROM index_summary WHERE date IN ({placeholders}) AND ts_code = '000985.CSI'",
        dates,
    ).fetchall()
    idx_close_map = {r[0]: r[1] for r in idx_rows}

    stats_by_strategy: dict[str, dict] = {}
    today_signals = []

    for r in sigs:
        d, code, name, ind, entry_close, pct, vol_r, rs, strat, s_json = r
        if d == end_date:
            concepts = []
            try:
                parsed = json.loads(s_json or "{}")
                concepts = parsed.get("concepts", []) or parsed.get("tags", [])
            except Exception:
                concepts = []
            today_signals.append(
                {
                    "ts_code": code,
                    "name": name,
                    "industry": ind,
                    "strategy": strat,
                    "pct_chg": pct,
                    "vol_ratio": vol_r,
                    "rs_strength": rs,
                    "concepts": concepts[:4],
                }
            )
            continue

        if strat not in stats_by_strategy:
            stats_by_strategy[strat] = {"t1_rets": [], "t1_excess": [], "t3_rets": [], "t3_excess": []}

        i = date_to_idx.get(d)
        if i is None or not entry_close or entry_close <= 0:
            continue

        b0 = idx_close_map.get(d)
        if i + 1 < len(dates):
            d1 = dates[i + 1]
            c1 = close_map.get((d1, code))
            b1 = idx_close_map.get(d1)
            if c1 is not None:
                ret1 = (c1 / entry_close - 1.0) * 100.0
                stats_by_strategy[strat]["t1_rets"].append(ret1)
                if b0 and b1:
                    stats_by_strategy[strat]["t1_excess"].append(ret1 - (b1 / b0 - 1.0) * 100.0)

        if i + 3 < len(dates):
            d3 = dates[i + 3]
            c3 = close_map.get((d3, code))
            b3 = idx_close_map.get(d3)
            if c3 is not None:
                ret3 = (c3 / entry_close - 1.0) * 100.0
                stats_by_strategy[strat]["t3_rets"].append(ret3)
                if b0 and b3:
                    stats_by_strategy[strat]["t3_excess"].append(ret3 - (b3 / b0 - 1.0) * 100.0)

    summary = {}
    for strat, bucket in stats_by_strategy.items():
        t1 = bucket["t1_rets"]
        t3 = bucket["t3_rets"]
        summary[strat] = {
            "t1_count": len(t1),
            "t1_win_rate": round(sum(1 for x in t1 if x > 0) / len(t1) * 100, 1) if t1 else None,
            "t1_avg_ret": round(sum(t1) / len(t1), 2) if t1 else None,
            "t1_avg_excess": round(sum(bucket["t1_excess"]) / len(bucket["t1_excess"]), 2)
            if bucket["t1_excess"]
            else None,
            "t3_count": len(t3),
            "t3_win_rate": round(sum(1 for x in t3 if x > 0) / len(t3) * 100, 1) if t3 else None,
            "t3_avg_ret": round(sum(t3) / len(t3), 2) if t3 else None,
            "t3_avg_excess": round(sum(bucket["t3_excess"]) / len(bucket["t3_excess"]), 2)
            if bucket["t3_excess"]
            else None,
        }

    return {"strategy_stats": summary, "today_signals": today_signals}


def _fetch_top100_continuity(conn: sqlite3.Connection, dates: list[str]) -> dict:
    """计算近 5 日 TOP100 重合度、行业分布及 AI 主线聚类。"""
    recent_dates = dates[-5:] if len(dates) >= 5 else dates
    placeholders = ",".join("?" for _ in recent_dates)

    rows = conn.execute(
        f"""
        SELECT t.date, t.ts_code, t.name, t.amount, t.pct_chg,
               COALESCE(NULLIF(si.industry_l3, ''), NULLIF(si.industry_l2, ''), NULLIF(si.industry_l1, ''), '未知') AS ind
        FROM top_100_history t
        LEFT JOIN stock_industries si ON t.ts_code = si.ts_code
        WHERE t.date IN ({placeholders})
        ORDER BY t.date ASC, t.amount DESC
        """,
        recent_dates,
    ).fetchall()

    by_date: dict[str, list[tuple]] = {d: [] for d in recent_dates}
    for r in rows:
        by_date[r[0]].append(r)

    daily_stats = []
    prev_codes: set[str] | None = None
    freq_map: dict[str, dict] = {}
    for d in recent_dates:
        items = by_date.get(d, [])
        codes = {x[1] for x in items}
        overlap = len(codes & prev_codes) if prev_codes is not None else None
        prev_codes = codes

        ind_counts: dict[str, dict] = {}
        for _, code, name, amt, pct, ind in items:
            if ind not in ind_counts:
                ind_counts[ind] = {"count": 0, "amount": 0.0}
            ind_counts[ind]["count"] += 1
            ind_counts[ind]["amount"] += (amt or 0.0)
            if code not in freq_map:
                freq_map[code] = {"ts_code": code, "name": name, "ind": ind, "days": 0, "last_pct": pct, "last_amt": amt or 0.0}
            freq_map[code]["days"] += 1
            freq_map[code]["last_pct"] = pct
            freq_map[code]["last_amt"] = amt or 0.0
        top_inds = sorted(ind_counts.items(), key=lambda kv: (kv[1]["count"], kv[1]["amount"]), reverse=True)[:6]

        daily_stats.append(
            {
                "date": d,
                "count": len(items),
                "overlap_with_prev": overlap,
                "top_industries": [f"{k}({v['count']}只)" for k, v in top_inds],
            }
        )

    # 近 5 日常驻核心股（上榜 >= 4 天，按最新成交额排序取前 12）
    min_days = min(4, len(recent_dates))
    persistent_core = sorted(
        [v for v in freq_map.values() if v["days"] >= min_days],
        key=lambda x: (x["days"], x["last_amt"]),
        reverse=True,
    )[:12]

    # 当日新进 / 掉出 TOP100 异动股（各取前 8）
    entered_today = []
    exited_today = []
    if len(recent_dates) >= 2:
        last_items = by_date.get(recent_dates[-1], [])
        prev_items = by_date.get(recent_dates[-2], [])
        last_set = {x[1] for x in last_items}
        prev_set = {x[1] for x in prev_items}
        entered_today = [
            {"ts_code": x[1], "name": x[2], "ind": x[5], "pct_chg": x[4]}
            for x in last_items
            if x[1] not in prev_set
        ][:8]
        exited_today = [
            {"ts_code": x[1], "name": x[2], "ind": x[5], "prev_pct_chg": x[4]}
            for x in prev_items
            if x[1] not in last_set
        ][:8]

    # 最近 3 日 AI 主线雷达摘要
    radar_dates = recent_dates[-3:]
    r_ph = ",".join("?" for _ in radar_dates)
    radar_rows = conn.execute(
        f"SELECT date, theme_clusters FROM ai_radar_reports WHERE date IN ({r_ph}) ORDER BY date DESC",
        radar_dates,
    ).fetchall()
    radar_summaries = []
    for d, raw in radar_rows:
        try:
            obj = json.loads(raw or "{}")
            clusters = [
                f"{c.get('cluster_name', '')}[{c.get('cluster_type', '')}]"
                for c in obj.get("clusters", [])[:5]
            ]
            radar_summaries.append(
                {
                    "date": d,
                    "market_summary": obj.get("market_summary", ""),
                    "clusters": clusters,
                }
            )
        except Exception:
            pass

    return {
        "daily_stats": daily_stats,
        "persistent_core": persistent_core,
        "entered_today": entered_today,
        "exited_today": exited_today,
        "radar_summaries": radar_summaries,
    }


def _fetch_watchlist_health(conn: sqlite3.Connection, dates: list[str], end_date: str) -> list[dict]:
    """检查 config/watchlist.json 中持仓/关注标的相对基准指数的超额与均线位置。"""
    wl_path = PROJECT_ROOT / "config" / "watchlist.json"
    if not wl_path.exists():
        return []
    try:
        data = json.loads(wl_path.read_text(encoding="utf-8"))
        items = data.get("items", [])
    except Exception:
        return []
    if not items:
        return []

    win_dates = dates[-6:] if len(dates) >= 6 else dates
    placeholders = ",".join("?" for _ in win_dates)
    codes = [it["ts_code"] for it in items if it.get("ts_code")]
    if not codes:
        return []

    c_ph = ",".join("?" for _ in codes)
    di_rows = conn.execute(
        f"""
        SELECT date, ts_code, close, ma5, ma10, ma20
        FROM daily_indicators
        WHERE date IN ({placeholders}) AND ts_code IN ({c_ph})
        ORDER BY date ASC
        """,
        win_dates + codes,
    ).fetchall()
    di_map: dict[str, list[tuple]] = {c: [] for c in codes}
    for r in di_rows:
        di_map[r[1]].append(r)

    rs_rows = conn.execute(
        f"SELECT date, ts_code, rs FROM rs_daily WHERE date IN ({placeholders}) AND ts_code IN ({c_ph})",
        win_dates + codes,
    ).fetchall()
    rs_map = {(r[0], r[1]): r[2] for r in rs_rows}

    benchmarks = sorted({it.get("benchmark") or _default_benchmark(it["ts_code"]) for it in items})
    b_ph = ",".join("?" for _ in benchmarks)
    idx_rows = conn.execute(
        f"SELECT date, ts_code, close, pct_chg FROM index_summary WHERE date IN ({placeholders}) AND ts_code IN ({b_ph}) ORDER BY date ASC",
        win_dates + benchmarks,
    ).fetchall()
    idx_map: dict[str, dict[str, tuple[float, float]]] = {b: {} for b in benchmarks}
    for d, b_code, c, pct in idx_rows:
        idx_map[b_code][d] = (c, pct)

    results = []
    for it in items:
        code = it.get("ts_code", "")
        if not code:
            continue
        bm = it.get("benchmark") or _default_benchmark(code)
        series = di_map.get(code, [])
        if len(series) < 2:
            results.append({"ts_code": code, "name": it.get("name", code), "status": it.get("status", ""), "error": "数据不足"})
            continue

        latest = series[-1]
        prev = series[-2]
        base = series[0]
        latest_d = latest[0]
        base_d = base[0]

        today_ret = (latest[2] / prev[2] - 1.0) * 100.0 if prev[2] else 0.0
        win_ret = (latest[2] / base[2] - 1.0) * 100.0 if base[2] else 0.0

        bm_today_pct = idx_map.get(bm, {}).get(latest_d, (None, None))[1]
        bm_latest_c = idx_map.get(bm, {}).get(latest_d, (None, None))[0]
        bm_base_c = idx_map.get(bm, {}).get(base_d, (None, None))[0]
        bm_win_ret = (bm_latest_c / bm_base_c - 1.0) * 100.0 if (bm_latest_c and bm_base_c) else None

        win_excess = (win_ret - bm_win_ret) if bm_win_ret is not None else None
        today_excess = (today_ret - bm_today_pct) if bm_today_pct is not None else None

        flags = []
        if win_excess is not None and win_excess <= -3.0:
            flags.append(f"近{len(series)-1}日跑输基准{win_excess:.1f}%")
        if bm_today_pct is not None and bm_today_pct >= 1.5 and today_ret < bm_today_pct - 1.5:
            flags.append("基准大涨但个股明显滞涨")
        if latest[5] and latest[2] < latest[5]:
            flags.append("跌破MA20")

        results.append(
            {
                "ts_code": code,
                "name": it.get("name", code),
                "status": it.get("status", "关注"),
                "benchmark_name": BENCHMARK_NAMES.get(bm, bm),
                "close": round(latest[2], 2),
                "today_ret": round(today_ret, 2),
                "win_days": len(series) - 1,
                "win_ret": round(win_ret, 2),
                "win_excess": round(win_excess, 2) if win_excess is not None else None,
                "today_excess": round(today_excess, 2) if today_excess is not None else None,
                "rs_latest": round(rs_map[(latest_d, code)], 2) if (latest_d, code) in rs_map else None,
                "above_ma20": bool(latest[5] and latest[2] >= latest[5]),
                "flags": flags,
            }
        )
    return results


def _fetch_xueqiu_focus(conn: sqlite3.Connection, end_date: str) -> list[dict]:
    end_hyphen = _fmt_date_hyphen(end_date)
    dates_rows = conn.execute(
        "SELECT DISTINCT date FROM xueqiu_summaries WHERE date <= ? ORDER BY date DESC LIMIT 3",
        (end_hyphen,),
    ).fetchall()
    if not dates_rows:
        return []
    xq_dates = [r[0] for r in dates_rows]
    ph = ",".join("?" for _ in xq_dates)
    rows = conn.execute(
        f"""
        SELECT date, user_name, mentions_sectors, mentions_stocks, summary
        FROM xueqiu_summaries
        WHERE date IN ({ph})
        ORDER BY date DESC, user_name ASC
        """,
        xq_dates,
    ).fetchall()
    return [
        {
            "date": r[0],
            "user_name": r[1],
            "sectors": r[2],
            "stocks": r[3],
            "summary": (r[4] or "")[:160],
        }
        for r in rows
    ]


def render_markdown(ctx: dict) -> str:
    lines = [
        f"# AlphaRadar 多日复盘确定性事实包 ({ctx['end_date']})",
        f"- 统计窗口: {ctx['dates'][0]} ~ {ctx['dates'][-1]}（共 {len(ctx['dates'])} 个交易日）",
        "",
        "## 1. 大盘与流动性温度序列",
        "| 日期 | 中证全指% | 上证% | 科创50% | 创业板% | 成交额(亿) | 量比 | 涨跌比 | width_50 | 250日新高 | 风格差 | 宽度闸门 |",
        "|------|-----------|-------|---------|---------|------------|------|--------|----------|-----------|--------|----------|",
    ]
    for m in ctx["macro_series"]:
        amt_yi = f"{m['total_amount']:.0f}" if m["total_amount"] else "-"
        lines.append(
            f"| {m['date']} | {m['zz_all_pct'] if m['zz_all_pct'] is not None else '-'} | "
            f"{m['sh_pct'] if m['sh_pct'] is not None else '-'} | "
            f"{m['kc50_pct'] if m['kc50_pct'] is not None else '-'} | "
            f"{m['cyb_pct'] if m['cyb_pct'] is not None else '-'} | "
            f"{amt_yi} | {m['amount_ratio'] if m['amount_ratio'] is not None else '-'} | "
            f"{round(m['advance_ratio'], 2) if m['advance_ratio'] is not None else '-'} | "
            f"{round(m['width_50'], 1) if m['width_50'] is not None else '-'} | "
            f"{m['count_250y'] if m['count_250y'] is not None else '-'} | "
            f"{round(m['style_delta'], 2) if m['style_delta'] is not None else '-'} | "
            f"{m['breadth_gate'] or '-'} |"
        )

    lines.append("")
    lines.append("## 2. 近期信号池真实反馈（T+1 / T+3 赚钱效应温度计）")
    stats = ctx["signal_feedback"]["strategy_stats"]
    if not stats:
        lines.append("- 窗口期内无历史信号样本。")
    else:
        for strat, s in stats.items():
            lines.append(
                f"- **{strat}**: T+1 样本 {s['t1_count']} 只 (胜率 {s['t1_win_rate']}%, 均收益 {s['t1_avg_ret']}%, 超额 {s['t1_avg_excess']}%) | "
                f"T+3 样本 {s['t3_count']} 只 (胜率 {s['t3_win_rate']}%, 均收益 {s['t3_avg_ret']}%, 超额 {s['t3_avg_excess']}%)"
            )

    today_sigs = ctx["signal_feedback"]["today_signals"]
    lines.append(f"\n### 当日新出信号 ({len(today_sigs)} 只)")
    if not today_sigs:
        lines.append("- 当日无新出信号。")
    else:
        for sg in today_sigs[:20]:
            c_str = "/".join(sg["concepts"]) if sg["concepts"] else "-"
            lines.append(
                f"- {sg['ts_code']} {sg['name']} ({sg['industry']}, {sg['strategy']}): "
                f"涨幅 {sg['pct_chg']}%, 量比 {sg['vol_ratio']}, RS {sg['rs_strength']}, 概念 [{c_str}]"
            )

    lines.append("")
    lines.append("## 3. 主线连续性与 TOP100 资金迁徙（近 5 日，东财 L3 行业）")
    for ds in ctx["top100_continuity"]["daily_stats"]:
        ov = f"与前日重合 {ds['overlap_with_prev']} 只" if ds["overlap_with_prev"] is not None else "基准日"
        lines.append(f"- {ds['date']} ({ov}): {', '.join(ds['top_industries'])}")

    p_core = ctx["top100_continuity"].get("persistent_core", [])
    if p_core:
        core_str = "、".join(f"{x['name']}({x['ind']},{x['days']}天,{x['last_pct']}%)" for x in p_core)
        lines.append(f"- **近5日常驻核心股**: {core_str}")
    entered = ctx["top100_continuity"].get("entered_today", [])
    if entered:
        ent_str = "、".join(f"{x['name']}({x['ind']},{x['pct_chg']}%)" for x in entered)
        lines.append(f"- **当日新进 TOP100**: {ent_str}")
    exited = ctx["top100_continuity"].get("exited_today", [])
    if exited:
        ext_str = "、".join(f"{x['name']}({x['ind']})" for x in exited)
        lines.append(f"- **当日掉出 TOP100**: {ext_str}")

    lines.append("\n### 近 3 日 AI 主线聚类摘要")
    for rd in ctx["top100_continuity"]["radar_summaries"]:
        lines.append(f"- {rd['date']}: {rd['market_summary']} | 聚类: {', '.join(rd['clusters'])}")

    lines.append("")
    lines.append("## 4. 持仓与关注股强弱体检")
    if not ctx["watchlist_health"]:
        lines.append("- `config/watchlist.json` 为空或未配置。")
    else:
        for w in ctx["watchlist_health"]:
            if "error" in w:
                lines.append(f"- {w['ts_code']} {w['name']} [{w['status']}]: {w['error']}")
                continue
            flag_str = f" [!] {'；'.join(w['flags'])}" if w["flags"] else " [正常]"
            lines.append(
                f"- {w['ts_code']} {w['name']} [{w['status']}] (基准:{w['benchmark_name']}): "
                f"现价 {w['close']}, 今日 {w['today_ret']}% (超额 {w['today_excess']}%), "
                f"近{w['win_days']}日 {w['win_ret']}% (超额 {w['win_excess']}%), "
                f"RS={w['rs_latest']}, {'站上MA20' if w['above_ma20'] else '低于MA20'}{flag_str}"
            )

    lines.append("")
    lines.append("## 5. 雪球大V近 3 日观点")
    if not ctx["xueqiu_focus"]:
        lines.append("- 近 3 日无雪球大V摘要记录。")
    else:
        for xq in ctx["xueqiu_focus"]:
            lines.append(f"- [{xq['date']}] {xq['user_name']} (板块:{xq['sectors'] or '-'}): {xq['summary']}")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="导出多日复盘确定性上下文")
    parser.add_argument("date", nargs="?", default=None, help="目标交易日 YYYYMMDD，默认最新交易日")
    parser.add_argument("--days", type=int, default=10, help="回溯交易日数，默认 10")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown", help="输出格式")
    parser.add_argument("--out", default=None, help="可选：写入指定文件路径")
    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"[FAIL] Database not found: {DB_PATH}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(str(DB_PATH))
    try:
        dates = _get_target_dates(conn, args.date, args.days)
        if not dates:
            print("[FAIL] No trading dates found in market_macro_daily.", file=sys.stderr)
            return 1
        end_date = dates[-1]

        ctx = {
            "end_date": end_date,
            "dates": dates,
            "macro_series": _fetch_macro_series(conn, dates),
            "signal_feedback": _fetch_signal_feedback(conn, dates, end_date),
            "top100_continuity": _fetch_top100_continuity(conn, dates),
            "watchlist_health": _fetch_watchlist_health(conn, dates, end_date),
            "xueqiu_focus": _fetch_xueqiu_focus(conn, end_date),
        }
    finally:
        conn.close()

    output = json.dumps(ctx, ensure_ascii=False, indent=2) if args.format == "json" else render_markdown(ctx)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output, encoding="utf-8")
        print(f"[OK] Review context saved to {out_path}")
    else:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
