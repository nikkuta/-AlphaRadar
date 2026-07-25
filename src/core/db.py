"""
AlphaRadar V1 — SQLite 数据库模块
===================================
主存储层：单文件数据库 cache/alpha_radar.db
Python 内置 sqlite3，零依赖。

提供：
  - init_db()           : 初始化数据库，创建表和索引
  - get_connection()    : 获取数据库连接
  - upsert_xxx()        : 各表的 UPSERT 操作
  - export_table_csv()  : 导出表为 CSV
"""

import sqlite3
import os
from pathlib import Path

# ── 数据库路径 ──────────────────────────────────────────────────────────────────
_DB_DIR = Path(__file__).resolve().parent.parent.parent / "cache"
_DB_DIR.mkdir(parents=True, exist_ok=True)
_DB_PATH_ENV = os.getenv("LOCAL_DB_PATH", "")
DB_PATH = Path(_DB_PATH_ENV) if _DB_PATH_ENV else (_DB_DIR / "alpha_radar.db")


def _configure_connection(conn: sqlite3.Connection) -> sqlite3.Connection:
    """统一配置连接参数（WAL 模式 + 合理同步级别 + 忙等待）。"""
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    # Windows 下多进程/长事务场景避免 "database is locked" 瞬错
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn

# ── 建表 SQL ────────────────────────────────────────────────────────────────────

_SQL_MARKET_BREADTH = """
CREATE TABLE IF NOT EXISTS market_breadth (
    date             TEXT PRIMARY KEY,
    advance_count    INTEGER,
    decline_count    INTEGER,
    advance_ratio    REAL,
    width_50         REAL,
    count_250y       INTEGER
);
"""

_SQL_SIGNALS = """
CREATE TABLE IF NOT EXISTS signals (
    date                    TEXT,
    ts_code                 TEXT,
    name                    TEXT,
    industry                TEXT,
    open                    REAL,
    high                    REAL,
    low                     REAL,
    close                   REAL,
    vol                     REAL,
    amount                  REAL,
    pct_chg                 REAL,
    ma5                     REAL,
    ma10                    REAL,
    ma20                    REAL,
    ma60                    REAL,
    vol_ma5                 REAL,
    ema5                    REAL,
    ema13                   REAL,
    bias_ema5               REAL,
    bias_ema13              REAL,
    vol_ratio               REAL,
    rs_strength             REAL,
    body                    REAL,
    upper_shadow            REAL,
    lower_shadow            REAL,
    amplitude               REAL,
    is_doji                 INTEGER DEFAULT 0,
    is_yang_doji            INTEGER DEFAULT 0,
    is_big_yang             INTEGER DEFAULT 0,
    is_limit_up             INTEGER DEFAULT 0,
    volatility_contraction  INTEGER DEFAULT 0,
    strategy                TEXT,
    pattern_stage           TEXT,
    confidence_score        REAL DEFAULT 0,
    private_sentiment       TEXT DEFAULT '',
    master_confidence       REAL DEFAULT 0,
    is_hidden               INTEGER DEFAULT 0,
    -- VCP 形态特征
    compression_ratio       REAL DEFAULT 0,
    wyckoff_ratio           REAL DEFAULT 0,
    is_higher_lows          INTEGER DEFAULT 0,
    vol_dry_up_days         INTEGER DEFAULT 0,
    base_high_resistance    REAL DEFAULT 0,
    base_max_depth_pct      REAL DEFAULT 0,
    pivot_low               REAL DEFAULT 0,
    atr_5                   REAL DEFAULT 0,
    atr_20                  REAL DEFAULT 0,
    atr_60                  REAL DEFAULT 0,
    closing_range_pct       REAL DEFAULT 0,
    trade_plan              TEXT DEFAULT '{}',
    matched_essays          TEXT DEFAULT '[]',
    technical_commentary    TEXT DEFAULT '',
    -- V3.13 情绪/概念 JSON 缓存（复用原 scoring_json 字段）
    scoring_json            TEXT DEFAULT '{}',
    -- V3.14 MA10 黄金坑特征
    flagpole_gain           REAL DEFAULT 0,
    ma10_ratio              REAL DEFAULT 0,
    vol_ratio_to_ma5        REAL DEFAULT 0,
    PRIMARY KEY (date, ts_code)
);
"""

_SQL_INDEX_SUMMARY = """
CREATE TABLE IF NOT EXISTS index_summary (
    date        TEXT,
    ts_code     TEXT,
    name        TEXT,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    vol         REAL,
    amount      REAL,
    pct_chg     REAL,
    ma5         REAL,
    ema5        REAL,
    ema13       REAL,
    PRIMARY KEY (date, ts_code)
);
"""

