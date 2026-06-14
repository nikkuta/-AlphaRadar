# 对话纪要

> 按时间倒序记录关键决策与改动，供跨对话回溯。

---

## 2026-06-13 — V3.3 K线时间范围扩展 + 弹窗三Tab页升级

### 背景
前端 K 线图仅展示最近 100 天（约 4 个月），用户希望看到更长周期的量价走势。同时 K 线详情页内容单一，缺少 AI 分析和小作文等辅助信息。

### 改动清单
- K 线查询上限从 100 提升到 250 天（约 1 年）：前端 `fetchKlineFromSupabase()` LIMIT 250
- K 线弹窗从单图表升级为全屏三 Tab 页：🧠 AI分析 / 📝 小作文 / 📊 交易计划
- `daily_indicators` 表查询范围对应扩大至 250 天
- 回填脚本 `backfill_historical_indicators.py` 默认 LOOKBACK 从 100 改为 250

### 关键决策
- 250 天覆盖约 1 年交易数据，足够观察中期趋势和基底形态

---

## 2026-06-12 — V3.2 打分明细结构化 + AI 概念标注

### 背景
前端三维打分明细靠 `structural_reasons` 纯文本展示，缺乏结构化排版。Tushare 静态行业与 AI 聚类主题词汇体系不兼容，主线匹配率极低。

### 改动清单
- `scoring_json` 新增 `macro_breakdown[]`、`sentiment_breakdown[]` 结构化数组（每项 `{reason, points}`）
- 新增 `theme_concept` 字段：批量 AI 概念标注（DeepSeek Chat），将 "中际旭创 通信设备" 转为 "中际旭创 光模块/CPO"
- 前端三维打分明细统一为左项右分的排版格式
- 主线匹配 Embedding 输入改用 AI 概念标签，语义匹配精度大幅提升

### 关键决策
- AI 概念标注为单次批量调用，无额外限流
- embedding 降级链：DeepSeek Embedding (≥0.75 → 30分) → 关键词 Jaccard (≥0.5 → 30分) → Tushare 行业兜底

---

## 2026-06-11 — 前端去 Mock 化 + 日期回看逻辑重构

### 背景
用户发现海亮股份(002203)当日涨停，但前端 K 线图显示的却是 Mock 假数据，完全看不到涨停。

### 诊断结论
- SQLite + Supabase 中 `daily_indicators` 数据完整（658K+ 行），002203 有 99 天真实 K 线
- 问题出在 `fetchKlineFromSupabase()` 用 `Promise.all` 捆绑了 `daily_indicators` 和 `rs_daily` 两个查询
- `rs_daily` 查询失败 → 整体失败 → fallback 到 Mock 假数据

### 用户三条核心要求
1. **Mock 数据彻底删除** — 没数据就说没数据，不能编造
2. **日期回看逻辑** — 今天跑了、明天没跑、后天跑了 → 明天打开应显示今天的数据（最近有数据的交易日）；后天跑完不会自动填充中间缺口
3. **Pipeline 支持历史日期** — `--date 20260613` 跑历史日补充空缺（pipeline.py 已原生支持，无需改动）

### 实施的改动

#### `frontend/index.html`（主力改动，-400 行 / +75 行）
- ❌ 删除：`MOCK_DATA` 对象（200+ 行假数据）
- ❌ 删除：`getKlineData()`、`klineCache`、`KL_SEEDS`、`generateKlineData()`
- ❌ 删除：`getAvailableDates()`（只返回 Mock 日期键）
- ✅ 新增 `loadAvailableDates()` — 从 Supabase `signals` 表查询所有管线运行过的日期
- ✅ 重写 `getNearestDate(target, dates)` — 在真实日期列表中二分查找最近日期
- ✅ 重写 `loadData(date)` — 彻底移除 Mock fallback，无数据直接 showError
- ✅ 重写 `init()` — 默认日期从 `loadAvailableDates()` 最新日期获取
- ✅ 修复 `fetchKlineFromSupabase()` — `daily_indicators` + `rs_daily` 分开查询，后者失败不阻断
- ✅ K 线查询上限从 100 提高到 120 天

#### `docs/前端设计文档.md`
- 表状态更新：daily_indicators/rs_daily 从 ❌ 到 ✅ 658K+ 行
- 移除 Mock 数据先行的建议
- Phase 0 全部标记完成

#### `docs/FEATURE_REGISTRY.md`
- 版本升至 V3.1
- 新增「前端数据流」小节，描述四条链路：日期选择 / 空窗日 fallback / 无数据提示 / K 线查询

### 关键架构决策
- **前端唯一数据源**：Supabase（不再有 SQLite 直读、Mock 编造等任何降级路径）
- **K 线查询容错**：`daily_indicators` 必须成功，`rs_daily` 可选（失败不影响 K 线渲染）
- **日期降级链**：目标日无数据 → 最近交易日 → 完全无数据则 showError

---

## 2026-06-14 — V3.4 飞书爬虫 Bug 修复 + main.py 统一存储链路

### 背景
用户执行飞书爬虫时报 `NameError: name 'REQUEST_TIMEOUT' is not defined`，蜘蛛无法启动。
修复后发现 `main.py` 直接调用 `fetch_latest_essays()` 绕过了 `feishu_adapter.py` 的系统消息过滤和缓存层，导致拉取 484 条中混入 182 条噪音。

### 改动清单
- `feishu_spider/feishu_service/pull_feishu_messages.py`：新增常量 `REQUEST_TIMEOUT = 15`（HTTP 请求超时秒数），修复 5 处引用缺失
- `feishu_spider/main.py`：重构为纯飞书独立入口，改为调用 `src/crawlers/feishu_adapter.fetch_feishu_essays()`，走完整存储链路（过滤 + 日缓存 + 全量合并），与管线行为完全一致

### 运行结果
- 当日拉取 484 条原始消息 → 过滤 182 条噪音 → 302 条有效小作文
- 全量新增 233 条（MD5 去重后合并至 `feishu_essays_all.json`）

### 关键决策
- 周末/非交易日手动运行 `feishu_spider/main.py` 即等同于管线效果，AI 助手的触发词为"跑一下飞书"或"拉一下飞书消息"

---

## 模板（新对话追加格式）

```
## YYYY-MM-DD — 简短主题

### 背景
### 诊断/分析
### 改动清单
### 关键决策
```
