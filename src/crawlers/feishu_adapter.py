"""
AlphaRadar V1 — 飞书爬虫适配器 (Feishu Adapter)
=================================================
将 feishu_spider 的输出适配为 AlphaRadar 原有的情绪数据格式，
实现零侵入替换知识星球爬虫。

核心职责：
    1. 数据格式转换：feishu {"time", "content"} → 老格式 {"content", "datetime", "content_hash"}
    2. 本地 JSON 缓存：日缓存 + 全量累积，避免 debug 阶段频繁请求飞书 API
    3. 情绪摘要接口：get_feishu_sentiment(date) → 拼接文本，供情绪打分模块消费

数据流向：
    feishu_spider.fetch_latest_essays()
        → fetch_feishu_essays(date)  [带缓存]
        → 格式转换 + MD5 哈希
        → 写入 cache/news/feishu_essays_{date}.json
        → 合并到 cache/news/feishu_essays_all.json
        → get_feishu_sentiment(date) 拼接为 Prompt 文本

依赖：
    feishu_spider/ 目录（独立模块，通过 sys.path 注入访问）
"""

import sys
import re
import json
import hashlib
from pathlib import Path
from datetime import datetime, timedelta

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
_FEISHU_SPIDER_DIR = str(_PROJECT_ROOT / "feishu_spider")

