# AlphaRadar V3.13 简化方案审核报告

> 日期：2026-07-03  
> 审核对象：`docs/AlphaRadar_V3.13_简化方案_跳过三维打分与AI看图_20260702.md`  
> 结论：**总体方向正确，但存在 4 个关键问题必须修正后才能实施**

---

## 一、总体判断

### 1.1 方案方向

**赞同实施。**

基于 2026-06-11 ~ 2026-07-01 回测和 2026-07-01 真实 Tournament 交叉验证，以下结论成立：

| 模块 | 结论 |
|------|------|
| 技术分 | 标准差 9.15，无法区分好坏 |
| 宏观分 | 高分样本极少，不稳定 |
| AI 看图单图评分 | 5/5 争议股全部 92~95 分，失效 |
| AI 看图 Tournament | 中段排名对分组敏感，三美股从 A 跌到 C，不可靠 |
| 情绪二元提及 | 有提及 T+1 胜率 54.5% vs 无提及 42.0%，有效 |
| 突破初筛 + 成交额 | 本身就是主要 Alpha 来源 |

**因此，默认跳过三维打分和 AI 看图是合理决策。**

### 1.2 实施前提

必须在实施前修正以下问题：

1. `sentiment_score` / `mention_count` / `tech_score` / `macro_score` 等列在 SQLite 和 Supabase 中**不存在**
2. `sentiment_only.py` 的数据写入结构必须对齐现有 schema
3. 默认排序在 `amount` 和 `pct_chg` 之间摇摆，需确定
4. 总分列新旧不一致的处理方案需明确

---

## 二、关键问题（必须修正）

### 问题 1：Schema 与方案文档不匹配 ⚠️ 严重

#### 现状

当前 SQLite `signals` 表实际列：

```
total_score          REAL / 0
scoring_json         TEXT / '{}'
private_sentiment    TEXT / ''
matched_essays       TEXT / NULL
visual_score         TEXT / ''
```

**不存在以下列**：

- `sentiment_score`
- `mention_count`
- `tech_score`
- `macro_score`

Supabase  schema（`config/supabase_schema.sql`）同样没有这些列。

#### 影响

方案文档 3.2.1 节要求 `sentiment_only.py` 更新 `sentiment_score` 和 `mention_count`，会导致 SQL 报错。

#### 修正建议

`sentiment_only.py` 应写入的字段与现有 `src/engine/scoring_engine.py` 保持一致：

```python
UPDATE signals SET
    scoring_json = ?,       # 包含 sentiment 相关结构
    private_sentiment = ?,  # AI 摘要文本
    matched_essays = ?      # 关联小作文 JSON
WHERE ts_code = ? AND date = ?
```

`total_score` 在新信号中应为 0 或 NULL（因为不打分）。

---

### 问题 2：`sentiment_only.py` 的 `scoring_json` 结构未定义 ⚠️ 严重

#### 现状

`scoring_engine.py` 写入的 `scoring_json` 结构如下（示例，2026-07-01 广发证券）：

```json
{
  "ts_code": "000776.SZ",
  "stock_name": "广发证券",
  "trade_date": "20260701",
  "sentiment_summary": "...",
  "matched_essays": [...],
  "recent_matched_essays": [...],
  "scoring_engine": {
    "scores": {
      "total_score": 42,
      "tech_score": ...,
      "macro_score": ...,
      "sentiment_score": ...
    },
    "structural_reasons": {...},
    "sentiment_breakdown": [...]
  }
}
```

前端在多处 `JSON.parse(s.scoring_json).scoring_engine.scores` 读取分数。

#### 影响

如果 `sentiment_only.py` 写入的 JSON 结构与 `scoring_engine.py` 不一致，前端解析可能失败或显示异常。

#### 修正建议

`sentiment_only.py` 写入的 `scoring_json` 应保持相同顶层结构，但 `scoring_engine.scores` 中：

- `total_score` = 0
- `tech_score` = 0 或 NULL
- `macro_score` = 0 或 NULL
- `sentiment_score` = 实际情绪分（0/25/50/75/100）

同时保留：

- `sentiment_summary`
- `matched_essays`
- `recent_matched_essays`
- `sentiment_breakdown`（可选）

这样前端 `JSON.parse` 不会报错，隐藏分析 Tab 后也不会展示错误分数。

---

### 问题 3：默认排序未最终确定 ⚠️ 中等

#### 现状

方案文档中：

- 第 2 节目标 6："默认排序从 `total_score` 改为 **`amount` 成交额降序**"
- 第 4.2 节标题："默认排序改为成交额降序"
- 第 6 节风险表："前端排序改 pct_chg 后体验差"（暗示备选 pct_chg）

#### 影响

实施时容易产生分歧，且 `amount` 和 `pct_chg` 的体验差异较大：

| 排序 | 优点 | 缺点 |
|------|------|------|
| `amount` 成交额 | 大资金参与度高，流动性好 | 大盘股永远在前 |
| `pct_chg` 涨幅 | 直观，涨停在前 | 波动大，小盘股主导 |

