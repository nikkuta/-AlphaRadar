"""
雪球大V爬虫模块 — 单元测试
==========================
修复前端仅显示 1 位大V、部分大V动态漏抓问题时的增量测试。

覆盖：
1. Cookie 字符串解析
2. HTML 清洗与纯文本提取
3. API status → 统一 post 结构
4. ±7 天日期窗口过滤
5. posts_hash 计算与摘要幂等检查
6. 日缓存脏数据检测（用户覆盖度不足时失效重抓）
7. fetch_xueqiu_posts force / skip_spider / 覆盖度行为
"""

import sys
import unittest
import sqlite3
import tempfile
import json
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest import mock

# ── 路径注入 ──────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from crawlers.xueqiu_spider import (  # noqa: E402
    parse_cookie_str,
    strip_html,
    ms_to_iso,
    ms_to_datetime,
    normalize_status,
)
from crawlers import xueqiu_adapter as adapter  # noqa: E402
from core.db import init_db, DB_PATH as _ORIGINAL_DB_PATH  # noqa: E402
import core.db as db  # noqa: E402


# ═══════════════════════════════════════════════════════════════════════
#  辅助函数
# ═══════════════════════════════════════════════════════════════════════


def _make_temp_db() -> sqlite3.Connection:
    """在临时文件上创建完整测试库表结构。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db.DB_PATH = Path(tmp.name)
    init_db()
    return sqlite3.connect(str(db.DB_PATH))


def _reset_db_path():
    """恢复原始 DB_PATH。"""
    db.DB_PATH = _ORIGINAL_DB_PATH


def _make_status(
    status_id: str = "123",
    created_at_ms: int = 0,
    text: str = "",
    retweet_status_id: int = 0,
    time_before: str = "",
    like_count: int = 0,
    reply_count: int = 0,
    retweet_count: int = 0,
) -> dict:
    """构造模拟雪球 API status。"""
    return {
        "id": status_id,
        "created_at": created_at_ms,
        "text": text,
        "retweet_status_id": retweet_status_id,
        "timeBefore": time_before,
        "like_count": like_count,
        "reply_count": reply_count,
        "retweet_count": retweet_count,
    }


# ═══════════════════════════════════════════════════════════════════════
#  测试用例
# ═══════════════════════════════════════════════════════════════════════


class TestParseCookieStr(unittest.TestCase):
    """测试 Cookie 字符串解析。"""

    def test_parse_simple_cookie(self):
        """普通 Cookie 字符串解析为 DrissionPage 格式。"""
        s = "xq_a_token=abc; xq_r_token=def; xq_is_login=1"
        cookies = parse_cookie_str(s)
        self.assertEqual(len(cookies), 3)
        self.assertEqual(cookies[0]["name"], "xq_a_token")
        self.assertEqual(cookies[0]["value"], "abc")
        self.assertEqual(cookies[0]["domain"], ".xueqiu.com")
        self.assertEqual(cookies[0]["path"], "/")

    def test_ignore_invalid_parts(self):
        """忽略空片段和无等号片段。"""
        s = "a=1;; b=2; invalid ; c=3"
        cookies = parse_cookie_str(s)
        self.assertEqual([c["name"] for c in cookies], ["a", "b", "c"])


class TestStripHtml(unittest.TestCase):
    """测试 HTML 清洗。"""

    def test_strip_br_and_a_tag(self):
        """<br> 转换行，<a> 保留文本。"""
        raw = "hello<br/>world<a href='/S'>$股票$</a>"
        out = strip_html(raw)
        self.assertIn("hello", out)
        self.assertIn("world", out)
        self.assertIn("$股票$", out)
        self.assertNotIn("<a", out)
        self.assertNotIn("<br", out)

    def test_img_placeholder(self):
        """<img> 替换为 [图片]。"""
        raw = "看图<img src='x.jpg' />后续"
        self.assertIn("[图片]", strip_html(raw))

    def test_html_entities(self):
        """HTML 实体解码。"""
        raw = "a&lt;b&amp;c&quot;d"
        self.assertEqual(strip_html(raw), "a<b&c\"d")


class TestMsToIso(unittest.TestCase):
    """测试毫秒时间戳转换。"""

    def test_ms_to_iso(self):
        """毫秒转日期字符串。"""
        dt = datetime(2026, 6, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        ms = int(dt.timestamp() * 1000)
        self.assertEqual(ms_to_iso(ms), "2026-06-29")

    def test_ms_to_datetime(self):
        """毫秒转 ISO datetime。"""
        dt = datetime(2026, 6, 29, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        ms = int(dt.timestamp() * 1000)
        self.assertEqual(ms_to_datetime(ms), dt.isoformat())


class TestNormalizeStatus(unittest.TestCase):
    """测试 API status 标准化。"""

    def test_original_post(self):
        """原发帖子标准化。"""
        dt = datetime(2026, 6, 29, 11, 58, 0, tzinfo=timezone(timedelta(hours=8)))
        status = _make_status(
            status_id="999",
            created_at_ms=int(dt.timestamp() * 1000),
            text="看好 $金山办公(SH688111)$",
            like_count=5,
            reply_count=2,
            retweet_count=1,
        )
        post = normalize_status(status, "6286594726", "Veget")
        self.assertEqual(post["user_id"], "6286594726")
        self.assertEqual(post["user_name"], "Veget")
        self.assertEqual(post["post_id"], "999")
        self.assertEqual(post["post_type"], "original")
        self.assertIn("金山办公", post["content"])
        self.assertEqual(post["like_count"], 5)
        self.assertEqual(post["comment_count"], 2)
        self.assertEqual(post["repost_count"], 1)
        self.assertTrue(post["content_hash"])
        self.assertTrue(post["post_url"].endswith("/6286594726/999"))

    def test_repost_post(self):
        """转发帖子识别为 repost。"""
        status = _make_status(
            status_id="100",
            text="",
            retweet_status_id=12345,
        )
        post = normalize_status(status, "1", "u")
        self.assertEqual(post["post_type"], "repost")

    def test_reply_post(self):
        """回复帖子识别为 reply。"""
        status = _make_status(
            status_id="101",
            text="回复@某人: 同意",
            retweet_status_id=12345,
        )
        post = normalize_status(status, "1", "u")
        self.assertEqual(post["post_type"], "reply")


class TestFilterPostsByDateWindow(unittest.TestCase):
    """测试日期窗口过滤。"""

    def test_keep_within_window(self):
        """保留 ±7 天内帖子。"""
        posts = [
            {"datetime_exact": "2026-06-29T10:00:00+08:00"},
            {"datetime_exact": "2026-06-22T10:00:00+08:00"},  # 边界
        ]
        filtered = adapter._filter_posts_by_date_window(posts, "2026-06-29", days=7)
        self.assertEqual(len(filtered), 2)

    def test_drop_ancient_posts(self):
        """剔除远古置顶帖。"""
        posts = [
            {"datetime_exact": "2026-06-29T10:00:00+08:00"},
            {"datetime_exact": "2023-01-01T10:00:00+08:00"},
        ]
        filtered = adapter._filter_posts_by_date_window(posts, "2026-06-29", days=7)
        self.assertEqual(len(filtered), 1)


class TestComputePostsHash(unittest.TestCase):
    """测试 posts_hash 计算。"""

    def test_consistent_hash(self):
        """相同帖子不同顺序得到相同 hash。"""
        p1 = {"datetime_exact": "2026-06-29T10:00:00+08:00", "content_hash": "abc"}
        p2 = {"datetime_exact": "2026-06-29T11:00:00+08:00", "content_hash": "def"}
        h1 = adapter.compute_posts_hash([p1, p2])
        h2 = adapter.compute_posts_hash([p2, p1])
        self.assertEqual(h1, h2)

    def test_empty_hash(self):
        """空列表返回空字符串。"""
        self.assertEqual(adapter.compute_posts_hash([]), "")


class TestHasSummaryForHash(unittest.TestCase):
    """测试摘要幂等检查。"""

    def setUp(self):
        self.conn = _make_temp_db()

    def tearDown(self):
        self.conn.close()
        _reset_db_path()

    def test_existing_hash_matches(self):
        """DB 中存在相同 hash 返回 True。"""
        self.conn.execute(
            "INSERT INTO xueqiu_summaries (date, user_id, posts_hash) VALUES (?, ?, ?)",
            ("2026-06-29", "123", "deadbeef"),
        )
        self.conn.commit()
        self.assertTrue(adapter.has_summary_for_hash("2026-06-29", "123", "deadbeef"))

    def test_missing_hash(self):
        """DB 中无记录返回 False。"""
        self.assertFalse(adapter.has_summary_for_hash("2026-06-29", "123", "deadbeef"))


class TestLoadDailyCacheDirty(unittest.TestCase):
    """测试日缓存脏数据检测。"""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        adapter.NEWS_CACHE_DIR = Path(self.tmp_dir.name)

    def tearDown(self):
        self.tmp_dir.cleanup()
        # 恢复原始缓存目录
        from config.settings import NEWS_CACHE_DIR
        adapter.NEWS_CACHE_DIR = NEWS_CACHE_DIR

    def test_valid_cache(self):
        """覆盖全部用户时返回缓存。"""
        cache_file = adapter._daily_cache_path("2026-06-29")
        cache_file.write_text(
            json.dumps(
                [
                    {"user_id": "1", "content": "a"},
                    {"user_id": "2", "content": "b"},
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cached = adapter._load_daily_cache("2026-06-29", expected_user_ids=["1", "2"])
        self.assertIsNotNone(cached)
        self.assertEqual(len(cached), 2)

    def test_dirty_cache_missing_user(self):
        """缺失用户时视为脏缓存返回 None。"""
        cache_file = adapter._daily_cache_path("2026-06-29")
        cache_file.write_text(
            json.dumps([{"user_id": "1", "content": "a"}], ensure_ascii=False),
            encoding="utf-8",
        )
        cached = adapter._load_daily_cache("2026-06-29", expected_user_ids=["1", "2"])
        self.assertIsNone(cached)


class TestFetchXueqiuPosts(unittest.TestCase):
    """测试 fetch_xueqiu_posts 缓存/强制/跳过策略。"""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        adapter.NEWS_CACHE_DIR = Path(self.tmp_dir.name)
        self._patchers = []

    def tearDown(self):
        for p in self._patchers:
            p.stop()
        self.tmp_dir.cleanup()
        from config.settings import NEWS_CACHE_DIR
        adapter.NEWS_CACHE_DIR = NEWS_CACHE_DIR

    def _mock_crawler(self, posts):
        """mock XueqiuCrawler 返回指定 posts。"""
        class FakeCrawler:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def fetch_multiple_users(self, *args, **kwargs):
                return posts

        p = mock.patch("crawlers.xueqiu_adapter.XueqiuCrawler", FakeCrawler)
        self._patchers.append(p)
        p.start()

    def test_force_bypasses_cache(self):
        """force=True 时跳过缓存重新抓取。"""
        cache_file = adapter._daily_cache_path("2026-06-29")
        cache_file.write_text(
            json.dumps([{"user_id": "1", "content": "cached"}], ensure_ascii=False),
            encoding="utf-8",
        )

        self._mock_crawler([{"user_id": "1", "content": "fresh", "datetime_exact": "2026-06-29T10:00:00+08:00"}])

        with mock.patch.object(adapter, "_store_posts_to_sqlite"):
            with mock.patch.object(adapter, "_save_daily_cache") as mock_save:
                posts = adapter.fetch_xueqiu_posts(
                    "2026-06-29",
                    user_ids=["1"],
                    force=True,
                )
                self.assertEqual(len(posts), 1)
                self.assertEqual(posts[0]["content"], "fresh")
                mock_save.assert_called_once()

    def test_skip_spider_returns_cache(self):
        """skip_spider=True 时优先返回缓存。"""
        cache_file = adapter._daily_cache_path("2026-06-29")
        cache_file.write_text(
            json.dumps([{"user_id": "1", "content": "cached"}], ensure_ascii=False),
            encoding="utf-8",
        )

        with mock.patch.object(adapter, "_store_posts_to_sqlite"):
            posts = adapter.fetch_xueqiu_posts(
                "2026-06-29",
                user_ids=["1"],
                skip_spider=True,
            )
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0]["content"], "cached")

    def test_refetch_on_dirty_cache(self):
        """缓存用户覆盖度不足时自动重新抓取。"""
        cache_file = adapter._daily_cache_path("2026-06-29")
        cache_file.write_text(
            json.dumps([{"user_id": "1", "content": "cached"}], ensure_ascii=False),
            encoding="utf-8",
        )

        self._mock_crawler([
            {"user_id": "1", "content": "a", "datetime_exact": "2026-06-29T10:00:00+08:00"},
            {"user_id": "2", "content": "b", "datetime_exact": "2026-06-29T10:00:00+08:00"},
        ])

        with mock.patch.object(adapter, "_store_posts_to_sqlite"):
            with mock.patch.object(adapter, "_save_daily_cache"):
                posts = adapter.fetch_xueqiu_posts(
                    "2026-06-29",
                    user_ids=["1", "2"],
                )
                self.assertEqual(len(posts), 2)

    def test_raise_on_error(self):
        """raise_on_error=True 时异常直接抛出。"""
        class FailingCrawler:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("Chrome 启动失败")

        p = mock.patch("crawlers.xueqiu_adapter.XueqiuCrawler", FailingCrawler)
        self._patchers.append(p)
        p.start()

        with self.assertRaises(RuntimeError):
            adapter.fetch_xueqiu_posts(
                "2026-06-29",
                user_ids=["1"],
                raise_on_error=True,
            )


if __name__ == "__main__":
    unittest.main()
