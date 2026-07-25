# Daily Briefing Agent V2 改造设计文档

> 版本：V2.0（草案）  日期：2026-07-25
> 状态：待评审，评审通过后实施
> 相关代码：`src/ai/daily_briefing_agent.py`、`src/ai/agent_tools.py`、`src/ai/agent_prompts.py`、`src/ai/agent_memory.py`、`src/crawlers/feishu_adapter.py`

---

## 1. 整体目标

### 1.1 这个 Agent 是干什么的

每天盘后，把系统当天产出的所有确定性数据（大盘、主线、选股）和舆情数据（雪球大V、飞书小作文）汇总，由大模型生成一份**人类可读的盘后综合分析**，回答四个问题：

1. 今天市场在讲什么故事（叙事）？
2. 大V的观点和系统数据是否互相印证？
3. 叙事和数据之间有哪些分歧（机会或风险）？
4. 昨天的判断今天兑现了吗？明天该盯什么？

分析结果存入 `agent_memory` 表，供前端「盘后分析」Tab 展示，并作为"昨日记忆"供次日 Agent 做连续性验证。

### 1.2 为什么要改造（现状痛点）

| # | 痛点 | 后果 |
|---|------|------|
| 1 | "主题强度 0.7/0.8"是 LLM 凭语感编的，没有公式 | 数字看似量化实则不可复现，同一天重跑结果不同，违背"AI 不参与打分"原则 |
| 2 | 大V观点方向靠关键词匹配（出现"观望"就判看空） | 判断粗糙，经常误判 |
| 3 | 小作文只喂前 30 条 × 200 字，实际每天 80~400 条 | 叙事提取的原材料缺了一大半，地基不稳 |
| 4 | 小作文表只存抓取时间，不存消息真实发布时间 | 无法区分"今天发的"和"昨天发的"，舆情时效性失真 |
| 5 | 主线输入给的是"成交额前 20 股票列表"，聚类结果只给两行字 | Agent 看到的主线和前端战情室不一致，簇内股票完全看不到 |
| 6 | 大盘输入缺两市成交额、指数位置；选股输入缺形态字段 | LLM 判断缺少关键上下文 |
| 7 | prompt 没告诉模型当前日期，输出幻觉出"2025 年" | 已在 V1 修复，V2 保留该修复 |

### 1.3 改造总原则

> **大模型只干语义活（认字、归纳、比对），所有数字由代码算（数数、公式）。**

- 凡是能数出来的（提及次数、来源数）→ 代码统计；
- 凡是能算出来的（板块强度、成交额 MA10）→ 确定性公式；
- 凡是需要理解的（这条消息在讲什么、这个观点是看多还是看空）→ 大模型。

### 1.4 预期收益

- 输出中每个数字都有出处，可审计、可回测、可复现；
- 叙事提取建立在全量小作文的结构化摘要上，不再瞎子摸象；
- 大V观点方向由大模型语义判断，不再被关键词坑；
- 小作文按真实发布时间过滤，舆情和交易日严格对齐；
- Agent 看到的主线 = 前端战情室展示的主线，人机一致。

---

## 2. 数据输入层（Agent 的原材料）

以下来源全部是本地 SQLite / CSV 缓存，读取过程**不调用大模型**。

### 2.1 大盘数据（来源：`market_macro_daily`、`index_summary`、指数日线缓存）

| 给 Agent 的字段 | 中文含义 | 来源与算法 |
|----------------|----------|-----------|
| 宽度闸门 | 市场总开关：CLOSED（关闭，弱势不开仓）/ OPEN | `market_macro_daily.breadth_gate`，现成 |
| 年度新高家数 | 当天创 250 日（约一年）新高的股票家数 | `count_250y`，现成 |
| 年度新高家数 MA10 | 上述家数的 10 日均值（看趋势） | `count_250y_ma10`，现成 |
| 50 日线上占比 | 收盘价站在 50 日均线上方的股票占比（%） | `width_50`，现成 |
| 50 日线上占比 MA10 | 上述占比的 10 日均值 | `width_50_ma10`，现成 |
| 两市成交额 | 当天全市场成交金额合计（亿元） | `total_amount`，现成但**目前没给 Agent，本次补上** |
| 两市成交额 MA10 | 成交额的 10 日均值（亿元） | **本次新增**：用 `market_macro_daily` 历史 `total_amount` 现算 |
| 中证全指收盘 | 中证全指（000985.CSI）收盘点位 | `index_summary.close`，现成 |
| 中证全指涨跌幅 | 当日涨跌幅（%） | `index_summary.pct_chg`，现成但**目前没接，本次补上** |
| 中证全指 MA10 | 指数的 10 日均线值 | **本次新增**：用 `cache/index_daily/000985.CSI.csv` 收盘价现算 |