#### 修正建议

**确定按 `amount` 成交额降序**，理由：

1. 回测显示成交额与后续收益虽无强相关，但大体量票更稳健
2. `pct_chg` 会把涨停小票顶在前面，反而干扰判断
3. 用户点击个股进入 K 线后，仍可看到涨幅

文档中应删除所有 `pct_chg` 相关表述，避免歧义。

---

### 问题 4：总分列新旧数据不一致 ⚠️ 中等

#### 现状

方案文档 4.1 节建议**保留总分列**，隐藏技术/宏观/情绪三列。

历史信号有 `total_score`（如 42、55、68），新信号 `total_score` = 0。

#### 影响

混排时会出现：

| 日期 | 股票 | 总分 |
|------|------|------|
| 2026-06-30 | 某股 | 58 |
| 2026-07-01 | 某股 | 0 |
| 2026-07-01 | 另一股 | 0 |

用户会问："为什么新信号总分为 0？是不是系统坏了？"

#### 修正建议

两个方案：

**方案 A：一并隐藏总分列（推荐）**

既然默认不打分，总分列对新信号无意义。旧信号的分数也无参考价值（已被证明无 Alpha）。

前端表头改为：代码、名称、涨幅、行业。

**方案 B：保留但加提示**

保留总分列，但在新信号行显示 "—" 或 "N/A"，并添加 tooltip："V3.13 起默认不再计算三维总分"。

此方案实现复杂，且 still 会让用户困惑。

**建议采用方案 A：彻底隐藏总分列。**

---

## 三、中低风险问题

### 3.1 前端 still 多处引用 `scoring_json`

即使隐藏分析 Tab 和三列，前端仍可能在以下地方读取 `scoring_json`：

- 详情展开行（line ~1714）
- 聊天上下文（line ~2889）
- K 线弹窗总分展示（line ~2463，在分析 Tab 内）

**影响**：隐藏分析 Tab 后，line 2463 自然失效；但详情展开行和聊天上下文仍需处理。

**建议**：
- 详情展开行移除 `sentiment_score` 展示，仅保留 `private_sentiment` 文本
- 聊天上下文继续传递 `scoring_json`，但后端对话代理不依赖分数

### 3.2 `filterScore` 筛选器清理不完整

方案建议隐藏或改为涨幅筛选。但如果仅隐藏 DOM 而不清理 JS，`signalFilterState.minScore` 等逻辑仍在，只是用户看不到 slider。

**建议**：彻底删除 `filterScore` 相关 DOM 和 JS，避免残留状态。

### 3.3 K 线弹窗默认 Tab

隐藏"分析" Tab 后，默认应切换到"研报" Tab。但如果某股票没有小作文，`tab-essay` 内容为空，用户体验差。

**建议**：
- 默认切换到"研报" Tab
- 如 `private_sentiment` 为空且 `matched_essays` 为空，再切换到"对话" Tab
- 或简单默认"对话" Tab（因为对话永远可用）

### 3.4 测试文件文案与方案冲突

`tests/test_v3_engine.py` 结尾打印：

```
[DONE] 全部 6 个测试通过！V3.0 三维打分引擎各模块运行正常。
```

这与 V3.13 "默认跳过三维打分" 的表述冲突，但不会导致测试失败。

**建议**：更新文案为"三维打分引擎模块仍可被显式调用"。

### 3.5 `FEATURE_REGISTRY.md` 需要同步更新

该文档将 scoring_engine / visual_scorer 描述为核心功能。V3.13 实施后，应改为：

- scoring_engine：保留但默认不调用
- visual_scorer：保留但默认不调用
- 新增 sentiment_only：默认调用

### 3.6 AGENTS.md 的 SACRED 声明

AGENTS.md 第 5.3 节："SACRED 区域禁止改动：RS 公式、三维权重、共振乘数、数据源"。

本方案不改动这些公式，只是跳过调用，不违反 SACRED。

但方案 9 节提到"2-4 周后删除 scoring_engine/visual_scorer 调用及相关测试"，若真正删除代码则需谨慎。

**建议**：只跳过调用，不删除代码，避免触及 SACRED。

### 3.7 中文编码问题

2026-07-01 运行中观察到 `private_sentiment` 和 `visual_score` 字段在终端显示为乱码（如 `���߶�ͷ`）。

**需确认**：数据库中实际存储是否为 UTF-8，前端读取是否正常。

如果数据库正确但终端乱码，只是 Windows Git Bash 显示问题；如果数据库本身乱码，则必须先修复编码。

---

## 四、上下游影响分析

### 4.1 上游（数据生产层）

| 模块 | 影响 | 备注 |
|------|------|------|
| `scan_market.py` | 无 | 继续产生基础信号 |
| `market_radar.py` | 无 | 大盘红绿灯保留 |
| `theme_radar.py` | 无 | 主线雷达保留 |
| Feishu/Xueqiu 爬虫 | 无 | 小作文和雪球动态继续抓取 |

