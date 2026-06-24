# 雪球大V动态抓取管线接入方案

> **版本**: V1.0 | **起草**: 2026-06-24 | **状态**: 待评审
> **性质**: 设计文档（实现前置评审稿）
> **范围**: 将 `scripts/xueqiu_poc.py` 从"单大V验证脚本"升级为"可纳入每日管线的采集模块"，并评估其与现有情绪维度（飞书私域）的协同路径

---

## 0. 背景与目标

### 0.1 现状
- `scripts/xueqiu_poc.py` 已完成单大V抓取可行性验证（方案A：DrissionPage + 注入Cookie + PC站 SPA 渲染 + JS 解析）。
- 抓取目标验证通过：能拿到登录态大V（如 `2292705444` metalslime）近 5 条动态的正文/时间/点赞/讨论/转发。
- 当前**仅是测试脚本**，未接入管线、未建表、未缓存、未对接前端。

### 0.2 目标
**V1（本期必达）**：把雪球大V动态从"一次性PoC"提升为"可重复、可缓存、可纳入管线的稳定采集服务"，产出标准化的"大V动态池"（独立于飞书私域）。

**V2（本期不做，下期评估）**：把雪球动态纳入情绪维度 `S_sent` 的输入源（与飞书合并去重），甚至在三维打分的 `private_sentiment` 字段中显示原文链接。

**本期不达成的明确目标**：
- ❌ 不替代飞书私域情绪打分（V1 阶段两套并存，雪球作为新增数据源）
- ❌ 不做持仓股票名称匹配打分（V1 只采集和缓存，不动 `signals` 表）
- ❌ 不做雪球大V自身关注度榜单（V1 不接入 AI 雷达报告）
- ❌ 不做定时高频抓取（每日一次，复用 pipeline 17:00 时间窗）

---

## 1. 总体设计思路

### 1.1 复用现有范式
**关键决策**：完全复用 `feishu_spider` ↔ `feishu_adapter` ↔ `sentiment_scorer` 的三层架构，原因有三：

| 维度 | 飞书私域 | 雪球大V | 复用价值 |
|------|---------|--------|---------|
| 数据源 | 半封闭私域群聊 | 半封闭大V主页 | 都是"半封闭+反爬严格"的爬虫场景 |
| 接入方式 | User Access Token | 登录态 Cookie | 都是"用户身份注入"模式 |
| 缓存形态 | 日缓存+全量累积 | 同样适用 | 都是"高频读+低频写" |
| 消费者 | sentiment_scorer → scoring_engine | 暂无（V1 阶段） | 接口形态可对齐 |
| 监控/降级 | 拉取失败 → 情绪维度降级为 0 | 同样适用 | 一致的容错语义 |

**类比关系**：
- `feishu_spider/feishu_service/pull_feishu_messages.py` ≡ `scripts/xueqiu_poc.py`（底层爬虫）
- `src/crawlers/feishu_adapter.py` ≡ **新增** `src/crawlers/xueqiu_adapter.py`（适配层）
- `cache/news/feishu_essays_{date}.json` ≡ `cache/news/xueqiu_posts_{date}.json`（日缓存）
- `feishu_essays_all.json` ≡ `xueqiu_posts_all.json`（全量累积）
- 暂不接入 `sentiment_scorer`（V1 阶段）

### 1.2 不复用现有 sentiment_scorer 的原因（V1 阶段）
- 飞书情绪打分算法基于"近5日私域提及频次"，本质是"群聊提及次数"——这是私域特征。雪球是大V公开发布，**频次 = 大V发文频率**，不能直接套用 5 档阶梯映射。
- 雪球大V动态的质量评估需要 **AI 摘要**（Agent D 形态）才能形成有信息密度的"雪球情绪"信号，而当前 Agent D 是基于"小作文"做摘要，没有处理"专业大V长文"的 Prompt 模板。
- **V1 阶段**：只采集+缓存+展示给用户；V2 再补"内容语义打分"和"与飞书的合并去重"逻辑。

