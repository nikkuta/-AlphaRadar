"""
AlphaRadar — 雪球大V动态适配器
================================
将 xueqiu_spider 的输出适配为本地 SQLite 存储 + 日缓存，
供 AI 摘要模块消费。

核心职责：
    1. 缓存管理：日缓存 JSON + 全量累积 JSON（按 content_hash 去重）
    2. 数据入库：upsert 到 SQLite xueqiu_posts 表
    3. 分组接口：按 (date, user_id) 分组，供 xueqiu_summarizer 消费
    4. 幂等检查：计算 posts_hash，避免重复调用 DeepSeek

数据流向：
    XueqiuCrawler.fetch_multiple_users()
        → fetch_xueqiu_posts(date)  [带缓存]
        → 写入 cache/news/xueqiu_posts_{date}.json
        → 合并到 cache/news/xueqiu_posts_all.json
        → upsert 到 SQLite xueqiu_posts
        → get_xueqiu_posts_for_summary(date) 按 user_id 分组
"""

import sys
import json
import hashlib
from pathlib import Path
from datetime import datetime, date, timedelta

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
for _p in [str(_PROJECT_ROOT), str(_PROJECT_ROOT / "src"), str(_PROJECT_ROOT / "config")]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import NEWS_CACHE_DIR, XUEQIU_USER_IDS, XUEQIU_FETCH_LIMIT, XUEQIU_USER_CONFIG
from core.db import get_connection, upsert_xueqiu_posts
from crawlers.xueqiu_spider import XueqiuCrawler

# ── 常量 ──────────────────────────────────────────────────────────────────────
DAILY_CACHE_PREFIX = "xueqiu_posts_"
ALL_CACHE_FILE = NEWS_CACHE_DIR / "xueqiu_posts_all.json"


# ═══════════════════════════════════════════════════════════════════════════════
#  缓存层
# ═══════════════════════════════════════════════════════════════════════════════

def _daily_cache_path(target_date: str) -> Path:
    """日缓存文件路径：cache/news/xueqiu_posts_{date}.json"""
    NEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return NEWS_CACHE_DIR / f"{DAILY_CACHE_PREFIX}{target_date}.json"