### 2.2 主线数据（来源：`ai_radar_reports`）

给 Agent 的内容 = **前端战情室展示的完整内容**，不再给成交额股票列表。

| 给 Agent 的字段 | 中文含义 | 来源 |
|----------------|----------|------|
| AI 市场总结 | 主线雷达对当天聚类的整段文字总结 | `ai_radar_reports.market_summary` |
| 聚类簇列表 | 每个簇：簇名称、簇类型、核心逻辑、簇内股票名单及各自涨幅 | `ai_radar_reports.theme_clusters`（JSON） |

簇类型四种，含义如下：

| 簇类型 | 中文含义 |
|--------|----------|
| 今日绝对主线 | 当天最强、资金最集中的方向 |
| 新主线发车 | 刚启动、可能接棒的新方向 |
| 防守阵地 | 弱势中用于避险的方向 |
| 轮动/诱多噪音 | 疑似一日游或诱多的杂波 |

**砍掉**：原来的"成交额前 20 股票列表"不再给（信息已被聚类结果覆盖且更优）。

### 2.3 选股数据（来源：`signals` 表 + `stock_concept_tags` 表）

按策略分两组渲染，字段按下表：

**A 组：突破信号**（`strategy = 'MomentumCoarseFilter'`，放量突破百日新高）

| 给 Agent 的字段 | 中文含义 | 来源 |
|----------------|----------|------|
| 代码与名称 | 股票代码、股票名称 | `signals.ts_code / name` |
| 当日涨幅 | 涨跌幅（%） | `signals.pct_chg` |
| 所属行业 | 行业分类 | `signals.industry` |
| 概念标签 | AI 打的个股概念标签 | **本次新增**：按代码关联 `stock_concept_tags.tag` |

**B 组：MA10 黄金坑信号**（`strategy = 'ma10_golden_pit'`，强势股回踩 10 日线）

| 给 Agent 的字段 | 中文含义 | 来源 |
|----------------|----------|------|
| 代码与名称 | 股票代码、股票名称 | `signals.ts_code / name` |
| 当日涨幅 | 涨跌幅（%） | `signals.pct_chg` |
| MA10 比值 | 收盘价 ÷ 10 日均线，>1 表示站在 10 日线上方 | `signals.ma10_ratio`，已读取**本次补渲染** |
| 旗杆涨幅 | 旗形形态中前一波拉升的涨幅（%） | `signals.flagpole_gain`，已读取**本次补渲染** |
| 量比 | 当日成交量 ÷ 5 日均量，即放量倍数 | `signals.vol_ratio_to_ma5`，已读取**本次补渲染** |

### 2.4 信号池 AI 总结（来源：`signal_pool_summaries` 表）

管线 Step 4d 已生成的整段信号池总结文本（总览 + 强势概念 + 选股启示），**本次接入**，作为选股数据的补充叙事。

### 2.5 大V 摘要（来源：`xueqiu_summaries` 表）

给 Agent 的是**每位大V当天的 AI 摘要**，不给原始帖子。字段：

| 字段 | 中文含义 |
|------|----------|
| `user_name` | 大V 名称 |
| `summary` | 当日动态的 AI 摘要全文 |
| `key_points` | 要点列表（JSON 数组） |
| `mentions_stocks` | 提到的个股（JSON 数组） |
| `mentions_sectors` | 提到的板块（JSON 数组） |
| `action_signals` | 操作信号描述（JSON 数组） |
| `post_count` | 当天发帖数 |

### 2.6 小作文（来源：`feishu_essays` 表 → 先经"小作文分析 Agent"降噪）

