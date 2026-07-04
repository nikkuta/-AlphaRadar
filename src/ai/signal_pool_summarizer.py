"""
AlphaRadar V3.13 — 信号池 AI 总结生成器
=========================================
基于最近 N 个交易日的 signals AI 概念标签，由 LLM 自动：
  1. 归并相似概念为簇（如半导体设备/材料/封测 → 半导体）
  2. 识别新出现、持续活跃、降温板块
  3. 输出人话总结

输出结构直接适配 signal_pool_summaries 表。
"""
import json
import os
import sys
import time
from pathlib import Path
from datetime import datetime
from collections import defaultdict
from typing import Dict, Any, List, Optional

import requests

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_CONFIG_DIR, _SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL  # noqa: E402
from core.db import get_connection  # noqa: E402

# 信号池总结使用 deepseek-chat（和 concept_tagger 一致），稳定支持 JSON 输出
_DEFAULT_MODEL = "deepseek-chat"
_API_TIMEOUT = 90
_MAX_RETRIES = 2


def _call_deepseek_json(messages: list, model: str = _DEFAULT_MODEL, max_tokens: int = 1200, temperature: float = 0.3) -> Optional[dict]:
    """调用 DeepSeek Chat API，返回 JSON 对象。"""
    if not DEEPSEEK_API_KEY:
        print("[SIGNAL_POOL_SUM] DEEPSEEK_API_KEY not configured")
        return None

    url = f"{DEEPSEEK_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }

    for attempt in range(_MAX_RETRIES + 1):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=_API_TIMEOUT)
            if resp.status_code != 200:
                print(f"[SIGNAL_POOL_SUM] DeepSeek returned {resp.status_code}: {resp.text[:500]}")
                if attempt < _MAX_RETRIES:
                    time.sleep(1)
                    continue
                return None
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return json.loads(content)
        except json.JSONDecodeError as e:
            print(f"[SIGNAL_POOL_SUM] JSON decode error: {e}")
            if attempt < _MAX_RETRIES:
                time.sleep(1)
                continue
            return None
        except Exception as e:
            print(f"[SIGNAL_POOL_SUM] Failed to call DeepSeek: {e}")
            if attempt < _MAX_RETRIES:
                time.sleep(1)
                continue
            return None

    return None


def _extract_concepts_from_scoring_json(scoring_json: str) -> List[str]:
    """从 scoring_json 中提取 AI 概念标签列表。"""
    if not scoring_json:
        return []
    try:
        data = json.loads(scoring_json)
    except Exception:
        return []

    engine = data.get("scoring_engine") if isinstance(data.get("scoring_engine"), dict) else {}
    tags = engine.get("ai_concepts") if isinstance(engine.get("ai_concepts"), list) else []

    concepts = []
    for t in tags:
        if isinstance(t, dict):
            tag = str(t.get("tag", "")).strip()
        elif isinstance(t, str):
            tag = t.strip()
        else:
            tag = ""
        if tag:
            concepts.append(tag)
    return concepts


