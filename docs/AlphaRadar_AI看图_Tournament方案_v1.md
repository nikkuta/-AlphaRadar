# AlphaRadar AI 看图 Tournament 方案 v1

> 目标：将 AI 看图从"盲区补漏员"升级为"候选股相对比较与排序引擎"，在不引用三维打分、不修改其他模块的前提下，独立对扫描出的候选信号做分层评估。

---

## 1. 背景与约束

### 1.1 当前问题
- 三维打分（技术面 0.5 / 宏观面 0.3 / 情绪面 0.2）经回测验证与个股后续走势相关性极低。
- 计划后期默认跳过甚至删除三维打分模块。
- AI 看图当前只做"盲区补漏"，输出 observation / blind_spot_notes / entry_analysis，不参与选股排序。

### 1.2 项目约束
- AI 看图与三维打分完全解耦，可独立修改 `scripts/visual_scorer.py`。
- 不改动扫描条件 `MomentumCoarseFilter`。
- 不改动 `scoring_engine.py`、不引用 `total_score`。
- 前端/tracker 可后续按需消费 `visual_tier` / `visual_rank`。

### 1.3 核心假设
- 单图绝对打分不可靠（V3.10 已验证大量同分）。
- 多图相对比较比单图评分更稳定。
- AI 看图应作为**独立的图形质量评估层**，输出 A / B+ / B / C 四级分层。

---

## 2. 方案选型：方案 B（1 晋级 + 1 待定 + 2 淘汰）

### 2.1 不选方案 A（4-2 晋级赛）的原因
- 4-2 只能输出"晋级/淘汰"两层，无法区分核心买点与观察标的。
- 死亡之组中第 3 名直接淘汰，误杀率高。
- 每天晋级数量 = 信号数 × 50%，不可控。

### 2.2 方案 B 的优势
- 输出 A / B / B+ / C 四层，更符合交易决策习惯。
- 引入复活机制，降低死亡之组误杀。
- 每天 A 级数量 ≈ 组数，B+ 数量可控。

---

## 3. 分组规则：零形态先验

### 3.1 原则
分组种子分**不得使用**任何与形态质量、突破强度、打分相关的指标，避免给 AI 潜意识暗示。

**禁用指标**：
- pct_chg、vol_ratio、compression_ratio、closing_range_pct
- is_higher_lows、is_limit_up、RS 评级、技术分、情绪分、宏观分

### 3.2 推荐分组策略
**按行业分桶 + 孤立行业合并 + 日期种子随机 + 4 只一组**

理由：
- 行业是自然分类属性，与个股形态好坏无直接关联。
- 同行业 K 线形态可比性更强，AI 比较时不会被行业差异干扰。
- 桶内随机避免引入人为排序；日期种子保证同一天结果可复现。

```python
from collections import defaultdict
import random

# 1. 按日期固定种子，确保同一天结果可复现（便于验证/debug/回填）
random.seed(int(END_DATE))  # e.g. 20260703

# 2. 按行业分桶
buckets = defaultdict(list)
for stock in candidate_signals:
    industry = stock.get('industry') or '未知'
    buckets[industry].append(stock)

# 3. 孤立行业合并：桶内只有 1 只的行业合并到 "混合" 桶
mixed = []
final_buckets = defaultdict(list)
for industry, stocks in buckets.items():
    if len(stocks) == 1:
        mixed.extend(stocks)
    else:
        final_buckets[industry] = stocks
if mixed:
    final_buckets['混合'] = mixed

# 4. 桶内随机
for stocks in final_buckets.values():
    random.shuffle(stocks)

# 5. 4 只一组，余数处理见第 4 节
groups = []
for stocks in final_buckets.values():
    for i in range(0, len(stocks), 4):
        group = stocks[i:i+4]
        if len(group) >= 2:
            groups.append(group)

# 6. 处理最终仍不足 2 只的落单股票
#    选择 1：直接标记为 B 级（更公平，避免跨行业硬比）
#    选择 2：并入人数最少的组（不浪费样本，但可能跨行业比较）
#    本方案默认选择 1，这些股票进入待定池
```

