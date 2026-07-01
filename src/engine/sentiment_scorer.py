"""
AlphaRadar V3.8 — 飞书情绪匹配与频次统计模块
=============================================

核心理念: "自然日去重频次法 (Unique Frequency Method)"

  1. 从 feishu_adapter 加载飞书消息（近 5 个自然日）
  2. 对每只股票，在消息内容中匹配股票名称/代码
  3. 按 content_hash 去重后统计独立提及次数 N
  4. 阶梯映射 (V3.8): N=0→0分, N=1→25分, N=2→50分, N=3→75分, N≥4→100分

设计理由 (来自白皮书):
  在坚守极度克制的数据剪枝底线下，只爬取高价值飞书私域圈子。
  能在这些高质量私域池里同时出现 3 篇独立吹票文，
  说明背后的资金共识已经极其强烈。
"""

import sys
import re
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional, Tuple

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import NEWS_CACHE_DIR

# ── 常量 ──────────────────────────────────────────────────────────────────────
SENTIMENT_LOOKBACK_DAYS = 5   # 自然日回溯天数（含今天）

# 阶梯映射 (V3.8: 5档重校准)
SCORE_MAP = {0: 0, 1: 25, 2: 50, 3: 75}
SCORE_MAP_DEFAULT = 100  # N >= 4


def _load_essays_for_window(target_date: str) -> List[Dict[str, str]]:
    """加载 target_date 及之前几天日缓存中的所有飞书小作文。

    策略:
        1. 优先读取日缓存文件 feishu_essays_{date}.json
        2. 日缓存未命中时，尝试从全量库 feishu_essays_all.json 兜底
        3. 返回合并去重后的列表（按 content_hash 去重）
    """
    from crawlers.feishu_adapter import _load_daily_cache, _load_all_essays

    target_dt = datetime.strptime(target_date, "%Y%m%d")
    seen_hashes = set()
    all_essays = []

    # 遍历近 N 个自然日
    for offset in range(SENTIMENT_LOOKBACK_DAYS):
        day_dt = target_dt - timedelta(days=offset)
        day_str = day_dt.strftime("%Y%m%d")

        # ① 尝试日缓存
        daily = _load_daily_cache(day_str)
        if daily is not None:
            for d in daily:
                h = d.get("content_hash", "")
                if h and h not in seen_hashes:
                    seen_hashes.add(h)
                    all_essays.append(d)

    # ② 日缓存不够 → 全量库兜底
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
    """从全量缓存中加载所有曾提到该股票的小作文（不限时间窗口）。

    用途：保证曾被信号关联过的小作文在股票后续重新入选时仍可被展示，
    避免仅因超过 5 日回溯窗口就无法查看历史关联小作文。
    注意：这些历史小作文不参与 mention_count / sentiment_score 计算，
    仅用于前端展示与摘要生成。
    """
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
    """判断一篇小作文是否提到了给定的股票。

    匹配规则:
        1. 股票代码精确匹配（如 "300308", "688456"）
        2. 股票名称精确匹配（如 "中际旭创", "有研粉材"）
        任一匹配成功即返回 True。
    """
    if not text or (not ts_code and not stock_name):
        return False

    text_lower = text.lower()

    # 代码匹配（取纯数字部分，适配 Tushare 格式 "688456.SH" → "688456"）
    if ts_code:
        pure_code = ts_code.split(".")[0] if "." in ts_code else ts_code
        if pure_code in text:
            return True

    # 名称匹配
    if stock_name and len(stock_name) >= 2:
        if stock_name in text:
            return True

    return False


def compute_sentiment_score(
    ts_code: str,
    stock_name: str,
    target_date: str,
) -> Dict[str, Any]:
    """为单只股票计算私域情绪得分。

    Args:
        ts_code: 股票代码 (如 "688456.SH")
        stock_name: 股票名称 (如 "有研粉材")
        target_date: 目标日期 "YYYYMMDD"

    Returns:
        {
            "score": int,            # 0-100 情绪分
            "mention_count": int,    # 去重后提及次数 N
            "matched_essays": [      # 匹配到的小作文列表
                {"datetime": str, "content": str, "content_hash": str}
            ],
            "reason": str,           # 一句话说明
        }
    """
    # ── 近期小作文（5 日窗口，用于计分） ──
    recent_essays = _load_essays_for_window(target_date)
    recent_matched = []
    seen_hashes = set()
    for essay in recent_essays:
        content = essay.get("content", "")
        if _match_stock_in_text(content, ts_code, stock_name):
            h = essay.get("content_hash", "")
            if h and h not in seen_hashes:  # 按 content_hash 去重
                seen_hashes.add(h)
                recent_matched.append({
                    "datetime": essay.get("datetime", ""),
                    "content": content,
                    "content_hash": h,
                })

    N = len(recent_matched)

    # 阶梯映射（仅基于近 5 日提及次数，避免历史小作文干扰当前情绪分）
    if N <= 3:
        score = SCORE_MAP.get(N, 0)
    else:
        score = SCORE_MAP_DEFAULT  # N >= 4 → 100

    # ── 历史关联小作文（不限时间窗口，仅用于展示） ──
    # 保证曾被信号关联过的小作文不被“超过 5 日窗口”而隐藏
    historical_matched = _load_historical_essays_for_stock(ts_code, stock_name)
    for essay in historical_matched:
        if essay["content_hash"] not in seen_hashes:
            seen_hashes.add(essay["content_hash"])

    # 生成原因说明
    H = len(historical_matched)
    if N == 0 and H == 0:
        reason = "近5日无私域提及，完全依靠技术面与宏观面裸跑"
    elif N == 0 and H > 0:
        reason = f"近5日无私域提及，历史关联 {H} 篇小作文仍保留展示"
    elif N == 1:
        reason = "1篇私域提及，有资金或研究员开始尝试预热"
    elif N == 2:
        reason = "2篇独立私域提及，不同信息源开始同步，共识初步形成"
    elif N == 3:
        reason = "3篇独立私域提及，情绪升温，资金共识明显"
    else:
        reason = f"{N}篇独立私域提及，情绪高潮，资金共识极其强烈"

    return {
        "score": score,
        "mention_count": N,
        "matched_essays": recent_matched + historical_matched,
        "recent_matched_essays": recent_matched,  # 仅近5日，用于 AI 摘要生成
        "reason": reason,
    }


