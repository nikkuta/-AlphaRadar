# AlphaRadar — AI 编码 agent 必读手册

> 本文件面向不熟悉本项目的 AI coding agent。首次接手任务前，请完整阅读本文件、`CONVENTIONS.md` 和 `PROMPT.md`；修改代码前务必查阅 `docs/FEATURE_REGISTRY.md` 与 `docs/核心金融业务逻辑与量化算子白皮书.md`。

---

## 1. 项目概述

**AlphaRadar** 是一个 A 股盘后量化复盘系统，当前版本 **V3.12**，核心目标是从全市场日线中筛选出放量突破百日新高的动量股，再通过“技术面 + 宏观面 + 情绪面”三维确定性打分排序，最终经 Supabase 供给前端展示。

系统强调**可审计、可回测、低幻觉**：核心金融逻辑全部用确定性公式实现，LLM 仅用于摘要、聚类、看图盲区补漏和对话代理，不参与任何打分。

数据总线：

```
Tushare API
    ↓
CSV 本地缓存 (cache/daily/*.csv, cache/index_daily/*.csv)
    ↓
SQLite (cache/alpha_radar.db)
    ↓
Supabase PostgreSQL
    ↓
前端单页应用 (frontend/index.html)
```

---

## 2. 技术栈

### 2.1 后端 / 管线

| 层级 | 技术 |
|------|------|
| 语言 | Python 3.12+ |
| 数据科学 | pandas >= 2.0.0 |
| A 股行情 | tushare >= 1.4.0 |
| 云数据库 | supabase >= 2.0.0 |
| Web 服务 | FastAPI + uvicorn |
| HTTP 客户端 | requests, httpx |
| 环境变量 | python-dotenv |
| 本地存储 | SQLite + CSV |

### 2.2 前端

- 单文件纯静态页面 `frontend/index.html`
- Tailwind CSS（CDN）
- ECharts（CDN）
- Supabase JS SDK（CDN）
- 原生 JavaScript（约 3000 行内联逻辑）
- 部署在 Vercel，通过 `vercel.json` rewrite 代理 `/api/chat`、`/api/health`

### 2.3 外部服务

| 服务 | 用途 |
|------|------|
| Tushare | A 股行情、交易日历、市值 |
| Supabase | 云端 PostgreSQL + 前端只读 |
| DeepSeek | AI 总评、对话代理、Embedding 降级 |
| SiliconFlow / 第三方 Embedding | 主线语义匹配（BAAI/bge-large-zh-v1.5）|
| Qwen-VL | AI 看图 |
| Kimi VL | Qwen-VL 失败时的 fallback |
| 飞书 Open API / 自定义机器人 | 私域小作文抓取、管线完成通知 |
| 雪球 | 大 V 动态抓取 |
| Vercel | 前端静态托管 |
| ECS + Caddy | 对话代理后端部署 |

---

## 3. 项目结构

