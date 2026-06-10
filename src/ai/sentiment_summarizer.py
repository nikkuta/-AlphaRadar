"""
AlphaRadar V3.0 — Agent D 私域情绪摘要员
==========================================

角色定位: **纯粹的信息降噪器**，不再是"裁判"。

V3.0 架构中 Agent D 被降维为摘要员:
  - 输入: 匹配到目标股票的飞书小作文全文
  - 输出: ≤50 字的逻辑提炼摘要
  - 不参与打分，不打分，不评级

设计理由 (来自白皮书):
  为避免大模型主观打分带来的"幻觉"，将 Agent D 降维为纯粹的信息降噪器。
  唯一的任务是:"用不超过50个字，提取这些小作文到底在吹什么逻辑。"
"""

import sys
import json
from pathlib import Path

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL

# ── 常量 ──────────────────────────────────────────────────────────────────────
SUMMARY_MAX_CHARS = 50       # 摘要字数上限
MAX_INPUT_CHARS = 2000       # 输入小作文合计最大字符数（截断保护）
API_TIMEOUT = 30             # 摘要 API 超时秒数
MAX_RETRIES = 1              # 摘要失败重试次数


def _call_deepseek_summary(prompt: str) -> str:
    """调用 DeepSeek API 做纯摘要（不做评分）。"""
    import urllib.request
    import urllib.error

    if not DEEPSEEK_API_KEY:
        return ""

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是 AlphaRadar 信息降噪器，仅做事实提炼，不做主观判断。严格按要求输出。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,   # 极低温度，追求一致性
        "max_tokens": 100,    # 摘要很短，100 tokens 足够
        "thinking": {"type": "disabled"},
    }).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            # 清理可能的引号包裹
            if len(content) > 2 and content[0] == '"' and content[-1] == '"':
                content = content[1:-1]
            return content
        except Exception as e:
            if attempt < MAX_RETRIES:
                continue
            return ""


def summarize_sentiment(
    matched_essays: list,
    stock_name: str = "",
) -> str:
    """将匹配到的飞书小作文发送给 DeepSeek，提取炒作逻辑摘要。

    Args:
        matched_essays: 匹配到的小作文列表 [{"content": str, ...}, ...]
        stock_name: 股票名称（用于 Prompt 上下文）

    Returns:
        ≤50 字的逻辑摘要，API 失败/无数据时返回空字符串
    """
    if not matched_essays or not DEEPSEEK_API_KEY:
        return ""

    # 拼接小作文内容
    essay_texts = []
    total_chars = 0
    for i, essay in enumerate(matched_essays, 1):
        content = essay.get("content", "") if isinstance(essay, dict) else str(essay)
        if total_chars + len(content) > MAX_INPUT_CHARS:
            # 截断最后一条
            remaining = MAX_INPUT_CHARS - total_chars
            if remaining > 50:
                essay_texts.append(f"[小作文{i}] {content[:remaining]}...")
            break
        essay_texts.append(f"[小作文{i}] {content}")
        total_chars += len(content)

    combined = "\n\n".join(essay_texts)

    stock_tag = f"关于 {stock_name} " if stock_name else ""

    prompt = f"""以下是{stock_tag}近期在私域调研群中被提及的小作文内容：

{combined}

请用不超过 {SUMMARY_MAX_CHARS} 个字，提取这些小作文到底在吹什么逻辑（核心炒作点）。
只返回摘要文本，不要任何前缀、后缀或解释。"""

    summary = _call_deepseek_summary(prompt)

    # 确保不超过 50 字
    if summary and len(summary) > SUMMARY_MAX_CHARS:
        summary = summary[:SUMMARY_MAX_CHARS]

    return summary


# ── 快速验证 ──────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    # 模拟测试
    test_essays = [
        {"content": "有研粉材的1.6T光模块超细锡粉已经送样英伟达，国内唯一卡位，放量在即。"},
        {"content": "调研纪要：有研粉材锡粉产能全球前三，AI光模块用超细粉门槛极高，仅此一家能做。"},
    ]
    print(f"测试输入: {len(test_essays)} 篇小作文")

    if DEEPSEEK_API_KEY:
        summary = summarize_sentiment(test_essays, "有研粉材")
        print(f"摘要结果: {summary}")
    else:
        print("(未配置 DEEPSEEK_API_KEY，跳过 API 调用)")
        print("Agent D 摘要示例: 1.6T光模块超细锡粉需求放量及国内唯一卡位优势")
