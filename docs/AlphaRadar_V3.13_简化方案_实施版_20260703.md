# AlphaRadar V3.13 简化方案（实施版）

> 状态：待实施  
> 日期：2026-07-03  
> 背景：基于 2026-06-11 ~ 2026-07-01 回测、5 只争议案例诊断、2026-07-01 真实 Tournament 交叉验证结论  
> 上一版：`docs/AlphaRadar_V3.13_简化方案_跳过三维打分与AI看图_20260702.md`

---

## 一、核心决策

### 1.1 已验证结论

| 模块 | 结论 |
|------|------|
| 技术分（0-100） | 标准差仅 9.15，无选股 Alpha |
| 宏观分 | 高分样本极少，不稳定 |
| AI 看图单图评分 | 5/5 争议股全部 92~95 分，失效 |
| AI 看图 Tournament | 中段排名对分组极度敏感，不可靠 |
| 小作文情绪数字分 | 0/25/50/75/100 阶梯无单调关系，不需要 |
| 小作文内容展示 | 有/无提及 + 摘要，对用户有价值 |
| 突破初筛 + 成交额 | 是主要 Alpha 来源 |

### 1.2 简化原则

- **默认跳过**：三维打分（技术/宏观/情绪融合）和 AI 看图
- **保留展示**：小作文列表和摘要（详情/K 线弹窗不变）
- **保留模块**：所有原代码不删除，仅改变 pipeline 默认调用
- **不动 Tracker**：`tracker_engine.py` 完全不改

---

## 二、数据字段约定

### 2.1 SQLite / Supabase 实际 Schema

当前 `signals` 表只有以下相关字段：

```
total_score          REAL DEFAULT 0
scoring_json         TEXT DEFAULT '{}'
private_sentiment    TEXT DEFAULT ''
matched_essays       TEXT DEFAULT NULL
visual_score         TEXT DEFAULT ''
```

**不存在** `sentiment_score`、`mention_count`、`tech_score`、`macro_score` 列。

### 2.2 新信号字段值

| 字段 | 新信号值 | 说明 |
|------|---------|------|
| `total_score` | 0 | 不打总分 |
| `scoring_json` | 仅含 sentiment 结构 | 见 2.3 |
| `private_sentiment` | AI 摘要文本或空 | 7 日内有提及则生成摘要 |
| `matched_essays` | JSON 数组 | 近 7 日 + 历史关联小作文 |
| `visual_score` | 空字符串 | 不看图 |
| `ai_reason` | 空 | scoring_engine 不跑 |
| `financial_alert` | 空 | scoring_engine 不跑 |

### 2.3 `scoring_json` 结构

`scripts/sentiment_only.py` 写入的 JSON 必须保持与 `scoring_engine.py` 兼容的顶层结构：

```json
{
  "ts_code": "000776.SZ",
  "stock_name": "广发证券",
  "trade_date": "20260701",
  "sentiment_summary": "券商板块异动，广发证券等领涨...",
  "matched_essays": [...],
  "recent_matched_essays": [...],
  "scoring_engine": {
    "scores": {
      "total_score": 0,
      "tech_score": 0,
      "macro_score": 0,
      "sentiment_score": 0
    },
    "structural_reasons": {
      "sentiment_reason": "近7日捕捉到N篇独立私域发酵。核心逻辑：【...】"
    },
    "sentiment_breakdown": [...]
  }
}
```

**注意**：`sentiment_score` 固定为 0，前端不展示数字分。

---

## 三、后端改动

### 3.1 `scripts/pipeline.py`

#### 默认值反转

```python
# 当前
skip_scoring = "--skip-scoring" in args or "--skip-master" in args
skip_visual = "--skip-visual" in args

# 改为
skip_scoring = "--run-scoring" not in args
skip_visual = "--run-visual" not in args

# 旧参数保留兼容（no-op）
# --skip-scoring / --skip-master / --skip-visual 仍可传入，不报错
```

#### `run_pipeline()` 函数签名

