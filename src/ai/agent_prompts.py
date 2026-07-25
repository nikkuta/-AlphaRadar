"""
AlphaRadar Daily Briefing Agent — Prompt 模板（V2.0）
====================================================
设计文档：docs/Daily_Briefing_Agent_V2_改造设计_20260725.md 第 4 节

V2.0 变化：
- 叙事提取不再让 LLM 输出强度（强度由 concept_strength 代码计算）
- 新增大V观点提取 prompt（AI 判断方向，替代关键词匹配）
- 大盘背景补成交额/指数，主线输入为完整聚类 + AI 市场总结
- 选股按策略分两组渲染，接入信号池总结与小作文结构化摘要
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


def _date_cn(date: str) -> str:
    """20260724 → '2026 年 07 月 24 日'"""
    return f"{date[:4]} 年 {date[4:6]} 月 {date[6:]} 日"


def _render_market(market: dict) -> str:
    """渲染大盘背景（含成交额与指数，V2.0 新增字段）。"""
    m = market.get("macro") or {}

    def _v(key, suffix="", dash="?"):
        val = m.get(key)
        return f"{val}{suffix}" if val is not None else dash

    return (
        f"宽度闸门: {_v('breadth_gate')}\n"
        f"年度新高家数: {_v('count_250y')}（10 日均值 {_v('count_250y_ma10')}）\n"
        f"50 日线上占比: {_v('width_50', '%')}（10 日均值 {_v('width_50_ma10', '%')}）\n"
        f"两市成交额: {_v('total_amount')} 亿（10 日均值 {_v('total_amount_ma10')} 亿）\n"
        f"中证全指: 收盘 {_v('index_close')}，涨跌幅 {_v('index_pct_chg', '%')}，MA10 {_v('index_ma10')}"
    )


def _render_clusters(top100: dict) -> str:
    """渲染完整聚类结果：簇名称、类型、核心逻辑、簇内股票及涨幅。"""
    lines = []
    for c in _normalize_clusters(top100.get("theme_clusters")):
        if not isinstance(c, dict):
            continue
        name = c.get("cluster_name", "未命名")
        ctype = c.get("cluster_type", "?")
        logic = c.get("core_logic", "")
        stocks = c.get("stocks", []) or []
        stock_text = "、".join([
            f"{s.get('name', '')}({s.get('pct_chg', 0):+.1f}%)"
            for s in stocks if isinstance(s, dict)
        ])
        lines.append(f"- 【{ctype}】{name}\n  核心逻辑: {logic}\n  簇内股票: {stock_text}")
    return "\n".join(lines)


def _render_signals(signals: dict) -> str:
    """渲染分组选股信号：突破组 / MA10 黄金坑组。"""
    breakout_text = "\n".join([
        f"- {s['name']}({s['ts_code']}) 涨幅{s['pct_chg']:+.1f}% 行业:{s['industry']} "
        f"概念:{'/'.join(s.get('concepts', [])) or '无'}"
        for s in signals.get("breakout", [])
    ]) or "无"

    pit_text = "\n".join([
        f"- {s['name']}({s['ts_code']}) 涨幅{s['pct_chg']:+.1f}% "
        f"MA10比值:{s.get('ma10_ratio')} 旗杆涨幅:{s.get('flagpole_gain')}% "
        f"量比:{s.get('vol_ratio_to_ma5')}"
        for s in signals.get("golden_pit", [])
    ]) or "无"

    return f"突破信号（放量突破百日新高）:\n{breakout_text}\n\nMA10 黄金坑信号（强势股回踩10日线）:\n{pit_text}"


def _render_xueqiu(xueqiu: list) -> str:
    """渲染大V 摘要。"""
    return "\n".join([
        f"@{x['user_name']}（发帖{x.get('post_count', '?')}条）: {x['summary']}"
        for x in xueqiu
    ]) or "无"


def _render_essay_digest(digest: dict | None) -> str:
    """渲染小作文结构化摘要。"""
    if not digest:
        return "无（今日小作文摘要未生成）"
    lines = [f"总条数 {digest.get('total_essays', 0)}，整体情绪: {digest.get('overall_sentiment', '?')}"]
    for t in digest.get("themes", []):
        targets = "、".join(t.get("targets", [])[:8])
        lines.append(
            f"- {t.get('theme')}（{t.get('type')}）提及 {t.get('mention_count', 0)} 条"
            f"｜涉及: {targets or '—'}｜{t.get('representative', '')[:80]}"
        )
    return "\n".join(lines)


def _render_narratives_with_strength(narratives: list) -> str:
    """渲染带强度口径的叙事列表（供分歧/综合 prompt 使用）。"""
    lines = []
    for n in narratives:
        strength = n.get("strength")
        if strength and "strength" in strength:
            s = strength
            strength_text = (
                f"板块强度 {s['strength']:.2f}"
                f"（涨幅 {s['gain']:.2f} / 趋势 {s['trend']:.2f} / 量能 {s['volume']:.2f} / 信号 {s['signal']:.2f}"
                f"，来自概念指数 {s.get('concept_name', '')} 公式计算）"
            )
        elif strength and "heat" in strength:
            strength_text = f"消息热度 {strength['heat']:.2f}（{strength.get('detail', '来源计数')}）"
        else:
            strength_text = "强度未计算"
        lines.append(
            f"- {n.get('theme')}（{n.get('type')}｜{n.get('trend')}）{strength_text}"
            f"｜来源: {json.dumps(n.get('sources', []), ensure_ascii=False)}"
        )
    return "\n".join(lines) or "无"


# ═══════════════════════════════════════════════════════════════════════════════
#  Step 3 叙事归纳
# ═══════════════════════════════════════════════════════════════════════════════

def build_narrative_prompt(date: str, market: dict, top100: dict, signals: dict,
                           signal_pool_summary: str, xueqiu: list,
                           essay_digest: dict | None) -> str:
    """构建叙事归纳 Prompt（V2.0）。

    LLM 只输出主题清单与来源，不输出任何强度数字。
    """
    return f"""你是 AlphaRadar 盘后分析师。当前分析日期是 {date}（{_date_cn(date)}），所有日期表述必须与此一致，禁止编造其他日期或年份。

