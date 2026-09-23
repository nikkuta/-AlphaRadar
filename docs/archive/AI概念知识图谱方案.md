# AlphaRadar AI 概念知识图谱方案

> **版本**: V3.5 | **起草**: 2026-06-28 | **修订**: 2026-06-30（改为增量 overlay 架构：保留现有选股系统，知识图谱作为独立分析层）  
> **性质**: 产品设计 + 技术方案  
> **范围**: 在不改动现有 theme_radar / 个股打分 / 粗筛主链路的前提下，叠加「概念知识图谱 overlay」，为每日选股结果提供概念归属、概念强度、概念覆盖盲区等增量信息  
> **文档目的**: 供 DeepSeek / Gemini / 人工评审，确认方向后再进入实现

---

## 一、前因后果：我们为什么会走到这里

### 1.1 当前系统架构

AlphaRadar V3.12 当前的盘后复盘流程：

```
Tushare 市场数据
    ↓
scan_market.py（技术面 + 资金面初筛）
    ↓
market_radar.py（大盘趋势）
theme_radar.py（TOP100 强势股 AI 聚类）
scoring_engine.py（三维打分：技术/宏观/情绪）
tracker_engine.py（T+10 MA10 动量追踪）
    ↓
前端展示：选股列表 + 主线雷达 + 大V动态
```

系统每天盘后输出：
- 一批三维打分较高的股票（`signals` 表）
- 当日强势股聚类出的主题概念（`theme_radar`）
- 买卖点信号（`tracker_alerts`）

### 1.2 当前方案的核心痛点

#### 痛点 A：Tushare 行业分类与市场认知脱节

Tushare 的行业分类是传统行业分类，与市场炒作概念不匹配。

| 股票 | Tushare 行业 | 市场认知 |
|---|---|---|
| 中际旭创 | 通信电子 | CPO / 光模块 / AI 算力 |
| 京东方A | 光学光电子 | 面板 / OLED / 玻璃基板（当前热点） |
| 北方华创 | 专用设备 | 半导体设备 / 国产替代 |

**后果**：无法按市场真实炒作概念进行板块强度分析和关联股票挖掘。

#### 痛点 B：选股只有全局分数，缺少概念内相对强度视角

当前 `scoring_engine.py` 输出一个全局三维得分，然后按分数排序取 TOP。这个粗筛策略已经被验证有效，能筛出不少牛股。

但缺少一层信息：
- 一只得分 75 的股票，它所属的概念今天强不强？
- 一只得分 65 的股票，如果它在当前最热门的概念里排第一，是否值得关注？
- 我们能不能知道「这只股票在它的概念里处于什么位置」？

**注意**：这不是要替换现有打分，而是给它加一层「概念透镜」。

#### 痛点 C：强势股只能「点状」发现，无法快速「成面成网」

当前流程：
- 粗筛已经能发现某只股票进入 signals
- 但用户还需要自己去同花顺/东方财富查它属于什么概念
- 再手动找同概念其他股票，判断有没有漏掉更强的

**理想流程（增量信息）**：
- 系统直接告诉你：这只股票属于 CPO 概念
- CPO 概念今天强度排名第 3
- 你今日选股覆盖了 CPO 的 3 只股票，但同概念还有 2 只成交额更大的强势股你没筛出来
- 这些信息作为参考，不强制改变你的选股池

### 1.3 为什么之前做 AI 聚类

因为 Tushare 行业不能用，所以做了 `theme_radar.py`：
- 取当日得分 TOP100 的股票
- 用 DeepSeek 对这些股票做主题聚类
- 输出「今日主线：CPO、半导体设备、白酒」等

**AI 聚类解决了「从强势股发现概念」的问题**，但没有解决「从概念发现所有相关股票」的问题。

### 1.4 为什么现在要做知识图谱

在不改动现有选股主链路的前提下，新增一层「概念 overlay」：

- **保留**：从强势股 → 概念（已有 `theme_radar.py` + DeepSeek 分类）
- **新增**：从概念 → 全市场相关股票 → 概念强度排名 → 概念内强势股

最终形成一张独立的参考网：
- 股票是节点
- 概念是节点
- 股票与概念之间有关系（belongs_to）
- 股票与股票之间通过概念产生间接关系

**关键原则**：这张网先作为只读分析层，不直接改写 `signals` 选股结果。等验证有效后，再决定是否深度耦合。

---

## 二、为什么要做：目标与价值

### 2.1 核心目标（增量 overlay）

在不改动现有选股主链路的前提下，构建 AlphaRadar 的 **AI 概念知识图谱 overlay**：

1. **概念标签归一化库**：把 DeepSeek 对个股的分类结果，归一成标准概念白名单（不重新打标）
2. **概念强度计算**：每天计算每个概念的整体强度排名，覆盖全市场有标签的股票
3. **个股关联分析**：给定一只股票，找到同概念、同叙事的最强关联股
4. **选股结果覆盖度分析**：对你每天粗筛出的 20+ 只股票，分析覆盖了哪些概念、哪些强概念有遗漏、同概念还有哪些强势股

**第 4 点优先于「概念内选股优化」**：先做只读分析，等验证有效后再考虑是否把 overlay 结果反馈到选股打分。

### 2.2 用户价值

| 场景 | 当前体验 | 做完后体验 |
|---|---|---|
| 看到中际旭创入选 | 只知道它分数高 | 知道它属于 CPO 概念，CPO 今天强度第 3 |
| 想买 CPO | 不知道 CPO 有哪些成分股 | 看到 CPO 概念全部成分股及强度排名 |
| 中际旭创排第 2 | 不知道第 1 是谁 | 发现概念内更强的股票，即使它没进全局 signals |
| 判断板块轮动 | 靠感觉 | 看概念强度榜的每日变化 |

### 2.3 技术价值

- 为现有粗筛结果增加「概念透镜」，不破坏已验证的选股逻辑
- 为后续策略回测提供维度（按概念分组回测）
- 松耦合：overlay 可随时开关，不影响主链路运行
- 为后续 AI 选股提供结构化输入（概念 + 得分 + 动量）

---

## 三、怎么做：具体实现方案

### 3.1 整体架构（增量 overlay）

**核心原则**：现有选股主链路完全保留，知识图谱作为独立分析层运行。

```
┌─────────────────────────────────────────────────────────────────────┐
│                       现有选股主链路（完全保留）                      │
├─────────────────────────────────────────────────────────────────────┤
│  Tushare 行情数据                                                   │
│       ↓                                                             │
│  scan_market.py（技术面 + 资金面初筛）                               │
│       ↓                                                             │
│  theme_radar.py（TOP100 强势股 AI 聚类）                             │
│       ↓                                                             │
│  scoring_engine.py（三维打分：技术/宏观/情绪）                       │
│       ↓                                                             │
│  每日选股池（20+ 只股票）──────────────┐                             │
└───────────────────────────────────────┼─────────────────────────────┘
                                        │ 只读输入
                                        ↓
┌─────────────────────────────────────────────────────────────────────┐
│                  新增：AI 概念知识图谱 overlay                        │
├─────────────────────────────────────────────────────────────────────┤
│  数据源层                                                            │
│  ├── 东财行业分类表（L1/L2/L3）                                      │
│  ├── 人工维护概念白名单（L4）                                        │
│  └── 现有 DeepSeek 个股分类结果（复用，不重新打标）                  │
│       ↓                                                             │
│  concept_normalizer.py（把原始分类词归一成标准概念）                 │
│       ↓                                                             │
│  stock_concept_tags（股票-L4 概念关系）                              │
│       ↓                                                             │
│  concept_strength_daily（L4 概念强度，覆盖全市场有标签股票）         │
│       ↓                                                             │
│  daily_overlay_report（选股结果概念覆盖度分析）                      │
└─────────────────────────────────────────────────────────────────────┘
                                        │
                                        ↓
┌─────────────────────────────────────────────────────────────────────┐
│                       前端展示（新增独立 Tab）                        │
│  ├── 「概念强度榜」：每个概念今日强度排名                             │
│  ├── 「选股覆盖度」：你筛出的股票覆盖了哪些概念                       │
│  └── 「概念内遗漏」：同概念但你没选到的强势股                         │
└─────────────────────────────────────────────────────────────────────┘
```

**耦合点只有一处**：overlay 读取每日选股池的 `ts_code` 列表。不修改 `signals`、不修改打分逻辑、不写回选股结果。

### 3.1.1 为什么采用 3+1 正交双轨模型

方案从 V3.3 的 "L1/L2 行业 + L3 概念" 升级为 **L1/L2/L3 行业 + L4 概念**，核心原因是：**东财三级行业分类本身已经提供了完整的主营业务树，我们不应该为了凑概念的第三层而压缩它，也不应该让行业表去承担概念层的职责**。

#### 问题 1：V3.3 的层级冲突

V3.3 想同时做两件事：
1. 用 `stock_industries` 提供 L1/L2 行业；
2. 用 `concept_whitelist` 提供 L3 概念。

但东财本身有 L1/L2/L3 三级行业。例如 `紫金矿业`：
- 东财：有色金属（L1）→ 贵金属（L2）→ 黄金（L3）

如果硬要把概念塞到 L3，就会出现两个坏结果：
- **坏结果 A**：把东财 L3 丢掉，L2 直接当概念用。比如把 `贵金属` 当成概念，粒度太粗，铜价暴涨时无法区分铜和黄金。
- **坏结果 B**：在行业表里手动把 L2 改成 `工业金属`、`能源金属`，让行业表变成主题表。这会污染行业分类的标准性，也让每次东财更新都需要人工 review。

#### 问题 2：行业与概念的本质区别