for _p in [str(_PROJECT_ROOT), _SRC_DIR, _CONFIG_DIR, _FEISHU_SPIDER_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import NEWS_CACHE_DIR  # noqa: E402

# ── 常量 ──────────────────────────────────────────────────────────────────────
MAX_ESSAYS_IN_PROMPT = 10   # Prompt 中最多嵌入的小作文条数
MAX_ESSAY_CHARS = 300       # 每条小作文在 Prompt 中的截断字符数
CACHE_RETENTION_DAYS = 30   # 缓存保留天数（日缓存文件 + 全量库条目）
DAILY_CACHE_PREFIX = "feishu_essays_"
ALL_CACHE_FILE = NEWS_CACHE_DIR / "feishu_essays_all.json"

# 需要过滤的无意义标签（去掉后剩余内容不足 20 字符视为噪音）
_TAG_PATTERN = re.compile(r"【[^】]+】")
_MIN_BODY_LENGTH = 20


# ═══════════════════════════════════════════════════════════════════════════════
#  缓存层（与老爬虫缓存机制对齐）
# ═══════════════════════════════════════════════════════════════════════════════

def _daily_cache_path(target_date: str) -> Path:
    """获取日缓存文件路径：cache/news/feishu_essays_{date}.json"""
    NEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return NEWS_CACHE_DIR / f"{DAILY_CACHE_PREFIX}{target_date}.json"


def _load_daily_cache(target_date: str) -> list | None:
    """读取日缓存，命中返回 list[dict]，未命中返回 None。"""
    cache_file = _daily_cache_path(target_date)
    if not cache_file.exists():
        return None
    try:
        with open(cache_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data and isinstance(data, list):
            return data
    except Exception as e:
        print(f"  [FEISHU-CACHE] [WARN] 日缓存读取失败: {e}")
    return None


def _save_daily_cache(target_date: str, essays: list) -> None:
    """写入日缓存。"""
    cache_file = _daily_cache_path(target_date)
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(essays, f, ensure_ascii=False, indent=2)
        print(f"  [FEISHU-CACHE] [OK] 已缓存 {len(essays)} 条 → {cache_file.name}")
    except Exception as e:
        print(f"  [FEISHU-CACHE] [WARN] 日缓存写入失败: {e}")


def _load_all_essays() -> list:
    """加载全量历史小作文（跨日期累积）。"""
    if not ALL_CACHE_FILE.exists():
        return []
    try:
        with open(ALL_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        print(f"  [FEISHU-CACHE] [WARN] 全量帖子加载失败: {e}")
        return []


def _save_all_essays(essays: list) -> None:
    """保存全量历史小作文（按时间排序）。"""
    ALL_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    essays_sorted = sorted(essays, key=lambda d: d.get("datetime", ""))
    try:
        with open(ALL_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(essays_sorted, f, ensure_ascii=False, indent=2)
        print(f"  [FEISHU-CACHE] [OK] 全量已保存 {len(essays_sorted)} 条 → {ALL_CACHE_FILE.name}")
    except Exception as e:
        print(f"  [FEISHU-CACHE] [WARN] 全量帖子保存失败: {e}")


def _merge_to_all(essays: list) -> int:
    """合并新小作文到全量存储（按 content_hash 去重），返回新增数量。"""
    existing = _load_all_essays()
    existing_hashes = {d.get("content_hash", "") for d in existing}

    added = 0
    for d in essays:
        h = d.get("content_hash", "")
        if h and h not in existing_hashes:
            existing.append(d)
            existing_hashes.add(h)
            added += 1

    if added > 0:
        _save_all_essays(existing)
        print(f"  [FEISHU-CACHE] [OK] 全量新增 {added} 条（去重后）")
    else:
        print(f"  [FEISHU-CACHE] ℹ 全量无新增（全部已存在）")

    return added


# ═══════════════════════════════════════════════════════════════════════════════
#  内容过滤器
# ═══════════════════════════════════════════════════════════════════════════════

def _is_valid_essay(content: str) -> bool:
    """过滤噪音条目（系统消息、空标签、图片占位等无实质内容消息）。

    规则：
        1. 精确过滤 [系统消息] 等平台占位文本
        2. 去掉【标签】后，剩余有效内容不足 20 字符 → 视为噪音
    """
    text = content.strip()

    # 规则 1：系统消息直接过滤
    if text == "[系统消息]":
        return False

    # 规则 2：去掉所有【xxx】标签后，检查剩余有效内容长度
    body = _TAG_PATTERN.sub("", text).strip()
    if len(body) < _MIN_BODY_LENGTH:
        return False

    return True


# ═══════════════════════════════════════════════════════════════════════════════
#  数据格式适配器
# ═══════════════════════════════════════════════════════════════════════════════

def _adapt_feishu_to_legacy(essays: list) -> list:
    """将飞书爬虫的 {"time", "content"} 转换为老格式 {"content", "datetime", "content_hash"}。

    设计意图：
        下游 sentiment_matcher.py / sentiment_only.py 依赖 content 字段，
        老爬虫的 content_hash 用于去重，datetime 用于展示。
        本函数补齐这些字段，并过滤噪音，确保下游无感知。
    """
    adapted = []
    filtered = 0
    for item in essays:
        content = item.get("content", "").strip()
        if not content:
            continue

        # 噪音过滤（系统消息、空标签、图片占位等）
        if not _is_valid_essay(content):
            filtered += 1
            continue

        # time → datetime（字段名对齐老格式）
        time_str = item.get("time", "")

        # 生成 MD5 哈希（用于全量去重，与老爬虫逻辑一致）
        content_hash = hashlib.md5(content.encode("utf-8")).hexdigest()

        adapted.append({
            "content": content,
            "datetime": time_str,   # 格式 "YYYY-MM-DD HH:mm:ss"（飞书返回北京时间）
            "content_hash": content_hash,
        })

    if filtered > 0:
        print(f"  [FEISHU-FILTER] 过滤了 {filtered} 条噪音消息")

    return adapted


# ═══════════════════════════════════════════════════════════════════════════════
#  缓存生命周期管理（30 天自动清理）
# ═══════════════════════════════════════════════════════════════════════════════

_DB_PATH = _PROJECT_ROOT / "cache" / "alpha_radar.db"


def _get_protected_hashes() -> set:
    """从 signals.matched_essays 中提取所有受保护的 content_hash。

    matched_essays 字段存储 JSON 数组: [{"content_hash": "abc", ...}, ...]\n    提取所有 hash 值，清理时跳过这些条目。
    """
    if not _DB_PATH.exists():
        return set()

    import sqlite3
    try:
        conn = sqlite3.connect(str(_DB_PATH))
        rows = conn.execute(
            "SELECT matched_essays FROM signals WHERE matched_essays IS NOT NULL AND matched_essays != ''"
        ).fetchall()
        conn.close()
    except sqlite3.OperationalError:
        # matched_essays 列可能还不存在
        return set()

    protected = set()
    for (essays_json,) in rows:
        try:
            essays = json.loads(essays_json)
            for essay in essays:
                h = essay.get("content_hash", "")
                if h:
                    protected.add(h)
        except (json.JSONDecodeError, TypeError):
            continue

    return protected


def _cleanup_old_cache() -> None:
    """清理超期缓存：
        1. 删除超过 CACHE_RETENTION_DAYS 的日缓存文件
        2. 裁剪全量库中超过 CACHE_RETENTION_DAYS 的历史条目
        3. 已被 signals.matched_essays 引用的条目永久保留
    """
    today = datetime.now()
    cutoff = today - timedelta(days=CACHE_RETENTION_DAYS)

    # ── 查询受保护 content_hash 清单 ──────────────────────────────────────────
    protected_hashes = _get_protected_hashes()

    # ── 清理过期日缓存文件 ──────────────────────────────────────────────────────
    NEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    removed_files = 0
    for f in NEWS_CACHE_DIR.glob(f"{DAILY_CACHE_PREFIX}*.json"):
        if f.name == ALL_CACHE_FILE.name:
            continue
        date_str = f.stem.replace(DAILY_CACHE_PREFIX, "")
        if len(date_str) != 8 or not date_str.isdigit():
            continue
        try:
            file_date = datetime.strptime(date_str, "%Y%m%d")
            if file_date < cutoff:
                f.unlink()
                removed_files += 1
        except ValueError:
            continue
    if removed_files > 0:
        print(f"  [FEISHU-CACHE] [OK] 清理了 {removed_files} 个过期日缓存文件（>{CACHE_RETENTION_DAYS}天）")

    # ── 裁剪全量库：丢弃超期条目 ──────────────────────────────────────────────
    cutoff_str = cutoff.strftime("%Y-%m-%d")
    all_essays = _load_all_essays()
    if not all_essays:
        return

    original_count = len(all_essays)
    pruned = [
        d for d in all_essays
        if d.get("datetime", "9999")[:10] >= cutoff_str
        or d.get("content_hash", "") in protected_hashes
    ]
    removed_count = original_count - len(pruned)
    protected_count = sum(1 for d in pruned if d.get("content_hash", "") in protected_hashes)

    if removed_count > 0:
        _save_all_essays(pruned)
        msg = f"  [FEISHU-CACHE] [OK] 全量库裁剪 {removed_count} 条（>{CACHE_RETENTION_DAYS}天），剩余 {len(pruned)} 条"
        if protected_count > 0:
            msg += f"（含 {protected_count} 条受保护）"
        print(msg)


# ═══════════════════════════════════════════════════════════════════════════════
#  核心公开接口
# ═══════════════════════════════════════════════════════════════════════════════

def fetch_feishu_essays(target_date: str = None) -> list:
    """拉取飞书小作文（带本地缓存）。

    参数:
        target_date: 'YYYYMMDD' 格式日期字符串，默认今天。
                     缓存命中时直接返回，不发 API 请求。

    返回:
        list[dict] — 每个 dict 含 content / datetime / content_hash
                     （与老爬虫 scrape_today_posts 返回格式一致）
    """
    if target_date is None:
        target_date = datetime.now().strftime("%Y%m%d")

    # ① 优先读日缓存（debug 阶段零 API 请求）
    cached = _load_daily_cache(target_date)
    if cached is not None:
        print(f"  [FEISHU-CACHE HIT] {target_date}: {len(cached)} 条小作文（来自本地缓存）")
        return cached

    # ② 缓存未命中 → 调用飞书 API
    print(f"\n{'─'*50}")
    print(f"[FEISHU] 飞书私域小作文拉取（User Token + 自动刷新）")
    print(f"  目标日期: {target_date}")
    print(f"{'─'*50}")

    try:
        from feishu_service.pull_feishu_messages import fetch_latest_essays
        raw_essays = fetch_latest_essays()
    except ImportError as e:
        print(f"[FEISHU] [FAIL] 无法导入飞书服务: {e}")
        print(f"  请确认 feishu_spider/ 目录存在且完整")
        return []
    except Exception as e:
        print(f"[FEISHU] [FAIL] 飞书 API 调用异常: {e}")
        return []

    if not raw_essays:
        print("[FEISHU] ℹ 飞书群聊无消息（Token 可能有效，群内暂无文本消息）")
        # 写入空缓存，避免当天重复请求
        _save_daily_cache(target_date, [])
        return []

    # ③ 格式适配
    adapted = _adapt_feishu_to_legacy(raw_essays)
    print(f"[FEISHU] [OK] 获取到 {len(adapted)} 条小作文（格式已适配）")

    # ④ 写入日缓存
    _save_daily_cache(target_date, adapted)

    # ⑤ 合并到全量存储
    _merge_to_all(adapted)

    # ⑤b 持久化到 SQLite feishu_essays 表（供 Daily Briefing Agent 消费）
    _persist_to_sqlite(target_date, adapted)

    # ⑥ 清理超期缓存（日缓存文件 + 全量库历史条目）
    _cleanup_old_cache()

    return adapted


def _persist_to_sqlite(target_date: str, adapted: list) -> None:
    """将适配后的小作文写入 SQLite feishu_essays 表。

    设计意图：
        Daily Briefing Agent 需要稳定的全量小作文来源，
        JSON 缓存文件不适合结构化查询，故同时写入 SQLite。
    """
    if not adapted:
        return

    try:
        from core.db import get_connection, upsert_feishu_essays
    except ImportError as e:
        print(f"  [FEISHU-SQLITE] [WARN] 无法导入 db 模块: {e}")
        return

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for item in adapted:
        datetime_str = item.get("datetime", "")
        essay_date = datetime_str[:10].replace("-", "") if datetime_str else target_date
        rows.append({
            "date": essay_date,
            "essay_id": item.get("content_hash", ""),
            "source": "feishu",
            "content": item.get("content", ""),
            "raw_text": item.get("content", ""),
            "created_at": now_str,
            # 消息真实发布时间（飞书 create_time 格式化的北京时间），抓取时间见 created_at
            "published_at": datetime_str or None,
        })

    try:
        conn = get_connection()
        upsert_feishu_essays(conn, rows)
        conn.commit()
        conn.close()
        print(f"  [FEISHU-SQLITE] [OK] 已写入 SQLite: {len(rows)} 条")
    except Exception as e:
        print(f"  [FEISHU-SQLITE] [WARN] SQLite 写入失败: {e}")


def get_feishu_sentiment(target_date: str = None) -> str:
    """获取飞书情绪摘要（供 Master Agent 使用）。

    返回:
        拼接的纯文本摘要字符串，可直接嵌入 Prompt。
        无数据时返回空字符串。
    """
    essays = fetch_feishu_essays(target_date)
    if not essays:
        return ""

    lines = []
    for i, d in enumerate(essays[:MAX_ESSAYS_IN_PROMPT], 1):
        text = d.get("content", "") if isinstance(d, dict) else str(d)
        dt = d.get("datetime", "")
        # 截断过长内容（与老爬虫 get_star_sentiment 逻辑一致）
        preview = text[:MAX_ESSAY_CHARS]
        if len(text) > MAX_ESSAY_CHARS:
            preview += "..."
        time_tag = f"[{dt}]" if dt else ""
        lines.append(f"[小作文{i}] {time_tag} {preview}")

    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口（独立测试用）
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    target_date = None
    clear_cache = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--help", "-h"):
            print(__doc__)
            sys.exit(0)
        elif arg == "--clear-cache":
            clear_cache = True
        elif len(arg) == 8 and arg.isdigit():
            target_date = arg
        i += 1

    if clear_cache:
        cache_file = _daily_cache_path(target_date or datetime.now().strftime("%Y%m%d"))
        if cache_file.exists():
            cache_file.unlink()
            print(f"[FEISHU-CACHE] [OK] 已清除日缓存: {cache_file.name}")
            print("  下次运行将重新拉取飞书 API")
        else:
            print(f"[FEISHU-CACHE] ℹ 缓存文件不存在: {cache_file.name}")
        sys.exit(0)

    essays = fetch_feishu_essays(target_date)

    if essays:
        print(f"\n{'='*60}")
        print(f"  飞书小作文拉取结果（{len(essays)} 条）")
        print(f"{'='*60}")
        for i, d in enumerate(essays[:5], 1):
            text = d.get("content", "")
            dt = d.get("datetime", "")
            ts = f" [{dt}]" if dt else ""
            preview = text[:200] + "..." if len(text) > 200 else text
            print(f"\n  [{i}]{ts} {preview}")
        if len(essays) > 5:
            print(f"\n  ... 还有 {len(essays) - 5} 条")

        # 测试情绪摘要
        print(f"\n{'='*60}")
        print(f"  情绪摘要预览（前 500 字）")
        print(f"{'='*60}")
        sentiment = get_feishu_sentiment(target_date)
        print(sentiment[:500])
    else:
        print("\n[INFO] 未获取到小作文（可能是非交易日或群内无新消息）")
