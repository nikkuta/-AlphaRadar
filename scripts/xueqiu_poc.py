"""
雪球大V动态爬虫 (API 模式)
==========================
用 DrissionPage 真浏览器访问雪球 v4 API，获取结构化 JSON 数据。
支持 page 参数翻页，可抓取 50+ 条动态。

用法:
    # CLI: 抓取默认用户
    python scripts/xueqiu_poc.py

    # CLI: 指定用户和条数
    python scripts/xueqiu_poc.py --user-ids 2292705444,1234567890 --limit 50

    # CLI: 带 Cookie
    python scripts/xueqiu_poc.py --cookie "cookiesu=xxx;..." --limit 50

    # 调试模式（有头浏览器）
    python scripts/xueqiu_poc.py --debug --limit 10

    # 作为模块 import
    from xueqiu_poc import XueqiuCrawler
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
import argparse
from pathlib import Path
from datetime import date, datetime, timedelta, timezone

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
if _CONFIG_DIR not in sys.path:
    sys.path.insert(0, _CONFIG_DIR)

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
    """去除 API 返回 text 中的 HTML 标签，保留纯文本。
    
    雪球 API 的 text 字段中的 HTML 标签是转义过的（&lt;br/&gt; 而不是 <br/>），
    所以需要先解码 HTML 实体，再清理标签。
    """
    if not text:
        return ""
    # 先解码 HTML 实体（雪球 API 返回 &lt;br/&gt; 而不是 <br/>）
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"')
    # <br/> → 换行
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    # <a href="...">内容</a> → 内容（先处理 a 标签，保留链接文字）
    text = re.sub(r'<a\s[^>]*>(.*?)</a>', r'\1', text, flags=re.DOTALL)
    # <img ... /> → [图片]
    text = re.sub(r'<img[^>]*>', '[图片]', text)
    # 其他 HTML 标签全部去除
    text = re.sub(r'<[^>]+>', '', text)
    # 清理多余空白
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


# ═══════════════════════════════════════════════════════════════════════════════
#  API 返回的 status → 统一格式
# ═══════════════════════════════════════════════════════════════════════════════

def normalize_status(status: dict, user_id: str, user_name: str) -> dict:
    """将 API 返回的单条 status 转为统一格式。"""
    status_id = str(status.get("id", ""))
    created_at_ms = status.get("created_at", 0)
    raw_text = status.get("text", "")
    retweet_status_id = status.get("retweet_status_id", 0)

    # 解析正文和引用
    content = strip_html(raw_text)
    quoted_content = ""

    # 判断动态类型
    if retweet_status_id and retweet_status_id != 0:
        # 有引用/转发
        # API 的 text 字段已经是大V自己说的话（不含引用原文）
        # 引用原文需要单独请求 retweet_status_id（V1 暂不请求）
        if content.startswith("回复"):
            post_type = "reply"
        elif content:
            post_type = "comment"
        else:
            post_type = "repost"
    else:
        post_type = "original"

    # content_hash（与飞书统一去重键）
    content_for_hash = content or str(status_id)
    content_hash = hashlib.md5(content_for_hash.encode("utf-8")).hexdigest()

    # timeBefore 字段：API 有时会返回如 "今天 13:47"
    time_before = status.get("timeBefore", "")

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
        "like_count": status.get("like_count", 0),
        "comment_count": status.get("reply_count", 0),
        "repost_count": status.get("retweet_count", 0),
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
    """雪球大V动态爬虫（API 模式）。

    用 DrissionPage 真浏览器建立登录态，然后通过 page.get() 导航到
    v4 API URL 获取结构化 JSON 数据。支持 page 参数翻页。

    用法:
        with XueqiuCrawler(cookie_str="...") as crawler:
            posts = crawler.fetch_user_posts("2292705444", limit=50)
            all_posts = crawler.fetch_multiple_users(["2292705444"])
    """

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

    # ── 浏览器生命周期 ──────────────────────────────────────────────────────

    def start(self):
        """启动 Chrome 并注入 Cookie 建立登录态。"""
        if self._page is not None:
            return

        self._log("启动 Chrome ...")
        co = ChromiumOptions()
        if self._headless:
            co.headless(True)
            co.set_argument("--headless=new")
        co.set_user_agent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
        co.set_argument("--disable-blink-features", "AutomationControlled")
        co.set_argument("--no-sandbox")

        self._page = ChromiumPage(co)
        self._log("Chrome 已启动")

        # 先访问雪球主页建立基础 session
        self._log("访问雪球建立 session ...")
        self._page.get("https://xueqiu.com/")
        time.sleep(2)

        # 注入登录态 Cookie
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

        # 访问一个用户主页让 Cookie 生效
        test_url = f"https://xueqiu.com/u/{XUEQIU_USER_IDS[0] if XUEQIU_USER_IDS else '2292705444'}"
        self._page.get(test_url)
        time.sleep(4)

        # 检查登录状态
        self._check_login()

    def _check_login(self):
        """检查当前是否已登录。"""
        if self._page is None:
            return
        try:
            for c in self._page.cookies():
                if c.get("name") == "xq_is_login" and str(c.get("value")) == "1":
                    self._logged_in = True
                    self._log("登录状态: 已登录 ✅")
                    return
        except Exception:
            pass
        self._logged_in = False
        self._log("登录状态: 未登录 ⚠️（page≥2 需要 Cookie，page=1 可匿名访问）")

    def close(self):
        """关闭浏览器。"""
        if self._page is not None:
            try:
                self._page.quit()
            except Exception:
                pass
            self._page = None
            self._log("Chrome 已关闭")

    # ── API 请求 ────────────────────────────────────────────────────────────

    def _fetch_api_page(self, user_id: str, page_num: int) -> tuple[list[dict], str | None]:
        """请求 API 的单页数据。

        Returns:
            (statuses列表, 错误信息)
        """
        if self._page is None:
            return [], "浏览器未启动"

        url = f"{self.API_BASE}?user_id={user_id}&page={page_num}"
        self._log(f"  请求 API page={page_num}")

        try:
            self._page.get(url)
            time.sleep(2)
        except Exception as e:
            return [], f"请求失败: {e}"

        html = self._page.html or ""
        m = re.search(r'<pre>(.*?)</pre>', html, re.DOTALL)
        if not m:
            # 可能被 WAF 拦截
            if "aliyun_waf" in html or "_waf_" in html:
                return [], "被 WAF 拦截"
            return [], f"未找到 JSON 数据"

        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError as e:
            return [], f"JSON 解析失败: {e}"

        # 检查错误
        if "error_description" in data:
            return [], data["error_description"]

        # 提取 statuses
        statuses = data.get("statuses", data.get("list", []))
        return statuses, None

    def _get_user_name(self, user_id: str) -> str:
        """从 API 返回的 user 信息中提取用户名。"""
        # 在 fetch_user_posts 里从第一条 status 的 user 字段获取
        return ""

    # ── 核心抓取方法 ────────────────────────────────────────────────────────

    def fetch_user_posts(
        self,
        user_id: str,
        limit: int = 10,
        fetch_date: str | None = None,
    ) -> list[dict]:
        """拉取单个大V的最近 N 条动态。

        Args:
            user_id: 雪球用户 ID
            limit: 最多抓取条数（每页约 20 条，自动翻页）
            fetch_date: 抓取日期 YYYY-MM-DD（暂未使用，预留过滤）

        Returns:
            结构化动态列表
        """
        if self._page is None:
            self.start()

        all_statuses = []
        user_name = ""
        page_num = 1
        max_page = (limit // 20) + 2  # 翻页上限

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

            # 从第一条 status 提取用户名（只需一次）
            if not user_name and statuses:
                user_info = statuses[0].get("user", {})
                user_name = user_info.get("screen_name", "")

            all_statuses.extend(statuses)
            self._log(f"  page={page_num}: +{len(statuses)} 条 (累计 {len(all_statuses)})")

            # 下一页前随机间隔
            if len(all_statuses) < limit:
                delay = random.uniform(1.5, 3.0)
                time.sleep(delay)

            page_num += 1

        # 截断到 limit
        all_statuses = all_statuses[:limit]

        # 转为统一格式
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
        """批量拉取多个大V的动态。

        Args:
            user_ids: 大V ID 列表，缺省从 settings 读
            limit: 全局默认条数
            user_config: 每用户差异化条数 {"user_id": limit}
            fetch_date: 抓取日期 YYYY-MM-DD

        Returns:
            所有用户的动态列表（按 datetime 降序）
        """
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

            # 用户间随机间隔
            if i < len(ids) - 1:
                delay = random.uniform(3, 8)
                self._log(f"  等待 {delay:.1f}s ...")
                time.sleep(delay)

        # 按 datetime 降序排列
        all_posts.sort(key=lambda p: p.get("datetime_exact", ""), reverse=True)
        self._log(f"全部完成: {len(all_posts)} 条动态")
        return all_posts


# ═══════════════════════════════════════════════════════════════════════════════
#  JSON 缓存
# ═══════════════════════════════════════════════════════════════════════════════

def save_posts_json(posts: list[dict], date_str: str, save_dir: Path | None = None):
    """保存抓取结果到本地 JSON 文件。"""
    d = save_dir or Path(NEWS_CACHE_DIR)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"xueqiu_posts_{date_str.replace('-', '')}.json"
    path.write_text(json.dumps(posts, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存: {path} ({len(posts)} 条)")
    return str(path)


# ═══════════════════════════════════════════════════════════════════════════════
#  终端打印
# ═══════════════════════════════════════════════════════════════════════════════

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


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="雪球大V动态爬虫 (API 模式)")
    parser.add_argument("--user-ids", type=str, default=None,
                        help="用户ID列表，逗号分隔 (默认从 .env 读取)")
    parser.add_argument("--limit", type=int, default=None,
                        help="每用户抓取条数 (默认 10)")
    parser.add_argument("--cookie", type=str, default=None,
                        help="Cookie 字符串 (覆盖 .env 中 XUEQIU_COOKIE_STR)")
    parser.add_argument("--debug", action="store_true",
                        help="调试模式（有头浏览器）")
    parser.add_argument("--save-json", type=str, default=None, nargs="?", const="auto",
                        help="保存 JSON 到指定路径 (不传则自动生成)")
    args = parser.parse_args()

    # 解析参数
    user_ids = [uid.strip() for uid in args.user_ids.split(",") if uid.strip()] if args.user_ids else None
    limit = args.limit or XUEQIU_FETCH_LIMIT
    cookie_str = args.cookie or XUEQIU_COOKIE_STR

    if not cookie_str:
        print("[WARN] 未配置 Cookie (XUEQIU_COOKIE_STR 或 --cookie)")
        print("       page=1 可匿名访问，page≥2 需要登录态")
        print()

    # 抓取
    with XueqiuCrawler(headless=not args.debug, cookie_str=cookie_str, debug=args.debug) as crawler:
        if user_ids and len(user_ids) == 1:
            posts = crawler.fetch_user_posts(user_ids[0], limit=limit)
        else:
            posts = crawler.fetch_multiple_users(user_ids=user_ids, limit=limit)

    # 打印
    if posts:
        print_posts(posts)
    else:
        print("\n未抓到任何动态")

    # 保存
    if args.save_json is not None:
        today = date.today().isoformat()
        if args.save_json == "auto":
            save_posts_json(posts, today)
        else:
            save_posts_json(posts, today, Path(args.save_json).parent)


if __name__ == "__main__":
    main()