主 Agent **不再直接读小作文原文**，改为消费小作文分析 Agent 产出的结构化摘要（见第 3 节）。

---

## 3. 新组件：小作文分析 Agent（降噪器）

角色定位与 `sentiment_summarizer.py` 一致：**纯粹的信息降噪器，不打分、不判断买卖点**。

### 3.1 发布时间改造（前置工作）

现状：飞书爬虫能拿到每条消息的真实发布时间（飞书 `create_time` 毫秒时间戳 → 北京时间字符串），JSON 缓存里保存在 `datetime` 字段；但入 SQLite 时被丢弃，`created_at` 存的是抓取时刻。

改造：

1. `feishu_essays` 表新增列 `published_at TEXT`（消息真实发布时间，北京时间，格式 `YYYY-MM-DD HH:MM:SS`）；
2. `feishu_adapter.py` 入库时把 `datetime` 字段写入 `published_at`；`created_at` 保留抓取时间不变；
3. 历史数据回填：从 `cache/news/feishu_essays_{date}.json` 日缓存读取 `datetime`，按 `essay_id`（= `content_hash`）匹配回填已入库记录；
4. 下游过滤规则：小作文分析 Agent 只处理 **`published_at` 属于当日**（北京时间 00:00~23:59）的消息；`published_at` 为空的旧数据按抓取日期兜底。

### 3.2 输入

当日 `feishu_essays` 中 `published_at` 属于当天的全部消息（通常 80~150 条，每条最多截取 400 字）。
若某天爆量超过 150 条：每 50 条为一批先各自提炼，再对批级结果做一次合并（map-reduce 两段式）。

### 3.3 输出（结构化 JSON，同时存表 `essay_daily_digest`，供主 Agent 和前端复用）

```json
{
  "date": "20260724",
  "total_essays": 86,
  "themes": [
    {
      "theme": "长鑫存储上市",
      "type": "消息",
      "mention_count": 5,
      "targets": ["存储芯片", "兆易创新"],
      "representative": "长鑫存储 IPO 过会传闻，预计募资 XXX 亿……"
    },
    {
      "theme": "先进封装",
      "type": "板块",
      "mention_count": 8,
      "targets": ["通富微电", "长电科技"],
      "representative": "AI 芯片带动 CoWoS 产能紧张……"
    }
  ],
  "overall_sentiment": "分化"
}
```

| 输出字段 | 中文含义 |
|----------|----------|
| `total_essays` | 当天有效小作文总条数（代码统计，不是 LLM 估的） |
| `themes[].theme` | 主题/消息名称 |
| `themes[].type` | 类型：`板块`（有对应板块指数，可算强度）或 `消息`（事件/传闻，只算热度） |
| `themes[].mention_count` | 提及该主题的小作文条数（**LLM 标注后由代码复核计数**） |
| `themes[].targets` | 主题涉及的个股或板块 |
| `themes[].representative` | 最有代表性的一条原文摘录（≤100 字） |
| `overall_sentiment` | 整体情绪：偏多 / 偏空 / 分化 |

### 3.4 Prompt 草案（小作文分析 Agent）

```
你是 AlphaRadar 的小作文信息降噪器。当前分析日期是 {date}（{year} 年 {month} 月 {day} 日）。
以下是 {date} 当天私域群发布的 {n} 条小作文，请做事实性归纳，不做任何投资判断。

【小作文列表】
[1] {content_1}
[2] {content_2}
...

要求：
1. 归并同类内容，提取被反复讨论的主题或消息，按提及条数从多到少排序，最多 15 个；
2. 每个主题标注：
   - theme：主题名称（板块名或事件名）
   - type：「板块」或「消息」。有对应行业/概念板块的填「板块」；一次性事件、传闻、个股新闻填「消息」
   - targets：涉及的个股或板块名称（数组）
   - representative：最能代表该主题的一条原文摘录（不超过 100 字，必须原文照抄，不得改写）
   - source_indexes：提及该主题的小作文编号数组（如 [1, 5, 12]）
3. 判断整体情绪：偏多 / 偏空 / 分化；
4. 输出严格 JSON，格式：
{
  "themes": [{"theme": "...", "type": "板块", "targets": [...], "representative": "...", "source_indexes": [1, 5]}],
  "overall_sentiment": "分化"
}
5. 禁止编造原文中不存在的主题；提及条数由系统根据 source_indexes 自动统计，你只需标对编号。
```

