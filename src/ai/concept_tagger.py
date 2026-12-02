"""
AlphaRadar AI 概念标签生成器
==============================
基于 DeepSeek API 为股票生成市场概念标签。

用法:
    from ai.concept_tagger import tag_stock, tag_stocks_batch
    tags = tag_stock(ts_code="300308.SZ", name="中际旭创", industry="通信设备")
"""

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

# 兼容直接运行和通过 pipeline 导入
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT / "config") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "config"))
if str(_PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from concurrent.futures import ThreadPoolExecutor, as_completed

from settings import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
)

# 概念标签生成跟随统一配置模型，避免与 .env 中 DEEPSEEK_MODEL 不一致
_CONCEPT_TAG_MODEL = DEEPSEEK_MODEL or "deepseek-chat"
_MAX_RETRIES = 2


def _call_deepseek_json(messages: list, max_tokens: int = 500, temperature: float = 0.3) -> Optional[dict]:
    """调用 DeepSeek Chat API，返回 JSON 对象（含重试）。"""
    if not DEEPSEEK_API_KEY:
        print("[CONCEPT_TAG] DEEPSEEK_API_KEY not configured")
        return None

    url = f"{DEEPSEEK_BASE_URL.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": _CONCEPT_TAG_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=60)
            if resp.status_code != 200:
                print(f"[CONCEPT_TAG] DeepSeek returned {resp.status_code} (attempt {attempt}/{_MAX_RETRIES}): {resp.text[:300]}")
                if attempt < _MAX_RETRIES:
                    time.sleep(1.5 * attempt)
                    continue
                return None
            data = resp.json()
            content = data["choices"][0]["message"]["content"].strip()
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
            return json.loads(content)
        except json.JSONDecodeError as e:
            print(f"[CONCEPT_TAG] JSON decode error (attempt {attempt}/{_MAX_RETRIES}): {e}")
            if attempt < _MAX_RETRIES:
                time.sleep(1.0)
                continue
            return None
        except Exception as e:
            print(f"[CONCEPT_TAG] Failed to call DeepSeek (attempt {attempt}/{_MAX_RETRIES}): {e}")
            if attempt < _MAX_RETRIES:
                time.sleep(1.5 * attempt)
                continue
            return None

    return None


def tag_stock(
    ts_code: str,
    name: str,
    industry: str = "",
    recent_action: Optional[dict] = None,
    max_tags: int = 8,
) -> list[dict]:
    """为单只股票生成概念标签。

    Returns:
        [
            {"tag": "CPO", "confidence": 0.95, "reason": "..."},
            ...
        ]
    """
    recent_action = recent_action or {}
    action_text = ""
    if recent_action:
        parts = []
        if "max_gain_5d" in recent_action:
            parts.append(f"近5日最大涨幅 {recent_action['max_gain_5d']}%")
        if "limit_up_days" in recent_action:
            parts.append(f"近5日涨停 {recent_action['limit_up_days']} 次")
        if "volume_spike_days" in recent_action:
            parts.append(f"近5日放量 {recent_action['volume_spike_days']} 次")
        action_text = "; ".join(parts)

    system_prompt = """You are an A-share market concept analyst. Given a stock's name, industry, and recent price action, output the most relevant market concept tags.

Requirements:
1. Tags must reflect current market炒作概念, not traditional Shenwan industry classifications.
2. Each tag must include a confidence score between 0 and 1.
3. Each tag should have a short reason in Chinese.
4. Output 1-8 tags per stock. You MUST return at least 1 tag.
5. If no obvious hot market concept exists, derive tags from the company name, core business, or industry classification. Do NOT return an empty tags list.
6. Output strictly as JSON.

Output format:
{
  "tags": [
    {"tag": "CPO", "confidence": 0.95, "reason": "..."},
    {"tag": "光模块", "confidence": 0.90, "reason": "..."}
  ]
}"""

    user_prompt = f"""Stock info:
- Code: {ts_code}
- Name: {name}
- Industry (reference only): {industry or 'unknown'}
- Recent price action (reference only): {action_text or 'no data'}

Generate concept tags and return strictly as JSON format."""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    result = _call_deepseek_json(messages, max_tokens=500, temperature=0.3)
    tags = result.get("tags", []) if isinstance(result, dict) else []
    # 基本校验
    valid_tags = []
    for t in tags:
        if not isinstance(t, dict):
            continue
        tag = str(t.get("tag", "")).strip()
        try:
            conf = float(t.get("confidence", 0.5))
        except (TypeError, ValueError):
            conf = 0.5
        reason = str(t.get("reason", "")).strip()
        if tag:
            valid_tags.append({
                "tag": tag,
                "confidence": max(0.0, min(1.0, conf)),
                "reason": reason,
            })

    # 强制兜底：不允许空标签
    if not valid_tags:
        fallback_tag = industry.strip() if industry and str(industry).strip() else "其他"
        valid_tags.append({
            "tag": fallback_tag,
            "confidence": 0.5,
            "reason": "未识别到明确热点概念，以主营业务/行业兜底",
        })

    return valid_tags[:max_tags]


def tag_stocks_batch(
    stocks: list[dict],
    sleep_seconds: float = 0.5,
    max_workers: int = 5,
) -> list[dict]:
    """批量为股票打标签（支持并发提速，保持输出顺序）。

    Args:
        stocks: list of {"ts_code": "...", "name": "...", "industry": "..."}
        sleep_seconds: 串行模式下的 API 调用间隔
        max_workers: 并发线程数（默认 5，<=1 时退化为串行）

    Returns:
        list of {"ts_code", "name", "tags": [...]}
    """
    total = len(stocks)
    if total == 0:
        return []

    def _run_one(idx: int, stock: dict) -> tuple[int, dict]:
        ts_code = stock.get("ts_code", "")
        name = stock.get("name", "")
        industry = stock.get("industry", "")
        print(f"[CONCEPT_TAG] {idx}/{total} {ts_code} {name}")
        try:
            tags = tag_stock(ts_code, name, industry)
            return idx, {"ts_code": ts_code, "name": name, "tags": tags}
        except Exception as e:
            print(f"[CONCEPT_TAG] ERROR {ts_code}: {e}")
            return idx, {"ts_code": ts_code, "name": name, "tags": [], "error": str(e)}

    if max_workers <= 1 or total == 1:
        results = []
        for i, stock in enumerate(stocks, 1):
            _, item = _run_one(i, stock)
            results.append(item)
            if i < total and sleep_seconds > 0:
                time.sleep(sleep_seconds)
        return results

    ordered: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, total)) as pool:
        futures = [pool.submit(_run_one, i, stock) for i, stock in enumerate(stocks, 1)]
        for fut in as_completed(futures):
            idx, item = fut.result()
            ordered[idx] = item
    return [ordered[i] for i in range(1, total + 1)]
