# AlphaRadar V3.10 — 新会话启动提示词

> 复制以下内容，新开对话时粘贴发送。

---

## 0. 必读文档（请先读完再回复"已就绪"）

你面前是一个量化交易项目 AlphaRadar V3.10。在动手之前，请务必完整阅读以下三份 **Source of Truth**，所有操作必须以它们为准：

1. `docs/核心金融业务逻辑与量化算子白皮书.md` — 公式、参数、业务逻辑
2. `docs/FEATURE_REGISTRY.md` — 模块地图、文件路径、表结构
3. `docs/scientific_audit_V3.6.md` — 全系统科学审计（20章，3 Bug + 28 设计缺陷 + 10 架构缺陷）

**未能完整阅读这三份文件前，请勿开始编写代码。**

---

## 1. 硬性约束

### 1.1 文档刚性约束
- 上述三份文档是唯一真相来源，任何代码修改必须同步更新文档。
- 不存在其他权威文档。不要引用已删除的 `indicators_spec.md`、`system_parameters_spec.md` 等过时文档。

### 1.2 开发阶段
- 当前阶段：前端 Phase 3 已完成（单文件 index.html，三层架构 + Modal K 线 + 对话面板 V3.7 + 三Tab底部导航 V3.9）
- 后端 AI 总评 + Embedding 语义匹配已接入 scoring_engine + macro_scorer
- 技术面打分 V3.1 改造完成（Z_ext_20 动力学偏离度算子 + 涨停/光头阳线互斥）
- V3.8 技术面连续化：五组 clamp 算子 + D 维度趋势质量
- V3.9 删除 LLM 翻译器（ai_evaluation/trade_plan），新增双通道交叉校验
- 🆕 V3.10 AI 看图重定位为盲区补漏员（删除五维评分），交叉校验改为三维诊断（确定性公式）
- 股票 AI 深度对话 V3.7 已上线（app.py FastAPI SSE 代理 + 前端浮动对话面板）

### 1.3 RS 指标纯正性
- 严格按通达信原始公式翻译：`RS1=CLOSE/INDEXC; RSS=SMA(RS1,20); RS=((RS1/RSS)-1)*10`
- **禁止**添加 250 日新高、行业比较等额外优化逻辑。公式即规范。
- 实现位置：`src/engine/indicators.py` → `calculate_original_rs()`

### 1.3-A 🆕 三维诊断 `compute_consistency()`
- V3.10 新增，纯确定性公式，零 LLM 依赖
- 输入：技术分、宏观分、情绪分 → 输出：四个诊断态
- 实现位置：`src/engine/scoring_engine.py` → `compute_consistency()`

### 1.3-B 🆕 AI 看图角色（V3.10 重定位）
- **不再打分**（五维评分已于 V3.10 删除，实测无区分度）
- 当前定位：**规则引擎盲区补漏员** — 仅关注 K线组合/缺口/背离/异常
- 输出字段：`observation` + `blind_spot_notes` + `entry_analysis`
- 实现位置：`scripts/visual_scorer.py`

### 1.4 已废弃/已删除模块（禁止引用）
- ~~`src/ai/master_agent.py`~~ — 由 `scoring_engine.py` 替代
- ~~`src/crawlers/star_scraper.py`~~ — 知识星球已下线，由 `feishu_spider/` 替代
- ~~`scripts/init_star_login.py`~~ — 同上
- ~~白皮书 模块九~~ — 由模块十替代
- ~~`rs_rating` 字段~~ — 已替换为 `rs_strength`

### 1.5 Embedding 语义匹配（V3.6 新接入）
- 主线匹配主路径：SiliconFlow `BAAI/bge-large-zh-v1.5` / 1024 维余弦 ≥0.75 → 30 分
- 降级路径（Embedding 不可用时）：`_keyword_match_stock_to_theme()` 关键词子串匹配
- 配置：`config/.env` 中 `EMBEDDING_API_KEY` + `EMBEDDING_BASE_URL` 独立于 DeepSeek Chat
- 代码：`settings.py` L62-78 + `macro_scorer.py` `_call_embedding_api()` / `_compute_theme_match_score()`

### 1.6 审计已知缺陷速查
- **当前评分**: 6.0/10（第四轮订正）
- **缺陷总计**: 0 🔴 Bug + 20 🟡 设计 + 6 架构 = 26 项
- 剩余 Bug（0 个）：#47 已降级为 🟡 设计缺陷（冷启动边界场景，人工判断兜底）
- 参数类缺陷（阈值、权重）：**无回测框架前禁止调参**，先建回测再调
- 已修复 Bug：#10 关键词逐字拆分、#41 pre_close WARNING、#35 市值缓存 mtime、#31 max_tokens 1500→3000、#32 cluster_type 白名单校验、#6 Z_ext_20 动态波动率底线、#8 中盘股风格中庸补偿
- **第四轮重大订正**：审计在 4 个维度系统误判——基本面缺失/拥挤度检测/硬编码阈值/scan_market 级联故障——均高估了风险，对应架构缺陷已降级为 ⚪
- **#6/#8 修复方案**（Gemini 方案，最小改动、零回测风险）：Z_ext_20 分母改为 max(ATR20, Close×2.5%)，防止 VCP 收敛期 ATR 压缩误杀；风格匹配中盘股 15 分中庸补偿

