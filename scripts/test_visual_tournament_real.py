"""
AlphaRadar AI 看图 Tournament — 真实数据测试脚本
=================================================
对指定交易日的真实 signals 运行 4-2 Tournament，调用真实 Qwen-VL API。

运行：
    python scripts/test_visual_tournament_real.py 20260701
"""
import sys
import os
import json
import io
import re
import base64
import sqlite3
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

# Mock config.settings so visual_scorer can import without requiring all env vars
import types
mock_settings = types.SimpleNamespace(
    QWEN_API_KEY=QWEN_API_KEY, QWEN_BASE_URL=QWEN_BASE_URL, QWEN_VL_MODEL=QWEN_VL_MODEL,
    KIMI_API_KEY="", KIMI_BASE_URL="", KIMI_VL_MODEL="",
)
sys.modules["config.settings"] = mock_settings

from scripts.visual_scorer import fetch_chart_data, render_chart, OUTPUT_DIR

DB_PATH = Path(_PROJECT_ROOT) / "cache" / "alpha_radar.db"
PROMPT_PATH = Path(_PROJECT_ROOT) / "docs" / "AI看图_Tournament_Prompts_推荐.md"


def load_prompt(name: str) -> str:
    """从 docs/AI看图_Tournament_Prompts_推荐.md 提取对应 Prompt。"""
    if not PROMPT_PATH.exists():
        raise FileNotFoundError(f"找不到 Prompt 文件: {PROMPT_PATH}")

    content = PROMPT_PATH.read_text(encoding="utf-8")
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
    if n == 4:
        return "选出形态质量最好的 1 只直接晋级（A级），第 2 好的 1 只进入复活赛（B级），其余 2 只淘汰（C级）。"
    elif n == 3:
        return "选出形态质量最好的 1 只直接晋级（A级），第 2 好的 1 只进入复活赛（B级），最后 1 只淘汰（C级）。"
    elif n == 2:
        return "选出形态质量最好的 1 只直接晋级（A级），另 1 只进入复活赛（B级）。"
    else:
        return f"选出形态质量最好的 1 只直接晋级（A级），其余按相对强弱排名。"


def build_prompt(members, base_prompt):
    n = len(members)
    prompt = base_prompt.replace("{N}", str(n)).replace("{TASK}", _task_for_group(n))
    return prompt


