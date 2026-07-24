# Daily Briefing Agent 交接文档

> 版本: V1.1 | 日期: 2026-07-20  
> 上一个 commit: 18f8693 | 当前 commit: d5eeb02  
> 状态: 代码已完成，未部署

---

## 一、为什么要做这个功能

AlphaRadar 每天收盘后会产出很多独立数据：大盘闸门、主线 TOP100、选股信号、雪球大 V 摘要、飞书小作文。但这些都是**分散在各个 Tab 里的碎片**。

原来的系统存在三个明显痛点：

1. **数据割裂**：大盘、主线、选股、大 V、小作文各自分析，彼此之间没有联系起来。用户每天要在多个 Tab 之间切换，自己把信息串起来。
2. **没有记忆**：今天的分析和昨天无关，昨天关注的方向今天是否验证、昨天提出的假设今天是否成立，系统不会主动回顾。
3. **没有连续性**：每天都像重新开始，无法形成对市场叙事演变的追踪。

Daily Briefing Agent（盘后分析 Agent）的目的就是：**把 AlphaRadar 当成一个会记忆、会连续思考的市场元分析师，把系统内部数据与外部观点（大 V + 小作文）串成一份每日盘后简报。**

---

## 二、解决什么问题

这个 Agent 解决的不是"选股准确率"问题，而是**信息整合与判断效率**问题：

- **减少信息过载**：不用再分别看大盘、主线、选股、大 V、小作文，打开一个 Tab 就能看到当日综合判断。
- **引入外部视角验证**：用自己的系统数据去验证大 V 的观点，避免被单一叙事带偏。
- **发现叙事与数据的分歧**：找出"故事很热闹但数据不支持"或"数据很强但没人讨论"的方向，这些往往是后续最值得观察的地方。
- **建立连续性**：通过记忆 yesterday 的分析，今天可以回答"昨天我们认为什么，今天是否被验证"。

---

## 三、设计思路与定位

### 3.1 不是蒸馏某个人，而是做"元分析师"

早期讨论过"蒸馏 metalslime"，但结论是从零散帖子中蒸馏出稳定的市场判断能力不可靠，也解决不了 AlphaRadar 自身数据割裂的问题。

所以这个 Agent 的定位不是复制某个大 V，而是：

> **站在 AlphaRadar 已有系统数据之上，把外部观点当作"待验证的假设"，用系统数据去验证、对比、发现分歧，最终生成一份综合性的盘后判断。**

### 3.2 ABC 统一分析框架

Agent 把分析过程拆成三个互相补充的模块：

- **A. 观点验证（Verify）**：从 6 位大 V 的摘要中提取具体观点，用 AlphaRadar 的系统数据判断这些观点是被支持、被反驳还是无法验证。
- **B. 叙事追踪（Narrative）**：从 6 位大 V + 全量小作文中提取当天市场的主流叙事，判断哪些是新出现、哪些在发酵、哪些在退潮。
- **C. 分歧检测（Divergence）**：对比叙事侧和数据侧，找出"叙事强但数据弱"、"数据强但叙事弱"、"大 V 观点与系统数据冲突"的地方。

关系：先提取叙事，再验证观点，最后发现分歧。分歧和验证结果再进入综合判断。

### 3.3 按需调用外部数据，而不是预加载全部

Agent 不预先抓取所有概念指数、所有龙虎榜、所有资金流向。它只在以下场景按需调用 Tushare 的 `ths_*` 接口：

- 大 V 或小作文提到某个具体概念
- 系统数据不足以下结论
- 调用失败时自动降级，不影响核心分析

这个设计是为了避免系统变重、避免预加载导致积分浪费，同时保持 Agent 的可扩展性。

### 3.4 记忆与连续性

Agent 每天运行时会读取昨日记忆，验证昨天的关注项和结论，然后生成今日分析。完整记忆保留 **30 个自然日**，超过自动清理。30 天足以覆盖近期交易日序列，同时避免 LLM 上下文过长。

---

## 四、输入与输出

### 4.1 输入数据

| 数据 | 来源 | 说明 |
|------|------|------|
| 大盘状态 | `market_macro_daily` + `market_breadth` | 闸门 OPEN/CLOSED、市场宽度、成交额 |
| 主线/TOP100 | `top_100_history` + `ai_radar_reports` | 成交额 TOP100 + AI 聚类主题 |
| 选股信号 | `signals` 表 | 突破信号 + MA10 黄金坑信号（按 `strategy` 字段区分） |
| 大 V 摘要 | `xueqiu_summaries` | 6 位大 V 当日摘要 |
| 全量小作文 | `feishu_essays`（新增） | 所有私域小作文原文，从今天开始保存 |
| 概念指数 | Tushare `ths_index` / `ths_member` / `ths_daily` | 按需调用 |

