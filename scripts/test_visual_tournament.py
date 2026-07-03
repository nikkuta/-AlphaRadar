"""
AlphaRadar AI 看图 Tournament — 真实 API 通路测试脚本
========================================================
目的：在不依赖 Tushare/数据库的前提下，用模拟 K 线数据 + 真实 render_chart()
      生成 PNG，调用 Qwen-VL API，验证 tournament 分组/排名/复活赛流程。

运行：
    python scripts/test_visual_tournament.py
    python scripts/test_visual_tournament.py 20260703

前置：
    1. 在 config/.env 中填入 QWEN_API_KEY
    2. 确保 QWEN_VL_MODEL 设置正确（默认 qwen3.7-plus）
"""
import sys
import os
import json
import random
import io
import re
import base64
import urllib.request
from collections import defaultdict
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

# 强制 stdout 使用 UTF-8，避免 Git Bash 中文乱码
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

# 加载 .env
load_dotenv(Path(_PROJECT_ROOT) / "config" / ".env")

QWEN_API_KEY = os.getenv("QWEN_API_KEY", "").strip()
QWEN_BASE_URL = os.getenv("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1").strip()
QWEN_VL_MODEL = os.getenv("QWEN_VL_MODEL", "qwen3.7-plus").strip()

# 复用项目 render_chart，但 mock config.settings 避免 require TUSHARE_TOKEN
import types
mock_settings = types.SimpleNamespace(
    QWEN_API_KEY=QWEN_API_KEY, QWEN_BASE_URL=QWEN_BASE_URL, QWEN_VL_MODEL=QWEN_VL_MODEL,
    KIMI_API_KEY="", KIMI_BASE_URL="", KIMI_VL_MODEL="",
)
sys.modules["config.settings"] = mock_settings

from scripts.visual_scorer import render_chart, OUTPUT_DIR


# ═════════════════════════════════════════════════════════════════════════════
#  Prompt 加载
# ═════════════════════════════════════════════════════════════════════════════

PROMPT_DIR = Path(_PROJECT_ROOT) / "docs"


def load_prompt(name: str) -> str:
    """从 docs/AI看图_Tournament_Prompts_推荐.md 提取对应 Prompt。"""
    md_path = PROMPT_DIR / "AI看图_Tournament_Prompts_推荐.md"
    if not md_path.exists():
        raise FileNotFoundError(f"找不到 Prompt 文件: {md_path}")

    content = md_path.read_text(encoding="utf-8")
    markers = {
        "group": "## 一、小组赛 Prompt",
        "rescue": "## 二、复活赛 Prompt",
        "free": "## 三、自由赛 Prompt",
    }
    start = content.find(markers[name])
    if start == -1:
        raise ValueError(f"找不到 Prompt 段落: {name}")

    next_section = content.find("\n## ", start + len(markers[name]))
    section = content[start:next_section] if next_section != -1 else content[start:]

    code_start = section.find("```text")
    code_end = section.find("```", code_start + 7)
    if code_start == -1 or code_end == -1:
        raise ValueError(f"Prompt 段落 {name} 格式不正确")

    return section[code_start + 7:code_end].strip()


def _task_for_group(n: int) -> str:
    """根据小组人数生成任务描述。"""
    if n == 4:
        return "选出形态质量最好的 1 只直接晋级，第 2 好的 1 只作为待定，其余 2 只淘汰。"
    elif n == 3:
        return "选出形态质量最好的 1 只直接晋级，第 2 好的 1 只作为待定，最后 1 只淘汰。"
    elif n == 2:
        return "选出形态质量最好的 1 只直接晋级，另 1 只作为待定。"
    else:
        return f"选出形态质量最好的 1 只直接晋级，其余 {n-1} 只按相对强弱排名。"


def build_prompt(members, base_prompt):
    """根据组内实际股票数量，替换 {N} 和 {TASK} 占位符。"""
    n = len(members)
    prompt = base_prompt.replace("{N}", str(n)).replace("{TASK}", _task_for_group(n))
    return prompt


# ═════════════════════════════════════════════════════════════════════════════
#  模拟数据与 Tournament 核心逻辑
# ═════════════════════════════════════════════════════════════════════════════

