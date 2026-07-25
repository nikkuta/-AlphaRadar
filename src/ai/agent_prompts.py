"""
AlphaRadar Daily Briefing Agent — Prompt 模板
================================================
为 Agent 提供叙事提取、观点验证、分歧检测和综合生成的 Prompt。
"""

import json


def _normalize_clusters(theme_clusters):
    """标准化 theme_clusters 字段。

    ai_radar_reports.theme_clusters 实际存储的是
    {"market_summary": str, "clusters": [...]} 的 dict，
    而不是直接的 list。本函数兼容两种形态，返回 clusters list。
    """
    if isinstance(theme_clusters, dict):
        return theme_clusters.get("clusters", []) or []
    if isinstance(theme_clusters, list):
        return theme_clusters
    return []


def build_narrative_prompt(date: str, market: dict, top100: dict, breakouts: list,
                           xueqiu: list, essays: list) -> str:
    """构建叙事提取 Prompt。

    目标：从大 V 和小作文中提取当天市场的主要叙事。
    """
    top100_summary = "\n".join([
        f"{i['name']}({i['ts_code']}) 成交额{i['amount']:.0f}万 涨幅{i['pct_chg']:.1f}%"
        for i in top100.get("top100", [])[:20]
    ])

    themes_text = ""
    for cluster in _normalize_clusters(top100.get("theme_clusters")):
        cluster_name = cluster.get('cluster_name', '') if isinstance(cluster, dict) else str(cluster)
        description = cluster.get('core_logic', '') if isinstance(cluster, dict) else ''
        themes_text += f"- {cluster_name}: {description}\n"

    xueqiu_text = "\n".join([
        f"@{x['user_name']}: {x['summary']}"
        for x in xueqiu
    ])

    essays_text = "\n".join([
        f"[小作文{i}] {e['content'][:200]}"
        for i, e in enumerate(essays[:30], 1)
    ])

    return f"""你是 AlphaRadar 盘后分析师。当前分析日期是 {date}（{date[:4]} 年 {date[4:6]} 月 {date[6:]} 日）。请从以下数据中提取 {date} 当天市场的**主要叙事**。所有日期、年份必须与 {date} 一致，禁止编造 2025 年或其他日期。

【大盘背景】
闸门: {market.get('macro', {}).get('breadth_gate', '?')} |
count_250y: {market.get('macro', {}).get('count_250y', '?')} / MA10: {market.get('macro', {}).get('count_250y_ma10', '?')} |
width_50: {market.get('macro', {}).get('width_50', '?')}% / MA10: {market.get('macro', {}).get('width_50_ma10', '?')}%

【主线 TOP100（前20）】
{top100_summary}

【AI 聚类主题】
{themes_text if themes_text else "无"}

【6 位大 V 当日摘要】
{xueqiu_text if xueqiu_text else "无"}

【小作文（前30条）】
{essays_text if essays_text else "无"}

要求：
1. 识别 2-5 个当天被反复讨论的主题/方向（如「半导体」「低空经济」「机器人」）
2. 对每个主题，标注：
   - theme: 主题名称
   - trend: 新出现 / 持续发酵 / 退潮
   - sources: 来源（哪些大 V、小作文）
   - strength: 强度 0-1（讨论密度 + 涉及人数）
3. 不要过度解读，只提取明确出现的主题
4. 输出严格 JSON 数组，如：
[
  {{"theme": "半导体", "trend": "持续发酵", "sources": ["metalslime", "小作文"], "strength": 0.8}},
  ...
]
"""


def build_view_verification_prompt(date: str, view: dict, market: dict, top100: dict,
                                  breakouts: list, essays: list) -> str:
    """构建单个大 V 观点验证 Prompt。

    view: {"big_v": str, "view": str, "target": str, "reason": str}
    """
    signals_text = "\n".join([
        f"- {s['name']}({s['ts_code']}) 行业:{s['industry']} 涨幅:{s['pct_chg']:.1f}% 策略:{s['strategy']}"
        for s in breakouts[:20]
    ])

    return f"""你是 AlphaRadar 数据验证员。当前分析日期是 {date}，请基于 {date} 的系统数据验证以下大 V 观点。禁止编造其他日期或年份。

【大 V 观点】
大 V: {view['big_v']}
观点: {view['view']}
方向/标的: {view.get('target', '')}
理由: {view.get('reason', '')}

【系统数据】
大盘: 闸门={market.get('macro', {}).get('breadth_gate', '?')} count_250y={market.get('macro', {}).get('count_250y', '?')} width_50={market.get('macro', {}).get('width_50', '?')}%

主线 TOP100 主题: {json.dumps([c.get('cluster_name', '') if isinstance(c, dict) else str(c) for c in _normalize_clusters(top100.get('theme_clusters'))], ensure_ascii=False)}

选股信号（前20）:
{signals_text if signals_text else "无"}

小作文数量: {len(essays)} 条

要求：
1. 判断该观点被系统数据「支持 / 部分支持 / 不支持 / 无法验证」
2. 给出具体依据（最多 3 条）
3. 如果观点涉及具体概念/行业，说明是否需要在概念数据中进一步验证
4. 输出严格 JSON：
{{
  "verification": "supported | partially_supported | not_supported | unverifiable",
  "evidence": ["依据1", "依据2", "依据3"],
  "needs_concept_data": true|false,
  "target_concept": "需要查的概念名（若 needs_concept_data 为 true）"
}}
"""


