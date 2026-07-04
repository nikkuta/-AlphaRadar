"""
AlphaRadar V3.13 — 信号池 AI 总结生成器（主线雷达输入风格版）
=================================================================
基于最近 N 个交易日入选信号池的股票名单，
输入格式与主线雷达统一（名称/代码/涨幅/成交额/K线标签），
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


def _compute_kline_mood(row: dict) -> str:
    """K线情绪底色判定（与主线雷达 theme_radar.py 保持一致）。"""
    open_p = float(row.get("open", 0))
    close = float(row.get("close", 0))
    high = float(row.get("high", 0))
    low = float(row.get("low", 0))
    pct_chg = float(row.get("pct_chg", 0))

    amplitude = high - low
    if amplitude <= 0:
        return "一字板"

    body_ratio = abs(close - open_p) / amplitude

    if body_ratio > 0.6 and pct_chg > 3:
        return "坚实大阳"
    elif pct_chg < -3:
        return "实体大阴"
    elif body_ratio < 0.3 and (high - max(close, open_p)) > amplitude * 0.5:
        return "长上影诱多"
    elif body_ratio < 0.3:
        return "十字星"
    elif pct_chg > 5:
        return "大阳突破"
    elif pct_chg < -5:
        return "大阴破位"
    else:
        return "中性"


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
    """加载指定日期的信号基础字段，并计算 K线标签。

    返回: {date: [{rank, ts_code, name, pct_chg, amount, mood}, ...]}
    """
    import sqlite3
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" * len(dates))
        rows = conn.execute(
            f"SELECT date, ts_code, name, open, high, low, close, pct_chg, amount FROM signals "
            f"WHERE date IN ({placeholders}) ORDER BY date, amount DESC",
            dates,
        ).fetchall()

        result: Dict[str, List[Dict[str, Any]]] = {d: [] for d in dates}
        for r in rows:
            row_dict = {
                "open": r["open"],
                "high": r["high"],
                "low": r["low"],
                "close": r["close"],
                "pct_chg": r["pct_chg"],
            }
            result[r["date"]].append({
                "ts_code": r["ts_code"],
                "name": r["name"] or "",
                "pct_chg": r["pct_chg"] if r["pct_chg"] is not None else 0.0,
                "amount": r["amount"] if r["amount"] is not None else 0.0,
                "mood": _compute_kline_mood(row_dict),
            })
        return result
    finally:
        conn.close()


def _format_daily_signals(signal_map: Dict[str, List[Dict[str, Any]]]) -> str:
    """把每日信号格式化为与主线雷达统一的文本。"""
    lines = []
    for date in sorted(signal_map.keys()):
        stocks = signal_map[date]
        lines.append(f"===== {date} 信号池（共 {len(stocks)} 只）=====")
        for i, s in enumerate(stocks, 1):
            amount_yi = s["amount"] / 1e8  # 转为亿
            pct_str = f"{s['pct_chg']:+.1f}%"
            lines.append(
                f"#{i} {s['name']}({s['ts_code']}) "
                f"涨幅{pct_str} 成交额{amount_yi:.1f}亿 [{s['mood']}]"
            )
        lines.append("")
    return "\n".join(lines)


def _build_prompt(signal_map: Dict[str, List[Dict[str, Any]]]) -> str:
    """构建与主线雷达输入风格统一的单条 Prompt。"""
    data_text = _format_daily_signals(signal_map)

    return f"""你是 A 股顶级量化私募的盘后分析大脑。请基于游资视角的当前产业逻辑（无视死板申万分类），对以下近几日入选信号池的股票进行语义聚类和趋势总结。

{data_text}

## 分析要求

1. **数据来源限制**：你只能使用我提供的信号池股票，严禁引入列表外的股票。
2. **聚类逻辑**：基于股票名称、行业属性和 K 线强度，将股票归入具体产业主题。例如：
   - 半导体设备、半导体材料、光刻胶、硅片 → 合并为 **半导体**
   - 新能源汽车、汽车电子、充电桩、锂电池 → 合并为 **汽车产业链**
   - 创新药、生物医药、ADC、双抗 → 合并为 **创新药/医药**
3. **趋势判断**：对每个主题判断：
   - **新出现**：最后 1-2 天才首次出现
   - **持续活跃**：连续多天出现且保持强度
   - **降温/消退**：前几天有、最近减少或消失
4. **命名规范**：使用游资式精准命名，如"北美 AI 光模块"、"华为智选车产业链"、"固态电池新技术"，避免"通信设备"等宽泛词汇。

## 输出格式

必须输出标准 JSON：

{{
  "clusters": [
    {{
      "name": "半导体",
      "merged_concepts": ["半导体设备", "半导体材料", "光刻胶", "硅片"],
      "stocks": ["康强电子", "立昂微", "澜起科技"],
      "trend": "持续活跃，但信号强度有所减弱"
    }}
  ],
  "summary": "本周新出现板块为机器人、券商、国企改革、工业母机、智能电网、风电等，其中机器人信号最强。持续活跃板块以半导体和汽车产业链为主，但半导体内部信号有所降温。降温板块包括 5G、CPO、光刻机、军工、算力等，需警惕退潮风险。选股启示：关注机器人产业链的扩散机会，同时留意半导体板块内部分化后的低吸机会。"
}}

summary 必须包含：新出现板块、持续活跃板块、降温板块、选股启示。只基于输入数据，不虚构未出现的板块。"""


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

    prompt = _build_prompt(signal_map)

    print("[SIGNAL_POOL_SUM] 调用 DeepSeek 按主线雷达风格分析信号池...")
    result = _call_deepseek_json(
        [{"role": "user", "content": prompt}],
        model=_DEFAULT_MODEL,
        max_tokens=1500,
    )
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
