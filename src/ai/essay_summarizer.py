"""
AlphaRadar Daily Briefing Agent — 小作文分析 Agent（信息降噪器）
================================================================
设计文档：docs/Daily_Briefing_Agent_V2_改造设计_20260725.md 第 3 节

角色定位：纯粹的信息降噪器，不打分、不判断买卖点。
输入：当日（按真实发布时间 published_at 过滤）的全部飞书小作文。
输出：结构化摘要 JSON 存入 essay_daily_digest 表，供主 Agent 消费。

计数原则：提及条数不让 LLM 填数字，由它标注 source_indexes（条目编号），
代码用数组长度做最终 mention_count —— 计数权在代码，LLM 只做归类。

用法：
    python src/ai/essay_summarizer.py 20260724
    python src/ai/essay_summarizer.py 20260724 --dry   # 只打印不入库
"""
import sys
import json
import argparse
import urllib.request
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL  # noqa: E402
from core.db import get_connection, upsert_essay_digest, init_db  # noqa: E402

# ── 常量 ──────────────────────────────────────────────────────────────────────
API_TIMEOUT = 120
MAX_RETRIES = 1
MAX_ESSAY_CHARS = 400      # 每条小作文截取字符数
BATCH_SIZE = 50            # map-reduce 每批条数
BATCH_THRESHOLD = 150      # 超过此条数启用分批
MAX_THEMES = 15            # 主题数上限


# ═══════════════════════════════════════════════════════════════════════════════
#  数据读取
# ═══════════════════════════════════════════════════════════════════════════════

def get_today_essays(date: str) -> list:
    """读取当日发布的小作文。

    优先按 published_at（真实发布时间）属于当日过滤；
    published_at 为空的旧数据按 date 列兜底。
    """
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT essay_id, content, published_at FROM feishu_essays
            WHERE (published_at IS NOT NULL AND published_at != ''
                   AND substr(published_at, 1, 10) = ?)
               OR ((published_at IS NULL OR published_at = '') AND date = ?)
            ORDER BY published_at
            """,
            (f"{date[:4]}-{date[4:6]}-{date[6:]}", date),
        ).fetchall()
    finally:
        conn.close()
    return [{"essay_id": r[0], "content": r[1] or "", "published_at": r[2]} for r in rows]


# ═══════════════════════════════════════════════════════════════════════════════
#  DeepSeek 调用
# ═══════════════════════════════════════════════════════════════════════════════

def _call_deepseek_json(prompt: str, max_tokens: int = 3000) -> dict | None:
    """调用 DeepSeek，返回解析后的 JSON；失败返回 None。"""
    if not DEEPSEEK_API_KEY:
        print("[ESSAY] [WARN] 未配置 DEEPSEEK_API_KEY")
        return None

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是 AlphaRadar 信息降噪器，仅做事实提炼与归类，不做主观判断。严格按要求输出 JSON。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
    }).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            return json.loads(content)
        except Exception as e:
            print(f"[ESSAY] [WARN] DeepSeek 调用失败 (attempt {attempt}): {e}")
            if attempt < MAX_RETRIES:
                continue
            return None
    return None


# ═══════════════════════════════════════════════════════════════════════════════
#  Prompt
# ═══════════════════════════════════════════════════════════════════════════════

def _build_digest_prompt(date: str, essays: list, index_offset: int = 0) -> str:
    """构建小作文降噪 prompt。index_offset 用于分批时的编号偏移。"""
    lines = []
    for i, e in enumerate(essays, 1 + index_offset):
        lines.append(f"[{i}] {e['content'][:MAX_ESSAY_CHARS]}")
    essays_text = "\n".join(lines)

    return f"""你是 AlphaRadar 的小作文信息降噪器。当前分析日期是 {date}（{date[:4]} 年 {date[4:6]} 月 {date[6:]} 日）。
以下是 {date} 当天私域群发布的 {len(essays)} 条小作文，请做事实性归纳，不做任何投资判断。

【小作文列表】
{essays_text}

要求：
1. 归并同类内容，提取被反复讨论的主题或消息，按提及条数从多到少排序，最多 {MAX_THEMES} 个；
2. 每个主题标注：
   - theme：主题名称（板块名或事件名）
   - type：「板块」或「消息」。有对应行业/概念板块的填「板块」；一次性事件、传闻、个股新闻填「消息」
   - targets：涉及的个股或板块名称（数组）
   - representative：最能代表该主题的一条原文摘录（不超过 100 字，必须原文照抄，不得改写）
   - source_indexes：提及该主题的小作文编号数组（如 [1, 5, 12]）
3. 判断整体情绪：偏多 / 偏空 / 分化；
4. 输出严格 JSON，格式：
{{
  "themes": [{{"theme": "...", "type": "板块", "targets": ["..."], "representative": "...", "source_indexes": [1, 5]}}],
  "overall_sentiment": "分化"
}}
5. 禁止编造原文中不存在的主题；提及条数由系统根据 source_indexes 自动统计，你只需标对编号。"""


def _build_merge_prompt(date: str, batch_results: list) -> str:
    """分批模式下，合并各批提炼结果的 prompt。"""
    themes_text = json.dumps(batch_results, ensure_ascii=False, indent=2)
    return f"""你是 AlphaRadar 的小作文信息降噪器。当前分析日期是 {date}。