MOCK_CANDIDATES = [
    {"ts_code": "002371.SZ", "name": "北方华创", "industry": "半导体"},
    {"ts_code": "603986.SH", "name": "兆易创新", "industry": "半导体"},
    {"ts_code": "300782.SZ", "name": "卓胜微", "industry": "半导体"},
    {"ts_code": "688012.SH", "name": "中微公司", "industry": "半导体"},
    {"ts_code": "600276.SH", "name": "恒瑞医药", "industry": "医药"},
    {"ts_code": "300760.SZ", "name": "迈瑞医疗", "industry": "医药"},
    {"ts_code": "603259.SH", "name": "药明康德", "industry": "医药"},
    {"ts_code": "688235.SH", "name": "百济神州", "industry": "医药"},
    {"ts_code": "000858.SZ", "name": "五粮液", "industry": "白酒"},
    {"ts_code": "600519.SH", "name": "贵州茅台", "industry": "白酒"},
    {"ts_code": "000568.SZ", "name": "泸州老窖", "industry": "白酒"},
    {"ts_code": "600036.SH", "name": "招商银行", "industry": "银行"},
    {"ts_code": "000001.SZ", "name": "平安银行", "industry": "银行"},
    {"ts_code": "002594.SZ", "name": "比亚迪", "industry": "汽车"},
    {"ts_code": "601127.SH", "name": "赛力斯", "industry": "汽车"},
    {"ts_code": "300750.SZ", "name": "宁德时代", "industry": "电池"},
]


def generate_fake_data(days=120, seed=42):
    """生成模拟强势股 K 线，符合 MomentumCoarseFilter 筛选条件：
    - MA20 向上，收盘价在 MA20 上方
    - 最后一日创近 100 日新高（前一日未创新高）
    - 最后一日大阳线：涨幅 3%~7%，实体 > 上影线
    - 最后一日放量：vol >= 1.2 * vol_ma5
    - 整体呈现上升趋势和多头排列
    """
    rng = np.random.default_rng(seed)
    dates = pd.date_range(end=pd.Timestamp.today(), periods=days, freq="B")

    # 生成基础上升趋势（斜率 0.1%~0.3%/天）+ 随机波动
    base = 100.0
    trend = np.linspace(0, 0.25, days)  # 120 天约 30% 涨幅
    noise = rng.normal(0, 0.015, days)
    closes = base * np.exp(np.cumsum(trend / 100 + noise))

    # 生成 OHLC
    opens = []
    highs = []
    lows = []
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

    # 计算指标
    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
    df["ma10"] = df["close"].rolling(10, min_periods=1).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=1).mean()
    df["vol_ma5"] = df["vol"].rolling(5, min_periods=1).mean()

    # 调整最后一日，使其符合强势股突破特征
    last_date = df.index[-1]
    prev_date = df.index[-2]

    # 1. 确保 MA20 向上
    while df.loc[last_date, "ma20"] <= df.loc[prev_date, "ma20"]:
        df.loc[last_date, "close"] *= 1.01
        df["ma20"] = df["close"].rolling(20, min_periods=1).mean()

    # 2. 确保收盘价在 MA20 上方
    if df.loc[last_date, "close"] <= df.loc[last_date, "ma20"]:
        df.loc[last_date, "close"] = df.loc[last_date, "ma20"] * 1.03

    # 3. 确保最后一日创 100 日新高，且前一日未创新高
    high_100 = df["high"].iloc[-100:-1].max()
    target_close = high_100 * rng.uniform(1.02, 1.05)
    df.loc[last_date, "close"] = target_close

    # 重新计算最后几日的均线
    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
    df["ma10"] = df["close"].rolling(10, min_periods=1).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=1).mean()

    # 4. 生成大阳线：涨幅 3%~7%，实体 > 上影线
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

    # 5. 确保放量：vol >= 1.2 * vol_ma5
    target_vol = df.loc[last_date, "vol_ma5"] * rng.uniform(1.3, 2.5)
    df.loc[last_date, "vol"] = max(target_vol, df.loc[last_date, "vol"] * 1.5)
    df["vol_ma5"] = df["vol"].rolling(5, min_periods=1).mean()

    # 计算 pct_chg
    df["pct_chg"] = df["close"].pct_change() * 100
    df["pct_chg"].iloc[0] = 0.0

    # 重新计算一次所有均线和量能指标
    df["ma5"] = df["close"].rolling(5, min_periods=1).mean()
    df["ma10"] = df["close"].rolling(10, min_periods=1).mean()
    df["ma20"] = df["close"].rolling(20, min_periods=1).mean()
    df["vol_ma5"] = df["vol"].rolling(5, min_periods=1).mean()

    return df


