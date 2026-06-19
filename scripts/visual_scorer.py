"""
AlphaRadar V3.8+ — AI 视觉图形评分 生产脚本
=============================================
核心能力复用自 visual_verify.py 的图表渲染 + Qwen API 调用。

输入: 目标日期 YYYYMMDD
流程: signals 表当日信号 → 逐只画图 → Qwen → 写入 visual_score
输出: signals.visual_score TEXT (JSON)

用法:
  python scripts/visual_scorer.py 20260617       # 评分指定日期
  python scripts/visual_scorer.py 20260617 --dry  # 干跑模式(不写库)
"""

import sys
import os
import json
import time
import base64
import re
import sqlite3
from pathlib import Path
from datetime import datetime

# ── 路径 ─────────────────────────────────────────────────────
_PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT))
sys.path.insert(0, str(_PROJECT / "src"))

import pandas as pd
import numpy as np
import matplotlib
matplotlib.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'SimSun', 'WenQuanYi Micro Hei']
matplotlib.rcParams['axes.unicode_minus'] = False

import mplfinance as mpf
import matplotlib.pyplot as plt
from config.settings import QWEN_API_KEY, QWEN_BASE_URL, QWEN_VL_MODEL
from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL

# ── 常量 ─────────────────────────────────────────────────────
DB_PATH = _PROJECT / "cache" / "alpha_radar.db"
OUTPUT_DIR = _PROJECT / "exports" / "visual_scorer"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
LOOKBACK = 120
CHART_SIZE = (1200, 800)
CHART_DPI = 100

# ── 颜色 ─────────────────────────────────────────────────────
MC = mpf.make_marketcolors(up='#E74C3C', down='#27AE60', edge='inherit', wick='inherit', volume='inherit')
STYLE = mpf.make_mpf_style(marketcolors=MC, gridstyle=':', y_on_right=False,
    rc={'font.sans-serif': matplotlib.rcParams['font.sans-serif']})

SYSTEM_PROMPT = """你是 A 股技术分析助手。你的任务是根据 K 线图进行客观的技术形态判读。

## 图表说明
- 主图：日K线（120天）+ MA5(蓝)/MA10(橙)/MA20(紫)
- 附图1：成交量柱 + Vol_MA5 均量线(橙色虚线)；柱色红=涨绿=跌
- 附图2：RS(相对上证强度)趋势线。RS>0 表示近期跑赢上证，RS<0 表示跑输
  ⚠️ RS 不是 RSI(超买超卖指标)，禁止用"超买""超卖"解读 RS

## RS 量级参考
- ±1 以内: 正常波动，个股与大盘基本同步
- ±2~3: 较明显的超额收益/落后
- 超过 ±4: 极端值，个股与大盘显著背离

## 评分量表（5 档）
- V1 趋势流畅度: 极佳 / 流畅 / 一般 / 偏弱 / 松散
- V2 基底形态: 极佳 / 优秀 / 一般 / 存疑 / 可疑
- V3 量价配合: 极佳 / 配合良好 / 一般 / 偏弱 / 背离
- V4 风险信号: 极佳 / 干净 / 有瑕疵 / 较多警示 / 明显警示
- V5 整体观感: 极佳 / 积极 / 中性 / 偏弱 / 很差

## 评分校准（重要）
- 本次评分的股票均已通过基本技术面筛选，整体质量偏高是正常的
- 但请在"好"的内部做区分。5 个维度全部最高档的情况应极为罕见
- 每个维度独立评分，不要因为其他维度的好坏而影响当前维度的判断。

## 输出格式
严格按以下 JSON 格式返回，不要 markdown 包裹：
{
  "observation": "100字以内的盘面观察",
  "entry_analysis": "50字以内的介入分析（直接介入/回踩介入/追高风险）",
  "scores": {
    "V1_趋势流畅度": "极佳/流畅/一般/偏弱/松散",
    "V2_基底形态": "极佳/优秀/一般/存疑/可疑",
    "V3_量价配合": "极佳/配合良好/一般/偏弱/背离",
    "V4_风险信号": "极佳/干净/有瑕疵/较多警示/明显警示",
    "V5_整体观感": "极佳/积极/中性/偏弱/很差"
  }
}

## entry_analysis 说明
本系统筛选的股票均为"放量突破百日新高"信号，entry_analysis 需判断突破质量：
- 直接介入：突破当日，量价配合好，价格贴近均线（乖离小），可直接关注
- 回踩介入：已连涨多日或偏离均线较远，等回踩 MA5/MA10 确认支撑后再关注
- 追高风险：天量、长上影、一字板后放量等过热信号，短期追入风险较大

给出具体价位参考（如 MA5/MA10 价位），50字内。
entry_analysis 不在评分量表里，不影响五维度分数。"""


