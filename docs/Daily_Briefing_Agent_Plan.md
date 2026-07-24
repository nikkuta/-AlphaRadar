# AlphaRadar Daily Briefing Agent（盘后分析 Agent）方案

> 版本: V1.3 | 日期: 2026-07-20 | 状态: Slice 1 设计定稿

---

## 一、要解决的核心痛点

当前 AlphaRadar 每天产出大量有价值的数据，但它们是**碎片化**的：

- 大盘一个 Tab，主线一个 Tab，选股一个 Tab
- 大 V 一个 Tab，小作文一个 Tab
- 每个模块独立分析，彼此没有联系
- 今天看不到昨天说了什么，昨天判断今天有没有验证也没人管

结果是：**用户每天要在多个 Tab 之间切换，自己把信息串起来**。系统会分析，但不会「再进一步」。

这个 Agent 的目标就是解决三个问题：

1. **碎片化**：把大盘、主线、选股、大 V、小作文统一成一份分析
2. **无记忆**：记住昨天分析过什么、验证过什么
3. **无连续性**：今天分析接着昨天讲，而不是每天重新开始

> 最终目标：每天打开一个 Tab，就能看到「市场在讲什么故事、这些故事靠不靠谱、和我们自己的数据哪里一致/哪里不一致、明天该观察什么」。

---

## 二、核心设计：不是蒸馏人，而是连接信息

之前讨论过「蒸馏 metalslime」，结论是：**单从一个大 V 的碎片帖子里蒸馏出稳定判断能力，不可行。**

但这个项目仍然有价值，因为价值不在于「复制某个大 V」，而在于：

> **把系统自己的数据和外部观点（大 V + 小作文）连接起来，发现故事与事实之间的共识、矛盾和演变。**

这个 Agent 不是「metalslime 分身」，而是一个**盘后信息整合与分歧检测器**。

---

## 三、ABC 统一框架

三个模块可以合成一个 Agent：

### A. 观点验证（Verify）

- 从 6 位大 V 当日摘要中提取具体观点
- 用 AlphaRadar 系统数据验证：这些观点被支持、被反驳、还是无法验证

### B. 叙事追踪（Narrative）

- 从 6 位大 V + 全量小作文中提取当天市场的「主流叙事」
- 追踪叙事变化：新出现、持续发酵、退潮

### C. 分歧检测（Divergence）

- 找出「故事很热闹但数据不支持」或「数据很强但没人讨论」的地方
- 这些不一致往往是最值得观察的

### 三者的关系

```
提取叙事（B） →  验证观点（A）  →  发现分歧（C）
    ↓                ↓               ↓
 市场在讲什么      故事靠不靠谱     哪里脱节值得看
```

---

## 四、输入数据

### 4.1 系统自有数据（核心输入）

| 数据 | 来源 | 说明 |
|------|------|------|
| 大盘状态 | `market_macro_daily` + `market_breadth` | 闸门 OPEN/CLOSED、宽度、六大指数 |
| 主线/TOP100 | `top_100_history` + `ai_radar_reports` | 成交额 TOP100 + AI 聚类主题 |
| 选股信号 | `signals` 表 | 突破信号 + MA10 黄金坑信号（按 `strategy` 字段区分） |
| 大 V 摘要 | `xueqiu_summaries` | 6 位大 V 当日摘要 |
| 全量小作文 | `feishu_essays`（新增） | 所有私域小作文原文 |

### 4.2 按需调用的外部数据

| 数据 | 接口 | 触发条件 | 说明 |
|------|------|---------|------|
| 同花顺概念/行业指数 | `ths_index` | 大 V/小作文提到具体概念 | 找到概念代码 |
| 同花顺概念成分股 | `ths_member` | 已定位概念代码 | 拿到成分股 |
| 同花顺指数日线 | `ths_daily` | 需要看概念走势 | 概念近 N 天走势 |

### 4.3 明确不接入（Slice 1）

| 数据 | 原因 |
|------|------|
| 龙虎榜 | 增加复杂度，Slice 1 先用系统自有信号足够 |
| 融资融券 | 同上 |
| 券商金股 | 月度数据，节奏不匹配 |
| 个股资金流向 | 系统已有成交额/涨幅，先用这些 |
| 财务指标 | 基本面分析，非 Slice 1 重点 |

