# 雪球大V动态抓取管线接入方案

> **版本**: V2.5 | **起草**: 2026-06-24 | **更新**: 2026-06-27 | **状态**: 已实现
> **性质**: 设计文档
> **范围**: 雪球大V动态采集 → AI 摘要 → 前端"大V"Tab 展示，端到端全链路
> **版本变更**:
> - **V2.0**: 从"V1 只采集不消费"升级为"采集+AI摘要+前端展示"一步到位；新增"大V"Tab、AI 摘要模块、Supabase 同步 AI 总结
> - **V2.1**: 修正实现路径以匹配当前代码结构；按"轻量解耦"原则简化前端展示
> - **V2.2**: `xueqiu_posts.date` 改为动态实际发布日期；摘要改为**交易日汇总模式**
> - **V2.3**: 大V配置迁移到 `config/xueqiu_users.json`；支持每用户 `fetch_limit` / `lookback_days`
> - **V2.4**: 新增 **±7 天窗口过滤**去除置顶帖；新增 `XUEQIU_FAST_TEST` 快速测试模式
> - **V2.5**: `datetime_exact` 二次校验拦截跨天污染；抓取/摘要日志增强；`preflight.py` 新增 L5 大V摘要缺口检查；前端改为**日期瀑布流 + 横向用户标签**
> **评审结论**: 5 项要点全部通过。雪球爬虫与飞书完全平行互不依赖；原始本地+AI总结上云；DeepSeek 做摘要；不参与打分

---

## 0. 背景与目标

### 0.1 现状
- `scripts/xueqiu_poc.py` 已升级为 `XueqiuCrawler` 类，支持多用户、差异化条数、相对时间解析、优雅降级。
- 抓取验证通过：能拿到登录态大V近 10 条动态的正文/时间/点赞/讨论/转发，并解析为绝对日期。

### 0.2 目标
**本期必达（一步到位）**：
1. 雪球大V动态从"可复用爬虫模块"升级为"管线的标准采集+AI分析步骤"
2. DeepSeek AI 对每个大V当日动态做分析提取总结
3. 前端首页新增"大V"Tab（与大盘/主线/选股并列），展示 AI 总结
4. 原始内容存本地 SQLite，AI 总结同步 Supabase，前端只显示 AI 总结

**明确不做**：
- ❌ 大V数据**不参与三维打分**——不影响 `S_sent`、不进 `sentiment_scorer`、不改 `signals` 表
- ❌ 不做"大V可信度评分"
- ❌ 不显示在"小作文"Tab——独立"大V"Tab
- ❌ 不做定时高频抓取（每日一次，复用 pipeline 17:00 时间窗）
- ❌ 原始内容不上云（隐私+存储成本考量）

---

## 1. 总体设计思路

### 1.1 核心架构：采集 → AI 分析 → 云端展示

```
┌─────────────────┐    ┌──────────────────┐    ┌─────────────────┐
│  XueqiuCrawler  │ →  │ xueqiu_adapter   │ →  │ xueqiu_summarizer│
│  (底层爬虫)      │    │ (适配层:缓存/入库)│    │ (DeepSeek AI摘要)│
│  scripts/        │    │ src/crawlers/     │    │ src/engine/      │
└─────────────────┘    └──────────────────┘    └────────┬────────┘
                                                         │
                               ┌─────────────────────────┤
                               ↓                         ↓
                    ┌──────────────────┐    ┌──────────────────┐
                    │ SQLite 本地       │    │ Supabase 云端     │
                    │ xueqiu_posts 表   │    │ xueqiu_summaries  │
                    │ (原始内容)        │    │ (AI 总结)         │
                    └──────────────────┘    └──────────────────┘
                                                         │
                                                         ↓
                                               ┌──────────────────┐
                                               │ 前端 "大V" Tab    │
                                               │ (读 Supabase)     │
                                               └──────────────────┘
```

**数据分层原则**：
| 层级 | 数据 | 存储位置 | 理由 |
|------|------|---------|------|
| 原始层 | 大V动态全文 | 本地 SQLite | 隐私安全、存储成本、调试可查 |
| 分析层 | AI 总结 | Supabase 云端 | 前端消费、体量小（每大V ~200 字） |
| 展示层 | AI 总结 + 互动数据 | 前端 "大V" Tab | 用户看到的是加工后的信息 |

### 1.2 复用现有范式

| 维度 | 飞书私域 | 雪球大V | 复用点 |
|------|---------|--------|--------|
| 底层爬虫 | `feishu_spider/` | `xueqiu_poc.py` | Cookie 注入 + 反爬 + 降级 |
| 适配层 | `feishu_adapter.py` | `xueqiu_adapter.py` | 日缓存 + 全量累积 + 噪音过滤 |
| AI 摘要 | Agent D (sentiment_summarizer) | `xueqiu_summarizer.py` | DeepSeek Prompt + 截断 + 降级 |
| 云端同步 | `sync_to_supabase.py` → signals | 同脚本 → xueqiu_summaries | 复用 upsert 批量写入 |

