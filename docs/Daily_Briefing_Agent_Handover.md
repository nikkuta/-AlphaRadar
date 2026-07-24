# Daily Briefing Agent 交接文档

> 版本: V1.0 | 日期: 2026-07-20 | 上一个 commit: 18f8693
> 当前 commit: 6c908ae
> 状态: 代码已完成，未部署

---

## 一、这次改了什么（对比 18f8693）

本次新增了一个 **Daily Briefing Agent（盘后分析 Agent）**，把 AlphaRadar 的碎片化数据（大盘、主线、选股、大 V、小作文）统一成一份连续的每日分析。

### 新增文件

| 文件 | 作用 |
|------|------|
| `src/ai/agent_memory.py` | `agent_memory` 表读写 + 30 天自动清理 |
| `src/ai/agent_tools.py` | 读取系统数据 + `ths_index`/`ths_member`/`ths_daily` 概念工具 |
| `src/ai/agent_prompts.py` | 叙事提取、观点验证、分歧检测、综合生成 Prompt |
| `src/ai/daily_briefing_agent.py` | 主入口：整合以上模块生成分析 |
| `docs/Daily_Briefing_Agent_Plan.md` | 完整方案文档 V1.3 |
| `docs/Daily_Briefing_Agent_Risk_Assessment.md` | 实施前风险评估报告 |

### 修改文件

| 文件 | 改动 |
|------|------|
| `src/core/db.py` | 新增 `feishu_essays` 表和 `agent_memory` 表 + CRUD；`DB_PATH` 支持 `LOCAL_DB_PATH` 环境变量 |
| `src/crawlers/feishu_adapter.py` | 抓取飞书小作文后，同时写入 SQLite `feishu_essays` 表 |
| `scripts/pipeline.py` | 新增 Step 5c：Daily Briefing Agent 调用；`ENABLE_DAILY_BRIEFING` 默认关闭 |
| `scripts/sync_to_supabase.py` | 新增 `agent_memory` 表同步到 Supabase |
| `config/supabase_schema.sql` | 新增 `agent_memory` 表建表语句 |
| `frontend/index.html` | 新增「盘后分析」Tab，展示 Agent 生成的 `raw_analysis` 文本 |

---

## 二、核心设计逻辑

### 2.1 Agent 做什么

每天 17:00 pipeline 跑完后，Agent 做这几件事：

1. 读取昨日 `agent_memory`（连续性）
2. 读取今日系统数据：
   - 大盘：`market_macro_daily` + `market_breadth`
   - 主线：`top_100_history` + `ai_radar_reports`
   - 选股：`signals`（突破 + MA10 黄金坑，按 `strategy` 区分）
   - 大 V：`xueqiu_summaries`（6 位全部纳入）
   - 小作文：`feishu_essays`（全量，从今天开始保存）
3. 提取当天市场叙事
4. 提取并验证大 V 观点（metalslime + 花匠秀重点验证）
5. 按需调用 Tushare `ths_*` 接口查概念指数数据
6. 检测叙事与数据之间的分歧
7. 验证昨日内容
8. 生成结论并保存到 `agent_memory`

### 2.2 不做什么（Slice 1 明确排除）

- 不做龙虎榜、融资融券、券商金股、资金流向
- 不做分钟级数据
- 不做实时提醒
- 不做复杂前端交互

### 2.3 关键配置

| 配置项 | 位置 | 默认值 | 说明 |
|--------|------|--------|------|
| `ENABLE_DAILY_BRIEFING` | `scripts/pipeline.py` | `false` | Agent 开关，灰度期关闭 |
| 核心大 V | `src/ai/daily_briefing_agent.py` | `["metalslime", "花匠秀"]` | 重点验证对象 |
| 记忆保留天数 | `src/ai/agent_memory.py` | `30` | 自然日 |

---

## 三、回家后要做的操作

### 3.1 环境准备

```bash
cd C:\project\-AlphaRadar  # 或你家里的实际路径
git pull origin master
```

### 3.2 本地 SQLite 初始化新表

```bash
python -c "from core.db import init_db; init_db()"
```

这会创建：
- `feishu_essays` 表
- `agent_memory` 表

### 3.3 Supabase 创建 agent_memory 表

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

### 3.4 检查 .env 配置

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

### 3.5 手动测试 Agent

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

### 3.6 跑完整 pipeline

```bash
python scripts/pipeline.py
```

如果 `ENABLE_DAILY_BRIEFING=false`，pipeline 会跳过 Agent（Step 5c 显示 Skipped）。

### 3.7 部署前端

前端已改好，但需要部署才能看到「盘后分析」Tab：

```powershell
.\deploy-frontend.ps1
```

### 3.8 观察 1-2 周

每天看「盘后分析」Tab，评估：
- 叙事提取是否准确
- 观点验证是否合理
- 分歧检测是否有价值
- 是否比单独看各 Tab 更有效率

---

## 四、常见问题排查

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

## 五、后续可扩展方向（Slice 2+）

如果 Slice 1 跑下来有价值，可以继续做：

1. **接入资金流向**：`moneyflow` 验证突破股资金质量
2. **接入龙虎榜**：`top_list` 发现短线资金攻击方向
3. **叙事热度趋势图**：新出现/发酵/退潮的时间线
4. **AI 对话注入**：把 Agent 分析作为上下文，让用户问「今天为什么认为半导体有分歧」
5. **记忆压缩与长期追踪**：把 30 天前的叙事做成长期趋势库

---

## 六、关键文件速查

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

## 七、一句话总结

**这次加了盘后分析 Agent，把系统数据和大 V/小作文串起来，生成每日连续性分析。回家要先建表、配 Key、手动测试，再开启 pipeline 自动运行。**