### 1.3 整体架构图
```
                        ┌─────────────────────────────────────────────┐
                        │  config/settings.py                          │
                        │    └─ XUEQIU_USER_IDS: list[str] (env 注入)   │
                        └─────────────────────────────────────────────┘
                                              ↓
   ┌────────────────────┐  调用   ┌──────────────────────────────────┐
   │ scripts/pipeline.py│ ──────→│ src/crawlers/xueqiu_adapter.py  │
   │  (Step 2b/7)       │         │   ├─ fetch_xueqiu_posts(date)   │
   └────────────────────┘         │   ├─ get_xueqiu_sentiment(date) │
                                  │   └─ 缓存/噪音过滤/全量累积     │
                                  └──────────────┬───────────────────┘
                                                 ↓
                                  ┌──────────────────────────────┐
                                  │ scripts/xueqiu_poc.py        │
                                  │  (底层爬虫，重构为模块)      │
                                  │  ├─ DrissionPage + Cookie    │
                                  │  └─ 返回结构化 list[dict]     │
                                  └──────────────────────────────┘
                                                 ↓
                                  ┌──────────────────────────────┐
                                  │ cache/news/                  │
                                  │   xueqiu_posts_{date}.json   │
                                  │   xueqiu_posts_all.json      │
                                  └──────────────────────────────┘
                                                 ↓ (V2 阶段)
                                  ┌──────────────────────────────┐
                                  │ src/engine/sentiment_scorer  │
                                  │  (扩展支持双数据源)          │
                                  └──────────────────────────────┘
```

---

## 2. 文件结构与代码骨架

### 2.1 新增/修改文件清单

| 文件路径 | 状态 | 行数估计 | 职责 |
|---------|------|---------|------|
| `scripts/xueqiu_poc.py` | **重写** | 200 → 150 | 从测试脚本升级为"可被 import 的爬虫模块" + 保留 CLI 入口 |
| `src/crawlers/xueqiu_adapter.py` | **新增** | ~280 | 对标 feishu_adapter：缓存、噪音过滤、摘要接口、CLI 入口 |
| `config/settings.py` | **小改** | +20 行 | 新增 `XUEQIU_*` 配置项（注入到 `config/.env`） |
| `config/.env.example` | **小改** | +5 行 | 注释说明新增字段 |
| `scripts/pipeline.py` | **小改** | +25 行 | 新增 Step 2b/7 调度 + `--skip-xueqiu` 参数 |
| `src/core/db.py` | **小改** | +50 行 | 新增 `xueqiu_posts` 表 + 索引 + `upsert_xueqiu_posts` |
| `docs/FEATURE_REGISTRY.md` | **小改** | +60 行 | 新增"七、雪球大V动态抓取"章节 |
| `docs/核心金融业务逻辑与量化算子白皮书.md` | **小改** | +80 行 | 新增"模块十四：雪球大V动态采集（V1）"章节 |
| `docs/XUEQIU_VIRGIN_INTEGRATION_PLAN.md` | **本文档** | ~500 | 设计文档本身 |

**总工作量估计**：1 个工作日（含文档同步），其中实现 ~60%，文档 ~30%，调试 ~10%。

### 2.2 关键代码骨架

#### 2.2.1 `scripts/xueqiu_poc.py` 重构为模块

**核心变化**：把"主流程脚本"拆成"爬虫类 + CLI 入口"。

```python
# 核心类
class XueqiuCrawler:
    """雪球大V主页动态爬虫。复用方案A: DrissionPage + 注入Cookie + PC站SPA渲染。"""

    def __init__(self, headless: bool = True, cookie_str: str | None = None):
        # cookie 缺省时从 .env 读 XUEQIU_COOKIE_STR
        # 复用现有 headless/new、--disable-blink-features 等参数

    def __enter__(self):  # 启动浏览器
    def __exit__(self, *args):  # 关闭浏览器

    def fetch_user_posts(self, user_id: str, limit: int = 5) -> list[dict]:
        """拉取单个大V的最近 N 条非置顶动态。"""

    def fetch_multiple_users(self, user_ids: list[str], limit: int = 5) -> dict[str, list[dict]]:
        """批量拉取多个大V的动态，复用同一个浏览器实例。"""


# CLI 入口（保留向后兼容）
if __name__ == "__main__":
    # 解析 --user-id / --limit / --debug
    # 调用 XueqiuCrawler，打印格式化输出
```