| 维度 | 行业（L1-L3） | 概念（L4） |
|---|---|---|
| 本质 | 公司靠什么赚钱 | 市场拿什么由头炒它 |
| 稳定性 | 季度/年度才变 | 几天到几周就换 |
| 数量 | 有限、标准、层级化 | 无限、动态、网络化 |
| 一只股票的归属 | 唯一 | 多对多 |
| 正确性标准 | 财务报表、监管披露 | 资金共识、市场叙事 |

把这两种不同数学结构的东西硬塞进同一层，是 V3.3 的根本矛盾。

#### 3+1 模型的收益

1. **行业层保持标准**：`stock_industries` 直接用东财 L1/L2/L3，外部数据（Tushare、研报、同花顺）对齐成本最低。
2. **概念层保持锋利**：`concept_whitelist` 只维护市场叙事，概念强度排行榜不再被 `通信设备` 这种宽泛慢牛稀释。
3. **AI 打标有锚点**：Prompt 里传入 L3 主营业务，LLM 很难把 `面板` 股票打成 `创新药`。
4. **Peer 发现更合理**：L4 抓同题材，L3 抓同主营，两者互补。
5. **板块风控自动化**：L4 概念的 sector 由成分股 L1/L2 分布自动计算，不再需要手动维护 `SECTOR_MAP`。

### 3.1.2 为什么是增量 overlay，而不是重构选股系统？

当前 `theme_radar.py` + DeepSeek 个股分类 + 粗筛打分已经被验证有效，能筛出不少牛股。在知识图谱效果未被完全验证之前，深度耦合风险过大。

因此 V3.5 改为：

1. **主链路不动**：`scan_market.py` → `theme_radar.py` → `scoring_engine.py` → 每日选股池，保持原样。
2. **知识图谱只读**：overlay 读取选股池的 `ts_code` 列表，输出概念分析报告，不写回 `signals`。
3. **复用现有分类**：DeepSeek 对个股的分类结果直接归一化到白名单，不重新打标，降低成本和风险。
4. **可回滚**：如果 overlay 效果不佳，直接关闭该模块即可，主链路不受影响。

### 3.2 数据表设计

#### 表 0：concept_whitelist（概念白名单，本地）

```sql
CREATE TABLE IF NOT EXISTS concept_whitelist (
    canonical_tag TEXT PRIMARY KEY,  -- 规范名称，如 CPO
    aliases       TEXT,              -- JSON 数组：["共封装光学", "Co-Packaged Optics"]
    sector        TEXT,              -- 大板块，如 AI硬件
    is_active     INTEGER DEFAULT 1, -- 1=启用，0=过时停用
    created_at    TEXT,
    updated_at    TEXT,
    created_by    TEXT DEFAULT 'manual'  -- manual / ai / system
);
```

**说明**：
- 该表待后续加入 `src/core/db.py`。
- `aliases` 用于 AI 输出归一化。
- `sector` 为该概念归属的大板块（如 `AI硬件`、`半导体`）。**不再手动维护**，而是由系统根据成分股的 `stock_industries.L1/L2` 分布自动计算（详见 3.7 集中度控制）。
- `is_active` 控制概念是否参与当日强度计算。
- 概念白名单只维护 **L4 资金叙事层**；L1-L3 行业层由东财提供，不进入白名单。

#### 表 1：stock_concept_tags（本地 + 可选云端）

```sql
CREATE TABLE IF NOT EXISTS stock_concept_tags (
    ts_code         TEXT NOT NULL,      -- 股票代码，如 300308.SZ
    name            TEXT,                -- 股票名称
    tag             TEXT NOT NULL,       -- 规范化概念标签，如 CPO
    raw_tag         TEXT,                -- AI 原始输出标签，如 共封装光学
    confidence      REAL DEFAULT 0.5,    -- 置信度 0-1
    source          TEXT DEFAULT 'ai',   -- ai / manual / tushare
    generated_at    TEXT,                -- 生成时间 ISO
    version         INTEGER DEFAULT 1,   -- 标签版本
    PRIMARY KEY (ts_code, tag)
);
CREATE INDEX idx_sct_tag ON stock_concept_tags(tag);
CREATE INDEX idx_sct_ts_code ON stock_concept_tags(ts_code);
```

**数据量估算**：按选择性打标 1000 只股票 × 平均 6 个标签 = 约 6000 条记录，约 1-2 MB。若扩展到全市场 5300 只，约为 4.2 万条记录。

#### 表 2：concept_strength_daily（本地 + 云端）

```sql
CREATE TABLE IF NOT EXISTS concept_strength_daily (
    date            TEXT NOT NULL,
    concept         TEXT NOT NULL,
    strength_score  REAL DEFAULT 0,      -- 概念综合强度
    avg_tech_score  REAL DEFAULT 0,      -- 成分股平均技术分
    avg_macro_score REAL DEFAULT 0,      -- 成分股平均宏观分
    avg_sent_score  REAL DEFAULT 0,      -- 成分股平均情绪分
    avg_return      REAL DEFAULT 0,      -- 成分股平均涨跌幅
    stock_count     INTEGER DEFAULT 0,   -- 成分股数量
    signal_count    INTEGER DEFAULT 0,   -- 进入 signals 的数量
    top_stocks      TEXT,                 -- TOP5 股票 JSON
    momentum_5d     REAL DEFAULT 0,      -- 5 日概念动量
    rank            INTEGER DEFAULT 0,   -- 当日排名
    PRIMARY KEY (date, concept)
);
CREATE INDEX idx_csd_date ON concept_strength_daily(date);
CREATE INDEX idx_csd_concept ON concept_strength_daily(concept);
```

#### 表 3：stock_peer_relationships（本地，可选预计算）

```sql
CREATE TABLE IF NOT EXISTS stock_peer_relationships (
    ts_code_a       TEXT NOT NULL,
    ts_code_b       TEXT NOT NULL,
    shared_tags     TEXT,                -- 共享标签 JSON
    relation_score  REAL DEFAULT 0,      -- 关联度分数
    generated_at    TEXT,
    PRIMARY KEY (ts_code_a, ts_code_b)
);
CREATE INDEX idx_spr_a ON stock_peer_relationships(ts_code_a);
```

### 3.2.1 L1 / L2 / L3 / L4 标签层级示例

为避免「行业分类」和「市场概念」互相污染，将标签划分为 **"3+1" 正交双轨模型**：

- **L1-L3 是静态行业树**（公司靠什么赚钱），来自东财官方三级行业分类；
- **L4 是动态概念图**（市场拿什么由头炒它），来自 `concept_whitelist` + `stock_concept_tags`。

| 层级 | 属性类型 | 数学表达 | 案例：紫金矿业 | 案例：沃尔核材 |
|------|---------|---------|--------------|--------------|
| L1 基座层（Sector） | 静态 / 确定性 | One-Hot | 有色金属 | 电子 |
| L2 产业链层（Industry） | 静态 / 确定性 | One-Hot | 贵金属 | 元件 |
| L3 细分主营层（Sub-Industry） | 静态 / 确定性 | One-Hot | 黄金 | 电子元器件 |
| L4 资金叙事层（Hype） | 动态 / 高维图谱 | 暴露度矩阵（多对多） | 黄金、中特估、周期复苏 | 铜缆高速连接、核电、机器人 |

**案例 1：中国银行（典型防御型）**

| 层级 | 标签 | 来源 | 更新频率 |
|------|------|------|---------|
| L1 | 银行 | `stock_industries.industry_l1`（东财一级行业） | 几乎不变 |
| L2 | 银行Ⅱ | `stock_industries.industry_l2`（东财二级行业） | 几乎不变 |
| L3 | 国有大型银行Ⅲ | `stock_industries.industry_l3`（东财三级行业） | 几乎不变 |
| L4 | 高股息、中特估 | `stock_concept_tags`（LLM / 人工 / 规则） | 低频维护 |

**案例 2：中际旭创（典型动量龙头）**

| 层级 | 标签 | 来源 | 更新频率 |
|------|------|------|---------|
| L1 | 通信 | `stock_industries.industry_l1` | 几乎不变 |
| L2 | 通信设备 | `stock_industries.industry_l2` | 几乎不变 |
| L3 | 通信网络设备及器件 | `stock_industries.industry_l3` | 几乎不变 |
| L4 | CPO、光模块、AI算力、800G/1.6T | `stock_concept_tags`（LLM / 人工 / 规则） | 低频维护 |

**关键规则**：
- L1-L3 每个股票**唯一**；L4 可以多标签、多对多。
- L4 允许为空：全市场 5300 只股票中，真正有 L4 炒作价值的通常不到 10%。
- 无 L4 标签的股票归入 `['其他/无明确概念']`，不参与 `concept_strength` 计算。
- **L1-L3 只作为过滤器和基本面锚点，不参与概念强度排名**。

**标签来源与更新频率汇总**：

| 标签层级 | 含义 | 典型来源 | 更新频率 | 是否调用 AI |
|---------|------|---------|---------|------------|
| L1 基座层 | 公司底层生计（如有色金属、银行） | `stock_industries.industry_l1`（东财） | 跟随数据源，几乎不变 | 否 |
| L2 产业链层 | 公司产业链位置（如贵金属、通信设备） | `stock_industries.industry_l2`（东财） | 跟随数据源，几乎不变 | 否 |
| L3 细分主营层 | 公司具体主营业务（如黄金、通信网络设备） | `stock_industries.industry_l3`（东财） | 跟随数据源，几乎不变 | 否 |
| L4 资金叙事层 | 当前市场炒作主题（如 CPO、光模块） | `stock_concept_tags`（LLM / 人工 / `industry_to_concept` 规则） | 初始化 + 月度更新 + theme_radar 增量 | 是 / 规则 |

### 3.3 概念白名单：AI 不是自由发挥，而是按清单验证

为了让概念标签可控、可维护、可归一，必须引入 **概念白名单（concept_whitelist）**。AI 不再自由创造概念名称，而是**从白名单中挑选并给出置信度**。

#### 为什么需要白名单

