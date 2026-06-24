"""
雪球大V动态爬虫 (方案 A: DrissionPage 真浏览器)
================================================
从 PoC 升级为可被 import 的爬虫模块 + CLI 入口。
支持多用户批量抓取、差异化条数、相对时间解析、优雅降级。

用法:
    # CLI: 抓取默认用户（.env 中 XUEQIU_USER_IDS）
    python scripts/xueqiu_poc.py

    # CLI: 指定用户和条数
    python scripts/xueqiu_poc.py --user-ids 2292705444,1234567890 --limit 10

    # CLI: 调试模式（有头浏览器 + 保存 HTML）
    python scripts/xueqiu_poc.py --debug

    # 作为模块 import
    from xueqiu_poc import XueqiuCrawler
    with XueqiuCrawler() as crawler:
        posts = crawler.fetch_user_posts("2292705444", limit=10)
        all_posts = crawler.fetch_multiple_users(["2292705444", "1234567890"])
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
from datetime import date, datetime, timedelta

# ── 路径设置（确保能 import config.settings）─────────────────────────────────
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
    # settings 加载失败时用默认值（不阻断 CLI 调试）
    XUEQIU_COOKIE_STR = os.getenv("XUEQIU_COOKIE_STR", "").strip()
    XUEQIU_USER_IDS = [uid.strip() for uid in os.getenv("XUEQIU_USER_IDS", "2292705444").split(",") if uid.strip()]
    XUEQIU_FETCH_LIMIT = int(os.getenv("XUEQIU_FETCH_LIMIT", "10"))
    NEWS_CACHE_DIR = Path(_PROJECT_ROOT) / "cache" / "news"


# ═══════════════════════════════════════════════════════════════════════════════
#  相对时间解析
# ═══════════════════════════════════════════════════════════════════════════════

def parse_relative_time(text: str, fetch_date: str | None = None) -> str:
    """将雪球页面的相对时间字符串解析为 YYYY-MM-DD 绝对日期。

    Args:
        text: 雪球显示的时间，如 "9分钟前"、"昨天 14:30"、"3天前"、"06-23"
        fetch_date: 抓取当天的日期字符串 YYYY-MM-DD，默认今天

    Returns:
        YYYY-MM-DD 格式的绝对日期
    """
    if not text or text == "(未提取)":
        return fetch_date or date.today().isoformat()

    today = date.fromisoformat(fetch_date) if fetch_date else date.today()
    text = text.strip()

    # "刚刚" / "X分钟前" / "X小时前" → 今天
    if text == "刚刚" or re.match(r"\d+\s*分钟前", text) or re.match(r"\d+\s*小时前", text):
        return today.isoformat()

    # "昨天 HH:MM" → 昨天
    if "昨天" in text:
        return (today - timedelta(days=1)).isoformat()

    # "前天" → 前天
    if "前天" in text:
        return (today - timedelta(days=2)).isoformat()

    # "X天前" → X 天前
    m = re.search(r"(\d+)\s*天前", text)
    if m:
        return (today - timedelta(days=int(m.group(1)))).isoformat()

    # "X周前" → X 周前
    m = re.search(r"(\d+)\s*周前", text)
    if m:
        return (today - timedelta(weeks=int(m.group(1)))).isoformat()

    # "MM-DD HH:MM" → 今年该日期
    m = re.search(r"(\d{1,2})-(\d{1,2})", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        try:
            return date(today.year, month, day).isoformat()
        except ValueError:
            pass

    # "YYYY-MM-DD" → 直接返回
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)

    # 兜底：归为今天
    return today.isoformat()


# ═══════════════════════════════════════════════════════════════════════════════
#  Cookie 解析
# ═══════════════════════════════════════════════════════════════════════════════

def parse_cookie_str(s: str) -> list[dict]:
    """把浏览器 Cookie 字符串转为 DrissionPage 接受的 list 格式。"""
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


# ═══════════════════════════════════════════════════════════════════════════════
#  单条动态解析
# ═══════════════════════════════════════════════════════════════════════════════

# 格式 1: 原发动态的互动行 "9分钟前 · 转发 1 · 讨论 32 · 赞 84"
_STATS_RE = re.compile(
    r"(?:(\d+\s*分钟前|\d+\s*小时前|刚刚))?\s*[·•]?\s*转发\s*(\d+)\s*[·•]\s*讨论\s*(\d+)\s*[·•]\s*赞\s*(\d+)"
)

# 格式 2: 评论/回复的互动行 "转发191204"（紧凑格式）
# 雪球 PC 端用 Unicode 控制符分隔：=转发 =评论 =赞 =收藏
_COMPACT_STATS_RE = re.compile(r"转发\s*(\d+)?\s*\s*(\d+)?\s*\s*(\d+)?\s*")

# 格式 3: 引用动态的互动行 "56分钟前 · 讨论 17 · 赞 65"（引用块底部）
_QUOTED_STATS_RE = re.compile(
    r"(\d+\s*分钟前|\d+\s*小时前|刚刚)?\s*[·•]\s*讨论\s*(\d+)\s*[·•]\s*赞\s*(\d+)"
)

# 用户名+时间行: "metalslime16分钟前· 来自Android"
_USER_TIME_RE = re.compile(r"^(\S+?)(\d+\s*分钟前|\d+\s*小时前|刚刚|\d+\s*天前|\d+\s*周前|昨天|前天)")

# 引用分隔符: "查看对话" 或 "@用户名：" 开头的引用块
_QUOTE_SEP_RE = re.compile(r"^查看对话$|^@[\S]+：?$")

# 噪音关键词
_NOISE_LINES = {"收起", "展开", "投诉", "举报"}


def parse_timeline_item(item, user_id: str, fetch_date: str) -> dict | None:
    """解析单个 timeline__item DOM 元素，提取结构化数据。

    关键改进：
    1. 区分原创内容与引用内容（转发/评论中被引用的别人原文）
    2. 三种互动数据格式全覆盖（原发·格式、评论紧凑格式、引用块·格式）
    3. 用户名+时间混合行拆分

    Returns:
        dict 或 None（置顶/空内容时返回 None）
    """
    raw_text = item.text or ""
    if not raw_text.strip():
        return None

    lines = [ln.strip() for ln in raw_text.split("\n") if ln.strip()]

    relative_time = "(未提取)"
    stats = {"repost": 0, "comment": 0, "like": 0}
    own_lines = []      # 大V自己说的话
    quoted_lines = []   # 引用的别人的话
    in_quote = False     # 是否进入了引用区

    for ln in lines:
        # ── 互动数据提取（三种格式）──

        # 格式 1: "时间 · 转发 X · 讨论 X · 赞 X"
        m = _STATS_RE.search(ln)
        if m:
            relative_time = (m.group(1) or "").strip() or relative_time
            stats["repost"] = int(m.group(2) or 0)
            stats["comment"] = int(m.group(3) or 0)
            stats["like"] = int(m.group(4) or 0)
            continue

        # 格式 2: "转发191204" 紧凑格式（评论/回复类型）
        m = _COMPACT_STATS_RE.search(ln)
        if m:
            if m.group(1):
                stats["repost"] = int(m.group(1))
            if m.group(2):
                stats["comment"] = int(m.group(2))
            if m.group(3):
                stats["like"] = int(m.group(3))
            continue

        # 格式 3: "时间 · 讨论 X · 赞 X"（引用块底部的互动数据）
        # 注意：这是引用原文的互动数据，不是大V自己的
        m = _QUOTED_STATS_RE.search(ln)
        if m and in_quote:
            # 引用块里的互动数据，不覆盖大V自己的 stats
            continue

        # ── 用户名+时间混合行拆分 ──
        # "metalslime16分钟前· 来自Android" → 提取时间，去掉用户名
        m = _USER_TIME_RE.match(ln)
        if m:
            extracted_time = m.group(2).strip()
            if relative_time == "(未提取)" or len(extracted_time) > len(relative_time):
                relative_time = extracted_time
            # 提取纯正文部分（去掉用户名和时间戳前缀）
            rest = ln[m.end():]
            rest = re.sub(r"^·?\s*来自\s*\S+\s*", "", rest).strip()
            if rest and rest not in _NOISE_LINES:
                if in_quote:
                    quoted_lines.append(rest)
                else:
                    own_lines.append(rest)
            continue

        # ── 引用块边界检测 ──
        # "查看对话" 标记引用开始
        # "@用户名：" 标记引用的原文开始
        if _QUOTE_SEP_RE.match(ln):
            in_quote = True
            continue

        # 独立时间行: "9分钟前"
        if relative_time == "(未提取)" and re.match(r"^\d+\s*(分钟前|小时前|天前|周前)$", ln):
            relative_time = ln
            continue

        # 独立互动行: "赞 84"
        m2 = re.match(r"^(转发|讨论|赞|收藏)\s*(\d+)$", ln)
        if m2:
            key_map = {"转发": "repost", "讨论": "comment", "赞": "like"}
            if m2.group(1) in key_map:
                stats[key_map[m2.group(1)]] = int(m2.group(2))
            continue

        # 噪音过滤
        if ln in _NOISE_LINES or "举报" in ln or "收起" in ln or "展开" in ln:
            continue

        # 正文归入对应区
        if in_quote:
            quoted_lines.append(ln)
        else:
            own_lines.append(ln)

    own_text = "\n".join(own_lines).strip()
    quoted_text = "\n".join(quoted_lines).strip()

    # 跳过置顶
    is_pinned = "置顶" in raw_text
    if is_pinned:
        return None

    # 跳过空内容（纯图片/纯链接/系统消息）
    if len(own_text) < 5 and len(quoted_text) < 10:
        return None

    # 解析绝对日期
    abs_date = parse_relative_time(relative_time, fetch_date)

    # content_hash 基于 own_text（大V自己说的话），与 feishu 统一去重键
    content_for_hash = own_text if own_text else quoted_text
    content_hash = hashlib.md5(content_for_hash.encode("utf-8")).hexdigest()

    # 尝试提取 post_id（从 item 的 data-id 属性或子链接）
    post_id = ""
    try:
        data_id = item.attr("data-id")
        if data_id:
            post_id = data_id
    except Exception:
        pass
    if not post_id:
        post_id = f"{user_id}_{content_hash[:12]}"

    # 判断动态类型
    post_type = "original"
    if quoted_text:
        if own_text and re.search(r"^回复@", own_text):
            post_type = "reply"       # 回复别人
        elif own_text:
            post_type = "comment"     # 评论+引用
        else:
            post_type = "repost"      # 纯转发

    return {
        "user_id": user_id,
        "user_name": "",  # 由 fetch_user_posts 填充
        "post_id": post_id,
        "relative_time": relative_time,
        "datetime": abs_date,
        "content": own_text,          # 大V自己说的话
        "quoted_content": quoted_text, # 引用的别人的话
        "post_type": post_type,        # original/reply/comment/repost
        "content_hash": content_hash,
        "like_count": stats["like"],
        "comment_count": stats["comment"],
        "repost_count": stats["repost"],
        "post_url": f"https://xueqiu.com/u/{user_id}",
        "fetched_at": datetime.now().isoformat(),

    }


# ═══════════════════════════════════════════════════════════════════════════════
#  XueqiuCrawler 核心类
# ═══════════════════════════════════════════════════════════════════════════════

class XueqiuCrawler:
    """雪球大V主页动态爬虫。

    复用方案A: DrissionPage + 注入Cookie + PC站SPA渲染。
    支持多用户批量抓取，复用同一个浏览器实例。

    用法:
        with XueqiuCrawler() as crawler:
            posts = crawler.fetch_user_posts("2292705444", limit=10)
            all_posts = crawler.fetch_multiple_users(["2292705444", "1234567890"])
    """

    def __init__(
        self,
        headless: bool = True,
        cookie_str: str | None = None,
        debug: bool = False,
    ):
        """
        Args:
            headless: 是否无头模式（生产 True，调试 False）
            cookie_str: 雪球 Cookie 字符串，缺省从 settings 读
            debug: 调试模式（保存 HTML、打印详细日志）
        """
        if ChromiumPage is None:
            raise ImportError(
                "DrissionPage 未安装，请执行: pip install DrissionPage>=4.0.0"
            )

        self._headless = headless
        self._cookie_str = cookie_str or XUEQIU_COOKIE_STR
        self._debug = debug
        self._page: ChromiumPage | None = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *args):
        self.close()

    # ── 浏览器生命周期 ──────────────────────────────────────────────────────

    def start(self):
        """启动 Chrome 浏览器并注入 Cookie。"""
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
        self._log("访问雪球主页建立 session ...")
        self._page.get("https://xueqiu.com/")
        time.sleep(2)

        # 注入登录态 Cookie
        if self._cookie_str:
            cookies = parse_cookie_str(self._cookie_str)
            for c in cookies:
                try:
                    self._page.set.cookies(c)
                except Exception:
                    pass  # 某些 cookie 注入失败不影响主流程
            self._log(f"已注入 {len(cookies)} 个 cookie")
        else:
            self._log("[WARN] 未配置 Cookie，将以未登录态访问（可能无法看到完整动态）")

    def close(self):
        """关闭浏览器。"""
        if self._page is not None:
            try:
                self._page.quit()
            except Exception:
                pass
            self._page = None
            self._log("Chrome 已关闭")

    # ── 核心抓取方法 ────────────────────────────────────────────────────────

    def fetch_user_posts(
        self,
        user_id: str,
        limit: int = 10,
        fetch_date: str | None = None,
    ) -> list[dict]:
        """拉取单个大V的最近 N 条非置顶动态。

        Args:
            user_id: 雪球用户 ID
            limit: 最多抓取条数
            fetch_date: 抓取日期 YYYY-MM-DD，默认今天

        Returns:
            结构化动态列表，每条含 user_id/datetime/content/like_count 等
        """
        if self._page is None:
            self.start()

        today = fetch_date or date.today().isoformat()
        url = f"https://xueqiu.com/u/{user_id}"

        self._log(f"访问用户主页: {url}")
        try:
            self._page.get(url)
        except Exception as e:
            self._log(f"[ERROR] 访问失败: {e}")
            return []

        # 检查是否被重定向到登录页
        if "/login" in self._page.url or "登录" in (self._page.title or ""):
            self._log("[WARN] Cookie 已失效，页面跳转到登录页")
            return []

        # 等待 SPA 渲染 + 滚动触发懒加载
        # 滚动次数根据 limit 动态调整：10 条 → 3 次，50 条 → 8 次
        scroll_count = max(3, min(8, (limit // 8) + 2))
        time.sleep(3)
        try:
            for i in range(scroll_count):
                self._page.run_js(
                    f"window.scrollTo(0, document.body.scrollHeight * ({i + 1} / {scroll_count + 1}));"
                )
                time.sleep(2)
            self._page.run_js("window.scrollTo(0, 0);")
            time.sleep(1)
        except Exception as e:
            self._log(f"[WARN] 滚动触发渲染失败: {e}")

        # 调试：保存 HTML
        if self._debug:
            debug_path = Path(__file__).parent / f"xueqiu_debug_{user_id}.html"
            try:
                debug_path.write_text(self._page.html, encoding="utf-8")
                self._log(f"调试 HTML 已保存: {debug_path}")
            except Exception:
                pass

        # 检查 WAF 拦截
        html = self._page.html or ""
        if "aliyun_waf" in html or "_waf_" in html:
            self._log("[WARN] 被 WAF 拦截")
            return []

        # 提取用户昵称（从页面 title 或 header）
        user_name = ""
        try:
            title = self._page.title or ""
            # 雪球个人主页 title 格式: "metalslime - 雪球" 或 "用户名 - 雪球"
            m = re.match(r"^(.+?)\s*[-–—]\s*雪球", title)
            if m:
                user_name = m.group(1).strip()
        except Exception:
            pass

        # 解析 timeline__item
        items = self._page.eles("css:[class='timeline__item']")
        self._log(f"找到 {len(items)} 个 timeline__item")

        if not items:
            self._log("[WARN] 未找到动态元素")
            return []

        parsed = []
        for item in items:
            post = parse_timeline_item(item, user_id, today)
            if post is None:
                continue
            post["user_name"] = user_name
            parsed.append(post)
            if len(parsed) >= limit:
                break

        self._log(f"解析完成: {len(parsed)} 条有效动态")
        return parsed

    def fetch_multiple_users(
        self,
        user_ids: list[str] | None = None,
        limit: int | None = None,
        user_config: dict[str, int] | None = None,
        fetch_date: str | None = None,
    ) -> list[dict]:
        """批量拉取多个大V的动态，复用同一个浏览器实例。

        Args:
            user_ids: 大V ID 列表，缺省从 settings 读
            limit: 全局默认条数，缺省从 settings 读
            user_config: 每用户差异化条数 {"user_id": limit}，覆盖全局 limit
            fetch_date: 抓取日期 YYYY-MM-DD

        Returns:
            所有用户的动态列表（已按 datetime 降序排列）
        """
        ids = user_ids or XUEQIU_USER_IDS
        default_limit = limit or XUEQIU_FETCH_LIMIT
        config = user_config or {}
        today = fetch_date or date.today().isoformat()

        all_posts = []
        for i, uid in enumerate(ids):
            per_limit = config.get(uid, default_limit)
            self._log(f"\n{'='*50}")
            self._log(f"[{i+1}/{len(ids)}] 用户 {uid} (limit={per_limit})")
            self._log(f"{'='*50}")

            try:
                posts = self.fetch_user_posts(uid, limit=per_limit, fetch_date=today)
                all_posts.extend(posts)
            except Exception as e:
                self._log(f"[ERROR] 用户 {uid} 抓取失败: {e}")
                # 单用户失败不影响其他用户

            # 用户间随机间隔 3~8 秒（反爬策略）
            if i < len(ids) - 1:
                delay = random.uniform(3, 8)
                self._log(f"等待 {delay:.1f}s ...")
                time.sleep(delay)

        # 按 datetime 降序排列
        all_posts.sort(key=lambda p: p.get("datetime", ""), reverse=True)
        return all_posts

    # ── 工具方法 ────────────────────────────────────────────────────────────

    def _log(self, msg: str):
        """带时间戳的日志输出。"""
        ts = datetime.now().strftime("%H:%M:%S")
        print(f"[{ts}] {msg}")


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI 入口
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="雪球大V动态爬虫",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python scripts/xueqiu_poc.py                              # 默认用户
  python scripts/xueqiu_poc.py --user-ids 2292705444        # 指定用户
  python scripts/xueqiu_poc.py --limit 15                   # 每用户15条
  python scripts/xueqiu_poc.py --debug                      # 调试模式
  python scripts/xueqiu_poc.py --cookie "cookiesu=xxx;..."  # 临时Cookie
        """,
    )
    parser.add_argument(
        "--user-ids",
        type=str,
        default=None,
        help="雪球用户ID列表，逗号分隔 (默认读 .env 中 XUEQIU_USER_IDS)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="每用户抓取条数 (默认读 .env 中 XUEQIU_FETCH_LIMIT=10)",
    )
    parser.add_argument(
        "--cookie",
        type=str,
        default=None,
        help="临时 Cookie 字符串 (覆盖 .env 中 XUEQIU_COOKIE_STR)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="调试模式: 有头浏览器 + 保存 HTML",
    )
    parser.add_argument(
        "--save-json",
        type=str,
        default=None,
        help="将结果保存为 JSON 文件 (指定路径)",
    )
    args = parser.parse_args()

    # 解析参数
    user_ids = (
        [uid.strip() for uid in args.user_ids.split(",") if uid.strip()]
        if args.user_ids
        else None
    )
    limit = args.limit
    cookie_str = args.cookie

    # 如果没指定用户且 .env 也没配，用默认值
    if not user_ids and not XUEQIU_USER_IDS:
        user_ids = ["2292705444"]
        print(f"[INFO] 未配置用户，使用默认: {user_ids}")

    # 如果没配 Cookie，提示
    if not cookie_str and not XUEQIU_COOKIE_STR:
        print("[WARN] 未配置 Cookie (XUEQIU_COOKIE_STR)，将以未登录态访问")
        print("       可通过 --cookie 参数或 .env 文件配置")

    print("=" * 70)
    print("雪球大V动态爬虫")
    print("=" * 70)

    try:
        with XueqiuCrawler(
            headless=not args.debug,
            cookie_str=cookie_str,
            debug=args.debug,
        ) as crawler:
            posts = crawler.fetch_multiple_users(
                user_ids=user_ids,
                limit=limit,
            )

            if not posts:
                print("\n⚠️ 未抓取到任何动态")
                print("   可能原因: Cookie 失效 / 网络问题 / 页面结构变更")
                print("   建议: 使用 --debug 模式排查")
                return

            # 打印结果
            print(f"\n{'='*70}")
            print(f"✅ 抓取成功 — 共 {len(posts)} 条动态")
            print(f"{'='*70}")

            # 按用户分组统计
            by_user: dict[str, list] = {}
            for p in posts:
                by_user.setdefault(p["user_id"], []).append(p)

            for uid, user_posts in by_user.items():
                name = user_posts[0].get("user_name", uid)
                print(f"\n👤 {name} ({uid}) — {len(user_posts)} 条")
                print("─" * 70)
                for i, p in enumerate(user_posts, 1):
                    post_type = p.get("post_type", "original")
                    type_label = {"original": "原发", "reply": "回复", "comment": "评论", "repost": "转发"}.get(post_type, "")
                    print(
                        f"  [{i}] [{type_label}] {p['relative_time']} → {p['datetime']}    "
                        f"赞 {p['like_count']} | 讨论 {p['comment_count']} | 转发 {p['repost_count']}"
                    )
                    # 大V自己的正文
                    if p["content"]:
                        preview = p["content"][:300]
                        if len(p["content"]) > 300:
                            preview += "..."
                        for line in preview.split("\n"):
                            print(f"      {line}")
                    # 引用的别人原文
                    quoted = p.get("quoted_content", "")
                    if quoted:
                        q_preview = quoted[:200]
                        if len(quoted) > 200:
                            q_preview += "..."
                        print(f"      ┌─ 引用 ─")
                        for line in q_preview.split("\n"):
                            print(f"      │ {line}")
                        print(f"      └───────")
                    print()

            # 保存 JSON
            if args.save_json:
                save_path = Path(args.save_json)
                save_path.parent.mkdir(parents=True, exist_ok=True)
                save_path.write_text(
                    json.dumps(posts, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                print(f"📄 结果已保存: {save_path}")
            else:
                # 默认保存到 cache/news/
                NEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                today_str = date.today().strftime("%Y%m%d")
                default_path = NEWS_CACHE_DIR / f"xueqiu_posts_{today_str}.json"
                default_path.write_text(
                    json.dumps(posts, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                print(f"📄 结果已保存: {default_path}")

    except ImportError as e:
        print(f"[ERROR] {e}")
        print("        请执行: pip install DrissionPage>=4.0.0")
    except Exception as e:
        print(f"[ERROR] 爬虫异常: {e}")
        if args.debug:
            import traceback
            traceback.print_exc()


if __name__ == "__main__":
    main()