**关键设计**：
- **`__enter__/__exit__`**：保证浏览器资源在异常时也正确关闭（PoC 版本没处理异常路径）。
- **复用浏览器实例**：批量抓多用户时只启动一次 Chrome，节省 5~10s 启动开销。
- **不依赖全局 Cookie 常量**：Cookie 从 `settings.XUEQIU_COOKIE_STR` 注入，避免硬编码。

#### 2.2.2 `src/crawlers/xueqiu_adapter.py` 适配层

**完全对标 feishu_adapter.py**：

```python
# ── 配置 ──
MAX_POSTS_PER_USER = 5         # 每个大V保留最近 N 条
MAX_POST_CHARS = 500            # 单条动态在摘要中的截断
CACHE_RETENTION_DAYS = 30       # 日缓存保留天数
DAILY_CACHE_PREFIX = "xueqiu_posts_"
ALL_CACHE_FILE = NEWS_CACHE_DIR / "xueqiu_posts_all.json"
PINNED_RE = re.compile(r"置顶")  # 跳过置顶


def _is_valid_post(post: dict) -> bool:
    """噪音过滤：跳过空文本、纯图片/链接、系统消息。"""


def _save_daily_cache(target_date: str, posts: list) -> None: ...
def _load_daily_cache(target_date: str) -> list | None: ...
def _load_all_posts() -> list: ...
def _save_all_posts(posts: list) -> None: ...
def _cleanup_expired_cache(retention_days: int) -> None: ...


def fetch_xueqiu_posts(target_date: str | None = None, user_ids: list[str] | None = None) -> list[dict]:
    """拉取指定日期（或今天）所有监控大V的最近动态。
    
    Returns:
        list of {
            "user_id": str,
            "user_name": str,        # 从页面 header 提取
            "datetime": str,         # ISO 格式（页面时间）
            "relative_time": str,    # 原始 "X分钟前"
            "content": str,          # 纯文本正文
            "repost": int,
            "comment": int,
            "like": int,
            "post_url": str,         # 大V动态的深链（用于前端跳转）
            "content_hash": str,     # MD5(content)，与 feishu 统一去重键
        }
    """


def get_xueqiu_sentiment(target_date: str | None = None) -> str:
    """拼接雪球大V动态摘要（供 V2 阶段 sentiment_scorer 消费）。
    
    Returns:
        多行字符串，每行：[大V名] [相对时间] 内容预览...
    """


# CLI 入口（与 feishu_adapter 一致）
if __name__ == "__main__":
    # 解析位置参数 date 和 --clear-cache
    # 调用 fetch_xueqiu_posts，打印摘要
```

**关键设计**：
- **`content_hash` 字段与 feishu 统一**：未来 V2 阶段合并两数据源时，直接按 hash 集合去重即可，零架构改动。
- **`user_name` 提取**：从 `metalslime` 这样的页面 title 解析，写入缓存后下次直接读缓存（避免每次都启动浏览器）。
- **失败降级语义**：单个大V抓取失败 → 跳过该用户，继续抓其他用户；全部失败 → 返回空列表，调用方（pipeline）记录 warning 但不阻断。

#### 2.2.3 `config/settings.py` 扩展

```python
# ── 雪球大V动态抓取（V1）──
# .env 中填入：XUEQIU_COOKIE_STR="cookiesu=xxx; ..."
# 1. 登录雪球网页版 → F12 → Application → Cookies → 复制 .xueqiu.com 域下全部
# 2. 雪球 Cookie 含 xq_a_token，泄露后他人可冒充你发评论，请妥善保管
XUEQIU_COOKIE_STR: str = os.getenv("XUEQIU_COOKIE_STR", "").strip()

# 监控的大V ID 列表（逗号分隔）
# 雪球用户主页 URL 形如 https://xueqiu.com/u/{USER_ID}
XUEQIU_USER_IDS: list[str] = [
    uid.strip() for uid in os.getenv("XUEQIU_USER_IDS", "2292705444").split(",")
    if uid.strip()
]

# 每次抓取每用户最近 N 条动态
XUEQIU_FETCH_LIMIT: int = int(os.getenv("XUEQIU_FETCH_LIMIT", "5"))

# 爬虫超时（单用户）
XUEQIU_CRAWLER_TIMEOUT: int = int(os.getenv("XUEQIU_CRAWLER_TIMEOUT", "60"))  # 秒
```

