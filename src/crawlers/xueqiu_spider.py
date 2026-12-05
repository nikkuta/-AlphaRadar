"""
雪球大V动态爬虫核心模块 (API 模式)
==================================
用 DrissionPage 真浏览器访问雪球 v4 API，获取结构化 JSON 数据。
支持 page 参数翻页，可抓取 50+ 条动态。

用法:
    from src.crawlers.xueqiu_spider import XueqiuCrawler
    with XueqiuCrawler(cookie_str="...") as crawler:
        posts = crawler.fetch_user_posts("2292705444", limit=50)
        all_posts = crawler.fetch_multiple_users(["2292705444"])
"""

import sys
import os
import re
import json
import time
import hashlib
import random
from pathlib import Path
from datetime import date, datetime, timedelta, timezone

# 快速测试模式：缩短用户间/翻页间延迟，仅用于本地验证链路
XUEQIU_FAST_TEST: bool = os.getenv("XUEQIU_FAST_TEST", "0") == "1"

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
if _CONFIG_DIR not in sys.path:
    sys.path.insert(0, _CONFIG_DIR)
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

try:
    from DrissionPage import ChromiumPage, ChromiumOptions
except ImportError:
    ChromiumPage = None
    ChromiumOptions = None

try:
    from config.settings import (
        XUEQIU_COOKIE_STR,
        XUEQIU_USER_IDS,
        XUEQIU_FETCH_LIMIT,
        NEWS_CACHE_DIR,
    )
except Exception:
    XUEQIU_COOKIE_STR = os.getenv("XUEQIU_COOKIE_STR", "").strip()
    XUEQIU_USER_IDS = [uid.strip() for uid in os.getenv("XUEQIU_USER_IDS", "2292705444").split(",") if uid.strip()]
    XUEQIU_FETCH_LIMIT = int(os.getenv("XUEQIU_FETCH_LIMIT", "10"))
    NEWS_CACHE_DIR = Path(_PROJECT_ROOT) / "cache" / "news"


# ═══════════════════════════════════════════════════════════════════════════════
#  工具函数
# ═══════════════════════════════════════════════════════════════════════════════

def parse_cookie_str(s: str) -> list[dict]:
    """浏览器 Cookie 字符串 → DrissionPage list 格式。"""
    out = []
    for part in s.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        out.append({
            "name": k.strip(),
            "value": v.strip(),
            "domain": ".xueqiu.com",
            "path": "/",
        })
    return out