如果没有白名单，直接让 AI 给股票打标签，会出现三类问题：

1. **同名异义**：CPO、共封装光学、Co-Packaged Optics 被当成不同概念。
2. **异名同义**：光模块、光通信、光学模块、光纤模块同时存在，概念强度被拆散。
3. **AI 造词**：模型可能输出「高速光互联」这种只有它自己用的词，无法和市场上其他股票关联。

白名单 solves 以上所有问题。

#### 概念白名单表设计（待加入 `src/core/db.py`）

```sql
CREATE TABLE IF NOT EXISTS concept_whitelist (
    canonical_tag TEXT PRIMARY KEY,  -- 规范名称，如 CPO
    aliases       TEXT,              -- JSON 数组：["共封装光学", "Co-Packaged Optics"]
    sector        TEXT,              -- 大板块，如 AI硬件、半导体
    is_active     INTEGER DEFAULT 1, -- 1=启用，0=过时停用
    created_at    TEXT,
    updated_at    TEXT,
    created_by    TEXT DEFAULT 'manual'  -- manual / ai / system
);
```

**字段说明**：
- `canonical_tag`：全系统统一使用的规范名称。
- `aliases`：AI 可能输出的各种叫法，统一归一化到 `canonical_tag`。
- `sector`：用于后续大板块集中度控制。
- `is_active`：概念过时后不下线历史数据，只是不再参与当日强度计算。

#### 人工维护流程

```
你在同花顺/雪球看到新概念
        ↓
把 canonical_tag + aliases 加入 concept_whitelist
        ↓
从同花顺复制相关股票列表（候选股）
        ↓
AI 对候选股逐只验证：「是否真的属于该概念？」并给出置信度
        ↓
通过的写入 stock_concept_tags
```

AI 的角色从「创造者」降级为「验证者 + 置信度打分器」，这样标签质量完全可控。

#### 过时概念处理

不要物理删除，只需：

```sql
UPDATE concept_whitelist SET is_active = 0 WHERE canonical_tag = '元宇宙';
```

概念强度计算时只读取 `is_active = 1` 的概念。历史标签保留在 `stock_concept_tags` 中，便于回测和追溯。

### 3.4 AI 标签生成与归一化

#### 设计原则：标签是低频维护的静态资产

核心原则：**不要让 AI 每天给全市场股票重新打标**。

- 股票的业务属性变化很慢（中际旭创不会因为一天涨跌就变成白酒股）。
- 每天变化的是「市场今天炒哪个概念」，而不是「这只股票属于哪个概念」。
- 因此，**L4 概念标签一次生成、定期维护**；只有价格/成交量/强度需要每日重新计算。
- L1-L3 来自东财行业表，跟随东财更新，不需要 AI 打标。

#### Phase 1 优先：复用现有 DeepSeek 分类，只做归一化

当前 `theme_radar.py` 已经用 DeepSeek 对个股做了分类，效果基本令人满意。**V3.5 的 Phase 1 不再重新打标**，而是：

1. 读取 DeepSeek 现有分类结果（如 "CPO、光模块、AI算力"）
2. 用 `concept_normalizer.py` 把原始说法映射到标准白名单
3. 写入 `stock_concept_tags`

示例：

| DeepSeek 原始标签 | 归一化后 |
|---|---|
| 共封装光学 | CPO |
| 光模块概念 | 光模块 |
| 高速光模块 | 光模块 |
| AI 算力基础设施 | AI算力 |

这样成本最低、风险最小，也能快速验证 overlay 价值。

#### 输入（如后续需要补充打标）

MVP 阶段输入以官方行业 + 股票名称为锚，降低 AI 幻觉：

```json
{
  "ts_code": "300308.SZ",
  "name": "中际旭创",
  "industry_l1": "通信",
  "industry_l2": "通信设备",
  "industry_l3": "通信网络设备及器件"
}
```

**说明**：
- `industry_l1/l2/l3` 来自 `stock_industries`，是东财三级行业分类。
- L3 是 AI 打标最重要的基本面锚点。例如 L3=`通信网络设备及器件` 的股票不太可能被打成 `猪肉` 或 `创新药`。
- L3 中部分值为无信息量的兜底项（如 `其他专用设备`、`综合Ⅲ`），这类值在 prompt 中应过滤或标记为 `is_l3_meaningful=false`。
- **prompt 不应强制 AI 只依赖行业分类**，但应要求 AI 给出的 L4 标签必须与公司基本面兼容。
- **MVP 阶段 prompt 应提供近 5 日价格行为上下文**（是否涨停、连板、大幅放量），帮助 AI 识别当前炒作概念。
- 用户可人工补充/修正最新概念标签（如京东方 → 玻璃基板）。
- 远期可考虑接入公司公告/新闻关键词增强。

**MVP 输入示例**：

```json
{
  "ts_code": "000725.SZ",
  "name": "京东方A",
  "industry_l1": "电子",
  "industry_l2": "光学光电子",
  "industry_l3": "面板",
  "is_l3_meaningful": true,
  "recent_price_action": {
    "is_limit_up_5d": false,
    "max_gain_5d": 12.5,
    "volume_spike_days": 2,
    "breakout_type": "放量突破年线"
  }
}
```

#### 选择性打标策略（降低 80% 以上成本）

**不要给全市场 5300 只股票都打 L4 标签。**

全市场绝大多数股票长期处于无题材、无动量的状态，给它们打标签既浪费 API 费用，也污染概念强度计算。应只对以下股票生成 L4 标签：

1. **历史进入过 `signals` 的股票**（有资金关注过的股票）
2. **近 60 日成交额排名前 500-800 的股票**（有流动性才有炒作价值）
3. **`theme_radar.py` 聚类结果中出现的股票**（当前热点成分股）
4. **用户手动添加/修正的股票**

预估覆盖 **500-1000 只股票**，而非全市场 5300 只。

其余股票的 L4 标签直接置空，或兜底为 `['其他/无明确概念']`，不参与 `concept_strength` 计算。

#### Prompt 设计（白名单约束版，作为补充打标参考）

```
你是一位 A 股市场概念分析专家。请根据以下股票信息，从给定的概念白名单中，挑选该股票最相关的 3-8 个 L4 概念标签。

要求：
1. 只能使用白名单中的概念；如果都不相关，允许返回空列表
2. 每个标签给一个 0-1 的置信度；置信度代表业务相关度，不是股价表现
3. 允许一只股票有多个标签
4. 标签必须与公司的 L3 主营业务兼容：L3=面板 的股票不能被打成 创新药、猪肉 等无关概念
5. 输出严格 JSON

概念白名单：
{concept_whitelist}

股票信息：
{stock_info}

输出格式：
{
  "tags": [
    {"tag": "CPO", "confidence": 0.95, "reason": "公司是全球光模块龙头，800G产品放量"},
    {"tag": "光模块", "confidence": 0.95, "reason": "主营业务"},
    {"tag": "AI算力", "confidence": 0.85, "reason": "光模块是AI算力基础设施核心部件"},
    {"tag": "800G", "confidence": 0.75, "reason": "公司已量产800G光模块"}
  ]
}
```

**白名单维护说明**：
- 白名单由用户维护，AI 不能创造新概念。
- 当市场出现新概念（如「谷歌概念」），用户先将其加入白名单，再让 AI 对相关候选股验证。
- AI 输出中的 `tag` 必须是 `concept_whitelist.canonical_tag` 中的值，否则由 `concept_normalizer.py` 按 `aliases` 归一化。

#### 模型选择

Phase 1 优先复用现有 DeepSeek 分类，不再重新调用。若后续需要补充打标：

| 模型 | 优点 | 缺点 |
|---|---|---|
| DeepSeek | 便宜、中文金融理解不错 | 知识有截止，对最新概念可能不准 |
| Kimi K2.6 | 中文能力较强 | 同样存在知识截止 |
| Kimi + 联网搜索 | 可能获取最新概念 | 不确定稳定性，成本可能更高 |

**建议**：如果现有 DeepSeek 分类已经满意，先不复用 Kimi，把成本留给验证 overlay 效果。

**批量 Prompt 优化（MVP 阶段测试）**：

逐只调用 100-200 只股票需要 200 次 API 调用。如果模型上下文窗口允许，可以测试批量 Prompt（每批 5-10 只）以降低成本。

批量输入示例：

```json
{
  "stocks": [
    {"ts_code": "300308.SZ", "name": "中际旭创", "industry_l3": "通信网络设备及器件"},
    {"ts_code": "002281.SZ", "name": "光迅科技", "industry_l3": "通信网络设备及器件"},
    {"ts_code": "000938.SZ", "name": "紫光股份", "industry_l3": "其他计算机设备"}
  ]
}
```

批量输出示例：

```json
{
  "300308.SZ": {"tags": [...]},
  "002281.SZ": {"tags": [...]},
  "000938.SZ": {"tags": [...]}
}
```

**风险与验证**：
- 批量处理可能导致单只股票分析深度下降，或同批股票产生锚定效应。
- **MVP 阶段必须做 A/B 测试**：同一批股票分别用「单只 Prompt」和「批量 Prompt（5 只/批）」打标，对比准确率。
- 若批量准确率下降 < 5% 且成本下降 > 50%，则采用批量；否则保持单只。

### 3.4.1 标签更新机制

AI 模型有知识截止日期，无法自动知道「京东方最近炒玻璃基板」。必须建立标签更新机制，但更新频率应远低于每日。

**触发条件 1：初始化全量打标**
- 对选择性股票池（500-1000 只）一次性生成 L4 标签
- 生成 `version = 1` 的初始标签
- 成本：约 ¥5-15（按 DeepSeek 估算）

**触发条件 2：定期全量更新（注意保护已修正标签）**
- 每月第一天，对 `version = 1` 的股票重新打标签
- 已修正标签（`version > 1`，来自背离重标或人工修正）**不参与全量覆盖**，避免旧知识覆盖新标签
- 成本：约 ¥2-5/月