**0 A 级兜底：**
- 如果经过上述分组后，最终 A 级数量 = 0 且总信号 ≥ 4，说明行业分布过于散落。
- 兜底：全部信号重新混合洗牌，进行一轮 4 只一组的自由赛，确保至少产生 A 级。

### 3.3 行业字段来源与实现细节

**数据来源（当前默认）：**
- `signals.industry` 字段来自 Tushare Pro 的 `pro.stock_basic()` API。
- `data_fetcher.get_stock_basic()` 已将该字段缓存到本地 `cache/stocks.csv`，默认不会重复调用 Tushare。

**升级选项（推荐）：**
- 项目已维护东方财富三级行业分类表 `stock_industries`（字段 `industry_l1/l2/l3`，source='eastmoney'）。
- Tournament 可优先使用 `industry_l2`（二级行业，粒度适中），fallback 顺序：
  1. `stock_industries.industry_l2`
  2. `signals.industry`（Tushare 申万一级）
  3. `"未知"`

**对 tournament 的实现路径：**
- `visual_scorer.py` 不需要再调用 Tushare。
- 优先 JOIN `stock_industries` 取 `industry_l2`；若该表为空或缺失，退而读取 `signals.industry`。
- 若行业字段为空，归入 `"未知"` 桶。

**兜底策略：**
- 如果所有行业字段缺失或全为空，自动降级为**完全随机分组**。

### 3.4 备选分组策略
如果按行业分组后发现某些行业信号过少、组间不平衡，可退化为：
- **完全随机分组**（最简单，无先验；由 §3.2 的 0 A 级兜底自动触发）
- **按市值分桶 + 桶内随机**（市值大小与形态好坏基本无关）

### 3.5 种子与复现性
- 随机种子使用交易日日期 `int(END_DATE)`，保证：
  - 同一天多次运行分组完全一致
  - 回填历史日期时结果可复现
  - §8.1 的稳定性验证可以排除"分组不稳定"的干扰

---

## 4. 赛制规则

### 4.1 小组赛（第一轮）
每组 4 只股票同屏比较，AI 输出 1/2/3/4 排名及理由：
- **第 1 名 → A 级（直接晋级）**
- **第 2 名 → B 级（待定）**
- **第 3、4 名 → C 级（淘汰）**

### 4.2 余数组处理
| 组内数量 | 处理方式 |
|---------|---------|
| 4 只 | 1 A + 1 B + 2 C |
| 3 只 | 1 A + 1 B + 1 C |
| 2 只 | 1 A + 1 B（不淘汰） |
| 1 只 | 不直接晋级，标记为 B 级，进入待定池 |

### 4.3 待定复活赛（第二轮）
所有 B 级股票进入待定池，**跨行业混合随机**后再次 4 只一组比较：
- 每组取前 N 名，标记为 **B+ 级（复活晋级）**
- 其余仍为 B 级（观察但未复活）

复活赛规则：
- 统一晋升比例：**每 4 只 B 级取 1 只晋级 B+（向上取整）**。
- 复活赛**没有 A/C 级**，只有 B 级进 B+ 级。

| B 级数量 | 分组 | B+ 总数 | 说明 |
|---------|------|--------|------|
| 8 | 4 + 4 | 2 | 每组取第 1 名 |
| 7 | 4 + 3 | 2 | 每组取第 1 名 |
| 6 | 4 + 2 | 2 | 每组取第 1 名 |
| 5 | 4 + 1 | 1 | 4 只组取第 1 名；1 只组不晋级 |
| 4 | 1 组 | 1 | 取第 1 名 |
| 3 | 1 组 | 1 | 取第 1 名 |
| 2 | 1 组 | 1 | 取第 1 名 |
| 1 | — | 0 | 无参照物，保留为 B 级 |

**复活赛余数组规则：**

