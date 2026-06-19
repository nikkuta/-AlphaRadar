"""
AlphaRadar V3.8 — AI 视觉图形评分 验证脚本
=============================================
按 docs/AI视觉评分_验证方案.md v1.1 执行。

两阶段可独立运行：
  阶段 A: 选样本 + 生成 K 线图 (无需 API Key)
  阶段 B: 调用 Qwen 多模态 API 评分 (需要 QWEN_API_KEY)

用法:
  python scripts/visual_verify.py --sample       # 阶段 A: 选样本 + 画图
  python scripts/visual_verify.py --score        # 阶段 B: 调 Qwen API
  python scripts/visual_verify.py --all          # 全部执行
"""

import sys
import os
import json
import time
import base64
import re
import io
import sqlite3
from pathlib import Path
from datetime import datetime

# ── 路径 ─────────────────────────────────────────────────────
_PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT))           # 项目根, 使 config/ 可作为包导入
sys.path.insert(0, str(_PROJECT / "src"))

import pandas as pd
import numpy as np
import matplotlib
matplotlib.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'SimSun', 'WenQuanYi Micro Hei']
matplotlib.rcParams['axes.unicode_minus'] = False

import mplfinance as mpf
import matplotlib.pyplot as plt
from config.settings import QWEN_API_KEY, QWEN_BASE_URL
QWEN_VL_MODEL = "qwen-vl-max"  # qwen3.7-max 视觉模态暂未接入 compatible-mode

# ── 常量 ─────────────────────────────────────────────────────
DB_PATH = _PROJECT / "cache" / "alpha_radar.db"
OUTPUT_DIR = _PROJECT / "exports" / "visual_verify"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
LOOKBACK = 120  # K线天数
CHART_SIZE = (1200, 800)  # 恢复设计规格，Qwen API 限制为 20MB
CHART_DPI = 100  # 恢复 100 DPI，蜡烛更清晰

# ── 颜色方案 ─────────────────────────────────────────────────
MC = mpf.make_marketcolors(
    up='#E74C3C', down='#27AE60',
    edge='inherit', wick='inherit', volume='inherit'
)
STYLE = mpf.make_mpf_style(
    marketcolors=MC, gridstyle=':', y_on_right=False,
    rc={'font.sans-serif': matplotlib.rcParams['font.sans-serif']}
)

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
- 但请在"好"的内部做区分：同样是均线多头，有的票回调有序(极佳)，有的票回调偏深(流畅)
- 不要因为股票整体强势就全部给最高档，尝试找出每只票最弱的一面
- 5 个维度全部最高档的情况应极为罕见，至少留一个维度给非最高档
- 如果某个维度信息不足或难以判断，选中间档（一般/有瑕疵/中性），并在 observation 中说明

每个维度独立评分，不要因为其他维度的好坏而影响当前维度的判断。

## 输出格式
严格按以下 JSON 格式返回，不要 markdown 包裹：
{
  "observation": "100字以内的盘面观察",
  "entry_analysis": "50字以内的介入分析（回踩型/突破型/观望型）",
  "scores": {
    "V1_趋势流畅度": "极佳/流畅/一般/偏弱/松散",
    "V2_基底形态": "极佳/优秀/一般/存疑/可疑",
    "V3_量价配合": "极佳/配合良好/一般/偏弱/背离",
    "V4_风险信号": "极佳/干净/有瑕疵/较多警示/明显警示",
    "V5_整体观感": "极佳/积极/中性/偏弱/很差"
  }
}

