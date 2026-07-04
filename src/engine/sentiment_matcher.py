"""
AlphaRadar V3.13 — 飞书情绪匹配模块（纯匹配，不打分）
========================================================

从 feishu_adapter 加载飞书消息，对每只股票匹配股票名称/代码，
按 content_hash 去重后统计独立提及次数与匹配到的小作文列表。

V3.13 定位：
  - 不再输出情绪分数（tech/macro/sent 三维打分已删除）
  - 仅保留 mention_count / matched_essays / recent_matched_essays / reason
  - 供 sentiment_only.py 与 backfill_matched_essays.py 使用
"""

import sys
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, Any, List

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ── 常量 ──────────────────────────────────────────────────────────────────────
SENTIMENT_LOOKBACK_DAYS = 7   # 自然日回溯天数（含今天）


def _load_essays_for_window(target_date: str) -> List[Dict[str, str]]:
    """加载 target_date 及之前几天日缓存中的所有飞书小作文。"""
    from crawlers.feishu_adapter import _load_daily_cache, _load_all_essays

    target_dt = datetime.strptime(target_date, "%Y%m%d")
    seen_hashes = set()
    all_essays = []

    for offset in range(SENTIMENT_LOOKBACK_DAYS):
        day_dt = target_dt - timedelta(days=offset)
        day_str = day_dt.strftime("%Y%m%d")

        daily = _load_daily_cache(day_str)
        if daily is not None:
            for d in daily:
                h = d.get("content_hash", "")
                if h and h not in seen_hashes:
                    seen_hashes.add(h)
                    all_essays.append(d)

    # 日缓存不够 → 全量库兜底
    if len(all_essays) == 0:
        all_data = _load_all_essays()
        cutoff_dt = target_dt - timedelta(days=SENTIMENT_LOOKBACK_DAYS)
        cutoff_str = cutoff_dt.strftime("%Y-%m-%d")
        for d in all_data:
            dt = d.get("datetime", "")
            if dt[:10] >= cutoff_str:
                h = d.get("content_hash", "")
                if h and h not in seen_hashes:
                    seen_hashes.add(h)
                    all_essays.append(d)

    return all_essays


def _load_historical_essays_for_stock(ts_code: str, stock_name: str) -> List[Dict[str, str]]:
    """从全量缓存中加载所有曾提到该股票的小作文（不限时间窗口，仅展示）。"""
    from crawlers.feishu_adapter import _load_all_essays

    all_essays = _load_all_essays()
    matched = []
    seen_hashes = set()
    for essay in all_essays:
        content = essay.get("content", "")
        if _match_stock_in_text(content, ts_code, stock_name):
            h = essay.get("content_hash", "")
            if h and h not in seen_hashes:
                seen_hashes.add(h)
                matched.append({
                    "datetime": essay.get("datetime", ""),
                    "content": content,
                    "content_hash": h,
                })
    return matched


def _match_stock_in_text(text: str, ts_code: str, stock_name: str) -> bool:
    """判断一篇小作文是否提到了给定的股票。"""
    if not text or (not ts_code and not stock_name):
        return False

    text_lower = text.lower()

    if ts_code:
        pure_code = ts_code.split(".")[0] if "." in ts_code else ts_code
        if pure_code in text:
            return True

    if stock_name and len(stock_name) >= 2:
        if stock_name in text:
            return True

    return False


