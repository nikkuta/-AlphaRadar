# 会话纪要

> 按时间倒序记录关键决策与改动，供跨对话回溯。

---

## 2026-06-19（续）— V3.9 交叉校验重构

### 背景
用户反馈「交易计划」模块输出死板、信息冗余，与 AI 看图分析/三维打分明细高度重叠。
经评估决定：删除 LLM 翻译器式输出（ai_evaluation + trade_plan），替换为「双通道交叉校验」——规则引擎（数值特征）+ AI 看图（像素特征）两个独立信号源的矛盾检测。

### 核心改动

#### 1. scoring_engine.py — 删除 LLM 翻译器 (-375行)
- **删除**: `generate_ai_evaluation()` 函数整体（~180行）
- **删除**: `score_single_stock()` 中 `market_context` 构建块
- **删除**: `_update_signal_score()` 中 trade_plan 写入、LLM 优先逻辑
- **简化**: ai_reason 改为纯公式化摘要（交叉校验由 visual_scorer 后续生成）
- **version**: 3.8 → 3.9
- **文件行数**: 847行 → 449行

#### 2. visual_scorer.py — 新增交叉校验生成
- **新增**: `generate_cross_validation(scoring_json_str, visual_json_str)` 函数（~120行）
- **输入**: scoring_json（规则引擎打分明细）+ visual_score（AI 看图结果）
- **输出**: ≤150字交叉校验文本（双通道是否一致、最需注意什么、一句话定性）
- **API**: DeepSeek (temperature=0.3, max_tokens=256)
- **双写策略**: 同时写入 `scoring_json.cross_validation` 和 `signals.ai_reason`
- **超时**: Qwen API 45s→120s，DeepSeek 30s→60s

#### 3. 前端 Tab 重构
- **删除**: 「🎯 计划」Tab 按钮 + 容器
- **删除**: `renderModalTradePlan()` 函数（71行）
- **新增**: 交叉校验卡片（在「AI 看图分析」上方）
- **兼容**: version >= 3.9 显示交叉校验，<= 3.8 隐藏卡片
- **Tab**: 4个 → 3个（分析 | 研报 | 对话）

#### 4. app.py — 对话代理字段迁移
- 字段源: `ai_evaluation` → `ai_reason`
- 模板文案: 「AI总评」→「交叉校验（双通道独立判定）」

### V3.9 scoring_json 结构
```json
{
  "ts_code": "300223.SZ",
  "stock_name": "北京君正",
  "trade_date": "20260618",
  "sentiment_summary": "...",
  "matched_essays": [],
  "scoring_engine": {
    "version": "3.9",
    "weights": {...},
    "scores": {...},
    "engine_states": {...},
    "structural_reasons": {...},
    "breakdowns": {...}
  },
  "cross_validation": "双通道判定一致..."
}
```

### 关键决策
1. **信息增益理论**: 两个独立通道的交叉校验比单通道 LLM 翻译有更高信息量
2. **双写策略**: 交叉校验同时写入 scoring_json.cross_validation 和 signals.ai_reason
3. **向下兼容**: 前端通过 version 字段判断展示逻辑，旧数据不显示卡片
4. **DB schema 不变**: 不删 signals.trade_plan 列，避免迁移风险

### 0618 数据验证
- scoring_engine: 9只信号全部完成（V3.9）
- visual_scorer: 9只全部成功（含交叉校验 +CV）
- Supabase 同步: 11137行成功

### 文档更新
- `docs/FEATURE_REGISTRY.md`: scoring_engine 章节更新为 V3.9
- `docs/conversation_log.md`: 本纪要

---

## 2026-06-19 — 数据质量全链路审计与系统性加固

### 背景
晚间跑 0618 管线时前端显示兆易创新 +10% 涨停，实际该股 0618 仅涨 +7.33% 且不是信号股。
经排查发现是 scan 崩溃后 pipeline 未阻断下游，market_radar/theme_radar 使用 0617 陈旧数据生成了标注为 0618 的报告。

### 核心修复（3 个根因）

#### Fix 1: pipeline.py scan 失败阻断下游
- **文件**: `scripts/pipeline.py` L530-560
- **行为**: scan 失败 → 飞书正常执行（独立） → radar/theme/scoring/visual/sync 全部阻断，标记 `Aborted: scan failed`
- **效果**: 从"静默出脏"变为"显式阻断"

#### Fix 2: scan_market.py snapshot 写入时序
- **文件**: `scripts/scan_market.py` L276-278, L353-365
- **变更**: `snapshot_today.csv` 移到 DB commit 成功之后才写入
- **效果**: scan 崩溃后 snapshot 和 DB 保持一致（都不更新），下游 read_theme 不会读到不一致数据