**为什么这样设计**：
- 模型知识有截止日期，月度全量更新可能把「京东方 → 玻璃基板」修正回「京东方 → 光学」
- 只有背离检测或人工介入才能改变 version > 1 的标签，保证修正成果的稳定性

**触发条件 3：白名单新增概念（最常用、最可控）**

这是日常维护的主要方式：

1. 你在同花顺/雪球看到新概念（如「谷歌概念」「华为昇腾」）
2. 将 `canonical_tag`、`aliases` 加入 `concept_whitelist`（`sector` 由系统根据成分股 L1/L2 分布自动计算，可暂不填）
3. 从同花顺复制相关股票列表作为候选股
4. 调用 AI 对候选股逐只验证：「是否真的属于该概念？」并输出置信度
5. 通过的写入 `stock_concept_tags`，`source = 'manual'` 或 `'ai'`

**示例**：
```python
# 用户新增白名单概念
add_concept_whitelist(
    canonical_tag="谷歌概念",
    aliases=["Google概念", "Google合作"],
    sector="AI应用"
)

# 用户给出候选股
候选股 = ["300418.SZ", "002230.SZ", "600570.SH"]

# AI 验证并打分
for ts_code in 候选股:
    tags = tag_stock_with_whitelist(ts_code, whitelist=["谷歌概念"])
    save_stock_concept_tags(ts_code, tags, source="manual")
```

**触发条件 4：theme_radar 发现新概念（当日处理）**

- `theme_radar.py` 聚类出当日强势股中的新主题（如「玻璃基板」）
- 先检查 `concept_whitelist` 是否已有该概念；没有则提示用户审核加入
- 用户确认后，从 signals + 涨幅榜 TOP200 中筛选候选股
- AI 验证候选股，增量打标
- **关键**：当天就计算新概念的概念强度，不要等到次日

**为什么必须当日处理**：
- A 股概念炒作周期短（3-10 天），次日再出强度榜会错过最佳窗口。
- 理想流程：`theme_radar` 跑完后，立即触发 `concept_tagger` 增量打标，然后跑 `concept_strength`，最终输出当日新概念强度。
- 如果人工审核来不及，可以先标记为「待确认」并计算临时强度，次日再确认是否保留。

**注意**：这一步不能靠规则匹配（如名称包含「玻璃」），必须用 AI 判断。

**触发条件 5：行情背离检测（基于 RS 相对强度，Phase 2）**

> **MVP 阶段不启用此触发器。**
>
> 原因：2σ 阈值在未经验证的数据分布上容易大量误触发，导致人工审核负担过重，干扰 MVP 核心目标（验证标签质量和概念强度）。Phase 1 只保留初始化、月度全量、theme_radar 增量和人工修正。

Phase 2 再引入的候选方案：

```python
def detect_concept_divergence(ts_code, concept, days=3):
    # 个股 RS（相对大盘）
    stock_rs = get_rs(ts_code)
    # 概念基准 RS：概念内所有成分股按成交额加权的平均 RS
    concept_rs = get_weighted_concept_rs(concept)
    
    # 计算 RS 差值
    delta_rs = stock_rs - concept_rs
    
    # 如果连续 3 天 ΔRS 超过 2 个标准差负偏离，且成交量放大
    recent_delta = delta_rs[-days:]
    if (recent_delta > 2 * delta_rs.std()).all():
        return False  # 个股强于概念，不触发
    if (recent_delta < -2 * delta_rs.std()).all() and volume_ratio(ts_code) >= 1.2:
        return True  # 个股显著弱于概念，可能概念已切换
    return False
```

**Phase 2 启用前必须完成**：
1. 积累至少 1-2 个月 RS 差值的历史分布。
2. 统计实际触发频率和人工判断为「真正概念切换」的比例。
3. 根据实际分布调整阈值（可能是 2σ、2.5σ 或 3σ），而不是直接套用正态分布假设。

**触发后处理**：
- 新标签与旧标签差异过大时，先标记为「待人工确认」（version + 1）
- 不直接替换旧标签，防止 AI 把龙头股的暂时弱势错误解读为概念切换

**触发条件 6：新闻/公告增强（远期）**
- 打标签时输入最近 1 个月的公司公告、新闻关键词
- 需要先有稳定的新闻源接入

**标签版本管理**：
- `stock_concept_tags` 表中的 `version` 字段记录标签版本
- 历史标签保留，便于回测和追踪概念切换

### 3.4.2 概念归一化

A 股同一个概念有多种叫法，必须合并到规范名称。

| 别名 | 规范名称 |
|---|---|
| CPO / 共封装光学 / Co-Packaged Optics | CPO |
| 玻璃基板 / 玻璃基板封装 / TGV | 玻璃基板 |
| HBM / 高带宽存储 / 堆叠存储 | HBM |

**归一化来源**：`concept_whitelist.aliases` 字段。

白名单表中的 `aliases` 存储 JSON 数组：

```json
{
  "canonical_tag": "CPO",
  "aliases": ["共封装光学", "Co-Packaged Optics", "共封装光学技术"]
}
```

处理流程：
1. AI 输出原始标签（如「共封装光学」）
2. `concept_normalizer.py` 查询白名单的 `aliases`，映射到 `canonical_tag`（如「CPO」）
3. 若遇到未知别名，说明该概念还未进入白名单，应先人工审核再加入

**为什么不用独立的 `concept_aliases` 表？**
- 白名单已经包含 `canonical_tag` 和 `aliases`，可以一物多用。
- 如果需要更复杂的别名管理（如一个别名对应多个规范名称的历史变迁），可后期拆出独立表。
- MVP 阶段建议只用白名单的 `aliases` 字段，减少表数量。

### 3.4.3 无概念股票的兜底

全市场有部分股票（ST、冷门行业、缺乏市场关注）可能无法打上有效概念标签。这些股票不应在管线中「静默消失」。

兜底策略：
- 如果 AI 输出标签为空或置信度都低于 0.3，自动打上 `['其他/无明确概念']`
- **该标签不参与 `concept_strength` 计算，也不在概念强度榜中展示**
- 该标签只存在于 `stock_concept_tags`，确保 peer 查询、关联分析时不报空
- 在选股时，这些股票仍可通过全局分数入选，但不会通过概念内精选入选

这样保证所有股票在知识图谱中都有节点，同时避免无意义标签污染概念强度榜。

### 3.5 概念强度计算

**计算边界**：`concept_strength_daily` **只计算 L4 概念**。L1-L3 是行业分类，不参与概念强度排名；它们的作用是过滤器和基本面锚点（例如：只看 `L1=有色金属` 下的强 L4 概念）。

如需观察行业层面动量（如「工业金属」「半导体」整体走强），可单独维护一个 `industry_strength_daily` 指标，但**不与 L4 概念强度混排**。

**与现有系统的关系**：概念强度计算覆盖**全市场有标签的股票**，不限于每日选股池。这样 overlay 才能回答「你漏掉了哪个强概念」。

每天 `scoring_engine.py` 跑完后，执行：

```python
# 只计算白名单里启用的概念
active_tags = get_active_concept_whitelist()

for stock in signals + all_scanned_stocks:
    tags = get_tags(stock.ts_code)
    for tag, conf in tags.items():
        # 跳过非白名单、已停用、兜底标签
        if tag not in active_tags or tag == '其他/无明确概念':
            continue
        
        # 权重：成交额 × 置信度（归一化）
        # 成交额代表真实流动性，避免无流动性微盘股噪音
        weight = stock.amount * conf
        concept_amount[tag] += stock.amount
        concept_score[tag] += stock.final_score * weight
        concept_return[tag] += stock.daily_return * weight
        concept_count[tag] += weight
        if stock.ts_code in signals:
            concept_signal_count[tag] += 1

for tag in active_tags:
    if concept_count[tag] == 0:
        continue
    # 归一化权重
    strength = concept_score[tag] / concept_count[tag]
    avg_return = concept_return[tag] / concept_count[tag]
    # 成交额加权的概念绝对收益
    concept_return_weighted = sum(
        stock.daily_return * stock.amount * conf
        for stock in stocks_in_concept
    ) / sum(stock.amount * conf for stock in stocks_in_concept)
    save_concept_strength(date, tag, strength, avg_return, concept_return_weighted, ...)
```

**白名单过滤的作用**：
- 过时概念（`is_active = 0`）不会出现在当日概念强度榜。
- 历史标签仍保留在 `stock_concept_tags`，便于回测。
- 避免 AI 输出的异常标签污染概念强度。

**为什么用成交额 × 置信度加权**：
- 成交额代表真实资金承载力和流动性，比市值更能反映市场当前关注
- 避免无流动性微盘股（如 ST、僵尸股）对概念强度的过度影响
- 保留中小盘高弹性股票的贡献，只要它们有真实成交
- 公式量纲一致：amount × conf 都是「实际资金 × 置信度」，归一化后无单位

**概念绝对收益计算**：
$$ConceptReturn_t = \frac{\sum_{i \in Concept} (Amount_i \times Conf_i \times PctChg_{i,t})}{\sum_{i \in Concept} (Amount_i \times Conf_i)}$$

这个公式反映的是：如果按成交额和标签置信度配置资金，该概念当日的真实收益。

**MVP 阶段不考虑情绪维度**：

私域情绪（如某只股票在飞书/雪球被提及 4 次，S_sent=100）目前**不纳入概念强度计算**。原因：
- 情绪数据稀疏且口径不一，强行加权会引入噪声。
- 价格/成交量已经部分反映了情绪（资金用钱投票）。
- 情绪与概念强度的联动留到 Phase 2 再探索。

### 3.5.1 概念归一化在管线中的位置

概念强度计算前，必须先做归一化：

