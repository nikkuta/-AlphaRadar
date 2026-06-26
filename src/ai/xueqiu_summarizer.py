"""
AlphaRadar V3.x — 雪球大V动态 AI 摘要员
=========================================
角色定位: 对每个大V的当日动态做信息降噪，输出结构化摘要。

设计原则:
  - 输入: 单个大V当日多条动态
  - 输出: 结构化 JSON（summary/key_points/mentions/action_signals）
  - 不限制字数，去掉无效内容后简洁分点罗列
  - 不参与打分，不打分，不评级
"""

import sys
import json
import hashlib
from pathlib import Path
from datetime import datetime, date, time, timedelta, timezone

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
for _p in [str(_PROJECT_ROOT), str(_PROJECT_ROOT / "src"), str(_PROJECT_ROOT / "config")]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL, XUEQIU_USER_LOOKBACK, XUEQIU_LOOKBACK_DAYS
from core.db import get_connection, upsert_xueqiu_summaries
from crawlers.xueqiu_adapter import (
    get_xueqiu_posts_for_summary,
    compute_posts_hash,
    has_summary_for_hash,
)

# ── 常量 ──────────────────────────────────────────────────────────────────────
MAX_INPUT_CHARS = 3000       # 单个大V当日动态输入上限（截断保护）
API_TIMEOUT = 60             # 摘要 API 超时秒数
MAX_RETRIES = 1              # 失败重试次数

XUEQIU_SYSTEM_PROMPT = """你是一位资深A股市场分析师。你的任务是从雪球大V的当日动态中提取有价值的投资信息。

分析要求：
1. 过滤掉无实质内容的闲聊、情绪宣泄、日常感慨、纯表情、图片占位
2. 提取以下有价值信息：
   - 明确提到的行业/板块/概念
   - 具体提到的股票名称/代码
   - 市场观点（看多/看空/中性）及逻辑
   - 关键数据或指标引用
3. 如有大V对市场的整体判断，优先提取
4. 如有具体操作建议（买入/卖出/观望），标注出来
5. 不限制字数，以"去掉废话后的简洁完整"为准，分点罗列

输出格式（严格 JSON）：
{
    "summary": "一句话总结（简洁，不硬限字数）",
    "key_points": ["要点1", "要点2", ...],
    "mentions": {
        "stocks": ["股票名:代码", ...],
        "sectors": ["行业/板块名", ...]
    },
    "action_signals": ["操作建议1", ...]
}
"""


def _call_deepseek_json(prompt: str) -> dict | None:
    """调用 DeepSeek API，返回解析后的 JSON dict。"""
    import urllib.request
    import urllib.error

    if not DEEPSEEK_API_KEY:
        print("  [XUEQIU-AI] ⚠ 未配置 DEEPSEEK_API_KEY")
        return None

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": XUEQIU_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 800,
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
    }).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            return json.loads(content)
        except Exception as e:
            print(f"  [XUEQIU-AI] ⚠ DeepSeek 调用失败 (attempt {attempt}): {e}")
            if attempt < MAX_RETRIES:
                continue
            return None

    return None


def _build_prompt(user_name: str, posts: list) -> str:
    """为单个大V拼接 Prompt。"""
    lines = [f"请分析雪球大V \"{user_name}\" 的当日动态：", ""]

    total_chars = 0
    for i, post in enumerate(posts, 1):
        dt = post.get("datetime", "")
        content = post.get("content", "").strip()
        if not content:
            continue

        if total_chars + len(content) > MAX_INPUT_CHARS:
            remaining = MAX_INPUT_CHARS - total_chars
            if remaining > 50:
                lines.append(f"[{i}] [{dt}] {content[:remaining]}...")
            break

        lines.append(f"[{i}] [{dt}] {content}")
        total_chars += len(content)

    lines.append("")
    lines.append("请按系统要求输出严格 JSON。")
    return "\n".join(lines)


def summarize_user_posts(user_name: str, user_id: str, posts: list) -> dict | None:
    """对单个大V的当日动态调用 DeepSeek 生成结构化摘要。"""
    if not posts:
        return None

    prompt = _build_prompt(user_name, posts)
    result = _call_deepseek_json(prompt)
    if result is None:
        return None

    mentions = result.get("mentions") or {}
    if isinstance(mentions, list):
        mentions = {}

    return {
        "date": posts[0].get("datetime", "")[:10] or date.today().isoformat(),
        "user_id": user_id,
        "user_name": user_name,
        "summary": result.get("summary", "").strip(),
        "key_points": result.get("key_points", []),
        "mentions_stocks": mentions.get("stocks", []),
        "mentions_sectors": mentions.get("sectors", []),
        "action_signals": result.get("action_signals", []),
    }