def build_concept_verification_prompt(view: dict, concept_daily: list,
                                     concept_members: list, breakouts: list) -> str:
    """构建概念数据补充验证 Prompt。"""
    daily_text = "\n".join([
        f"{d['trade_date']}: 收盘{d['close']:.2f} 涨幅{d['pct_change']:.2f}%"
        for d in concept_daily[-5:]
    ]) if concept_daily else "无日线数据"

    members_text = "\n".join([
        f"- {m['con_name']}({m['con_code']})"
        for m in concept_members[:30]
    ]) if concept_members else "无成分股数据"

    signals_text = "\n".join([
        f"- {s['name']}({s['ts_code']}) 行业:{s['industry']} 涨幅:{s['pct_chg']:.1f}%"
        for s in breakouts[:20]
    ])

    return f"""请基于概念数据验证大 V 观点。

【大 V 观点】
{view['view']} (方向: {view.get('target', '')})

【概念指数近5日走势】
{daily_text}

【概念成分股（前30）】
{members_text}

【系统选股信号】
{signals_text if signals_text else "无"}

要求：
1. 判断观点与概念数据是否一致（概念指数是否支持该观点）
2. 判断概念成分股和系统选股信号是否有重合
3. 输出严格 JSON：
{{
  "concept_support": "strong | moderate | weak | none",
  "member_overlap": "有重合 | 无重合 | 不确定",
  "summary": "一句话总结概念数据验证结果"
}}
"""


def build_divergence_prompt(date: str, narratives: list, big_v_views: list,
                            market: dict, top100: dict, breakouts: list) -> str:
    """构建分歧检测 Prompt。"""
    narratives_text = json.dumps(narratives, ensure_ascii=False, indent=2)
    views_text = json.dumps(big_v_views, ensure_ascii=False, indent=2)
    themes_text = json.dumps([
        c.get('cluster_name', '') if isinstance(c, dict) else str(c)
        for c in _normalize_clusters(top100.get('theme_clusters'))
    ], ensure_ascii=False)
    signals_text = json.dumps([f"{s['name']}({s['industry']})" for s in breakouts[:15]], ensure_ascii=False)

    return f"""当前分析日期是 {date}。请基于 {date} 的市场叙事与系统数据检测分歧。禁止编造其他日期或年份。

【市场叙事】
{narratives_text}

【大 V 观点验证结果】
{views_text}

【系统数据】
大盘: 闸门={market.get('macro', {}).get('breadth_gate', '?')}
主线主题: {themes_text}
选股信号: {signals_text}

要求：
1. 找出 2-4 个关键分歧，格式：
   - narrative_strong_data_weak: 讨论很热但数据不支持
   - data_strong_narrative_weak: 数据很强但讨论很少
   - view_data_conflict: 大 V 观点与系统数据冲突
2. 对每个分歧，说明：
   - type: 分歧类型
   - theme: 涉及主题
   - narrative_side: 叙事侧情况
   - data_side: 数据侧情况
   - risk_level: 风险等级 (low/medium/high)
3. 输出严格 JSON 数组：
[
  {{"type": "narrative_strong_data_weak", "theme": "低空经济", "narrative_side": "大V讨论多", "data_side": "系统无信号", "risk_level": "medium"}},
  ...
]
"""