要点：`mention_count` 不让 LLM 填数字，改为让它标 `source_indexes`（哪些条目属于这个主题），**代码用数组长度做最终计数**——计数权在代码，LLM 只做归类。

---

## 4. 主 Agent 流程（八步）

```
输入层（第2节全部数据 + 第3节小作文摘要 + 昨日记忆）
  │
  Step 1  读取昨日记忆（agent_memory 表，纯代码）
  Step 2  读取今日输入层数据（agent_tools，纯 SQL/计算）
  Step 3  叙事归纳        → 大模型
  Step 4  大V观点提取     → 大模型（替代关键词匹配，见第6节）
  Step 5  指数语义匹配    → 大模型批量映射 + 代码校验（见第 5b 节，20260725 追加）
  Step 6  强度/热度计算   → 纯代码（确定性公式，见第5节）
  Step 7  大V观点验证     → 大模型 + 概念/行业指数数据（匹配到即强制二次验证）
  Step 8  分歧检测        → 大模型
  Step 9  昨日验证 + 综合生成 → 大模型（一次调用产出正文+JSON）
  │
输出：agent_memory 表 → Supabase → 前端「盘后分析」Tab
```

### Step 5b 指数语义匹配（大模型 + 代码校验，20260725 追加）

解决同义词问题：大V 说「锂矿」，同花顺指数里叫「盐湖提锂」；说「光模块」，指数里叫「共封装光学(CPO)」。字符串匹配永远搭不上，需要语义理解。

三级匹配流水（`src/ai/concept_matcher.py` + `agent_tools.fuzzy_lookup_concept`）：

1. **语义匹配（LLM，批量一次调用）**：把当天全部概念指数（type=N）+ 行业指数（type=I）的标准名（约 1690 个，进程内缓存）和待映射标的（叙事主题 + 观点标的，一天一二十个）一起给 LLM，要求每个标的从列表中**原样照抄**一个最接近的指数名或填 null；
2. **代码校验（计数权在代码）**：LLM 返回的指数名必须真实存在于名单，否则丢弃；
3. **字符串模糊匹配（代码兜底）**：语义匹配未命中的标的，回退到候选清洗 + 双名单包含匹配 + 单字行业反向兜底；
4. 最终仍无匹配：板块类叙事降级按消息热度处理，观点验证仅基于系统数据。

实测样例：「锂矿」→「盐湖提锂」、「光模块」→「CPO(共封装光学)」、「交换机」→「通信传输设备」行业、「长鑫存储」→ null（正确识别为事件而非板块）。

### Step 3 叙事归纳（大模型）

输入：大盘数据、完整聚类结果、AI 市场总结、大V 摘要文本、小作文结构化摘要。
输出：叙事列表，每项只含 `theme`（主题）、`trend`（新出现/持续发酵/退潮）、`sources`（来源标注）、`type`（板块/消息）。
**不再让 LLM 输出 strength。**

Prompt 草案：