#### Fix 3: scan_market.py 崩溃退出码
- **文件**: `scripts/scan_market.py` L405-412
- **变更**: `__main__` 包裹 try/except，崩溃时 `sys.exit(1)`
- **效果**: pipeline 正确感知 scan 失败

### 关联修复
- `sync_to_supabase.py` L220: 数据质量闸门列名修正 `trade_date` → `date`（之前闸门永远失效）
- 白皮书 + settings.py Qwen 模型名统一为 `qwen3.7-plus`

### 全链路审计
- 对 4 份文档 × 全部源码 × DB Schema × 前端进行了交叉审计
- 逐条验证 RS/VCP/Z_ext_20/五组连续化算子/情绪阶梯/融合公式/共振两级/仓位映射 等核心公式
- 结论: 核心业务逻辑 100% 准确，0 个公式或参数错误

### 数据清理
- 新增 `scripts/audit_csv_cache.py` 审计脚本（扫描 5535 个 CSV 文件）
- 0613 周末假数据已全部清理（非交易日行 = 0）
- 删除 SQLite + Supabase 8 张表中 date < 20260611 的聚合数据（243 行），保留 `daily_indicators` / `rs_daily`
- 重新补算 `market_breadth` 历史数据（17 个交易日），前端 MA10 曲线恢复

### 0618 管线重跑
- 完整七步管线成功完成（13.8 分钟）
- signals: 9 只（与 0617 的 16 只零重叠，确认数据独立新鲜）
- visual_scorer: 6/9 成功，3 只因 Qwen API 超时失败
- theme_radar: AI 聚类成功，识别 3 条绝对主线
- Supabase 同步: 11128 行成功

### 文档更新
- `docs/数据质量事故报告`: 追加第二起事故（0618 管线级联污染）
- `docs/核心金融业务逻辑与量化算子白皮书.md`: 管线阻断行为、Qwen 模型名、V3.8-L++ 版本日志
- `docs/FEATURE_REGISTRY.md`: pipeline 执行流程更新
- `docs/conversation_log.md`: 本纪要

### 关键决策
1. **数据准确是绝对底线**，任何数据不一致都必须排查到根因
2. **CSV 缓存中的历史 OHLC 全等行不删除**（混合合法数据，误删风险大于收益）
3. **管线从"容错"改为"快速失败"** — scan 失败立即阻断，不允许级联污染
4. **每项修改必须同步文档** —— 白皮书、事故报告、FEATURE_REGISTRY 均已更新

---

## 2026-06-16 — 前端 UI 响应式四连修 + 文档同步

### 改动背景
手机端访问发现三处 UI 问题 + 一处滚动体验问题。

### 修复内容

#### 1. K线返回后图表 X 轴压缩
- **根因**: `body.kline-open main { display:none }` 导致 ECharts 容器尺寸归零，closeKlineModal 恢复 main 后未触发 resize
- **修复**: `closeKlineModal()` 内延迟 150ms 调用广度图表 resize

#### 2. 信号池表格移动端适配
- **行业列**: 从手机隐藏改为全尺寸可见，移至最右列
- **表头防换行**: 技术/宏观/情绪/总分/行业 全部加 `whitespace-nowrap`
- **水平滑动**: 外层 `overflow-x-auto`

#### 3. 主线雷达卡片交互重构（三轮迭代）
- **标签滑动重构**: 从"每行独立 overflow"改为"左右分栏 + 卡片级统一滑动"——左列固定名称+涨跌幅，右列统一 overflow-x:auto，空白也能滑
- **标签截断**: `max-w-[9em]`，最多露出约 2 个完整标签 + 第三标签首字，超出右滑
- **折叠按钮**: 卡片右上角 ▾/▸（1.3rem），主线类默认展开，防守/噪音默认折叠
- **垂直滚动恢复**: 去掉 `touch-action:pan-x`（阻止页面上下滑动）

### 文档更新
- `docs/前端设计文档.md`: 主线雷达股票行展示格式 → 左右分栏+卡片级滑动+折叠
- `docs/FEATURE_REGISTRY.md`: 主线雷达章节补充前端 UI (V3.7)
- `docs/conversation_log.md`: 本纪要

### 部署
- Vercel 前端自动部署，ECS 后端无需更新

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

## 2026-06-15 — DB迁移缺陷修复 + 管线审计与补跑

### 背景
用户发现 0615 打分引擎报错 `no such column: matched_essays`，且前端显示所有股票情绪分为 0。用户要求全链路排查。