```python
def run_pipeline(
    date=None,
    skip_feishu=False,
    skip_xueqiu=False,
    skip_radar=False,
    skip_theme=False,
    skip_scoring=True,      # 改为默认 True
    skip_visual=True,       # 改为默认 True
    skip_tracker=False,
    skip_sync=False,
    skip_chat=True,
    skip_preflight=False,
    skip_backfill=False,
    backfill_days=None,
    visual_model="auto",
    visual_fallback=True,
    scan_limit=0,
    since_hours=None,
):
```

#### 步骤顺序

```
Step 1: scan_market.py
Step 2: feishu / xueqiu / xueqiu_summary
Step 3: market_radar.py
Step 4: theme_radar.py
Step 5: sentiment_only.py              # 新增
Step 5b: scoring_engine.py             # 默认跳过，--run-scoring 执行
Step 5c: visual_scorer.py              # 默认跳过，--run-visual 执行
Step 5d: tracker_engine.py             # 不动
Step 6: sync_to_supabase.py
```

#### 缺口补跑

`_fill_pipeline_gaps()` 中 `skip_scoring=True, skip_visual=True` 作为新默认。

### 3.2 新增 `scripts/sentiment_only.py`

#### 职责

1. 从 `signals` 表读取当日信号
2. 调用 `src/engine/sentiment_scorer.py` 的 `batch_compute_sentiment()` 匹配小作文
3. 生成 `private_sentiment` 摘要（LLM，失败则空）
4. 写入：
   - `scoring_json`（仅 sentiment 相关结构，total/tech/macro=0，sentiment_score=0）
   - `private_sentiment`
   - `matched_essays`
   - `total_score = 0`

#### 不做的

- 不计算技术分、宏观分
- 不给情绪打 0/25/50/75/100 数字分
- 不调用 visual_scorer
- 不改动 tracker 相关字段

#### 失败处理

- 小作文匹配失败：记录 error，该信号 sentiment 字段留空
- LLM 摘要失败：`private_sentiment` 留空，但 `matched_essays` 仍写入
- 整体失败不阻塞管线

### 3.3 不改动模块

| 模块 | 说明 |
|------|------|
| `scripts/scan_market.py` | 粗筛逻辑不变 |
| `src/radar/market_radar.py` | 大盘红绿灯不变 |
| `src/radar/theme_radar.py` | 主线聚类不变 |
| `scripts/tracker_engine.py` | **完全不动** |
| `scripts/sync_to_supabase.py` | 空值同步无问题 |
| `src/engine/scoring_engine.py` | 保留代码 |
| `scripts/visual_scorer.py` | 保留代码 |
| `src/engine/sentiment_scorer.py` | 被 sentiment_only 复用 |

---

## 四、前端改动

### 4.1 信号池表格

#### 表头

原表头（8 列）：代码、名称、涨幅、**总分**、**技术**、**宏观**、**情绪**、行业

新表头（4 列）：代码、名称、涨幅、行业

#### 表体

删除总分、技术、宏观、情绪 4 个 `<td>` 及其相关解析代码（`scores`, `tech`, `macro`, `sent`, `isResonance`, `heatClass` 等）。

#### colspan 调整

- 空状态行：`colspan="8"` → `colspan="4"`
- 展开详情行：`colspan="8"` → `colspan="4"`

### 4.2 默认排序

**确定按 `amount` 成交额降序**。

修改位置：
- Supabase 查询（~956 行）
- 前端二次排序（~1699 行）
- 滑动列表排序（~2148 行）

```javascript
.order('amount', { ascending: false })
```

### 4.3 删除"总分 ≥"筛选器

彻底删除：
- DOM：`filterScore` slider + label
- JS：`signalFilterState.minScore`、filter 逻辑、事件监听

### 4.4 K 线模态框

#### 隐藏"分析" Tab

删除或注释：
- `tabBtnAi` 按钮
- `tab-ai` 内容区
- `switchTab('ai')` 默认调用

#### 默认激活 Tab

改为 `switchTab('essay')`。如 essay 内容为空，可回退到 `switchTab('chat')`。

#### 对话 Tab 文案