## entry_analysis 说明
entry_analysis 是纯技术分析，不是交易建议。基于当前技术形态，指出"如果考虑介入，什么位置/条件更合适"。
按三档分类：
- 回踩型：回踩哪条均线（MA5/MA10/MA20）可能获得支撑？给出具体价位。
- 突破型：需要突破什么价位确认？给出具体价位。
- 观望型：当前形态不适合介入的原因是什么？
entry_analysis 不在评分量表里，不影响五维度分数。"""


# ═══════════════════════════════════════════════════════════════
#  阶段 A: 数据 + 图表
# ═══════════════════════════════════════════════════════════════

def select_samples(conn: sqlite3.Connection) -> list[dict]:
    """按验证方案的多维度抽样选取 ~35 只样本，覆盖多交易日+多种质量。"""
    samples = []
    seen = set()

    def _add(typ, r):
        code = r[1]
        if code in seen:
            return False
        seen.add(code)
        samples.append({"type": typ, "date": r[0], "ts_code": code,
                        "name": r[2], "close": r[3], "pct_chg": r[4]})
        return True

    # 涨停封板 x3 (跨日期)
    for r in conn.execute("SELECT date,ts_code,name,close,pct_chg FROM signals WHERE is_limit_up=1 ORDER BY date DESC").fetchall():
        if _add("涨停封板", r) and len([s for s in samples if s['type']=='涨停封板']) >= 3:
            break

    # 大阳突破 x3 (非涨停, 跨日期)
    for r in conn.execute("SELECT date,ts_code,name,close,pct_chg FROM signals WHERE is_big_yang=1 AND is_limit_up=0 ORDER BY date DESC").fetchall():
        if _add("大阳突破", r) and len([s for s in samples if s['type']=='大阳突破']) >= 3:
            break

    # 普通突破 x6 (广泛覆盖日期)
    for r in conn.execute("SELECT date,ts_code,name,close,pct_chg FROM signals WHERE is_limit_up=0 AND is_big_yang=0 ORDER BY date DESC").fetchall():
        if _add("普通突破", r) and len([s for s in samples if s['type']=='普通突破']) >= 6:
            break

    # 高乖离 x3 (跨日期)
    for r in conn.execute("SELECT s.date,s.ts_code,s.name,s.close,s.pct_chg,s.ma20 FROM signals s WHERE s.is_limit_up=0 AND s.ma20>0 ORDER BY s.date DESC").fetchall():
        if r[4] and r[5] and r[5] > 0:
            dev = abs(r[3] - r[5]) / r[5] * 100
            if dev > 10:
                if _add("高乖离", r) and len([s for s in samples if s['type']=='高乖离']) >= 3:
                    break

    # 中等质量 x5 (涨幅<5% 且量比偏低)
    for r in conn.execute("SELECT s.date,s.ts_code,s.name,s.close,s.pct_chg,s.vol_ratio FROM signals s WHERE s.vol_ratio IS NOT NULL AND s.date>='20260610' ORDER BY s.vol_ratio ASC").fetchall():
        if r[4] and abs(r[4]) < 5:
            if _add("中等质量", r) and len([s for s in samples if s['type']=='中等质量']) >= 5:
                break

    # 早期信号 x4 (0610-0611, 不同市场环境)
    for r in conn.execute("SELECT date,ts_code,name,close,pct_chg FROM signals WHERE date IN ('20260610','20260611') ORDER BY date").fetchall():
        if _add("早期信号", r) and len([s for s in samples if s['type']=='早期信号']) >= 4:
            break

    # 弱势信号 x3 (涨幅3-4%)
    for r in conn.execute("SELECT date,ts_code,name,close,pct_chg FROM signals WHERE pct_chg>=3 AND pct_chg<4.5 ORDER BY date DESC").fetchall():
        if _add("弱势信号", r) and len([s for s in samples if s['type']=='弱势信号']) >= 3:
            break

    # 对照组 x10 (多日期, MA20下方)
    import csv
    stock_names = {}
    stk = _PROJECT / "cache" / "stocks.csv"
    if stk.exists():
        with open(stk, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                stock_names[row.get("ts_code", "")] = row.get("name", "")
    ctl = 0
    for dt in ["20260617", "20260616", "20260615", "20260611", "20260610"]:
        if ctl >= 10:
            break
        for r in conn.execute("SELECT di.date,di.ts_code,di.close,di.ma20 FROM daily_indicators di WHERE di.date=? AND di.close>0 AND di.ts_code NOT IN (SELECT ts_code FROM signals WHERE date=?) ORDER BY di.vol DESC LIMIT 40",(dt,dt)).fetchall():
            if ctl >= 10:
                break
            if r[3] and r[3] > 0 and r[2] < r[3] and r[1] not in seen:
                seen.add(r[1])
                samples.append({"type": "对照组", "date": r[0], "ts_code": r[1],
                                "name": stock_names.get(r[1], r[1]),
                                "close": r[2], "open": r[2], "pct_chg": 0})
                ctl += 1

    return samples


def fetch_chart_data(conn: sqlite3.Connection, ts_code: str,
                     signal_date: str, lookback: int = LOOKBACK) -> pd.DataFrame:
    """拉取截止于 signal_date 的近 lookback 天 K 线数据。返回升序 DataFrame。"""
    # ── 主图数据 (DESC 取最新 N 条，代码层 reverse 为升序) ──
    daily_rows = conn.execute("""
        SELECT date, open, high, low, close, vol, vol_ma5, ma5, ma10, ma20
        FROM daily_indicators
        WHERE ts_code = ? AND date <= ?
        ORDER BY date DESC LIMIT ?
    """, (ts_code, signal_date, lookback)).fetchall()

    # ── RS 数据 ──
    rs_rows = conn.execute("""
        SELECT date, rs FROM rs_daily
        WHERE ts_code = ? AND date <= ?
        ORDER BY date DESC LIMIT ?
    """, (ts_code, signal_date, lookback)).fetchall()

    if not daily_rows:
        return pd.DataFrame(), pd.DataFrame()

    # 断言：降序排列下 daily_rows[0] 是最大日期
    assert daily_rows[0][0] <= signal_date, \
        f"FUTURE LEAK: {ts_code} latest={daily_rows[0][0]} > signal={signal_date}"

    # 升序 → DataFrame
    daily_rows.reverse()
    cols = ["date", "open", "high", "low", "close", "vol", "vol_ma5", "ma5", "ma10", "ma20"]
    df = pd.DataFrame(daily_rows, columns=cols)
    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
    df.set_index("date", inplace=True)
    for c in cols[1:]:
        df[c] = pd.to_numeric(df[c], errors='coerce')

    # RS 并入
    if rs_rows:
        rs_rows.reverse()
        rs_df = pd.DataFrame(rs_rows, columns=["date", "rs"])
        rs_df["date"] = pd.to_datetime(rs_df["date"], format="%Y%m%d")
        rs_df.set_index("date", inplace=True)
        rs_df["rs"] = pd.to_numeric(rs_df["rs"], errors='coerce')
    else:
        rs_df = pd.DataFrame(columns=["rs"])

    return df, rs_df


def render_chart(df: pd.DataFrame, rs_df: pd.DataFrame,
                 meta: dict, out_path: Path) -> None:
    """用 mplfinance 渲染三栏 K 线图 PNG。

    图表标题仅含客观事实（名称/代码/日期/涨幅），不含引导性标签。
    """
    last = df.iloc[-1]
    rs_val = rs_df["rs"].iloc[-1] if not rs_df.empty and pd.notna(rs_df["rs"].iloc[-1]) else None

    # 日期范围: 同一年只写一次年份
    sd = df.index[0]
    ed = df.index[-1]
    if sd.year == ed.year:
        date_range = f"{sd.year}.{sd.month:02d}~{ed.month:02d}"
    else:
        date_range = f"{sd.year}.{sd.month:02d}~{ed.year}.{ed.month:02d}"
    pct = meta.get('pct_chg', 0) or 0  # 防空值

    # 量比
    vol_ma5_val = float(last['vol_ma5']) if pd.notna(last.get('vol_ma5')) else 0
    vol_val = float(last['vol'])
    vol_ratio = vol_val / vol_ma5_val if vol_ma5_val > 0 else 0

    # ── 标题：代码+名称+时间范围+关键数值，补回 VMA5 ──
    vol_w = vol_val / 10000
    vol_ma5_w = vol_ma5_val / 10000
    title = (
        f"{meta['ts_code']} {meta['name']}  "
        f"{date_range}  |  "
        f"收{last['close']:.2f} {pct:+.1f}%  |  "
        f"MA5:{last['ma5']:.1f} MA10:{last['ma10']:.1f} MA20:{last['ma20']:.1f}  |  "
        f"Vol:{vol_w:.1f}万 VMA5:{vol_ma5_w:.1f}万 量比:{vol_ratio:.2f}"
        + (f"  RS:{rs_val:+.2f}" if rs_val is not None else "")
    )

    # ── MA 叠加线 ──
    add_plots = [
        mpf.make_addplot(df["ma5"], color="#3498DB", width=1.0),
        mpf.make_addplot(df["ma10"], color="#E67E22", width=1.0),
        mpf.make_addplot(df["ma20"], color="#9B59B6", width=1.0),
    ]

    # ── 成交量面板 (panel=1) — 柱+Vol_MA5 均量线，单位统一为万手 ──
    vol_wan = df["vol"] / 10000
    vol_ma5_wan = df["vol_ma5"] / 10000
    vol_colors = ['#E74C3C' if df['close'].iloc[i] >= df['open'].iloc[i] else '#27AE60'
                  for i in range(len(df))]
    add_plots.append(mpf.make_addplot(vol_wan, type="bar", panel=1,
                                       color=vol_colors, ylabel="Vol(万手)"))
    if vol_ma5_val > 0:
        add_plots.append(mpf.make_addplot(vol_ma5_wan, panel=1,
                                           color="#F39C12", width=1.0, linestyle="--"))

    # ── RS 面板 (panel=2) — Y轴自动适配范围 ──
    if not rs_df.empty:
        rs_vals = rs_df["rs"].dropna()
        if len(rs_vals) > 0:
            rs_min = float(rs_vals.min())
            rs_max = float(rs_vals.max())
            rs_range = rs_max - rs_min
            rs_ylo = rs_min - rs_range * 0.2 if rs_range > 0 else rs_min - 1
            rs_yhi = rs_max + rs_range * 0.2 if rs_range > 0 else rs_max + 1
        else:
            rs_ylo, rs_yhi = -5, 5

        # RS曲线 + 零轴用同一个 ylim, 避免产生第二个Y轴
        rs_ylim = (rs_ylo, rs_yhi)
        add_plots.append(mpf.make_addplot(rs_df["rs"], panel=2, color="#2C3E50",
                                           width=1.5, ylabel="RS",
                                           ylim=rs_ylim))
        zero = pd.Series(0.0, index=df.index)
        add_plots.append(mpf.make_addplot(zero, panel=2, color="#95A5A6",
                                           width=0.8, linestyle="--",
                                           ylim=rs_ylim, secondary_y=False))

    fig, axes = mpf.plot(
        df,
        type="candle",
        style=STYLE,
        addplot=add_plots,
        volume=False,
        datetime_format='%m/%d',   # X轴只显示月/日, 年份在标题
        xrotation=0,                 # 水平标签, 不旋转
        figsize=(CHART_SIZE[0] / CHART_DPI, CHART_SIZE[1] / CHART_DPI),
        panel_ratios=(6, 2, 2),      # 主图占 60%, 量 20%, RS 20%
        tight_layout=True,
        returnfig=True,
        warn_too_much_data=LOOKBACK + 50,
    )

    # 标题放在主图 axes 顶部, 自动与K线左对齐
    axes[0].set_title(title, fontsize=9, ha='left', x=0.0, pad=2,
                      fontfamily='Microsoft YaHei')

    # 收紧边距 + Y轴顶部留白防重叠
    for ax in axes:
        ax.yaxis.set_tick_params(labelsize=7)
        ax.xaxis.set_tick_params(labelsize=7)
    # 主图 Y轴顶部加 8% padding, 防止最高蜡烛与标题重叠
    ax_main = axes[0]
    ylo, yhi = ax_main.get_ylim()
    ax_main.set_ylim(ylo, yhi + (yhi - ylo) * 0.08)
    fig.subplots_adjust(left=0.04, right=0.96, top=0.95, bottom=0.05, hspace=0.06)

    fig.savefig(str(out_path), dpi=CHART_DPI, bbox_inches="tight",
                facecolor="white", edgecolor="none")
    plt.close(fig)


def run_phase_a() -> list[dict]:
    """阶段 A：选样本 + 生成 K 线图。返回样本元数据列表。"""
    conn = sqlite3.connect(str(DB_PATH))
    try:
        samples = select_samples(conn)
        print(f"[Phase A] 选取 {len(samples)} 只验证样本:\n")
        for i, s in enumerate(samples, 1):
            print(f"  {i}. [{s['type']}] {s['ts_code']} {s['name']} ({s['date']})")

        results = []
        for i, s in enumerate(samples, 1):
            ts_code = s["ts_code"]
            signal_date = s["date"]
            print(f"\n  [{i}/{len(samples)}] 生成 {ts_code} ({signal_date}) 的图表...")

            df, rs_df = fetch_chart_data(conn, ts_code, signal_date)
            if df.empty:
                print(f"    ⚠ 无数据，跳过")
                continue

            png_path = OUTPUT_DIR / f"{ts_code}_{signal_date}.png"
            render_chart(df, rs_df, s, png_path)

            # 补充数据
            s["data_days"] = len(df)
            s["last_close"] = float(df["close"].iloc[-1])
            s["last_ma5"] = float(df["ma5"].iloc[-1]) if pd.notna(df["ma5"].iloc[-1]) else 0
            s["last_ma10"] = float(df["ma10"].iloc[-1]) if pd.notna(df["ma10"].iloc[-1]) else 0
            s["last_ma20"] = float(df["ma20"].iloc[-1]) if pd.notna(df["ma20"].iloc[-1]) else 0
            s["last_vol"] = float(df["vol"].iloc[-1])
            s["last_vol_ma5"] = float(df["vol_ma5"].iloc[-1]) if pd.notna(df["vol_ma5"].iloc[-1]) else 0
            s["last_vol_ratio"] = round(float(df["vol"].iloc[-1]) / s["last_vol_ma5"], 2) if s["last_vol_ma5"] > 0 else 0
            s["last_rs"] = float(rs_df["rs"].iloc[-1]) if not rs_df.empty and pd.notna(rs_df["rs"].iloc[-1]) else None
            # 250 日最高 / 120 日最低 (供 User Prompt) — 单独查询 250 天数据
            high_rows = conn.execute(
                "SELECT high FROM daily_indicators WHERE ts_code=? AND date<=? ORDER BY date DESC LIMIT 250",
                (ts_code, signal_date)
            ).fetchall()
            high_250 = max(float(r[0]) for r in high_rows) if high_rows else float(df["high"].max())
            low_120 = float(df["low"].min())
            s["high_250"] = high_250
            s["low_120"] = low_120
            s["drawdown"] = round((high_250 - s["last_close"]) / high_250 * 100, 1) if high_250 > 0 else 0
            s["png_path"] = str(png_path)
            results.append(s)

            print(f"    [OK] {len(df)} 天 -> {png_path.name}")

        # 保存元数据
        meta_path = OUTPUT_DIR / "samples_meta.json"
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"\n[Phase A] 完成。样本元数据: {meta_path}")
        print(f"  图表目录: {OUTPUT_DIR}")
        return results

    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════
#  阶段 B: Qwen API 调用
# ═══════════════════════════════════════════════════════════════

def image_to_base64(png_path: str) -> str:
    """将 PNG 编码为 base64 data URI。"""
    with open(png_path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def call_qwen_vision(png_path: str, meta: dict) -> dict:
    """调用 Qwen 多模态 API 对 K 线图评分。"""
    if not QWEN_API_KEY:
        return {"error": "QWEN_API_KEY 未配置"}

    # 日期格式化
    date_str = meta['date']
    if len(date_str) == 8 and date_str.isdigit():
        date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
    # 构建 User Prompt (不含任何引导性标签)
    rs_str = f"RS: {meta.get('last_rs', 0):+.2f}" if meta.get('last_rs') is not None else "RS: N/A"
    user_prompt = f"""股票：{meta['name']}（{meta['ts_code']}），日期 {date_str}。