【大盘背景】
{_render_market(market)}

【主线聚类（AI 已归类，与前端战情室一致）】
{_render_clusters(top100) or "无"}

【主线 AI 市场总结】
{top100.get('market_summary') or "无"}

【选股信号】
{_render_signals(signals)}

【信号池 AI 总结】
{signal_pool_summary or "无"}

【大V 当日摘要】
{_render_xueqiu(xueqiu)}

【小作文结构化摘要（已降噪）】
{_render_essay_digest(essay_digest)}

要求：
1. 归纳 3~6 个当天市场主要叙事，合并同质信息；
2. 每条叙事标注：
   - theme：主题名称。**只写板块或事件的本体名称**（如「半导体设备」「PCB」「长鑫存储上市」），
     不要带「退潮/发酵/异军突起/走强」等状态词（状态由 trend 字段表达），
     不要把多个板块用「与/、」拼在一起（拼在一起系统无法匹配板块指数）
   - type：「板块」（有对应行业/概念板块）或「消息」（一次性事件、传闻、个股新闻）
   - trend：新出现 / 持续发酵 / 退潮
   - sources：来源标注（从「主线聚类 / 选股信号 / 大V / 小作文」中标注，可多个）
3. 只提取数据中明确出现的叙事，禁止推测和编造；
4. 不输出任何强度、分数、数字评级（强度由系统另行计算）；
5. 输出严格 JSON 数组，如：
[
  {{"theme": "半导体设备", "type": "板块", "trend": "持续发酵", "sources": ["主线聚类", "小作文"]}},
  {{"theme": "长鑫存储上市", "type": "消息", "trend": "新出现", "sources": ["大V", "小作文"]}}
]
"""


# ═══════════════════════════════════════════════════════════════════════════════
#  Step 5 大V 观点提取（AI 语义判断，替代关键词匹配）
# ═══════════════════════════════════════════════════════════════════════════════

def build_view_extraction_prompt(date: str, xueqiu: list) -> str:
    """构建大V观点提取 Prompt（V2.0 新增）。

    由 LLM 根据摘要语义判断观点方向，不再用关键词匹配。
    """
    blocks = []
    for x in xueqiu:
        blocks.append(
            f"@{x['user_name']}（发帖 {x.get('post_count', '?')} 条）\n"
            f"摘要：{x.get('summary', '')}\n"
            f"提到板块：{json.dumps(x.get('mentions_sectors', []), ensure_ascii=False)}　"
            f"提到个股：{json.dumps(x.get('mentions_stocks', []), ensure_ascii=False)}　"
            f"操作信号：{json.dumps(x.get('action_signals', []), ensure_ascii=False)}"
        )
    xueqiu_text = "\n\n".join(blocks) or "无"

    return f"""你是 AlphaRadar 的大V观点整理员。当前分析日期是 {date}（{_date_cn(date)}）。