def build_synthesis_prompt(date: str, yesterday: dict | None, narratives: list,
                           big_v_views: list, divergences: list,
                           market: dict, top100: dict, breakouts: list) -> str:
    """构建综合生成 Prompt。"""
    yesterday_text = ""
    if yesterday:
        yesterday_text = f"""【昨日分析回顾】
昨日结论: {yesterday.get('conclusion', '')}
昨日关注: {json.dumps(yesterday.get('watch_tomorrow', []), ensure_ascii=False)}
"""
    else:
        yesterday_text = "【昨日分析回顾】无（今日为首日分析）\n"

    narratives_text = json.dumps(narratives, ensure_ascii=False, indent=2)
    views_text = json.dumps(big_v_views, ensure_ascii=False, indent=2)
    divergences_text = json.dumps(divergences, ensure_ascii=False, indent=2)
    themes_text = json.dumps([
        c.get('cluster_name', '') if isinstance(c, dict) else str(c)
        for c in _normalize_clusters(top100.get('theme_clusters'))
    ], ensure_ascii=False)
    signals_text = json.dumps([f"{s['name']}({s['industry']}) 涨幅{s['pct_chg']:.1f}%" for s in breakouts[:15]], ensure_ascii=False)

    return f"""你是 AlphaRadar 盘后综合分析师。当前分析日期是 {date}（{date[:4]} 年 {date[4:6]} 月 {date[6:]} 日）。请基于以下所有信息生成 {date} 的盘后分析。所有日期、年份必须与 {date} 一致，禁止编造 2025 年或其他日期。

{yesterday_text}
【今日市场叙事】
{narratives_text}

【大 V 观点验证结果】
{views_text}

【关键分歧】
{divergences_text}

【系统数据】
大盘: 闸门={market.get('macro', {}).get('breadth_gate', '?')} count_250y={market.get('macro', {}).get('count_250y', '?')} width_50={market.get('macro', {}).get('width_50', '?')}%
主线主题: {themes_text}
选股信号: {signals_text}

要求：
1. 生成人类可读的盘后分析，包含以下部分：
   - 今日市场叙事（简洁概括）
   - 大 V 观点验证（重点验证 metalslime 和花匠秀）
   - 关键分歧
   - 昨日验证（如有昨日记忆）
   - 明日观察
   - 结论（一句话总结，谨慎/乐观/观望/警惕）
2. 完整文本格式要求：
   - 标题统一用「# {date} 盘后综合分析」，不要写 "2025-01-XX"、"2025-01-16" 等错误日期
   - 使用 Markdown 标题（# / ##）组织段落，不要使用 "══" 等装饰线
   - 仅在需要强调的关键词两侧使用 **加粗**，不要把整段文字都加粗
   - 使用简洁的中文列表，段落之间留一行空行
3. 不要给出具体买卖建议，只给出观察级判断
4. 输出必须包含两部分，禁止省略任何一部分：
   A. 完整文本（供人阅读）
   B. 结构化 JSON（供记忆保存），包含:
      overall_judgment, confidence, consensus_opportunities, divergence_risks,
      watch_tomorrow, conclusion, verified_yesterday

格式示例（必须严格遵守，JSON 部分不能省略）：
```
# {date} 盘后综合分析
...（完整分析文本）...

══ JSON ══
{{"overall_judgment": "...", "confidence": 0.7, "consensus_opportunities": [...], "divergence_risks": [...], "watch_tomorrow": [...], "conclusion": "...", "verified_yesterday": null}}
```

重要：无论分析文本多长，最后必须输出 `══ JSON ══` 和合法 JSON 对象，这是记忆保存的必要部分，缺失将导致系统无法运行。
"""


def build_verify_yesterday_prompt(date: str, yesterday: dict, market: dict, top100: dict,
                                  breakouts: list) -> str:
    """构建昨日验证 Prompt。"""
    watch_text = json.dumps(yesterday.get("watch_tomorrow", []), ensure_ascii=False)
    conclusion = yesterday.get("conclusion", "")

    themes_text = json.dumps([
        c.get('cluster_name', '') if isinstance(c, dict) else str(c)
        for c in _normalize_clusters(top100.get('theme_clusters'))
    ], ensure_ascii=False)
    signals_text = json.dumps([f"{s['name']}({s['industry']}) 涨幅{s['pct_chg']:.1f}%" for s in breakouts[:10]], ensure_ascii=False)

    return f"""当前分析日期是 {date}。请验证昨日 AlphaRadar 分析在 {date} 是否被验证。禁止编造其他日期或年份。

【昨日分析】
昨日结论: {conclusion}
昨日关注: {watch_text}

【今日系统数据】
大盘: 闸门={market.get('macro', {}).get('breadth_gate', '?')}
主线主题: {themes_text}
选股信号: {signals_text}

要求：
1. 检查昨日关注项中，哪些被今天数据验证，哪些被证伪
2. 对每个关注项，输出：
   - item: 关注项内容
   - status: verified / wrong / unclear
   - reason: 依据
3. 输出严格 JSON 数组：
[
  {{"item": "...", "status": "verified", "reason": "..."}},
  ...
]
"""