# ═══════════════════════════════════════════════════════════════
#  数据获取 (复用 visual_verify.py 逻辑)
# ═══════════════════════════════════════════════════════════════

def fetch_chart_data(conn, ts_code, signal_date, lookback=LOOKBACK):
    daily_rows = conn.execute("""
        SELECT date, open, high, low, close, vol, vol_ma5, ma5, ma10, ma20
        FROM daily_indicators
        WHERE ts_code = ? AND date <= ?
        ORDER BY date DESC LIMIT ?
    """, (ts_code, signal_date, lookback)).fetchall()
    rs_rows = conn.execute("""
        SELECT date, rs FROM rs_daily
        WHERE ts_code = ? AND date <= ?
        ORDER BY date DESC LIMIT ?
    """, (ts_code, signal_date, lookback)).fetchall()
    if not daily_rows:
        return pd.DataFrame(), pd.DataFrame()
    assert daily_rows[0][0] <= signal_date, f"FUTURE LEAK: {ts_code}"
    daily_rows.reverse()
    cols = ["date", "open", "high", "low", "close", "vol", "vol_ma5", "ma5", "ma10", "ma20"]
    df = pd.DataFrame(daily_rows, columns=cols)
    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
    df.set_index("date", inplace=True)
    for c in cols[1:]:
        df[c] = pd.to_numeric(df[c], errors='coerce')
    if rs_rows:
        rs_rows.reverse()
        rs_df = pd.DataFrame(rs_rows, columns=["date", "rs"])
        rs_df["date"] = pd.to_datetime(rs_df["date"], format="%Y%m%d")
        rs_df.set_index("date", inplace=True)
        rs_df["rs"] = pd.to_numeric(rs_df["rs"], errors='coerce')
    else:
        rs_df = pd.DataFrame(columns=["rs"])
    return df, rs_df