```
你是 AlphaRadar 盘后分析师。当前分析日期是 {date}（{year} 年 {month} 月 {day} 日），
所有日期表述必须与此一致，禁止编造其他日期或年份。

【大盘背景】
宽度闸门: {breadth_gate}
年度新高家数: {count_250y}（10 日均值 {count_250y_ma10}）
50 日线上占比: {width_50}%（10 日均值 {width_50_ma10}%）
两市成交额: {total_amount} 亿（10 日均值 {total_amount_ma10} 亿）
中证全指: 收盘 {index_close}，涨跌幅 {index_pct_chg}%，MA10 {index_ma10}

【主线聚类（AI 已归类）】
{每个簇：簇名称｜簇类型｜核心逻辑｜簇内股票及涨幅}

【主线 AI 市场总结】
{market_summary}

【选股信号】
突破信号：{代码名称｜涨幅｜行业｜概念，逐只列出}
MA10 黄金坑信号：{代码名称｜涨幅｜MA10 比值｜旗杆涨幅｜量比，逐只列出}

【信号池 AI 总结】
{signal_pool_summary}

【大V 当日摘要】
{每位大V：@名称 + 摘要全文}

【小作文结构化摘要】
总条数 {total_essays}，整体情绪 {overall_sentiment}
{每个主题：主题名｜板块或消息｜提及 N 条｜涉及标的｜代表原文}

要求：
1. 归纳 3~6 个当天市场主要叙事，合并同质信息；
2. 每条叙事标注：theme（主题）、type（板块/消息）、trend（新出现/持续发酵/退潮）、sources（来源，从「主线聚类/选股信号/大V/小作文」中标注）；
3. 只提取数据中明确出现的叙事，禁止推测和编造；
4. 不输出任何强度、分数、数字评级（强度由系统另行计算）；
5. 输出严格 JSON 数组。
```

### Step 4 强度/热度计算（纯代码，详见第 5 节）

对 Step 3 输出的每条叙事：板块类算"板块强度"，消息类算"消息热度"。

### Step 5 大V 观点提取（大模型，替代关键词匹配）

输入：每位大V 的摘要全文 + 结构化字段（提到的个股/板块/操作信号）。
输出：观点列表 `big_v`（大V名）、`target`（观点标的）、`direction`（看多/看空/中性）、`view`（一句话观点）、`reason`（依据摘要）。

Prompt 草案：

```
你是 AlphaRadar 的大V观点整理员。当前分析日期是 {date}。
以下是 {date} 当天几位雪球大V 动态的 AI 摘要及其结构化标注，请把每位大V 的观点拆解为独立条目。

【大V 摘要与标注】
@metalslime（发帖 {post_count} 条）
摘要：{summary}
提到板块：{mentions_sectors}　提到个股：{mentions_stocks}　操作信号：{action_signals}
...

要求：
1. 每条观点输出：big_v（大V名）、target（针对的板块或个股）、direction（看多/看空/中性）、
   view（一句话概括观点）、reason（摘要中的依据，不超过 80 字）；
2. direction 由你根据摘要语义判断：明确表达看好/加仓/买入为「看多」；明确表达看空/减仓/卖出/回避为「看空」；
   仅客观描述或没有明确倾向为「中性」。注意「观望」「谨慎」不等于看空，要结合上下文；
3. 只提取摘要中真实存在的观点，一位大V 可拆多条，无观点的大V 跳过；
4. 输出严格 JSON 数组。
```

### Step 6 大V 观点验证（大模型 + 概念数据，V2.1 定价阶段框架）

**V2.1 方法论修正（20260725）**：基本面观点（供需、业绩、产业趋势）不能用指数 5 日涨跌判对错，验证框架从「判对错」改为「判定价阶段」。

- 观点提取时 LLM 标注 `view_type`：「基本面」（中长期逻辑）或「技术面」（短线走势判断）；
- 每个观点先与大盘/主线/选股数据比对（一次 LLM 调用）；
- **板块类观点强制触发概念/行业指数验证**（三级匹配流水见 Step 5b），输入数据从「指数近 5 日线」扩充为：
  - 指数近 10 日走势；
  - 指数与 MA20/MA60 的位置关系（中期趋势，由 `ths_daily` 近 90 日现算）；
  - 成分股当日广度（确定性统计，见 `agent_tools.get_concept_breadth`）：上涨家数占比、收盘创近 20 日新高家数（成分股取前 60 只，数据源 `daily_indicators`）；
- 验证输出统一为：
  - `pricing_stage`：未被定价（盘面无反映，不代表观点错）/ 初步定价（开始反映）/ 充分定价（已充分反映，注意拥挤风险）；
  - `direction_check`：支持 / 不支持 / 中性 / 不适用（基本面观点固定为「不适用」）；
  - `evidence` / `summary`。

### Step 7 分歧检测（大模型）

