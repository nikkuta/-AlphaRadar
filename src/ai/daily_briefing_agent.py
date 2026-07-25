"""
AlphaRadar Daily Briefing Agent — 主入口
==========================================
每日 17:00 由 pipeline.py 自动调用。

流程：
  1. 读取昨日记忆
  2. 读取今日系统数据（大盘、主线、选股、大V、小作文）
  3. 提取市场叙事
  4. 提取并验证大 V 观点（metalslime + 花匠秀重点）
  5. 按需调用概念数据补充验证
  6. 检测分歧
  7. 验证昨日
  8. 综合生成结论并保存记忆
"""

import sys
import json
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL
from ai import agent_memory, agent_tools, agent_prompts

# ── 常量 ──────────────────────────────────────────────────────────────────────
API_TIMEOUT = 120
MAX_RETRIES = 1
CORE_BIG_VS = ["metalslime", "花匠秀"]  # 重点验证对象（配置化）


def _call_deepseek(prompt: str, system: str = "", json_mode: bool = False, max_tokens: int = 2000) -> str | dict | None:
    """调用 DeepSeek API。

    json_mode=True 时返回解析后的 JSON dict/list，失败返回 None。
    否则返回文本，失败返回 None。
    """
    if not DEEPSEEK_API_KEY:
        print("[AGENT] [WARN] 未配置 DEEPSEEK_API_KEY")
        return None

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }

    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "thinking": {"type": "disabled"},
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    payload_bytes = json.dumps(payload).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload_bytes, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            if json_mode:
                return json.loads(content)
            return content
        except Exception as e:
            print(f"[AGENT] [WARN] DeepSeek 调用失败 (attempt {attempt}): {e}")
            if attempt < MAX_RETRIES:
                continue
            return None

    return None


def _extract_json_from_text(text: str) -> dict:
    """从模型输出中提取 JSON 对象，支持多种格式：
    1. ══ JSON ══ 分隔符之后的内容
    2. 最后的 ```json ... ``` 代码块
    3. 文本末尾的裸 JSON 对象
    """
    # 1. 尝试 ══ JSON ══ 分隔符
    if "══ JSON ══" in text:
        candidate = text.split("══ JSON ══", 1)[1].strip()
        # 去掉可能的 markdown 围栏
        if candidate.startswith("```json"):
            candidate = candidate[len("```json"):].strip()
        elif candidate.startswith("```"):
            candidate = candidate[len("```"):].strip()
        if candidate.endswith("```"):
            candidate = candidate[:-len("```")].strip()
        try:
            return json.loads(candidate)
        except Exception:
            pass

    # 2. 尝试找最后一个 ```json ... ``` 代码块
    import re
    code_blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if code_blocks:
        try:
            return json.loads(code_blocks[-1])
        except Exception:
            pass

    # 3. 尝试找文本末尾的裸 JSON 对象（从最后一个 { 到匹配 }）
    last_brace = text.rfind("{")
    if last_brace >= 0:
        depth = 0
        for i in range(last_brace, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[last_brace:i + 1])
                    except Exception:
                        break

    return {}


def _extract_views_from_summaries(xueqiu_summaries: list) -> list:
    """从大 V 摘要中提取观点。

    基于 xueqiu_summarizer 输出的结构化字段（mentions_sectors, mentions_stocks, action_signals）。
    不额外调用 LLM。
    """
    views = []
    for summary in xueqiu_summaries:
        big_v = summary.get("user_name", "")
        sectors = summary.get("mentions_sectors", [])
        stocks = summary.get("mentions_stocks", [])
        actions = summary.get("action_signals", [])
        summary_text = summary.get("summary", "")

        # 构造观点：结合 sectors + stocks + actions
        targets = sectors + stocks
        if not targets:
            continue

        # 根据 action_signals 判断方向
        direction = "neutral"
        if any(k in str(actions) for k in ["买入", "看好", "加仓", "积极"]):
            direction = "bullish"
        elif any(k in str(actions) for k in ["卖出", "看空", "减仓", "观望", "回避"]):
            direction = "bearish"

        for target in targets[:3]:  # 最多取3个目标
            views.append({
                "big_v": big_v,
                "view": f"{direction} {target}",
                "target": target,
                "direction": direction,
                "reason": summary_text[:150],
            })

    return views


def _verify_view_with_system_data(date: str, view: dict, market: dict, top100: dict, breakouts: list, essays: list) -> dict:
    """用系统数据验证单个观点。"""
    prompt = agent_prompts.build_view_verification_prompt(date, view, market, top100, breakouts, essays)
    result = _call_deepseek(prompt, json_mode=True, max_tokens=800)
    if result is None:
        return {"verification": "unverifiable", "evidence": [], "needs_concept_data": False}
    return result


def _verify_with_concept_data(view: dict, concept_info: dict, breakouts: list) -> dict:
    """用概念数据补充验证。"""
    if not concept_info:
        return {"concept_support": "none", "member_overlap": "不确定", "summary": "未找到对应概念"}

    recent_dates = agent_tools.get_recent_dates(datetime.now().strftime("%Y%m%d"), 5)
    start_date = recent_dates[0]
    end_date = recent_dates[-1]

    concept_daily = agent_tools.get_concept_daily(concept_info["ts_code"], start_date, end_date)
    concept_members = agent_tools.get_concept_members(concept_info["ts_code"])

    prompt = agent_prompts.build_concept_verification_prompt(view, concept_daily, concept_members, breakouts)
    result = _call_deepseek(prompt, json_mode=True, max_tokens=800)
    if result is None:
        return {"concept_support": "none", "member_overlap": "不确定", "summary": "概念数据验证失败"}
    return result