```
AI 输出原始标签
    ↓
concept_normalizer.py（别名映射）
    ↓
规范化的 concept_strength 计算
    ↓
前端展示
```

**关键原则**：
- 所有 AI 输出的原始标签先经过归一化
- 强度计算、关联分析、前端展示全部使用规范化名称
- 原始标签保留在 `stock_concept_tags.raw_tag` 字段，便于追溯

### 3.5.2 动态主导概念（MVP 简化版 + 背离兜底）

一只股票可能有多个 L4 标签（如中际旭创同时属于 CPO、光模块、AI 算力）。**它今天到底属于哪个？** 应由当天的资金共振决定，而不是人为指定。

MVP 阶段采用简化规则，但加一条**背离兜底**，避免个股与最强概念方向相反时误判：

```python
def get_dominant_tag(ts_code, date):
    tags = get_l4_tags(ts_code)  # 股票的多个 L4 标签
    if not tags:
        return None
    
    # 规则 1：选当日概念强度最高的标签
    best = max(tags, key=lambda tag: concept_strength_today[tag])
    
    # 规则 2：背离兜底
    # 用个股 ATR 做动态阈值，避免固定 3% 对银行股太宽、对小盘股太窄
    stock_ret = get_pct_chg(ts_code, date)
    concept_ret = concept_return_today[best]
    atr_20 = get_atr_20(ts_code, date)
    close = get_close(ts_code, date)
    
    # ATR 归一化阈值：至少 1.5 倍 ATR/close，且不低于 1.5%
    threshold = max(1.5 * atr_20 / close, 0.015)
    
    if abs(stock_ret - concept_ret) > threshold and (stock_ret * concept_ret < 0):
        remaining = [t for t in tags if t != best]
        if remaining:
            return max(remaining, key=lambda tag: concept_strength_today[tag])
    
    return best
```

**为什么用 ATR 而不是固定 3%**：
- 银行股日波动 1% 已算大，3% 阈值几乎不会触发，等于没有背离兜底。
- 小盘概念股日常波动 5-8%，3% 阈值会频繁误触发。
- ATR 是个股自身波动率的度量，用它归一化后 threshold 会自动适配不同股票。
- 系数 1.5 是 prior，MVP 阶段根据实际背离样本微调。

**示例**：
- 中际旭创有标签 CPO（置信度 0.95）和 AI算力（置信度 0.85）。
- 某天 AI算力板块暴涨，但中际旭创因个股利空跌 5%。
- 按规则 1 会归到 AI算力；按规则 2 发现方向背离超过动态阈值，降级到 CPO（如果 CPO 当日也较强）。
- 若所有标签都背离，则仍返回规则 1 的结果，并在前端标注「与概念背离」。

远期可叠加更精细的规则（可选）：

```python
# 规则 3：选近 3 日相对概念涨幅最高的标签
def get_dominant_tag_v2(ts_code, date):
    tags = get_l4_tags(ts_code)
    if not tags:
        return None
    return max(tags, key=lambda tag: stock_3d_return - concept_avg_return_3d[tag])
```

**为什么不直接用皮尔逊相关系数或 Beta 剥离？**
- 皮尔逊相关对 A 股概念炒作周期（通常 3-10 天）过于迟钝。
- Beta 剥离、exposure matrix 计算量大，对 MVP 收益有限。
- 用「当日概念强度 + 背离兜底」已能捕捉 85% 以上的主导概念切换。

### 3.5.3 复杂度权衡：为什么 MVP 不做 ρ、Beta 剥离和复杂矩阵

在 Gemini 的原始提议中，为了精确衡量「一只股票今天到底属于哪个概念」，引入了皮尔逊相关系数 ρ、Beta 剥离算子和 exposure matrix。这些工具在数学上严谨，但对 MVP 阶段过重。下面逐项说明取舍理由。

#### 方案对比表

| 候选方案 | 优点 | 缺点 | 替代方案 | 替代方案的风险 |
|---------|------|------|---------|--------------|
| 皮尔逊相关系数 ρ（10 天） | 能量化个股与概念基准的联动程度 | 信号滞后；A 股概念周期 3-10 天，10 天才出信号已错过窗口 | 当日概念强度最高的标签 | 可能忽略个股与概念的短期背离 |
| Beta 剥离算子 | 能剔除大盘普涨/普跌影响，得到纯概念收益 | 工程复杂；Beta 滚动窗口不稳定；参数多 | RS 相对强度 或 概念收益 - 中证全指收益 | 极端行情下区分度略低 |
| Exposure Matrix 动态 Argmax | 理论严谨，每天全局优化主导概念 | 计算量随股票×概念增长；实现重；收益边际递减 | 简化 Argmax（概念强度最高） | 双标签股票可能选错主导方向 |

#### 1. 皮尔逊相关系数 ρ：信号太慢，不是 Token 贵

**成本类型**：计算成本 + 信号滞后，**不涉及 AI Token 费用**。

A 股概念炒作周期通常只有 3-10 天。如果用 10 天滚动窗口计算个股与概念基准的相关性：

| 交易日 | 事件 | ρ 的状态 |
|--------|------|---------|
| T+0 | CPO 概念启动 | ρ 还很低，无法识别 |
| T+2 | 中际旭创涨停，与新易盛联动 | ρ 开始上升，但仍不稳定 |
| T+5 | CPO 板块高潮 | ρ 达到 0.8，但行情已过半 |
| T+10 | ρ 稳定在 0.85 | 最佳交易窗口已过 |

因此，ρ 更适合验证**事后**的关联性，不适合指导**当日**交易决策。

**替代方案**：直接用「当日概念强度最高的标签」作为主导概念。概念强度本身就是当天所有成分股资金行为的聚合，比个股-概念相关性能更快反映主流叙事。

**风险与兜底**：如果个股自身走势与概念背离（如利空导致暴跌），简化策略仍会把它归到该概念。但这种股票通常会被技术面筛选（跌破 MA10、放量大跌）直接过滤掉，不会进入 signals。

#### 2. Beta 剥离算子：工程复杂度高，收益有限

**成本类型**：工程开发成本 + 计算成本，**不涉及 AI Token 费用**。

Beta 剥离要实现：

```python
# 概念 k 的 Beta 剥离收益
concept_beta = rolling_beta(concept_return, market_return, window=60)
pure_concept_return = concept_return - concept_beta * market_return

# 股票 i 的 Beta 剥离收益
stock_beta = rolling_beta(stock_return, market_return, window=60)
pure_stock_return = stock_return - stock_beta * market_return
```

实际问题：
- **窗口选择敏感**：60 日、90 日、120 日的 Beta 差异很大。
- **Beta 不稳定**：A 股个股 Beta 受行业和风格切换影响，短期波动剧烈。
- **指数选择争议**：用沪深 300、中证全指还是中证 1000？不同指数结论不同。
- **异常值处理**：涨停/跌停会让回归失真。

这些问题每解决一个，代码和调试时间就增加一截，但对最终选股效果的提升并不成正比。

**替代方案**：用 RS 相对强度（个股相对大盘的强度）或直接算「概念收益 - 中证全指收益」。

```python
# 简化版：概念相对大盘的超额收益
concept_excess_return = concept_return - market_return
```

这个公式实现 10 行代码，效果在大多数交易日与 Beta 剥离差异 < 1%。只有在极端普涨/普跌日，Beta 剥离才略有优势。

**风险与兜底**：在 2024-09-24 那种千股涨停行情里，所有概念相对收益都很高，难以区分强弱。这时可以叠加 `count_250y`、`width_50` 等市场宽度指标判断是否为普涨行情，如果是普涨行情，降低对概念强度排名的依赖。

#### 3. Exposure Matrix + 复杂 Argmax：矩阵运算过重

**成本类型**：计算成本 + 工程维护成本，**不涉及 AI Token 费用**。

Gemini 的公式：

$$W_{i,k,t} = C_{i,k} \times \max(0, \rho_{i,k,t}) \times \Phi(\Delta RS_{i,t})$$

每天要对每只股票 × 每个概念算一次权重。假设：
- 1000 只股票有 L4 标签
- 平均每股 5 个标签
- 200 个概念

每天就是 1000 × 5 = 5000 次基础计算。但如果把 ρ 和 ΔRS 的滚动窗口算上，实际数据访问量是 **1000 × 200 × 10 天 = 200 万条** K 线数据。

更关键的是，这个公式要回答的问题其实很简单：**一只股票今天归属哪个概念？**

而「当日概念强度最高的标签」已经能回答 80% 以上的情况。

**替代方案**：简化 Argmax。

```python
def get_dominant_tag(ts_code, date):
    tags = get_l4_tags(ts_code)
    if not tags:
        return None
    return max(tags, key=lambda tag: concept_strength_today[tag])
```

**风险与兜底**：如果股票标签 A 和 B 都有，但 A 概念整体很强而这只股票在 A 概念里表现很差，简化策略仍会选 A。这种误判对选股影响有限，因为最终选股还要看个股自身得分。如果真的要精细区分，可以在远期加入「3 日相对概念收益」作为第二规则：

```python
# 远期增强版
return max(tags, key=lambda tag: concept_strength_today[tag] * 0.7 + relative_return_3d[tag] * 0.3)
```

#### 4. 总体原则

> **MVP 先验证标签质量和强度排名，不要为一两个百分点的精度增加十倍的工程复杂度。**

下表给出不同阶段的建议：

| 阶段 | 主导概念策略 | 大盘剥离策略 | 理由 |
|------|------------|------------|------|
| MVP | 当日概念强度最高 | 不做 | 快速验证核心假设 |
| Phase 2 | 强度 + 3 日相对收益 | 概念收益 - 中证全指 | 提升主导概念准确性 |
| Phase 3 | 强度 + 相对收益 + 量价共振 | RS 相对强度 | 进一步优化 |
| 远期 | 全量 Exposure Matrix + ρ | Beta 剥离 | 数据科学家介入后再考虑 |