**关键决策**：
- **Cookie 走环境变量**：杜绝硬编码（PoC 版本硬编码在源码里，已是反模式）。
- **监控列表走环境变量**：新增/移除大V 不用改代码，只改 `.env`。
- **优雅降级**：`XUEQIU_COOKIE_STR` 为空时，`xueqiu_adapter` 跳过抓取但 **不报错**（与 `DEEPSEEK_API_KEY` 为空时跳过 AI 评分的行为一致）。

#### 2.2.4 `scripts/pipeline.py` 接入

```python
# 在 docstring 顶部 Step 列表中加一行
#   Step 2b/7: xueqiu_adapter.py   (雪球大V动态抓取 — V1 新增)

# 在 run_pipeline 签名加参数
def run_pipeline(
    ...,
    skip_xueqiu: bool = False,
    ...,
):

# 在 Step 2 飞书拉取之后插入 Step 2b
# ── Step 2b: 雪球大V动态抓取（V1 新增）──
if skip_xueqiu:
    print(f"\n[SKIP] Step 2b/7: 雪球大V动态 (--skip-xueqiu)")
    results["xueqiu"] = {"success": True, "duration": 0, "message": "Skipped"}
else:
    xueqiu_cmd = [sys.executable, "src/crawlers/xueqiu_adapter.py", date]
    results["xueqiu"] = _run_step("Step 2b/7: 雪球大V动态抓取", xueqiu_cmd, timeout=300)
```

**关键设计**：
- **独立可跳过**：与 `--skip-feishu` 平级，管线不依赖其产出（V1 阶段对打分无影响）。
- **scan 失败也跑**：雪球抓取不依赖 scan 产出（与飞书私域同级），在 `if not scan_ok:` 块之前执行。
- **超时 300s**：5 分钟上限，按 5 个用户 × 60s 估算。

#### 2.2.5 `src/core/db.py` 新增表

```python
_SQL_XUEQIU_POSTS = """
CREATE TABLE IF NOT EXISTS xueqiu_posts (
    date            TEXT,           -- 抓取日期 YYYYMMDD
    user_id         TEXT,           -- 大V 雪球 ID
    user_name       TEXT,           -- 大V 昵称（抓取时记录）
    post_id         TEXT,           -- 雪球动态 ID（用于去重/深链构造）
    datetime        TEXT,           -- 雪球页面显示的时间字符串
    relative_time   TEXT,           -- "X分钟前" / "昨天 HH:MM" 等
    content         TEXT,           -- 纯文本正文
    content_hash    TEXT,           # MD5(content)，与 feishu 统一去重键
    like_count      INTEGER DEFAULT 0,
    comment_count   INTEGER DEFAULT 0,
    repost_count    INTEGER DEFAULT 0,
    post_url        TEXT,           -- 完整 URL
    fetched_at      TEXT,           -- 抓取时间戳 ISO
    PRIMARY KEY (post_id)
);
CREATE INDEX IF NOT EXISTS idx_xueqiu_date ON xueqiu_posts(date);
CREATE INDEX IF NOT EXISTS idx_xueqiu_user ON xueqiu_posts(user_id);
CREATE INDEX IF NOT EXISTS idx_xueqiu_hash ON xueqiu_posts(content_hash);
"""


def upsert_xueqiu_posts(conn: sqlite3.Connection, rows: list) -> None:
    """批量插入/更新雪球大V动态（按 post_id 复合主键 UPSERT）。"""
    conn.executemany(
        """
        INSERT INTO xueqiu_posts (
            date, user_id, user_name, post_id, datetime, relative_time,
            content, content_hash, like_count, comment_count, repost_count,
            post_url, fetched_at
        ) VALUES (
            :date, :user_id, :user_name, :post_id, :datetime, :relative_time,
            :content, :content_hash, :like_count, :comment_count, :repost_count,
            :post_url, :fetched_at
        )
        ON CONFLICT(post_id) DO UPDATE SET
            like_count = excluded.like_count,
            comment_count = excluded.comment_count,
            repost_count = excluded.repost_count,
            fetched_at = excluded.fetched_at
        """,
        rows,
    )
```

**关键设计**：
- **PK 用 `post_id`**：雪球动态 ID 是稳定的，重复抓取只更新互动数据。
- **三个索引**：`date`（按日查询）、`user_id`（按大V筛选）、`content_hash`（V2 阶段与 feishu 合并去重）。
- **不接入 signals 表**：V1 阶段雪球数据完全独立存储，不污染主信号表。

