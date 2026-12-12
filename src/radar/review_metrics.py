"""
AlphaRadar — 多日复盘公共只读指标模块
====================================
统一封装信号池 T+1/T+3 反馈统计与 TOP100 资金连续性/双热力图计算，
供 scripts/serve_local.py（本地看板）与 scripts/export_review_context.py（复盘上下文）
共同调用，避免口径分叉与代码重复。

核心原则：纯只读查询，不修改任何表，不调用 LLM，不参与选股打分。
"""

import json
import sqlite3


def _agg_returns(rets: list[float], exs: list[float]) -> dict:
    """聚合一组收益率与超额收益列表。"""
    n = len(rets)
    if n == 0:
        return {
            "count": 0,
            "win_rate": None,
            "avg_ret": None,
            "avg_excess": None,
            "low_sample": True,
        }
    return {
        "count": n,
        "win_rate": round(sum(1 for x in rets if x > 0) / n * 100.0, 1),
        "avg_ret": round(sum(rets) / n, 2),
        "avg_excess": round(sum(exs) / len(exs), 2) if exs else None,
        "low_sample": n < 5,
    }


def compute_signal_feedback(
    conn: sqlite3.Connection,
    dates: list[str],
    end_date: str,
) -> dict:
    """计算指定交易日窗口内信号池的真实反馈与当日新出信号。

    统一口径：
    - 严格过滤 is_hidden = 0
    - t1:      隔日溢价 close(T+1) / close(T) - 1（相对中证全指 000985.CSI 超额）
    - t3:      3日溢价  close(T+3) / close(T) - 1（相对中证全指超额）
    - t1o_t3c: 实盘接力 close(T+3) / open(T+1) - 1（反映盘后选股次日开盘买入持有至 T+3 收盘的真实体验）
    """
    if not dates:
        return {
            "window_days": 0,
            "start_date": end_date,
            "end_date": end_date,
            "strategies": {},
            "today_signals": [],
        }

    ph = ",".join("?" for _ in dates)
    sigs = conn.execute(
        f"""
        SELECT date, ts_code, name, industry, close, pct_chg, vol_ratio, rs_strength, strategy, scoring_json
        FROM signals
        WHERE date IN ({ph}) AND is_hidden = 0
        ORDER BY date ASC, rs_strength DESC
        """,
        dates,
    ).fetchall()

    codes = sorted({r[1] for r in sigs})
    price_map: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    if codes:
        c_ph = ",".join("?" for _ in codes)
        di_rows = conn.execute(
            f"SELECT date, ts_code, open, close FROM daily_indicators WHERE date IN ({ph}) AND ts_code IN ({c_ph})",
            dates + codes,
        ).fetchall()
        price_map = {(r[0], r[1]): (r[2], r[3]) for r in di_rows}

    idx_rows = conn.execute(
        f"SELECT date, open, close FROM index_summary WHERE date IN ({ph}) AND ts_code = '000985.CSI'",
        dates,
    ).fetchall()
    idx_map: dict[str, tuple[float | None, float | None]] = {
        r[0]: (r[1], r[2]) for r in idx_rows
    }
    date_idx = {d: i for i, d in enumerate(dates)}

    buckets: dict[str, dict] = {}
    today_signals: list[dict] = []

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

        if not entry_close or entry_close <= 0:
            continue
        i = date_idx.get(d)
        if i is None:
            continue

        if strat not in buckets:
            buckets[strat] = {
                "t1_ret": [],
                "t1_ex": [],
                "t3_ret": [],
                "t3_ex": [],
                "t1o_t3c_ret": [],
                "t1o_t3c_ex": [],
            }

        b0_close = idx_map.get(d, (None, None))[1]

        # T+1 隔日溢价: close(T+1) / close(T) - 1
        o1 = None
        b1_open = None
        if i + 1 < len(dates):
            d1 = dates[i + 1]
            o1, c1 = price_map.get((d1, code), (None, None))
            b1_open, b1_close = idx_map.get(d1, (None, None))
            if c1 is not None:
                r1 = (c1 / entry_close - 1.0) * 100.0
                buckets[strat]["t1_ret"].append(r1)
                if b0_close and b1_close:
                    buckets[strat]["t1_ex"].append(r1 - (b1_close / b0_close - 1.0) * 100.0)

        # T+3 溢价与实盘接力 (T+1开盘 -> T+3收盘)
        if i + 3 < len(dates):
            d3 = dates[i + 3]
            _, c3 = price_map.get((d3, code), (None, None))
            _, b3_close = idx_map.get(d3, (None, None))
            if c3 is not None:
                r3 = (c3 / entry_close - 1.0) * 100.0
                buckets[strat]["t3_ret"].append(r3)
                if b0_close and b3_close:
                    buckets[strat]["t3_ex"].append(r3 - (b3_close / b0_close - 1.0) * 100.0)

                if o1 and o1 > 0:
                    r_exec = (c3 / o1 - 1.0) * 100.0
                    buckets[strat]["t1o_t3c_ret"].append(r_exec)
                    if b1_open and b1_open > 0 and b3_close:
                        buckets[strat]["t1o_t3c_ex"].append(
                            r_exec - (b3_close / b1_open - 1.0) * 100.0
                        )

    strategies = {
        strat: {
            "t1": _agg_returns(b["t1_ret"], b["t1_ex"]),
            "t3": _agg_returns(b["t3_ret"], b["t3_ex"]),
            "t1o_t3c": _agg_returns(b["t1o_t3c_ret"], b["t1o_t3c_ex"]),
        }
        for strat, b in buckets.items()
    }

    return {
        "window_days": len(dates),
        "start_date": dates[0],
        "end_date": dates[-1],
        "strategies": strategies,
        "today_signals": today_signals,
    }


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def compute_top100_continuity(
    conn: sqlite3.Connection,
    dates: list[str],
    core_limit: int = 12,
    matrix_ind_limit: int = 8,
    matrix_concept_limit: int = 10,
) -> dict:
    """计算近 N 日 TOP100 跨日重合度、概念/L3 行业双热力图矩阵及常驻/进出标的。"""
    if not dates:
        return {
            "dates": [],
            "overlaps": [],
            "concepts": [],
            "industries": [],
            "daily_stats": [],
            "persistent_core": [],
            "entered_today": [],
            "exited_today": [],
        }

    ph = ",".join("?" for _ in dates)
    use_fixed_table = _has_table(conn, "top100_fixed_concepts")

    if use_fixed_table:
        concept_expr = """
            COALESCE(
                NULLIF(tfc.concept, ''),
                (SELECT sct.tag FROM stock_concept_tags sct
                 WHERE sct.ts_code = t.ts_code AND sct.source = 'top100_fixed' LIMIT 1),
                '未归类'
            ) AS concept
        """
        join_fixed = "LEFT JOIN top100_fixed_concepts tfc ON t.ts_code = tfc.ts_code"
    else:
        concept_expr = """
            COALESCE(
                (SELECT sct.tag FROM stock_concept_tags sct
                 WHERE sct.ts_code = t.ts_code AND sct.source = 'top100_fixed' LIMIT 1),
                '未归类'
            ) AS concept
        """
        join_fixed = ""

    rows = conn.execute(
        f"""
        SELECT t.date, t.ts_code, t.name, t.amount, t.pct_chg,
               COALESCE(NULLIF(si.industry_l3, ''), NULLIF(si.industry_l2, ''), NULLIF(si.industry_l1, ''), '未知') AS ind,
               {concept_expr}
        FROM top_100_history t
        LEFT JOIN stock_industries si ON t.ts_code = si.ts_code
        {join_fixed}
        WHERE t.date IN ({ph})
        ORDER BY t.date ASC, t.amount DESC
        """,
        dates,
    ).fetchall()

    by_date: dict[str, list[tuple]] = {d: [] for d in dates}
    for r in rows:
        by_date[r[0]].append(r)

    overlaps = []
    daily_stats = []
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

        ind_counts_day: dict[str, dict] = {}
        for _, code, name, amt, pct, ind, concept in items:
            if ind not in ind_counts_day:
                ind_counts_day[ind] = {"count": 0, "amount": 0.0}
            ind_counts_day[ind]["count"] += 1
            ind_counts_day[ind]["amount"] += amt or 0.0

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
                    "industry_l3": ind,
                    "days": 0,
                    "pct_chg": pct,
                    "last_pct": pct,
                    "amount": amt or 0.0,
                    "last_amt": amt or 0.0,
                }
            freq_map[code]["days"] += 1
            freq_map[code]["pct_chg"] = pct
            freq_map[code]["last_pct"] = pct
            freq_map[code]["amount"] = amt or 0.0
            freq_map[code]["last_amt"] = amt or 0.0

        top_inds = sorted(
            ind_counts_day.items(),
            key=lambda kv: (kv[1]["count"], kv[1]["amount"]),
            reverse=True,
        )[:6]
        daily_stats.append(
            {
                "date": d,
                "count": len(items),
                "overlap_with_prev": ov,
                "top_industries": [f"{k}({v['count']}只)" for k, v in top_inds],
            }
        )

    def _build_matrix(day_counts: dict[str, dict[str, int]], limit: int) -> list[dict]:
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

    industries = _build_matrix(ind_day_counts, limit=matrix_ind_limit)
    concepts = _build_matrix(concept_day_counts, limit=matrix_concept_limit)

    min_days = min(4, len(dates))
    persistent_core = sorted(
        [v for v in freq_map.values() if v["days"] >= min_days],
        key=lambda x: (x["days"], x["amount"]),
        reverse=True,
    )[:core_limit]

    entered_today = []
    exited_today = []
    if len(dates) >= 2:
        last_items = by_date.get(dates[-1], [])
        prev_items = by_date.get(dates[-2], [])
        last_set = {x[1] for x in last_items}
        prev_set = {x[1] for x in prev_items}
        entered_today = [
            {"ts_code": x[1], "name": x[2], "ind": x[5], "concept": x[6], "pct_chg": x[4]}
            for x in last_items
            if x[1] not in prev_set
        ][:8]
        exited_today = [
            {"ts_code": x[1], "name": x[2], "ind": x[5], "concept": x[6], "prev_pct_chg": x[4]}
            for x in prev_items
            if x[1] not in last_set
        ][:8]

    return {
        "dates": dates,
        "overlaps": overlaps,
        "concepts": concepts,
        "industries": industries,
        "daily_stats": daily_stats,
        "persistent_core": persistent_core,
        "entered_today": entered_today,
        "exited_today": exited_today,
    }