def render_chart(df, rs_df, meta, out_path):
    last = df.iloc[-1]
    rs_val = rs_df["rs"].iloc[-1] if not rs_df.empty and pd.notna(rs_df["rs"].iloc[-1]) else None
    sd = df.index[0]; ed = df.index[-1]
    date_range = f"{sd.year}.{sd.month:02d}~{ed.month:02d}" if sd.year == ed.year else f"{sd.year}.{sd.month:02d}~{ed.year}.{ed.month:02d}"
    pct = meta.get('pct_chg', 0) or 0
    vol_ma5_val = float(last['vol_ma5']) if pd.notna(last.get('vol_ma5')) else 0
    vol_val = float(last['vol']); vol_ratio = vol_val / vol_ma5_val if vol_ma5_val > 0 else 0
    vol_w = vol_val / 10000; vol_ma5_w = vol_ma5_val / 10000

    title = (f"{meta['ts_code']} {meta['name']}  {date_range}  |  "
             f"收{last['close']:.2f} {pct:+.1f}%  |  "
             f"MA5:{last['ma5']:.1f} MA10:{last['ma10']:.1f} MA20:{last['ma20']:.1f}  |  "
             f"Vol:{vol_w:.1f}万 VMA5:{vol_ma5_w:.1f}万 量比:{vol_ratio:.2f}"
             + (f"  RS:{rs_val:+.2f}" if rs_val is not None else ""))

    add_plots = [mpf.make_addplot(df["ma5"], color="#3498DB", width=1.0),
                 mpf.make_addplot(df["ma10"], color="#E67E22", width=1.0),
                 mpf.make_addplot(df["ma20"], color="#9B59B6", width=1.0)]
    vol_wan = df["vol"] / 10000; vol_ma5_wan = df["vol_ma5"] / 10000
    vol_colors = ['#E74C3C' if df['close'].iloc[i] >= df['open'].iloc[i] else '#27AE60' for i in range(len(df))]
    add_plots.append(mpf.make_addplot(vol_wan, type="bar", panel=1, color=vol_colors, ylabel="Vol(万手)"))
    if vol_ma5_val > 0:
        add_plots.append(mpf.make_addplot(vol_ma5_wan, panel=1, color="#F39C12", width=1.0, linestyle="--"))
    if not rs_df.empty:
        rs_vals = rs_df["rs"].dropna()
        if len(rs_vals) > 0:
            rs_ylo = rs_vals.min() - (rs_vals.max()-rs_vals.min())*0.2 if rs_vals.max()>rs_vals.min() else rs_vals.min()-1
            rs_yhi = rs_vals.max() + (rs_vals.max()-rs_vals.min())*0.2 if rs_vals.max()>rs_vals.min() else rs_vals.max()+1
        else:
            rs_ylo, rs_yhi = -5, 5
        rs_ylim = (rs_ylo, rs_yhi)
        add_plots.append(mpf.make_addplot(rs_df["rs"], panel=2, color="#2C3E50", width=1.5, ylabel="RS", ylim=rs_ylim))
        zero = pd.Series(0.0, index=df.index)
        add_plots.append(mpf.make_addplot(zero, panel=2, color="#95A5A6", width=0.8, linestyle="--", ylim=rs_ylim, secondary_y=False))

    fig, axes = mpf.plot(df, type="candle", style=STYLE, addplot=add_plots, volume=False,
        datetime_format='%m/%d', xrotation=0, figsize=(CHART_SIZE[0]/CHART_DPI, CHART_SIZE[1]/CHART_DPI),
        panel_ratios=(6,2,2), tight_layout=True, returnfig=True, warn_too_much_data=LOOKBACK+50)
    axes[0].set_title(title, fontsize=9, ha='left', x=0.0, pad=2, fontfamily='Microsoft YaHei')
    for ax in axes:
        ax.yaxis.set_tick_params(labelsize=7); ax.xaxis.set_tick_params(labelsize=7)
    ax_main = axes[0]; ylo, yhi = ax_main.get_ylim()
    ax_main.set_ylim(ylo, yhi + (yhi-ylo)*0.08)
    fig.subplots_adjust(left=0.04, right=0.96, top=0.95, bottom=0.05, hspace=0.06)
    fig.savefig(str(out_path), dpi=CHART_DPI, bbox_inches="tight", facecolor="white", edgecolor="none")
    plt.close(fig)


# ═══════════════════════════════════════════════════════════════
#  Qwen API 调用
# ═══════════════════════════════════════════════════════════════

