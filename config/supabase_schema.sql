-- ============================================================
-- AlphaRadar V1 — Supabase 建表脚本
-- ============================================================
-- 在 Supabase Dashboard → SQL Editor 中执行此文件全部内容。
-- 幂等设计：IF NOT EXISTS，可重复执行。
-- ============================================================

-- ── 1. signals 个股信号表 ──────────────────────────────────────
CREATE TABLE IF NOT EXISTS signals (
    date                    TEXT NOT NULL,
    ts_code                 TEXT NOT NULL,
    name                    TEXT,
    industry                TEXT,
    -- 基础行情
    open                    REAL,
    high                    REAL,
    low                     REAL,
    close                   REAL,
    vol                     REAL,
    amount                  REAL,
    pct_chg                 REAL,
    -- 均线系统
    ma5                     REAL,
    ma10                    REAL,
    ma20                    REAL,
    ma60                    REAL,
    vol_ma5                 REAL,
    -- EMA + 乖离率
    ema5                    REAL,
    ema13                   REAL,
    bias_ema5               REAL,
    bias_ema13              REAL,
    -- 量比 + 通达信原始相对强度
    vol_ratio               REAL,
    rs_strength             REAL,
    -- K线形态
    body                    REAL,
    upper_shadow            REAL,
    lower_shadow            REAL,
    amplitude               REAL,
    is_doji                 INTEGER DEFAULT 0,
    is_yang_doji            INTEGER DEFAULT 0,
    is_big_yang             INTEGER DEFAULT 0,
    is_limit_up             INTEGER DEFAULT 0,
    volatility_contraction  INTEGER DEFAULT 0,
    -- 策略判定
    strategy                TEXT,
    pattern_stage           TEXT,
    confidence_score        REAL DEFAULT 0,
    -- V2.0 Master Agent 预留字段
    private_sentiment       TEXT DEFAULT '',
    master_confidence       REAL DEFAULT 0,
    is_hidden               BOOLEAN DEFAULT false,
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
    technical_commentary    TEXT DEFAULT '',
    -- V3.13 情绪/概念 JSON 缓存（复用原 scoring_json 字段）
    scoring_json            TEXT DEFAULT '{}',
    -- V3.14 MA10 黄金坑特征
    flagpole_gain           REAL DEFAULT 0,
    ma10_ratio              REAL DEFAULT 0,
    vol_ratio_to_ma5        REAL DEFAULT 0,
    PRIMARY KEY (date, ts_code)
);

-- ── 2. market_breadth 市场温度计 ──────────────────────────────
CREATE TABLE IF NOT EXISTS market_breadth (
    date             TEXT PRIMARY KEY,
    advance_count    INTEGER,
    decline_count    INTEGER,
    advance_ratio    REAL,
    width_50         REAL,
    count_250y       INTEGER
);