### 2.3 不在 V1 范围内的事项
- ❌ 不实现"雪球大V发文 → 自动匹配 signals 表"——避免引入模糊匹配带来的风险，V1 只采集不消费。
- ❌ 不做"持仓股被大V提及"的实时推送——超纲，需要消息推送服务。
- ❌ 不做"雪球大V可信度评分"——需要长期样本和人工标注，超出 V1 范围。
- ❌ 不做"跨平台情绪融合"——V2 议题。

---

## 3. 数据流（端到端）

### 3.1 正常路径（17:00 定时执行）
```
17:00:00  pipeline.py 启动
17:00:01  Step 1/7: scan_market.py（30~60min，量级不变）
17:30:00  Step 2/7:  feishu_adapter.py（~30s）
17:30:30  Step 2b/7: xueqiu_adapter.py（~60s，5个用户）
              ├─ XueqiuCrawler 启动 Chrome（~5s）
              ├─ 访问主页建立 session（~2s）
              ├─ 注入 Cookie（~1s）
              ├─ for user_id in XUEQIU_USER_IDS:
              │     ├─ 访问 /u/{user_id}（~3s）
              │     ├─ 等待 timeline 渲染（~5s）
              │     ├─ 解析 5 条非置顶动态（~1s）
              │     └─ 累计到内存列表
              ├─ 写入日缓存 xueqiu_posts_20260624.json
              ├─ 合并到全量库 xueqiu_posts_all.json
              ├─ upsert 到 SQLite xueqiu_posts 表
              └─ 关闭 Chrome（~2s）
17:31:30  Step 3/7: market_radar.py
17:35:00  Step 4/7: theme_radar.py
17:40:00  Step 5/7: scoring_engine.py  ← 此时 sentiment_scorer 仍只用飞书
17:50:00  Step 5b/7: visual_scorer.py
18:00:00  Step 6/7: sync_to_supabase.py
         - xueqiu_posts 表不上传 Supabase（V1 仅本地存储）
         - signals / market_breadth / 等照常上传
18:10:00  Step 7/7: app.py 后台启动
18:10:05  结束
```

### 3.2 失败降级路径
```
场景 A: Cookie 过期（最常见）
  - 雪球跳转到登录页
  - 注入的 Cookie 全部失效
  - 检测方式: page.title 含 "登录" 或 URL 含 "login"
  - 处理: 打 [WARN] 日志，跳过该用户，不抛异常
  - 影响: 当日 xueqiu_posts 表该用户为空，其他用户正常入库

场景 B: 雪球返回 403 WAF
  - 雪球风控拦截
  - 检测方式: page.html 含 "captcha" 或 "访问频次"
  - 处理: 打 [WARN] 日志，整个 xueqiu step 标记 failed
  - 影响: 当日无雪球数据（与"无飞书数据→情绪维度降级为0"语义对齐）

场景 C: Chrome 启动失败（无头环境缺依赖）
  - DrissionPage 启动报错
  - 处理: 整步 fail，pipeline 标红但不阻断下游
  - 影响: 5 步之后全跑，雪球数据为空

场景 D: 个别大V用户不存在/被封
  - 访问 /u/{user_id} 返回 404
  - 处理: 跳过该用户，继续抓其他
  - 影响: 单用户缺失，不影响整体
```

### 3.3 缓存命中路径（重复执行）
```
17:00  第二次执行（同一天）
  - 检查 cache/news/xueqiu_posts_20260624.json 是否存在
  - 存在 → 直接读，跳过启动 Chrome
  - 耗时: ~0.5s（仅 I/O）
  - 适用场景: 管线重跑、GAP-FILL
```

---

## 4. 上下游影响

### 4.1 对现有模块的影响

| 模块 | 影响 | 处置 |
|------|------|------|
| `pipeline.py` | +1 步调度 | 加 `skip_xueqiu` 参数 + Step 2b 块 |
| `feishu_adapter.py` | 无 | 独立模块，雪球不读其数据 |
| `sentiment_scorer.py` | 无 | V1 阶段不读雪球；V2 再扩展 |
| `scoring_engine.py` | 无 | V1 阶段 `S_sent` 仍只来自飞书 |
| `signals` 表 | 无 | 雪球数据不入 signals 表 |
| `xueqiu_posts` 表 | **新增** | 独立表，仅供本地查询和未来扩展 |
| Supabase 同步 | **暂不同步** | V1 阶段不上云，前端不消费 |
| 前端 | 无 | V1 阶段前端不展示雪球数据 |
| FEATURE_REGISTRY | **新增章节** | 与模块十二/十三同级 |
| 白皮书 | **新增章节** | 与模块十二/十三同级 |

