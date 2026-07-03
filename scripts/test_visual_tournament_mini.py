"""
AlphaRadar AI 看图 Tournament — 小规模 API 通路测试
=====================================================
只跑 1 组 4 只股票的 Tournament，快速验证 API 通路和 JSON 解析。
"""
import sys
import os
import json
import io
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
    md_path = Path(_PROJECT_ROOT) / "docs" / "AI看图_Tournament_Prompts_推荐.md"
    content = md_path.read_text(encoding="utf-8")
    start = content.find("## 一、小组赛 Prompt")
    next_section = content.find("\n## ", start + len("## 一、小组赛 Prompt"))
    section = content[start:next_section] if next_section != -1 else content[start:]
    code_start = section.find("```text")
    code_end = section.find("```", code_start + 7)
    return section[code_start + 7:code_end].strip()


def call_vlm(png_paths, prompt_text, timeout=120):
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
        "max_tokens": 800,
        "messages": [
            {"role": "system", "content": "你是一位专业的 A 股技术分析专家。"},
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

    print(f"[MINI TEST] model={QWEN_VL_MODEL}")
    print("生成 4 张模拟强势股图并调用 API...")

    png_paths = []
    for i, s in enumerate(stocks):
        p = render_stock_chart(s, seed=100 + i)
        png_paths.append(p)
        print(f"  {s['ts_code']} {s['name']}: {p.name} ({p.stat().st_size / 1024:.1f} KB)")

    prompt = load_prompt()
    result = call_vlm(png_paths, prompt, timeout=180)

    if result["error"]:
        print(f"\n[API ERROR] {result['error']}")
        return

    print(f"\n[API OK] 返回长度: {len(result['text'])}")
    print("--- AI 原始返回 ---")
    print(result["text"])

    # 简单 JSON 提取
    text = result["text"]
    if text.startswith("```"):
        lines = text.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        parsed = json.loads(text)
        print("\n--- 解析结果 ---")
        print(json.dumps(parsed, ensure_ascii=False, indent=2))
    except json.JSONDecodeError as e:
        print(f"\n[JSON PARSE ERROR] {e}")


if __name__ == "__main__":
    main()