### 4.2 输出内容

保存在 `agent_memory` 表中，主要字段：

- `narratives`：今日市场叙事
- `big_v_views`：大 V 观点及验证结果
- `divergences`：关键分歧
- `overall_judgment` / `confidence`：综合判断与置信度
- `watch_tomorrow`：明日观察
- `conclusion`：人类可读结论
- `verified_yesterday`：昨日验证结果
- `raw_analysis`：完整分析文本

前端通过 Supabase 读取 `raw_analysis` 展示在「盘后分析」Tab。

---

## 五、这次改了什么（对比 18f8693）

### 新增文件

| 文件 | 作用 |
|------|------|
| `src/ai/agent_memory.py` | `agent_memory` 表读写 + 30 天自动清理 |
| `src/ai/agent_tools.py` | 读取系统数据 + `ths_index`/`ths_member`/`ths_daily` 概念工具 |
| `src/ai/agent_prompts.py` | 叙事提取、观点验证、分歧检测、综合生成 Prompt |
| `src/ai/daily_briefing_agent.py` | 主入口：整合以上模块生成分析 |
| `docs/Daily_Briefing_Agent_Plan.md` | 完整方案文档 V1.3 |
| `docs/Daily_Briefing_Agent_Risk_Assessment.md` | 实施前风险评估报告 |
| 本文件 | 交接文档 |

### 修改文件

| 文件 | 改动 |
|------|------|
| `src/core/db.py` | 新增 `feishu_essays` 表和 `agent_memory` 表 + CRUD；`DB_PATH` 支持 `LOCAL_DB_PATH` 环境变量 |
| `src/crawlers/feishu_adapter.py` | 抓取飞书小作文后，同时写入 SQLite `feishu_essays` 表 |
| `scripts/pipeline.py` | 新增 Step 5c：Daily Briefing Agent 调用；`ENABLE_DAILY_BRIEFING` 默认关闭 |
| `scripts/sync_to_supabase.py` | 新增 `agent_memory` 表同步到 Supabase |
| `config/supabase_schema.sql` | 新增 `agent_memory` 表建表语句 + RLS 策略 |
| `frontend/index.html` | 新增「盘后分析」Tab，展示 Agent 生成的 `raw_analysis` 文本 |

### 关键配置

| 配置项 | 位置 | 默认值 | 说明 |
|--------|------|--------|------|
| `ENABLE_DAILY_BRIEFING` | `scripts/pipeline.py` | `false` | Agent 开关，灰度期关闭 |
| 核心大 V | `src/ai/daily_briefing_agent.py` | `["metalslime", "花匠秀"]` | 重点验证对象 |
| 记忆保留天数 | `src/ai/agent_memory.py` | `30` | 自然日 |

---

## 六、回家后要做的操作

### 6.1 拉取最新代码

```bash
cd C:\project\-AlphaRadar   # 或你家里的实际路径
git pull origin master
```

### 6.2 本地 SQLite 初始化新表

```bash
python -c "from core.db import init_db; init_db()"
```

这会创建：
- `feishu_essays` 表
- `agent_memory` 表

### 6.3 Supabase 创建 agent_memory 表

在 Supabase SQL Editor 执行 `config/supabase_schema.sql` 文件末尾的这段：

```sql
CREATE TABLE IF NOT EXISTS agent_memory (
    date                TEXT PRIMARY KEY,
    generated_at        TEXT,
    narratives          TEXT,
    big_v_views         TEXT,
    divergences         TEXT,
    overall_judgment    TEXT,
    confidence          REAL,
    consensus_opportunities TEXT,
    divergence_risks    TEXT,
    watch_tomorrow      TEXT,
    conclusion          TEXT,
    verified_yesterday  TEXT,
    raw_analysis        TEXT
);
ALTER TABLE agent_memory ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read agent_memory" ON agent_memory;
CREATE POLICY "Public read agent_memory" ON agent_memory
    FOR SELECT USING (true);
```

### 6.4 检查 .env 配置

确认 `config/.env` 中：