```
-AlphaRadar/
├── app.py                          # FastAPI 对话代理服务（SSE 流式）
├── cleanup_old_data.py             # 历史数据清理工具（手动）
├── requirements.txt                # Python 依赖
├── CONVENTIONS.md                  # AI 编码契约：SACRED 不变量、模块边界
├── PROMPT.md                       # 新会话启动提示词
│
├── config/
│   ├── settings.py                 # 统一配置与环境变量加载
│   ├── .env.example                # 环境变量模板
│   ├── supabase_schema.sql         # Supabase 建表脚本
│   └── xueqiu_users.json           # 监控的雪球大 V 列表
│
├── docs/                           # 设计文档、会议纪要、审计报告
│   ├── FEATURE_REGISTRY.md         # 功能清单与模块地图（必读）
│   ├── 核心金融业务逻辑与量化算子白皮书.md
│   ├── 会话纪要_*.md
│   └── ...
│
├── frontend/
│   ├── index.html                  # 前端单页应用
│   └── vercel.json                 # Vercel rewrite 配置
│
├── feishu_spider/                  # 独立飞书爬虫
│   ├── main.py
│   ├── feishu_auth.py
│   ├── feishu_service/
│   └── requirements.txt
│
├── src/
│   ├── core/                       # 基础设施
│   │   ├── data_fetcher.py         # Tushare 拉取 + CSV 缓存
│   │   ├── db.py                   # SQLite 连接、建表、upsert
│   │   └── notify.py               # 飞书机器人通知
│   ├── engine/                     # 量化引擎（确定性公式）
│   │   ├── indicators.py           # 技术指标 + 通达信 RS
│   │   ├── strategies.py           # 五道关卡动量粗筛
│   │   ├── feature_extractor.py    # VCP 形态特征
│   │   ├── tech_scorer.py          # 技术面打分
│   │   ├── macro_scorer.py         # 宏观面打分
│   │   ├── sentiment_scorer.py     # 情绪面打分
│   │   └── scoring_engine.py       # 三维融合 + 三维诊断
│   ├── radar/                      # 盘后雷达
│   │   ├── market_radar.py         # 大盘趋势红绿灯状态机
│   │   └── theme_radar.py          # 主线雷达（TOP100 + AI 聚类）
│   ├── crawlers/                   # 外部数据源适配器
│   │   ├── feishu_adapter.py       # 飞书小作文适配 + 缓存
│   │   ├── xueqiu_adapter.py       # 雪球大 V 动态缓存/入库
│   │   └── xueqiu_spider.py        # 雪球爬虫
│   └── ai/                         # LLM 降噪/摘要（不打分）
│       ├── concept_tagger.py
│       ├── sentiment_summarizer.py
│       └── xueqiu_summarizer.py
│
├── scripts/                        # CLI 入口与运维脚本
│   ├── pipeline.py                 # 每日盘后主流程编排
│   ├── scan_market.py              # 全市场扫描
│   ├── scoring_engine.py           # 三维打分 CLI
│   ├── visual_scorer.py            # AI 看图盲区补漏
│   ├── tracker_engine.py           # T+10 MA10 动量追踪器
│   ├── sync_to_supabase.py         # SQLite → Supabase 同步
│   ├── market_radar.py             # 大盘雷达 CLI
│   ├── theme_radar.py              # 主线雷达 CLI
│   ├── preflight.py                # 管线前置校验
│   ├── pre-commit                  # Git hook 模板
│   ├── audit_doc_drift.py          # 文档漂移检测（只读）
│   └── ...                         # 回填、归档、导出等工具脚本
│
└── tests/
    ├── smoke_test.py               # SACRED 不变量冒烟测试
    └── test_v3_engine.py           # V3 打分引擎集成测试
```

---

## 4. 构建、运行与测试命令

### 4.1 环境准备

```powershell
# Windows PowerShell（语句分隔用 ;，不要用 &&）
cd -AlphaRadar
python -m pip install -r requirements.txt
cd feishu_spider; python -m pip install -r requirements.txt; cd ..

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

# 三维打分
python scripts/scoring_engine.py 20260624

# AI 看图盲区补漏
python scripts/visual_scorer.py 20260624

# T+10 动量追踪
python scripts/tracker_engine.py 20260624

# 同步到 Supabase
python scripts/sync_to_supabase.py 20260624

# 飞书小作文抓取（可独立运行）
python feishu_spider/main.py

# 雪球大 V 动态 + 摘要
python scripts/pipeline.py 20260624 --only-xueqiu
```

### 4.4 对话代理服务

```powershell
python app.py
```

- 监听 `http://127.0.0.1:8000`
- 端点：`POST /api/chat`（SSE 流式）、`GET /api/health`
- 前端本地直连 `localhost:8000`，线上通过 Vercel rewrite 到 `https://chat.fanyucai.top`

### 4.5 测试

```powershell
# 冒烟测试（完整模式，约 30 秒，无需 DB/网络）
python tests/smoke_test.py

# 冒烟测试（快速模式）
python tests/smoke_test.py --quick

# V3 打分引擎集成测试（使用 mock 数据）
python tests/test_v3_engine.py

# Tracker 单元测试
python tests/test_tracker_engine.py

# 主线雷达单元测试
python tests/test_theme_radar.py

# 源码 emoji 回归测试
python tests/test_no_emoji.py

# 雪球爬虫单元测试
python tests/test_xueqiu.py

# 管线前置校验
python scripts/preflight.py 20260624
python scripts/preflight.py --quick

# 文档漂移检测（只读）
python scripts/audit_doc_drift.py
```

