"""
单图分析脚本：用 Tournament Prompt 的评估维度分析一张 K 线图。

用法：
    python scripts/analyze_single_chart.py exports/visual_scorer/single_chart.png
"""
import sys
import os
import json
import io
import base64
import urllib.request
from pathlib import Path
from dotenv import load_dotenv

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

load_dotenv(Path(_PROJECT_ROOT) / "config" / ".env")

QWEN_API_KEY = os.getenv("QWEN_API_KEY", "").strip()
QWEN_BASE_URL = os.getenv("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1").strip()
QWEN_VL_MODEL = os.getenv("QWEN_VL_MODEL", "qwen3.7-plus").strip()


def load_prompt():
    md_path = Path(_PROJECT_ROOT) / "docs" / "AI看图_Tournament_Prompts_推荐.md"
    content = md_path.read_text(encoding="utf-8")
    start = content.find("## 一、小组赛 Prompt")
    next_section = content.find("\n## ", start + len("## 一、小组赛 Prompt"))
    section = content[start:next_section] if next_section != -1 else content[start:]
    code_start = section.find("```text")
    code_end = section.find("```", code_start + 7)
    base = section[code_start + 7:code_end].strip()

    # 改成单图分析任务
    prompt = base.replace(
        "下面提供 4 只股票最近 120 个交易日的日线图",
        "下面提供 1 只股票最近 120 个交易日的日线图"
    )
    prompt = prompt.replace(
        "任务：从这 4 只股票中选出形态质量最好、最可能在未来 5~10 个交易日继续上涨的 2 只（第 1 名直接晋级，第 2 名待定），其余 2 只淘汰。",
        "任务：请单独分析这只股票的形态质量，判断它是否符合强势股突破特征，并评估未来 5~10 个交易日继续上涨的概率。"
    )
    prompt = prompt.replace(
        "请严格输出以下 JSON 格式：",
        "请严格输出以下 JSON 格式（不要 ranking，改为分析结论）："
    )

    # 替换 ranking 示例为单图分析格式
    analysis_example = """"analysis": {
    "score": "A/B/C/D 综合评级",
    "breakout_quality": "突破/形态质量评价",
    "volume_analysis": "量能结构评价",
    "compactness": "紧凑度评价",
    "momentum": "动量/RS评价",
    "risks": "主要风险点",
    "verdict": "是否符合强势股突破特征及理由"
  }"""
    import re
    prompt = re.sub(r'"ranking":\s*\[.*?\]', analysis_example, prompt, flags=re.DOTALL)
    prompt = re.sub(r'"winner_reason":.*?,', '', prompt, flags=re.DOTALL)
    prompt = re.sub(r'"runner_up_reason":.*?,', '', prompt, flags=re.DOTALL)
    prompt = re.sub(r'"eliminated_reasons":\s*\[.*?\]', '', prompt, flags=re.DOTALL)

    return prompt


def call_vlm(image_path, prompt_text, timeout=180):
    if not QWEN_API_KEY:
        raise EnvironmentError("QWEN_API_KEY 为空")

    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("utf-8")

    payload = json.dumps({
        "model": QWEN_VL_MODEL,
        "temperature": 0,
        "max_tokens": 1200,
        "messages": [
            {"role": "system", "content": "你是一位专业的 A 股技术分析专家。"},
            {"role": "user", "content": [
                {"type": "text", "text": prompt_text},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
            ]}
        ]
    }, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(
        f"{QWEN_BASE_URL}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {QWEN_API_KEY}"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return {"text": body["choices"][0]["message"]["content"].strip(), "error": None}
    except Exception as e:
        return {"text": "", "error": str(e)}


def main():
    if len(sys.argv) < 2:
        print("用法: python scripts/analyze_single_chart.py <图片路径>")
        sys.exit(1)

    image_path = Path(sys.argv[1])
    if not image_path.exists():
        print(f"[ERROR] 图片不存在: {image_path}")
        sys.exit(1)

    prompt = load_prompt()
    print(f"[SINGLE CHART ANALYSIS] model={QWEN_VL_MODEL}")
    print(f"图片: {image_path} ({image_path.stat().st_size / 1024:.1f} KB)")
    print("调用 AI 分析中，请等待...\n")

    result = call_vlm(str(image_path), prompt, timeout=180)
    if result["error"]:
        print(f"[API ERROR] {result['error']}")
        sys.exit(1)

    print("=" * 70)
    print("AI 原始返回：")
    print("=" * 70)
    print(result["text"])


if __name__ == "__main__":
    main()