### 1.3 与现有模块的边界

| 边界 | 说明 |
|------|------|
| **与飞书私域** | 完全独立。飞书 → `sentiment_scorer` → `S_sent`；雪球 → 独立 Tab 展示，不进打分 |
| **与 signals 表** | 雪球数据不写入 signals，不污染主信号表 |
| **与 scoring_engine** | 雪球数据不参与三维打分，零影响 |
| **与前端"小作文"Tab** | 不合并，独立"大V"Tab |

---

## 2. 文件结构与代码骨架

### 2.1 新增/修改文件清单

| 文件路径 | 状态 | 行数估计 | 职责 |
|---------|------|---------|------|
| `scripts/xueqiu_poc.py` | **保留薄 CLI** | ~50 | 向后兼容的 CLI 入口，import 新位置的 `XueqiuCrawler` |
| `src/crawlers/xueqiu_spider.py` | **从 scripts 下沉** | ~600 | `XueqiuCrawler` 核心爬虫类（原 `xueqiu_poc.py` 主体） |
| `src/crawlers/xueqiu_adapter.py` | **新增** | ~250 | 适配层：日缓存、写入 SQLite、按大V分组、幂等摘要检查 |
| `src/ai/xueqiu_summarizer.py` | **新增** | ~180 | DeepSeek AI 摘要：交易日汇总模式，对每个大V动态总结 |
| `config/xueqiu_users.json` | **新增** | - | 大V清单：user_id / name / fetch_limit / lookback_days |
| `config/settings.py` | **小改** | +20 | 新增 `XUEQIU_*` 配置项；从 JSON 加载用户清单 |
| `config/.env` | **小改** | +5 | 新增 `XUEQIU_COOKIE_STR` / `XUEQIU_FETCH_LIMIT` / `XUEQIU_LOOKBACK_DAYS` |
| `scripts/pipeline.py` | **小改** | +35 | 新增 Step 2b(抓取) + Step 2c(AI摘要) + `--skip-xueqiu` |
| `src/core/db.py` | **小改** | +55 | 新增 `xueqiu_posts` 表 + `xueqiu_summaries` 表（含 `posts_hash`） |
| `scripts/sync_to_supabase.py` | **小改** | +30 | 新增 `xueqiu_summaries` 表同步 |
| `config/supabase_schema.sql` | **小改** | +25 | 新增 `xueqiu_summaries` 建表 SQL（含 `posts_hash`） |
| `frontend/` | **新增** | - | 前端"大V"Tab（独立开发） |
| `docs/FEATURE_REGISTRY.md` | **小改** | +60 | 新增章节 |
| `docs/核心金融业务逻辑与量化算子白皮书.md` | **小改** | +80 | 新增模块章节 |
| 本文档 | **重写** | ~650 | V2.1 设计文档 |

### 2.2 关键代码骨架

#### 2.2.1 `src/crawlers/xueqiu_adapter.py` 适配层

对标 `feishu_adapter.py`，负责缓存管理和数据库写入。

```python
def fetch_xueqiu_posts(target_date: str | None = None) -> list[dict]:
    """拉取指定日期所有监控大V的最近动态。
    有缓存读缓存，无缓存启动爬虫。
    爬虫返回后先过滤超出 target_date ± 7 天的置顶帖，再写入 SQLite + 日缓存。
    """


def _filter_posts_by_date_window(posts: list, target_date: str, days: int = 7) -> list:
    """过滤掉距离 target_date 超过 days 天的动态（置顶帖/精华帖）。"""


def get_xueqiu_posts_for_summary(target_date: str, lookback_days: int = 3) -> dict[str, list[dict]]:
    """从 SQLite 读取 target_date 及之前 lookback_days 天内每个大V的动态，供 AI 摘要消费。
    
    Returns:
        {"user_id": [post1, post2, ...], ...}
    """


def get_xueqiu_summary_text(target_date: str | None = None) -> str:
    """拼接雪球大V动态文本（供 AI 摘要 Prompt 使用）。
    
    Returns:
        多行字符串，每个大V一个区块：
        ═══ metalslime (2292705444) ═══
        [09:30] 今天市场...
        [14:00] 关注半导体...
    """
```

#### 2.2.2 `src/ai/xueqiu_summarizer.py` AI 摘要模块

对标 `src/ai/sentiment_summarizer.py`（Agent D），用 DeepSeek 对每个大V当日动态做分析提取总结。放置于 `src/ai/` 目录而非 `src/engine/`，以保持 LLM 模块与确定性计算引擎的边界清晰。