> 原则：先把**系统自己分析出来的东西**和**外部观点**串起来，外部数据只在提到具体概念时按需补充。

---

## 五、记忆与连续性设计

这是解决原始痛点的核心。

### 5.1 记忆表 `agent_memory`

```sql
CREATE TABLE IF NOT EXISTS agent_memory (
    date                TEXT PRIMARY KEY,
    generated_at        TEXT,
    
    -- 今日市场叙事
    narratives          TEXT,          -- JSON array: [{theme, sources, trend, strength}, ...]
    
    -- 大 V 观点验证
    big_v_views         TEXT,          -- JSON array: [{big_v, view, target, verification, evidence}, ...]
    
    -- 分歧检测
    divergences         TEXT,          -- JSON array: [{type, description, narrative_side, data_side}, ...]
    
    -- 我们自己的综合判断
    overall_judgment    TEXT,          -- 乐观/谨慎/观望/警惕
    confidence          REAL,          -- 0-1
    consensus_opportunities TEXT,      -- JSON array
    divergence_risks    TEXT,          -- JSON array
    watch_tomorrow      TEXT,          -- JSON array
    conclusion          TEXT,          -- 人类可读结论
    
    -- 昨日验证结果
    verified_yesterday  TEXT,          -- JSON array: 昨天的重要观点/叙事今天验证结果
    
    -- 完整文本
    raw_analysis        TEXT
);
```

### 5.2 连续性机制

每天 Agent 运行时：

1. 读取昨日 `agent_memory`
2. 检查昨日记录中的 `narratives`、`big_v_views`、`watch_tomorrow`
3. 判断这些昨日内容今天是否被验证、延续、还是证伪
4. 把验证结果写入今日的 `verified_yesterday`
5. 生成今日分析时，明确提及「昨天我们认为 X，今天 Y」

### 5.3 记忆压缩

- 保留最近 **30 天**完整记忆
- 30 天前只保留关键结论和验证结果
- 避免记忆过长导致 LLM 上下文爆炸

---

## 六、每日工作流

```python
def run_daily_briefing(date: str):
    # 1. 读取昨日记忆（连续性）
    yesterday = memory.load(yesterday_date(date))

    # 2. 读取今日系统数据（无外部调用）
    market = tools.get_market_context(date)
    top100 = tools.get_top_100_and_themes(date)
    breakouts = tools.get_breakout_signals(date)      # 含 MA10 黄金坑
    xueqiu = tools.get_xueqiu_summaries(date)
    essays = tools.get_all_essays(date)

    # 3. 提取今日市场叙事（B）
    narratives = extract_narratives(xueqiu, essays, market, top100)

    # 4. 从大 V 中提取观点并验证（A）
    big_v_views = []
    for view in extract_views(xueqiu):
        evidence = verify_view_with_system_data(view, market, top100, breakouts)
        
        # 如果涉及概念，按需补充外部数据
        if evidence.get('needs_concept_data'):
            concept_info = tools.lookup_concept(view['target_concept'])
            if concept_info:
                concept_daily = tools.get_concept_daily(concept_info['ts_code'], ...)
                concept_members = tools.get_concept_members(concept_info['ts_code'])
                evidence.update(verify_with_concept_data(view, concept_daily, concept_members, breakouts))
        
        big_v_views.append({**view, **evidence})

    # 5. 检测分歧（C）
    divergences = detect_divergences(narratives, big_v_views, market, top100, breakouts)

    # 6. 验证昨日内容
    verified_yesterday = verify_yesterday(yesterday, market, top100, breakouts, narratives)

    # 7. 生成综合判断
    analysis = synthesize(
        narratives=narratives,
        big_v_views=big_v_views,
        divergences=divergences,
        verified_yesterday=verified_yesterday,
        market=market,
        top100=top100,
        breakouts=breakouts,
    )

    # 8. 保存记忆
    memory.save(date, analysis)
    return analysis
```

---

## 七、输出格式

### 7.1 人类可读文本