def compute_sentiment_match(
    ts_code: str,
    stock_name: str,
    target_date: str,
) -> Dict[str, Any]:
    """为单只股票计算私域情绪匹配结果（不打分）。"""
    recent_essays = _load_essays_for_window(target_date)
    recent_matched = []
    seen_hashes = set()
    for essay in recent_essays:
        content = essay.get("content", "")
        if _match_stock_in_text(content, ts_code, stock_name):
            h = essay.get("content_hash", "")
            if h and h not in seen_hashes:
                seen_hashes.add(h)
                recent_matched.append({
                    "datetime": essay.get("datetime", ""),
                    "content": content,
                    "content_hash": h,
                })

    N = len(recent_matched)

    historical_matched = _load_historical_essays_for_stock(ts_code, stock_name)
    for essay in historical_matched:
        if essay["content_hash"] not in seen_hashes:
            seen_hashes.add(essay["content_hash"])

    H = len(historical_matched)
    if N == 0 and H == 0:
        reason = "近7日无私域提及"
    elif N == 0 and H > 0:
        reason = f"近7日无私域提及，历史关联 {H} 篇小作文仍保留展示"
    elif N == 1:
        reason = "1篇私域提及"
    elif N == 2:
        reason = "2篇独立私域提及"
    elif N == 3:
        reason = "3篇独立私域提及"
    else:
        reason = f"{N}篇独立私域提及"

    return {
        "mention_count": N,
        "matched_essays": recent_matched + historical_matched,
        "recent_matched_essays": recent_matched,
        "reason": reason,
    }


def batch_compute_sentiment_match(
    signals: List[Dict[str, Any]],
    target_date: str,
) -> Dict[str, Dict[str, Any]]:
    """批量计算多只股票的情绪匹配结果。"""
    from crawlers.feishu_adapter import _load_all_essays

    recent_essays = _load_essays_for_window(target_date)
    all_essays = _load_all_essays()

    code_to_name = {sig.get("ts_code", ""): sig.get("name", "") for sig in signals if sig.get("ts_code")}
    recent_match_index: Dict[str, List[Dict[str, str]]] = {code: [] for code in code_to_name}
    stock_match_index: Dict[str, List[Dict[str, str]]] = {code: [] for code in code_to_name}
    seen_recent_hashes: Dict[str, set] = {code: set() for code in code_to_name}
    seen_historical_hashes: Dict[str, set] = {code: set() for code in code_to_name}

    for essay in recent_essays:
        content = essay.get("content", "")
        h = essay.get("content_hash", "")
        for code, name in code_to_name.items():
            if _match_stock_in_text(content, code, name) and h and h not in seen_recent_hashes[code]:
                seen_recent_hashes[code].add(h)
                recent_match_index[code].append({
                    "datetime": essay.get("datetime", ""),
                    "content": content,
                    "content_hash": h,
                })
                stock_match_index[code].append({
                    "datetime": essay.get("datetime", ""),
                    "content": content,
                    "content_hash": h,
                })

    for essay in all_essays:
        content = essay.get("content", "")
        h = essay.get("content_hash", "")
        for code, name in code_to_name.items():
            if _match_stock_in_text(content, code, name) and h and h not in seen_recent_hashes[code] and h not in seen_historical_hashes[code]:
                seen_historical_hashes[code].add(h)
                stock_match_index[code].append({
                    "datetime": essay.get("datetime", ""),
                    "content": content,
                    "content_hash": h,
                })

    results: Dict[str, Dict[str, Any]] = {}
    for sig in signals:
        code = sig.get("ts_code", "")
        name = sig.get("name", "")
        if not code:
            continue

        recent_matched_count = len(seen_recent_hashes.get(code, set()))
        historical_matched_count = len(seen_historical_hashes.get(code, set()))
        N = recent_matched_count
        H = historical_matched_count

        if N == 0 and H == 0:
            reason = "近7日无私域提及"
        elif N == 0 and H > 0:
            reason = f"近7日无私域提及，历史关联 {H} 篇小作文仍保留展示"
        elif N == 1:
            reason = "1篇私域提及"
        elif N == 2:
            reason = "2篇独立私域提及"
        elif N == 3:
            reason = "3篇独立私域提及"
        else:
            reason = f"{N}篇独立私域提及"

        results[code] = {
            "mention_count": N,
            "matched_essays": stock_match_index.get(code, []),
            "recent_matched_essays": recent_match_index.get(code, []),
            "reason": reason,
        }

    return results