def group_candidates(candidates, date_str, group_size=4):
    random.seed(int(date_str))

    buckets = defaultdict(list)
    for stock in candidates:
        industry = stock.get("industry") or "未知"
        buckets[industry].append(stock)

    mixed = []
    final_buckets = defaultdict(list)
    for industry, stocks in buckets.items():
        if len(stocks) == 1:
            mixed.extend(stocks)
        else:
            final_buckets[industry] = stocks
    if mixed:
        final_buckets["混合"] = mixed

    for stocks in final_buckets.values():
        random.shuffle(stocks)

    groups = []
    for industry, stocks in final_buckets.items():
        for i in range(0, len(stocks), group_size):
            group = stocks[i:i + group_size]
            if len(group) >= 2:
                groups.append({
                    "group_id": f"{industry}_{i // group_size + 1}",
                    "industry": industry,
                    "members": group,
                })
    return groups


def get_leftover_candidates(candidates, groups):
    grouped_codes = {s["ts_code"] for g in groups for s in g["members"]}
    return [s for s in candidates if s["ts_code"] not in grouped_codes]


def render_stock_chart(stock, date_str, seed):
    """为单只股票生成图表，返回图片路径。"""
    df = generate_fake_data(seed=seed)
    rs_df = pd.DataFrame({"rs": np.random.normal(0, 0.05, len(df))}, index=df.index)
    meta = {
        "ts_code": stock["ts_code"],
        "name": stock["name"],
        "pct_chg": df["pct_chg"].iloc[-1],
    }
    out_path = OUTPUT_DIR / f"_test_{stock['ts_code']}_{date_str}.png"
    render_chart(df, rs_df, meta, out_path)
    return out_path


# ═════════════════════════════════════════════════════════════════════════════
#  VLM API 调用
# ═════════════════════════════════════════════════════════════════════════════

SYSTEM_PROMPT = "You must output valid JSON only. No markdown code blocks, no explanations outside JSON."


