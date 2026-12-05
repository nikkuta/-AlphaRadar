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
import re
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

from config.settings import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
)  # noqa: E402
from core.db import get_connection  # noqa: E402

# 信号池总结模型跟随统一配置，避免与 .env 中 DEEPSEEK_MODEL 不一致导致 400
_DEFAULT_MODEL = DEEPSEEK_MODEL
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
        # deepseek-v4-pro 默认开启思考(thinking)，推理 token 会吃满 max_tokens，
        # 导致 content 恒为空(finish_reason=length)。与 theme_radar / xueqiu_summarizer
        # 保持一致，显式关闭思考。
        "thinking": {"type": "disabled"},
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
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if not content:
                print(f"[SIGNAL_POOL_SUM] 空响应: finish_reason={choice.get('finish_reason')} "
                      f"usage={data.get('usage')}")
                if attempt < _MAX_RETRIES:
                    import time
                    time.sleep(1)
                    continue
                return None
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
            f"WHERE date IN ({placeholders}) AND strategy = 'MomentumCoarseFilter' ORDER BY date, amount DESC",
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
            # Tushare amount 单位为千元，1e5 千元 = 1 亿元
            amount_yi = s["amount"] / 1e5
            pct_str = f"{s['pct_chg']:+.1f}%"
            lines.append(
                f"#{i} {s['name']}({s['ts_code']}) "
                f"涨幅{pct_str} 成交额{amount_yi:.1f}亿 [{s['mood']}]"
            )
        lines.append("")
    return "\n".join(lines)


def _clean_summary(summary: str) -> str:
    """清理 LLM summary 中多余的空类别表述，使文本更紧凑。

    例如：
      - "今日新出现板块：无；" → 删除
      - "今日加强板块无；" → 删除
    """
    if not summary:
        return summary

    # 删除 "今日新出现板块：无"、"今日加强板块无" 等表述（含中文冒号、分号、句号）
    summary = re.sub(
        r"今日(?:新出现|加强|减弱|消失)板块[：:]?无[；;。\.]?",
        "",
        summary,
    )

    # 清理连续分号/顿号/空格
    summary = re.sub(r"[；;、]+", "；", summary)
    summary = re.sub(r"；\s*；", "；", summary)
    summary = re.sub(r"今日变化：\s*；", "今日变化：", summary)
    summary = re.sub(r"；\s*$", "", summary)
    summary = re.sub(r"；\s*(\n\n|$)", r"\1", summary)

    # 将分号统一转为逗号（LLM 常把顿号列表写成分号）
    summary = summary.replace('；', '，')
    summary = re.sub(r"，+", "，", summary)
    summary = re.sub(r"，\s*）", "）", summary)

    # 清理多余空行
    summary = re.sub(r"\n{3,}", "\n\n", summary)

    return summary.strip()


def _build_prompt(signal_map: Dict[str, List[Dict[str, Any]]]) -> str:
    """构建单日信号池分析 Prompt。

    summary 固定三段：总览、强势概念、选股启示。
    强势概念以入选股票数量为主，概念内总成交额为辅。
    """
    data_text = _format_daily_signals(signal_map)
    trade_date = max(signal_map.keys())
    total_signals = sum(len(v) for v in signal_map.values())

    sparse_hint = ""
    if total_signals < 3:
        sparse_hint = "总览中需追加：\"（当日信号稀疏，概念分布参考价值有限）\""

    return f"""你是 A 股顶级量化私募的盘后分析大脑。请基于游资视角的当前产业逻辑（无视死板申万分类），对 {trade_date} 当日入选信号池的股票进行概念归类和强度分析。

{data_text}

## 分析要求

1. **数据来源限制**：只能使用我提供的 {trade_date} 当日股票，严禁引入列表外股票。
2. **聚类逻辑**：基于股票名称、行业属性和 K 线强度，将股票归入具体产业主题。例如：
   - 半导体设备、半导体材料、光刻胶、硅片 → 合并为 **半导体**
   - 机器人、减速器、传感器、机器视觉 → 合并为 **机器人**
   - 创新药、生物医药、ADC、双抗 → 合并为 **创新药/医药**
3. **命名规范**：使用游资式精准命名，如"北美 AI 光模块"、"华为智选车产业链"、"固态电池新技术"，避免"通信设备"等宽泛词汇。
4. **强度判断**：以该概念当日入选股票数量为主，概念内总成交额为辅，判断哪个概念最强势。

## 输出格式

必须输出标准 JSON：

{{
  "clusters": [
    {{
      "name": "机器人",
      "merged_concepts": ["机器人", "减速器", "机器视觉"],
      "stocks": ["双环传动", "奥比中光-W", "凌云光"],
      "trend": "当日最强，3只同时入池，扩散明显"
    }}
  ],
  "summary": "今日信号池共8只，主要集中在机器人（含机器视觉）和半导体两大方向，机器人板块占优。\\n\\n强势概念：机器人 / 机器视觉（3只同时入池，覆盖减速器、3D视觉、机器视觉分支，代表股：奥比中光-W / 凌云光）。\\n\\n选股启示：机器人产业链仍是今日最强方向，关注减速器、机器视觉等细分支的持续性，半导体仍有核心标活跃，但内部出现分化，可留意低吸机会。"
}}

summary 必须严格按以下三段输出，段与段之间用"\\n\\n"分隔，不要有其他段落：
1. **今日信号池总览**：格式为\"今日信号池共X只，主要集中在...方向，...板块占优/最强。\" {sparse_hint}
2. **强势概念**：只输出最强势的1-2个概念。格式为\"强势概念：概念名（N只同时入池，覆盖...分支，代表股：股票名 / 股票名）。\" 列表项统一使用顿号\"、\"分隔，不要使用分号\"；\"。
3. **选股启示**：1条简短、可执行的建议。列表项同样统一使用顿号\"、\"分隔，不要使用分号\"；\"。

只基于输入数据，不虚构未出现的板块。"""


def summarize_signal_pool(trade_date: str, lookback_days: int = 5) -> Optional[Dict[str, Any]]:
    """生成指定日期的信号池 AI 总结（单日分析版）。

    仅分析 trade_date 当日入选信号，输出三段式 summary。
    lookback_days 参数保留仅用于兼容 CLI，不再参与分析。
    返回结构化字典，可直接写入 signal_pool_summaries 表。
    """
    print(f"[SIGNAL_POOL_SUM] 生成 {trade_date} 信号池总结（仅分析当日）")

    signal_map = _load_signals_raw([trade_date])
    total_signals = sum(len(v) for v in signal_map.values())
    if total_signals == 0:
        print(f"[WARN] {trade_date} 无信号数据，跳过总结")
        return None

    prompt = _build_prompt(signal_map)

    print("[SIGNAL_POOL_SUM] 调用 DeepSeek 分析当日信号池概念分布...")
    result = _call_deepseek_json(
        [{"role": "user", "content": prompt}],
        model=_DEFAULT_MODEL,
        max_tokens=1200,
    )
    if not result:
        print("[ERROR] DeepSeek 调用失败，无法生成总结")
        return None

    clusters = result.get("clusters", []) if isinstance(result.get("clusters"), list) else []
    summary = _clean_summary(str(result.get("summary", "")).strip())

    if not summary:
        print("[ERROR] DeepSeek 返回 summary 为空")
        return None

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return {
        "date": trade_date,
        "summary": summary,
        "clusters": json.dumps(clusters, ensure_ascii=False),
        "raw_stats": json.dumps({"dates": [trade_date], "total_signals": total_signals}, ensure_ascii=False),
        "model": _DEFAULT_MODEL,
        "generated_at": generated_at,
    }