_SQL_MARKET_MACRO_DAILY = """
CREATE TABLE IF NOT EXISTS market_macro_daily (
    date                TEXT PRIMARY KEY,
    -- 中证全指
    index_close         REAL,
    index_ma20          REAL,
    index_ma60          REAL,
    ma20_direction      TEXT,
    ma60_direction      TEXT,
    -- 市场宽度
    count_250y          INTEGER,
    count_250y_ma10     REAL,
    width_50            REAL,
    -- 成交量
    total_amount        REAL,
    amount_ratio        REAL,
    -- 趋势状态
    traffic_climate     TEXT,
    momentum_state      TEXT,
    action_instruction  TEXT,
    max_position_pct    INTEGER,
    -- 宽度闸门 (V3.15: 双指标严格闸门, 替代红绿灯状态机)
    breadth_gate        TEXT,
    width_50_ma10       REAL,
    -- 风格
    style_delta         REAL,
    style_direction     TEXT,
    style_stable        INTEGER,
    width_50_extreme    TEXT
);
"""

_SQL_TOP_100_HISTORY = """
CREATE TABLE IF NOT EXISTS top_100_history (
    date        TEXT,
    ts_code     TEXT,
    name        TEXT,
    amount      REAL,
    pct_chg     REAL,
    PRIMARY KEY (date, ts_code)
);
"""

_SQL_AI_RADAR_REPORTS = """
CREATE TABLE IF NOT EXISTS ai_radar_reports (
    date                TEXT PRIMARY KEY,
    market_summary      TEXT,
    theme_clusters      TEXT,
    traffic_light       TEXT,
    style_analysis      TEXT,
    generated_at        TEXT
);
"""

# V3.13 信号池 AI 总结
_SQL_SIGNAL_POOL_SUMMARIES = """
CREATE TABLE IF NOT EXISTS signal_pool_summaries (
    date            TEXT PRIMARY KEY,
    summary         TEXT,
    clusters        TEXT DEFAULT '[]',
    raw_stats       TEXT DEFAULT '{}',
    model           TEXT,
    generated_at    TEXT
);
"""

_SQL_DAILY_INDICATORS = """
CREATE TABLE IF NOT EXISTS daily_indicators (
    date        TEXT NOT NULL,
    ts_code     TEXT NOT NULL,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    vol         REAL,
    vol_ma5     REAL,
    ma5         REAL,
    ma10        REAL,
    ma20        REAL,
    PRIMARY KEY (date, ts_code)
);
"""

_SQL_RS_DAILY = """
CREATE TABLE IF NOT EXISTS rs_daily (
    date        TEXT NOT NULL,
    ts_code     TEXT NOT NULL,
    rs          REAL,
    PRIMARY KEY (date, ts_code)
);
"""