```html
<p class="text-xs text-slate-600">AI 将基于行情数据、研报与小作文多轮分析</p>
```

### 4.5 详情展开行

**保留小作文展示，不展示情绪数字分**。

原逻辑（展示 `sentiment_score` + 摘要）：

```javascript
${(scores.sentiment_score || 0) > 0 ? 'Agent D · 近7日私域摘要' : 'Agent D · 历史私域摘要（参考）'}
```

改为仅判断是否有 `private_sentiment` 或 `matched_essays`：

```javascript
${privateSentiment ? 'Agent D · 私域摘要' : matchedEssays.length ? 'Agent D · 历史私域摘要（参考）' : '暂无小作文'}
```

### 4.6 不改动

- Tracker 相关 UI 不变
- 主线/行业展示不变
- 聊天上下文 still 传递 `scoring_json`

---

## 五、实施步骤

### Step 1：创建 `scripts/sentiment_only.py`

1. 复用 `src/engine/sentiment_scorer.py`
2. 生成符合 2.3 节结构的 `scoring_json`
3. 本地测试：`python scripts/sentiment_only.py 20260702`
4. 验证 SQLite 中 `private_sentiment`、`matched_essays`、`scoring_json` 正确写入

### Step 2：修改 `scripts/pipeline.py`

1. 反转 `skip_scoring` / `skip_visual` 默认值
2. 新增 `--run-scoring` / `--run-visual` 参数
3. 插入 `sentiment_only.py` 调用
4. 本地测试：`python scripts/pipeline.py 20260702 --skip-preflight`
5. 确认 scoring/visual 未执行，sentiment_only 已执行

### Step 3：修改 `frontend/index.html`

1. 删除 4 列表头/表体
2. 调整 `colspan`
3. 默认排序改 `amount`
4. 删除 `filterScore` 及其 JS
5. 隐藏"分析" Tab，默认"研报" Tab
6. 详情展开行改为仅展示摘要，不展示数字分
7. 本地浏览器验证

### Step 4：文档与测试

1. 更新 `docs/FEATURE_REGISTRY.md`
2. 更新 `tests/test_v3_engine.py` 结尾文案
3. 跑 `python tests/smoke_test.py`
4. 跑 `python scripts/preflight.py 20260702`

### Step 5：部署

1. Push 到 GitHub
2. 跑完整管线：`python scripts/pipeline.py 20260702`
3. 同步 Supabase：`python scripts/sync_to_supabase.py 20260702`
4. 部署 Vercel 前端
5. 线上验证

---

## 六、回滚方案

若效果不佳，5 分钟内回滚：

1. `scripts/pipeline.py` 改回：
   ```python
   skip_scoring = "--skip-scoring" in args
   skip_visual = "--skip-visual" in args
   ```
2. `frontend/index.html` 恢复被注释的列和 Tab
3. 前端排序改回 `total_score`

---

## 七、风险与缓解

| 风险 | 可能性 | 影响 | 缓解 |
|------|--------|------|------|
| 旧参数 `--skip-scoring` 传入报错 | 中 | 外部定时任务故障 | 保留旧参数作为 no-op |
| 新信号 total_score=0 引起困惑 | 高 | 用户问为什么总分为 0 | 总分列已隐藏 |
| 前端排序改 `amount` 后大盘股霸榜 | 中 | 体验差 | 观察一周，必要时切 `pct_chg` |
| sentiment_only 摘要失败 | 中 | private_sentiment 为空 | 失败不阻塞，前端回退到原始列表 |
| 前端 still 引用已删除的分数变量 | 中 | JS 报错 | 改完后全局搜索 `scores\.、tech、macro、sent` 等 |

---

## 八、决策确认

1. ✅ 默认跳过三维打分和 AI 看图
2. ✅ 小作文 7 日内不打数字分，但保留摘要和列表展示
3. ✅ 信号池表格隐藏技术/宏观/情绪/总分列
4. ✅ 默认排序按 `amount` 成交额降序
5. ✅ Tracker 完全不动
6. ✅ 不删除 scoring/visual 代码，仅跳过调用