```python
XUEQIU_SYSTEM_PROMPT = """你是一位资深A股市场分析师。你的任务是从雪球大V的当日动态中提取有价值的投资信息。

分析要求：
1. 过滤掉无实质内容的闲聊、情绪宣泄、日常感慨、纯表情、图片占位
2. 提取以下有价值信息：
   - 明确提到的行业/板块/概念
   - 具体提到的股票名称/代码
   - 市场观点（看多/看空/中性）及逻辑
   - 关键数据或指标引用
3. 如有大V对市场的整体判断，优先提取
4. 如有具体操作建议（买入/卖出/观望），标注出来
5. **不限制字数**，以"去掉废话后的简洁完整"为准，分点罗列

输出格式（严格 JSON）：
{
    "summary": "一句话总结（简洁，不硬限字数）",
    "key_points": ["要点1", "要点2", ...],
    "mentions": {
        "stocks": ["股票名:代码", ...],
        "sectors": ["行业/板块名", ...]
    },
    "action_signals": ["操作建议1", ...]
}
"""

MAX_CONTENT_CHARS = 3000  # 单个大V当日动态总字数上限（超出截断）


def summarize_user_posts(user_name: str, user_id: str, posts: list[dict]) -> dict | None:
    """对单个大V的当日动态调用 DeepSeek 生成 AI 摘要。
    
    Returns:
        {
            "date": str,
            "user_id": str,
            "user_name": str,
            "summary": str,           # 一句话总结
            "key_points": list[str],   # 要点列表
            "mentions_stocks": list,   # 提及股票
            "mentions_sectors": list,  # 提及行业
            "action_signals": list,    # 操作建议
            "post_count": int,         # 当日动态数
            "model": str,             # 使用的模型名
            "generated_at": str,       # 生成时间 ISO
        }
    """


def batch_summarize(target_date: str) -> list[dict]:
    """批量处理所有大V的当日动态摘要。"""
```

**关键设计**：
- **结构化输出**：AI 返回 JSON（非自由文本），前端可直接渲染
- **严格交易日汇总模式（V2.5）**：仅汇总**真实发布日期等于 `target_date`** 的动态；`lookback_days` 只决定爬虫抓取深度，不再参与摘要拼接
- **`datetime_exact` 二次校验（V2.5）**：过滤条件为 `p.date == target_date AND p.datetime_exact.startswith(target_date)`，用于拦截历史 `date` 字段写入错误导致的跨天污染
- **`posts_hash` 幂等**：基于过滤后的 posts 计算，同一交易日重复跑管不会重复调用 DeepSeek
- **过滤废话**：Prompt 明确要求"过滤闲聊、情绪宣泄"
- **提及提取**：自动识别大V提到的股票/行业，方便前端高亮
- **降级**：DeepSeek API 失败 → 摘要为空，该大V在前端显示"暂无摘要"

#### 2.2.3 `src/core/db.py` 新增两张表

```python
# ── 原始内容表（本地）──
# date 字段取每条动态 datetime 的实际日期，而不是 target_date
_SQL_XUEQIU_POSTS = """
CREATE TABLE IF NOT EXISTS xueqiu_posts (
    date            TEXT,        -- 动态实际发布日期 YYYY-MM-DD
    user_id         TEXT,
    user_name       TEXT,
    post_id         TEXT,
    datetime        TEXT,        -- 精确时间 ISO
    relative_time   TEXT,
    content         TEXT,
    content_hash    TEXT,
    like_count      INTEGER DEFAULT 0,
    comment_count   INTEGER DEFAULT 0,
    repost_count    INTEGER DEFAULT 0,
    post_url        TEXT,
    fetched_at      TEXT,
    PRIMARY KEY (post_id)
);
CREATE INDEX IF NOT EXISTS idx_xueqiu_date ON xueqiu_posts(date);
CREATE INDEX IF NOT EXISTS idx_xueqiu_user ON xueqiu_posts(user_id);
"""

# ── AI 摘要表（同步 Supabase）──
# posts_hash: 当日该大V所有动态 content_hash 拼接后的 MD5，用于 AI 摘要幂等缓存
_SQL_XUEQIU_SUMMARIES = """
CREATE TABLE IF NOT EXISTS xueqiu_summaries (
    date            TEXT,
    user_id         TEXT,
    user_name       TEXT,
    summary         TEXT,
    key_points      TEXT,          -- JSON array string
    mentions_stocks TEXT,          -- JSON array string
    mentions_sectors TEXT,         -- JSON array string
    action_signals  TEXT,          -- JSON array string
    post_count      INTEGER DEFAULT 0,
    posts_hash      TEXT,          -- 动态指纹，避免重复调用 DeepSeek
    model           TEXT,
    generated_at    TEXT,
    PRIMARY KEY (date, user_id)
);
"""
```

**关键区分**：
- `xueqiu_posts`：原始内容，**只存本地**，不同步 Supabase
- `xueqiu_summaries`：AI 摘要，**同步 Supabase**，前端消费

#### 2.2.4 `config/supabase_schema.sql` 新增

