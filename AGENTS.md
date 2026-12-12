# AlphaRadar — AI 编码 agent 必读手册

> 本文件面向不熟悉本项目的 AI coding agent。首次接手任务前，请完整阅读本文件、`CONVENTIONS.md` 和 `PROMPT.md`；修改代码前务必查阅 `docs/FEATURE_REGISTRY.md` 与 `docs/核心金融业务逻辑与量化算子白皮书.md`。

---

## 1. 项目概述

**AlphaRadar** 是一个 A 股盘后量化复盘系统，当前版本 **V3.17**，核心目标是从全市场日线中筛选出放量突破百日新高的动量股，围绕大盘雷达、主线雷达、概念等多维度复盘，提供**本地 Web 复盘界面**（`scripts/serve_local.py` + `frontend/index.html`）并通过**飞书机器人分条推送**（大盘/主线/选股/大V 共 4 条卡片消息）。

系统强调**可审计、可回测、低幻觉**：核心金融逻辑全部用确定性公式实现，LLM 仅用于摘要与聚类，不参与任何打分。

> 🆕 **V3.17 本地 Web 复盘升级**：移除每日静态 HTML 生成（`scripts/generate_report_html.py`、`reports/`）与命令行历史查询（`scripts/query_history.py`），改为极简本地 Web 服务（`scripts/serve_local.py`）直连 SQLite，前端单页动态加载并支持交易日切换。

数据总线（🆕 V3.17）：

```
Tushare API
    ↓
CSV 本地缓存 (cache/daily/*.csv, cache/index_daily/*.csv)
    ↓
SQLite (cache/alpha_radar.db)
    ├──→ 本地 Web 复盘服务 (scripts/serve_local.py -> frontend/index.html)
    └──→ 飞书机器人推送 (4 条卡片：大盘/主线/选股/大V)
```

---

## 2. 技术栈

### 2.1 后端 / 管线

| 层级 | 技术 |
|------|------|
| 语言 | Python 3.12+ |
| 数据科学 | pandas >= 2.0.0 |
| A 股行情 | tushare >= 1.4.0 |
| 进程监控 | psutil >= 5.9.0（管线并发锁） |
| HTTP 客户端 | requests（飞书机器人推送） |
| 浏览器爬虫 | DrissionPage（雪球大V） |
| 环境变量 | python-dotenv |
| 本地存储 | SQLite + CSV |

> ~~Supabase / FastAPI / uvicorn / httpx~~ — 🆕 V3.16 已随云同步与 AI 对话代理一并删除，见 `requirements.txt` 末尾注释。

### 2.2 本地复盘前端

- 🆕 V3.17：`scripts/serve_local.py` 基于 Python 标准库 `ThreadingHTTPServer` 提供本地 HTTP 服务（零新增依赖），直接查询 SQLite 暴露 `/api/dates`、`/api/report`、`/api/kline` 接口
- `frontend/index.html` 直接通过本地 API 拉取当日及任意历史交易日数据，支持日历选择与上一/下一交易日快捷翻页
- Tailwind CSS / ECharts（CDN）
- 原生 JavaScript（内联逻辑）

### 2.3 外部服务

| 服务 | 用途 |
|------|------|
| Tushare | A 股行情、交易日历、市值 |
| DeepSeek | 主线 AI 聚类、信号池总结、概念标签、大V 摘要 |
| SiliconFlow / 第三方 Embedding | 主线语义匹配（BAAI/bge-large-zh-v1.5）|
| 飞书自定义机器人 | 管线完成通知 + 每日复盘 4 条卡片推送 🆕 V3.16（~~Open API 私域小作文抓取~~已删除） |
| 雪球 | 大 V 动态抓取 |

---

## 3. 项目结构

