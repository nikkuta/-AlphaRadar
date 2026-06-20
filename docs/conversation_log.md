# 会话纪要

> 按时间倒序记录关键决策与改动，供跨对话回溯。

---

## 2026-06-20（续）— V3.10 AI 看图角色重定位

### 背景
V3.9 交叉校验上线后发现视觉评分高度雷同（8/9 同分 76/100），AI 看图与规则引擎实为同一数据的两种表述而非独立通道。用户反馈三维一致性命名不够直观。

### 核心改动

#### 1. AI 看图重定位：评分员 → 盲区补漏员
- **文件**: `scripts/visual_scorer.py`
- **删除**: 五维评分量表（V1~V5）、`score_map`、`total_score` 计算
- **删除**: `generate_cross_validation()` DeepSeek 交叉校验函数（~120行）
- **新增**: Prompt 改为盲区补漏——仅关注 K线组合/缺口/背离/末端实体变化/异常
- **新增**: `blind_spot_notes` 输出字段
- **visual_score JSON**: `{observation, blind_spot_notes, entry_analysis}`（不再含 scores/total_score）

#### 2. 交叉校验 → 三维诊断
- **文件**: `src/engine/scoring_engine.py`
- **新增**: `compute_consistency(tech, macro, sent)` 确定性公式（~30行），零 LLM 依赖
- **逻辑**: 三维与均值的偏差 → 四个诊断态
- **scoring_json**: 新增 `consistency_check` 顶字段，version → 3.10
- **ai_reason**: 存储三维诊断文本（而非公式化摘要）

#### 3. 前端改动
- **删除**: 信号池"图形"列（vscore 76/76/76 无区分度）
- **重命名**: "交叉校验"卡片 → "三维诊断 · 技术·宏观·情绪"
- **重排序**: AI看图分析 → 三维诊断 → 三维打分明细
- **新增**: AI看图分析中展示 `blind_spot_notes`（🔍标记，非"无特殊发现"时显示）
- **兼容**: version >= 3.10 显示新卡片，3.9 降级显示旧 cross_validation

#### 4. app.py
- 模板文案: "交叉校验"→"三维诊断"

### 0618 数据重跑
- scoring_engine: 9/9 成功，三维诊断各不同
- visual_scorer: 9/9 成功，盲区补漏实际发现（缺口/形态/加速迹象）
- Supabase 同步: 11137行成功

### 文档更新
- `docs/FEATURE_REGISTRY.md`: V3.9→V3.10，二-A节重写
- `docs/核心金融业务逻辑与量化算子白皮书.md`: 标题/模块十/模块十二/变更日志
- `PROMPT.md`: 版本号+新增约束
- `docs/conversation_log.md`: 本纪要

### 关键决策
1. **VLM 不做规则引擎已做的事**: 五维度评分删除后 Prompt 仅关注盲区
2. **三维诊断用公式不用 LLM**: 零成本、可审计、可复现
3. **向下兼容**: version 字段驱动前端分支，旧数据不报错
4. **模块解耦**: visual_scorer 不再依赖 scoring_json

---

## 2026-06-19（续）— 文档同步与代码审计

### 背景
AI 视觉评分模块上线后，发现两项遗漏：(1) 临时脚本漏 RS 曲线，(2) 白皮书与 FR 未同步。

### 核心改动

#### 1. RS 曲线遗漏修复
- **问题**: `_gen5.py` 临时截图脚本仅查 `daily_indicators`，未查 `rs_daily`，导致三区图仅有两栏
- **排查**: 逐文件审核 `visual_scorer.py`（生产脚本），确认 RS 查询/渲染/零轴/panel_ratios 均正确
- **结论**: 仅是临时脚本遗漏，生产代码无 bug

#### 2. 全流程代码审计
- **git diff 审计**: 10 个文件，557 行改动，无不相干代码被误改
- **关键项检查**: visual_scorer.py RS曲线 ✓ / db.py visual_score字段 ✓ / pipeline.py Step 5b ✓ / frontend K线排序 ✓
- **唯一 bug**: K线查询 `ascending:true` 取最早250天 → 已改为 `ascending:false`+reverse()

#### 3. 白皮书更新（5处）
- 标题行补「AI视觉图形评分（Qwen-VL双路线独立校验）」
- 目录 + 正文新增模块十二：定位/流程/5维度×5档量表/entry_analysis/Prompt/参数/调用
- 管线 7→8 步：新增 Step 5b (visual_scorer.py) + `--skip-visual` 参数
- 版本记录追加 V3.8-L

