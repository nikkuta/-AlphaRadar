# AlphaRadar V3.18 — 新会话启动提示词

> 复制以下内容，新开对话时粘贴发送。

---

## 0. 必读文档（请先读完再回复"已就绪"）

你面前是一个量化交易项目 AlphaRadar V3.18（纯本地：本地 Web 复盘服务 + 飞书机器人推送，无 Supabase/Vercel/对话代理）。在动手之前，请务必完整阅读以下 **Source of Truth**：

1. `docs/核心金融业务逻辑与量化算子白皮书.md` — 公式、参数、业务逻辑
2. `docs/FEATURE_REGISTRY.md` — 模块地图、文件路径、表结构
3. `CONVENTIONS.md` — SACRED 不变量与删除清单

**未能完整阅读前，请勿开始编写代码。** `docs/archive/` 仅作历史存档，不作为编码依据。

---

## 1. 硬性约束

### 1.1 文档刚性约束
- 真相源：白皮书 + FEATURE_REGISTRY + CONVENTIONS；代码修改必须同步文档。
- 不要引用 `docs/archive/` 中的过时方案/审计，也不要恢复 CONVENTIONS「删除清单」中的模块。

### 1.2 开发阶段
- 🆕 V3.17+ 本地 Web 复盘升级：移除每日静态 HTML 生成（`generate_report_html.py`）与命令行历史查询（`query_history.py`），改为 `scripts/serve_local.py` 直连 SQLite 提供 `/api/*` 动态接口，`frontend/index.html` + `frontend/js/` 单页加载并支持交易日切换
- 后端管线：全市场扫描（scan_market）、大盘雷达（market_radar）、主线雷达（theme_radar）、概念标签（concept_only）、信号池总结（signal_pool_summary）、飞书推送（send_report）
- ~~情绪标签（sentiment_only）、同步云端（sync_to_supabase）~~：V3.16 已删除
- V3.13 已删除：三维打分、三维诊断、AI 看图 / Visual Scorer；`scoring_json` 字段由 concept_only 复用，存储 AI 概念标签
- ~~股票 AI 深度对话 V3.7（app.py FastAPI SSE 代理 + 前端浮动对话面板）~~：V3.16 已删除

### 1.3 RS 指标纯正性
- 严格按通达信原始公式翻译：`RS1=CLOSE/INDEXC; RSS=SMA(RS1,20); RS=((RS1/RSS)-1)*10`
- **禁止**添加 250 日新高、行业比较等额外优化逻辑。公式即规范。
- 实现位置：`src/engine/indicators.py` → `calculate_original_rs()`

### 1.4 已废弃/已删除模块（禁止引用）
- ~~`src/ai/master_agent.py`~~ — V3.13 前由 `scoring_engine.py` 替代；`scoring_engine.py` 已于 V3.13 删除
- ~~`src/engine/scoring_engine.py`~~、~~`src/engine/tech_scorer.py`~~、~~`src/engine/macro_scorer.py`~~、~~`src/engine/sentiment_scorer.py`~~、~~`scripts/scoring_engine.py`~~、~~`scripts/visual_scorer.py`~~ — V3.13 已删除
- ~~`src/crawlers/star_scraper.py`~~ — 知识星球已下线，由 `feishu_spider/` 替代（`feishu_spider/` 已于 V3.16 删除）
- ~~`scripts/init_star_login.py`~~ — 同上
- ~~白皮书 模块九~~ — 由模块十替代
- ~~`rs_rating` 字段~~ — 已替换为 `rs_strength`
- 🆕 **V3.16 已删除**：~~`app.py`~~（AI 对话代理）、~~`scripts/sync_to_supabase.py`~~、~~`config/supabase_schema.sql`~~、~~`frontend/vercel.json`~~、~~`feishu_spider/`~~、~~`src/crawlers/feishu_adapter.py`~~、~~`scripts/sentiment_only.py`~~、~~`src/ai/sentiment_summarizer.py`~~、~~`scripts/audit_doc_drift.py`~~、~~`scripts/deploy_ecs.sh`~~

### 1.5 Embedding 语义匹配（V3.6 新接入）
- 主线匹配主路径：SiliconFlow `BAAI/bge-large-zh-v1.5` / 1024 维余弦 ≥0.75 → 30 分
- 降级路径（Embedding 不可用时）：`_keyword_match_stock_to_theme()` 关键词子串匹配
- 配置：`config/.env` 中 `EMBEDDING_API_KEY` + `EMBEDDING_BASE_URL` 独立于 DeepSeek Chat
- 代码：`settings.py` L62-78；Embedding 由 theme_radar 等模块使用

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

### 1.8 全市场数据接入模式（已知最优架构，禁止默认逐股循环）
1. **按 `trade_date` 截面批量拉取**：凡涉及全市场日频/截面数据（日线、`adj_factor`、`daily_basic`、资金流等），优先按交易日一次拉全市场（1~3 次 API），禁止新写 `for ts_code in 5500` 逐股请求循环。
2. **轻量变更检测 + 异常个体回退**：用低成本指纹识别少数变更/异常个体（如 `src/core/ex_div_logic.py` 用 `adj_factor` 变化 + `pre_close` 偏差检出除权股），仅对异常个体回退单票全量接口（如 `pro_bar(adj='qfq')`）自愈，其余直接增量追加，禁止本地手工乘除复权。
3. **判定逻辑纯函数化 + 单测兜底**：把“是否需要回退重拉”的判定抽成无 I/O 纯函数并写入 `tests/smoke_test.py`，消除对静默失真的担忧。