### 4.6 Git Hook（可选）

```powershell
copy scripts\pre-commit .git\hooks\pre-commit
```

每次 commit 前会自动跑 `tests/smoke_test.py --quick` 和 `scripts/preflight.py --quick`。跳过校验：`git commit --no-verify`。

---

## 5. 代码风格与开发约定

### 5.1 命名

- 文件/目录：小写下划线（`scan_market.py`、`feishu_adapter.py`）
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

- **SACRED 区域禁止改动**：RS 公式、三维权重、共振乘数、数据源（仅 `ts.pro_bar(adj='qfq')`）。
- **模块边界不可越界**：技术面打分、三维诊断必须确定性；AI 看图只补漏不打分；追踪器 T0 只入池不判买点。
- 修改 `signals` 表字段时，必须同步 SQLite schema、Supabase schema、前端解析逻辑。
- 修改 `scoring_json` 结构时，必须同步前端。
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
- 三维权重之和为 1.0。
- 技术面分数 clamp 在 `[0, 100]`。
- 量比 denominator 使用前一日 MA5。
- 追踪器 T0 不触发买点。
- OHLC 与前一日全等时识别为假数据。

### 6.2 前置校验 `scripts/preflight.py`

起飞前多层检查：

- L0：环境变量（`TUSHARE_TOKEN`、`SUPABASE_URL` 等）。
- L1：目标日期是交易日。
- L2：SQLite `signals` 表含必要列。
- L3：`cache/daily/` 缓存存在（仅警告）。
- L4：冒烟测试。
- L5：近 5 个交易日雪球摘要无缺口且覆盖全部配置大V（仅警告）。

`--quick` 只跑 L0。

### 6.3 集成测试 `tests/test_v3_engine.py`

使用 mock/空库测试 V3 打分引擎：技术面区间、情绪空缓存降级、宏观空表兜底、融合 JSON 结构、管线可导入性。

### 6.4 Tracker 测试 `tests/test_tracker_engine.py`

覆盖 T+10 追踪器幂等保护、`--force` 覆盖、BOUNCE 端到端链路、提交后 `tracker_alert_log` 一致性校验。

### 6.5 主线雷达测试 `tests/test_theme_radar.py`

覆盖 AI 聚类结果严格限定在 TOP100、非 TOP100 股票剔除、三级价格回退（labeled → snapshot → daily_indicators）、prompt 约束文案。

### 6.6 源码编码回归测试 `tests/test_no_emoji.py`

扫描 `.py` / `.sh` / `.bat` / `.ps1` 运行时源码文件，禁止 emoji/图标符号，防止 Windows GBK 终端输出异常。

### 6.7 雪球爬虫测试 `tests/test_xueqiu.py`

覆盖 Cookie 解析、HTML 清洗、status 标准化、±7 天窗口过滤、posts_hash、摘要幂等、日缓存脏数据检测、`fetch_xueqiu_posts` force/skip/error 行为。

---

## 7. 安全注意事项

### 7.1 已受保护的敏感信息

- `config/.env` 与所有 `*.env` 已加入 `.gitignore`，**禁止提交真实密钥**。
- `cache/`、`* .db`、调试文件、Vercel 临时目录已忽略。

### 7.2 已知风险点

- **前端硬编码凭据**：`frontend/index.html` 中仍写入了真实的 `SUPABASE_URL` 与 `SUPABASE_KEY`（`publishable/anon` key），当前依赖 Supabase RLS 做只读保护。`CHAT_TOKEN` 已从前端源码中移除，改为首次使用时由用户输入并缓存在浏览器 `localStorage`；后端 `/api/chat` 同时增加了 `Referer/Origin` 白名单校验，进一步降低 Token 泄露后的滥用风险。
- **飞书爬虫写入 `.env`**：`feishu_spider/feishu_service/pull_feishu_messages.py` 运行时会将刷新后的 Token 写回 `.env`，确保该文件不被提交。
- **部署脚本 `scripts/deploy_ecs.sh`** 默认以 root 运行，会修改 systemd/Caddy 配置；仅在受控环境使用。

### 7.3 建议