def call_qwen_vision(png_path, meta):
    if not QWEN_API_KEY:
        return {"error": "QWEN_API_KEY not configured"}
    rs_str = f"RS: {meta.get('last_rs', 0):+.2f}" if meta.get('last_rs') is not None else "RS: N/A"
    date_str = meta['date']
    if len(date_str) == 8 and date_str.isdigit():
        date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
    prompt = f"""股票：{meta['name']}（{meta['ts_code']}），日期 {date_str}。

补充数据：
  收盘: {meta.get('last_close', 0):.2f}  涨幅: {meta.get('pct_chg', 0) or 0:+.2f}%
  MA5: {meta.get('last_ma5', 0):.2f}  MA10: {meta.get('last_ma10', 0):.2f}  MA20: {meta.get('last_ma20', 0):.2f}
  成交量: {meta.get('last_vol', 0):.0f}手  Vol_MA5: {meta.get('last_vol_ma5', 0):.0f}手  量比: {meta.get('last_vol_ratio', 0):.2f}
  {rs_str}
  250日最高: {meta.get('high_250', 0):.2f}  当前回撤: {meta.get('drawdown', 0):.1f}%
  120日最低: {meta.get('low_120', 0):.2f}

请对以下五个维度逐项评分（5 档）：
  1. 趋势流畅度（极佳/流畅/一般/偏弱/松散）
  2. 基底形态（极佳/优秀/一般/存疑/可疑）
  3. 量价配合（极佳/配合良好/一般/偏弱/背离）
  4. 风险信号（极佳/干净/有瑕疵/较多警示/明显警示）
  5. 整体观感（极佳/积极/中性/偏弱/很差）

entry_analysis（50字内）：判断突破质量（直接介入/回踩介入/追高风险），给出具体价位参考。

先写盘面观察，再写 entry_analysis，最后输出评分JSON。只返回JSON，不要其他文字。"""

    with open(png_path, "rb") as f:
        image_b64 = base64.b64encode(f.read()).decode("utf-8")

    payload = json.dumps({
        "model": QWEN_VL_MODEL, "temperature": 0, "max_tokens": 800,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                      {"role": "user", "content": [
                          {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                          {"type": "text", "text": prompt}]}]
    }).encode("utf-8")

    import urllib.request, urllib.error
    req = urllib.request.Request(f"{QWEN_BASE_URL}/chat/completions", data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {QWEN_API_KEY}"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return {"raw": body["choices"][0]["message"]["content"].strip(),
                "parsed": _extract_json(body["choices"][0]["message"]["content"].strip())}
    except Exception as e:
        return {"error": str(e)}


def _extract_json(raw):
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', raw, re.DOTALL)
    if m:
        try: return json.loads(m.group(1))
        except json.JSONDecodeError: pass
    m = re.search(r'\{.*\}', raw, re.DOTALL)
    if m:
        try: return json.loads(m.group(0))
        except json.JSONDecodeError: pass
    return {"error": "JSON extraction failed"}


# ═══════════════════════════════════════════════════════════════
#  交叉校验 (DeepSeek)
# ═══════════════════════════════════════════════════════════════