def batch_compute_sentiment(
    signals: List[Dict[str, Any]],
    target_date: str,
) -> Dict[str, Dict[str, Any]]:
    """批量计算多只股票的情绪得分。

    一次性加载飞书数据（避免逐只股票重复 I/O），
    然后逐只匹配，用 ts_code 作为 key 返回结果字典。

    Args:
        signals: 信号行列表，每行含 ts_code, name
        target_date: 目标日期

    Returns:
        {ts_code: sentiment_result_dict, ...}
    """
    from crawlers.feishu_adapter import _load_all_essays

    recent_essays = _load_essays_for_window(target_date)
    all_essays = _load_all_essays()  # 用于历史关联小作文兜底

    # 预处理：构建内容索引（避免 O(n*m) 重复遍历）
    # 对每篇小作文，预先计算它匹配哪些股票
    code_to_name = {sig.get("ts_code", ""): sig.get("name", "") for sig in signals if sig.get("ts_code")}
    recent_match_index: Dict[str, List[Dict[str, str]]] = {code: [] for code in code_to_name}
    stock_match_index: Dict[str, List[Dict[str, str]]] = {code: [] for code in code_to_name}
    seen_recent_hashes: Dict[str, set] = {code: set() for code in code_to_name}
    seen_historical_hashes: Dict[str, set] = {code: set() for code in code_to_name}

    # ① 近期小作文索引（用于计分 + AI 摘要）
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

    # ② 历史关联小作文索引（不限时间窗口，仅展示不计分）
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

        if N <= 3:
            score = SCORE_MAP.get(N, 0)
        else:
            score = SCORE_MAP_DEFAULT

        if N == 0 and historical_matched_count == 0:
            reason = "近5日无私域提及，完全依靠技术面与宏观面裸跑"
        elif N == 0 and historical_matched_count > 0:
            reason = f"近5日无私域提及，历史关联 {historical_matched_count} 篇小作文仍保留展示"
        elif N == 1:
            reason = "1篇私域提及，有资金或研究员开始尝试预热"
        elif N == 2:
            reason = "2篇独立私域提及，不同信息源开始同步，共识初步形成"
        elif N == 3:
            reason = "3篇独立私域提及，情绪升温，资金共识明显"
        else:
            reason = f"{N}篇独立私域提及，情绪高潮，资金共识极其强烈"

        results[code] = {
            "score": score,
            "mention_count": N,
            "matched_essays": stock_match_index.get(code, []),
            "recent_matched_essays": recent_match_index.get(code, []),  # 仅近5日，用于 AI 摘要
            "reason": reason,
        }

    return results


# ── 快速验证 ──────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    test_date = datetime.now().strftime("%Y%m%d")
    print(f"测试日期: {test_date}")
    print(f"回溯窗口: {SENTIMENT_LOOKBACK_DAYS} 个自然日\n")

    # 测试加载
    essays = _load_essays_for_window(test_date)
    print(f"加载小作文总数: {len(essays)}")

    if essays:
        # 测试单只匹配
        result = compute_sentiment_score("688456.SH", "有研粉材", test_date)
        print(f"\n单只测试 (688456.SH 有研粉材):")
        print(f"  得分: {result['score']}")
        print(f"  提及次数: {result['mention_count']}")
        print(f"  原因: {result['reason']}")

        # 批量测试
        test_signals = [
            {"ts_code": "688456.SH", "name": "有研粉材"},
            {"ts_code": "300308.SZ", "name": "中际旭创"},
            {"ts_code": "300502.SZ", "name": "新易盛"},
        ]
        batch = batch_compute_sentiment(test_signals, test_date)
        print(f"\n批量测试 ({len(test_signals)} 只):")
        for code, r in batch.items():
            print(f"  {code}: {r['score']}分 (提及{r['mention_count']}次)")
    else:
        print("(无缓存数据，跳过匹配测试 — 这是正常的，首次运行需要先拉取飞书)")
