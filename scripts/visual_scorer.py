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
from config.settings import (
    QWEN_API_KEY, QWEN_BASE_URL, QWEN_VL_MODEL,
    KIMI_API_KEY, KIMI_BASE_URL, KIMI_VL_MODEL,
)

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
  [WARN] RS 不是 RSI(超买超卖指标)，禁止用"超买""超卖"解读 RS

## RS 量级参考
- ±1 以内: 正常波动，个股与大盘基本同步
- ±2~3: 较明显的超额收益/落后
- 超过 ±4: 极端值，个股与大盘显著背离

## 你的定位：规则引擎盲区补漏员
以下信息已被规则引擎量化计算，你不需要重复评价：
- 均线方向/MA排列、量比、RS相对强度、乖离率
- VCP波动收敛、威科夫资金比

请仅关注规则引擎可能遗漏的信号：
1. K线组合形态（头肩底/双底/圆弧底/旗形/三角形整理/V形反转）
2. 跳空缺口（是否存在、缺口是否回补）
3. 背离信号（价格创新高但均线斜率走平、价格涨但RS走弱、量价背离）
4. 末端K线实体变化趋势（最后3根：放大还是缩小？是否出现犹豫形态？）
5. 任何你觉得"不寻常"或"值得注意"的地方

## 输出格式
严格按以下 JSON 格式返回，不要 markdown 包裹：
{
  "observation": "100字以内的盘面观察（常规描述，如K线形态、量价关系）",
  "blind_spot_notes": "盲区补漏笔记（仅记录规则引擎未覆盖的发现；若上述5项均不明显，填'无特殊发现'）",
  "entry_analysis": "50字以内的介入分析（直接介入/回踩介入/追高风险）"
}

[WARN] 不要输出 scores 字段，不要给任何维度打分。

## entry_analysis 说明
本系统筛选的股票均为"放量突破百日新高"信号，entry_analysis 需判断突破质量：
- 直接介入：突破当日，量价配合好，价格贴近均线（乖离小），可直接关注
- 回踩介入：已连涨多日或偏离均线较远，等回踩 MA5/MA10 确认支撑后再关注
- 追高风险：天量、长上影、一字板后放量等过热信号，短期追入风险较大

给出具体价位参考（如 MA5/MA10 价位），50字内。"""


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
#  视觉模型 API 调用（Qwen 主模型 + Kimi fallback）
# ═══════════════════════════════════════════════════════════════

def _build_vision_prompt(meta):
    """构造视觉分析 prompt（模型无关）。"""
    rs_str = f"RS: {meta.get('last_rs', 0):+.2f}" if meta.get('last_rs') is not None else "RS: N/A"
    date_str = meta['date']
    if len(date_str) == 8 and date_str.isdigit():
        date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
    return f"""股票：{meta['name']}（{meta['ts_code']}），日期 {date_str}。

补充数据（规则引擎已覆盖，仅供参考，不需要你重复评价）：
  收盘: {meta.get('last_close', 0):.2f}  涨幅: {meta.get('pct_chg', 0) or 0:+.2f}%
  MA5: {meta.get('last_ma5', 0):.2f}  MA10: {meta.get('last_ma10', 0):.2f}  MA20: {meta.get('last_ma20', 0):.2f}
  成交量: {meta.get('last_vol', 0):.0f}手  Vol_MA5: {meta.get('last_vol_ma5', 0):.0f}手  量比: {meta.get('last_vol_ratio', 0):.2f}
  {rs_str}
  250日最高: {meta.get('high_250', 0):.2f}  当前回撤: {meta.get('drawdown', 0):.1f}%
  120日最低: {meta.get('low_120', 0):.2f}

请完成以下三项输出：
1. observation: 100字以内的常规盘面观察（K线形态、量价关系等）
2. blind_spot_notes: 仅关注规则引擎可能遗漏的信号（K线组合/缺口/背离/异常）；若均不明显则填"无特殊发现"
3. entry_analysis: 50字内判断突破质量（直接介入/回踩介入/追高风险），给出具体价位参考