1. **DeepSeek API Key 是真实的**，不是 `sk-xxxxxxx`：
   ```env
   DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   ```

2. **可选**：启用 Agent（测试期先不加，确认没问题后再加）：
   ```env
   ENABLE_DAILY_BRIEFING=true
   ```

3. **飞书通知**（Agent 失败时会用到）：
   ```env
   FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/xxxxx
   ```

### 6.5 手动测试 Agent

在启用 pipeline 自动调用之前，先手动跑一次：

```bash
python src/ai/daily_briefing_agent.py 20260720
```

观察输出：
- 叙事提取是否合理
- 观点验证是否靠谱
- 分歧检测是否有价值
- 结论是否有助于决策

如果输出质量差，先调 `src/ai/agent_prompts.py` 里的 Prompt。

### 6.6 跑完整 pipeline

```bash
python scripts/pipeline.py
```

如果 `ENABLE_DAILY_BRIEFING=false`，pipeline 会跳过 Agent（Step 5c 显示 Skipped）。

### 6.7 部署前端

前端已改好，但需要部署才能看到「盘后分析」Tab：

```powershell
.\deploy-frontend.ps1
```

### 6.8 观察 1-2 周

每天看「盘后分析」Tab，评估：
- 叙事提取是否准确
- 观点验证是否合理
- 分歧检测是否有价值
- 是否比单独看各 Tab 更有效率

---

## 七、常见问题排查

### Q1: `agent_memory` 表不存在

**现象**：Agent 报错 `no such table: agent_memory`

**解决**：本地跑 `python -c "from core.db import init_db; init_db()"`

### Q2: DeepSeek API 调用失败

**现象**：Agent 打印 `未配置 DEEPSEEK_API_KEY` 或调用超时

**解决**：检查 `.env` 中 `DEEPSEEK_API_KEY` 是否是真实 Key

### Q3: 概念查询失败

**现象**：`lookup_concept` 返回 None

**解决**：检查 Tushare Token 是否有效、积分是否足够（需 6000 分）。概念查询失败不影响核心分析，会自动降级。

### Q4: 小作文为空

**现象**：`get_all_essays` 返回空列表

**原因**：`feishu_essays` 表是新增表，从今天开始才保存。今天之前没有数据是正常的。

**解决**：从今天开始 pipeline 会自动保存。如需历史数据，需从 JSON 缓存导入（当前方案不做）。

### Q5: 前端「盘后分析」Tab 空白

**排查顺序**：
1. Supabase 是否已创建 `agent_memory` 表
2. `sync_to_supabase.py` 是否已运行并包含 `agent_memory`
3. 前端 `index.html` 是否已部署到 Vercel
4. `agent_memory` 表中是否有 `raw_analysis` 内容

### Q6: Agent 失败影响 pipeline 吗

**不会**。pipeline 中 Agent 失败只会：
- 打印错误
- 发送飞书通知（若配置了 webhook）
- 不阻塞主流程

---

## 八、后续可扩展方向（Slice 2+）

如果 Slice 1 跑下来有价值，可以继续做：

1. **接入资金流向**：`moneyflow` 验证突破股资金质量
2. **接入龙虎榜**：`top_list` 发现短线资金攻击方向
3. **叙事热度趋势图**：新出现/发酵/退潮的时间线
4. **AI 对话注入**：把 Agent 分析作为上下文，让用户问「今天为什么认为半导体有分歧」
5. **记忆压缩与长期追踪**：把 30 天前的叙事做成长期趋势库

---

## 九、关键文件速查

| 文件 | 关键内容 |
|------|---------|
| `src/ai/daily_briefing_agent.py` | 主入口，改流程/逻辑看这个 |
| `src/ai/agent_prompts.py` | Prompt 模板，输出质量差改这个 |
| `src/ai/agent_tools.py` | 数据读取 + 概念工具 |
| `src/ai/agent_memory.py` | 记忆读写 + 30 天清理 |
| `src/core/db.py` | 新表定义 + CRUD |
| `scripts/pipeline.py` | Agent 调用 + 开关 |
| `scripts/sync_to_supabase.py` | Supabase 同步 |
| `frontend/index.html` | 「盘后分析」Tab |

---

## 十、一句话总结

**这次加了 Daily Briefing Agent，把 AlphaRadar 自己的系统数据和大 V/小作文串起来，解决数据割裂、无记忆、无连续性的问题。回家要先建表、配 Key、手动测试，再开启 pipeline 自动运行。**
