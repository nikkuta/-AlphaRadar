# AlphaRadar V3.4 — 新会话启动提示词

> 复制以下内容，新开对话时粘贴发送。

---

## 0. 必读文档（请先读完再回复"已就绪"）

你面前是一个量化交易项目 AlphaRadar V3.4。在动手之前，请务必完整阅读以下两份 **Source of Truth**，所有操作必须以它们为准：

1. `docs/核心金融业务逻辑与量化算子白皮书.md` — 公式、参数、业务逻辑
2. `docs/FEATURE_REGISTRY.md` — 模块地图、文件路径、表结构

**未能完整阅读两份文件前，请勿开始编写代码。**

---

## 1. 硬性约束

### 1.1 文档刚性约束
- 两份文档是唯一真相来源，任何代码修改必须同步更新文档。
- 不存在第三份权威文档。不要引用已删除的 `indicators_spec.md`、`system_parameters_spec.md` 等过时文档。

### 1.2 开发阶段顺序
- **数据库先行 → 后端先行**。在前端未搭建前，不进行前端相关开发。
- 当前阶段：前端 Phase 1-3 已完成（单文件 index.html，三层架构 + Modal K 线），后端 AI 总评 + Agent D 摘要已接入 scoring_engine。

### 1.3 RS 指标纯正性
- 严格按通达信原始公式翻译：`RS1=CLOSE/INDEXC; RSS=SMA(RS1,20); RS=((RS1/RSS)-1)*10`
- **禁止**添加 250 日新高、行业比较等额外优化逻辑。公式即规范。
- 实现位置：`src/engine/indicators.py` → `calculate_original_rs()`

### 1.4 已废弃/已删除模块（禁止引用）
- ~~`src/ai/master_agent.py`~~ — 由 `scoring_engine.py` 替代
- ~~`src/crawlers/star_scraper.py`~~ — 知识星球已下线，由 `feishu_spider/` 替代
- ~~`scripts/init_star_login.py`~~ — 同上
- ~~白皮书 模块九~~ — 由模块十替代
- ~~`rs_rating` 字段~~ — 已替换为 `rs_strength`

---

## 2. 运行环境

| 项 | 值 |
|----|-----|
| OS | Windows 11 (25H2) |
| Shell | PowerShell（语句分隔用 `;`，**禁用** `&&`）|
| Python | 3.12.10 |
| 已安装包 | `python-dotenv` |
| 待安装 | `pandas`、`tushare`、`supabase`、`DrissionPage`（按需 `pip install`）|
| Git | `C:\Program Files\Git\bin\git.exe`|
|| 项目根 | `d:\AlphaRadar_V1` |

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
- **不写 README**，等项目稳定后再补
- **V3.1 技术面打分改进**：废除 BIAS_EMA5，引入 Z_ext_20 动力学偏离度算子；涨停/光头阳线互斥；止损 2→2.5×ATR；长上影 <60%→<40%
- **V3.2 结构化打分输出**：新增 theme_concept（AI概念标注）、macro_breakdown[] 和 sentiment_breakdown[] 结构化打分明细数组；前端三维打分明细统一为左项右分的排版格式
- **V3.3 K线时间范围扩展至 250 天（约 1 年）**：前端 fetchKlineFromSupabase() 查询上限从 100 提升到 250；K线弹窗升级为全屏三Tab页（AI分析/小作文/交易计划）
- **V3.4 飞书爬虫修复与统一**：`pull_feishu_messages.py` 修复 `REQUEST_TIMEOUT` 未定义导致无法运行的 Bug；`feishu_spider/main.py` 重构为走 `feishu_adapter` 链路（过滤+缓存+全量合并），周末/非交易日手动运行即等同于管线效果
- **AI 总评（scoring_engine.generate_ai_evaluation）**：基于结构化打分结果调用 DeepSeek 生成 100-180 字投研评价，temperature=0.3。API 失败降级为公式化摘要
- **Agent D（sentiment_summarizer）**：存储纯摘要到 signals.private_sentiment（不含"近5日捕捉到..."前缀），前端条件展示