```sql
CREATE TABLE IF NOT EXISTS xueqiu_summaries (
    date            TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    user_name       TEXT,
    summary         TEXT,
    key_points      JSONB DEFAULT '[]',
    mentions_stocks JSONB DEFAULT '[]',
    mentions_sectors JSONB DEFAULT '[]',
    action_signals  JSONB DEFAULT '[]',
    post_count      INTEGER DEFAULT 0,
    posts_hash      TEXT,          -- 动态指纹，AI 摘要幂等缓存
    model           TEXT,
    generated_at    TEXT,
    PRIMARY KEY (date, user_id)
);

-- RLS 策略：公开只读
ALTER TABLE xueqiu_summaries ENABLE ROW LEVEL SECURITY;
CREATE POLICY "公开只读" ON xueqiu_summaries FOR SELECT USING (true);
```

#### 2.2.5 `scripts/pipeline.py` 新增两步

```python
# Step 2b: 雪球大V动态抓取（与飞书完全平行，互不依赖）
# 飞书挂了 → 雪球照跑；雪球挂了 → 飞书照跑
if skip_xueqiu:
    results["xueqiu"] = {"success": True, "duration": 0, "message": "Skipped"}
else:
    xueqiu_cmd = [sys.executable, "src/crawlers/xueqiu_adapter.py", date]
    results["xueqiu"] = _run_step("Step 2b/7: 雪球大V动态抓取", xueqiu_cmd, timeout=300)

# Step 2c: 雪球大V AI 摘要（依赖 Step 2b 的产出，2b 失败则跳过）
# 与飞书/sentiment_scorer/scoring_engine 完全无依赖关系
if skip_xueqiu or not results.get("xueqiu", {}).get("success"):
    results["xueqiu_summary"] = {"success": True, "duration": 0, "message": "Skipped"}
else:
    summary_cmd = [sys.executable, "src/ai/xueqiu_summarizer.py", date]
    results["xueqiu_summary"] = _run_step("Step 2c/7: 雪球大V AI 摘要", summary_cmd, timeout=300)
```

**步骤位置说明**：
- Step 2b/2c 均位于 `scan_ok` 阻断检查之前，与 Step 2 飞书处于同一独立层级。
- 即使 `scan_market.py` 失败，雪球抓取与摘要仍可独立执行（不依赖 signals/market_breadth 等 scan 产出）。
- 编号避开 Step 5c/7，因为 `tracker_engine.py`（T+10 MA10 动量追踪）已占用 Step 5c/7。

#### 2.2.6 前端"大V"Tab 设计

与大盘/主线/选股并列的第四个 Tab。

**数据源**：`Supabase.xueqiu_summaries`（按日期查询）

**布局（V2.5 日期瀑布流 + 横向用户标签）**：
```
┌─────────────────────────────────────────────────────────┐
│  [大盘]  [主线]  [选股]  [大V]                          │
├─────────────────────────────────────────────────────────┤
│                                                         │
│  ┌─────────────────────────────────────────────┐        │
│  │ 📅 2026-06-26                               │        │
│  │ 摘要生成于 2026-06-27 08:33                 │        │
│  │ ─────────────────────────────────────────   │        │
│  │  [metalslime] [Joshua_ss] [冲向流动性] ...  │        │
│  │ ─────────────────────────────────────────   │        │
│  │                                             │        │
│  │  metalslime                                 │        │
│  │  市场缩量震荡，关注半导体设备国产替代机会     │        │
│  │                                             │        │
│  │  • 北方华创订单超预期，设备板块可能有行情     │        │
│  │  • 光伏硅料价格继续下行，观望为主            │        │
│  │                                             │        │
│  │  📊 3 条动态                                │        │
│  │                                             │        │
│  └─────────────────────────────────────────────┘        │
│                                                         │
│  ┌─────────────────────────────────────────────┐        │
│  │ 📅 2026-06-25                               │        │
│  │ 摘要生成于 2026-06-26 08:31                 │        │
│  │  [Joshua_ss] [Veget] [慢就是快sj] ...       │        │
│  │  ...                                        │        │
│  └─────────────────────────────────────────────┘        │
│                                                         │
└─────────────────────────────────────────────────────────┘
```

**卡片字段映射**：

| 前端显示 | 字段 | 来源 | 说明 |
|---------|------|------|------|
| 日期卡片标题 | `date` | Supabase | 交易日 |
| 卡片头部生成时间 | `generated_at`（该日期下最晚值） | Supabase | 切换用户时不跳动 |
| 用户标签 | `user_name` | Supabase | 仅展示当日有数据的大V |
| 一句话总结 | `summary` | DeepSeek AI | 简洁概括，不硬限字数 |
| 要点列表 | `key_points` | DeepSeek AI | 分点罗列，去掉废话后保留 |
| 动态数 | `post_count` | Supabase | 当日动态数 |

**不做的事**：
- ❌ 股票跳转/高亮
- ❌ 行业/板块标签特殊样式
- ❌ 与"选股"Tab 联动
- ❌ 展示原始大V动态全文

> 设计意图：大V Tab 作为**独立阅读区**，用户只看 AI 提炼后的要点，不进入其他功能流。