def _load_daily_cache(target_date: str, expected_user_ids: list[str] | None = None) -> list | None:
    """读取日缓存。命中返回 list[dict]，未命中/失败/用户缺失返回 None。

    expected_user_ids: 若提供，缓存中必须覆盖全部指定用户，否则视为脏缓存。
    """
    cache_file = _daily_cache_path(target_date)
    if not cache_file.exists():
        return None
    try:
        with open(cache_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return None

        # 脏缓存检测：用户覆盖度不足时视为未命中
        if expected_user_ids:
            cached_user_ids = {str(p.get("user_id", "")) for p in data}
            missing = set(str(uid) for uid in expected_user_ids) - cached_user_ids
            if missing:
                names = _user_id_to_name(missing)
                print(f"  [XUEQIU-CACHE] WARN 日缓存缺失用户 {missing}（{names}），视为脏缓存，重新抓取")
                return None

        return data
    except Exception as e:
        print(f"  [XUEQIU-CACHE] WARN 日缓存读取失败: {e}")
    return None


def _user_id_to_name(user_ids: set) -> str:
    """用户 ID 集合 → 名称字符串（用于日志）。"""
    try:
        from config.settings import XUEQIU_USERS
        mapping = {u["user_id"]: u.get("name", "") for u in XUEQIU_USERS}
    except Exception:
        mapping = {}
    names = [mapping.get(uid, uid) for uid in user_ids]
    return ", ".join(names)


def _save_daily_cache(target_date: str, posts: list) -> None:
    """写入日缓存。"""
    cache_file = _daily_cache_path(target_date)
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(posts, f, ensure_ascii=False, indent=2)
        print(f"  [XUEQIU-CACHE] OK 已缓存 {len(posts)} 条 → {cache_file.name}")
    except Exception as e:
        print(f"  [XUEQIU-CACHE] WARN 日缓存写入失败: {e}")


def _load_all_posts() -> list:
    """加载全量历史动态。"""
    if not ALL_CACHE_FILE.exists():
        return []
    try:
        with open(ALL_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        print(f"  [XUEQIU-CACHE] WARN 全量动态加载失败: {e}")
        return []


def _save_all_posts(posts: list) -> None:
    """保存全量历史动态（按 datetime_exact 排序）。"""
    ALL_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    posts_sorted = sorted(posts, key=lambda d: d.get("datetime_exact", "") or d.get("datetime", ""))
    try:
        with open(ALL_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(posts_sorted, f, ensure_ascii=False, indent=2)
        print(f"  [XUEQIU-CACHE] OK 全量已保存 {len(posts_sorted)} 条 → {ALL_CACHE_FILE.name}")
    except Exception as e:
        print(f"  [XUEQIU-CACHE] WARN 全量动态保存失败: {e}")


def _merge_to_all(posts: list) -> int:
    """合并新动态到全量存储（按 content_hash 去重），返回新增数量。"""
    existing = _load_all_posts()
    existing_hashes = {d.get("content_hash", "") for d in existing}

    added = 0
    for d in posts:
        h = d.get("content_hash", "")
        if h and h not in existing_hashes:
            existing.append(d)
            existing_hashes.add(h)
            added += 1

    if added > 0:
        _save_all_posts(existing)
        print(f"  [XUEQIU-CACHE] OK 全量新增 {added} 条（去重后）")
    else:
        print(f"  [XUEQIU-CACHE] INFO 全量无新增（全部已存在）")

    return added


# ═══════════════════════════════════════════════════════════════════════════════
#  数据入库 + 分组接口
# ═══════════════════════════════════════════════════════════════════════════════

def _posts_to_db_rows(posts: list, target_date: str) -> list:
    """将爬虫输出转为 xueqiu_posts 表字段。

    注意：date 字段使用动态实际发布日期（从 datetime_exact 解析），
    而不是 target_date。雪球 API 返回的是"最近 N 条"，可能跨日期，
    按实际日期存储才能被后续交易日的 summarizer 正确汇总。
    """
    rows = []
    for p in posts:
        dt_str = p.get("datetime_exact", "") or ""
        actual_date = dt_str[:10] if dt_str else target_date
        rows.append({
            "date": actual_date,
            "user_id": p.get("user_id", ""),
            "user_name": p.get("user_name", ""),
            "post_id": p.get("post_id", ""),
            "datetime": dt_str,
            "relative_time": p.get("relative_time", ""),
            "content": p.get("content", ""),
            "content_hash": p.get("content_hash", ""),
            "like_count": p.get("like_count", 0),
            "comment_count": p.get("comment_count", 0),
            "repost_count": p.get("repost_count", 0),
            "post_url": p.get("post_url", ""),
            "fetched_at": p.get("fetched_at", datetime.now().isoformat()),
        })
    return rows


def _store_posts_to_sqlite(posts: list, target_date: str) -> int:
    """将动态写入 SQLite，返回写入条数。"""
    if not posts:
        return 0
    rows = _posts_to_db_rows(posts, target_date)
    try:
        conn = get_connection()
        upsert_xueqiu_posts(conn, rows)
        conn.commit()
        conn.close()
        print(f"  [XUEQIU-DB] OK 已写入 {len(rows)} 条到 xueqiu_posts")
        return len(rows)
    except Exception as e:
        print(f"  [XUEQIU-DB] FAIL 写入失败: {e}")
        return 0


def compute_posts_hash(posts: list) -> str:
    """计算当日该大V所有动态的指纹（posts_hash）。

    规则：按 datetime_exact 升序排列，拼接 content_hash，再 MD5。
    """
    if not posts:
        return ""
    sorted_posts = sorted(posts, key=lambda p: p.get("datetime_exact", "") or p.get("datetime", ""))
    concat = "".join(p.get("content_hash", "") for p in sorted_posts)
    return hashlib.md5(concat.encode("utf-8")).hexdigest()


def has_summary_for_hash(target_date: str, user_id: str, posts_hash: str) -> bool:
    """检查 xueqiu_summaries 是否已有相同 posts_hash。"""
    if not posts_hash:
        return False
    try:
        conn = get_connection()
        row = conn.execute(
            "SELECT posts_hash FROM xueqiu_summaries WHERE date = ? AND user_id = ?",
            (target_date, user_id),
        ).fetchone()
        conn.close()
        return row is not None and row[0] == posts_hash
    except Exception as e:
        print(f"  [XUEQIU-ADAPTER] WARN 幂等检查失败: {e}")
        return False


# ═══════════════════════════════════════════════════════════════════════════════
#  主入口
# ═══════════════════════════════════════════════════════════════════════════════

def _filter_posts_by_date_window(posts: list, target_date: str, days: int = 7) -> list:
    """过滤掉距离 target_date 超过 days 天的动态。

    雪球 API 会返回置顶帖/精华帖等历史内容，导致 2023 年的帖子混入。
    按实际发布日期过滤，只保留 target_date ± days 天内的动态。
    """
    if not posts:
        return []
    try:
        center = date.fromisoformat(target_date)
    except ValueError:
        return posts

    filtered = []
    for p in posts:
        dt_str = p.get("datetime_exact", "") or ""
        if not dt_str:
            continue
        try:
            post_date = date.fromisoformat(dt_str[:10])
            if abs((post_date - center).days) <= days:
                filtered.append(p)
        except ValueError:
            continue

    dropped = len(posts) - len(filtered)
    if dropped:
        print(f"  [XUEQIU-FILTER] INFO 过滤掉 {dropped} 条超出 ±{days} 天窗口的动态")
    return filtered


def fetch_xueqiu_posts(
    target_date: str | None = None,
    user_ids: list[str] | None = None,
    limit: int | None = None,
    user_config: dict[str, int] | None = None,
    skip_spider: bool = False,
    force: bool = False,
    raise_on_error: bool = False,
) -> list:
    """拉取指定日期所有监控大V的动态。

    优先读日缓存，未命中则启动爬虫。
    结果写入日缓存 JSON、全量累积 JSON、SQLite xueqiu_posts 表。

    Args:
        target_date: YYYY-MM-DD，默认今天
        user_ids: 用户 ID 列表，默认从 settings 读取
        limit: 每用户默认条数
        user_config: 每用户差异化条数
        skip_spider: True 时只读缓存，不启动爬虫
        force: True 时跳过缓存强制重新抓取
        raise_on_error: True 时爬虫异常直接抛出（默认吞掉并返回空列表）

    Returns:
        list[dict] 动态列表
    """
    if target_date and len(target_date) == 8 and target_date.isdigit():
        target_date = f"{target_date[:4]}-{target_date[4:6]}-{target_date[6:8]}"
    target_date = target_date or date.today().isoformat()
    print(f"\n{'─'*50}")
    print(f"[XUEQIU] 雪球大V动态拉取")
    print(f"  目标日期: {target_date}")
    print(f"{'─'*50}")

    ids = user_ids or XUEQIU_USER_IDS
    if not ids:
        print("  [XUEQIU] WARN 未配置 XUEQIU_USER_IDS，跳过抓取")
        return []

    # ① 优先读日缓存（force 时跳过，并检查用户覆盖度防止脏缓存）
    if not force:
        cached = _load_daily_cache(target_date, expected_user_ids=ids)
        if cached is not None:
            print(f"  [XUEQIU-CACHE HIT] {target_date}: {len(cached)} 条动态（来自本地缓存）")
            _store_posts_to_sqlite(cached, target_date)
            _log_fetch_summary(cached, target_date, "CACHE")
            return cached

    if skip_spider:
        print("  [XUEQIU] INFO skip_spider=True，无缓存则跳过")
        return []

    # ② 启动爬虫
    try:
        with XueqiuCrawler() as crawler:
            posts = crawler.fetch_multiple_users(
                user_ids=ids,
                limit=limit,
                user_config=user_config or XUEQIU_USER_CONFIG,
                fetch_date=target_date,
            )
    except Exception as e:
        print(f"  [XUEQIU] FAIL 爬虫异常: {e}")
        if raise_on_error:
            raise
        return []

    # ②b 过滤掉置顶帖/精华帖等超出时间窗口的动态
    posts = _filter_posts_by_date_window(posts, target_date, days=7)

    # ③ 写入日缓存 + 全量 + SQLite
    if posts:
        _save_daily_cache(target_date, posts)
        _merge_to_all(posts)
        _store_posts_to_sqlite(posts, target_date)
    elif not force:
        # 空结果也写入缓存，避免反复请求；但 force 失败时不覆写已有缓存
        _save_daily_cache(target_date, [])

    _log_fetch_summary(posts, target_date, "FETCH")
    print(f"[XUEQIU] OK 完成: {len(posts)} 条动态")
    return posts


def _post_actual_date(p: dict) -> str:
    """获取 post 的实际发布日期，兼容缓存中 date 字段为空的情况。"""
    d = p.get("date")
    if d:
        return d
    dt = p.get("datetime_exact", "") or p.get("datetime", "")
    return dt[:10] if dt else ""


def _log_fetch_summary(posts: list, target_date: str, source: str) -> None:
    """打印本次抓取/缓存加载的汇总信息，用于排查漏抓、跨天等问题。

    注意：避免使用 Unicode 图标（如 OK/WARN），防止 Windows cmd 默认 GBK 编码报错。
    """
    if not posts:
        print(f"  [XUEQIU-{source}] INFO 无动态，跳过汇总")
        return

    from collections import defaultdict
    by_user = defaultdict(list)
    for p in posts:
        by_user[p.get("user_name") or p.get("user_id", "unknown")].append(p)

    print(f"  [XUEQIU-{source}] 按用户汇总（目标日期 {target_date}）：")
    for user_name, user_posts in sorted(by_user.items()):
        total = len(user_posts)
        target_posts = [p for p in user_posts if _post_actual_date(p) == target_date]
        target_count = len(target_posts)
        latest_dt = max(
            (p.get("datetime_exact", "") or p.get("datetime", "") for p in user_posts),
            default="",
        )
        latest_date = latest_dt[:10] if latest_dt else "-"

        status = "OK" if target_count > 0 else "WARN"
        print(f"    [{status}] {user_name}: 共 {total} 条，目标日期命中 {target_count} 条，最新帖 {latest_date}")

        if target_count == 0:
            print(f"      [WARN] {user_name} 在 {target_date} 无动态")
        else:
            # 如果最新帖比 target_date 新，说明可能因 fetch_limit 漏抓更晚的 target_date 帖子
            try:
                if latest_date and latest_date > target_date:
                    latest_d = date.fromisoformat(latest_date)
                    target_d = date.fromisoformat(target_date)
                    gap = (latest_d - target_d).days
                    if gap >= 1:
                        print(f"      [WARN] 最新帖比目标日期新 {gap} 天，可能因 fetch_limit 限制漏抓了 {target_date} 的帖子")
            except ValueError:
                pass


def get_xueqiu_posts_for_summary(target_date: str, lookback_days: int = 3) -> dict[str, list[dict]]:
    """从 SQLite 读取 target_date 及之前 lookback_days 天内每个大V的动态，按 user_id 分组。

    返回的 posts 包含日期范围内的全量数据，供 summarizer 按用户自己的 lookback_days
    再做细粒度过滤。这样周末/假期手动补跑的爬虫数据可以被下一个交易日汇总利用。

    Returns:
        {user_id: [post1, post2, ...], ...}
    """
    try:
        start_date = (date.fromisoformat(target_date) - timedelta(days=lookback_days)).isoformat()
        conn = get_connection()
        rows = conn.execute(
            "SELECT user_id, user_name, datetime, content, content_hash, "
            "like_count, comment_count, repost_count, post_id, date "
            "FROM xueqiu_posts WHERE date >= ? AND date <= ? ORDER BY datetime",
            (start_date, target_date),
        ).fetchall()
        conn.close()
    except Exception as e:
        print(f"  [XUEQIU-ADAPTER] FAIL 读取 SQLite 失败: {e}")
        return {}

    result: dict[str, list[dict]] = {}
    for row in rows:
        user_id = row[0]
        result.setdefault(user_id, []).append({
            "user_id": user_id,
            "user_name": row[1],
            "datetime": row[2],
            "content": row[3],
            "content_hash": row[4],
            "like_count": row[5],
            "comment_count": row[6],
            "repost_count": row[7],
            "post_id": row[8],
            "date": row[9],
        })

    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    # 确保数据库表已创建
    from core.db import init_db
    init_db()

    parser = argparse.ArgumentParser(description="雪球大V动态适配器")
    parser.add_argument("date", nargs="?", default=None, help="目标日期 YYYY-MM-DD，默认今天")
    parser.add_argument("--skip-spider", action="store_true", help="只读缓存，不启动爬虫")
    parser.add_argument("--force", action="store_true", help="强制重新抓取，忽略本地缓存")
    parser.add_argument("--for-summary", action="store_true", help="打印按 user_id 分组的摘要输入")
    args = parser.parse_args()

    if args.for_summary:
        groups = get_xueqiu_posts_for_summary(args.date or date.today().isoformat())
        print(json.dumps(groups, ensure_ascii=False, indent=2))
        sys.exit(0)

    target_date = args.date or date.today().isoformat()
    expected_ids = set(XUEQIU_USER_IDS)

    try:
        posts = fetch_xueqiu_posts(
            target_date,
            skip_spider=args.skip_spider,
            force=args.force,
            raise_on_error=True,
        )
    except Exception as e:
        print(f"[EXIT] 爬虫异常，退出码 1: {e}")
        sys.exit(1)

    actual_ids = {str(p.get("user_id", "")) for p in posts}
    missing_ids = expected_ids - actual_ids

    print(f"\n共 {len(posts)} 条动态，覆盖 {len(actual_ids)}/{len(expected_ids)} 位大V")

    if not actual_ids:
        print(f"[EXIT] 全部大V缺失，疑似 Cookie 失效或爬虫故障，退出码 1")
        sys.exit(1)
    if missing_ids:
        # 部分大V在 ±7 天窗口内无动态属正常（停更），仅告警不阻断后续摘要
        names = _user_id_to_name(missing_ids)
        print(f"[WARN] 窗口内无动态的大V: {names}（不阻断，退出码 0）")

    sys.exit(0)