def generate_cross_validation(scoring_json_str: str, visual_json_str: str) -> str:
    """基于规则引擎 + AI 看图两个独立通道的输出，调用 DeepSeek 生成交叉校验。

    输入:
      scoring_json_str: scoring_engine 产出的 JSON 字符串
      visual_json_str:  visual_scorer 产出的 JSON 字符串
    返回:
      交叉校验文本（≤150字），失败时返回空字符串
    """
    if not DEEPSEEK_API_KEY:
        return ""

    import urllib.request
    import urllib.error

    # 解析两个通道的输出
    try:
        sj = json.loads(scoring_json_str) if scoring_json_str else {}
    except (json.JSONDecodeError, TypeError):
        sj = {}
    try:
        vj = json.loads(visual_json_str) if visual_json_str else {}
    except (json.JSONDecodeError, TypeError):
        vj = {}

    engine = sj.get("scoring_engine", {})
    scores = engine.get("scores", {})
    reasons = engine.get("structural_reasons", {})
    states = engine.get("engine_states", {})

    # 规则引擎通道摘要
    rule_summary = (
        f"总分: {scores.get('total_score', '?')}/100 "
        f"(技术{scores.get('tech_score', '?')} + 宏观{scores.get('macro_score', '?')} + 情绪{scores.get('sentiment_score', '?')})\n"
        f"共振: {states.get('resonance_strength', 'none')}\n"
        f"技术: {reasons.get('tech_reason', '')[:100]}\n"
        f"宏观: {reasons.get('macro_reason', '')[:100]}\n"
        f"情绪: {reasons.get('sentiment_reason', '')[:80]}"
    )

    # 视觉通道摘要
    v_scores = vj.get("scores", {})
    visual_total = vj.get("total_score", 0)
    visual_obs = vj.get("observation", "")
    visual_entry = vj.get("entry_analysis", "")
    has_visual = bool(vj and visual_obs)

    if has_visual:
        visual_summary = (
            f"视觉总分: {visual_total}/25\n"
            f"盘面观察: {visual_obs}\n"
            f"介入分析: {visual_entry}\n"
            f"V1趋势: {v_scores.get('V1_趋势流畅度', '?')} | "
            f"V2基底: {v_scores.get('V2_基底形态', '?')} | "
            f"V3量价: {v_scores.get('V3_量价配合', '?')} | "
            f"V4风险: {v_scores.get('V4_风险信号', '?')} | "
            f"V5整体: {v_scores.get('V5_整体观感', '?')}"
        )
    else:
        visual_summary = "视觉评分未执行"

    stock_name = sj.get("stock_name", "?")
    trade_date = sj.get("trade_date", "?")

    prompt = f"""你是 AlphaRadar 交叉校验引擎。你的任务是比对两个独立通道的判定结果，输出简短校验。

═ 通道 A：规则引擎（数值特征）═
股票: {stock_name} | 日期: {trade_date}
{rule_summary}

═ 通道 B：AI 看图（像素特征）═
{visual_summary}

═ 输出要求 ═
1. 判断双通道是否一致（共振 / 分歧 / 单通道）
2. 指出最需要注意的一个风险点或亮点
3. 一句话定性（不超过 150 字）

若视觉评分未执行，声明"视觉未执行，仅规则引擎分析"，然后基于规则引擎给出一句话定性。
直接输出文本，不要 JSON，不要 markdown。"""

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是 AlphaRadar 交叉校验引擎。输出简洁、专业、有信息量。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 256,
        "thinking": {"type": "disabled"},
    }).encode("utf-8")

    try:
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = body["choices"][0]["message"]["content"].strip()
        # 清理可能的 markdown 包裹
        if text.startswith("```"):
            lines = text.split("\n")
            text = "\n".join(lines[1:]) if len(lines) > 1 else text[3:]
            if text.rstrip().endswith("```"):
                text = text.rstrip()[:-3]
        return text.strip()
    except Exception as e:
        print(f"    [CROSS-VAL] DeepSeek 调用失败: {e}")
        return ""


# ═══════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════