**交互（V2.5）**：
- 日期瀑布流：按交易日（`date`）纵向排列卡片，最新日期在上
- 横向用户标签：单张卡片内用标签切换当天不同大V；无数据大V不显示
- 左右滑动：内容区支持滑动手势切换用户
- 纯文字展示，不做股票跳转，不与其他 Tab 耦合
- 无 AI 摘要时显示"暂无摘要"（管线未跑或 AI 失败）

---

## 2.3 可观测性与健壮性（V2.5）

### 2.3.1 抓取层日志

`src/crawlers/xueqiu_adapter.py` 在 `fetch_xueqiu_posts()` 后调用 `_log_fetch_summary()`，按用户打印：

- 缓存命中 / 重新抓取来源
- 目标范围动态总数
- `target_date` 当天命中条数
- 当天 0 条时 WARN
- 最新帖日期比 `target_date` 新超过 1 天时提示可能漏抓历史 post

示例输出：
```
[XUEQIU-CACHE] 用户汇总 (cache，目标日期 2026-06-26):
  [OK] metalslime: 共 7 条目标范围动态，3 条命中 2026-06-26
  [OK] 慢就是快sj: 共 2 条目标范围动态，0 条命中 2026-06-26
    [WARN] 慢就是快sj 在 2026-06-26 无动态
```

### 2.3.2 摘要层日志

`src/ai/xueqiu_summarizer.py` 对每个用户打印完整生命周期：

```
[XUEQIU-AI] 处理 metalslime（范围 7 条 → 过滤后 3 条）
    INFO posts_hash 命中缓存，跳过 DeepSeek
[XUEQIU-AI] 处理 慢就是快sj（范围 2 条 → 过滤后 0 条）
    INFO 该用户 2026-06-26 当天无动态，跳过摘要
```

### 2.3.3 前置检查 L5

`scripts/preflight.py` 新增 `check_l5_xueqiu_gaps(date)`：

- 检查最近 5 个交易日是否都有 `xueqiu_summaries` 记录
- 缺失时打印补跑命令：
  ```
  python scripts/pipeline.py 20260625
  python scripts/pipeline.py 20260624
  ```
- 通过状态为 `[WARN]`（不阻塞管线），提醒运维人员手动补跑

### 2.3.4 设计局限（方案 A）

- 若某天未跑管线，次日补跑时爬虫的 `fetch_limit` 可能无法覆盖到前一天的全部动态，导致该交易日摘要缺失
- 周末/节假日动态不会自动合并到下一交易日；如需展示必须单独跑对应日期管线
- 目前仍需人工每日触发管线，未实现自动调度

---

## 3. 数据流（端到端）

### 3.1 正常路径（17:00 定时执行）

```
17:00:00  pipeline.py 启动
17:00:01  Step 1/7: scan_market.py（30~60min）
17:30:00  Step 2/7: feishu_adapter.py（~30s）
17:30:30  Step 2b/7: xueqiu_adapter.py（~80s，5个用户）
              ├─ XueqiuCrawler 启动 Chrome
              ├─ 批量抓取 5 个大V各 N 条动态（高活跃大V可配 50 条）
              ├─ 过滤超出 target_date ± 7 天的置顶帖/精华帖
              ├─ 写入日缓存 JSON + 全量累积 JSON
              ├─ upsert 到 SQLite xueqiu_posts 表（date 取实际发布日期）
              └─ 关闭 Chrome
17:32:00  Step 2c/7: xueqiu_summarizer.py（~60s，5个大V × DeepSeek）
              ├─ 从 SQLite 读取 target_date 及之前 max(lookback_days) 天每个大V的动态
              ├─ 按每个大V自己的 lookback_days 过滤
              ├─ 计算 posts_hash 与 xueqiu_summaries 已有摘要比对
              │     ├─ hash 命中 → 跳过 AI
              │     └─ hash 变化 → 调用 DeepSeek
              ├─ 解析 JSON 响应 → 结构化摘要
              ├─ 写入 SQLite xueqiu_summaries 表（date = target_date）
              └─ 5 个大V全部完成
17:35:00  Step 3/7: market_radar.py
17:38:00  Step 4/7: theme_radar.py
17:43:00  Step 5/7: scoring_engine.py（sentiment_scorer 仍只用飞书）
17:53:00  Step 5b/7: visual_scorer.py
17:55:00  Step 5c/7: tracker_engine.py（T+10 MA10 动量追踪）
18:00:00  Step 6/7: sync_to_supabase.py
              ├─ signals / market_breadth 等照常同步
              └─ 新增: xueqiu_summaries 表同步到 Supabase
18:10:00  Step 7/7: app.py 后台启动
18:10:05  结束

用户打开前端 → "大V" Tab → 从 Supabase 读 xueqiu_summaries → 渲染卡片
```

### 3.2 失败降级路径

