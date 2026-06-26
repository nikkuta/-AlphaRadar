"""
雪球大V动态爬虫 (API 模式) — CLI 入口
=======================================
向后兼容的薄 CLI wrapper，核心逻辑已下沉到 src/crawlers/xueqiu_spider.py。

用法:
    # CLI: 抓取默认用户
    python scripts/xueqiu_poc.py

    # CLI: 指定用户和条数
    python scripts/xueqiu_poc.py --user-ids 2292705444,1234567890 --limit 50

    # CLI: 带 Cookie
    python scripts/xueqiu_poc.py --cookie "cookiesu=xxx;..." --limit 50

    # 调试模式（有头浏览器）
    python scripts/xueqiu_poc.py --debug --limit 10
"""

import sys
import argparse
from pathlib import Path
from datetime import date

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if str(_PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from crawlers.xueqiu_spider import (
    XueqiuCrawler,
    XUEQIU_COOKIE_STR,
    XUEQIU_USER_IDS,
    XUEQIU_FETCH_LIMIT,
    save_posts_json,
    print_posts,
)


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

    user_ids = [uid.strip() for uid in args.user_ids.split(",") if uid.strip()] if args.user_ids else None
    limit = args.limit or XUEQIU_FETCH_LIMIT
    cookie_str = args.cookie or XUEQIU_COOKIE_STR

    if not cookie_str:
        print("[WARN] 未配置 Cookie (XUEQIU_COOKIE_STR 或 --cookie)")
        print("       page=1 可匿名访问，page≥2 需要登录态")
        print()

    with XueqiuCrawler(headless=not args.debug, cookie_str=cookie_str, debug=args.debug) as crawler:
        if user_ids and len(user_ids) == 1:
            posts = crawler.fetch_user_posts(user_ids[0], limit=limit)
        else:
            posts = crawler.fetch_multiple_users(user_ids=user_ids, limit=limit)

    if posts:
        print_posts(posts)
    else:
        print("\n未抓到任何动态")

    if args.save_json is not None:
        today = date.today().isoformat()
        if args.save_json == "auto":
            save_posts_json(posts, today)
        else:
            save_posts_json(posts, today, Path(args.save_json).parent)


if __name__ == "__main__":
    main()