### 诊断

#### 1. `matched_essays` 列缺失根因
- 家里提交 `44320fc` 在 `scoring_engine.py` UPDATE 中引用了 `matched_essays` 列，但从未在 `db.py` 的迁移代码（`init_db()` 中 ALTER TABLE 段）添加该列
- CREATE TABLE 语句在上次会话已补，但**迁移块遗漏**——旧 DB 调用 `init_db()` 不会自动补齐
- 家里能跑是因为 DB 早已手动 ALTER 过或从含该列的新建表脚本重建

#### 2. 管线审计结果（20260615）
| 步骤 | 状态 | 问题 |
|------|:--:|------|
| Step 1 scan_market | ✅ | 17 只信号 |
| Step 2 feishu_adapter | ❌ 未跑 | `cache/news/` 无 0615 缓存 |
| Step 3 market_radar | ❌ 未跑 | `market_macro_daily` 缺 0615 行 |
| Step 4 theme_radar | ✅ | AI报告+Top100 已有 |
| Step 5 scoring_engine | ⚠️ 残废 | 17 只已打分但情绪全为 0 |
| Step 6 sync_to_supabase | ✅ | 但数据不完整 |

### 改动清单
- `src/core/db.py`：迁移块补上 `("matched_essays", "'[]'")`，确保旧 DB 调用 `init_db()` 自动补齐该列

### 补跑操作
- 飞书爬虫：`python src/crawlers/feishu_adapter.py 20260615` → 拉取 409 条小作文，缓存至 `feishu_essays_20260615.json`
- 大盘红绿灯：`python src/radar/market_radar.py 20260615` → 🟡黄灯·局部抱团·冰点试错(33%仓位)
- 打分引擎重跑：`python src/engine/scoring_engine.py 20260615` → 17/17 成功，7/17 有情绪命中
- Supabase 同步：`python scripts/sync_to_supabase.py 20260615` → 11133 行，0 失败

### 打分结果对比
| 指标 | 补跑前（缺飞书） | 补跑后（完整） |
|------|:---:|:---:|
| 均分 | 33.5 | **44.6** |
| 最高 | 42 | **65** (巨化股份) |
| 情绪命中 | 0/17 | **7/17** |
| 情绪满分 | 0 | **4只** (唯科/凌玮/巨化/有研硅) |
| AI评价+交易计划 | 无 | **17/17 全部生成** |

### 关键决策
- `matched_essays` 需同时出现在 CREATE TABLE、迁移块、upsert_signals INSERT 三处，缺一不可
- 管线各步骤之间无强依赖检测——漏跑某个步骤不会阻止后续步骤执行，导致"跑完了但数据不全"的假象
- 长期建议：pipeline.py 增加每步完成后的数据完整性校验（检查对应表是否有当日行）

---

## 2026-06-16 — K线首次打开\"不可用\"Bug 两轮修复

### 背景
线上首次点击信号打开K线图总是提示\"K线数据不可用\"，刷新一次就正常。

### 第一轮：hashchange 竞态修复（不充分）
- **根因**: `openKlineModal()` 先设 `window.location.hash` 再 `classList.remove('hidden')`，hashchange 在 modal 隐藏时触发，又调用一次 `openKlineModal`，两路并发 fetch 互相干扰
- **修复**: 新增 `_openingKlineTs` 重入锁；`classList.remove('hidden')` 移至 `location.hash` 之前；hashchange 处理函数加锁检查
- **结果**: 未解决——竞态不是根因

### 第二轮：Supabase 错误静默吞掉（命中根因）
- **根因**: `fetchKlineFromSupabase()` 只检查 `indRes.data`，完全忽略了 `indRes.error`。Supabase 免费实例冷启动时返回 `{data: null, error: {message: "..."}}`，被误判为"无数据"。刷新时连接已预热，查询成功。
- **修复**: 
  - 显式检测 `indRes.error`（包括 `daily_indicators` 和 `rs_daily`）
  - 首查失败后 500ms 延迟重试一次，给冷启动实例预热时间
  - 所有 Supabase 查询增加 error 日志记录
- **结果**: ✅ 修复生效，K线首次打开正常

### 教训
- **任何 Supabase JS 调用必须检查 `res.error`**，`data: null` 不等于"无数据"，可能是网络/冷启动/RLS 错误
- 免费实例冷启动是已知现象，关键查询应内置一次重试
- 前端错误日志要记录实际 error message，不要吞掉

### 部署
- Vercel 前端部署（两次），ECS 后端无需更新