### 3.6 个股关联分析

Peer 发现采用 **L4 叙事关联（80%）+ L3 基本面关联（20%）** 双轨加权，避免纯概念关联过度发散。

```python
def find_peer_stocks(ts_code, top_n=10):
    target_l4_tags = get_l4_tags(ts_code)  # {'CPO': 0.95, '光模块': 0.9}
    target_l3 = get_l3_industry(ts_code)   # '通信网络设备及器件'
    peer_scores = defaultdict(float)
    
    # 轨 1：L4 共享概念（资金叙事关联，权重 80%）
    for tag, conf in target_l4_tags.items():
        for peer in get_stocks_by_tag(tag):
            if peer == ts_code:
                continue
            peer_scores[peer] += 0.8 * conf * get_tag_confidence(peer, tag)
    
    # 轨 2：L3 共享主营（基本面补涨关联，权重 20%）
    # 只对有效 L3 启用；无效 L3（如“其他专用设备”）跳过
    if is_meaningful_l3(target_l3):
        for peer in get_stocks_by_l3(target_l3):
            if peer == ts_code:
                continue
            peer_scores[peer] += 0.2 * get_l3_similarity(ts_code, peer)
    
    # 按关联度排序
    peers = sorted(peer_scores.items(), key=lambda x: x[1], reverse=True)
    
    # 再按技术面/得分二次排序
    ranked = []
    for peer_ts_code, relation_score in peers[:50]:
        stock = get_stock(peer_ts_code)
        ranked.append({
            'ts_code': peer_ts_code,
            'relation_score': relation_score,
            'tech_score': stock.tech_score,
            'final_score': stock.final_score,
            'in_signals': peer_ts_code in signals
        })
    
    return sorted(ranked, key=lambda x: (x['relation_score'], x['final_score']), reverse=True)[:top_n]
```

**实战意义**：
- 当 `铜缆高速连接`（L4）爆发、龙头买不到时，系统首先找出同 L4 的跟风股。
- 同时通过 L3=`电子元器件` 拉出主营业务相同、但尚未被资金打上 `铜缆` 标签的“漏网之鱼”，做左侧潜伏。
- 若某股票 L3 为 `其他专用设备` 等无效值，则其 peer 权重全部落在 L4 上，避免伪关联。

**权重校准（MVP 阶段）**：
80/20 是经验先验，不是最优值。MVP 阶段应做人工校准：
1. 选 20 只覆盖不同行业的股票（如中际旭创、紫金矿业、沃尔核材、宁德时代）。
2. 人工写出每只股票的 Top 5 peer。
3. 系统输出 Top 5 peer。
4. 计算 Precision@5 和 Recall@5。
5. 调整权重（如 70/30、85/15、90/10），直到 Precision@5 ≥ 70%。

校准结果写入 `src/ai/peer_config.py` 或 `concept_whitelist.peer_weight_l4/l3`，作为生产默认值。

### 3.7 选股逻辑优化（Phase 2 可选，Phase 1 不动现有选股）

**Phase 1 保持现状**：按全局 `final_score` 排序，取 TOP。overlay 只分析这些已选出的股票。

**Phase 2 可选优化**：如果验证 overlay 有效，再考虑两步筛选。

**第一步**：全局粗筛（保留现有规则，降低阈值或放宽）

```python
candidates = [s for s in all_stocks if s.tech_score > 50 and s.macro_score > 40]
```

**第二步**：概念内精选

**概念内百分位定义**：

`concept_percentile[concept]` 表示某只股票在概念内的 `final_score` 百分位排名（0-100）。计算方式：

```python
def compute_concept_percentile(stock, concept, candidates):
    scores = [s.final_score for s in candidates if concept in s.tags]
    if not scores:
        return 0
    # percentrank：低于当前分的股票占比
    below = sum(1 for s in scores if s < stock.final_score)
    return below / len(scores) * 100
```

这样 85 分表示该股票在概念内打败了 85% 的同伴，直观且与现有打分体系对齐。

```python
# 对每个热门概念，选概念内得分最高的 3-5 只
for concept in top_concepts:  # 今日强度前 20 的概念
    stocks_in_concept = [s for s in candidates if concept in s.tags]
    # 按概念内 final_score 百分位排序
    stocks_in_concept.sort(
        key=lambda x: compute_concept_percentile(x, concept, stocks_in_concept),
        reverse=True
    )
    selected.extend(stocks_in_concept[:3])
```

**第三步**：集中度控制（动态板块敞口）

不再手动维护 `SECTOR_MAP`。每个 L4 概念的 sector 敞口由其成分股的 `stock_industries.L1/L2` 分布自动计算：

```python
def get_concept_sector_distribution(concept, date):
    """返回概念在各 L1/L2 板块上的暴露分布"""
    stocks = get_stocks_by_concept(concept, date)
    dist = defaultdict(float)
    total_amount = sum(s.amount for s in stocks)
    for s in stocks:
        weight = s.amount / total_amount
        dist[s.industry_l1] += weight
        dist[(s.industry_l1, s.industry_l2)] += weight
    return dist

# 示例：铜缆高速连接
# {
#     '电子': 0.70,
#     '通信': 0.20,
#     '机械设备': 0.10,
#     ('电子', '元件'): 0.55,
#     ('通信', '通信设备'): 0.20,
# }
```

**风控规则**：
- 若某概念在单一 L1 板块暴露超过阈值（如 60%），则该股票计入该 L1 板块敞口。
- 支持按 L1 或 L2 维度限制，避免跨行业概念（如 `机器人概念`）被误判为单一板块。

```python
# 根据市场状态动态调整板块上限
def get_sector_limit(market_state):
    """market_state 来自 market_radar.py 的宽度指标"""
    if market_state == 'strong_trend':      # 共振向上，解除限制
        return float('inf')
    elif market_state == 'local_rotation':  # 局部轮动，宽松限制
        return 4
    else:                                   # 震荡/空头，严格限制
        return 2

sector_limit = get_sector_limit(get_market_state(date))

# 应用板块限制
sector_count = defaultdict(int)
final_selected = []
for stock in selected:
    main_concept = get_main_concept(stock)
    # 取该概念暴露最大的 L1 板块作为控制维度
    sector = get_dominant_l1(main_concept)
    if sector_count[sector] < sector_limit:
        final_selected.append(stock)
        sector_count[sector] += 1
```

**市场状态定义**（复用 `market_radar.py` 已有指标）：
- `strong_trend`：`count_250y >= MA10` 且 `count_250y >= 30`（市场共振向上）
- `local_rotation`：`count_250y` 在 MA10 附近波动，未形成统一趋势
- `weak/choppy`：`count_250y < MA10` 或宽度不足

**为什么动态控制**：
- 强趋势市场应聚焦最强主线，限制会迫使系统买边缘弱势股（拔掉鲜花浇杂草）
- 震荡/弱势市场应分散板块，降低单一主线退潮的回撤
- 比绝对 2 只限制更符合动量交易哲学

**维护策略**：
- 不再需要手动维护 `SECTOR_MAP`。
- `concept_whitelist.sector` 字段保留，但**优先由系统自动计算**；可人工覆盖极少数特殊情况。
- 当 theme_radar 发现新概念时，系统根据其首批成分股的 L1/L2 分布自动归类，无需人工介入。
- 每周人工 review 一次 sector 分布异常的概念（如某个概念 90% 暴露在一个意想不到的板块）。

---

## 四、做完后的效果

### 4.1 前端新增「概念」Tab（独立 overlay 页面）

```
┌─────────────────────────────────────────┐
│ [大盘] [主线] [选股] [大V] [概念覆盖]   │
├─────────────────────────────────────────┤
│ 今日概念强度榜（2026-06-27）            │
│                                         │
│ 1. CPO          强度 87.3  ↑2           │
│ 2. 半导体设备    强度 82.1  ↓1           │
│ 3. 玻璃基板      强度 78.5  NEW          │
│ 4. AI算力        强度 75.2  →            │
│ ...                                     │
└─────────────────────────────────────────┘
```

### 4.2 个股详情新增概念 peers（增量信息）

在选股 modal 里，原有信息不变，仅新增一栏：

```
中际旭创 (300308.SZ)
所属概念：CPO、光模块、AI算力、800G

[CPO] 概念内排名：#2
  1. 新易盛        技术 88  已入选
  2. 中际旭创 ✓    技术 82  已入选
  3. 天孚通信      技术 80  未入选 ⚡
  4. 剑桥科技      技术 78  未入选 ⚡
```

`⚡` 表示「没进入全局 signals，但概念内很强」。用户可据此决定是否纳入自选，系统不自动加入选股池。

### 4.3 选股结果呈现变化（Phase 1 不改选股逻辑）

当前输出：
```
今日 TOP 信号股：A, B, C, D, E
```

新增 overlay 输出：
```
你今日筛出的 25 只股票覆盖了：
- CPO（4只）        概念强度 #1
- 光模块（3只）      概念强度 #2
- 铜缆高速连接（1只） 概念强度 #3  ⚠️ 覆盖不足
- 存储芯片（0只）    概念强度 #4  ❌ 完全遗漏

存储芯片概念内你未选中的强势股：
- 兆易创新（成交额 9.2亿，涨幅 6.8%）
- 江波龙（成交额 5.7亿，涨幅 5.2%）
```

---

## 五、上下游影响与风险

### 5.1 上游影响

#### 影响 1：pipeline.py 增加步骤（独立 overlay 步骤）

在 `scoring_engine.py` 之后**并行或后置**增加：
- Step X：concept_normalizer（**仅在初始化、月度更新或 theme_radar 发现新概念时触发**）
  - 把 DeepSeek 原始分类词归一化到白名单
  - theme_radar 发现新概念后，当日就触发增量归一化，不要等到次日