def run_visual_scorer(date=None, dry_run=False):
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    conn = sqlite3.connect(str(DB_PATH))

    conn.row_factory = sqlite3.Row
    signals = conn.execute(
        "SELECT * FROM signals WHERE date = ? ORDER BY ts_code", (date,)
    ).fetchall()
    signals = [dict(r) for r in signals]
    print(f"[VISUAL] {date}: {len(signals)} 只信号待评分 | 模型: {QWEN_VL_MODEL}\n")

    ok = 0; fail = 0; consecutive_fails = 0

    for i, sig in enumerate(signals, 1):
        code = sig["ts_code"]; name = sig.get("name", "")
        pct = round(i/len(signals)*100, 1)
        print(f"  [{i}/{len(signals)}] ({pct}%) {code} {name} ...", end=" ", flush=True)

        try:
            df, rs_df = fetch_chart_data(conn, code, date)
            if df.empty:
                print("NO DATA")
                fail += 1; continue

            # 补充数据
            sig["last_close"] = float(df["close"].iloc[-1])
            sig["last_ma5"] = float(df["ma5"].iloc[-1]) if pd.notna(df["ma5"].iloc[-1]) else 0
            sig["last_ma10"] = float(df["ma10"].iloc[-1]) if pd.notna(df["ma10"].iloc[-1]) else 0
            sig["last_ma20"] = float(df["ma20"].iloc[-1]) if pd.notna(df["ma20"].iloc[-1]) else 0
            sig["last_vol"] = float(df["vol"].iloc[-1])
            sig["last_vol_ma5"] = float(df["vol_ma5"].iloc[-1]) if pd.notna(df["vol_ma5"].iloc[-1]) else 0
            sig["last_vol_ratio"] = round(sig["last_vol"]/sig["last_vol_ma5"], 2) if sig["last_vol_ma5"]>0 else 0
            sig["last_rs"] = float(rs_df["rs"].iloc[-1]) if not rs_df.empty and pd.notna(rs_df["rs"].iloc[-1]) else None
            high_rows = conn.execute("SELECT high FROM daily_indicators WHERE ts_code=? AND date<=? ORDER BY date DESC LIMIT 250",
                                     (code, date)).fetchall()
            sig["high_250"] = max(float(r[0]) for r in high_rows) if high_rows else float(df["high"].max())
            sig["low_120"] = float(df["low"].min())
            sig["drawdown"] = round((sig["high_250"]-sig["last_close"])/sig["high_250"]*100, 1) if sig["high_250"]>0 else 0

            png_path = OUTPUT_DIR / f"{code}_{date}.png"
            render_chart(df, rs_df, sig, png_path)
            resp = call_qwen_vision(str(png_path), sig)

            if "error" in resp and resp.get("parsed") is None:
                print(f"API FAIL: {resp['error'][:80]}")
                fail += 1; consecutive_fails += 1
                if consecutive_fails >= 3:
                    print("[VISUAL] 连续 3 次 API 失败，暂停执行")
                    break
                continue
            consecutive_fails = 0

            parsed = resp.get("parsed", {})
            if "error" in parsed:
                print(f"JSON FAIL: {str(parsed)[:60]}")
                fail += 1; continue

            # 生成 visual_score JSON
            scores = parsed.get("scores", {})
            score_map = {'极佳':5,'流畅':4,'一般':3,'偏弱':2,'松散':1,
                         '优秀':4,'存疑':2,'可疑':1,'配合良好':4,'背离':1,
                         '干净':4,'有瑕疵':3,'较多警示':2,'明显警示':1,
                         '积极':4,'中性':3,'很差':1}
            dims = ['V1_趋势流畅度','V2_基底形态','V3_量价配合','V4_风险信号','V5_整体观感']
            total = sum(score_map.get(scores.get(d,''),0) for d in dims)

            visual_json = json.dumps({
                "model": QWEN_VL_MODEL, "date": date, "total_score": total,
                "observation": parsed.get("observation",""),
                "entry_analysis": parsed.get("entry_analysis",""),
                "scores": scores
            }, ensure_ascii=False)

            if not dry_run:
                conn.execute("UPDATE signals SET visual_score=? WHERE date=? AND ts_code=?",
                             (visual_json, date, code))

                # ── 交叉校验：视觉 + 规则引擎双通道 ──
                scoring_json_str = sig.get("scoring_json", "") or ""
                cross_val = generate_cross_validation(scoring_json_str, visual_json)
                if cross_val:
                    try:
                        sj = json.loads(scoring_json_str) if scoring_json_str else {}
                    except (json.JSONDecodeError, TypeError):
                        sj = {}
                    sj["cross_validation"] = cross_val
                    conn.execute(
                        "UPDATE signals SET ai_reason=?, scoring_json=? WHERE date=? AND ts_code=?",
                        (cross_val, json.dumps(sj, ensure_ascii=False), date, code))

            scores_str = " ".join(f"{d.split('_')[0]}={scores.get(d,'?')}" for d in dims)
            entry = parsed.get("entry_analysis","")[:25]
            cv_tag = " +CV" if (not dry_run and cross_val) else ""
            print(f"OK [{total}/25] {scores_str}  |  {entry}...{cv_tag}")
            ok += 1

        except Exception as e:
            print(f"ERROR: {e}")
            fail += 1
            consecutive_fails += 1
            if consecutive_fails >= 3:
                print("[VISUAL] 连续 3 次异常，暂停执行")
                break

        if i < len(signals):
            time.sleep(1.5)

    if not dry_run:
        conn.commit()
    conn.close()

    print(f"\n[VISUAL] 完成: 成功 {ok} | 失败 {fail} | 总计 {len(signals)}")


if __name__ == "__main__":
    args = sys.argv[1:]
    date = None; dry = "--dry" in args
    for a in args:
        if len(a) == 8 and a.isdigit():
            date = a; break
    run_visual_scorer(date=date, dry_run=dry)
