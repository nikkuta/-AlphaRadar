"""
AlphaRadar AI 看图 Tournament — 小规模 v6 Prompt 测试
========================================================
使用 v6 Prompt：Markdown 表格 + 自然语言分析 + ===JSON=== 分隔符 + JSON ranking。

运行：
    python scripts/test_visual_tournament_mini.py
"""
import sys
import os
import json
import io
import re
import base64
import urllib.request
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd
from dotenv import load_dotenv

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
_SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

load_dotenv(Path(_PROJECT_ROOT) / "config" / ".env")

QWEN_API_KEY = os.getenv("QWEN_API_KEY", "").strip()
QWEN_BASE_URL = os.getenv("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1").strip()
QWEN_VL_MODEL = os.getenv("QWEN_VL_MODEL", "qwen3.7-plus").strip()

import types
mock_settings = types.SimpleNamespace(
    QWEN_API_KEY=QWEN_API_KEY, QWEN_BASE_URL=QWEN_BASE_URL, QWEN_VL_MODEL=QWEN_VL_MODEL,
    KIMI_API_KEY="", KIMI_BASE_URL="", KIMI_VL_MODEL="",
)
sys.modules["config.settings"] = mock_settings

from scripts.visual_scorer import render_chart, OUTPUT_DIR


def generate_fake_data(days=120, seed=42):
    rng = np.random.default_rng(seed)
    dates = pd.date_range(end=pd.Timestamp.today(), periods=days, freq="B")

    base = 100.0
    trend = np.linspace(0, 0.25, days)
    noise = rng.normal(0, 0.015, days)
    closes = base * np.exp(np.cumsum(trend / 100 + noise))

    opens, highs, lows = [], [], []
    for i, c in enumerate(closes):
        prev_c = closes[i - 1] if i > 0 else c
        open_p = prev_c * (1 + rng.normal(0, 0.005))
        close_p = c
        body = abs(close_p - open_p)
        high_p = max(open_p, close_p) + body * rng.uniform(0.1, 0.5)
        low_p = min(open_p, close_p) - body * rng.uniform(0.1, 0.5)
        opens.append(open_p)
        highs.append(high_p)
        lows.append(low_p)

    df = pd.DataFrame({
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "vol": rng.integers(2000000, 8000000, days).astype(float),
    }, index=dates)

    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
    df["ma10"] = df["close"].rolling(10, min_periods=1).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=1).mean()
    df["vol_ma5"] = df["vol"].rolling(5, min_periods=1).mean()

    last_date = df.index[-1]
    prev_date = df.index[-2]

    while df.loc[last_date, "ma20"] <= df.loc[prev_date, "ma20"]:
        df.loc[last_date, "close"] *= 1.01
        df["ma20"] = df["close"].rolling(20, min_periods=1).mean()

    if df.loc[last_date, "close"] <= df.loc[last_date, "ma20"]:
        df.loc[last_date, "close"] = df.loc[last_date, "ma20"] * 1.03

    high_100 = df["high"].iloc[-100:-1].max()
    df.loc[last_date, "close"] = high_100 * rng.uniform(1.02, 1.05)

    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
    df["ma10"] = df["close"].rolling(10, min_periods=1).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=1).mean()

    prev_close = df.loc[prev_date, "close"]
    target_pct = rng.uniform(3.0, 7.0)
    last_open = prev_close * (1 + rng.uniform(-0.005, 0.005))
    last_close = prev_close * (1 + target_pct / 100)
    body = last_close - last_open
    upper_shadow = body * rng.uniform(0.1, 0.6)
    lower_shadow = body * rng.uniform(0.05, 0.3)

    df.loc[last_date, "open"] = last_open
    df.loc[last_date, "close"] = last_close
    df.loc[last_date, "high"] = max(last_open, last_close) + upper_shadow
    df.loc[last_date, "low"] = min(last_open, last_close) - lower_shadow

    target_vol = df.loc[last_date, "vol_ma5"] * rng.uniform(1.3, 2.5)
    df.loc[last_date, "vol"] = max(target_vol, df.loc[last_date, "vol"] * 1.5)

    df["pct_chg"] = df["close"].pct_change() * 100
    df["pct_chg"].iloc[0] = 0.0
    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
    df["ma10"] = df["close"].rolling(10, min_periods=1).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=1).mean()
    df["vol_ma5"] = df["vol"].rolling(5, min_periods=1).mean()

    return df


def render_stock_chart(stock, seed):
    df = generate_fake_data(seed=seed)
    rs_df = pd.DataFrame({"rs": np.random.normal(0, 0.05, len(df))}, index=df.index)
    meta = {
        "ts_code": stock["ts_code"],
        "name": stock["name"],
        "pct_chg": df["pct_chg"].iloc[-1],
    }
    out_path = OUTPUT_DIR / f"_mini_{stock['ts_code']}.png"
    render_chart(df, rs_df, meta, out_path)
    return out_path