- Step Y：concept_strength（每日计算概念强度，无 AI 调用，计算成本极低）
  - 覆盖全市场有标签股票，不限于选股池
- Step Z：daily_overlay_report（每日生成选股覆盖度报告）
  - 读取选股池，输出概念覆盖分析

**风险**：管线时间增加。应对：归一化不是每天全量重做；每天只计算强度和覆盖报告。

#### 影响 2：AI API 调用成本（Phase 1 极低）

Phase 1 复用现有 DeepSeek 分类，基本不新增 AI 调用：
- 归一化规则维护：人工 + 简单规则
- 月度增量：只有出现全新概念且无法规则映射时才可能调用 AI

**风险**：成本几乎为零。未来若补充打标，再按 selective 策略控制成本。

#### 影响 3：theme_radar.py 与知识图谱的分工需要明确

`theme_radar.py` 和知识图谱不是替代关系，而是互补关系：

| 维度 | theme_radar.py | 知识图谱 |
|---|---|---|
| 数据源 | 当日 TOP100 强势股 | 全市场股票标签库 |
| 核心能力 | 发现**市场新涌现**的概念 | 展开**已知概念**的内部结构 |
| 输出示例 | 「今天市场在炒 CPO」 | 「CPO 概念包含哪些股，谁最强」 |
| 优势 | 捕捉新题材、新概念 | 挖掘概念内补涨股、隐藏龙头 |

**处理方案**：
- 保留 `theme_radar.py`，作为「概念发现」层
- 知识图谱作为「概念展开」层
- 理想链路：`theme_radar 发现新概念 → 知识图谱补充成分股 → concept_strength 计算排名`

#### 影响 4：macro_scorer.py（Phase 2 再考虑）

现有 `macro_scorer.py` 中的 `_batch_ai_concept_label()` 为信号股临时生成 AI 概念标签。Phase 1 保持原样，避免耦合。

Phase 2 若决定深度融合，可改为：
- 优先从 `stock_concept_tags` 读取持久化标签
- 仅对无标签股票临时调用 AI，并写入表中
- 主线匹配（Embedding）可引入 `concept_strength_daily` 排名做权重补偿

**收益**：减少重复 AI 调用，概念标签成为可复用资产。

### 5.2 下游影响

#### 影响 1：前端需要新增 Tab

新增「概念」Tab 和个股详情中的概念 peers。前端改动量中等。

#### 影响 2：Supabase 新增表

需要同步 `concept_strength_daily` 和 `stock_concept_tags` 到 Supabase。数据量很小，无压力。

#### 影响 3：用户交互习惯（新增而非替换）

用户原有「看选股列表」习惯不变，只是新增一个「概念覆盖」Tab 可选查看。overlay 信息作为参考，不强制改变决策流程。

### 5.3 技术风险

| 风险 | 影响 | 应对 |
|---|---|---|
| AI 标签不准确 | 概念强度、关联分析错误 | 允许用户手动修正；定期抽样检查；MVP 验证准确率 > 80% |
| 白名单冷启动覆盖不足 | 候选股大量无法匹配概念，概念强度榜信息稀疏 | MVP 白名单至少 50-80 个概念；从 theme_radar 过去 20 日聚类结果提取 |
| 模型知识滞后 | 新题材标签缺失 | theme_radar 增量 + 月度全量更新 + 人工修正；Phase 2 再引入 RS 背离检测 |
| 行情背离误触发 | 强势股暂时弱势被误判为概念切换 | MVP 不启用 RS 背离检测；Phase 2 积累分布数据后再设定阈值 |
| 概念别名未合并 | CPO/共封装光学分裂，概念强度失真 | concept_whitelist.aliases 归一化；先手动维护核心映射 |
| 全量打标签耗时 | 首次运行几小时 | 只给 500-1000 只活跃股票打标；MVP 先只打 100-200 只 |
| 加权公式偏差 | 概念强度可能失真 | 成交额 × 置信度归一化；反映真实资金承载力 |
| 板块限制过严 | 强趋势市场错失主线 | 根据 market_radar 宽度动态调整板块上限 |
| 存储膨胀 | 标签库变大 | 实际很小（<20MB），可忽略 |
| 无概念股票丢失 | 冷门股在概念分析中不可见 | 兜底标签「其他/无明确概念」 |

### 5.4 业务风险

| 风险 | 影响 | 应对 |
|---|---|---|
| 过度依赖概念选股 | 可能追涨杀跌 | 保留技术面和风控，概念只是增强 |
| 新题材标签错误 | 推荐错误股票 | 置信度阈值过滤；用户确认 |
| theme_radar → 知识图谱延迟 | 新概念发现次日才出强度榜，错过短线窗口 | theme_radar 发现新概念当日就触发增量打标 + 强度计算 |
| 概念别名未归一化 | CPO/共封装光学被拆成两个概念，强度失真 | 建立 concept_whitelist 白名单，在 aliases 中维护别名映射 |
| 标签知识滞后 | 京东方已炒玻璃基板，标签还是光学 | theme_radar 增量 + 月度全量更新 + 人工修正；Phase 2 引入行情背离检测；远期接入新闻 |
| 系统复杂度上升 | 维护成本增加 | 分阶段实现，先 MVP |

---

## 六、与现有模块的关系

### 6.1 互补关系（非替代）

- **`theme_radar.py` 做概念发现**：从当日强势股中 AI 聚类出市场正在炒作的新主题。
- **知识图谱做概念展开**：给出每个概念的全成分股、强度排名、关联股票。
- **前端展示**：可以同时显示「theme_radar 发现的新兴主题」和「知识图谱计算的概念强度榜」，两者互相验证。

### 6.2 与 V3.9 macro_scorer.py 的集成（Phase 2 可选）

现有代码中，`macro_scorer.py` 已经有一个 `_batch_ai_concept_label()` 函数，每次打分时临时为信号股生成 AI 概念标签，用于主线匹配（Embedding 相似度）。

Phase 1 保持 `macro_scorer.py` 原样。Phase 2 若决定深度融合，可参考以下改造方案：
1. 新建 `src/ai/concept_tagger.py`，作为**独立维护的全市场概念标签层**
2. `macro_scorer.py` 中的 `_batch_ai_concept_label()` 改为：
   - 优先从 `stock_concept_tags` 表读取标签
   - 如果表中没有（如新信号股），再临时调用 AI 打标签并写入表中
3. `scoring_engine.py` 的宏观维度（S_macro）主线匹配可以引入 `concept_strength_daily`：
   - 如果股票命中的概念在当日排名前 3，给予额外权重补偿

**收益**：
- 避免每次打分都重复调用 AI 生成标签，节省 API 成本
- 概念标签从「临时计算」升级为「持久资产」
- 宏观打分能利用概念强度的全局排名信息

### 6.3 增强关系（Phase 2 可选）

- **增强 `scoring_engine.py`**：选股时可以加入「概念内相对排名」因子。
- **增强 `tracker_engine.py`**：tracker 信号可以结合概念强度做过滤。
- **增强前端**：选股详情和概念 Tab 提供更多上下文。

**Phase 1 不启用以上增强**，只做只读 overlay。

### 6.4 独立关系

- 不影响 `scan_market.py` 的基础筛选逻辑。
- 不影响 `market_radar.py` 的大盘趋势判断。
- 不影响 `xueqiu_adapter.py`、`feishu_adapter.py` 等信息源。

---

## 七、实施路径建议

### Phase 1：MVP Overlay（1-2 周）

**目标**：在不改动现有选股系统的前提下，验证「概念覆盖度分析」是否有价值。

**范围**：先覆盖近 30 日进入过 `signals` 或 `theme_radar` 的股票（约 200-500 只），不求全市场。

MVP 步骤：
1. 从东财下载最新 3 层行业表，初始化 `stock_industries`（L1/L2/L3）。
2. 初始化 `concept_whitelist`：维护 **50-80 个核心 L4 概念**。来源：
   - 手动整理当前市场主流概念（CPO、光模块、AI算力、半导体设备、玻璃基板等）
   - 从 `theme_radar.py` 过去 20 个交易日的聚类结果中提取高频主题
   - 避免白名单过窄导致大量候选股无法匹配
3. 实现 `concept_normalizer.py`：
   - 读取现有 DeepSeek 对个股的分类结果
   - 用规则 + 白名单 aliases 把原始说法归一化到标准概念
   - 对无法归一化的词，人工补充 aliases 或白名单
4. 建 `stock_concept_tags` 表和 `concept_whitelist` 表。
5. 建 `concept_strength_daily` 表。
6. 跑 5-10 个交易日，每天盘后计算 **L4 概念强度**（无 AI，覆盖全市场有标签股票）。
7. 实现 `daily_overlay_report.py`：
   - 读取当日选股池（20+ 只股票）
   - 输出：选股覆盖的概念、概念强度排名、覆盖不足/遗漏的强概念、同概念未选中强势股
8. 用命令行/CSV/简单前端输出 overlay 报告，肉眼验证：
   - CPO、半导体、AI 算力等主流概念是否排名合理
   - 你筛出的股票是否被正确归类
   - 系统提示的"遗漏强势股"是否真的值得关注
9. **不急着做精美前端**，先验证核心假设。
10. 可选：当 `theme_radar.py` 发现新概念时，先加白名单，再补充 aliases，测试增量维护流程。

**MVP 退出标准**：
- 归一化准确率 > 80%（人工抽查 50 只 DeepSeek 原始分类）
- 概念强度排名符合市场直觉（抽查 5 个概念 × 5 天）
- overlay 报告的"遗漏强势股"中，有显著比例确实值得跟踪（人工评估）
- 每日 concept_strength + overlay 计算耗时 < 1 分钟

四个指标都通过，再进入 Phase 2。

### Phase 2：关联分析（1 周，可选）