以下是 {date} 当天几位雪球大V 动态的 AI 摘要及其结构化标注，请把每位大V 的观点拆解为独立条目。

【大V 摘要与标注】
{xueqiu_text}

要求：
1. 每条观点输出：
   - big_v：大V名
   - target：观点针对的板块或个股
   - direction：看多 / 看空 / 中性
   - view_type：「基本面」或「技术面」。涉及供需、业绩、产能、产业趋势、政策等中长期逻辑的为「基本面」；
     涉及短线涨跌、买卖点、回踩、突破等短期走势判断的为「技术面」
   - view：一句话概括观点
   - reason：摘要中的依据（不超过 80 字）
2. direction 由你根据摘要语义判断：
   - 明确表达看好、加仓、买入、积极参与为「看多」；
   - 明确表达看空、减仓、卖出、回避为「看空」；
   - 仅客观描述、没有明确倾向、或仅提示风险但无操作指向为「中性」；
   - 注意「观望」「谨慎」「难参与」不等于看空，要结合上下文判断真实态度。
3. 只提取摘要中真实存在的观点，一位大V 可拆多条，无明确观点的大V 跳过；
4. 输出严格 JSON 数组：
[
  {{"big_v": "metalslime", "target": "锂矿", "direction": "看多", "view_type": "基本面", "view": "看好锂矿逻辑", "reason": "..."}}
]
"""


# ═══════════════════════════════════════════════════════════════════════════════
#  Step 6 观点验证
# ═══════════════════════════════════════════════════════════════════════════════

def build_view_verification_prompt(date: str, view: dict, market: dict, top100: dict,
                                   signals: dict) -> str:
    """构建单个大 V 观点验证 Prompt（V2.1 定价阶段框架）。

    基本面观点只判断定价阶段，不评判对错；技术面观点才做方向验证。
    """
    return f"""你是 AlphaRadar 数据验证员。当前分析日期是 {date}，请基于 {date} 的系统数据评估以下大 V 观点。禁止编造其他日期或年份。

【大 V 观点】
大 V: {view['big_v']}
观点: {view['view']}
方向/标的: {view.get('target', '')}（{view.get('direction', '中性')}）
观点类型: {view.get('view_type', '基本面')}
理由: {view.get('reason', '')}

【系统数据】
{_render_market(market)}

主线聚类:
{_render_clusters(top100) or "无"}

选股信号:
{_render_signals(signals)}

评估要求：
1. 判断该观点目前被系统数据**定价**到什么程度：
   - 未被定价：主线聚类无相关板块、选股信号无相关标的、大盘环境无呼应
   - 初步定价：有相关板块进入主线、或有相关个股入选信号、或大盘环境开始呼应
   - 充分定价：相关板块是绝对主线且信号密集，可能已充分反映（此时反而要提示拥挤风险）
2. 观点类型为「基本面」时：只判断定价阶段，direction_check 填「不适用」。
   注意：指数短期下跌不等于基本面观点错误，只说明市场尚未为该逻辑定价。
