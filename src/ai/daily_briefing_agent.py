"""
AlphaRadar Daily Briefing Agent — 主入口（V2.0）
================================================
每日 17:00 由 pipeline.py 自动调用。
设计文档：docs/Daily_Briefing_Agent_V2_改造设计_20260725.md

流程：
  1. 读取昨日记忆
  2. 读取今日输入层（大盘/主线聚类/选股分组/信号池总结/大V摘要/小作文摘要）
  3. 叙事归纳（LLM，不输出强度）
  4. 强度/热度计算（纯代码：板块走概念指数公式，消息走出来源计数）
  5. 大V 观点提取（LLM 语义判断方向，替代关键词匹配）
  6. 观点验证（LLM；板块类观点强制概念指数二次验证）
  7. 分歧检测（LLM）
  8. 昨日验证 + 综合生成（LLM）
  9. 保存记忆
 10. 清理超期记忆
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
from ai import agent_memory, agent_tools, agent_prompts, concept_strength, concept_matcher

# ── 常量 ──────────────────────────────────────────────────────────────────────
API_TIMEOUT = 120
MAX_RETRIES = 3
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

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            payload_bytes = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=payload_bytes, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            if json_mode:
                return json.loads(content)
            return content
        except json.JSONDecodeError as e:
            # JSON 被 max_tokens 截断的典型表现，下一次尝试翻倍 token 预算
            print(f"[AGENT] [WARN] DeepSeek JSON 截断 (attempt {attempt}): {e}")
            if attempt < MAX_RETRIES and payload["max_tokens"] < 8000:
                payload["max_tokens"] = min(payload["max_tokens"] * 2, 8000)
                print(f"[AGENT] [WARN] max_tokens 提升至 {payload['max_tokens']} 后重试")
                continue
            return None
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


# ═══════════════════════════════════════════════════════════════════════════════
#  Step 4 强度/热度计算（纯代码）
# ═══════════════════════════════════════════════════════════════════════════════

def _theme_match_tokens(theme: str) -> list:
    """生成用于文本匹配的主题词列表（去状态词 + 拆组合名），过滤单字词。

    例如「长鑫存储上市」→ ['长鑫存储上市', '长鑫存储']，
    使其能匹配摘要主题「存储芯片与长鑫存储」和大V摘要中的「长鑫」表述。
    """
    from ai.agent_tools import _theme_name_candidates
    return [c for c in _theme_name_candidates(theme) if len(c) >= 2]


def _themes_related(theme_a: str, theme_b: str) -> bool:
    """判断两个主题名是否指向同一事物：任一主题的匹配词出现在另一主题名中。"""
    if not theme_a or not theme_b:
        return False
    for c in _theme_match_tokens(theme_a):
        if c in theme_b:
            return True
    for c in _theme_match_tokens(theme_b):
        if c in theme_a:
            return True
    return False


def _calc_news_heat(theme: str, essay_digest: dict | None, xueqiu: list) -> dict:
    """消息热度 = (提及大V人数 + 提及小作文条数) / (当日大V人数 + 当日小作文总条数)。

    - 小作文条数：匹配 essay_digest 中相关主题的 mention_count（代码复核值），
      主题相关性由 _themes_related 判断（去状态词后双向匹配）
    - 大V人数：摘要文本/板块/个股标注中包含任一主题匹配词的大V数量
    """
    mention_essays = 0
    if essay_digest:
        for t in essay_digest.get("themes", []):
            if _themes_related(theme, t.get("theme", "")):
                mention_essays += t.get("mention_count", 0)

    tokens = _theme_match_tokens(theme)
    mention_bigvs = 0
    for x in xueqiu:
        haystack = (
            (x.get("summary") or "")
            + json.dumps(x.get("mentions_sectors", []), ensure_ascii=False)
            + json.dumps(x.get("mentions_stocks", []), ensure_ascii=False)
        )
        if any(tok in haystack for tok in tokens):
            mention_bigvs += 1

    total_essays = (essay_digest or {}).get("total_essays", 0)
    total_bigvs = len(xueqiu)

    heat = concept_strength.compute_news_heat(
        mention_essays, mention_bigvs, total_essays, total_bigvs
    )
    return {
        "heat": heat,
        "detail": f"{total_essays} 条小作文中提及 {mention_essays} 条 + {total_bigvs} 位大V中 {mention_bigvs} 位提及",
    }


def _attach_strength(narratives: list, date: str, signals: dict,
                     essay_digest: dict | None, xueqiu: list,
                     concept_map: dict = None) -> list:
    """为每条叙事计算强度/热度（纯代码），结果写回叙事 dict。

    concept_map: 语义匹配结果 {主题名: 指数记录}，优先于字符串模糊匹配。
    """
    concept_map = concept_map or {}
    # 当日选股信号股票代码（去后缀，用于概念成分股匹配）
    breakout_codes = {
        s["ts_code"].split(".")[0] for s in signals.get("all", []) if s.get("ts_code")
    }

    for n in narratives:
        theme = n.get("theme", "")
        if not theme:
            continue

        if n.get("type") == "板块":
            result = concept_strength.compute_sector_strength(
                theme, date, breakout_codes, concept=concept_map.get(theme)
            )
            if result:
                n["strength"] = result
                n["strength_type"] = "板块强度"
            else:
                # 概念未匹配，降级为消息热度并标注
                n["strength"] = _calc_news_heat(theme, essay_digest, xueqiu)
                n["strength_type"] = "消息热度"
                n["strength"]["detail"] += "（概念未匹配，降级）"
        else:
            n["strength"] = _calc_news_heat(theme, essay_digest, xueqiu)
            n["strength_type"] = "消息热度"

    return narratives


# ═══════════════════════════════════════════════════════════════════════════════
#  Step 5/6 大V 观点提取与验证
# ═══════════════════════════════════════════════════════════════════════════════

def _extract_views_with_llm(date: str, xueqiu: list) -> list:
    """用 LLM 从大V 摘要中提取观点（V2.0：语义判断方向，替代关键词匹配）。"""
    if not xueqiu:
        return []
    prompt = agent_prompts.build_view_extraction_prompt(date, xueqiu)
    result = _call_deepseek(prompt, json_mode=True, max_tokens=1500)
    if not result or not isinstance(result, list):
        return []
    # 只保留结构完整的条目
    views = []
    for v in result:
        if isinstance(v, dict) and v.get("big_v") and v.get("target"):
            views.append(v)
    return views


def _verify_view_with_system_data(date: str, view: dict, market: dict, top100: dict, signals: dict) -> dict:
    """用系统数据验证单个观点。"""
    prompt = agent_prompts.build_view_verification_prompt(date, view, market, top100, signals)
    result = _call_deepseek(prompt, json_mode=True, max_tokens=800)
    if result is None:
        return {"pricing_stage": "未被定价", "direction_check": "不适用", "evidence": []}
    return result


def _verify_with_concept_data(view: dict, concept_info: dict, signals: dict, date: str) -> dict:
    """用概念/行业指数数据补充验证（V2.1：MA20/60 + 成分股广度）。"""
    from datetime import datetime as _dt, timedelta as _td
    end = _dt.strptime(date, "%Y%m%d")
    start = (end - _td(days=90)).strftime("%Y%m%d")
    concept_daily = agent_tools.get_concept_daily(concept_info["ts_code"], start, date)
    concept_daily = sorted(concept_daily, key=lambda r: r.get("trade_date", ""))

    # 指数中期均线位置
    closes = [d.get("close") for d in concept_daily if d.get("close")]
    concept_meta = {}
    if len(closes) >= 20:
        concept_meta["ma20"] = round(sum(closes[-20:]) / 20, 2)
    if len(closes) >= 60:
        concept_meta["ma60"] = round(sum(closes[-60:]) / 60, 2)

    # 成分股广度（上涨家数占比 + 20日新高家数）
    concept_members = agent_tools.get_concept_members(concept_info["ts_code"])
    member_codes = [m.get("con_code", "") for m in concept_members]
    concept_meta["breadth"] = agent_tools.get_concept_breadth(member_codes, date)

    prompt = agent_prompts.build_concept_verification_prompt(
        view, concept_daily, concept_members, signals, concept_meta=concept_meta
    )
    result = _call_deepseek(prompt, json_mode=True, max_tokens=800)
    if result is None:
        return {"pricing_stage": "未被定价", "direction_check": "不适用",
                "member_overlap": "不确定", "summary": "概念数据验证失败"}
    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════════════════

def run_daily_briefing(date: str) -> dict:
    """运行每日盘后分析。

    date: 'YYYYMMDD' 格式交易日
    返回: 分析结果 dict
    """
    print(f"\n{'='*60}")
    print(f"[AGENT] Daily Briefing Agent V2 - {date}")
    print(f"{'='*60}")

    # 1. 读取昨日记忆
    yesterday = agent_memory.load_yesterday_memory(date)
    if yesterday:
        print(f"[AGENT] 已加载昨日记忆: {yesterday['date']}")
    else:
        print("[AGENT] 无昨日记忆，今日为首日分析")

    # 2. 读取今日输入层
    market = agent_tools.get_market_context(date)
    top100 = agent_tools.get_top_100_and_themes(date)
    signals = agent_tools.get_breakout_signals(date)
    signal_pool_summary = agent_tools.get_signal_pool_summary(date)
    xueqiu = agent_tools.get_xueqiu_summaries(date)
    essay_digest = agent_tools.get_essay_digest(date)

    print(f"[AGENT] 输入层: 大V={len(xueqiu)} 突破={len(signals['breakout'])} "
          f"黄金坑={len(signals['golden_pit'])} 小作文摘要={'有' if essay_digest else '无'}")

    # 3. 叙事归纳（LLM，不输出强度）
    narrative_prompt = agent_prompts.build_narrative_prompt(
        date, market, top100, signals, signal_pool_summary, xueqiu, essay_digest
    )
    narratives = _call_deepseek(narrative_prompt, json_mode=True, max_tokens=1500)
    if not narratives or not isinstance(narratives, list):
        narratives = []
    print(f"[AGENT] 叙事归纳: {len(narratives)} 条")

    # 4. 大V 观点提取（LLM 语义判断）
    all_views = _extract_views_with_llm(date, xueqiu)
    print(f"[AGENT] 观点提取: {len(all_views)} 条")

    # 5. 概念/行业指数语义匹配（批量一次调用：叙事主题 + 观点标的）
    # 三级流水：语义匹配(LLM) → 字符串模糊匹配(代码兜底) → 无匹配按消息处理
    match_targets = {n.get("theme") for n in narratives if n.get("type") == "板块" and n.get("theme")}
    match_targets |= {v.get("target") for v in all_views if v.get("target")}
    semantic_map = concept_matcher.semantic_match_concepts(sorted(match_targets)) if match_targets else {}

    # 6. 强度/热度计算（纯代码）
    narratives = _attach_strength(narratives, date, signals, essay_digest, xueqiu,
                                  concept_map=semantic_map)
    for n in narratives:
        s = n.get("strength") or {}
        val = s.get("strength", s.get("heat", 0))
        print(f"[AGENT] 强度: {n.get('theme')} → {n.get('strength_type')} {val:.2f}")

    # 7. 观点验证（板块类观点强制概念指数二次验证）
    verified_views = []
    for view in all_views:
        big_v = view.get("big_v", "")
        is_core = any(core in big_v for core in CORE_BIG_VS)
        print(f"[AGENT] 验证观点: {big_v} - {view.get('view', '')} (核心={is_core})")

        evidence = _verify_view_with_system_data(date, view, market, top100, signals)

        # 板块类观点：目标能匹配到概念/行业指数 → 强制概念数据二次验证
        target = view.get("target", "")
        if target:
            concept_info = semantic_map.get(target) or agent_tools.fuzzy_lookup_concept(target)
            if concept_info:
                print(f"[AGENT] 概念验证: {target} → {concept_info['name']} ({concept_info['ts_code']})")
                concept_result = _verify_with_concept_data(view, concept_info, signals, date)
                evidence.update(concept_result)
                evidence["concept_name"] = concept_info["name"]

        verified_views.append({**view, **evidence, "is_core": is_core})

    # 7. 分歧检测
    divergence_prompt = agent_prompts.build_divergence_prompt(
        date, narratives, verified_views, market, top100, signals
    )
    divergences = _call_deepseek(divergence_prompt, json_mode=True, max_tokens=1000)
    if not divergences or not isinstance(divergences, list):
        divergences = []
    print(f"[AGENT] 分歧检测: {len(divergences)} 个")

    # 8. 昨日验证 + 综合生成
    verified_yesterday = []
    if yesterday:
        verify_prompt = agent_prompts.build_verify_yesterday_prompt(date, yesterday, market, top100, signals)
        verified_yesterday = _call_deepseek(verify_prompt, json_mode=True, max_tokens=800)
        if not verified_yesterday or not isinstance(verified_yesterday, list):
            verified_yesterday = []
        print(f"[AGENT] 昨日验证: {len(verified_yesterday)} 项")

    synthesis_prompt = agent_prompts.build_synthesis_prompt(
        date, yesterday, narratives, verified_views, divergences, market, top100, signals
    )
    synthesis_text = _call_deepseek(synthesis_prompt, json_mode=False, max_tokens=4000)
    if synthesis_text is None:
        synthesis_text = "[AGENT] 综合生成失败"

    # 解析综合生成的文本（提取 JSON 部分）
    raw_analysis = synthesis_text
    json_part = _extract_json_from_text(synthesis_text)
    if not json_part:
        # 兜底：正文已生成但缺 JSON 段时，单独补一次结构化提取调用
        print("[AGENT] [WARN] 综合生成缺 JSON 段，启动兜底提取")
        fallback_prompt = f"""请将以下盘后分析文本提取为结构化 JSON。

【分析文本】
{synthesis_text[:3500]}

要求：输出严格 JSON，包含字段：
overall_judgment（总体判断，如 谨慎/乐观/观望/警惕）,
confidence（把握度 0~1 的小数）,
consensus_opportunities（共识机会，数组）,
divergence_risks（分歧风险，数组）,
watch_tomorrow（明日观察清单，字符串数组）,
conclusion（一句话结论）,
verified_yesterday（昨日验证，无则 null）
只输出 JSON，不要任何其他内容。"""
        json_part = _call_deepseek(fallback_prompt, json_mode=True, max_tokens=1200)
        if not json_part or not isinstance(json_part, dict):
            json_part = {}
            print("[AGENT] [WARN] 兜底提取仍失败，结构化字段将为空")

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