def call_vlm(group_members, png_paths, prompt_text, max_tokens=1200, timeout=120):
    """调用 Qwen-VL，传入一组图片和 Prompt。"""
    if not QWEN_API_KEY:
        raise EnvironmentError("QWEN_API_KEY 为空，请在 config/.env 中配置")

    content = [{"type": "text", "text": prompt_text}]
    for p in png_paths:
        with open(p, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("utf-8")
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{b64}"}
        })

    payload = json.dumps({
        "model": QWEN_VL_MODEL,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content}
        ]
    }, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(
        f"{QWEN_BASE_URL}/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {QWEN_API_KEY}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = body["choices"][0]["message"]["content"].strip()
        return {"text": text, "error": None}
    except Exception as e:
        return {"text": "", "error": str(e)}


def extract_json(text):
    """从 AI 返回文本中提取 JSON。"""
    # 去掉 markdown 代码块标记
    text = text.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 尝试找第一个 { 和最后一个 }
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    return None


def ai_rank_group(group_members, date_str, base_prompt, round_name="小组赛", group_id="rescue"):
    """为一组股票生成图片，调用 VLM，返回排名。"""
    n = len(group_members)
    prompt_text = build_prompt(group_members, base_prompt)

    print(f"\n  [{round_name}] {group_id} 生成 {n} 张图并调用 {QWEN_VL_MODEL} ...")
    png_paths = []
    for i, stock in enumerate(group_members):
        seed = int(date_str) + hash(stock["ts_code"]) % 10000
        p = render_stock_chart(stock, date_str, seed)
        png_paths.append(p)
        print(f"    → {stock['ts_code']} {stock['name']}: {p.name} ({p.stat().st_size / 1024:.1f} KB)")

    # 重试 3 次：正常 → 120s → 180s
    result = {"text": "", "error": "未请求"}
    for attempt in range(1, 4):
        timeout = 120 if attempt == 1 else 180
        print(f"    第 {attempt} 次请求 (timeout={timeout}s) ...")
        result = call_vlm(group_members, png_paths, prompt_text, timeout=timeout)
        if not result["error"]:
            break
        print(f"    API ERROR (attempt {attempt}): {result['error'][:120]}")
        if "timed out" not in result["error"].lower() and "timeout" not in result["error"].lower():
            break  # 非超时错误不重试

    if result["error"]:
        print(f"    最终失败: {result['error'][:120]}")
        return None

    parsed = extract_json(result["text"])
    if parsed is None:
        print(f"    JSON PARSE FAIL: {result['text'][:200]}")
        return None

    # 过滤无效排名：ts_code 必须是本组成员，且 rank 有效
    valid_codes = {s["ts_code"] for s in group_members}
    ranking = [
        r for r in parsed.get("ranking", [])
        if isinstance(r, dict)
        and r.get("ts_code") in valid_codes
        and isinstance(r.get("rank"), int)
        and 1 <= r["rank"] <= n
    ]

    # 去重：同一 rank 只保留第一个
    seen_ranks = set()
    unique_ranking = []
    for r in ranking:
        if r["rank"] not in seen_ranks:
            seen_ranks.add(r["rank"])
            unique_ranking.append(r)
    ranking = unique_ranking

    # 如果有效排名不足一半，认为失败
    if len(ranking) < max(2, n // 2 + 1):
        print(f"    有效排名不足: {len(ranking)}/{n}，返回: {json.dumps(parsed, ensure_ascii=False)[:200]}")
        return None

    # 补齐缺失排名（如果 AI 漏了某只）
    missing_codes = valid_codes - {r["ts_code"] for r in ranking}
    available_ranks = [i for i in range(1, n + 1) if i not in seen_ranks]
    for code, rank in zip(sorted(missing_codes), available_ranks):
        stock = next(s for s in group_members if s["ts_code"] == code)
        ranking.append({"rank": rank, "ts_code": code, "name": stock["name"]})
        seen_ranks.add(rank)

    parsed["ranking"] = sorted(ranking, key=lambda x: x["rank"])
    print(f"    AI 返回: {json.dumps(parsed, ensure_ascii=False)[:200]}...")
    return parsed


# ═════════════════════════════════════════════════════════════════════════════
#  Tournament 流程
# ═════════════════════════════════════════════════════════════════════════════

def run_group_stage(groups, date_str, prompt_text):
    results = {"A": [], "B": [], "C": [], "rounds": []}

    for group in groups:
        members = group["members"]
        parsed = ai_rank_group(members, date_str, prompt_text, "小组赛", group["group_id"])
        if parsed is None:
            print(f"    本组解析失败，全部标记为 error")
            continue

        ranking = parsed.get("ranking", [])
        n = len(members)
        if n == 4:
            tier_map = {1: "A", 2: "B", 3: "C", 4: "C"}
        elif n == 3:
            tier_map = {1: "A", 2: "B", 3: "C"}
        elif n == 2:
            tier_map = {1: "A", 2: "B"}
        else:
            continue

        round_result = {
            "round": 1,
            "group_id": group["group_id"],
            "industry": group["industry"],
            "members": [s["ts_code"] for s in members],
            "ranking": ranking,
            "tier_assignment": {r["ts_code"]: tier_map[r["rank"]] for r in ranking if "rank" in r},
        }
        results["rounds"].append(round_result)

        for r in ranking:
            if "rank" not in r or "ts_code" not in r:
                continue
            tier = tier_map.get(r["rank"])
            if tier:
                stock = next((s for s in members if s["ts_code"] == r["ts_code"]), None)
                if stock:
                    results[tier].append({**stock, "rank": r["rank"], "group_id": group["group_id"]})

    return results


def run_resurrection(b_stocks, date_str, prompt_text):
    if len(b_stocks) <= 1:
        return {"B+": [], "B": b_stocks, "rounds": []}

    random.seed(int(date_str) + 1)
    shuffled = b_stocks.copy()
    random.shuffle(shuffled)

    groups = []
    for i in range(0, len(shuffled), 4):
        group = shuffled[i:i + 4]
        if len(group) >= 2:
            for s in group:
                s["group_id"] = f"resurrection_{i // 4 + 1}"
            groups.append(group)

    leftover = [s for s in shuffled if s["ts_code"] not in {m["ts_code"] for g in groups for m in g}]
    results = {"B+": [], "B": leftover.copy(), "rounds": []}

    for group in groups:
        parsed = ai_rank_group(group, date_str, prompt_text, "复活赛", group[0]["group_id"])
        if parsed is None:
            continue

        ranking = parsed.get("ranking", [])
        promoted = parsed.get("promoted", [])

        round_result = {
            "round": 2,
            "group_id": group[0]["group_id"],
            "members": [s["ts_code"] for s in group],
            "ranking": ranking,
            "promoted": promoted,
            "comparison_table": parsed.get("comparison_table", []),
            "visual_analysis": parsed.get("visual_analysis", ""),
            "reason": parsed.get("reason", ""),
        }
        results["rounds"].append(round_result)

        for r in ranking:
            if "ts_code" not in r:
                continue
            stock = next((s for s in group if s["ts_code"] == r["ts_code"]), None)
            if stock:
                if r["ts_code"] in promoted:
                    results["B+"].append({**stock, "rank": r.get("rank"), "group_id": group[0]["group_id"]})
                else:
                    results["B"].append({**stock, "rank": r.get("rank"), "group_id": group[0]["group_id"]})

    return results


def run_tournament(candidates, date_str):
    group_prompt = load_prompt("group")
    rescue_prompt = load_prompt("rescue")

    groups = group_candidates(candidates, date_str)
    leftover = get_leftover_candidates(candidates, groups)
    group_results = run_group_stage(groups, date_str, group_prompt)

    # 落单股票直接标 B
    for stock in leftover:
        group_results["B"].append({**stock, "rank": None, "group_id": "leftover"})

    rescue_results = run_resurrection(group_results["B"], date_str, rescue_prompt)

    final = {
        "A": group_results["A"],
        "B+": rescue_results["B+"],
        "B": rescue_results["B"],
        "C": group_results["C"],
    }

    rank = 1
    ranked_list = []
    for tier in ["A", "B+", "B", "C"]:
        for stock in final[tier]:
            ranked_list.append({**stock, "tier": tier, "visual_rank": rank})
            rank += 1

    return {
        "date": date_str,
        "total_candidates": len(candidates),
        "groups_count": len(groups),
        "rescue_groups_count": len(rescue_results["rounds"]),
        "tier_counts": {k: len(v) for k, v in final.items()},
        "rounds": group_results["rounds"] + rescue_results["rounds"],
        "ranked": ranked_list,
    }


# ═════════════════════════════════════════════════════════════════════════════
#  主函数
# ═════════════════════════════════════════════════════════════════════════════

def main():
    if not QWEN_API_KEY:
        print("[ERROR] QWEN_API_KEY 未配置。请在 config/.env 中填入 QWEN_API_KEY 后再运行。")
        sys.exit(1)

    date_arg = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y%m%d")
    print(f"[TOURNAMENT API TEST] date={date_arg} | model={QWEN_VL_MODEL}")
    print("=" * 70)
    print("注意：本测试使用模拟 K 线数据，仅验证 API 通路和 tournament 流程。")
    print("      图片不代表真实走势。\n")

    result = run_tournament(MOCK_CANDIDATES, date_arg)

    print("\n" + "=" * 70)
    print(f"总候选: {result['total_candidates']} 只")
    print(f"小组赛: {result['groups_count']} 组")
    print(f"复活赛: {result['rescue_groups_count']} 组")
    print(f"层级分布: {result['tier_counts']}")

    print("\n--- 最终排名 ---")
    for s in result["ranked"]:
        print(f"  {s['visual_rank']:2d}. [{s['tier']}] {s['ts_code']} {s['name']}")

    out_dir = Path(_PROJECT_ROOT) / "cache"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"test_tournament_{date_arg}.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\n[OK] 结果已保存: {out_file}")


if __name__ == "__main__":
    main()