| 组内数量 | 处理方式 |
|---------|---------|
| 4 只 | 取第 1 名 → B+ |
| 3 只 | 取第 1 名 → B+ |
| 2 只 | 取第 1 名 → B+ |
| 1 只 | 不晋级，保留 B 级 |

**为什么不用固定 50%：**
- 固定 50% 会导致 B 级池越大竞争越激烈、晋升率反而越低的悖论。
- "每 4 只取 1 只"保证晋升率稳定，避免 4 只竞争比 3 只更残酷的不合理现象。

### 4.4 最终输出层级
| 层级 | 含义 | 交易定位 |
|------|------|---------|
| A | 小组赛第 1 名 | 核心观察，优先跟踪 |
| B+ | 复活赛晋级 | 备选观察 |
| B | 小组赛第 2 名但未复活 / 信号过少时保留 | 边缘观察 |
| C | 淘汰 | 不看 |
| error | API/JSON 解析失败 | 需人工关注，前端可红色高亮 |
| unrated | 历史数据，未运行 tournament | 默认状态 |

---

## 5. Prompt 设计

> **重要约定：** 本方案不修改现有图片生成代码（`scripts/visual_scorer.py` 中的 `render_chart()` 等）。当前生成的图片已包含充足信息，Prompt 内容由用户后续自行填写。下方仅保留对 Prompt 输出格式的约束要求。

### 5.1 Prompt 输出格式约束（小组赛）

无论 Prompt 正文如何设计，AI 返回结果必须能被解析为以下结构：

```json
{
  "ranking": [
    {"rank": 1, "ts_code": "代码1", "name": "名称1"},
    {"rank": 2, "ts_code": "代码2", "name": "名称2"},
    {"rank": 3, "ts_code": "代码3", "name": "名称3"},
    {"rank": 4, "ts_code": "代码4", "name": "名称4"}
  ],
  "winner_reason": "第1名核心优势",
  "runner_up_reason": "第2名核心优势",
  "eliminated_reasons": [
    {"rank": 3, "reason": "第3名淘汰原因"},
    {"rank": 4, "reason": "第4名淘汰原因"}
  ]
}
```

**必须满足：**
1. 名次严格为 1/2/3/4，不允许并列。
2. 必须包含 `ts_code` 和 `name`，用于程序匹配股票。
3. 允许 Prompt 正文由用户自行迭代优化。

**关于图表中的代码/名称：**
- 当前 `render_chart()` 的 title 已包含 `ts_code` 和 `name`，VLM 读图时会看到。
- Prompt 中不要写"不要考虑股票代码/名称"这种不可执行的约束。
- 建议改为正向表述：*"即使图中包含股票代码和名称，请仅以 K 线形态、成交量、均线排列作为排名依据，不要受代码/名称/价格高低影响。"*

### 5.2 Prompt 输出格式约束（复活赛）

```json
{
  "ranking": [
    {"rank": 1, "ts_code": "代码1", "name": "名称1"},
    {"rank": 2, "ts_code": "代码2", "name": "名称2"},
    ...
  ],
  "promoted": ["代码1", "代码2"],
  "reason": "复活晋级原因"
}
```

**必须满足：**
1. `promoted` 数组明确列出晋级股票代码，数量 ≤ 2。
2. 不允许并列。

---

## 6. 输出数据结构

### 6.1 数据库字段
复用 `signals.visual_score` 字段存储 JSON，新增字段可选：

```sql
-- 方案一：完全复用 visual_score
-- visual_score TEXT 存储完整 tournament 结果

-- 方案二：新增独立字段（推荐，更利于查询和前端展示）
ALTER TABLE signals ADD COLUMN visual_tier TEXT DEFAULT 'unrated';  -- A / B+ / B / C / error / unrated
ALTER TABLE signals ADD COLUMN visual_rank INTEGER DEFAULT 0;       -- 最终全局排名
ALTER TABLE signals ADD COLUMN visual_group_history TEXT DEFAULT '[]'; -- JSON 分组/复活赛记录

-- 历史数据回填：旧记录标记为未评级
UPDATE signals SET visual_tier = 'unrated' WHERE visual_tier IS NULL OR visual_tier = '';
```