```
══ 2026-07-20 盘后分析 ══

【一、今日市场叙事】
今日市场主要讨论三个方向：
1. 半导体：4/6 大 V 提及，小作文持续预热，主题为国产替代加速
2. 低空经济：1 位大 V 提及，小作文零星出现，但无明显新催化
3. 军工：2 位大 V 观点分歧，未形成一致叙事

【二、大 V 观点验证】
1. metalslime：看好半导体设备
   → 验证：支持
   → 依据：系统主线聚类中有半导体；signals 出现 3 只半导体相关信号；
            小作文持续预热；ths_daily 885908.TI 近 5 日 +8%

2. 花匠秀：认为大盘 OPEN 但基础不稳
   → 验证：部分支持
   → 依据：闸门 OPEN，但 width_50 刚站上 MA10 第 1 天，成交额未放大

3. 冲向流动性：看好军工
   → 验证：不支持
   → 依据：系统主线无军工信号；今日无军工相关突破股；大 V 内部意见分歧

【三、关键分歧】
- 叙事强、数据弱：低空经济（讨论存在，但系统主线和选股均无信号）
- 数据强、叙事弱：消费电子（系统主线出现，但大 V 几乎未提及）
- 叙事数据一致：半导体（讨论热 + 系统数据支持）

【四、昨日验证】
- 昨日核心叙事「光伏可能反弹」：今日光伏概念指数 -2%，叙事退潮，判断错误
- 昨日观点「metalslime 看好半导体」：今日半导体继续走强，观点验证成功

【五、明日观察】
1. 半导体概念指数能否守住 5 日线
2. 成交额是否放大（今日缩量）
3. 低空经济是否出现新催化或系统信号
4. 消费电子的独立信号是否发酵

【六、结论】
谨慎偏多。半导体方向叙事与数据一致，是当下最清晰方向，但大盘基础不牢，
宜观察不宜追高。低空经济存在叙事过热但数据不足的风险。消费电子出现数据信号
但未被大 V 关注，值得跟踪。
```

### 7.2 结构化 JSON

```json
{
  "date": "20260720",
  "narratives": [
    {"theme": "半导体", "trend": "持续发酵", "sources": ["metalslime", "Joshua_ss", "小作文"], "strength": 0.8},
    {"theme": "低空经济", "trend": "零星", "sources": ["花匠秀"], "strength": 0.3}
  ],
  "big_v_views": [
    {"big_v": "metalslime", "view": "看好半导体设备", "verification": "supported", "evidence": [...]},
    {"big_v": "花匠秀", "view": "大盘基础不稳", "verification": "partially_supported", "evidence": [...]}
  ],
  "divergences": [
    {"type": "narrative_strong_data_weak", "theme": "低空经济", "description": "讨论存在但系统无信号"},
    {"type": "data_strong_narrative_weak", "theme": "消费电子", "description": "系统主线出现但大 V 未提及"}
  ],
  "overall_judgment": "谨慎偏多",
  "confidence": 0.65,
  "verified_yesterday": [
    {"item": "光伏可能反弹", "status": "wrong", "reason": "光伏概念指数 -2%"}
  ],
  "watch_tomorrow": ["半导体 5 日线", "成交额", "低空经济催化", "消费电子信号"],
  "conclusion": "谨慎偏多。半导体方向..."
}
```

---

## 八、与现有系统的关系

### 不改动的部分

- `pipeline.py` 主流程不变
- `scan_market.py` 筛选逻辑不变
- `market_radar.py` 闸门逻辑不变
- `theme_radar.py` 主线逻辑不变
- 大 V 抓取、小作文抓取不变

### 新增的部分

- `agent_memory` 表（记忆）
- `feishu_essays` 表（全量小作文）
- `src/ai/daily_briefing_agent.py` 主模块
- `src/ai/agent_memory.py` 记忆读写
- `src/ai/agent_tools.py` 工具封装
- `src/ai/agent_prompts.py` Prompt 模板
- `scripts/pipeline.py` 最后一步调用 Agent（可选，默认关闭）
- `sync_to_supabase.py` 同步 `agent_memory` 到 Supabase（前端展示用）
- 前端新增「盘后分析」Tab（Slice 1 可只做文本输出，Slice 2 做前端）

---

## 九、风险与边界