-- ── 3. index_summary 指数摘要 ──────────────────────────────────
CREATE TABLE IF NOT EXISTS index_summary (
    date        TEXT NOT NULL,
    ts_code     TEXT NOT NULL,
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

-- ── 索引 ───────────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(date);
CREATE INDEX IF NOT EXISTS idx_signals_code ON signals(ts_code);
CREATE INDEX IF NOT EXISTS idx_signals_strategy ON signals(strategy);
CREATE INDEX IF NOT EXISTS idx_index_date ON index_summary(date);

-- ── RLS 策略 ───────────────────────────────────────────────────
-- 启用行级安全
ALTER TABLE signals ENABLE ROW LEVEL SECURITY;
ALTER TABLE market_breadth ENABLE ROW LEVEL SECURITY;
ALTER TABLE index_summary ENABLE ROW LEVEL SECURITY;

-- 公开读取策略: 匿名用户可读非隐藏数据
DROP POLICY IF EXISTS "Public read visible signals" ON signals;
CREATE POLICY "Public read visible signals" ON signals
    FOR SELECT USING (is_hidden = false);

DROP POLICY IF EXISTS "Public read market_breadth" ON market_breadth;
CREATE POLICY "Public read market_breadth" ON market_breadth
    FOR SELECT USING (true);

DROP POLICY IF EXISTS "Public read index_summary" ON index_summary;
CREATE POLICY "Public read index_summary" ON index_summary
    FOR SELECT USING (true);

-- service_role 拥有完整读写权限（默认已具备，此处显式确认）
-- 通过 service_role key 写入数据时无需额外策略

-- ── 迁移: 为已存在的 signals 表添加 VCP 列 ───────
-- 在 Supabase SQL Editor 中执行以下 ALTER TABLE（幂等，已存在的列会报错但无影响）
ALTER TABLE signals ADD COLUMN IF NOT EXISTS compression_ratio    REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS wyckoff_ratio        REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS is_higher_lows       INTEGER DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS vol_dry_up_days      INTEGER DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS base_high_resistance REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS base_max_depth_pct   REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS pivot_low            REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS atr_5                REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS atr_20               REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS atr_60               REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS closing_range_pct    REAL DEFAULT 0;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS trade_plan           TEXT DEFAULT '{}';
ALTER TABLE signals ADD COLUMN IF NOT EXISTS technical_commentary TEXT DEFAULT '';
ALTER TABLE signals ADD COLUMN IF NOT EXISTS matched_essays      TEXT DEFAULT NULL;

-- ── 迁移: 为已存在的 signals 表添加 V3.13 情绪/概念 JSON 列 ───────
ALTER TABLE signals ADD COLUMN IF NOT EXISTS scoring_json         TEXT DEFAULT '{}';

-- ── 迁移: signals 表扩展列（交易计划拆解 + 额外指标）───
ALTER TABLE signals ADD COLUMN IF NOT EXISTS financial_alert      TEXT DEFAULT '';

ALTER TABLE signals ADD COLUMN IF NOT EXISTS vol_ma10             REAL;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS vol_ma20             REAL;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS rs_rating            REAL;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS entry_point          REAL;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS stop_loss            REAL;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS take_profit          REAL;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS risk_reward_ratio    REAL;
ALTER TABLE signals ADD COLUMN IF NOT EXISTS pattern_strength     INTEGER;

-- ── 迁移: market_breadth 扩展列 ────────────────────
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS valid_count       INTEGER;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS above_ma20_count  INTEGER;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS above_ma20_pct    REAL;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS above_ma50_count  INTEGER;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS above_ma50_pct    REAL;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS new_high_100      INTEGER;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS new_high_250      INTEGER;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS flat_count        INTEGER;
ALTER TABLE market_breadth ADD COLUMN IF NOT EXISTS avg_close         REAL;

-- ── 迁移: index_summary 扩展列 ─────────────────────
ALTER TABLE index_summary ADD COLUMN IF NOT EXISTS ma13  REAL;

-- ── 4. market_macro_daily 每日宏观快照 ───────────────────────
CREATE TABLE IF NOT EXISTS market_macro_daily (
    date                TEXT PRIMARY KEY,
    index_close         REAL,
    index_ma20          REAL,
    index_ma60          REAL,
    ma20_direction      TEXT,
    ma60_direction      TEXT,
    count_250y          INTEGER,
    count_250y_ma10     REAL,
    width_50            REAL,
    total_amount        REAL,
    amount_ratio        REAL,
    traffic_climate     TEXT,
    momentum_state      TEXT,
    action_instruction  TEXT,
    max_position_pct    INTEGER,
    breadth_gate        TEXT,
    width_50_ma10       REAL,
    style_delta         REAL,
    style_direction     TEXT,
    style_stable        INTEGER,
    width_50_extreme    TEXT
);

-- ── 迁移: V3.15 宽度闸门列（已存在库执行） ─────────────────────
ALTER TABLE market_macro_daily ADD COLUMN IF NOT EXISTS breadth_gate TEXT;
ALTER TABLE market_macro_daily ADD COLUMN IF NOT EXISTS width_50_ma10 REAL;

-- ── 5. top_100_history TOP100 历史 (霸榜值) ───────────────────
CREATE TABLE IF NOT EXISTS top_100_history (
    date        TEXT NOT NULL,
    ts_code     TEXT NOT NULL,
    name        TEXT,
    amount      REAL,
    pct_chg     REAL,
    PRIMARY KEY (date, ts_code)
);

-- ── 6. ai_radar_reports AI 雷达报告 ────────────────────────────
CREATE TABLE IF NOT EXISTS ai_radar_reports (
    date                TEXT PRIMARY KEY,
    market_summary      TEXT,
    theme_clusters      TEXT,
    traffic_light       TEXT,
    style_analysis      TEXT,
    generated_at        TEXT
);

-- ── 7. daily_indicators 全市场每日指标 (K线 + 均线 + 成交量) ─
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

-- ── 8. rs_daily 全市场每日相对强度 ────────────────────────────
CREATE TABLE IF NOT EXISTS rs_daily (
    date        TEXT NOT NULL,
    ts_code     TEXT NOT NULL,
    rs          REAL,
    PRIMARY KEY (date, ts_code)
);

-- ── 新增索引 ───────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_top100_date ON top_100_history(date);
CREATE INDEX IF NOT EXISTS idx_top100_code ON top_100_history(ts_code);
CREATE INDEX IF NOT EXISTS idx_macro_date ON market_macro_daily(date);
-- K线查询核心索引：前端按 ts_code + date DESC 查 daily_indicators/rs_daily
CREATE INDEX IF NOT EXISTS idx_daily_ts_date ON daily_indicators(ts_code, date DESC);
CREATE INDEX IF NOT EXISTS idx_rs_ts_date ON rs_daily(ts_code, date DESC);

-- ── RLS 策略 ───────────────────────────────────────────────────
ALTER TABLE market_macro_daily ENABLE ROW LEVEL SECURITY;
ALTER TABLE top_100_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_radar_reports ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public read market_macro_daily" ON market_macro_daily;
CREATE POLICY "Public read market_macro_daily" ON market_macro_daily
    FOR SELECT USING (true);

DROP POLICY IF EXISTS "Public read top_100_history" ON top_100_history;
CREATE POLICY "Public read top_100_history" ON top_100_history
    FOR SELECT USING (true);

DROP POLICY IF EXISTS "Public read ai_radar_reports" ON ai_radar_reports;
CREATE POLICY "Public read ai_radar_reports" ON ai_radar_reports
    FOR SELECT USING (true);

ALTER TABLE daily_indicators ENABLE ROW LEVEL SECURITY;
ALTER TABLE rs_daily ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public read daily_indicators" ON daily_indicators;
CREATE POLICY "Public read daily_indicators" ON daily_indicators
    FOR SELECT USING (true);

DROP POLICY IF EXISTS "Public read rs_daily" ON rs_daily;
CREATE POLICY "Public read rs_daily" ON rs_daily
    FOR SELECT USING (true);

-- ── 9. xueqiu_summaries 雪球大V AI 摘要 ─────────────────────
CREATE TABLE IF NOT EXISTS xueqiu_summaries (
    date             TEXT NOT NULL,
    user_id          TEXT NOT NULL,
    user_name        TEXT,
    summary          TEXT,
    key_points       JSONB DEFAULT '[]',
    mentions_stocks  JSONB DEFAULT '[]',
    mentions_sectors JSONB DEFAULT '[]',
    action_signals   JSONB DEFAULT '[]',
    post_count       INTEGER DEFAULT 0,
    posts_hash       TEXT,
    model            TEXT,
    generated_at     TEXT,
    PRIMARY KEY (date, user_id)
);
ALTER TABLE xueqiu_summaries ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read xueqiu_summaries" ON xueqiu_summaries;
CREATE POLICY "Public read xueqiu_summaries" ON xueqiu_summaries
    FOR SELECT USING (true);

-- ── 11. xueqiu_posts 雪球大V原始动态 ──────────────────────────
CREATE TABLE IF NOT EXISTS xueqiu_posts (
    date            TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    user_name       TEXT,
    post_id         TEXT NOT NULL,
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
CREATE INDEX IF NOT EXISTS idx_xueqiu_posts_date ON xueqiu_posts(date);
CREATE INDEX IF NOT EXISTS idx_xueqiu_posts_user ON xueqiu_posts(user_id);
ALTER TABLE xueqiu_posts ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read xueqiu_posts" ON xueqiu_posts;
CREATE POLICY "Public read xueqiu_posts" ON xueqiu_posts
    FOR SELECT USING (true);

-- ── 12. signal_pool_summaries 信号池 AI 总结 ─────────────────
CREATE TABLE IF NOT EXISTS signal_pool_summaries (
    date            TEXT PRIMARY KEY,
    summary         TEXT,
    clusters        TEXT DEFAULT '[]',
    raw_stats       TEXT DEFAULT '{}',
    model           TEXT,
    generated_at    TEXT
);
ALTER TABLE signal_pool_summaries ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read signal_pool_summaries" ON signal_pool_summaries;
CREATE POLICY "Public read signal_pool_summaries" ON signal_pool_summaries
    FOR SELECT USING (true);

-- ── 13. agent_memory Daily Briefing Agent 记忆 ─────────────────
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
ALTER TABLE agent_memory ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read agent_memory" ON agent_memory;
CREATE POLICY "Public read agent_memory" ON agent_memory
    FOR SELECT USING (true);

-- ── 14. essay_daily_digest 小作文每日结构化摘要（V2.0）─────────────────
CREATE TABLE IF NOT EXISTS essay_daily_digest (
    date            TEXT PRIMARY KEY,
    total_essays    INTEGER,
    digest_json     TEXT,
    model           TEXT,
    generated_at    TEXT
);
ALTER TABLE essay_daily_digest ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read essay_daily_digest" ON essay_daily_digest;
CREATE POLICY "Public read essay_daily_digest" ON essay_daily_digest
    FOR SELECT USING (true);