补充数据：
  收盘: {meta.get('last_close', 0):.2f}  涨幅: {meta.get('pct_chg', 0) or 0:+.2f}%
  MA5: {meta.get('last_ma5', 0):.2f}  MA10: {meta.get('last_ma10', 0):.2f}  MA20: {meta.get('last_ma20', 0):.2f}
  成交量: {meta.get('last_vol', 0):.0f}手  Vol_MA5: {meta.get('last_vol_ma5', 0):.0f}手  量比: {meta.get('last_vol_ratio', 0):.2f}
  {rs_str}
  250日最高: {meta.get('high_250', 0):.2f}  当前回撤: {meta.get('drawdown', 0):.1f}%
  120日最低: {meta.get('low_120', 0):.2f}

请对以下五个维度逐项评分（5 档）：
  1. 趋势流畅度（极佳/流畅/一般/偏弱/松散）：趋势运行是否流畅自然？回调是否有节奏？
  2. 基底形态（极佳/优秀/一般/存疑/可疑）：VCP收缩是否自然？有无头肩顶/双顶？
  3. 量价配合（极佳/配合良好/一般/偏弱/背离）：上涨放量、回调缩量？还是放量滞涨？
  4. 风险信号（极佳/干净/有瑕疵/较多警示/明显警示）：连续长上影？缺口未补？吊颈线？
  5. 整体观感（极佳/积极/中性/偏弱/很差）：综合前四项，给人"蓄势待发"吗？