_SQL_XUEQIU_POSTS = """
CREATE TABLE IF NOT EXISTS xueqiu_posts (
    date            TEXT,
    user_id         TEXT,
    user_name       TEXT,
    post_id         TEXT,
    datetime        TEXT,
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

_SQL_XUEQIU_SUMMARIES = """
CREATE TABLE IF NOT EXISTS xueqiu_summaries (
    date            TEXT,
    user_id         TEXT,
    user_name       TEXT,
    summary         TEXT,
    key_points      TEXT,
    mentions_stocks TEXT,
    mentions_sectors TEXT,
    action_signals  TEXT,
    post_count      INTEGER DEFAULT 0,
    posts_hash      TEXT,
    model           TEXT,
    generated_at    TEXT,
    PRIMARY KEY (date, user_id)
);
CREATE INDEX IF NOT EXISTS idx_xueqiu_summary_generated ON xueqiu_summaries(generated_at);
"""

# V3.13 AI 概念知识图谱 — 股票概念标签库
_SQL_STOCK_CONCEPT_TAGS = """
CREATE TABLE IF NOT EXISTS stock_concept_tags (
    ts_code         TEXT NOT NULL,
    name            TEXT,
    tag             TEXT NOT NULL,
    raw_tag         TEXT,
    confidence      REAL DEFAULT 0.5,
    source          TEXT DEFAULT 'ai',
    generated_at    TEXT,
    version         INTEGER DEFAULT 1,
    reason          TEXT,
    PRIMARY KEY (ts_code, tag)
);
CREATE INDEX IF NOT EXISTS idx_sct_tag ON stock_concept_tags(tag);
CREATE INDEX IF NOT EXISTS idx_sct_ts_code ON stock_concept_tags(ts_code);
CREATE INDEX IF NOT EXISTS idx_sct_generated ON stock_concept_tags(generated_at);
"""

# V3.13 东财行业分类表 — 与概念标签解耦
_SQL_STOCK_INDUSTRIES = """
CREATE TABLE IF NOT EXISTS stock_industries (
    ts_code         TEXT PRIMARY KEY,
    name            TEXT,
    industry_l1     TEXT,
    industry_l2     TEXT,
    industry_l3     TEXT,
    industry_full   TEXT,
    source          TEXT DEFAULT 'eastmoney',
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_si_l1 ON stock_industries(industry_l1);
CREATE INDEX IF NOT EXISTS idx_si_l2 ON stock_industries(industry_l2);
CREATE INDEX IF NOT EXISTS idx_si_l3 ON stock_industries(industry_l3);
"""

# V1.0 Daily Briefing Agent — 全量小作文存储
_SQL_FEISHU_ESSAYS = """
CREATE TABLE IF NOT EXISTS feishu_essays (
    date            TEXT NOT NULL,
    essay_id        TEXT NOT NULL,
    source          TEXT,
    content         TEXT,
    raw_text        TEXT,
    created_at      TEXT,
    published_at    TEXT,
    PRIMARY KEY (date, essay_id)
);
CREATE INDEX IF NOT EXISTS idx_fe_essays_date ON feishu_essays(date);
CREATE INDEX IF NOT EXISTS idx_fe_essays_created ON feishu_essays(created_at);
"""

# V2.0 Daily Briefing Agent — 小作文每日结构化摘要（降噪器产出）
_SQL_ESSAY_DAILY_DIGEST = """
CREATE TABLE IF NOT EXISTS essay_daily_digest (
    date            TEXT PRIMARY KEY,
    total_essays    INTEGER,
    digest_json     TEXT,
    model           TEXT,
    generated_at    TEXT
);
"""

# V1.0 Daily Briefing Agent — 记忆表
_SQL_AGENT_MEMORY = """
CREATE TABLE IF NOT EXISTS agent_memory (
    date                TEXT PRIMARY KEY,
    generated_at        TEXT,
    narratives          TEXT,
    big_v_views         TEXT,
    divergences         TEXT,
    overall_judgment    TEXT,
    confidence          REAL,
    consensus_opportunities TEXT,
    divergence_risks    TEXT,
    watch_tomorrow      TEXT,
    conclusion          TEXT,
    verified_yesterday  TEXT,
    raw_analysis        TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_memory_generated ON agent_memory(generated_at);
"""

_SQL_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(date);
CREATE INDEX IF NOT EXISTS idx_signals_code ON signals(ts_code);
CREATE INDEX IF NOT EXISTS idx_signals_strategy ON signals(strategy);
CREATE INDEX IF NOT EXISTS idx_index_date ON index_summary(date);
CREATE INDEX IF NOT EXISTS idx_top100_date ON top_100_history(date);
CREATE INDEX IF NOT EXISTS idx_top100_code ON top_100_history(ts_code);
CREATE INDEX IF NOT EXISTS idx_macro_date ON market_macro_daily(date);
"""


# ── 核心函数 ────────────────────────────────────────────────────────────────────


def get_connection() -> sqlite3.Connection:
    """获取数据库连接（每次新建并配置 WAL 模式）。

    调用方负责关闭连接。如需长连接或 checkpoint 控制，可在外部持有该连接。
    """
    return _configure_connection(sqlite3.connect(str(DB_PATH)))


def wal_checkpoint(conn: sqlite3.Connection, mode: str = "TRUNCATE") -> None:
    """对指定连接执行 WAL checkpoint，减少 -wal/-shm 文件堆积。"""
    conn.execute(f"PRAGMA wal_checkpoint({mode});")


def init_db():
    """初始化数据库：创建所有表和索引。幂等（可重复调用）。"""
    conn = get_connection()
    try:
        conn.executescript(
            _SQL_MARKET_BREADTH
            + _SQL_SIGNALS
            + _SQL_INDEX_SUMMARY
            + _SQL_MARKET_MACRO_DAILY
            + _SQL_TOP_100_HISTORY
            + _SQL_AI_RADAR_REPORTS
            + _SQL_SIGNAL_POOL_SUMMARIES
            + _SQL_DAILY_INDICATORS
            + _SQL_RS_DAILY
            + _SQL_XUEQIU_POSTS
            + _SQL_XUEQIU_SUMMARIES
            + _SQL_STOCK_CONCEPT_TAGS
            + _SQL_STOCK_INDUSTRIES
            + _SQL_FEISHU_ESSAYS
            + _SQL_AGENT_MEMORY
            + _SQL_ESSAY_DAILY_DIGEST
            + _SQL_INDEXES
        )
        # ── 迁移: 为已存在的表添加新字段 ──
        cols_breadth = [r[1] for r in conn.execute("PRAGMA table_info(market_breadth)").fetchall()]
        if "width_50" not in cols_breadth:
            conn.execute("ALTER TABLE market_breadth ADD COLUMN width_50 REAL DEFAULT 0")
        if "count_250y" not in cols_breadth:
            conn.execute("ALTER TABLE market_breadth ADD COLUMN count_250y INTEGER DEFAULT 0")

        # ── 迁移: feishu_essays V2.0 真实发布时间 ──
        cols_essays = [r[1] for r in conn.execute("PRAGMA table_info(feishu_essays)").fetchall()]
        if "published_at" not in cols_essays:
            conn.execute("ALTER TABLE feishu_essays ADD COLUMN published_at TEXT")
        # 新列索引放在迁移之后创建，避免老表无列时建索引报错
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fe_essays_published ON feishu_essays(published_at)")

        # ── 迁移: market_macro_daily V3.15 宽度闸门字段 ──
        cols_macro = [r[1] for r in conn.execute("PRAGMA table_info(market_macro_daily)").fetchall()]
        if "breadth_gate" not in cols_macro:
            conn.execute("ALTER TABLE market_macro_daily ADD COLUMN breadth_gate TEXT")
        if "width_50_ma10" not in cols_macro:
            conn.execute("ALTER TABLE market_macro_daily ADD COLUMN width_50_ma10 REAL")

        # ── 迁移: signals 表 V2.0 预留字段 ──
        cols_signals = [r[1] for r in conn.execute("PRAGMA table_info(signals)").fetchall()]
        for col, default in [
            ("private_sentiment", "''"),
            ("master_confidence", "0"),
            ("is_hidden", "0"),
            # VCP 形态特征
            ("compression_ratio", "0"),
            ("wyckoff_ratio", "0"),
            ("is_higher_lows", "0"),
            ("vol_dry_up_days", "0"),
            ("base_high_resistance", "0"),
            ("base_max_depth_pct", "0"),
            ("pivot_low", "0"),
            ("atr_5", "0"),
            ("atr_20", "0"),
            ("atr_60", "0"),
            ("closing_range_pct", "0"),
            ("trade_plan", "'{}'"),
            ("technical_commentary", "''"),
            # V3.13 情绪/概念 JSON 缓存
            ("scoring_json", "'{}'"),
            ("matched_essays", "'[]'"),
            # V3.0 rs_strength 替换旧 rs_rating
            ("rs_strength", "0"),
            # V3.14 MA10 黄金坑特征
            ("flagpole_gain", "0"),
            ("ma10_ratio", "0"),
            ("vol_ratio_to_ma5", "0"),
        ]:
            if col not in cols_signals:
                conn.execute(f"ALTER TABLE signals ADD COLUMN {col} DEFAULT {default}")

        conn.commit()
    finally:
        conn.close()


# ── UPSERT 操作 ─────────────────────────────────────────────────────────────────


def upsert_market_breadth(conn: sqlite3.Connection, row: dict):
    """插入/更新市场温度计（每天一行，按 date 主键 UPSERT）。"""
    conn.execute(
        """
        INSERT INTO market_breadth (
            date,
            advance_count, decline_count, advance_ratio,
            width_50, count_250y
        ) VALUES (
            :date,
            :advance_count, :decline_count, :advance_ratio,
            :width_50, :count_250y
        )
        ON CONFLICT(date) DO UPDATE SET
            advance_count    = excluded.advance_count,
            decline_count    = excluded.decline_count,
            advance_ratio    = excluded.advance_ratio,
            width_50         = excluded.width_50,
            count_250y       = excluded.count_250y
        """,
        row,
    )


def upsert_signals(conn: sqlite3.Connection, rows: list):
    """批量插入/更新个股信号（按 date+ts_code 复合主键 UPSERT）。"""
    # 确保每行都有新字段默认值
    for row in rows:
        row.setdefault("private_sentiment", "")
        row.setdefault("master_confidence", 0)
        row.setdefault("is_hidden", 0)
        # VCP 特征默认值
        for vcp_col in [
            "compression_ratio", "wyckoff_ratio", "base_high_resistance",
            "base_max_depth_pct", "pivot_low", "atr_5", "atr_20", "atr_60",
            "closing_range_pct",
        ]:
            row.setdefault(vcp_col, 0)
        row.setdefault("is_higher_lows", 0)
        row.setdefault("vol_dry_up_days", 0)
        row.setdefault("trade_plan", "{}")
        row.setdefault("technical_commentary", "")
        # V3.13 情绪/概念 JSON 缓存
        row.setdefault("scoring_json", "{}")
        # V3.14 MA10 黄金坑特征
        row.setdefault("flagpole_gain", 0)
        row.setdefault("ma10_ratio", 0)
        row.setdefault("vol_ratio_to_ma5", 0)

    conn.executemany(
        """
        INSERT INTO signals (
            date, ts_code, name, industry,
            open, high, low, close, vol, amount, pct_chg,
            ma5, ma10, ma20, ma60, vol_ma5,
            ema5, ema13, bias_ema5, bias_ema13,
            vol_ratio, rs_strength,
            body, upper_shadow, lower_shadow, amplitude,
            is_doji, is_yang_doji, is_big_yang, is_limit_up,
            volatility_contraction,
            strategy, pattern_stage, confidence_score,
            private_sentiment, master_confidence, is_hidden,
            compression_ratio, wyckoff_ratio, is_higher_lows, vol_dry_up_days,
            base_high_resistance, base_max_depth_pct, pivot_low,
            atr_5, atr_20, atr_60, closing_range_pct,
            trade_plan, technical_commentary,
            scoring_json,
            flagpole_gain, ma10_ratio, vol_ratio_to_ma5
        ) VALUES (
            :date, :ts_code, :name, :industry,
            :open, :high, :low, :close, :vol, :amount, :pct_chg,
            :ma5, :ma10, :ma20, :ma60, :vol_ma5,
            :ema5, :ema13, :bias_ema5, :bias_ema13,
            :vol_ratio, :rs_strength,
            :body, :upper_shadow, :lower_shadow, :amplitude,
            :is_doji, :is_yang_doji, :is_big_yang, :is_limit_up,
            :volatility_contraction,
            :strategy, :pattern_stage, :confidence_score,
            :private_sentiment, :master_confidence, :is_hidden,
            :compression_ratio, :wyckoff_ratio, :is_higher_lows, :vol_dry_up_days,
            :base_high_resistance, :base_max_depth_pct, :pivot_low,
            :atr_5, :atr_20, :atr_60, :closing_range_pct,
            :trade_plan, :technical_commentary,
            :scoring_json,
            :flagpole_gain, :ma10_ratio, :vol_ratio_to_ma5
        )
        ON CONFLICT(date, ts_code) DO UPDATE SET
            name=excluded.name, industry=excluded.industry,
            open=excluded.open, high=excluded.high, low=excluded.low,
            close=excluded.close, vol=excluded.vol, amount=excluded.amount,
            pct_chg=excluded.pct_chg,
            ma5=excluded.ma5, ma10=excluded.ma10, ma20=excluded.ma20, ma60=excluded.ma60,
            vol_ma5=excluded.vol_ma5,
            ema5=excluded.ema5, ema13=excluded.ema13,
            bias_ema5=excluded.bias_ema5, bias_ema13=excluded.bias_ema13,
            vol_ratio=excluded.vol_ratio, rs_strength=excluded.rs_strength,
            body=excluded.body, upper_shadow=excluded.upper_shadow,
            lower_shadow=excluded.lower_shadow, amplitude=excluded.amplitude,
            is_doji=excluded.is_doji, is_yang_doji=excluded.is_yang_doji,
            is_big_yang=excluded.is_big_yang, is_limit_up=excluded.is_limit_up,
            volatility_contraction=excluded.volatility_contraction,
            strategy=excluded.strategy, pattern_stage=excluded.pattern_stage,
            confidence_score=excluded.confidence_score,
            master_confidence=excluded.master_confidence,
            is_hidden=excluded.is_hidden,
            compression_ratio=excluded.compression_ratio,
            wyckoff_ratio=excluded.wyckoff_ratio,
            is_higher_lows=excluded.is_higher_lows,
            vol_dry_up_days=excluded.vol_dry_up_days,
            base_high_resistance=excluded.base_high_resistance,
            base_max_depth_pct=excluded.base_max_depth_pct,
            pivot_low=excluded.pivot_low,
            atr_5=excluded.atr_5, atr_20=excluded.atr_20, atr_60=excluded.atr_60,
            closing_range_pct=excluded.closing_range_pct,
            trade_plan=excluded.trade_plan,
            technical_commentary=excluded.technical_commentary,
            flagpole_gain=excluded.flagpole_gain,
            ma10_ratio=excluded.ma10_ratio,
            vol_ratio_to_ma5=excluded.vol_ratio_to_ma5
            -- private_sentiment 和 scoring_json 由 sentiment_only / concept_only 维护，
            -- scan_market.py 不应覆盖这两个字段
        """,
        rows,
    )


def upsert_index_summary(conn: sqlite3.Connection, rows: list):
    """批量插入/更新指数摘要（按 date+ts_code 复合主键 UPSERT）。"""
    conn.executemany(
        """
        INSERT INTO index_summary (
            date, ts_code, name, open, high, low, close, vol, amount,
            pct_chg, ma5, ema5, ema13
        ) VALUES (
            :date, :ts_code, :name, :open, :high, :low, :close, :vol, :amount,
            :pct_chg, :ma5, :ema5, :ema13
        )
        ON CONFLICT(date, ts_code) DO UPDATE SET
            name=excluded.name, open=excluded.open, high=excluded.high,
            low=excluded.low, close=excluded.close, vol=excluded.vol,
            amount=excluded.amount, pct_chg=excluded.pct_chg,
            ma5=excluded.ma5, ema5=excluded.ema5,
            ema13=excluded.ema13
        """,
        rows,
    )


def upsert_market_macro_daily(conn: sqlite3.Connection, row: dict):
    """插入/更新每日宏观快照（按 date 主键 UPSERT）。

    V3.15: 停写红绿灯字段（traffic_climate/momentum_state/action_instruction/
    max_position_pct），改写宽度闸门字段（breadth_gate/width_50_ma10）。
    旧字段列保留，ON CONFLICT 不再更新它们，历史数据不受影响。
    """
    conn.execute(
        """
        INSERT INTO market_macro_daily (
            date, index_close, index_ma20, index_ma60,
            ma20_direction, ma60_direction,
            count_250y, count_250y_ma10, width_50,
            total_amount, amount_ratio,
            breadth_gate, width_50_ma10,
            style_delta, style_direction, style_stable, width_50_extreme
        ) VALUES (
            :date, :index_close, :index_ma20, :index_ma60,
            :ma20_direction, :ma60_direction,
            :count_250y, :count_250y_ma10, :width_50,
            :total_amount, :amount_ratio,
            :breadth_gate, :width_50_ma10,
            :style_delta, :style_direction, :style_stable, :width_50_extreme
        )
        ON CONFLICT(date) DO UPDATE SET
            index_close      = excluded.index_close,
            index_ma20       = excluded.index_ma20,
            index_ma60       = excluded.index_ma60,
            ma20_direction   = excluded.ma20_direction,
            ma60_direction   = excluded.ma60_direction,
            count_250y       = excluded.count_250y,
            count_250y_ma10  = excluded.count_250y_ma10,
            width_50         = excluded.width_50,
            total_amount     = excluded.total_amount,
            amount_ratio     = excluded.amount_ratio,
            breadth_gate     = excluded.breadth_gate,
            width_50_ma10    = excluded.width_50_ma10,
            style_delta      = excluded.style_delta,
            style_direction  = excluded.style_direction,
            style_stable     = excluded.style_stable,
            width_50_extreme = excluded.width_50_extreme
        """,
        row,
    )


def upsert_top_100_history(conn: sqlite3.Connection, rows: list):
    """批量插入/更新 TOP 100 历史（按 date+ts_code 复合主键 UPSERT）。"""
    conn.executemany(
        """
        INSERT INTO top_100_history (
            date, ts_code, name, amount, pct_chg
        ) VALUES (
            :date, :ts_code, :name, :amount, :pct_chg
        )
        ON CONFLICT(date, ts_code) DO UPDATE SET
            name   = excluded.name,
            amount = excluded.amount,
            pct_chg = excluded.pct_chg
        """,
        rows,
    )


def upsert_ai_radar_reports(conn: sqlite3.Connection, row: dict):
    """插入/更新 AI 雷达报告（按 date 主键 UPSERT）。"""
    conn.execute(
        """
        INSERT INTO ai_radar_reports (
            date, market_summary, theme_clusters, traffic_light,
            style_analysis, generated_at
        ) VALUES (
            :date, :market_summary, :theme_clusters, :traffic_light,
            :style_analysis, :generated_at
        )
        ON CONFLICT(date) DO UPDATE SET
            market_summary  = excluded.market_summary,
            theme_clusters  = excluded.theme_clusters,
            traffic_light   = excluded.traffic_light,
            style_analysis  = excluded.style_analysis,
            generated_at    = excluded.generated_at
        """,
        row,
    )


def upsert_signal_pool_summary(conn: sqlite3.Connection, row: dict):
    """插入/更新信号池 AI 总结（按 date 主键 UPSERT）。"""
    conn.execute(
        """
        INSERT INTO signal_pool_summaries (
            date, summary, clusters, raw_stats, model, generated_at
        ) VALUES (
            :date, :summary, :clusters, :raw_stats, :model, :generated_at
        )
        ON CONFLICT(date) DO UPDATE SET
            summary      = excluded.summary,
            clusters     = excluded.clusters,
            raw_stats    = excluded.raw_stats,
            model        = excluded.model,
            generated_at = excluded.generated_at
        """,
        row,
    )


def upsert_daily_indicators(conn: sqlite3.Connection, rows: list):
    """批量插入/更新全市场每日指标（按 date+ts_code 复合主键 UPSERT）。"""
    conn.executemany(
        """
        INSERT INTO daily_indicators (
            date, ts_code, open, high, low, close,
            vol, vol_ma5, ma5, ma10, ma20
        ) VALUES (
            :date, :ts_code, :open, :high, :low, :close,
            :vol, :vol_ma5, :ma5, :ma10, :ma20
        )
        ON CONFLICT(date, ts_code) DO UPDATE SET
            open=excluded.open, high=excluded.high, low=excluded.low,
            close=excluded.close, vol=excluded.vol,
            vol_ma5=excluded.vol_ma5,
            ma5=excluded.ma5, ma10=excluded.ma10, ma20=excluded.ma20
        """,
        rows,
    )


def upsert_rs_daily(conn: sqlite3.Connection, rows: list):
    """批量插入/更新全市场 RS 指标（按 date+ts_code 复合主键 UPSERT）。"""
    conn.executemany(
        """
        INSERT INTO rs_daily (
            date, ts_code, rs
        ) VALUES (
            :date, :ts_code, :rs
        )
        ON CONFLICT(date, ts_code) DO UPDATE SET
            rs = excluded.rs
        """,
        rows,
    )


def upsert_xueqiu_posts(conn: sqlite3.Connection, rows: list):
    """批量插入/更新雪球大V原始动态（按 post_id 主键 UPSERT）。"""
    if not rows:
        return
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
            date=excluded.date,
            content=excluded.content,
            content_hash=excluded.content_hash,
            like_count=excluded.like_count,
            comment_count=excluded.comment_count,
            repost_count=excluded.repost_count,
            fetched_at=excluded.fetched_at
        """,
        rows,
    )


def upsert_xueqiu_summaries(conn: sqlite3.Connection, rows: list):
    """批量插入/更新雪球大V AI 摘要（按 date+user_id 复合主键 UPSERT）。"""
    if not rows:
        return
    conn.executemany(
        """
        INSERT INTO xueqiu_summaries (
            date, user_id, user_name, summary, key_points,
            mentions_stocks, mentions_sectors, action_signals,
            post_count, posts_hash, model, generated_at
        ) VALUES (
            :date, :user_id, :user_name, :summary, :key_points,
            :mentions_stocks, :mentions_sectors, :action_signals,
            :post_count, :posts_hash, :model, :generated_at
        )
        ON CONFLICT(date, user_id) DO UPDATE SET
            user_name=excluded.user_name,
            summary=excluded.summary,
            key_points=excluded.key_points,
            mentions_stocks=excluded.mentions_stocks,
            mentions_sectors=excluded.mentions_sectors,
            action_signals=excluded.action_signals,
            post_count=excluded.post_count,
            posts_hash=excluded.posts_hash,
            model=excluded.model,
            generated_at=excluded.generated_at
        """,
        rows,
    )


def upsert_feishu_essays(conn: sqlite3.Connection, rows: list):
    """批量插入/更新飞书小作文（按 date+essay_id 复合主键 UPSERT）。

    rows 字段：date, essay_id, source, content, raw_text, created_at, published_at
    published_at 为消息真实发布时间（北京时间），created_at 为抓取入库时间。
    """
    if not rows:
        return
    conn.executemany(
        """
        INSERT INTO feishu_essays (
            date, essay_id, source, content, raw_text, created_at, published_at
        ) VALUES (
            :date, :essay_id, :source, :content, :raw_text, :created_at, :published_at
        )
        ON CONFLICT(date, essay_id) DO UPDATE SET
            source=excluded.source,
            content=excluded.content,
            raw_text=excluded.raw_text,
            created_at=excluded.created_at,
            published_at=excluded.published_at
        """,
        rows,
    )


def upsert_essay_digest(conn: sqlite3.Connection, row: dict):
    """插入/更新小作文每日结构化摘要（按 date 主键 UPSERT）。"""
    conn.execute(
        """
        INSERT INTO essay_daily_digest (
            date, total_essays, digest_json, model, generated_at
        ) VALUES (
            :date, :total_essays, :digest_json, :model, :generated_at
        )
        ON CONFLICT(date) DO UPDATE SET
            total_essays=excluded.total_essays,
            digest_json=excluded.digest_json,
            model=excluded.model,
            generated_at=excluded.generated_at
        """,
        row,
    )


def get_essay_digest(conn: sqlite3.Connection, date: str):
    """读取指定日期的小作文结构化摘要，不存在返回 None。"""
    return conn.execute(
        "SELECT date, total_essays, digest_json, model, generated_at "
        "FROM essay_daily_digest WHERE date = ?",
        (date,),
    ).fetchone()


def upsert_agent_memory(conn: sqlite3.Connection, row: dict):
    """插入/更新 Agent 每日记忆（按 date 主键 UPSERT）。"""
    conn.execute(
        """
        INSERT INTO agent_memory (
            date, generated_at, narratives, big_v_views, divergences,
            overall_judgment, confidence, consensus_opportunities,
            divergence_risks, watch_tomorrow, conclusion,
            verified_yesterday, raw_analysis
        ) VALUES (
            :date, :generated_at, :narratives, :big_v_views, :divergences,
            :overall_judgment, :confidence, :consensus_opportunities,
            :divergence_risks, :watch_tomorrow, :conclusion,
            :verified_yesterday, :raw_analysis
        )
        ON CONFLICT(date) DO UPDATE SET
            generated_at=excluded.generated_at,
            narratives=excluded.narratives,
            big_v_views=excluded.big_v_views,
            divergences=excluded.divergences,
            overall_judgment=excluded.overall_judgment,
            confidence=excluded.confidence,
            consensus_opportunities=excluded.consensus_opportunities,
            divergence_risks=excluded.divergence_risks,
            watch_tomorrow=excluded.watch_tomorrow,
            conclusion=excluded.conclusion,
            verified_yesterday=excluded.verified_yesterday,
            raw_analysis=excluded.raw_analysis
        """,
        row,
    )


def get_agent_memory(conn: sqlite3.Connection, date: str) -> dict | None:
    """读取指定日期的 Agent 记忆。"""
    row = conn.execute(
        "SELECT * FROM agent_memory WHERE date = ?",
        (date,),
    ).fetchone()
    if row is None:
        return None
    cols = [d[1] for d in conn.execute("PRAGMA table_info(agent_memory)").fetchall()]
    return dict(zip(cols, row))


def get_agent_memory_range(conn: sqlite3.Connection, start_date: str, end_date: str) -> list:
    """读取日期范围内的 Agent 记忆。"""
    rows = conn.execute(
        "SELECT * FROM agent_memory WHERE date BETWEEN ? AND ? ORDER BY date DESC",
        (start_date, end_date),
    ).fetchall()
    if not rows:
        return []
    cols = [d[1] for d in conn.execute("PRAGMA table_info(agent_memory)").fetchall()]
    return [dict(zip(cols, row)) for row in rows]


def delete_agent_memory_before(conn: sqlite3.Connection, before_date: str) -> int:
    """删除指定日期之前的 Agent 记忆，返回删除行数。"""
    result = conn.execute(
        "DELETE FROM agent_memory WHERE date < ?",
        (before_date,),
    )
    return result.rowcount


# ── 快速验证 ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 60)
    print("AlphaRadar V1 — SQLite 数据库模块 · 快速验证")
    print("=" * 60)
    init_db()
    print(f"[OK] 数据库已初始化: {DB_PATH}")

    conn = get_connection()
    try:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        print(f"[OK] 表列表: {[t[0] for t in tables]}")
    finally:
        conn.close()
