-- ============================================================
-- Migration: 新增 xueqiu_posts 雪球大V原始动态表
-- ============================================================
-- 在 Supabase Dashboard → SQL Editor 中执行此文件全部内容。
-- 幂等设计：IF NOT EXISTS / DROP POLICY IF EXISTS，可重复执行。
-- ============================================================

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