以下是 {date} 小作文分批提炼的主题列表（多批结果合在一起），请做最终归并。

【各批主题】
{themes_text}

要求：
1. 合并同名/同质主题，按提及条数从多到少排序，最多 {MAX_THEMES} 个；
2. 每个主题输出：theme、type（板块/消息）、targets、representative（选最有代表性的一条原文摘录）；
3. 判断整体情绪：偏多 / 偏空 / 分化；
4. 输出严格 JSON，格式：
{{
  "themes": [{{"theme": "...", "type": "板块", "targets": ["..."], "representative": "..."}}],
  "overall_sentiment": "分化"
}}"""


# ═══════════════════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════════════════

def run_essay_digest(date: str, dry_run: bool = False) -> dict | None:
    """生成当日小作文结构化摘要并入库。返回摘要 dict，失败返回 None。"""
    init_db()

    essays = get_today_essays(date)
    total = len(essays)
    print(f"\n[ESSAY] {date} 当日发布小作文: {total} 条")
    if total == 0:
        print("[ESSAY] 无数据，跳过")
        return None

    if total <= BATCH_THRESHOLD:
        # 单批模式
        prompt = _build_digest_prompt(date, essays)
        result = _call_deepseek_json(prompt)
        if result is None:
            return None
        themes = result.get("themes", [])
        # 代码复核计数：mention_count = len(source_indexes)
        for t in themes:
            t["mention_count"] = len(t.get("source_indexes", []))
        digest = {
            "themes": themes,
            "overall_sentiment": result.get("overall_sentiment", "分化"),
        }
    else:
        # map-reduce 分批模式
        batches = [essays[i:i + BATCH_SIZE] for i in range(0, total, BATCH_SIZE)]
        print(f"[ESSAY] 超过 {BATCH_THRESHOLD} 条，启用分批：{len(batches)} 批")
        batch_themes = []
        sentiments = []
        for bi, batch in enumerate(batches, 1):
            prompt = _build_digest_prompt(date, batch, index_offset=(bi - 1) * BATCH_SIZE)
            result = _call_deepseek_json(prompt)
            if result is None:
                print(f"[ESSAY] [WARN] 第 {bi} 批提炼失败，跳过")
                continue
            for t in result.get("themes", []):
                t["mention_count"] = len(t.get("source_indexes", []))
                batch_themes.append(t)
            if result.get("overall_sentiment"):
                sentiments.append(result["overall_sentiment"])

        if not batch_themes:
            return None

        # 合并：同名主题的 mention_count 由代码直接累加，LLM 只做归并和代表摘录
        merge_prompt = _build_merge_prompt(date, batch_themes)
        merged = _call_deepseek_json(merge_prompt)
        if merged is None:
            return None
        merged_themes = merged.get("themes", [])
        # 用批级计数按主题名累加，作为最终 mention_count
        count_by_theme = {}
        for t in batch_themes:
            count_by_theme[t.get("theme", "")] = count_by_theme.get(t.get("theme", ""), 0) + t.get("mention_count", 0)
        for t in merged_themes:
            t["mention_count"] = count_by_theme.get(t.get("theme", ""), 0)
        digest = {
            "themes": merged_themes,
            "overall_sentiment": merged.get("overall_sentiment", sentiments[0] if sentiments else "分化"),
        }

    digest_out = {
        "date": date,
        "total_essays": total,
        "themes": digest["themes"],
        "overall_sentiment": digest["overall_sentiment"],
    }

    print(f"[ESSAY] 主题数: {len(digest_out['themes'])} | 整体情绪: {digest_out['overall_sentiment']}")
    for t in digest_out["themes"][:5]:
        print(f"  - {t.get('theme')} ({t.get('type')}) 提及 {t.get('mention_count')} 条")

    if dry_run:
        print("[ESSAY] --dry 模式，未入库")
        return digest_out

    conn = get_connection()
    try:
        upsert_essay_digest(conn, {
            "date": date,
            "total_essays": total,
            "digest_json": json.dumps(digest_out, ensure_ascii=False),
            "model": DEEPSEEK_MODEL,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        conn.commit()
    finally:
        conn.close()
    print(f"[ESSAY] [OK] 已写入 essay_daily_digest: {date}")
    return digest_out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="小作文分析 Agent（信息降噪器）")
    parser.add_argument("date", nargs="?", default=datetime.now().strftime("%Y%m%d"),
                        help="交易日期 YYYYMMDD，默认今天")
    parser.add_argument("--dry", action="store_true", help="只打印不入库")
    args = parser.parse_args()

    run_essay_digest(args.date, dry_run=args.dry)