def batch_summarize(target_date: str | None = None) -> list[dict]:
    """批量处理所有大V的当日动态摘要。

    流程：
        1. 从 SQLite 读取 target_date 的分组动态
        2. 计算 posts_hash，命中缓存则跳过
        3. 未命中则调用 DeepSeek
        4. 写入 SQLite xueqiu_summaries

    Returns:
        list[dict] 成功生成的摘要记录
    """
    target_date = target_date or date.today().isoformat()
    print(f"\n{'─'*50}")
    print(f"[XUEQIU-AI] 雪球大V AI 摘要")
    print(f"  目标日期: {target_date}")
    print(f"{'─'*50}")

    # ── 交易日汇总模式 ────────────────────────────────────────────────────────
    # 读取 target_date 及之前 max_lookback_days 天的全量 posts，
    # 这样周末/假期手动补跑的爬虫数据可以被下一个交易日汇总利用。
    max_lookback = max(
        max(XUEQIU_USER_LOOKBACK.values()) if XUEQIU_USER_LOOKBACK else XUEQIU_LOOKBACK_DAYS,
        XUEQIU_LOOKBACK_DAYS,
    )
    groups = get_xueqiu_posts_for_summary(target_date, lookback_days=max_lookback)
    if not groups:
        print("  [XUEQIU-AI] ℹ 日期范围内无大V动态，跳过摘要")
        return []

    cst = timezone(timedelta(hours=8))
    target_dt = datetime.combine(date.fromisoformat(target_date), time.min, tzinfo=cst)

    summaries = []
    for user_id, posts in groups.items():
        user_name = posts[0].get("user_name", "") if posts else ""

        # ── lookback_days 时间窗口过滤 ────────────────────────────────────
        # cutoff 基于 target_date 而非当前时间，保证历史回填和跨天汇总行为一致
        user_lookback = XUEQIU_USER_LOOKBACK.get(user_id, XUEQIU_LOOKBACK_DAYS)
        cutoff = target_dt - timedelta(days=user_lookback)

        filtered_posts = []
        for p in posts:
            dt_str = p.get("datetime", "")
            if dt_str:
                try:
                    dt = datetime.fromisoformat(dt_str)
                    if dt >= cutoff:
                        filtered_posts.append(p)
                except ValueError:
                    filtered_posts.append(p)  # 解析失败则保留
            else:
                filtered_posts.append(p)  # 无时间戳则保留

        # posts_hash 基于过滤后的 posts 计算，确保周末补数据后能重新生成摘要
        posts_hash = compute_posts_hash(filtered_posts)

        print(f"\n  [XUEQIU-AI] 处理 {user_name or user_id}（范围 {len(posts)} 条，lookback={user_lookback}天 → {len(filtered_posts)} 条）")

        if has_summary_for_hash(target_date, user_id, posts_hash):
            print(f"    ℹ posts_hash 命中缓存，跳过 DeepSeek")
            continue

        if not filtered_posts:
            print(f"    ℹ 时间窗口内无动态，跳过摘要")
            continue

        ai_result = summarize_user_posts(user_name, user_id, filtered_posts)
        if ai_result is None:
            print(f"    ⚠ AI 摘要失败，跳过")
            continue

        record = {
            "date": target_date,
            "user_id": user_id,
            "user_name": ai_result.get("user_name") or user_name,
            "summary": ai_result.get("summary", ""),
            "key_points": json.dumps(ai_result.get("key_points", []), ensure_ascii=False),
            "mentions_stocks": json.dumps(ai_result.get("mentions_stocks", []), ensure_ascii=False),
            "mentions_sectors": json.dumps(ai_result.get("mentions_sectors", []), ensure_ascii=False),
            "action_signals": json.dumps(ai_result.get("action_signals", []), ensure_ascii=False),
            "post_count": len(filtered_posts),
            "posts_hash": posts_hash,
            "model": DEEPSEEK_MODEL,
            "generated_at": datetime.now().isoformat(),
        }
        summaries.append(record)
        print(f"    ✔ 摘要生成成功")

    if summaries:
        try:
            conn = get_connection()
            upsert_xueqiu_summaries(conn, summaries)
            conn.commit()
            conn.close()
            print(f"\n[XUEQIU-AI] ✔ 已写入 {len(summaries)} 条摘要到 xueqiu_summaries")
        except Exception as e:
            print(f"\n[XUEQIU-AI] ❌ 写入 SQLite 失败: {e}")
            return []
    else:
        print(f"\n[XUEQIU-AI] ℹ 无新增摘要")

    return summaries


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse

    # 确保数据库表已创建
    from core.db import init_db
    init_db()

    parser = argparse.ArgumentParser(description="雪球大V AI 摘要")
    parser.add_argument("date", nargs="?", default=None, help="目标日期 YYYY-MM-DD，默认今天")
    args = parser.parse_args()

    batch_summarize(args.date)