```
AlphaRadar/
├── cleanup_old_data.py             # 历史数据清理工具（手动）
├── requirements.txt                # Python 依赖
├── CONVENTIONS.md                  # AI 编码契约：SACRED 不变量、模块边界
├── PROMPT.md                       # 新会话启动提示词
│   ~~app.py~~                      # ❌ V3.16 已删除（FastAPI 对话代理服务）
│
├── config/
│   ├── settings.py                 # 统一配置与环境变量加载
│   ├── .env.example                # 环境变量模板
│   └── xueqiu_users.json           # 监控的雪球大 V 列表
│   ~~supabase_schema.sql~~         # ❌ V3.16 已删除（Supabase 建表脚本）
│
├── docs/                           # 设计文档、会议纪要、审计报告
│   ├── FEATURE_REGISTRY.md         # 功能清单与模块地图（必读）
│   ├── 核心金融业务逻辑与量化算子白皮书.md
│   ├── 变更说明_V3.16_架构瘦身_20260728.md  # 🆕 V3.16 变更背景/范围/决策/风险
│   └── ...
│
├── frontend/
│   └── index.html                  # 本地 Web 复盘前端（🆕 V3.17：由 serve_local.py 提供动态数据）
│
│   ~~feishu_spider/~~              # ❌ V3.16 已删除（独立飞书爬虫）
│
├── src/
│   ├── core/                       # 基础设施
│   │   ├── data_fetcher.py         # Tushare 拉取 + CSV 缓存
│   │   ├── db.py                   # SQLite 连接、建表、upsert
│   │   └── notify.py               # 飞书机器人通知 + 每日复盘 4 条卡片推送 🆕 V3.16
│   ├── engine/                     # 量化引擎（确定性公式）
│   │   ├── indicators.py           # 技术指标 + 通达信 RS
│   │   ├── strategies.py           # 五道关卡动量粗筛
│   │   ├── strategy_ma10_pit.py    # MA10 极致缩量黄金坑（V3.14）
│   │   └── feature_extractor.py    # VCP 形态特征
│   ├── radar/                      # 盘后雷达
│   │   ├── market_radar.py         # 大盘趋势宽度闸门
│   │   └── theme_radar.py          # 主线雷达（TOP100 + AI 聚类）
│   ├── crawlers/                   # 外部数据源适配器（🆕 V3.16：仅保留雪球大V）
│   │   ├── xueqiu_adapter.py       # 雪球大 V 动态缓存/入库
│   │   └── xueqiu_spider.py        # 雪球爬虫
│   │   ~~feishu_adapter.py~~       # ❌ V3.16 已删除（飞书小作文适配）
│   └── ai/                         # LLM 降噪/摘要（不打分）
│       ├── concept_tagger.py       # V3.13 AI 个股概念聚类
│       ├── xueqiu_summarizer.py    # V2.5 雪球大V AI 摘要
│       └── signal_pool_summarizer.py # V3.13 信号池 AI 总结
│       ~~sentiment_summarizer.py~~ # ❌ V3.16 已删除（轻量情绪匹配）
│
├── scripts/                        # CLI 入口与运维脚本
│   ├── pipeline.py                 # 每日盘后主流程编排
│   ├── scan_market.py              # 全市场扫描
│   ├── serve_local.py              # 🆕 V3.17 本地 Web 复盘服务（直连 SQLite）
│   ├── export_review_context.py    # 🆕 V3.19 多日复盘确定性上下文导出（只读）
│   ├── push_review_feishu.py       # 🆕 V3.19 复盘精简纪要飞书推送封装
│   ├── send_report.py              # 🆕 V3.16 飞书机器人分条推送（4 条卡片）
│   ├── preflight.py                # 管线前置校验
│   ├── pre-commit                  # Git hook 模板
│   └── ...                         # 回填、归档、导出等工具脚本
│   ~~generate_report_html.py~~     # ❌ V3.17 已删除（改由 serve_local.py 动态提供）
│   ~~query_history.py~~            # ❌ V3.17 已删除（前端直接切换历史日期）
│
└── tests/
    ├── smoke_test.py               # SACRED 不变量冒烟测试
    ├── test_theme_radar.py         # 主线雷达单元测试
    └── test_no_emoji.py            # 源码 emoji 回归
```

---

## 4. 构建、运行与测试命令

### 4.1 环境准备

```powershell
# Windows PowerShell（语句分隔用 ;，不要用 &&）
cd AlphaRadar
python -m pip install -r requirements.txt

# 复制环境变量模板并填写真实值
copy config\.env.example config\.env
```

`config/.env` 中**必须**填写 `TUSHARE_TOKEN`；其他 Key 按需填写。详见 `config/.env.example`。

### 4.2 每日盘后主流程

```powershell
# 完整管线（设计在交易日 17:00 后运行）
python scripts/pipeline.py 20260624

# 跳过前置校验
python scripts/pipeline.py 20260624 --skip-preflight
```

### 4.3 常用单步脚本

```powershell
# 全市场扫描
python scripts/scan_market.py 20260624

# 启动本地 Web 复盘服务（默认 http://127.0.0.1:8765）🆕 V3.17
python scripts/serve_local.py --open

# 飞书机器人分条推送（4 条卡片：大盘/主线/选股/大V）🆕 V3.16
python scripts/send_report.py 20260624
python scripts/send_report.py 20260624 --dry   # 只打印不发送

# 修复历史日期主线雷达错配（重新生成并写入 SQLite）
python scripts/repair_theme_radar.py 20260624

# 雪球大 V 动态抓取（可独立运行）+ AI 摘要
python src/crawlers/xueqiu_adapter.py 2026-06-24
```