输入：Step 3 叙事（含 Step 4 算好的强度/热度）、Step 6 验证后的大V 观点、大盘与主线数据。
输出：分歧列表 `type`（叙事强数据弱/数据强叙事弱/观点数据冲突）、`theme`、`narrative_side`、`data_side`、`risk_level`（低/中/高）。
Prompt 与 V1 基本一致，仅把输入中的"强度"替换为确定性数值并注明口径（"板块强度来自概念指数公式，消息热度来自来源计数"）。

### Step 8 昨日验证 + 综合生成（大模型，一次调用）

输入：昨日记忆（昨日结论 + 明日观察清单）、今日全部中间结果。
输出两部分：

- **正文**（供人阅读）：标题固定 `# {date} 盘后综合分析`，六个小节依次为：今日市场叙事、大V 观点验证、关键分歧、昨日验证、明日观察、结论；
- **结构化 JSON**（`══ JSON ══` 分隔符后）：`overall_judgment`（总体判断）、`confidence`（把握度 0~1）、`consensus_opportunities`（共识机会）、`divergence_risks`（分歧风险）、`watch_tomorrow`（明日观察清单）、`conclusion`（一句话结论）、`verified_yesterday`（昨日验证结果）。

格式纪律（沿用 V1 修复）：标题日期必须是传入的 {date}；JSON 段不可省略；加粗仅用于关键词。

### 输出落库（`agent_memory` 表，字段不变）

`date / generated_at / narratives / big_v_views / divergences / overall_judgment / confidence / consensus_opportunities / divergence_risks / watch_tomorrow / conclusion / verified_yesterday / raw_analysis`

前端展示逻辑不变（渲染 `raw_analysis` 正文 + `overall_judgment` + `confidence`）。

---

## 5. 强度与热度的确定性公式

### 5.1 板块强度（0~1，越高越强）

适用对象：`type = 板块` 的叙事主题。数据来源：同花顺概念指数日线（`ths_daily`，近 5 个交易日）+ 成分股（`ths_member`）+ 当日选股信号。

四个分项，各自归一化到 0~1 后加权：

| 分项 | 中文含义 | 算法 | 权重 |
|------|----------|------|------|
| 涨幅分 | 指数当日涨跌幅 | min(max(当日涨幅% ÷ 5, -1), 1)，即涨 5% 封顶 | 0.35 |
| 趋势分 | 指数收盘相对 MA10 的偏离度 | min(max((收盘÷MA10 − 1) × 10, -1), 1)，偏离 10% 封顶 | 0.25 |
| 量能分 | 指数当日成交量相对 5 日均量的倍数 | min(量比 ÷ 2, 1)，2 倍量封顶；无成交量数据时取 0.5 中性 | 0.25 |
| 信号分 | 该概念成分股中当天入选选股信号的家数 | min(家数 ÷ 3, 1)，3 家封顶 | 0.15 |

`板块强度 = 0.35×涨幅分 + 0.25×趋势分 + 0.25×量能分 + 0.15×信号分`，负值截断为 0。

概念匹配失败（LLM 给的主题名在 `ths_index` 里找不到对应指数）时，降级按消息类算热度，并在输出中标注"概念未匹配"。

> 权重为初版经验值，写入配置文件可调；任何调整都会改变输出，调整需记录。

### 5.2 消息热度（0~1）

适用对象：`type = 消息` 的叙事主题（无板块指数可算）。

`消息热度 = 提及该主题的独立来源数 ÷ 当日全部来源数`

- 独立来源数 = 提及该主题的大V 人数 + 小作文分析 Agent 标注的 `mention_count`（条数）；
- 全部来源数 = 当天有摘要的大V 人数 + 当天小作文总条数 `total_essays`。

全部由代码统计，无 LLM 参与。

### 5.3 展示口径

综合生成 prompt 中明确告知 LLM 每个数字的口径，例如：
"先进封装（板块强度 0.62：涨幅分 0.4 / 趋势分 0.6 / 量能分 0.8 / 信号分 0.67）"
"长鑫存储上市（消息热度 0.06：86 条小作文中提及 5 条 + 1 位大V）"
LLM 只许引用，不得自造新数字。

---

## 6. 数据库改动

### 6.1 `feishu_essays` 表加列

```sql
ALTER TABLE feishu_essays ADD COLUMN published_at TEXT;
CREATE INDEX IF NOT EXISTS idx_fe_essays_published ON feishu_essays(published_at);
```