只返回JSON，不要其他文字。"""


def _call_vision_api(png_path, meta, api_key, base_url, model, timeout=120):
    """通用多模态 API 调用（OpenAI 兼容格式）。"""
    if not api_key:
        return {"error": f"API key not configured for {model}"}

    prompt = _build_vision_prompt(meta)
    with open(png_path, "rb") as f:
        image_b64 = base64.b64encode(f.read()).decode("utf-8")

    payload = json.dumps({
        "model": model, "temperature": 0, "max_tokens": 800,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                      {"role": "user", "content": [
                          {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                          {"type": "text", "text": prompt}]}]
    }).encode("utf-8")

    import urllib.request, urllib.error
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"].strip()
        return {
            "raw": content,
            "parsed": _extract_json(content),
            "model": model,
        }
    except Exception as e:
        return {"error": str(e), "model": model}


def call_qwen_vision(png_path, meta):
    """调用 Qwen-VL 主模型。"""
    return _call_vision_api(png_path, meta, QWEN_API_KEY, QWEN_BASE_URL, QWEN_VL_MODEL, timeout=120)


def call_kimi_vision(png_path, meta):
    """调用 Kimi-VL fallback 模型。"""
    return _call_vision_api(png_path, meta, KIMI_API_KEY, KIMI_BASE_URL, KIMI_VL_MODEL, timeout=120)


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
#  主流程
# ═══════════════════════════════════════════════════════════════

def run_visual_scorer(date=None, dry_run=False, model="auto", fallback=True):
    """执行视觉盲区补漏分析。

    参数:
        model: "auto" | "qwen" | "kimi"
            auto:  优先 Qwen，失败/超时自动 fallback 到 Kimi
            qwen:  只用 Qwen
            kimi:  只用 Kimi
        fallback: 当 model=auto 时，是否启用 Kimi fallback
    """
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    conn = sqlite3.connect(str(DB_PATH))

    conn.row_factory = sqlite3.Row
    signals = conn.execute(
        "SELECT * FROM signals WHERE date = ? ORDER BY ts_code", (date,)
    ).fetchall()
    signals = [dict(r) for r in signals]
    print(f"[VISUAL] {date}: {len(signals)} 只信号待评分 | 主模型: {QWEN_VL_MODEL} | "
          f"fallback: {KIMI_VL_MODEL if fallback else 'disabled'}\n")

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
            sig["pct_chg"] = round((df["close"].iloc[-1] / df["close"].iloc[-2] - 1) * 100, 2) if len(df) >= 2 else 0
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

            # 模型调用：auto → Qwen → Kimi fallback
            used_model = None
            if model == "kimi":
                resp = call_kimi_vision(str(png_path), sig)
                used_model = KIMI_VL_MODEL
            else:
                resp = call_qwen_vision(str(png_path), sig)
                used_model = QWEN_VL_MODEL
                if ("error" in resp and resp.get("parsed") is None
                        and fallback and KIMI_API_KEY):
                    print(f"Qwen fail, trying Kimi...", end=" ", flush=True)
                    resp = call_kimi_vision(str(png_path), sig)
                    used_model = KIMI_VL_MODEL if "error" not in resp else QWEN_VL_MODEL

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

            is_fallback = (used_model == KIMI_VL_MODEL and model == "auto")

            # 生成 visual_score JSON（V3.10: 不再包含评分，仅 observation + blind_spot + entry）
            visual_json = json.dumps({
                "model": used_model,
                "fallback": is_fallback,
                "original_model": QWEN_VL_MODEL if is_fallback else None,
                "date": date,
                "observation": parsed.get("observation",""),
                "blind_spot_notes": parsed.get("blind_spot_notes",""),
                "entry_analysis": parsed.get("entry_analysis","")
            }, ensure_ascii=False)

            if not dry_run:
                conn.execute("UPDATE signals SET visual_score=? WHERE date=? AND ts_code=?",
                             (visual_json, date, code))

            entry = parsed.get("entry_analysis","")[:25]
            blind = parsed.get("blind_spot_notes","")[:20]
            fb_marker = " [FB]" if is_fallback else ""
            print(f"OK{fb_marker} | {entry}... | BSPOT: {blind}...")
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
    date = None
    dry = "--dry" in args
    no_fallback = "--no-fallback" in args
    model = "auto"
    for i, a in enumerate(args):
        if len(a) == 8 and a.isdigit():
            date = a
        elif a == "--model" and i + 1 < len(args):
            model = args[i + 1]
    run_visual_scorer(date=date, dry_run=dry, model=model, fallback=not no_fallback)