### 4.4 本地复盘与推送 🆕 V3.17

- **本地 Web 复盘**：运行 `python scripts/serve_local.py --open`，浏览器打开 `http://127.0.0.1:8765` 直接查看当日复盘并切换任意历史交易日，无需生成静态 HTML 文件
- **飞书分条推送**：`src/core/notify.py` 的 `send_daily_report()` 通过自定义机器人 webhook 发送 4 条卡片消息（大盘 / 主线 / 选股 / 大V），由 `pipeline.py` Step 9 自动调用，需配置 `FEISHU_WEBHOOK_URL`

### 4.5 测试

```powershell
# 冒烟测试（完整模式，约 30 秒，无需 DB/网络）
python tests/smoke_test.py

# 冒烟测试（快速模式）
python tests/smoke_test.py --quick

# 主线雷达单元测试
python tests/test_theme_radar.py

# 源码 emoji 回归测试
python tests/test_no_emoji.py

# 管线前置校验
python scripts/preflight.py 20260624
python scripts/preflight.py --quick
```

~~`python scripts/audit_doc_drift.py`（文档漂移检测）~~ — ❌ V3.16 已删除；~~`python tests/test_xueqiu.py`~~ — 该测试文件已不存在，勿引用。

### 4.6 Git Hook（可选）

```powershell
copy scripts\pre-commit .git\hooks\pre-commit
```

每次 commit 前会自动跑 `tests/smoke_test.py --quick` 和 `scripts/preflight.py --quick`。跳过校验：`git commit --no-verify`。

---

## 5. 代码风格与开发约定

### 5.1 命名

- 文件/目录：小写下划线（`scan_market.py`、`xueqiu_adapter.py`）
- 变量/函数：`snake_case`
- 类名：`PascalCase`
- 环境变量：`UPPER_CASE`
- 注释：业务逻辑用中文，技术术语保留英文

### 5.2 导入顺序

```python
# 1. 标准库
import os
from pathlib import Path

# 2. 第三方
import pandas as pd

# 3. 项目内部
from config import settings
from core import db
```

由于项目未打包为包，多数模块顶部会注入 `sys.path` 以支持 `from config.settings`、`from core.db` 等导入。

### 5.3 修改原则

- **SACRED 区域禁止改动**：RS 公式、数据源（仅 `ts.pro_bar(adj='qfq')`）。
- **模块边界不可越界**：技术面/宏观面/情绪面等确定性打分模块已移除；AI 不参与打分。
- 修改 `signals` 表字段时，必须同步 SQLite schema 与离线报告数据注入逻辑（`scripts/generate_report_html.py` + `frontend/index.html` 模板）。
- 修改 `scoring_json` 结构时，必须同步离线报告模板解析逻辑。
- 新增 SACRED 断言后，必须同步补充 `tests/smoke_test.py`。
- 使用精确替换（StrReplaceFile）修改代码，禁止重写整个文件。
- **运行时源码禁止 emoji/图标符号**：`.py` / `.sh` / `.bat` / `.ps1` 中的输出与注释应使用 ASCII 标记（如 `[OK]` `[WARN]` `[FAIL]`），避免 Windows GBK 终端编码报错；回归测试见 `tests/test_no_emoji.py`。

### 5.4 真相源

- 现行规范以 `docs/FEATURE_REGISTRY.md` 和 `docs/核心金融业务逻辑与量化算子白皮书.md` 为准。
- `docs/cross_validation_V*.md`、`docs/scientific_audit_V*.md` 为历史归档，不作为编码依据。
- 当文档与代码冲突时，**以代码为准**（运行时真相）。

---

## 6. 测试说明

### 6.1 冒烟测试 `tests/smoke_test.py`

无需数据库、无需网络。覆盖 SACRED 不变量，例如：

- 通达信 RS 公式在价格比恒定时输出 0。
- 量比 denominator 使用前一日 MA5。

- OHLC 与前一日全等时识别为假数据。

### 6.2 前置校验 `scripts/preflight.py`

起飞前多层检查：

- L0：环境变量（`TUSHARE_TOKEN` 等）。
- L1：目标日期是交易日。
- L2：SQLite `signals` 表含必要列。
- L3：`cache/daily/` 缓存存在（仅警告）。
- L4：冒烟测试。
- L5：近 5 个交易日雪球摘要无缺口且覆盖全部配置大V（仅警告）。

`--quick` 只跑 L0。

### 6.3 主线雷达测试 `tests/test_theme_radar.py`