---

## 2. 运行环境

| 项 | 值 |
|----|-----|
| OS | Windows 11 (25H2) |
| Shell | PowerShell（语句分隔用 `;`，**禁用** `&&`）|
| Python | 3.12.10 |
| 已安装包 | `python-dotenv`、`pandas`、`tushare`、`psutil`、`requests`、`DrissionPage`（🆕 V3.16 已移除 ~~`supabase`~~ / ~~`fastapi`~~ / ~~`uvicorn`~~ / ~~`httpx`~~） |
| Git | `C:\Program Files\Git\bin\git.exe` |
| 项目根 | `C:\project\AlphaRadar` |
| 本地复盘 | `python scripts/serve_local.py --open` → `http://127.0.0.1:8765` 🆕 V3.17 |
| 飞书推送 | `python scripts/send_report.py <date>`（4 条卡片：大盘/主线/选股/大V）🆕 V3.16 |
| 信号回测 | `python scripts/backtest_signals.py`（T+1 真实口径）🆕 V3.18 |
| ~~对话代理~~ | ~~`python app.py`~~ ❌ V3.16 已删除 |

---

## 3. 数据与管线架构（🆕 V3.16）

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
           market_radar.py   (红绿灯/宽度闸门)
           theme_radar.py    (主线雷达)
           concept_only.py   (概念标签)
           signal_pool_summary.py (信号池 AI 总结)
                    ↓
           serve_local.py          → http://127.0.0.1:8765 (本地 Web 复盘服务)
           send_report.py          → 飞书机器人 4 条卡片推送 (大盘/主线/选股/大V)
```

~~`sentiment_only.py`（情绪标签）与 `sync_to_supabase.py → Supabase → 前端` 已于 V3.16 删除。~~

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
- **不写 README**，等项目稳定后再补
- **~~V3.1 技术面打分改进~~**：已于 V3.13 删除（三维打分模块整体移除）
- **~~V3.2 结构化打分输出~~**：已于 V3.13 删除；`scoring_json` 字段现由 concept_only 复用，存储 AI 概念标签
- **V3.3 K线时间范围扩展至 250 天（约 1 年）**：离线报告模板 K线查询上限从 100 提升到 250；K线弹窗升级为全屏三Tab页
- **~~V3.4 飞书爬虫修复与统一~~**：`feishu_spider/main.py` 已于 V3.16 随飞书小作文爬虫整体删除
- **~~AI 总评~~**：原基于结构化打分生成投研评价；V3.13 随三维打分删除而移除
- **~~V3.7 AI 深度对话~~**：股票对话面板（FastAPI SSE 代理，app.py）已于 V3.16 删除
- **🆕 V3.16 架构瘦身**：删除前端公网部署（Vercel/Supabase/ECS）、飞书小作文爬虫（`feishu_spider/`、`feishu_adapter.py`）、情绪匹配（`sentiment_only.py`、`sentiment_summarizer.py`）、AI 对话（`app.py`）；新增本地离线 HTML 报告（`reports/YYYYMMDD.html`）、飞书机器人分条推送（4 条卡片：大盘/主线/选股/大V）、本地历史查询（`scripts/query_history.py`）；大V（雪球）功能保留

---

## 6. V3.4 → V3.16 关键变化

| 维度 | V3.4 | V3.6 | V3.9 | V3.10 | V3.13 | V3.16 🆕 |
|------|------|------|------|------|------|------|
| 主线匹配 | 纯关键词 Jaccard | Embedding 1024维余弦 → 关键词降级 | 不变 | 不变 | 不变 | 不变 |
| Embedding | 无 | SiliconFlow BAAI/bge-large-zh-v1.5 | 不变 | 不变 | 由 theme_radar 等模块使用 | 不变 |
| 审计覆盖 | 无 | 全系统科学审计，4.6→5.0/10 | 不变 | 不变 | 历史归档，不再作为编码依据 | 不变 |
| 技术面打分 | V3.1 Z_ext_20 | 不变 | 不变 | 不变 | **已删除** | 不变 |
| AI 文本输出 | 无 | 无 | 删除 LLM 翻译器，双通道交叉校验 | 三维诊断（确定性公式）+ AI看图盲区补漏 | **三维诊断与 AI 看图已删除** | 不变 |
| 数据管道 | 不变 | 不变 | 不变 | 不变 | 移除 scoring_engine，新增 sentiment_only / concept_only | **删除 sentiment_only / sync_to_supabase**，保留 concept_only / signal_pool_summary |
| AI 对话 | 无 | 无 | FastAPI SSE 代理 + 前端浮动面板 | 不变 | 不变 | **已删除（app.py）** |
| 复盘出口 | Supabase + 前端 | 不变 | 不变 | 不变 | 不变 | **本地离线 HTML 报告 + 飞书 4 条卡片推送 + 本地历史查询** |