**重要声明**：V1 阶段**完全不触碰打分逻辑、不触碰 signals 表、不触碰 Supabase 同步**。这是把"上线风险"压到最低的关键。

### 4.2 对配置文件的影响
- `config/.env` 新增 3 个变量（XUEQIU_COOKIE_STR / XUEQIU_USER_IDS / XUEQIU_FETCH_LIMIT）
- `config/.env.example` 同步新增
- **风险点**：用户忘记配 → 自动跳过，不报错（与现有 DEEPSEEK_API_KEY 行为一致）

### 4.3 对管线时序的影响
- 雪球抓取耗时约 60s（5 个用户）
- 当前管线总耗时 ~70min，雪球占 1.4%
- **不构成瓶颈**

### 4.4 对依赖的影响
- `DrissionPage` 已在 PoC 中验证可用
- 现有 `requirements.txt` 是否已包含需确认（**待检查**，如未包含需补 `DrissionPage>=4.0.0`）
- 无新增 Python 包依赖（除 `DrissionPage` 外）

### 4.5 对环境的要求
- 需 Chrome/Chromium 浏览器（PoC 已验证 Windows 11 + headless=new 模式可用）
- 需在 **有头模式** 调试时能打开 Chrome 窗口
- 需在 **无头模式** 生产时能正常启动（已在 PoC 验证）
- **风险点**：在 Linux/ECS 环境可能需要装 Chrome 依赖库（libnss3 等），**需要在 ECS 部署时验证**

---

## 5. 风险评估

### 5.1 雪球反爬升级（**最高风险**）

**风险描述**：雪球可能：
- 升级 Cookie 校验（如要求每个请求带 csrf_token 从 HTML 实时解析）
- 升级 JS 挑战（如要求过 reCAPTCHA、滑块）
- 升级 UA 指纹检测（如检测 navigator.webdriver、HeadlessChrome 特征）
- 升级 IP 限频（同 IP 1 分钟 10 次后封禁）

**发生概率**：**高**（雪球作为券商系平台，反爬能力持续增强）

**应对预案**：
- **V1 阶段**：单账号单 IP 每日 1 次抓取，频率极低，**预计半年内不会被封**
- **V2 阶段**：若被反爬升级，备选方案：
  - 方案 B：走雪球开放 API（需对接雪球官方，但只对认证开发者开放，且大V动态不在 API 范围）
  - 方案 C：换数据源（东方财富股吧、同花顺论坛，但数据质量更差）
  - 方案 D：放弃该数据源，仅保留飞书情绪

**降级策略**：被反爬拦截 → 该步骤 fail，pipeline 标红，**不影响打分和前端展示**（V1 阶段雪球数据不参与任何决策）。

### 5.2 Cookie 失效（**中高风险**）

**风险描述**：用户登录状态过期（雪球默认 30 天未活动登出）或被风控踢出登录态。

**发生概率**：**中高**（每月一次）

**应对预案**：
- 在 `xueqiu_adapter.py` 启动时检测登录态：
  ```python
  # 抓取后判断
  if "登录" in page.title or "/login" in page.url:
      print("[WARN] Cookie 已失效，请重新登录雪球并更新 .env 中的 XUEQIU_COOKIE_STR")
      return []  # 优雅降级
  ```
- **人工更新 Cookie 流程**（首次部署后写入 README）：
  1. 用户登录雪球网页版
  2. F12 → Application → Cookies → 找到 `.xueqiu.com` 域
  3. 复制全部 cookie 字符串
  4. 粘贴到 `config/.env` 的 `XUEQIU_COOKIE_STR=...`
  5. 重跑 pipeline 即可

### 5.3 页面结构变更（**中风险**）

**风险描述**：雪球改版，前端 class 名变化（`timeline__item` → `user-post-item` 等）。

**发生概率**：**中**（每年 1~2 次）