**字段语义：**
- `A` / `B+` / `B` / `C`：Tournament 正常输出
- `error`：整组 API/解析失败，需人工关注
- `unrated`：未运行 tournament 的历史数据

**Supabase 同步：**
- `sync_to_supabase.py` 对 signals 表采用 `DELETE + INSERT` 覆盖式同步。
- 新增 `visual_tier` / `visual_rank` 字段后，无需修改 `sync_to_supabase.py`，会自动同步。

### 6.2 visual_score JSON 结构

```json
{
  "method": "tournament",
  "tier": "A",
  "rank": 3,
  "rounds": [
    {
      "round": 1,
      "group_id": "industry_电子_2",
      "members": ["002371.SZ", "603986.SH", "300782.SZ", "688012.SH"],
      "ranking": ["002371.SZ", "603986.SH", "300782.SZ", "688012.SH"],
      "winner_reason": "...",
      "runner_up_reason": "...",
      "eliminated_reasons": [...]
    },
    {
      "round": 2,
      "group_id": "resurrection_1",
      "members": [...],
      "ranking": [...],
      "promoted": [...]
    }
  ],
  "observation": "...",
  "blind_spot_notes": "...",
  "entry_analysis": "..."
}
```

> 注：observation / blind_spot_notes / entry_analysis 保留为兼容性字段，可后续决定是否继续填充。

---

## 7. 实现与验证步骤

> 推进原则：**先独立测试，再集成管线，最后改数据库/前端。**

### 7.1 第一阶段：独立 Dry-run 测试（不改项目代码）
1. 编写独立测试脚本 `scripts/test_visual_tournament.py`：
   - 生成模拟候选 signals（16~20 只，带行业字段）
   - 按行业分桶 + 孤立行业合并 + 日期种子随机分组
   - 落单股票（合并后仍不足 2 只的行业）直接标记为 **B 级**
   - 模拟 AI 排名（随机或固定规则），跑小组赛 + 复活赛
   - 输出 A / B+ / B / C 分级结果到控制台和临时 JSON
2. 目的：验证 tournament 流程、分组逻辑、晋级/复活规则是否正确。
3. **本阶段不调用真实 VLM，不改 `visual_scorer.py`，不写数据库。**
4. 运行示例：
   ```bash
   python scripts/test_visual_tournament.py 20260703
   ```
   输出保存到 `cache/test_tournament_20260703.json`。

### 7.2 第二阶段：真实 API 测试（仍不改管线/数据库）
1. 用户填写 Prompt 并配置 API key。
2. 运行 `scripts/test_visual_tournament.py --live`，对真实 signals（或模拟 signals + 真实图表）调用 Qwen-VL / Kimi-VL。
3. 输出结果到本地 JSON，人工检查：
   - AI 排名是否符合肉眼判断
   - 同一组多次运行是否稳定
   - JSON 解析是否可靠
4. **本阶段仍不改 pipeline、不写数据库、不改前端。**

### 7.3 第三阶段：集成到 `visual_scorer.py`
1. 在 `scripts/visual_scorer.py` 中新增 tournament 逻辑。
2. 图片尺寸：
   - **直接复用现有 `render_chart()`**，生成 1200×800 的图。
   - tournament 模式一次请求发送 4 张独立图片（每张 1 只股票）。
   - **实测结果**：使用现有 `render_chart()` 真实生成 4 张 1200×800 的三区 K 线图（主图 + 成交量 + RS），转 base64 合计约 **768.9 KB**，含 prompt 的完整 JSON 请求体约 **769.5 KB**。远低于常见 VLM API 的 10MB~20MB 限制，**无需缩小图片或新增专用渲染函数**。
3. JSON 解析失败处理：
   - 1st try：正常请求。
   - 2nd try：`temperature=0.1` 重新请求，打破输出格式卡死。
   - 3rd try：regex 兜底提取 `ts_code` + `rank`。
   - 仍失败：整组标记 `tier='error'`，记录 `tournament_error_count`。
