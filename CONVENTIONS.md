# AlphaRadar — AI 编码契约（V3.18）

> 面向所有改动本仓库的 AI / 人。违反本文件约定的改动应被拒绝或回滚。
> 功能清单见 `docs/FEATURE_REGISTRY.md`；公式与业务逻辑见 `docs/核心金融业务逻辑与量化算子白皮书.md`。

---

## 0. 架构不变量（SACRED — 禁止回退）

V3.16+ 起系统**纯本地**运行，复盘出口只有两个：

```
Tushare / 雪球
    → pipeline.py
    → SQLite (cache/alpha_radar.db) + CSV 缓存
    → scripts/serve_local.py         (本地 Web 复盘服务 -> frontend/index.html)
    → 飞书机器人 4 条卡片推送          (大盘 / 主线 / 选股 / 大V)
```

**禁止**再引入：Supabase / Vercel / FastAPI 对话代理 / 公网前端部署 / 飞书小作文爬虫 / 云端同步 / 每日静态 HTML 生成（`generate_report_html.py` 已于 V3.17 移除）。
`frontend/index.html`（及 `frontend/js/`）通过 `scripts/serve_local.py` 暴露的 `/api/*` 接口直连 SQLite 动态加载数据。

| 不变量 | 说明 |
|--------|------|
| 唯一行情源 | `ts.pro_bar(adj='qfq')` 前复权（冷启动与除权自愈全量重拉）；日常未除权单日增量允许走 `pro.daily(trade_date=)` + `pro.adj_factor(trade_date=)` 批量校验追加，禁止本地手工二次复权 |
| RS 公式 | `RS1=CLOSE/INDEXC; RSS=SMA(RS1,20); RS=((RS1/RSS)-1)*10` |
| 量比分母 | 前一日 MA5：`vol[-1] / vol_ma5[-2]` |
| AI 不打分 | LLM 只做摘要/聚类/概念标签，不参与确定性打分 |
| 无云依赖 | 不得依赖 Supabase/Vercel/公网服务（Tushare/DeepSeek/飞书 webhook/雪球除外） |

---

## 1. 模块边界

| 目录 | 职责 | 不可做 |
|------|------|--------|
| `src/engine/` | 确定性量化公式 | 不得调 LLM、不得写云端 |
| `src/radar/` | 大盘/主线雷达 | 霸榜值只查本地 SQLite |
| `src/core/` | 数据、DB、飞书推送 | 不得写云端 |
| `src/crawlers/` | 雪球大V | 仅雪球 |
| `src/ai/` | LLM 降噪 | 不改打分结果 |
| `scripts/` | CLI 入口 | 入口保持薄，逻辑进 `src/` |
| `frontend/` | 本地 Web 复盘页面 | 无网络 SDK、无密钥、无对话 |

修改 `signals` 表字段时，必须同步：SQLite schema（`src/core/db.py`）+ 本地服务接口（`scripts/serve_local.py`）+ 前端渲染（`frontend/js/`）。
修改 `scoring_json` 时，同步 concept 写入方与前端/推送解析。
新增/修改 SACRED 相关逻辑，必须补 `tests/smoke_test.py` 断言。

---

## 1.5 全市场数据接入模式（已知最优架构，禁止默认逐股循环）

1. **按 `trade_date` 截面批量拉取**：凡涉及全市场日频/截面数据（日线、`adj_factor`、`daily_basic`、资金流等），优先按交易日一次拉全市场（1~3 次 API），禁止新写 `for ts_code in 5500` 逐股请求循环。
2. **轻量变更检测 + 异常个体回退**：用低成本指纹识别少数变更/异常个体（如 `src/core/ex_div_logic.py` 用 `adj_factor` 变化 + `pre_close` 偏差检出除权股），仅对异常个体回退单票全量接口（如 `pro_bar(adj='qfq')`）自愈，其余直接增量追加，禁止本地手工乘除复权。
3. **判定逻辑纯函数化 + 单测兜底**：把“是否需要回退重拉”的判定抽成无 I/O 纯函数并写入 `tests/smoke_test.py`，消除对静默失真的担忧。

---

## 2. 代码约定

- Python 3.12+；`snake_case` / 类 `PascalCase` / 环境变量 `UPPER_CASE`
- 注释用中文业务语义，技术词保留英文
- 运行时源码（`.py/.ps1/.sh/.bat`）**禁止 emoji**，用 `[OK]` `[WARN]` `[FAIL]`
- PowerShell 语句分隔用 `;`，不用 `&&`
- 修改用精确替换，禁止无故整文件重写
- 密钥只在 `config/.env`（已 gitignore）；禁止打印 `.env`、禁止把 webhook/token 写入源码

---

## 3. 删除清单（禁止复活）

`app.py`、`sync_to_supabase.py`、`supabase_schema.sql`、`feishu_spider/`、`feishu_adapter.py`、`sentiment_only.py`、`sentiment_summarizer.py`、`sentiment_matcher.py`、`audit_doc_drift.py`、`deploy_ecs.sh`、`deploy-frontend.ps1`、`frontend/vercel.json`、`recover_from_supabase.py`、`clean_supabase.py`、`sync_signal_klines.py`、`backfill_matched_essays.py`、`backfill_essay_published_at.py`、Daily Briefing Agent 全家桶、`xueqiu_poc.py`、`recover_xueqiu_summaries.py`。

文档与本清单冲突时，以本清单为准。

---

## 4. 提交前检查

1. `python tests/smoke_test.py --quick`
2. `python tests/test_no_emoji.py`
3. `python scripts/preflight.py <date> --quick`（改管线时跑完整 preflight）
4. FEATURE_REGISTRY / 白皮书 / AGENTS 与代码同 diff 更新
5. 确认无新增 `supabase` / `vercel` / 硬编码密钥

可选 hook：`copy scripts\pre-commit .git\hooks\pre-commit`