3. 观点类型为「技术面」时：除定价阶段外，另判断方向是否被数据支持（支持/不支持/中性）。
4. 给出具体依据（最多 3 条）。
5. 输出严格 JSON：
{{
  "pricing_stage": "未被定价 | 初步定价 | 充分定价",
  "direction_check": "支持 | 不支持 | 中性 | 不适用",
  "evidence": ["依据1", "依据2", "依据3"]
}}
"""


def build_concept_verification_prompt(view: dict, concept_daily: list,
                                      concept_members: list, signals: dict,
                                      concept_meta: dict = None) -> str:
    """构建概念数据补充验证 Prompt（V2.1 定价阶段框架 + 板块广度）。

    concept_meta: {"ma20": float, "ma60": float, "breadth": {member_count, up_ratio, new_high_20}}
    """
    daily_text = "\n".join([
        f"{d['trade_date']}: 收盘{d['close']:.2f} 涨幅{d.get('pct_change', 0):.2f}%"
        for d in concept_daily[-10:]
    ]) if concept_daily else "无日线数据"

    meta = concept_meta or {}
    ma_text = ""
    if concept_daily:
        close = concept_daily[-1].get("close", 0)
        ma20, ma60 = meta.get("ma20"), meta.get("ma60")
        if ma20 and ma60:
            pos20 = "上方" if close >= ma20 else "下方"
            pos60 = "上方" if close >= ma60 else "下方"
            ma_text = f"指数收盘 {close:.2f}，位于 MA20（{ma20:.2f}）{pos20}、MA60（{ma60:.2f}）{pos60}"

    breadth = meta.get("breadth") or {}
    breadth_text = (
        f"成分股 {breadth.get('member_count', 0)} 只：当日上涨家数占比 "
        f"{breadth.get('up_ratio', 0) * 100:.0f}%，收盘创近20日新高 {breadth.get('new_high_20', 0)} 家"
        if breadth else "无成分股广度数据"
    )

    return f"""请基于概念/行业指数数据评估大 V 观点（定价阶段框架）。

【大 V 观点】
{view['view']}（方向: {view.get('direction', '中性')}，类型: {view.get('view_type', '基本面')}，标的: {view.get('target', '')}）

【指数近10日走势】
{daily_text}

【指数中期趋势位置】
{ma_text or "无均线数据"}

【成分股当日广度】
{breadth_text}

【当日选股信号】
{_render_signals(signals)}

评估要求：
1. 判断该观点被概念数据**定价**到什么程度：
   - 未被定价：指数无异动、成分股广度低（上涨占比低、无新高个股）、与选股信号无重合
   - 初步定价：指数放量或站上 MA20、成分股广度回升、有个股开始创 20 日新高、与选股信号有少量重合
   - 充分定价：指数远离 MA20 大幅上涨、成分股普涨、新高家数多、与选股信号大量重合（提示拥挤风险）
2. 观点类型为「基本面」时：只判断定价阶段，direction_check 填「不适用」。
   指数短期下跌不等于基本面逻辑错误，只说明市场尚未定价。
3. 观点类型为「技术面」时：结合近 5 日走势与广度，判断方向是否被数据支持。
4. 输出严格 JSON：
{{
  "pricing_stage": "未被定价 | 初步定价 | 充分定价",
  "direction_check": "支持 | 不支持 | 中性 | 不适用",
  "member_overlap": "有重合 | 无重合 | 不确定",
  "summary": "一句话总结概念数据评估结果"
}}
"""


# ═══════════════════════════════════════════════════════════════════════════════
#  Step 7 分歧检测
# ═══════════════════════════════════════════════════════════════════════════════

def build_divergence_prompt(date: str, narratives: list, big_v_views: list,
                            market: dict, top100: dict, signals: dict) -> str:
    """构建分歧检测 Prompt。"""
    views_text = json.dumps(big_v_views, ensure_ascii=False, indent=2)

    return f"""当前分析日期是 {date}。请基于 {date} 的市场叙事与系统数据检测分歧。禁止编造其他日期或年份。

【市场叙事（强度为系统公式计算值，口径已注明）】
{_render_narratives_with_strength(narratives)}

【大 V 观点验证结果】
{views_text}

【系统数据】
{_render_market(market)}

主线聚类:
{_render_clusters(top100) or "无"}

