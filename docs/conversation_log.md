# 对话纪要

> 按时间倒序记录关键决策与改动，供跨对话回溯。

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

## 模板（新对话追加格式）

```
## YYYY-MM-DD — 简短主题

### 背景
### 诊断/分析
### 改动清单
### 关键决策
```