覆盖 AI 聚类结果严格限定在 TOP100、非 TOP100 股票剔除、三级价格回退（labeled → snapshot → daily_indicators）、prompt 约束文案，以及日期化快照优先读取 / snapshot_today.csv 回退日期校验。

### 6.4 源码编码回归测试 `tests/test_no_emoji.py`

扫描 `.py` / `.sh` / `.bat` / `.ps1` 运行时源码文件，禁止 emoji/图标符号，防止 Windows GBK 终端输出异常。

---

## 7. 安全注意事项

### 7.1 已受保护的敏感信息

- `config/.env` 与所有 `*.env` 已加入 `.gitignore`，**禁止提交真实密钥**。
- `cache/`、`*.db`、`reports/`、调试文件已忽略。

### 7.2 已知风险点

- **飞书机器人 Webhook**：`FEISHU_WEBHOOK_URL` 即发送凭据，泄露后任何人可向群内推送消息；仅存放于 `config/.env`，禁止提交。
- ~~**前端硬编码凭据**~~：V3.16 前端公网部署已删除，`frontend/index.html` 仅作离线报告模板，不再内含 `SUPABASE_URL` / `SUPABASE_KEY` / `CHAT_TOKEN` 等线上凭据。
- ~~**飞书爬虫写入 `.env`**~~：V3.16 `feishu_spider/` 已删除，不存在 Token 回写风险。
- ~~**部署脚本 `scripts/deploy_ecs.sh`**~~：V3.16 已删除，不再涉及 systemd/Caddy 变更。

### 7.3 建议

- 不要在本机或 CI 中打印 `config/.env` 内容。
- 雪球 Cookie（`XUEQIU_COOKIE_STR`）等同登录态，按密钥同等保护。

---

## 8. 部署（🆕 V3.16：已改为纯本地运行）

V3.16 起系统不再有任何公网部署：~~前端 Vercel 托管（`deploy-frontend.ps1` + `frontend/vercel.json`）~~、~~Supabase 云数据库~~、~~ECS + Caddy 对话代理后端（`scripts/deploy_ecs.sh`）~~均已删除。

### 8.1 本地运行

全部组件在本机运行：

- 管线：`python scripts/pipeline.py <date>`
- 报告产物：`reports/YYYYMMDD.html`（离线 HTML，可直接双击打开或拷贝分发）
- 推送：飞书自定义机器人 webhook（`FEISHU_WEBHOOK_URL`），由管线 Step 9 自动调用；未配置则仅生成本地报告

### 8.2 管线调度

仓库本身不含 cron/systemd timer。建议通过外部调度器（Windows 任务计划、Linux cron）在**每个交易日 17:00** 触发 `python scripts/pipeline.py <date>`。

---

## 9. 关键业务规则速查

| 规则 | 值 / 说明 |
|------|-----------|
| RS 公式 | `RS = ((CLOSE/INDEXC) / SMA(RS1,20) - 1) × 10` |
| 唯一数据源 | `ts.pro_bar(adj='qfq')` 前复权（冷启动/除权自愈）+ 日常未除权 `pro.daily`+`pro.adj_factor` 批量增量；禁止本地手工二次复权 |
| 市值前置过滤 | 总市值 ≥ 100亿参与五关粗筛（≥ 300亿 + 非ST参与 MA10 黄金坑）；小盘股仍计算指标 |
| 量比分母 | 前一日 MA5：`vol[-1] / vol_ma5[-2]` |

---

## 10. 常见操作

| 目标 | 命令 |
|------|------|
| 跑完当天完整流程 | `python scripts/pipeline.py 20260624` |
| 启动本地 Web 复盘服务 | `python scripts/serve_local.py --open` |
| 飞书分条推送（4 条卡片） | `python scripts/send_report.py 20260624`（`--dry` 只打印） |
| 修复历史日期主线雷达错配 | `python scripts/repair_theme_radar.py 20260624` |
| 回填历史指标 | `python scripts/backfill_historical_indicators.py` |
| 导出历史 market_breadth | `python scripts/compute_historical_breadth.py` |
| 清理旧数据 | `python cleanup_old_data.py` |
| 验证不变量 | `python tests/smoke_test.py` |
| 检查能否起飞 | `python scripts/preflight.py 20260624` |

---

## 11. 延伸阅读

- `CONVENTIONS.md`：SACRED 不变量、模块边界、修改前检查清单。
- `PROMPT.md`：新会话启动提示词与版本演进。
- `docs/FEATURE_REGISTRY.md`：功能清单、模块地图、表结构。
- `docs/核心金融业务逻辑与量化算子白皮书.md`：公式、参数、业务逻辑。