def strip_html(text: str) -> str:
    """去除 API 返回 text 中的 HTML 标签，保留纯文本。"""
    if not text:
        return ""
    import html as _html
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r'<a\s[^>]*>(.*?)</a>', r'\1', text, flags=re.DOTALL)
    text = re.sub(r'<img[^>]*>', '[图片]', text)
    text = re.sub(r'<[^>]+>', '', text)
    # 去标签后再反转义实体，避免把正文里的 "PE < 20 且 ROE > 15%" 误当 HTML 标签删掉
    text = _html.unescape(text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def ms_to_iso(ms: int) -> str:
    """毫秒时间戳 → ISO 日期字符串 YYYY-MM-DD。"""
    if not ms:
        return ""
    dt = datetime.fromtimestamp(ms / 1000, tz=timezone(timedelta(hours=8)))
    return dt.strftime("%Y-%m-%d")


def ms_to_datetime(ms: int) -> str:
    """毫秒时间戳 → ISO datetime 字符串。"""
    if not ms:
        return ""
    dt = datetime.fromtimestamp(ms / 1000, tz=timezone(timedelta(hours=8)))
    return dt.isoformat()


def _extract_count(status: dict, *keys) -> int:
    """按优先级从多个候选字段提取整数计数。"""
    for key in keys:
        val = status.get(key)
        if val is not None:
            try:
                return int(val)
            except (ValueError, TypeError):
                pass
    return 0


# ═══════════════════════════════════════════════════════════════════════════════
#  API 返回的 status → 统一格式
# ═══════════════════════════════════════════════════════════════════════════════

def normalize_status(status: dict, user_id: str, user_name: str) -> dict:
    """将 API 返回的单条 status 转为统一格式。"""
    status_id = str(status.get("id", ""))
    created_at_ms = status.get("created_at", 0)
    raw_text = status.get("text", "")
    retweet_status_id = status.get("retweet_status_id", 0)

    content = strip_html(raw_text)
    quoted_content = ""

    if retweet_status_id and retweet_status_id != 0:
        if content.startswith("回复"):
            post_type = "reply"
        elif content:
            post_type = "comment"
        else:
            post_type = "repost"
    else:
        post_type = "original"

    content_for_hash = f"{user_id}:{content or status_id}"
    content_hash = hashlib.md5(content_for_hash.encode("utf-8")).hexdigest()

    time_before = status.get("timeBefore", "")

    # 互动数据：雪球 API 不同 post_type 字段名不一致，按优先级兜底
    like_count = _extract_count(
        status, "like_count", "fav_count", "favorites", "praise_count", "likeCount"
    )
    comment_count = _extract_count(
        status, "reply_count", "comments_count", "comment_count", "replyCount", "commentCount"
    )
    repost_count = _extract_count(
        status, "retweet_count", "retweets_count", "repost_count", "retweetCount", "repostCount"
    )

    return {
        "user_id": user_id,
        "user_name": user_name,
        "post_id": status_id,
        "post_type": post_type,
        "relative_time": time_before,
        "datetime": ms_to_iso(created_at_ms),
        "datetime_exact": ms_to_datetime(created_at_ms),
        "content": content,
        "quoted_content": quoted_content,
        "like_count": like_count,
        "comment_count": comment_count,
        "repost_count": repost_count,
        "content_hash": content_hash,
        "source": status.get("source", ""),
        "truncated": status.get("truncated", False),
        "retweet_status_id": str(retweet_status_id) if retweet_status_id else "",
        "post_url": f"https://xueqiu.com/{user_id}/{status_id}",
        "fetched_at": datetime.now().isoformat(),
    }


# ═══════════════════════════════════════════════════════════════════════════════
#  XueqiuCrawler 核心类
# ═══════════════════════════════════════════════════════════════════════════════

class XueqiuCrawler:
    """雪球大V动态爬虫（API 模式）。"""

    API_BASE = "https://xueqiu.com/v4/statuses/user_timeline.json"

    def __init__(
        self,
        headless: bool = True,
        cookie_str: str | None = None,
        debug: bool = False,
    ):
        if ChromiumPage is None:
            raise ImportError("DrissionPage 未安装，请执行: pip install DrissionPage>=4.0.0")

        self._headless = headless
        self._cookie_str = cookie_str or XUEQIU_COOKIE_STR
        self._debug = debug
        self._page: ChromiumPage | None = None
        self._logged_in = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *args):
        self.close()

    def _log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        print(f"[{ts}] {msg}")

    def start(self):
        """启动 Chrome 并注入 Cookie 建立登录态。"""
        if self._page is not None:
            return

        self._log("启动 Chrome ...")
        co = ChromiumOptions()

        # 关键：自动选择空闲调试端口，避免 9222 被占用时握手 404
        co.auto_port(True)

        if self._headless:
            co.headless(True)
            co.set_argument("--headless=new")

        # 反检测 + 稳定参数（Windows / Linux 无头兼容）
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
        co.set_argument("--disable-blink-features", "AutomationControlled")
        co.set_argument("--no-sandbox")
        co.set_argument("--disable-dev-shm-usage")
        co.set_argument("--disable-gpu")
        co.set_argument("--disable-web-security", "false")
        co.set_argument("--window-size", "1280,720")

        # 启动失败时重试 3 次（端口释放/浏览器启动竞争）
        last_err = None
        for attempt in range(1, 4):
            try:
                self._page = ChromiumPage(co)
                break
            except Exception as e:
                last_err = e
                self._log(f"  Chrome 启动失败（尝试 {attempt}/3）: {e}")
                if attempt < 3:
                    time.sleep(1.5)
        else:
            raise RuntimeError(f"Chrome 启动失败，已重试 3 次: {last_err}")

        self._log("Chrome 已启动")

        self._page.get("https://xueqiu.com/")
        time.sleep(1)

        if self._cookie_str:
            cookies = parse_cookie_str(self._cookie_str)
            for c in cookies:
                try:
                    self._page.set.cookies(c)
                except Exception:
                    pass
            self._log(f"已注入 {len(cookies)} 个 cookie")
        else:
            self._log("[WARN] 未配置 Cookie，将以未登录态访问（page≥2 需要登录）")

        # 刷新一次让 cookie 生效，然后检查登录态
        self._page.get("https://xueqiu.com/")
        time.sleep(1)
        self._check_login()

    def _check_login(self):
        """检查当前是否已登录。"""
        if self._page is None:
            return
        try:
            for c in self._page.cookies():
                if c.get("name") == "xq_is_login" and str(c.get("value")) == "1":
                    self._logged_in = True
                    self._log("登录状态: 已登录 [OK]")
                    return
        except Exception:
            pass
        self._logged_in = False
        self._log("登录状态: 未登录 [WARN]（page≥2 需要 Cookie，page=1 可匿名访问）")

    def close(self):
        """关闭浏览器。"""
        if self._page is not None:
            try:
                self._page.quit()
            except Exception:
                pass
            self._page = None
            self._log("Chrome 已关闭")

    def _fetch_api_page(
        self, user_id: str, page_num: int, retries: int = 3
    ) -> tuple[list[dict], str | None]:
        """请求 API 的单页数据，支持 WAF/限流重试。"""
        if self._page is None:
            return [], "浏览器未启动"

        url = f"{self.API_BASE}?user_id={user_id}&page={page_num}"

        last_err = None
        for attempt in range(1, retries + 1):
            self._log(f"  请求 API page={page_num} (尝试 {attempt}/{retries})")

            try:
                self._page.get(url)
                time.sleep(2)
            except Exception as e:
                last_err = f"请求失败: {e}"
                time.sleep(1)
                continue

            html = self._page.html or ""
            m = re.search(r'<pre>(.*?)</pre>', html, re.DOTALL)
            if not m:
                if "aliyun_waf" in html or "_waf_" in html:
                    last_err = "被 WAF 拦截"
                    # WAF 时指数退避
                    delay = 2 ** (attempt - 1) + random.random()
                    self._log(f"  命中 WAF，{delay:.1f}s 后重试")
                    time.sleep(delay)
                    continue
                return [], "未找到 JSON 数据"

            try:
                data = json.loads(m.group(1))
            except json.JSONDecodeError as e:
                return [], f"JSON 解析失败: {e}"

            if "error_description" in data:
                err_msg = data["error_description"]
                # 限流/服务端忙时重试
                if any(k in err_msg.lower() for k in ("rate", "too many", "busy", "limit")):
                    last_err = err_msg
                    delay = 2 ** (attempt - 1) + random.random()
                    self._log(f"  API 错误，{delay:.1f}s 后重试: {err_msg}")
                    time.sleep(delay)
                    continue
                return [], err_msg

            statuses = data.get("statuses", data.get("list", []))
            return statuses, None

        return [], last_err or "请求重试耗尽"

    def fetch_user_posts(
        self,
        user_id: str,
        limit: int = 10,
        fetch_date: str | None = None,
    ) -> list[dict]:
        """拉取单个大V的最近 N 条动态。"""
        if self._page is None:
            self.start()

        all_statuses = []
        user_name = ""
        page_num = 1
        max_page = (limit // 20) + 2

        while len(all_statuses) < limit and page_num <= max_page:
            statuses, err = self._fetch_api_page(user_id, page_num)

            if err:
                self._log(f"  page={page_num} 错误: {err}")
                if page_num == 1 and not self._logged_in:
                    self._log("  提示: page=1 可匿名访问，page≥2 需要 Cookie")
                break

            if not statuses:
                self._log(f"  page={page_num} 返回空列表，停止翻页")
                break

            if not user_name and statuses:
                user_info = statuses[0].get("user", {})
                user_name = user_info.get("screen_name", "")

            all_statuses.extend(statuses)
            self._log(f"  page={page_num}: +{len(statuses)} 条 (累计 {len(all_statuses)})")

            if len(all_statuses) < limit:
                delay = 0.3 if XUEQIU_FAST_TEST else random.uniform(1.5, 3.0)
                time.sleep(delay)

            page_num += 1

        all_statuses = all_statuses[:limit]
        posts = [normalize_status(s, user_id, user_name) for s in all_statuses]

        self._log(f"用户 {user_name or user_id}: 共 {len(posts)} 条动态")
        return posts

    def fetch_multiple_users(
        self,
        user_ids: list[str] | None = None,
        limit: int | None = None,
        user_config: dict[str, int] | None = None,
        fetch_date: str | None = None,
    ) -> list[dict]:
        """批量拉取多个大V的动态。"""
        ids = user_ids or XUEQIU_USER_IDS
        default_limit = limit or XUEQIU_FETCH_LIMIT
        today = fetch_date or date.today().isoformat()

        all_posts = []
        for i, uid in enumerate(ids):
            user_limit = (user_config or {}).get(uid, default_limit)
            self._log(f"[{i + 1}/{len(ids)}] 抓取用户 {uid} (limit={user_limit})")

            try:
                posts = self.fetch_user_posts(uid, limit=user_limit, fetch_date=today)
                all_posts.extend(posts)
            except Exception as e:
                self._log(f"  [ERROR] 用户 {uid} 抓取失败: {e}")
                continue

            if i < len(ids) - 1:
                delay = 0.5 if XUEQIU_FAST_TEST else random.uniform(3, 8)
                self._log(f"  等待 {delay:.1f}s ...")
                time.sleep(delay)

        all_posts.sort(key=lambda p: p.get("datetime_exact", ""), reverse=True)
        self._log(f"全部完成: {len(all_posts)} 条动态")
        return all_posts


def save_posts_json(posts: list[dict], date_str: str, save_dir: Path | None = None):
    """保存抓取结果到本地 JSON 文件。"""
    d = save_dir or Path(NEWS_CACHE_DIR)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"xueqiu_posts_{date_str.replace('-', '')}.json"
    path.write_text(json.dumps(posts, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存: {path} ({len(posts)} 条)")
    return str(path)


def print_posts(posts: list[dict]):
    """格式化打印动态列表。"""
    type_labels = {"original": "原发", "reply": "回复", "comment": "评论", "repost": "转发"}
    for i, p in enumerate(posts):
        label = type_labels.get(p["post_type"], p["post_type"])
        print(f"\n{'═' * 60}")
        print(f"[{i + 1}/{len(posts)}] [{label}] {p['relative_time']} | "
              f"赞{p['like_count']} 讨论{p['comment_count']} 转发{p['repost_count']}")
        print(f"【正文】{p['content']}")
        if p.get("quoted_content"):
            print(f"【引用】{p['quoted_content']}")