选股信号:
{_render_signals(signals)}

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
  {{"type": "narrative_strong_data_weak", "theme": "低空经济", "narrative_side": "大V讨论多", "data_side": "系统无信号", "risk_level": "medium"}}
]
"""


# ═══════════════════════════════════════════════════════════════════════════════
#  Step 8 昨日验证 + 综合生成
# ═══════════════════════════════════════════════════════════════════════════════

def build_verify_yesterday_prompt(date: str, yesterday: dict, market: dict, top100: dict,
                                  signals: dict) -> str:
    """构建昨日验证 Prompt。"""
    watch_text = json.dumps(yesterday.get("watch_tomorrow", []), ensure_ascii=False)
    conclusion = yesterday.get("conclusion", "")

    return f"""当前分析日期是 {date}。请验证昨日 AlphaRadar 分析在 {date} 是否被验证。禁止编造其他日期或年份。

【昨日分析】
昨日结论: {conclusion}
昨日关注: {watch_text}

【今日系统数据】
{_render_market(market)}

主线聚类:
{_render_clusters(top100) or "无"}

选股信号:
{_render_signals(signals)}

要求：
1. 检查昨日关注项中，哪些被今天数据验证，哪些被证伪；
2. 对每个关注项，输出：
   - item: 关注项内容
   - status: verified / wrong / unclear
   - reason: 依据
3. 输出严格 JSON 数组：
[
  {{"item": "...", "status": "verified", "reason": "..."}}
]
"""


def build_synthesis_prompt(date: str, yesterday: dict | None, narratives: list,
                           big_v_views: list, divergences: list,
                           market: dict, top100: dict, signals: dict) -> str:
    """构建综合生成 Prompt。"""
    if yesterday:
        yesterday_text = f"""【昨日分析回顾】
昨日结论: {yesterday.get('conclusion', '')}
昨日关注: {json.dumps(yesterday.get('watch_tomorrow', []), ensure_ascii=False)}
"""
    else:
        yesterday_text = "【昨日分析回顾】无（今日为首日分析）\n"

    views_text = json.dumps(big_v_views, ensure_ascii=False, indent=2)
    divergences_text = json.dumps(divergences, ensure_ascii=False, indent=2)

    return f"""你是 AlphaRadar 盘后综合分析师。当前分析日期是 {date}（{_date_cn(date)}）。请基于以下所有信息生成 {date} 的盘后分析。所有日期、年份必须与 {date} 一致，禁止编造其他日期或年份。

{yesterday_text}
【今日市场叙事（强度为系统公式计算值，口径已注明，只许引用不得自造数字）】
{_render_narratives_with_strength(narratives)}

【大 V 观点验证结果】
{views_text}

【关键分歧】
{divergences_text}

【系统数据】
{_render_market(market)}

主线聚类:
{_render_clusters(top100) or "无"}

选股信号:
{_render_signals(signals)}

要求：
1. 生成人类可读的盘后分析，包含以下部分：
   - 今日市场叙事（简洁概括）
   - 大 V 观点验证（重点验证 metalslime 和花匠秀）
   - 关键分歧
   - 昨日验证（如有昨日记忆）
   - 明日观察
   - 结论（一句话总结，谨慎/乐观/观望/警惕）
2. 大 V 观点验证部分的写法：
   - 按「定价阶段」描述：未被定价（盘面无反映，不代表观点错）/ 初步定价（开始反映）/ 充分定价（已充分反映，注意拥挤风险）
   - 基本面观点不评判对错，只描述定价阶段和依据
   - 技术面观点可以结合数据说明方向是否被支持
   - 引用验证结果中的 pricing_stage、direction_check、summary、evidence 字段
3. 完整文本格式要求：
   - 标题统一用「# {date} 盘后综合分析」，不要写其他日期
   - 使用 Markdown 标题（# / ##）组织段落，不要使用 "══" 等装饰线
   - 仅在需要强调的关键词两侧使用 **加粗**，不要把整段文字都加粗
   - 使用简洁的中文列表，段落之间留一行空行
   - 引用强度数字时必须保留口径（板块强度来自概念指数公式，消息热度来自来源计数）
4. 不要给出具体买卖建议，只给出观察级判断
5. 输出必须包含两部分，禁止省略任何一部分：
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