entry_analysis（50字内）：基于当前技术形态，如果考虑介入，属于哪一档？
- 回踩型：回踩哪条均线（MA5/MA10/MA20）可能获得支撑？给出具体价位。
- 突破型：需要突破什么价位确认？给出具体价位。
- 观望型：当前形态不适合介入的原因是什么？
entry_analysis 不在评分量表里，不影响五维度分数。

额外要求：在 observation 中指出这只股票最值得注意的一个特征（区别于"均线多头"这类通用描述），
例如特定的 K 线形态、某天的异常量、某个位置的回踩深度等。

先写盘面观察（100字内），再输出评分JSON。只返回JSON，不要任何解释文字或markdown包裹。"""

    image_b64 = image_to_base64(png_path)

    payload = {
        "model": QWEN_VL_MODEL,
        "temperature": 0,
        "max_tokens": 800,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                {"type": "text", "text": user_prompt}
            ]}
        ]
    }

    url = f"{QWEN_BASE_URL}/chat/completions"
    import urllib.request
    import urllib.error

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {QWEN_API_KEY}"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"].strip()
        return {"raw": content, "parsed": extract_json(content)}
    except Exception as e:
        return {"error": str(e), "raw": None, "parsed": None}


def extract_json(raw: str) -> dict:
    """三层降级提取 JSON。"""
    # 1. 直接解析
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # 2. 提取 ```json ... ``` 代码块
    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', raw, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    # 3. 提取第一个 { ... } 块
    m = re.search(r'\{.*\}', raw, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    return {"error": "JSON提取失败", "raw": raw[:300]}


def run_phase_b(meta_path: str = None):
    """阶段 B：读取 PNG，调 Qwen API 评分。"""
    if meta_path is None:
        meta_path = str(OUTPUT_DIR / "samples_meta.json")
    if not Path(meta_path).exists():
        print(f"[Phase B] ERROR: metadata not found: {meta_path}")
        print("  请先运行 --sample 生成图表")
        return

    with open(meta_path, "r", encoding="utf-8") as f:
        samples = json.load(f)

    if not QWEN_API_KEY:
        print("[Phase B] ERROR: QWEN_API_KEY not configured in .env")
        return

    print(f"[Phase B] 模型: {QWEN_VL_MODEL} | {len(samples)} 只待评分\n")

    results = []
    for i, s in enumerate(samples, 1):
        png = s.get("png_path", "")
        print(f"  [{i}/{len(samples)}] {s['ts_code']} {s['name']} ...", end=" ", flush=True)

        resp = call_qwen_vision(png, s)
        s["api_response"] = resp
        results.append(s)

        if "error" in resp and resp.get("parsed") is None:
            print(f"[FAIL] {resp['error'][:80]}")
        elif "error" in resp.get("parsed", {}):
            print(f"[WARN] JSON parse failed: {resp['parsed']['raw'][:60]}")
        else:
            parsed = resp.get("parsed", {})
            scores = parsed.get("scores", {})
            entry = parsed.get("entry_analysis", "")[:30]
            print(f"OK V1={scores.get('V1_趋势流畅度','?')} "
                  f"V2={scores.get('V2_基底形态','?')} "
                  f"V3={scores.get('V3_量价配合','?')}"
                  + (f"  entry={entry}..." if entry else ""))

        if i < len(samples):
            time.sleep(1.5)

    # 保存结果
    result_path = OUTPUT_DIR / "api_results.json"
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\n[Phase B] 完成。结果: {result_path}")

    # 汇总
    ok = sum(1 for r in results if r.get("api_response", {}).get("parsed")
             and "error" not in r["api_response"]["parsed"])
    fail = len(results) - ok
    print(f"  成功: {ok} | 失败: {fail}")


# ═══════════════════════════════════════════════════════════════
#  主入口
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    if "--sample" in args or "--all" in args:
        run_phase_a()

    if "--score" in args or "--all" in args:
        run_phase_b()

    if not args:
        print(__doc__)
        print("\n请指定运行阶段:")
        print("  --sample  阶段 A: 选样本 + 生成 K 线图")
        print("  --score   阶段 B: 调 Qwen API 评分")
        print("  --all     全部执行")