def load_prompt():
    # 临时使用用户提供的强化版 Prompt 测试
    return (
        "你是一位A股动量突破专家。以下 4 只股票来自不同行业，均为已创百日新高、均线多头、放量1.2-3倍MA5且实体>上影线的突破股日线图（含MA5/10/20、成交量、VMA5、量比、RS）。由于当日行业分布过于散落，现进行跨行业横向对比。你的唯一任务是：横向PK这4只标的的突破结构可靠性，禁止单独描述单只股票，所有分析必须服务于“找差异”与“排强弱”。请仅从以下维度进行对比评估：\n\n"
        "形态质量 ：对比经典结构（VCP/杯柄/平台/旗形）的完整度与秩序感；对比上涨段阳线饱满度与上影线克制程度；对比洗盘段K线实体/影线同步收缩梯度及振幅收窄的极致程度。\n"
        "量能结构 ：对比上涨红量柱的阶梯连贯性（拒绝单日脉冲）；对比回调绿量柱的断崖萎缩度（锁定筹码状态）；对比“快涨慢跌”量价关系的健康度差异。\n"
        "紧凑度 ：对比突破前波动率与成交量的双极值压缩状态；对比突破阳线贯穿均线密集区的干脆度与脱离速度。\n"
        "RS动量 ：对比RS曲线≥1.0的持续走强斜率；对比突破时RS加速上行与价格/量能的共振强度。\n\n"
        "任务：选出形态质量最好的 1 只直接晋级，第 2 好的 1 只作为待定，其余 2 只淘汰。\n\n"
        "请严格输出以下 JSON 格式：\n\n"
        "{\n"
        "  \"ranking\": [\n"
        "    {\"rank\": 1, \"ts_code\": \"代码1\", \"name\": \"名称1\"},\n"
        "    {\"rank\": 2, \"ts_code\": \"代码2\", \"name\": \"名称2\"},\n"
        "    {\"rank\": 3, \"ts_code\": \"代码3\", \"name\": \"名称3\"},\n"
        "    {\"rank\": 4, \"ts_code\": \"代码4\", \"name\": \"名称4\"}\n"
        "  ],\n"
        "  \"winner_reason\": \"第1名最核心优势\",\n"
        "  \"runner_up_reason\": \"第2名最核心优势\",\n"
        "  \"eliminated_reasons\": [\n"
        "    {\"rank\": 3, \"reason\": \"第3名淘汰原因\"},\n"
        "    {\"rank\": 4, \"reason\": \"第4名淘汰原因\"}\n"
        "  ]\n"
        "}\n\n"
        "约束：\n"
        "1. 严格排名 1/2/3/4，不允许并列。\n"
        "2. 只基于图中可见的技术信息，不要考虑基本面。\n"
        "3. 即使 4 只都一般，也必须排出相对强弱。\n"
        "4. 不受行业差异、股票代码、名称影响，仅以形态质量为依据。\n"
        "5. 禁止脱离横向PK去单独论证某只股票“有没有”某特征，所有理由必须是基于对比得出的“谁更优/谁更差”。"
    )


def call_vlm(png_paths, prompt_text, timeout=180):
    if not QWEN_API_KEY:
        raise EnvironmentError("QWEN_API_KEY 为空")

    content = [{"type": "text", "text": prompt_text}]
    for p in png_paths:
        with open(p, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("utf-8")
        content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

    payload = json.dumps({
        "model": QWEN_VL_MODEL,
        "temperature": 0,
        "max_tokens": 2000,
        "messages": [
            {"role": "system", "content": "You must output valid JSON only. No markdown code blocks, no explanations outside JSON."},
            {"role": "user", "content": content}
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


def parse_mixed_output(text):
    """解析混合格式：Markdown + ===JSON=== + JSON。"""
    if "===JSON===" in text:
        parts = text.split("===JSON===", 1)
        analysis_text = parts[0].strip()
        json_text = parts[1].strip()
    else:
        # 没有分隔符，尝试从文本中提取 JSON
        analysis_text = text
        json_text = text

    # 去掉 markdown 代码块
    if json_text.startswith("```"):
        lines = json_text.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        json_text = "\n".join(lines).strip()

    try:
        parsed = json.loads(json_text)
    except json.JSONDecodeError:
        # 尝试找第一个 { 和最后一个 }
        start = json_text.find("{")
        end = json_text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                parsed = json.loads(json_text[start:end + 1])
            except json.JSONDecodeError:
                parsed = None
        else:
            parsed = None

    return analysis_text, parsed


def main():
    if not QWEN_API_KEY:
        print("[ERROR] QWEN_API_KEY 未配置")
        sys.exit(1)

    stocks = [
        {"ts_code": "002371.SZ", "name": "北方华创", "industry": "半导体"},
        {"ts_code": "603986.SH", "name": "兆易创新", "industry": "半导体"},
        {"ts_code": "300782.SZ", "name": "卓胜微", "industry": "半导体"},
        {"ts_code": "688012.SH", "name": "中微公司", "industry": "半导体"},
    ]

    print(f"[MINI v6 TEST] model={QWEN_VL_MODEL}")
    print("生成 4 张模拟强势股图...")

    png_paths = []
    for i, s in enumerate(stocks):
        p = render_stock_chart(s, seed=100 + i)
        png_paths.append(p)
        print(f"  {s['ts_code']} {s['name']}: {p.name} ({p.stat().st_size / 1024:.1f} KB)")

    base_prompt = load_prompt()
    prompt_text = base_prompt.replace("{N}", "4")

    print("\n调用 AI 分析中...")
    result = call_vlm(png_paths, prompt_text, timeout=240)
    if result["error"]:
        print(f"[API ERROR] {result['error']}")
        sys.exit(1)

    _, parsed = parse_mixed_output(result["text"])

    print("\n" + "=" * 70)
    print("AI 原始返回：")
    print("=" * 70)
    print(result["text"])

    print("\n" + "=" * 70)
    print("解析出的 JSON ranking：")
    print("=" * 70)
    if parsed:
        print(json.dumps(parsed, ensure_ascii=False, indent=2))
        print("\n最终排名：")
        for r in parsed.get("ranking", []):
            print(f"  {r['rank']}. {r['ts_code']} {r['name']}")
    else:
        print("[JSON PARSE FAIL]")


if __name__ == "__main__":
    main()