- 前端 Supabase Key 应使用权限仅限 RLS 读取的 `anon/public` Key，不要把 service_role Key 暴露到客户端。
- `CHAT_TOKEN` 必须通过后端环境变量设置，禁止写回前端源码；部署脚本 `scripts/deploy_ecs.sh` 已取消默认 Token，强制交互式输入。
- 首次使用 AI 对话时浏览器会提示输入 Token，输入后保存在 `localStorage`；清除浏览器数据或更换设备需重新输入。
- 不要在本机或 CI 中打印 `config/.env` 内容。

---

## 8. 部署

### 8.1 前端

`frontend/index.html` + `frontend/vercel.json` 部署到 Vercel。

Windows 一键部署脚本：

```powershell
# 1. 先设置 Vercel Token（仅首次）
[Environment]::SetEnvironmentVariable("VERCEL_TOKEN", "你的Token", "User")

# 2. 重新打开 PowerShell，在项目根目录运行
.\deploy-frontend.ps1
```

脚本会自动进入 `frontend/` 并执行 `npx vercel --prod`。Token 通过环境变量传入，不再出现在命令历史或源码中。

> 注意：首次运行 PowerShell 脚本可能需要调整执行策略，若提示“无法加载脚本”，以管理员身份运行：
> ```powershell
> Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
> ```

线上域名：`https://fanyucai.top`。`vercel.json` 将 `/api/chat` 和 `/api/health` rewrite 到 `https://chat.fanyucai.top`。

### 8.2 对话代理后端

使用 `scripts/deploy_ecs.sh` 一键部署到 Ubuntu ECS：

- 安装 Python、pip、git、Caddy。
- 从 GitHub 拉取代码到 `/opt/alpharadar`。
- 安装依赖（含 `--break-system-packages`）。
- 写入 `config/.env`。
- 配置 Caddy 反向代理 `chat.fanyucai.top` → `127.0.0.1:8000`。
- 创建 systemd 服务 `alpharadar-chat` 并启动。

### 8.3 管线调度

仓库本身不含 cron/systemd timer。建议通过外部调度器（Linux cron、Windows 任务计划、ECS 定时任务）在**每个交易日 17:00** 触发 `python scripts/pipeline.py <date>`。

---

## 9. 关键业务规则速查

| 规则 | 值 / 说明 |
|------|-----------|
| RS 公式 | `RS = ((CLOSE/INDEXC) / SMA(RS1,20) - 1) × 10` |
| 三维权重 | `W_TECH=0.5`，`W_MACRO=0.3`，`W_SENT=0.2` |
| 共振乘数 | 强共振 `Φ=1.15`（macro≥80 ∧ sent≥80）；弱共振 `Φ=1.08`（macro≥65 ∧ sent≥65）|
| 唯一数据源 | `ts.pro_bar(adj='qfq')` 前复权；禁止本地二次复权 |
| 市值前置过滤 | 总市值 ≥ 100亿参与五关粗筛；小盘股仍计算指标 |
| 量比分母 | 前一日 MA5：`vol[-1] / vol_ma5[-2]` |
| 情绪分阶梯 | 0 次=0，1 次=25，2 次=50，3 次=75，≥4 次=100 |
| 追踪器 | T0 仅入池；T1+ 才判买点；状态 `TRACKING`/`DEAD`/`EXPIRED` |

---

## 10. 常见操作

| 目标 | 命令 |
|------|------|
| 跑完当天完整流程 | `python scripts/pipeline.py 20260624` |
| 仅同步云端 | `python scripts/sync_to_supabase.py 20260624` |
| 回填历史指标 | `python scripts/backfill_historical_indicators.py` |
| 回填 market_breadth | `python scripts/compute_historical_breadth.py` |
| 清理旧数据 | `python cleanup_old_data.py` |
| 启动聊天服务 | `python app.py` |
| 验证不变量 | `python tests/smoke_test.py` |
| 检查能否起飞 | `python scripts/preflight.py 20260624` |

---

## 11. 延伸阅读

- `CONVENTIONS.md`：SACRED 不变量、模块边界、修改前检查清单。
- `PROMPT.md`：新会话启动提示词与版本演进。
- `docs/FEATURE_REGISTRY.md`：功能清单、模块地图、表结构。
- `docs/核心金融业务逻辑与量化算子白皮书.md`：公式、参数、业务逻辑。