| 失败场景 | 处理 | 前端表现 |
|---------|------|---------|
| Cookie 过期 | Step 2b 该用户跳过，其他用户正常 | 该大V无数据，不显示卡片 |
| WAF 拦截 | Step 2b 整步 fail | 当日"大V"Tab 无数据 |
| Chrome 启动失败 | Step 2b 整步 fail | 同上 |
| Step 2b 失败 | Step 5c 自动跳过 | 同上 |
| DeepSeek API 失败 | 该大V摘要为空，其他继续 | 该大V显示"暂无摘要" |
| DeepSeek 返回格式错误 | 解析失败，摘要为空 | 同上 |
| Supabase 同步失败 | 本地已有摘要，可重试 | 当日"大V"Tab 无数据（云端无） |

### 3.3 缓存命中路径

```
第二次执行（同一天）:
  - xueqiu_adapter: 检查日缓存 JSON → 有则跳过爬虫（~0.5s）
  - xueqiu_summarizer: 计算 posts_hash，与 SQLite xueqiu_summaries 已有 hash 比对 → 命中则跳过 AI（~0.1s）
  - 总耗时: ~1s
```

**幂等缓存说明**：
- `posts_hash` = 过滤后（lookback_days 窗口内）该大V所有动态 `content_hash` 按时间排序后拼接的 MD5。
- 若大V在汇总窗口内无新动态（或动态内容未变），第二次运行不会重复调用 DeepSeek。
- 周末/假期补抓数据后，过滤后 posts 变化 → hash 变化 → 自动重新生成摘要。
- 该机制同时避免"管线重跑"和"节假日无动态"场景下的无效 AI 调用。

---

## 4. 上下游影响

### 4.1 对现有模块的影响

| 模块 | 影响 | 处置 |
|------|------|------|
| `pipeline.py` | +2 步调度 | Step 2b(抓取) + Step 2c(AI摘要) |
| `feishu_adapter.py` | 无 | 完全独立 |
| `sentiment_scorer.py` | 无 | 雪球数据不进情绪打分 |
| `scoring_engine.py` | 无 | `S_sent` 仍只来自飞书 |
| `signals` 表 | 无 | 雪球数据不写 signals |
| `sync_to_supabase.py` | +1 表同步 | 新增 `xueqiu_summaries` |
| 前端 | **新增 Tab** | "大V"Tab + 卡片组件 |
| Supabase | **新增表** | `xueqiu_summaries` |

**关键边界**：雪球模块**完全不触碰打分逻辑和 signals 表**，风险隔离。

### 4.2 对管线时序的影响

| 新增步骤 | 耗时 | 占比 |
|---------|------|------|
| Step 2b 抓取 | ~80s (5人) | 1.9% |
| Step 2c AI摘要 | ~60s (5人×12s/人) | 1.4% |
| **合计** | ~140s | **3.3%** |

### 4.3 对 AI 调用成本的影响

| 项目 | 估算 |
|------|------|
| 每大V动态字数 | ~500~2000 字 |
| 每大V Prompt 总字数 | ~2500 字（含 System Prompt + 动态） |
| 5 个大V/天 | ~12500 字/天 |
| DeepSeek 定价 | 输入 ¥1/M token，输出 ¥2/M token |
| **日成本** | **< ¥0.1** |

### 4.4 对 Supabase 存储的影响

| 项目 | 估算 |
|------|------|
| 每大V摘要 | ~500 字节 |
| 5 个大V/天 | ~2.5 KB/天 |
| 年存储 | ~0.9 MB |
| **影响** | **可忽略** |

---

## 5. 风险评估

### 5.1 雪球反爬升级（**高风险**，发生概率极低）

与 V1.1 方案相同，V1 阶段每日 1 次、5 用户、3~8s 间隔，预计半年内安全。

**降级**：被反爬 → Step 2b fail → Step 5c 跳过 → 前端"大V"Tab 无数据 → 不影响其他 Tab。

### 5.2 Cookie 失效（**中高风险**，每月一次）

与 V1.1 相同，检测登录页重定向 → 跳过该用户 → 人工更新 `.env`。

### 5.3 DeepSeek API 不稳定（**中风险**）

**风险描述**：DeepSeek API 超时/限流/格式错误。

**应对**：
- 单大V摘要失败 → 跳过，其他继续
- API Key 未配置 → 整步跳过（与 `DEEPSEEK_API_KEY` 缺失行为一致）
- JSON 解析失败 → 摘要为空，前端显示"暂无摘要"
- 超时 30s/人，5 人总计 150s 上限

### 5.4 AI 摘要质量（**中风险**）

**风险描述**：DeepSeek 提取的信息不准确、遗漏、幻觉。

**应对**：
- Prompt 明确要求"仅从原文提取，不得推测"
- 输出含 `mentions_stocks` 和 `mentions_sectors`，可人工核对
- V1 阶段用户可同时查看原文（本地缓存）与 AI 总结对比
- 持续优化 Prompt（迭代调整）

### 5.5 前端"大V"Tab 数据缺失（**低风险**）

**风险描述**：管线未跑/失败导致云端无数据。