#### 4. FEATURE_REGISTRY 更新（6处）
- 版本号更新为 V3.8-L
- 新增「二-A、AI 视觉图形评分」完整章节
- 管线升级为八步 + `--skip-visual`
- 文件索引补 `visual_scorer.py`
- DB 字段补 `signals.visual_score`

#### 5. 验证残留清理
- **删除**: `scripts/visual_verify.py`（验证脚本，已被 visual_scorer 替代）
- **删除**: `docs/AI视觉评分_验证方案.md`（已融入白皮书/FR）
- **删除**: `exports/visual_scorer/`（99 张历史 PNG，生产脚本按需重新生成）

### 关键决策
- 网络问题导致 Vercel 部署和 Git push 均未完成（vercel.com / github.com TLS 握手失败）
- 需在本机挂代理/VPN 后手动执行 `git push` 和 `node .vercel-tmp/deploy.cjs`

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

---

## 2026-06-20 — 前端 V3.0 重构：三Tab 导航 + 成交额图 + 交互增强

### 背景
用户反馈瀑布流太长，手机端体验差。决定将三层递进布局重构为固定底部三Tab（大盘/主线/选股），并新增两市成交额趋势图。

### 核心改动（frontend/index.html）

#### 1. 三 Tab 底部导航
- **HTML**: 3 个 `<section>` 包裹为 `<div class="tab-panel">`，新增固定底部 `<nav>` 横条
- **CSS**: `.tab-panel` 显示/隐藏、`.bottom-nav` 固定定位、`body` 预留 `padding-bottom: 52px`
- **JS**: `switchMainTab()` 切换 Tab + resize ECharts；K 线打开时 `body.kline-open` 自动隐藏底部栏和 tab-panel
- **滑动切换**: `touchstart`/`touchend` 监听 → 横向滑动 >50px 切换相邻 Tab

#### 2. 两市成交额趋势图
- **数据**: 从 `market_macro_daily` 表查询最近 120 天 `total_amount`（降序+reverse）
- **图表**: ECharts 折线（橙色）+ MA60 虚线叠加 + 十字光标 tooltip
- **格式化**: `fmtAmt(v)` — ≥10000 亿显示为 `3.3万亿`，<10000 显示为 `XXXX亿`
- **布局**: 前两张图 2 列并排，成交额图独占第二行全宽

#### 3. 趋势图交互优化
- **Y 轴稀疏化**: 弃用 `splitNumber`，改用手动计算 `interval`（dataMax/4 向上取整），确保每图约 4~5 格
- **底部滑动条移除**: `dataZoom` 从 `type: 'slider'` 改为 `type: 'inside'`，纯手势拖动/滚轮缩放
- **Grid 收窄**: `right: 20→6`, `left: 45→38`（amount: 50→42），图表区域更宽

#### 4. K 线全屏信息条
- CSS: `.kline-fs-info` 默认隐藏，全屏时显示（名称 + 代码 + 日期）
- JS: `openKlineModal` 中填充 `fsStockName/fsStockCode/fsStockDate`

#### 5. 版本号 + 格式
- 页面标题 `<title>` + 左上角徽章: `V3.8` → `V3.9`

### 数据层改动

#### sync_to_supabase.py 修复
- **Bug**: `_LEGACY_DROP` 字典标记了 `"market_macro_daily": ["amount_ratio", "total_amount"]`，每次同步均丢弃这两列
- **修复**: 删除该条目
- **前置条件**: Supabase 需先 `ALTER TABLE market_macro_daily ADD COLUMN IF NOT EXISTS total_amount REAL, ADD COLUMN IF NOT EXISTS amount_ratio REAL`
- **历史数据**: 执行 `sync_to_supabase.py market_macro_daily` 推 75 天 `total_amount` 到云端

### 部署
- Vercel Token 方式: `$env:VERCEL_TOKEN="xxx"; node .vercel-tmp\deploy.cjs`（绕过 PowerShell 执行策略）
- 前端文档新增 §五 Vercel 部署流程
- GitHub push: `214972f`

### 文档更新
- `docs/前端设计文档.md`: V2.4→V3.0，布局图改为三Tab，新增 Vercel 部署章节
- `docs/FEATURE_REGISTRY.md`: 补充三Tab布局、成交量图、sync 修复
- `docs/核心金融业务逻辑与量化算子白皮书.md`: V3.9+ 版本日志

### 关键决策
1. **底部导航优于瀑布流**: 减少滚动距离，信息密度更高
2. **成交额数据早已存在**: `market_radar.py` 每日写入 `total_amount`，仅需修复 sync 丢弃 Bug
3. **`type: 'inside'` 代替滑动轴**: 更干净，手势操作不占视觉空间
4. **Y 轴 interval 硬控**: ECharts `splitNumber` 是建议值，`interval` 才是硬约束