1. 实现 `find_peer_stocks()`
2. 在个股详情展示概念 peers
3. 支持按概念筛选 signals（不改变选股池，只改变展示）

### Phase 3：选股优化（2-4 周，仅在 Phase 1 验证有效后）

1. 增加「概念内相对排名」因子到 `scoring_engine.py`
2. 增加「大板块集中度控制」（单板块最多 2 只）
3. A/B 测试：对比原选股 vs 加入概念因子后的选股效果
4. 根据 A/B 结果决定是否启用

### Phase 4：扩展覆盖（持续）

1. 逐步扩展到全市场 5300 只股票
2. 建立标签更新机制
3. 引入新闻/公告增强标签时效性（远期）

---

## 八、替代方案

### 方案 B：只用 Tushare 概念数据

Tushare 有 `concept` 接口，可以直接获取股票-概念关系。

**优点**：免费、结构化、无需 AI  
**缺点**：概念覆盖不全、更新慢、可能不准

### 方案 C：人工维护标签库

由用户手动标注股票概念。

**优点**：最准确  
**缺点**：工作量巨大，不可扩展

### 方案 D：保持现状

继续用 `theme_radar.py` 做主题发现，不做全市场标签库。

**优点**：最简单  
**缺点**：无法实现概念内选股和关联分析

---

## 九、结论与建议

### 9.1 是否值得做？

**值得做。**

这是 AlphaRadar 从「单点选股工具」进化成「市场结构分析工具」的关键一步。它能解决当前选股粗糙、概念分析缺失的核心问题。

### 9.2 先做哪个？

建议先做 **Phase 1 MVP Overlay**：
- 不改动现有 `theme_radar.py` / `scoring_engine.py` / 粗筛逻辑
- 复用 DeepSeek 现有分类，只做概念归一化
- 给每日选股结果生成概念覆盖度报告
- 验证 overlay 信息是否有价值

如果 MVP 效果好，再考虑 Phase 2/3 的关联分析和选股优化。

### 9.3 最大风险是什么？

Phase 1 的最大风险是 **概念归一化质量**。

如果 DeepSeek 的原始分类无法稳定映射到白名单（比如同一个概念有 5 种说法），或者白名单覆盖不足，overlay 报告就会失真。所以 Phase 1 重点验证归一化准确率，而不是重新训练 AI 打标。

### 9.4 V3.4 相对 V3.3 的关键改进

| 改进项 | V3.3 | V3.4 |
|---|---|---|
| 层级定义 | L1/L2 行业 + L3 概念（3 层混合） | **L1/L2/L3 行业 + L4 概念（3+1 正交双轨）** |
| 行业表来源 | 东财 L1/L2，L2 可自定义（如工业金属） | **东财 L1/L2/L3 三级标准分类**，几乎不做自定义 |
| 概念白名单层级 | 维护 L3 概念 | 只维护 **L4 资金叙事概念** |
| 概念强度计算 | 白名单概念参与计算 | **仅 L4 概念参与计算**；L1-L3 作为过滤器 |
| AI 打标输入 | 只传 `industry` | 传入 `industry_l1/l2/l3`，用 L3 做基本面锚点 |
| Peer 发现 | 纯 L3 概念共享 | **L4 共享（80%）+ L3 主营共享（20%）** |
| 板块集中度 | 手动维护 `SECTOR_MAP` | **由成分股 L1/L2 分布自动计算**，无需手动映射 |
| 行业→概念桥接 | 未明确 | 新增 `industry_to_concept` 规则映射层 |
| 概念层 aliases | 用于 AI 归一化 | 继续用于 AI 归一化，并承担 L3→L4 同名映射 |
| 背离兜底阈值 | 固定 3% | **ATR 动态阈值**（`1.5 * ATR20 / close`，最低 1.5%） |
| Peer 双轨权重 | 80/20 直觉值 | **MVP 人工校准**，目标 Precision@5 ≥ 70% |
| 行情背离重标 | MVP 阶段启用 2σ 触发器 | **MVP 不启用**，Phase 2 积累 RS 分布后再定阈值 |
| 批量 Prompt | 未讨论 | **MVP 做 A/B 测试**，5 只/批 vs 单只，准确率下降 < 5% 才采用 |

### 9.5 V3.5 相对 V3.4 的关键改进

| 改进项 | V3.4 | V3.5 |
|---|---|---|
| 与现有系统关系 | 知识图谱将重构选股逻辑 | **知识图谱作为增量 overlay，现有选股系统完全保留** |
| AI 标签来源 | 重新调用 AI 给股票打 L4 标签 | **优先复用现有 DeepSeek 分类，只做归一化** |
| 每日管线 | 打标 + 强度计算 + peer 预计算 | **归一化（低频）+ 强度计算 + 选股覆盖度报告** |
| Phase 1 输出 | 概念强度榜 + 概念内选股 | **概念强度榜 + 选股结果覆盖度分析 + 遗漏强势股提示** |
| 耦合程度 | 较深（改造 scoring_engine / macro_scorer） | **极松耦合**（只读取选股池 ts_code，不写回） |
| 前端改动 | 替换/增强选股 Tab | **新增独立「概念覆盖」Tab，原选股页面不变** |
| 风险控制 | 标签质量影响选股 | **标签质量只影响 overlay 报告，不影响主链路** |

### 9.6 当前状态

经过与用户确认，V3.5 在 V3.4 的 3+1 正交双轨模型基础上，进一步明确了**增量 overlay** 的实施路径：

1. **现有系统完全保留**：`theme_radar.py`、DeepSeek 个股分类、粗筛打分继续运行，不被替换。
2. **复用现有分类降低成本**：Phase 1 不再重新调用 AI 打标，只做 DeepSeek 分类结果的归一化。
3. **松耦合架构**：知识图谱只读取选股池，输出覆盖度报告，不写回 `signals` 或修改选股逻辑。
4. **风险隔离**：即使 overlay 信息不准，也不会影响已验证的选股主链路。
5. **效果可验证**：Phase 1 即可通过"你筛出的股票覆盖了哪些强概念、遗漏了哪些强势股"来快速判断价值。

建议进入 **Phase 1 MVP Overlay 实现**，先验证概念归一化和选股覆盖度报告的价值。

---

## 十、需要评审的问题

1. **MVP 范围**：先覆盖 200-500 只近期 signals / theme_radar 成分股，是否合适？
2. **东财行业表**：是否直接采用东财 L1/L2/L3 原表，仅保留极少数事实性修正？
3. **L3→L4 规则映射**：哪些 L3 值需要自动映射到 L4 概念？无效 L3（如 `其他专用设备`）如何过滤？
4. **归一化策略**：规则映射 + 白名单 aliases 能否覆盖 80% 以上的 DeepSeek 原始分类？剩余无法归一化的如何处理？
5. **AI 标签模型**：Phase 1 不复用 AI，若后续补充打标，DeepSeek / Kimi 哪个更适合？用什么指标量化评估？
6. **概念白名单冷启动**：首期 50-80 个核心概念是否足够？如何从 theme_radar 历史聚类结果自动提取？
7. **标签更新频率**：
   - 初始化 + 月度全量 + theme_radar 增量，是否足够？
   - Phase 2 是否加入行情背离检测触发重标？（Phase 1 不启用）
8. **concept_strength 加权**：成交额 × 置信度归一化加权，是否比 rank 加权更合理？是否应限定只计算有标签且成交额活跃的股票？
9. **主导概念简化**：MVP 用「当日概念强度最高 + ATR 动态背离兜底」是否够用？何时切换到更复杂的相对收益/相关系数规则？
10. **Peer 双轨权重**：L4 共享 80% + L3 主营共享 20% 的权重是否合理？Phase 1 是否需要先做 peer，还是只做覆盖度报告？
11. **theme_radar 协同**：theme_radar 发现新概念后，如何快速加入白名单并补充 aliases，当日即可参与 overlay？
12. **集中度控制**：根据 market_radar 宽度动态调整板块上限（强趋势不限，震荡限 2-4 只），是否合理？（Phase 2）
13. **板块自动映射**：用成分股 L1/L2 分布自动计算概念 sector，单一 L1 暴露超过多少比例才触发限制（60%？70%？）？（Phase 2）
14. **兜底标签**：「其他/无明确概念」不参与 concept_strength 计算，只用于 peer 查询兜底，是否合理？
15. **V3.9 集成**：Phase 2 再考虑 `concept_tagger.py` 替代 `macro_scorer.py` 中的临时标签生成，是否可行？
16. **前端优先级**：Phase 1 只做命令行/CSV/简单表格验证，是否接受暂时不做精美前端？
17. **新闻增强**：当前是否值得投入接入新闻源，还是先靠 theme_radar 增量 + 月度全量 + 人工修正解决时效性？

---

## 十一、相关文件

- `src/ai/concept_normalizer.py`（新建：DeepSeek 原始分类 → 标准白名单）
- `src/ai/industry_to_concept.py`（新建：L3→L4 规则映射，Phase 1 可选）
- `src/ai/concept_tagger.py`（新建：Phase 2 如需补充打标时使用）
- `src/engine/concept_strength.py`（新建：每日计算 L4 概念强度）
- `src/overlay/daily_overlay_report.py`（新建：生成选股覆盖度报告）
- `src/core/db.py`（新增 `concept_whitelist` 表；`stock_concept_tags`、`stock_industries` 已存在）
- `scripts/pipeline.py`（新增独立 overlay 步骤，与主链路解耦）
- `scripts/sync_to_supabase.py`（新增同步概念强度和覆盖报告）
- `frontend/index.html`（新增独立「概念覆盖」Tab）
- `theme_radar.py`（完全保留，作为概念发现输入源）
- `scoring_engine.py`（Phase 1 完全不改，Phase 2 可选增强）
- `macro_scorer.py`（Phase 1 完全不改，Phase 2 可选复用持久化标签）