**应对预案**：
- 所有选择器集中在 `xueqiu_poc.py` 顶部（不分散到多个文件）
- 加 `DEBUG_HTML` 兜底：当选择器失败时保存 `xueqiu_pc_site.html`，便于人工排查
- 改版后人工更新选择器即可（5 分钟工作量）

### 5.4 抓取数据质量（**低风险**）

**风险描述**：抓到的内容不准（漏字段、错字段、含噪音）。

**发生概率**：**低**（PoC 已验证 5 条数据都拿到了关键字段）

**应对预案**：
- `_is_valid_post()` 噪音过滤：内容 < 20 字符丢弃
- 单元测试：准备 3 个真实大V的页面快照，断言关键字段非空
- 首次上线后人工核对 1 次

### 5.5 ECS 部署兼容性（**中风险**）

**风险描述**：在 Linux/ECS 环境 DrissionPage + Chrome 启动失败（缺系统库、缺 Chrome 二进制）。

**发生概率**：**中**（Linux 环境差异较大）

**应对预案**：
- V1 阶段先在**本地 Windows** 跑通，验证功能
- V2 阶段迁移到 ECS：参考 DrissionPage 文档安装 Chrome 依赖
  ```bash
  # Ubuntu/Debian
  apt-get install -y libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libasound2
  ```
- 如果 ECS 跑不通，**回退方案**：仅在 Windows 本地抓取，导出 JSON 后手动同步到 ECS（V1.5 临时方案）

### 5.6 大V列表维护（**低风险**）

**风险描述**：大V 改名/销号/被封，导致 user_id 无效。

**发生概率**：**低**（但会发生）

**应对预案**：
- 抓取失败时不抛异常，标记 warning
- 定期人工 review `.env` 中的 `XUEQIU_USER_IDS`
- 未来可在前端加"监控大V列表"管理界面（V3+）

### 5.7 风险等级总览

| 风险 | 等级 | V1 阶段发生概率 | 应急预案完备度 |
|------|------|---------------|--------------|
| 雪球反爬升级 | 高 | 极低（频率低） | ✅ 多套备选 |
| Cookie 失效 | 中高 | 每月 1 次 | ✅ 人工更新流程已写 |
| 页面结构变更 | 中 | 每年 1~2 次 | ✅ 集中选择器+DEBUG HTML |
| 数据质量 | 低 | 低 | ✅ 噪音过滤+单元测试 |
| ECS 兼容性 | 中 | V2 阶段才需考虑 | ✅ 回退方案明确 |
| 大V列表维护 | 低 | 持续 | ✅ 优雅降级 |

---

## 6. 测试与验证方案

### 6.1 单元测试（开发者本地）

```python
# tests/test_xueqiu_adapter.py
def test_cookie_parsing():
    """测试 cookie 字符串 → dict 列表的解析逻辑。"""
    # 5 个测试用例：标准 / 末尾空 / 含等号 / Unicode

def test_pinned_filter():
    """测试置顶动态的过滤。"""
    # 输入：含置顶+5条非置顶，期望输出 5 条

def test_is_valid_post():
    """测试噪音过滤。"""
    # 6 个测试用例：空文本 / 纯图片 / 纯链接 / 短文本

def test_content_hash_uniqueness():
    """测试 content_hash 在飞书/雪球之间去重的唯一性。"""
    # 同一内容在两边都应生成相同 hash
```

### 6.2 集成测试（V1 上线前必跑）

```bash
# 1. PoC 回归
python scripts/xueqiu_poc.py --user-id 2292705444
# 期望：5 条动态都打印，时间/统计/正文齐全

# 2. 适配层冒烟
python src/crawlers/xueqiu_adapter.py 20260624
# 期望：日缓存 xueqiu_posts_20260624.json 生成，全量库合并

# 3. 数据库写入
python -c "from src.core.db import init_db; init_db()"
python -c "from src.crawlers.xueqiu_adapter import fetch_xueqiu_posts; print(len(fetch_xueqiu_posts('20260624')))"
sqlite3 cache/alpha_radar.db "SELECT COUNT(*) FROM xueqiu_posts WHERE date='20260624';"
# 期望：数据库行数 = 抓取条数

# 4. 管线集成
python scripts/pipeline.py 20260624 --skip-feishu --skip-radar --skip-theme --skip-scoring --skip-visual --skip-sync
# 期望：管线 6 步全过，Step 2b/7 标记为成功

# 5. 优雅降级
# 删除 .env 中 XUEQIU_COOKIE_STR
python src/crawlers/xueqiu_adapter.py 20260624
# 期望：打 [WARN] 跳过抓取，exit code 0
```