| 风险 | 控制措施 |
|------|---------|
| 幻觉 | 所有结论必须标注数据源；观点验证必须有明确依据 |
| 过度交易建议 | 只输出「观察/关注/警惕」，不下达买入卖出指令 |
| 叙事提取偏差 | 多个大 V 和小作文综合提取，避免被单一大 V 带偏 |
| 概念匹配错误 | 字符串匹配 + LLM 二次确认；失败时降级 |
| 记忆污染 | 60 天完整记忆，超期压缩 |
| 外部接口失效 | `ths_*` 工具失败降级，不影响核心分析 |

---

## 十、Slice 1 实施计划

> 不是传统 MVP，也不是 throwaway。Slice 1 是一个真实可用的第一版，跑 1-2 周验证价值。

### 10.1 目标

实现完整闭环：昨日记忆 → 读取今日系统数据 → 提取叙事 → 验证观点 → 检测分歧 → 验证昨日 → 生成结论 → 保存记忆。

### 10.2 新增/修改文件

| 文件/表 | 改动 | 优先级 |
|--------|------|--------|
| `src/core/db.py` | 新增 `agent_memory` 表 | P0 |
| `src/core/db.py` | 新增 `feishu_essays` 表 | P0 |
| `src/crawlers/feishu_adapter.py` | 全量写入 `feishu_essays` | P0 |
| `src/ai/agent_memory.py` | 记忆读写 | P0 |
| `src/ai/agent_tools.py` | 工具封装（读系统数据 + ths_* 按需工具） | P0 |
| `src/ai/agent_prompts.py` | Prompt 模板（叙事提取、观点验证、分歧检测、综合生成） | P0 |
| `src/ai/daily_briefing_agent.py` | 主入口 | P0 |
| `scripts/pipeline.py` | 最后一步调用 Agent（可选，默认关闭） | P1 |
| `scripts/sync_to_supabase.py` | 同步 `agent_memory` 到 Supabase | P1 |
| `frontend/index.html` | 新增「盘后分析」Tab | P2 |

### 10.3 开发顺序

1. **第 1-2 天：基础设施**
   - `agent_memory` 表（新 schema）
   - `feishu_essays` 表 + 适配器改造
   - agent_memory.py 读写

2. **第 3-4 天：工具封装**
   - 读系统已有数据（大盘、主线、选股含 MA10、大 V、小作文）
   - `ths_index`/`ths_member`/`ths_daily` 按需工具
   - 概念模糊匹配函数

3. **第 5-6 天：核心 Agent**
   - 叙事提取（B）
   - 观点提取与验证（A）
   - 分歧检测（C）
   - 昨日验证
   - 综合生成结论

4. **第 7 天：集成测试**
   - 跑一个历史日期（如 2026-07-17）
   - 检查叙事提取、观点验证、分歧检测是否合理
   - 调 Prompt

### 10.4 评估标准（跑 1-2 周后回答）

1. 每天看 Agent 输出，是否比单独看各 Tab 更有效率？
2. 提取的叙事是否准确反映了当天大 V/小作文在讨论什么？
3. 观点验证是否靠谱？支持的有没有支持，不支持的是否给出了依据？
4. 检测到的分歧是否有价值？是不是你自己会忽略的点？
5. 昨日验证是否准确？
6. 结论部分废话多不多？有没有明显幻觉？

### 10.5 Slice 2 可能方向（跑完 Slice 1 后再决定）

- 前端「盘后分析」Tab 展示
- 接入 `moneyflow`：验证突破股资金质量
- 接入 `top_list`：发现短线资金攻击方向
- AI 对话中注入 Agent 分析作为上下文
- 叙事热度趋势图（新出现/发酵/退潮）

---

## 十一、关键参数已确认

| 问题 | 确认答案 |
|------|---------|
| 6 位大 V 是否都纳入 | 是。6 位全部纳入叙事提取，metalslime + 花匠秀为重点验证对象 |
| 小作文全量保存 | 是。新增 `feishu_essays` 表，从今天开始保存全量原文 |
| Slice 1 是否做前端展示 | 是。新增「盘后分析」Tab，先展示 `raw_analysis` 文本 |
| 记忆长度 | 30 个自然日 |
| 是否加入 pipeline | 是，但默认关闭。通过 `ENABLE_DAILY_BRIEFING` 控制，手动确认后再开启 |
| 每日成本 | 约 0.01-0.05 元，可接受 |

---