**应对**：
- 前端显示"今日暂无大V动态"提示
- 按日期选择器可回看历史数据
- 与"选股"Tab 无数据时的处理逻辑一致

### 5.6 风险等级总览

| 风险 | 等级 | 前端影响 | 应急预案 |
|------|------|---------|---------|
| 雪球反爬 | 高 | 大V Tab 无数据 | 不影响其他 Tab |
| Cookie 失效 | 中高 | 个别大V缺失 | 人工更新 .env |
| DeepSeek 不稳定 | 中 | 个别大V无摘要 | 降级显示 |
| AI 摘要质量 | 中 | 信息不准 | Prompt 迭代 |
| 前端数据缺失 | 低 | 空状态提示 | 与现有逻辑一致 |

---

## 5.5 日期处理与汇总策略（V2.2）

### 5.5.1 问题背景

雪球 API 返回的是"最近 N 条"动态，不限于 `target_date` 当天。早期实现把 `xueqiu_posts.date` 统一写成 `target_date`，导致：
- 跑 `2026-06-24` adapter 时，抓到的 0625/0626 动态被错误写入 `date=2026-06-24`
- 跑 `2026-06-26` adapter 时，这些动态被 `content_hash` 去重，结果 0626 只剩极少数新数据

### 5.5.2 V2.2 解决方案

**入库日期真实化**：
- `xueqiu_posts.date` 取每条动态 `datetime_exact` 的实际日期
- 例如：0624 adapter 抓到的 0626 动态，会正确写入 `date=2026-06-26`

**交易日汇总模式**：
- `xueqiu_summarizer.py` 读取 `[target_date - max_lookback_days, target_date]` 范围内的全部 posts
- 按每个大V自己的 `lookback_days` 过滤（cutoff 基于 `target_date`）
- 生成 `target_date` 的摘要，存入 `xueqiu_summaries`

**周末补抓可用**：
- 周六跑 `xueqiu_adapter.py 2026-06-28` → 数据写入 `date=2026-06-28`
- 周日跑 `xueqiu_adapter.py 2026-06-29` → 数据写入 `date=2026-06-29`
- 下周一跑 pipeline → summarizer 读 0627~0630，自动汇总周末内容进周一摘要

**posts_hash 幂等刷新**：
- `posts_hash` 基于过滤后的 posts 计算
- 周末补数据后，过滤后 posts 变化 → hash 变化 → 自动重新调 DeepSeek

---

## 6. 抓取策略与日期区分

> 核心结论：
> - 雪球没有"按日期筛选"的 API，只能"抓最新 N 条 + 按日期过滤"
> - 每用户默认 10 条，高活跃大V 可配 50 条
> - 反爬看的是**请求次数**（1 次页面访问），不是解析条数——50 条和 10 条对雪球服务器完全一样
> - 50 条需要额外滚动触发懒加载（~3~5 次），单用户耗时从 ~10s 涨到 ~30s
> - 5 人以内反爬安全，用户间 3~8s 随机间隔（生产）；`XUEQIU_FAST_TEST=1` 时缩短到 0.5s，仅用于本地验证

### 6.1 推荐配置

大V清单统一放在 `config/xueqiu_users.json`：

```json
[
  {"user_id": "2292705444", "name": "metalslime", "fetch_limit": 50, "lookback_days": 3},
  {"user_id": "6644712356", "name": "Joshua_ss", "fetch_limit": 10, "lookback_days": 3},
  {"user_id": "1877851541", "name": "冲向流动性", "fetch_limit": 15, "lookback_days": 3},
  {"user_id": "1881623904", "name": "慢就是快sj", "fetch_limit": 5, "lookback_days": 3},
  {"user_id": "6286594726", "name": "Veget", "fetch_limit": 10, "lookback_days": 3}
]
```

`.env` 保留全局默认值：

```env
XUEQIU_COOKIE_STR=...
XUEQIU_FETCH_LIMIT=10
XUEQIU_LOOKBACK_DAYS=3
```

| 大V 活跃度 | 推荐 fetch_limit | 推荐 lookback_days | 单用户耗时 | 理由 |
|-----------|-----------------|-------------------|-----------|------|
| 高活跃（日均 ≥20 条） | 50 | 2~3 | ~30s | 覆盖当日 + 周末/假期汇总 |
| 普通大V（日均 1~5 条） | 10（默认） | 3 | ~10s | 覆盖近 3~5 天 |
| 低活跃（几天才发 1 条） | 10 | 3~5 | ~10s | 覆盖近 1~2 周 |

### 6.2 快速测试模式

本地验证链路时可开启快速模式，缩短用户间/翻页间延迟：

```powershell
$env:XUEQIU_FAST_TEST='1'
python src/crawlers/xueqiu_adapter.py 2026-06-26
```

生产 pipeline 不要设置此变量，保持正常 3~8s 用户间延迟。

---

## 7. 测试与验证方案

### 7.1 单元测试

