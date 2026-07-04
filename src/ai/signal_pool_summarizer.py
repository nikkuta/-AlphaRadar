"""
AlphaRadar V3.13 — 信号池 AI 总结生成器（单阶段版）
======================================================
基于最近 N 个交易日入选信号池的股票名单（名称 + 行业 + 涨幅），
由 LLM 一次性完成板块识别、聚类和趋势总结。

不再依赖 concept_only.py 的个股 AI 概念标签，
信号池表格"概念"列和信号池 AI 总结的概念簇允许来自不同口径。

输出结构直接适配 signal_pool_summaries 表。
"""
import json
import sys
from pathlib import Path
from datetime import datetime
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

# 信号池总结使用 deepseek-chat，稳定支持 JSON 输出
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
                    import time
                    time.sleep(1)
                    continue
                return None
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return json.loads(content)
        except json.JSONDecodeError as e:
            print(f"[SIGNAL_POOL_SUM] JSON decode error: {e}")
            if attempt < _MAX_RETRIES:
                import time
                time.sleep(1)
                continue
            return None
        except Exception as e:
            print(f"[SIGNAL_POOL_SUM] Failed to call DeepSeek: {e}")
            if attempt < _MAX_RETRIES:
                import time
                time.sleep(1)
                continue
            return None

    return None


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


def _load_signals_raw(dates: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """加载指定日期的信号基础字段。

    返回: {date: [{ts_code, name, industry, pct_chg, amount}, ...]}
    """
    import sqlite3
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" * len(dates))
        rows = conn.execute(
            f"SELECT date, ts_code, name, industry, pct_chg, amount FROM signals "
            f"WHERE date IN ({placeholders}) ORDER BY date, amount DESC",
            dates,
        ).fetchall()

        result: Dict[str, List[Dict[str, Any]]] = {d: [] for d in dates}
        for r in rows:
            result[r["date"]].append({
                "ts_code": r["ts_code"],
                "name": r["name"] or "",
                "industry": r["industry"] or "—",
                "pct_chg": r["pct_chg"] if r["pct_chg"] is not None else 0.0,
                "amount": r["amount"] if r["amount"] is not None else 0.0,
            })
        return result
    finally:
        conn.close()


def _format_daily_signals(signal_map: Dict[str, List[Dict[str, Any]]]) -> str:
    """把每日信号格式化为 LLM 可读的文本。"""
    lines = []
    for date in sorted(signal_map.keys()):
        stocks = signal_map[date]
        lines.append(f"【{date} 信号池】共 {len(stocks)} 只股票")
        for s in stocks:
            pct = s["pct_chg"]
            pct_str = f"{pct:+.2f}%" if pct is not None else "—"
            lines.append(f"- {s['name']} | 行业: {s['industry']} | 涨幅: {pct_str}")
        lines.append("")
    return "\n".join(lines)


def _format_prompt(signal_map: Dict[str, List[Dict[str, Any]]], dates: List[str]) -> tuple:
    """构造 system + user prompt。"""
    if not dates:
        return None, None

    user_content = _format_daily_signals(signal_map)

    system_content = """You are an A-share market analyst. You will be given the list of momentum-screened stocks for the last several trading days, including stock name, industry, and daily gain.

Your task:
1. Internally group the stocks into high-level sector/theme clusters (e.g., 半导体, 汽车产业链, 创新药/医药, 券商, 机器人, 国企改革).
2. Identify:
   - Newly emerging sectors in the latest day
   - Persistently active sectors and their trend
   - Cooling/fading sectors
3. Output a human-readable Chinese summary for traders.

Output strictly as JSON with this structure:
{
  "clusters": [
    {
      "name": "半导体",
      "stocks": ["康强电子", "立昂微"],
      "trend": "持续活跃，但信号强度减弱"
    }
  ],
  "summary": "本周新出现板块为机器人、券商... 选股启示：..."
}

Rules:
- Only analyze stocks provided in the input. Do not invent stocks or sectors with zero signals.
- Merge similar concepts aggressively (e.g., 半导体设备/材料/封测 all belong to 半导体).
- Summary must be 3-6 sentences and include: new sectors, persistent sectors, cooling sectors, and stock-picking implication.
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
    signal_map = _load_signals_raw(dates)
    total_signals = sum(len(v) for v in signal_map.values())
    if total_signals == 0:
        print(f"[WARN] {trade_date} 无信号数据，跳过总结")
        return None

    system_msg, user_msg = _format_prompt(signal_map, dates)
    if not system_msg:
        return None

    print("[SIGNAL_POOL_SUM] 调用 DeepSeek 分析信号池并生成总结...")
    result = _call_deepseek_json([system_msg, user_msg], model=_DEFAULT_MODEL)
    if not result:
        print("[ERROR] DeepSeek 调用失败，无法生成总结")
        return None

    clusters = result.get("clusters", []) if isinstance(result.get("clusters"), list) else []
    summary = str(result.get("summary", "")).strip()

    if not summary:
        print("[ERROR] DeepSeek 返回 summary 为空")
        return None

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return {
        "date": trade_date,
        "summary": summary,
        "clusters": json.dumps(clusters, ensure_ascii=False),
        "raw_stats": json.dumps({"dates": dates, "total_signals": total_signals}, ensure_ascii=False),
        "model": _DEFAULT_MODEL,
        "generated_at": generated_at,
    }