### 4.2 中游（管线编排层）

| 模块 | 影响 | 备注 |
|------|------|------|
| `pipeline.py` | **大** | 默认跳过 scoring/visual，插入 sentiment_only |
| `sentiment_only.py` | **新增** | 需要实现 |
| `tracker_engine.py` | 无 | 不依赖 total_score |
| `sync_to_supabase.py` | 小 | 空值同步无问题 |

### 4.3 下游（消费展示层）

| 模块 | 影响 | 备注 |
|------|------|------|
| `frontend/index.html` | **大** | 隐藏列、隐藏 Tab、改排序 |
| 对话代理后端 | 小 | 接收的 scoring_json 内容变少 |
| 用户 | 中 | 界面更简洁，但失去总分筛选 |

---

## 五、风险与缓解

| 风险 | 可能性 | 影响 | 缓解 |
|------|--------|------|------|
| `sentiment_only.py` 写入不存在列导致报错 | 高 | 管线失败 | 按本报告修正字段列表 |
| 新信号 total_score=0 与用户预期冲突 | 高 | 用户困惑 | 一并隐藏总分列 |
| 旧参数 `--skip-scoring` 失效或报错 | 中 | 外部调度脚本故障 | 保留旧参数作为 no-op |
| 前端排序改 `amount` 后体验差 | 中 | 大盘股霸榜 | 观察一周，必要时切 `pct_chg` |
| 小作文摘要生成失败 | 中 | private_sentiment 为空 | 失败不阻塞，回退到原始列表 |
| 前端聊天上下文缺少分数 | 低 | 对话代理回答质量微降 | 对话代理本就不应依赖分数 |
| 回滚需求 | 低 | 需恢复旧行为 | 5 分钟内可回滚 |

---

## 六、修正后的实施步骤

### Step 1：修正方案文档

1. 删除所有对 `sentiment_score` / `mention_count` / `tech_score` / `macro_score` 列的引用
2. 明确 `sentiment_only.py` 写入 `scoring_json` + `private_sentiment` + `matched_essays`
3. 确定默认排序为 `amount`，删除 `pct_chg` 表述
4. 确定隐藏总分列

### Step 2：实现 `scripts/sentiment_only.py`

参考 `src/engine/scoring_engine.py` 的情绪计算逻辑，但不调用 tech/macro/visual。

输出字段：

```python
{
    "scoring_json": {
        "ts_code": "...",
        "stock_name": "...",
        "trade_date": "...",
        "sentiment_summary": "...",
        "matched_essays": [...],
        "recent_matched_essays": [...],
        "scoring_engine": {
            "scores": {
                "total_score": 0,
                "tech_score": 0,
                "macro_score": 0,
                "sentiment_score": 0/25/50/75/100
            },
            "sentiment_breakdown": [...]
        }
    },
    "private_sentiment": "...",
    "matched_essays": "...",
    "total_score": 0
}
```

### Step 3：修改 `scripts/pipeline.py`

1. `skip_scoring` / `skip_visual` 默认 True
2. 新增 `--run-scoring` / `--run-visual` 参数
3. 在 theme_radar 后插入 `sentiment_only.py` 调用
4. `_fill_pipeline_gaps()` 继承新默认

### Step 4：修改 `frontend/index.html`

1. 删除表头/表体的 技术/宏观/情绪/总分 列
2. 调整 `colspan`
3. 默认排序改 `amount`
4. 删除 `filterScore` 及其 JS
5. 隐藏"分析" Tab，默认"研报" Tab
6. 详情展开行仅展示 `private_sentiment`

### Step 5：文档同步

1. 更新 `docs/FEATURE_REGISTRY.md`
2. 更新 `tests/test_v3_engine.py` 结尾文案
3. 如有必要，更新 `AGENTS.md`（本方案不违反 SACRED，可不更新）

### Step 6：测试与部署

1. 本地跑 `python scripts/sentiment_only.py 20260702`
2. 本地跑 `python scripts/pipeline.py 20260702 --skip-preflight`
3. 跑 `python tests/smoke_test.py`
4. 前端本地预览验证
5. Push → 跑完整管线 → 部署 Vercel

---

## 七、回滚方案

若新方案效果不佳，5 分钟内回滚：

1. `scripts/pipeline.py` 改回：
   ```python
   skip_scoring = "--skip-scoring" in args
   skip_visual = "--skip-visual" in args
   ```
2. `frontend/index.html` 恢复被注释的列和 Tab
3. 前端排序改回 `total_score`

---

## 八、最终建议

1. **立即修正方案文档中的 4 个关键问题**（schema、sentiment_only 结构、默认排序、总分列）
2. **按修正后的方案实施**，不要引入 AI Tournament（已验证不可靠）
3. **保留所有 scoring/visual 代码**，仅跳过调用，便于回滚和未来实验
4. **实施后用 1~2 个交易日观察用户反馈**，再决定是否进一步隐藏更多字段