```python
# tests/test_xueqiu.py
def test_parse_relative_time():
    """相对时间解析：刚刚/分钟前/昨天/天前/绝对日期"""

def test_parse_timeline_item():
    """动态解析：置顶跳过/空内容跳过/正常提取"""

def test_summarize_user_posts():
    """AI 摘要：正常/空动态/API失败"""
```

### 7.2 集成测试

```bash
# 1. 爬虫回归
python scripts/xueqiu_poc.py --user-ids 2292705444 --limit 10

# 2. 适配层冒烟
python src/crawlers/xueqiu_adapter.py 2026-06-26

# 2b. 快速测试模式（缩短延迟，仅本地验证）
$env:XUEQIU_FAST_TEST='1'
python src/crawlers/xueqiu_adapter.py 2026-06-26

# 3. AI 摘要
python src/ai/xueqiu_summarizer.py 2026-06-26

# 4. 数据库验证
sqlite3 cache/alpha_radar.db "SELECT * FROM xueqiu_summaries WHERE date='20260624';"

# 5. Supabase 同步
python scripts/sync_to_supabase.py --table xueqiu_summaries

# 6. 管线全流程
python scripts/pipeline.py 20260624

# 7. 前端验证
# 打开前端 → "大V" Tab → 确认显示 AI 摘要卡片
```

### 7.3 灰度上线

| 阶段 | 操作 | 监控项 |
|------|------|-------|
| Day 0 | 后端代码合并到 main | 管线跑通 |
| Day 1 | 本地完整跑一次 | AI 摘要质量人工 review |
| Day 2~3 | 观察 2 天稳定性 | 抓取/摘要成功率 > 80% |
| Day 4 | 前端"大V"Tab 上线 | 前端数据正常展示 |
| Day 5~7 | 灰度观察 | 用户反馈 |

**回滚条件**：抓取/摘要成功率 < 50% → 移除 Step 2b + 5c 调度

---

## 8. 实施步骤

| 序号 | 任务 | 依赖 |
|------|------|------|
| 1 | `config/settings.py` + `.env` 新增配置；`config/xueqiu_users.json` 大V清单 | - |
| 2 | `src/core/db.py` 新增 xueqiu_posts + xueqiu_summaries 表 | - |
| 3 | `src/crawlers/xueqiu_adapter.py` 适配层（含日期真实化、±7天过滤） | 1, 2 |
| 4 | `src/ai/xueqiu_summarizer.py` AI 摘要（含交易日汇总模式） | 2 |
| 5 | `scripts/pipeline.py` 接入 Step 2b + 2c | 3, 4 |
| 6 | `config/supabase_schema.sql` + `sync_to_supabase.py` 同步 | 2 |
| 7 | 前端"大V"Tab 开发 | 6 |
| 8 | 单元测试 + 集成测试 | 3, 4, 5 |
| 9 | 文档更新（FEATURE_REGISTRY + 白皮书 + 本方案） | 1~8 |

---

## 9. 与 V1.1 方案的关键差异

| 维度 | V1.1 方案 | V2.0 | V2.1 | V2.2 | V2.3 | V2.4 |
|------|----------|------|------|------|------|------|
| 前端展示 | 无 | 新增"大V"Tab | 纯文字解耦 | — | — | — |
| AI 摘要 | 无 | 本期必达 | 结构化 JSON | 交易日汇总模式 | — | — |
| Supabase | 不上云 | AI 摘要上云 | — | — | — | — |
| 数据消费 | 只采集不消费 | 采集+AI分析+前端展示 | — | 周末补抓可汇总 | — | — |
| date 字段 | — | target_date | target_date | 实际发布日期 | 实际发布日期 | 实际发布日期 |
| 配置 | — | .env | .env | .env | `xueqiu_users.json` | `xueqiu_users.json` |
| 置顶帖过滤 | 无 | 无 | 无 | 无 | 无 | ±7 天窗口过滤 |
| 快速测试模式 | 无 | 无 | 无 | 无 | 无 | `XUEQIU_FAST_TEST` |
| 参与打分 | 不参与 | **仍不参与** | **仍不参与** | **仍不参与** | **仍不参与** | **仍不参与** |
| 管线步数 | +1 步（Step 2b） | +2 步（2b+2c） | +2 步 | +2 步 | +2 步 | +2 步 |

---

## 10. 评审要点

1. **"大V"Tab 独立展示**：是否接受"大V数据完全不参与打分、只做独立信息展示"的定位？
2. **原始本地+AI总结上云**：是否接受"前端看不到大V原文，只能看到 AI 总结"？
3. **DeepSeek 做摘要**：是否接受用 DeepSeek（与 Agent D 同模型）做大V动态分析？
4. **Step 2c 依赖 Step 2b**：2b 失败 → 2c 自动跳过，是否接受？
5. **前端"大V"Tab 布局**：卡片式排列，每大V一张卡片，是否认可？

---

**文档结束** | 版本 V2.4 | 2026-06-26