def run_daily_briefing(date: str) -> dict:
    """运行每日盘后分析。

    date: 'YYYYMMDD' 格式交易日
    返回: 分析结果 dict
    """
    print(f"\n{'='*60}")
    print(f"[AGENT] Daily Briefing Agent - {date}")
    print(f"{'='*60}")

    # 1. 读取昨日记忆
    yesterday = agent_memory.load_yesterday_memory(date)
    if yesterday:
        print(f"[AGENT] 已加载昨日记忆: {yesterday['date']}")
    else:
        print("[AGENT] 无昨日记忆，今日为首日分析")

    # 2. 读取今日系统数据
    market = agent_tools.get_market_context(date)
    top100 = agent_tools.get_top_100_and_themes(date)
    breakouts = agent_tools.get_breakout_signals(date)
    xueqiu = agent_tools.get_xueqiu_summaries(date)
    essays = agent_tools.get_all_essays(date)

    print(f"[AGENT] 系统数据: 大V={len(xueqiu)} 小作文={len(essays)} 选股信号={len(breakouts)}")

    # 3. 提取叙事
    narrative_prompt = agent_prompts.build_narrative_prompt(date, market, top100, breakouts, xueqiu, essays)
    narratives = _call_deepseek(narrative_prompt, json_mode=True, max_tokens=1500)
    if narratives is None:
        narratives = []
    print(f"[AGENT] 叙事提取: {len(narratives)} 个主题")

    # 4. 提取大 V 观点
    all_views = _extract_views_from_summaries(xueqiu)
    print(f"[AGENT] 观点提取: {len(all_views)} 条")

    # 5. 验证观点（重点验证核心大 V）
    verified_views = []
    for view in all_views:
        big_v = view["big_v"]
        is_core = big_v in CORE_BIG_VS
        print(f"[AGENT] 验证观点: {big_v} - {view['view']} (核心={is_core})")

        # 用系统数据验证
        evidence = _verify_view_with_system_data(date, view, market, top100, breakouts, essays)

        # 如果需要概念数据，补充验证
        if evidence.get("needs_concept_data") and evidence.get("target_concept"):
            concept_info = agent_tools.lookup_concept(evidence["target_concept"])
            if concept_info:
                concept_result = _verify_with_concept_data(view, concept_info, breakouts)
                evidence.update(concept_result)

        verified_views.append({**view, **evidence, "is_core": is_core})

    # 6. 检测分歧
    divergence_prompt = agent_prompts.build_divergence_prompt(date, narratives, verified_views, market, top100, breakouts)
    divergences = _call_deepseek(divergence_prompt, json_mode=True, max_tokens=1000)
    if divergences is None:
        divergences = []
    print(f"[AGENT] 分歧检测: {len(divergences)} 个")

    # 7. 验证昨日
    verified_yesterday = []
    if yesterday:
        verify_prompt = agent_prompts.build_verify_yesterday_prompt(date, yesterday, market, top100, breakouts)
        verified_yesterday = _call_deepseek(verify_prompt, json_mode=True, max_tokens=800)
        if verified_yesterday is None:
            verified_yesterday = []
        print(f"[AGENT] 昨日验证: {len(verified_yesterday)} 项")

    # 8. 综合生成
    synthesis_prompt = agent_prompts.build_synthesis_prompt(
        date, yesterday, narratives, verified_views, divergences, market, top100, breakouts
    )
    synthesis_text = _call_deepseek(synthesis_prompt, json_mode=False, max_tokens=4000)
    if synthesis_text is None:
        synthesis_text = "[AGENT] 综合生成失败"

    # 解析综合生成的文本（提取 JSON 部分）
    raw_analysis = synthesis_text
    json_part = _extract_json_from_text(synthesis_text)
    if not json_part:
        print("[AGENT] [WARN] 未能从综合生成结果中提取 JSON")

    # 9. 保存记忆
    memory_row = {
        "narratives": narratives,
        "big_v_views": verified_views,
        "divergences": divergences,
        "overall_judgment": json_part.get("overall_judgment", ""),
        "confidence": json_part.get("confidence", 0.0),
        "consensus_opportunities": json_part.get("consensus_opportunities", []),
        "divergence_risks": json_part.get("divergence_risks", []),
        "watch_tomorrow": json_part.get("watch_tomorrow", []),
        "conclusion": json_part.get("conclusion", ""),
        "verified_yesterday": verified_yesterday,
        "raw_analysis": raw_analysis,
    }
    agent_memory.save_memory(date, memory_row)
    print(f"[AGENT] 记忆已保存: {date}")

    # 10. 清理超期记忆
    deleted = agent_memory.cleanup_old_memory(date)
    if deleted > 0:
        print(f"[AGENT] 清理超期记忆: {deleted} 条")

    return memory_row


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Daily Briefing Agent")
    parser.add_argument("date", nargs="?", default=datetime.now().strftime("%Y%m%d"),
                        help="交易日期 YYYYMMDD，默认今天")
    args = parser.parse_args()

    run_daily_briefing(args.date)