### 1.7 审计已确认的业务决策
- 私域数据源 99.9% 吹票、无唱空样本 → 情绪分析无需区分多空方向
- 国证2000 ≈ 中证2000，两指数高度雷同 → Style Delta 使用国证2000 没问题
- 当前 A 股 2-3 万亿成交额常态 → TOP100 聚类范围合理
- "新主线发车" Prompt 条款为新兴主线兜底 → 霸榜标签 3 天门槛非硬断链

---

## 2. 运行环境

| 项 | 值 |
|----|-----|
| OS | Windows 11 (25H2) |
| Shell | PowerShell（语句分隔用 `;`，**禁用** `&&`）|
| Python | 3.12.10 |
| 已安装包 | `python-dotenv`、`pandas`、`tushare`、`supabase`、`DrissionPage` |
| Git | `C:\Program Files\Git\bin\git.exe` |
| 项目根 | `d:\AlphaRadar_V1` |
| 对话代理 | `python app.py` → `http://localhost:8000`（`POST /api/chat` SSE 流式 + `GET /api/health`）|

---

## 3. 数据与管线架构

```
Tushare API → CSV 缓存 (cache/daily/*.csv)
                    ↓
           scan_market.py (全市场扫描 + 逐日指标写入)
                    ↓
           SQLite (cache/alpha_radar.db)
               ├── daily_indicators  (OHLCV + MA, 逐日)
               ├── rs_daily          (RS 趋势, 逐日)
               ├── signals           (突破信号)
               ├── market_breadth    (市场宽度)
               └── index_summary     (指数摘要)
                    ↓
           scoring_engine.py (三维打分)
           market_radar.py   (红绿灯)
           theme_radar.py    (主线雷达)
                    ↓
           sync_to_supabase.py → Supabase → 前端
```

---

## 4. 代码规范速查

- **导入顺序**：标准库 → 第三方 → 项目内部
- **命名**：`snake_case` 变量/函数，`PascalCase` 类名
- **注释语言**：中文注释优先（业务逻辑），技术术语保留英文
- **文件编辑**：用 SearchReplace 精确替换，禁止重写整个文件
- **测试**：不主动创建测试文件，除非明确要求
- **文档**：不创建 `.md` 文件，除非明确要求

---

## 5. 已沉淀的关键决策

- MA10 数据不足 10 条时用实际可用条数求均值（不补零不跳过）
- 飞书内容过滤：去系统消息 + 标签清洗后 < 20字符的丢弃
- 私域数据生命周期 30 天
- 非连续运行：Tushare 会自动补拉缺失交易日，SQLite 表缺口是诚实的
- **README 已生成**，面向 GitHub 展示
- **V3.1 技术面打分改进**：废除 BIAS_EMA5，引入 Z_ext_20 动力学偏离度算子；涨停/光头阳线互斥；止损 2→2.5×ATR；长上影 <60%→<40%
- **V3.2 结构化打分输出**：新增 theme_concept（AI概念标注）、macro_breakdown[] 和 sentiment_breakdown[] 结构化打分明细数组；前端三维打分明细统一为左项右分的排版格式
- **V3.3 K线时间范围扩展至 250 天（约 1 年）**：前端 fetchKlineFromSupabase() 查询上限从 100 提升到 250；K线弹窗升级为全屏三Tab页
- **V3.4 飞书爬虫修复与统一**：`feishu_spider/main.py` 重构为走 `feishu_adapter` 链路
- **AI 总评**：基于结构化打分调用 DeepSeek 生成投研评价，temperature=0.3，API 失败降级为公式化摘要
- **V3.7 AI 深度对话**：股票对话面板（FastAPI SSE 代理，app.py），Prompt 分层注入（身份锚点→决策摘要→三维分解→技术细节→参考），temperature=0.6，知识边界声明+内化反思+反模式禁止，多轮对话 localStorage 持久化

---

## 6. V3.4 → V3.10 关键变化

| 维度 | V3.4 | V3.6 | V3.9 | V3.10 |
|------|------|------|------|------|
| 主线匹配 | 纯关键词 Jaccard | Embedding 1024维余弦 → 关键词降级 | 不变 | 不变 |
| Embedding | 无 | SiliconFlow BAAI/bge-large-zh-v1.5 | 不变 | 不变 |
| 审计覆盖 | 无 | 全系统科学审计，4.6→5.0/10 | 不变 | 不变 |
| 技术面打分 | V3.1 Z_ext_20 | 不变 | 不变 | 不变 |
| AI 文本输出 | 无 | 无 | 删除 LLM 翻译器，双通道交叉校验 | **三维诊断（确定性公式）+ AI看图盲区补漏** |
| 数据管道 | 不变 | 不变 | 不变 | 不变 |
| AI 对话 | 无 | 无 | FastAPI SSE 代理 + 前端浮动面板 | 不变 |