def load_signals(date_str: str):
    """从 SQLite 加载指定日期的 signals。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT ts_code, name, industry, pct_chg, amount, vol_ratio, is_limit_up FROM signals WHERE date = ? ORDER BY ts_code",
        (date_str,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def calculate_seed_score(sig: dict) -> float:
    """用于蛇形分组的种子分。仅决定分组，不决定最终排名。"""
    pct = sig.get("pct_chg") or 0
    vol_ratio = sig.get("vol_ratio") or 0
    amount = sig.get("amount") or 0
    limit_up = 30 if sig.get("is_limit_up") else 0
    # amount 做简单对数压缩，避免过大主导
    amount_score = min(np.log1p(amount / 1e6) * 10, 50)
    return pct * 0.4 + vol_ratio * 10 + amount_score * 0.3 + limit_up * 0.3


def render_real_chart(sig: dict, date_str: str) -> Path:
    """用真实 K 线数据渲染图表。"""
    conn = sqlite3.connect(DB_PATH)
    df, rs_df = fetch_chart_data(conn, sig["ts_code"], date_str, lookback=120)
    conn.close()

    if df.empty:
        raise ValueError(f"{sig['ts_code']} 没有 K 线数据")

    meta = {
        "ts_code": sig["ts_code"],
        "name": sig["name"],
        "date": date_str,
        "pct_chg": sig.get("pct_chg", 0) or 0,
    }

    out_path = OUTPUT_DIR / f"_real_{sig['ts_code']}_{date_str}.png"
    render_chart(df, rs_df, meta, out_path)
    return out_path


def group_candidates(candidates, group_size=4):
    """按种子分排序后蛇形分组，避免死亡之组。"""
    scored = [(calculate_seed_score(c), c) for c in candidates]
    scored.sort(key=lambda x: x[0], reverse=True)
    ranked = [s[1] for s in scored]

    groups = []
    n = len(ranked)
    num_full_groups = n // group_size
    remainder = n % group_size

    # 完整 4 人组
    idx = 0
    for _ in range(num_full_groups):
        groups.append(ranked[idx:idx + group_size])
        idx += group_size

    # 余数单独成组
    if remainder > 0:
        groups.append(ranked[idx:])

    # 给 group 编号
    for i, g in enumerate(groups):
        for s in g:
            s["group_id"] = f"G{i+1}"

    return groups


def call_vlm(png_paths, prompt_text, timeout=240):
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
        "max_tokens": 2500,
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
        analysis_text = text
        json_text = text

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


def ai_rank_group(group_members, date_str, base_prompt, round_name, group_id):
    """对一组股票调用 AI 排名。"""
    print(f"\n[{round_name} {group_id}] {len(group_members)} 只: " + ", ".join([s["ts_code"] for s in group_members]))

    png_paths = []
    for s in group_members:
        try:
            p = render_real_chart(s, date_str)
            png_paths.append(p)
            print(f"  图表: {p.name}")
        except Exception as e:
            print(f"  [WARN] {s['ts_code']} 渲染失败: {e}")
            return None

    prompt_text = build_prompt(group_members, base_prompt)
    result = call_vlm(png_paths, prompt_text, timeout=300)

    print("-" * 70)
    if result["error"]:
        print(f"[API ERROR] {result['error']}")
        return None

    analysis, parsed = parse_mixed_output(result["text"])
    print("AI 分析摘要:")
    print(analysis[:500] + "..." if len(analysis) > 500 else analysis)

    if parsed:
        print("\n解析排名:")
        for r in parsed.get("ranking", []):
            print(f"  {r.get('rank')}. {r.get('ts_code')} {r.get('name', '')}")
    else:
        print("[JSON PARSE FAIL]")
        print("原始返回:", result["text"][:500])

    return parsed


def run_group_stage(groups, date_str, prompt_text):
    """小组赛：每组取 A（第1）直接晋级，B（第2）进复活赛，C/D 淘汰。"""
    results = {"A": [], "B": [], "C": [], "rounds": []}

    for group in groups:
        group_id = group[0].get("group_id", "G?")
        parsed = ai_rank_group(group, date_str, prompt_text, "小组赛", group_id)
        if parsed is None:
            continue

        ranking = parsed.get("ranking", [])
        members_by_code = {s["ts_code"]: s for s in group}

        round_result = {
            "round": 1,
            "group_id": group_id,
            "members": [s["ts_code"] for s in group],
            "ranking": ranking,
            "comparison_table": parsed.get("comparison_table", []),
            "visual_analysis": parsed.get("visual_analysis", ""),
            "reason": parsed.get("reason", ""),
        }
        results["rounds"].append(round_result)

        # 第 1 名 → A；第 2 名 → B；其余 → C
        for r in ranking:
            ts_code = r.get("ts_code")
            if ts_code not in members_by_code:
                continue
            stock = members_by_code[ts_code]
            rank = r.get("rank", 99)
            if rank == 1:
                results["A"].append({**stock, "rank": rank, "group_id": group_id})
            elif rank == 2:
                results["B"].append({**stock, "rank": rank, "group_id": group_id})
            else:
                results["C"].append({**stock, "rank": rank, "group_id": group_id})

    return results


def run_rescue_stage(B_candidates, date_str, prompt_text):
    """复活赛：B 级股票再分组 PK，取前 2 复活为 B+。"""
    if len(B_candidates) <= 2:
        return {"B+": [], "B": B_candidates, "rounds": []}

    # B 级也按 4 人分组
    groups = []
    group_size = 4
    for i in range(0, len(B_candidates), group_size):
        groups.append(B_candidates[i:i + group_size])

    results = {"B+": [], "B": [], "rounds": []}

    for i, group in enumerate(groups):
        group_id = f"R{i+1}"
        for s in group:
            s["group_id"] = group_id

        parsed = ai_rank_group(group, date_str, prompt_text, "复活赛", group_id)
        if parsed is None:
            # 失败时整组保留为 B
            results["B"].extend(group)
            continue

        ranking = parsed.get("ranking", [])
        members_by_code = {s["ts_code"]: s for s in group}

        round_result = {
            "round": 2,
            "group_id": group_id,
            "members": [s["ts_code"] for s in group],
            "ranking": ranking,
            "comparison_table": parsed.get("comparison_table", []),
            "visual_analysis": parsed.get("visual_analysis", ""),
            "reason": parsed.get("reason", ""),
        }
        results["rounds"].append(round_result)

        for r in ranking:
            ts_code = r.get("ts_code")
            if ts_code not in members_by_code:
                continue
            stock = members_by_code[ts_code]
            rank = r.get("rank", 99)
            if rank <= 2:
                results["B+"].append({**stock, "rank": rank, "group_id": group_id})
            else:
                results["B"].append({**stock, "rank": rank, "group_id": group_id})

    return results


def run_tournament(candidates, date_str):
    group_prompt = load_prompt("group")
    rescue_prompt = load_prompt("rescue")

    groups = group_candidates(candidates)
    group_results = run_group_stage(groups, date_str, group_prompt)
    rescue_results = run_rescue_stage(group_results["B"], date_str, rescue_prompt)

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


def main():
    if not QWEN_API_KEY:
        print("[ERROR] QWEN_API_KEY 未配置。请在 config/.env 中填入 QWEN_API_KEY 后再运行。")
        sys.exit(1)

    date_arg = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y%m%d")
    print(f"[TOURNAMENT REAL DATA] date={date_arg} | model={QWEN_VL_MODEL}")
    print("=" * 70)

    candidates = load_signals(date_arg)
    if not candidates:
        print(f"[ERROR] {date_arg} 没有 signals")
        sys.exit(1)

    print(f"加载到 {len(candidates)} 只真实信号:")
    for s in candidates:
        limit_flag = " [涨停]" if s.get("is_limit_up") else ""
        print(f"  {s['ts_code']} {s['name']}  {s['pct_chg']:+.2f}%  量比{s['vol_ratio']:.2f}{limit_flag}")

    result = run_tournament(candidates, date_arg)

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
    out_file = out_dir / f"test_tournament_real_{date_arg}.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\n[OK] 结果已保存: {out_file}")


if __name__ == "__main__":
    main()