| 列 | 中文含义 |
|----|----------|
| `published_at` | 消息真实发布时间（北京时间，`YYYY-MM-DD HH:MM:SS`），来自飞书 `create_time` |
| `created_at`（已有） | 抓取入库时间，保留不动 |

历史回填：遍历 `cache/news/feishu_essays_{date}.json`，按 `essay_id`（即内容哈希）匹配更新 `published_at`；缓存缺失的行置空，下游按抓取日期兜底。
Supabase 侧同步加列（同步脚本是覆盖式，需先在 Supabase 执行同样的 `ALTER TABLE`）。

### 6.2 新表 `essay_daily_digest`（小作文每日摘要）

```sql
CREATE TABLE IF NOT EXISTS essay_daily_digest (
    date            TEXT PRIMARY KEY,   -- 交易日
    total_essays    INTEGER,            -- 当天有效小作文条数
    digest_json     TEXT,               -- 结构化摘要 JSON（第 3.3 节）
    model           TEXT,               -- 使用的模型名
    generated_at    TEXT                -- 生成时间
);
```

加入 `sync_to_supabase.py` 的覆盖式同步表清单；前端是否展示另议（先只供 Agent 消费）。

---

## 7. 文件改动清单

| 文件 | 改动 |
|------|------|
| `src/crawlers/feishu_adapter.py` | 入库写入 `published_at` |
| `src/core/db.py` | `feishu_essays` 加列、新建 `essay_daily_digest` 表及 upsert 函数 |
| `scripts/backfill_essay_published_at.py`（新增） | 历史数据回填发布时间 |
| `src/ai/essay_summarizer.py`（新增） | 小作文分析 Agent（降噪器，含 map-reduce） |
| `src/ai/agent_tools.py` | 大盘补成交额/MA10/指数涨跌幅/指数 MA10 计算；主线改读完整聚类+市场总结；选股分组+概念关联；接入信号池总结、小作文摘要 |
| `src/ai/agent_prompts.py` | 按第 4 节重写全部 prompt |
| `src/ai/daily_briefing_agent.py` | 流程编排调整：叙事（无强度）→ 代码算强度 → AI 观点提取 → 强制概念验证 → 分歧 → 综合 |
| `src/ai/concept_strength.py`（新增） | 板块强度/消息热度公式（第 5 节） |
| `scripts/pipeline.py` | Step 5c 前先跑小作文分析 Agent |
| `scripts/sync_to_supabase.py` | 同步清单加 `essay_daily_digest`；`feishu_essays` 如已有同步逻辑则带新列 |
| `config/supabase_schema.sql` | 补充两张表的建表/加列语句 |
| `tests/smoke_test.py` | 新增：强度公式边界用例（涨幅 5% 封顶、量比 2 倍封顶、概念未匹配降级）、发布时间过滤用例 |

---

## 8. 实施顺序

1. 数据库加列 + 回填脚本 + 历史回填（不动 Agent，先补数据地基）；
2. `concept_strength.py` 公式 + 冒烟测试；
3. `essay_summarizer.py` 小作文降噪器 + 单日试跑（人工检查摘要质量）；
4. `agent_tools.py` 输入层改造；
5. `agent_prompts.py` + `daily_briefing_agent.py` 主流程改造；
6. 0722~0724 三天重跑，人工对比新旧输出；
7. pipeline 编排 + Supabase 同步 + 文档（FEATURE_REGISTRY）更新；
8. 提交推送。

---

## 9. 附：Agent 输出示例（改造后期望形态）

```markdown
# 20260724 盘后综合分析

## 今日市场叙事
半导体设备与材料持续发酵（板块强度 0.62：涨幅 0.4 / 趋势 0.6 / 量能 0.8 / 信号 0.67），
长鑫存储上市传闻升温（消息热度 0.06：86 条小作文提及 5 条 + 1 位大V）……

## 大V观点验证
metalslime 看多科技股：部分支持（主线含半导体设备，但选股信号无科技股）……

## 关键分歧
……
```

每个括号里的数字都能在第 5 节公式或第 3 节计数中复算出来。