4. 幂等性保护：
   - 默认：当天已有 `visual_tier IS NOT NULL AND visual_tier != 'unrated'` 的信号则跳过。
   - `--force` 覆盖：强制重新运行 tournament。
5. 保持原有盲区补漏模式可通过 `--legacy-visual` 切换（可选）。
6. 单独跑 1~2 天数据验证输出稳定性。

### 7.4 第四阶段：pipeline 集成
1. `pipeline.py` 中 `visual_scorer.py` 默认启用 tournament 模式。
2. 新增 `--skip-visual-tournament` 开关，可降级为原模式。
3. Pipeline 日志需要区分模式，示例：
   ```
   [PIPELINE] Step 5b: AI 看图 Tournament v1 | 16 只信号 → 4 组小组赛 + 1 组复活赛
   ```

### 7.5 第五阶段：数据库与前端
1. 新增 `visual_tier` / `visual_rank` 字段。
2. 前端按 `visual_tier` 排序/过滤展示。
3. `tracker_engine.py` 追踪 A / B+ 级股票。
4. 删除或禁用 `scoring_engine.py`（待三维打分删除时执行）。

---

## 8. 验证计划

### 8.1 稳定性验证
- 同一组 4 只股票，连续调用 3 次 AI，观察排名一致率。
- 目标：Top 1 一致率 ≥ 70%，Top 2 一致率 ≥ 80%。

### 8.2 人类盲测
- 随机抽取 20 组 4 只股票。
- 用户肉眼排序，与 AI 排名对比。
- 目标：一致率 ≥ 70%。

### 8.3 走势回测
- 连续跟踪 5~10 个交易日。
- 对比：
  - A 级股票平均收益率
  - B+ 级股票平均收益率
  - 原三维打分 top 股票平均收益率
- 目标：A 级稳定跑赢原三维打分 top。

---

## 9. 风险与应对

| 风险 | 应对 |
|------|------|
| AI 同组 4 只都差时仍要晋级 | 规则已明确"必须选相对最好"，并输出原因 |
| AI 输出格式不稳定 | 增加 JSON 校验 + 失败重试 + 正则兜底解析；整组失败标记 `error` |
| JSON 解析失败导致整组沉没 | 分级重试 + regex 兜底；仍失败整组标记 `tier='error'` |
| API 成本 | 16 只信号约 5 次调用/天，比单图评分 16 次低 |
| 行业分组后某些行业组过大 | 行业内随机细分，保持每组 4 只 |
| 行业过于散落导致 0 A 级 | 孤立行业合并到"混合"桶；仍无 A 级则全局自由赛兜底 |
| 复活赛晋升率悖论 | 统一"每 4 只 B 级取 1 只（向上取整）"，避免 B 级越多晋升率越低 |
| 随机分组不可复现 | 使用 `random.seed(int(END_DATE))`，同一天结果一致 |
| 单请求图片体积过大 | 实测 4 张 1200×800 图 base64 合计约 769 KB，远低于 API 限制；无需处理 |
| 信号太少时 tournament 无意义 | < 4 只时跳过小组赛，全部标记为 B 级；tracker 自行决定是否追踪 |
| 历史数据缺 `visual_tier` | 新增字段默认 `'unrated'`，并回填旧记录 |

---

## 10. 待决策事项

1. 是否保留原有 observation / blind_spot_notes / entry_analysis 输出？（当前保留为兼容字段）
2. 是否需要新增 `visual_tier` / `visual_rank` 独立字段？（推荐新增）
3. Tournament 默认启用还是保持 `--run-visual-tournament` 可选开关？
4. `tier='error'` 的股票在前端如何展示？（建议红色高亮或单独列表）
5. 当总信号 < 4 只时，全部标记为 B 级。Tournament 不替 tracker 做决策，tracker 自行判断是否追踪这些 B 级股票。