def _get_lookback_dates(end_date: str, lookback_days: int) -> List[str]:
    """从 signals 表中取 end_date 前 lookback_days 个有数据的交易日。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT DISTINCT date FROM signals WHERE date <= ? ORDER BY date DESC LIMIT ?",
            (end_date, lookback_days),
        ).fetchall()
        dates = [r[0] for r in rows]
        return sorted(dates)
    finally:
        conn.close()


def _load_signal_concepts(dates: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """加载指定日期的信号及其概念/行业。

    返回: {date: [{ts_code, name, concepts: [...], industry}, ...]}
    """
    conn = get_connection()
    conn.row_factory = __import__("sqlite3").Row
    try:
        result: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        placeholders = ",".join("?" * len(dates))
        rows = conn.execute(
            f"SELECT date, ts_code, name, industry, scoring_json FROM signals "
            f"WHERE date IN ({placeholders}) ORDER BY date, ts_code",
            dates,
        ).fetchall()
        for r in rows:
            concepts = _extract_concepts_from_scoring_json(r["scoring_json"])
            # 若无 AI 概念，用行业作为降级
            fallback_used = False
            if not concepts and r["industry"]:
                concepts = [r["industry"].strip()]
                fallback_used = True
            result[r["date"]].append({
                "ts_code": r["ts_code"],
                "name": r["name"],
                "industry": r["industry"] or "",
                "concepts": concepts,
                "fallback_used": fallback_used,
            })
        return dict(result)
    finally:
        conn.close()


def _build_stats(signal_concepts: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """构建概念统计。"""
    dates = sorted(signal_concepts.keys())
    if not dates:
        return {}

    # 每天每个概念的股票数
    daily_concept_counts: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    # 每个概念涉及的股票集合（去重）
    concept_stocks: Dict[str, set] = defaultdict(set)
    # 概念首次/末次出现日期
    concept_first_date: Dict[str, str] = {}
    concept_last_date: Dict[str, str] = {}

    for date in dates:
        for stock in signal_concepts.get(date, []):
            for concept in stock.get("concepts", []):
                daily_concept_counts[date][concept] += 1
                concept_stocks[concept].add(stock["ts_code"])
                if concept not in concept_first_date:
                    concept_first_date[concept] = date
                concept_last_date[concept] = date

    # 总次数和跨天活跃度
    concept_total_counts = {}
    concept_active_days = {}
    for concept, stocks in concept_stocks.items():
        total = sum(daily_concept_counts[d].get(concept, 0) for d in dates)
        active_days = sum(1 for d in dates if daily_concept_counts[d].get(concept, 0) > 0)
        concept_total_counts[concept] = total
        concept_active_days[concept] = active_days

    last_date = dates[-1]
    prev_dates = dates[:-1]

    # 新面孔：最后一天首次出现
    new_concepts = [c for c in concept_stocks if concept_first_date[c] == last_date]
    # 降温：前几天有但最后一天没有
    fading_concepts = [
        c for c in concept_stocks
        if concept_last_date[c] != last_date and any(daily_concept_counts[d].get(c, 0) > 0 for d in prev_dates)
    ]
    # 持续活跃：跨所有天都有，或最后一天仍有且出现天数 >= 2
    active_concepts = [
        c for c in concept_stocks
        if concept_active_days[c] >= 2 and concept_last_date[c] == last_date
    ]

    return {
        "dates": dates,
        "daily_concept_counts": {d: dict(daily_concept_counts[d]) for d in dates},
        "concept_total_counts": concept_total_counts,
        "concept_active_days": concept_active_days,
        "concept_unique_stocks": {c: len(s) for c, s in concept_stocks.items()},
        "new_concepts": sorted(new_concepts, key=lambda c: concept_total_counts.get(c, 0), reverse=True),
        "fading_concepts": sorted(fading_concepts, key=lambda c: concept_total_counts.get(c, 0), reverse=True),
        "active_concepts": sorted(active_concepts, key=lambda c: concept_total_counts.get(c, 0), reverse=True),
        "total_signals": sum(len(signal_concepts[d]) for d in dates),
        "daily_signal_counts": {d: len(signal_concepts[d]) for d in dates},
    }


def _format_prompt(stats: Dict[str, Any]) -> tuple:
    """构造 system + user prompt。"""
    dates = stats.get("dates", [])
    if not dates:
        return None, None

    lines = [f"近{len(dates)}日（{dates[0]} 至 {dates[-1]}）信号池概念统计："]
    lines.append("")

    # 每日概念计数
    lines.append("【每日概念股票数】")
    for d in dates:
        counts = stats["daily_concept_counts"].get(d, {})
        if not counts:
            lines.append(f"{d}: 无")
            continue
        sorted_counts = sorted(counts.items(), key=lambda x: x[1], reverse=True)
        items = ", ".join(f"{c}={n}" for c, n in sorted_counts)
        lines.append(f"{d}: {items}")
    lines.append("")

    # 汇总
    lines.append("【概念汇总（出现股票数/总次数/活跃天数）】")
    sorted_total = sorted(stats["concept_total_counts"].items(), key=lambda x: x[1], reverse=True)
    for concept, total in sorted_total:
        stocks = stats["concept_unique_stocks"].get(concept, 0)
        days = stats["concept_active_days"].get(concept, 0)
        lines.append(f"- {concept}: {stocks}只 / {total}次 / {days}天")
    lines.append("")

    if stats["new_concepts"]:
        lines.append(f"【最后一天新出现概念】{', '.join(stats['new_concepts'])}")
    if stats["fading_concepts"]:
        lines.append(f"【降温/消失概念】{', '.join(stats['fading_concepts'])}")
    if stats["active_concepts"]:
        lines.append(f"【持续活跃概念】{', '.join(stats['active_concepts'])}")

    user_content = "\n".join(lines)

    system_content = """You are an A-share market analyst. Given daily concept statistics from a stock signal pool over the past N trading days, perform two tasks:

1. **Cluster similar concepts** into high-level themes. For example, merge "半导体设备", "半导体材料", "功率半导体", "IGBT", "汽车芯片", "AI芯片", "EDA", "芯片设计" into "半导体"; merge "新能源汽车", "汽车电子", "充电桩", "锂电池" into "汽车产业链"; merge "创新药", "生物医药" into "创新药/医药".

2. **Output a human-readable summary** in Chinese that includes:
   - Newly emerging sectors in the latest day
   - Persistently active sectors and their trend
   - Cooling/fading sectors
   - Stock-picking implication

Output strictly as JSON with this structure:
{
  "clusters": [
    {
      "name": "半导体",
      "merged_concepts": ["半导体设备", "半导体材料", "功率半导体", "IGBT", "汽车芯片", "AI芯片", "EDA", "芯片设计"],
      "trend": "持续活跃，但近期信号强度有所减弱"
    }
  ],
  "summary": "本周新出现板块为机器人、券商、国企改革、工业母机、智能电网、风电等，其中机器人信号最强。持续活跃板块以半导体和汽车产业链为主，但半导体内部信号有所降温。降温板块包括 5G、CPO、光刻机、军工、算力等，需警惕退潮风险。选股启示：关注机器人产业链的扩散机会，同时留意半导体板块内部分化后的低吸机会。"
}

Rules:
- Only use concepts present in the input. Do not invent sectors with zero signals.
- Merge synonyms aggressively to avoid double counting.
- Keep trend descriptions concise (one sentence each).
- Summary should be 3-6 sentences, useful for traders.
- Output strictly valid JSON."""

    return {"role": "system", "content": system_content}, {"role": "user", "content": user_content}


def summarize_signal_pool(trade_date: str, lookback_days: int = 5) -> Optional[Dict[str, Any]]:
    """生成指定日期的信号池 AI 总结。

    返回结构化字典，可直接写入 signal_pool_summaries 表。
    """
    print(f"[SIGNAL_POOL_SUM] 生成 {trade_date} 信号池总结，回看 {lookback_days} 个交易日")

    dates = _get_lookback_dates(trade_date, lookback_days)
    if len(dates) < 2:
        print(f"[WARN] {trade_date} 历史信号不足（仅 {len(dates)} 天），跳过总结")
        return None

    print(f"[SIGNAL_POOL_SUM] 使用历史日期: {', '.join(dates)}")
    signal_concepts = _load_signal_concepts(dates)
    stats = _build_stats(signal_concepts)

    if not stats or not stats.get("concept_total_counts"):
        print(f"[WARN] {trade_date} 无有效概念数据，跳过总结")
        return None

    system_msg, user_msg = _format_prompt(stats)
    if not system_msg:
        return None

    print("[SIGNAL_POOL_SUM] 调用 DeepSeek 归并概念并生成总结...")
    result = _call_deepseek_json([system_msg, user_msg], model=_DEFAULT_MODEL)
    if not result:
        print("[ERROR] DeepSeek 调用失败，无法生成总结")
        return None

    clusters = result.get("clusters", []) if isinstance(result.get("clusters"), list) else []
    summary = str(result.get("summary", "")).strip()

    # 基本校验
    if not summary:
        print("[ERROR] DeepSeek 返回 summary 为空")
        return None

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return {
        "date": trade_date,
        "summary": summary,
        "clusters": json.dumps(clusters, ensure_ascii=False),
        "raw_stats": json.dumps(stats, ensure_ascii=False),
        "model": _DEFAULT_MODEL,
        "generated_at": generated_at,
    }