### 6.3 灰度上线计划

| 阶段 | 操作 | 监控项 |
|------|------|-------|
| Day 0 | 代码合并到 dev 分支 | CI 跑通 |
| Day 1 | 本地 pipeline.py 完整跑一次（不传 Supabase） | xueqiu_posts 表行数 = 预期 |
| Day 2~3 | 观察 2 天抓取稳定性 | 失败率 < 20% |
| Day 4 | 合并到 main 分支 | 部署到 ECS（如果兼容） |
| Day 5~7 | 灰度观察 3 天 | 失败率 < 10% |
| Day 8 | 决定是否进入 V2（纳入情绪打分） | 数据质量人工 review |

**回滚条件**：
- 失败率 > 50% → 立即移除 Step 2b 调度（保留代码库，不调度）
- 数据质量异常 → 同上
- 反爬拦截 → 同上 + 评估是否彻底放弃该数据源

---

## 7. 实施步骤（建议执行顺序）

| 序号 | 任务 | 估时 | 依赖 |
|------|------|------|------|
| 1 | 确认 DrissionPage 在 requirements.txt 中 | 5 min | - |
| 2 | `config/settings.py` + `config/.env.example` 新增配置 | 15 min | - |
| 3 | 重构 `scripts/xueqiu_poc.py` 为 XueqiuCrawler 类 | 1h | 2 |
| 4 | 新增 `src/crawlers/xueqiu_adapter.py` | 1.5h | 2, 3 |
| 5 | `src/core/db.py` 新增 xueqiu_posts 表 | 30 min | - |
| 6 | `scripts/pipeline.py` 加 Step 2b 调度 | 30 min | 4 |
| 7 | 单元测试 + 集成测试 | 1h | 3, 4, 5, 6 |
| 8 | 更新 FEATURE_REGISTRY.md | 30 min | 1~7 |
| 9 | 更新白皮书 | 30 min | 1~7 |
| 10 | 本地 pipeline 完整跑一次 | 15 min | 1~9 |
| **总计** | | **~7h** | |

---

## 8. V2 阶段展望（本期不做）

V2 阶段（本期 1~2 个月后评估）将解决以下问题：

1. **雪球数据接入 sentiment_scorer**
   - 扩展 `compute_sentiment_score()` 接受 `data_source: Literal["feishu", "xueqiu", "both"]` 参数
   - 双数据源合并去重（按 `content_hash`）
   - 雪球动态的频次统计需要重定义（不能直接套用"5 档阶梯"）

2. **新增 AI 摘要员（Agent X）**
   - 专门处理"专业大V长文"的 Prompt 模板
   - 输出 ≤80 字逻辑提炼（与 Agent D 的 ≤50 字区分）
   - 写入 `signals.private_sentiment` 字段（与飞书并存）

3. **前端展示**
   - "📝 小作文" Tab 升级为"📝 私域动态"，显示飞书+雪球双数据源
   - 点击单条动态可跳转雪球深链

4. **Supabase 同步**
   - `xueqiu_posts` 表同步到云端（V1 阶段不同步）

5. **大V列表管理**
   - 配置文件 / Web 界面维护监控大V列表
   - 大V可信度评分（基于历史准确率）

---

## 9. 评审要点

请评审者重点关注以下决策：

1. **V1 阶段不接入 sentiment_scorer**：是否接受"采集与消费分两期做"？
2. **不接入 signals 表 / 不上 Supabase**：是否接受"V1 阶段雪球数据完全本地化、仅供人工 review"？
3. **Cookie 走环境变量 + 优雅降级**：是否接受"Cookie 缺失时不报错"的行为？
4. **Step 2b 与 Step 2 飞书平级、独立可跳过**：是否接受"管线变长 1 步"？
5. **风险接受度**：雪球反爬升级/账号被封风险，是否在可接受范围？

---

**文档结束** | 起草人: AlphaRadar V1 | 反馈渠道: 直接在本文档下评论
