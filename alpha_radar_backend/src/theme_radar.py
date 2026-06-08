"""
AlphaRadar V1 — 主线雷达模块 (盘后火控雷达)
=================================================
从 cache/snapshot_today.csv 读取全市场快照 (由 scan_market.py 生成) → TOP 100,
三维标签 (霸榜值 + K线情绪 + 趋势海拔),
AI语义聚类 → 绝对主线,
写入 SQLite top_100_history + ai_radar_reports

霸榜值查询策略 (三级降级):
  1. 优先 Supabase (云端跨天累积)
  2. 降级 SQLite (本地缓存)
  3. 冷启动: 霸榜值=0, 打印警告

用法:
    python theme_radar.py              # 正常运行
    python theme_radar.py --dry        # 干跑模式: 只打印不写库
"""

import sys
import json
import time
from pathlib import Path
from datetime import datetime, timedelta

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from db import get_connection, upsert_top_100_history, upsert_ai_radar_reports
from data_fetcher import DAILY_CACHE_DIR
from settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL
from settings import SUPABASE_URL, SUPABASE_KEY

# 快照文件路径
SNAPSHOT_FILE = Path(__file__).resolve().parent.parent / "cache" / "snapshot_today.csv"

# 默认交易日期
if len(sys.argv) > 1 and len(sys.argv[1]) == 8 and sys.argv[1].isdigit():
    TRADE_DATE = sys.argv[1]
else:
    TRADE_DATE = datetime.now().strftime("%Y%m%d")

DRY_RUN = "--dry" in sys.argv

# DeepSeek API 配置
API_TIMEOUT = 90  # 聚类 prompt 较长
MAX_RETRIES = 2


# ═══════════════════════════════════════════════════════════════════════════════
#  4a: TOP 100 提取
# ═══════════════════════════════════════════════════════════════════════════════

def get_top100_by_amount(snapshot_file: Path = None) -> pd.DataFrame:
    """从全市场实时快照中取成交额 TOP 100。"""
    fpath = snapshot_file or SNAPSHOT_FILE
    if not fpath.exists():
        print(f"[THEME] 错误: 快照文件不存在: {fpath}")
        print("  请先运行 scan_market.py 生成快照")
        return pd.DataFrame()

    df = pd.read_csv(fpath, dtype={"ts_code": str})
    if df.empty:
        print("[THEME] 错误: 快照文件为空")
        return pd.DataFrame()

    # 按成交额降序, 取 TOP 100
    df = df.sort_values("amount", ascending=False).head(100).reset_index(drop=True)
    df["rank"] = range(1, len(df) + 1)
    print(f"[THEME] TOP 100 提取完成, 成交额门槛: {df['amount'].iloc[-1]:.0f} 千元")
    return df


# ═══════════════════════════════════════════════════════════════════════════════
#  4b: 三维标签计算
# ═══════════════════════════════════════════════════════════════════════════════

def _query_dominance_supabase(codes: list, trade_date: str, days: int = 5) -> dict:
    """从 Supabase 查询近 N 天 TOP100 霸榜值。"""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return {}

    try:
        from supabase import create_client
        client = create_client(SUPABASE_URL, SUPABASE_KEY)

        # 计算 5 天前的日期
        dt = datetime.strptime(trade_date, "%Y%m%d")
        start_dt = dt - timedelta(days=days * 2)  # 多取几天覆盖非交易日
        start_date = start_dt.strftime("%Y%m%d")

        result = (
            client.table("top_100_history")
            .select("ts_code")
            .gte("date", start_date)
            .lte("date", trade_date)
            .in_("ts_code", codes)
            .execute()
        )

        if not result.data:
            return {}

        # 统计每只股票出现次数
        counts = {}
        for row in result.data:
            tc = row["ts_code"]
            counts[tc] = counts.get(tc, 0) + 1

        return counts

    except Exception as e:
        print(f"[THEME] Supabase 霸榜查询失败: {e}")
        return {}


def _query_dominance_sqlite(conn, codes: list, trade_date: str, days: int = 5) -> dict:
    """从 SQLite 查询近 N 天 TOP100 霸榜值。"""
    dt = datetime.strptime(trade_date, "%Y%m%d")
    start_dt = dt - timedelta(days=days * 2)
    start_date = start_dt.strftime("%Y%m%d")

    placeholders = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT ts_code, COUNT(*) as cnt FROM top_100_history "
        f"WHERE date >= ? AND date <= ? AND ts_code IN ({placeholders}) "
        f"GROUP BY ts_code",
        [start_date, trade_date] + codes,
    ).fetchall()

    return {r[0]: r[1] for r in rows}


def _compute_kline_mood(row: dict) -> str:
    """K线情绪底色判定。

    实体比例 = |close-open| / (high-low)
    - 实体>0.6 且涨>3% → [坚实大阳]
    - 跌>3% → [实体大阴]
    - 实体<0.3 且 high>>close → [长上影诱多]
    - 其他 → [中性]
    """
    open_p = float(row.get("open", 0))
    close = float(row.get("close", 0))
    high = float(row.get("high", 0))
    low = float(row.get("low", 0))
    pct_chg = float(row.get("pct_chg", 0))

    amplitude = high - low
    if amplitude <= 0:
        return "一字板"

    body_ratio = abs(close - open_p) / amplitude

    if body_ratio > 0.6 and pct_chg > 3:
        return "坚实大阳"
    elif pct_chg < -3:
        return "实体大阴"
    elif body_ratio < 0.3 and (high - max(close, open_p)) > amplitude * 0.5:
        return "长上影诱多"
    elif body_ratio < 0.3:
        return "十字星"
    elif pct_chg > 5:
        return "大阳突破"
    elif pct_chg < -5:
        return "大阴破位"
    else:
        return "中性"


def _compute_altitude(ts_code: str) -> tuple:
    """趋势海拔计算。

    (250日最高 - close) / 250日最高
    <15% 且站上MA60 → [右侧新高附近]
    在MA60下且>30% → [左侧超跌脉冲]
    其他 → [中间地带]

    返回: (label, altitude_pct)
    """
    cache_file = DAILY_CACHE_DIR / f"{ts_code}.csv"
    if not cache_file.exists():
        return "无数据", 0

    try:
        df = pd.read_csv(cache_file, dtype={"trade_date": str})
        df = df.sort_values("trade_date").reset_index(drop=True)

        if len(df) < 60:
            return "数据不足", 0

        close = df["close"]
        high = df["high"]

        # 250日最高
        high_250 = high.iloc[-min(250, len(high)):].max()
        cur_close = close.iloc[-1]

        # 回撤幅度
        altitude = round((high_250 - cur_close) / high_250 * 100, 1) if high_250 > 0 else 0

        # MA60
        ma60 = close.rolling(60).mean().iloc[-1]
        above_ma60 = cur_close > ma60 if pd.notna(ma60) else False

        if altitude < 15 and above_ma60:
            return "右侧新高附近", altitude
        elif not above_ma60 and altitude > 30:
            return "左侧超跌脉冲", altitude
        elif above_ma60:
            return "多头区间", altitude
        else:
            return "弱势区间", altitude

    except Exception:
        return "计算异常", 0


def compute_3d_labels(top100: pd.DataFrame, conn) -> list:
    """为 TOP 100 每只股票计算三维标签。

    1. 历史霸榜值: 近 5 天上榜次数
    2. K线情绪底色
    3. 趋势海拔
    """
    codes = top100["ts_code"].tolist()

    # ── 霸榜值查询 (三级降级) ──
    print("[THEME] 查询霸榜值...")
    dominance = _query_dominance_supabase(codes, TRADE_DATE)
    source = "Supabase"

    if not dominance:
        print("[THEME] Supabase 无数据, 降级到 SQLite")
        dominance = _query_dominance_sqlite(conn, codes, TRADE_DATE)
        source = "SQLite"

    if not dominance:
        print(f"[WARN] 霸榜值冷启动: 所有标的均为 [新晋/插班生], 5天后数据将自动累积")
        source = "冷启动"
    else:
        print(f"[THEME] 霸榜值来源: {source}, 有数据: {len(dominance)} 只")

    # ── 逐只计算 ──
    labeled = []
    for _, row in top100.iterrows():
        ts_code = row["ts_code"]
        name = row.get("name", "")

        # 维度1: 霸榜值
        dom_count = dominance.get(ts_code, 0)
        if dom_count >= 3:
            dom_label = "常驻中军"
        elif dom_count >= 1:
            dom_label = "插班生"
        else:
            dom_label = "新晋"

        # 维度2: K线情绪
        mood = _compute_kline_mood(row.to_dict())

        # 维度3: 趋势海拔
        alt_label, alt_pct = _compute_altitude(ts_code)

        labeled.append({
            "rank": int(row.get("rank", 0)),
            "ts_code": ts_code,
            "name": name,
            "amount": round(float(row.get("amount", 0)), 0),
            "pct_chg": round(float(row.get("pct_chg", 0)), 2),
            "close": round(float(row.get("close", 0)), 2),
            "dominance_count": dom_count,
            "dominance_label": dom_label,
            "kline_mood": mood,
            "altitude_label": alt_label,
            "altitude_pct": alt_pct,
        })

    return labeled


# ═══════════════════════════════════════════════════════════════════════════════
#  4c: AI 语义聚类
# ═══════════════════════════════════════════════════════════════════════════════

def _build_clustering_prompt(labeled_top100: list) -> str:
    """构建 AI 聚类 Prompt。"""

    # 压缩数据为紧凑文本
    lines = []
    for s in labeled_top100:
        lines.append(
            f"#{s['rank']} {s['name']}({s['ts_code']}) "
            f"涨幅{s['pct_chg']:+.1f}% 额{s['amount']/10000:.0f}千万 "
            f"[{s['dominance_label']}][{s['kline_mood']}][{s['altitude_label']}]"
        )

    data_text = "\n".join(lines)

    prompt = f"""你是 AlphaRadar 主线雷达分析师。以下是今日 A 股成交额 TOP 100 的三维标签数据:

{data_text}

## 分析规则

### 规则一: 聚类定性
- **绝对主线**: 同一概念/板块 >= 5 只股票进入 TOP100, 且有 [常驻中军] 坐镇
- **新主线发车**: 同一概念 3-4 只, 且多为 [新晋] 或 [插班生], 首次集体上榜
- **轮动噪音**: 同概念仅 1-2 只, 或分散在不同概念中

### 规则二: 概念命名
用游资风格命名, 如 "AI算力军团", "新能源三剑客", "军工老炮儿", "消费复苏先锋"

### 规则三: 输出格式
严格按以下 JSON 返回, 不要其他文字:
{{
  "absolute_mainlines": [
    {{
      "name": "概念名称",
      "stocks": ["股票1", "股票2", ...],
      "reason": "一句话理由",
      "strength": "strong" | "medium" | "weak"
    }}
  ],
  "emerging_themes": [
    {{
      "name": "概念名称",
      "stocks": ["股票1", "股票2"],
      "reason": "一句话理由"
    }}
  ],
  "market_style_summary": "今日市场风格一句话总结",
  "top3_attention": ["最值得关注3只股票及理由"]
}}"""
    return prompt


def call_ai_clustering(labeled_top100: list) -> dict:
    """调用 DeepSeek API 进行 AI 语义聚类。"""
    if not DEEPSEEK_API_KEY:
        print("[THEME] DEEPSEEK_API_KEY 未配置, 跳过 AI 聚类")
        return {}

    prompt = _build_clustering_prompt(labeled_top100)

    if DRY_RUN:
        print("\n[THEME] === AI 聚类 Prompt ===")
        print(prompt[:3000])
        print("=== END ===\n")
        return {"dry_run": True, "prompt_length": len(prompt)}

    import urllib.request
    import urllib.error

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是 AlphaRadar 主线雷达, 只返回JSON格式。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 1500,
        "thinking": {"type": "disabled"},
    }).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))

            content = body["choices"][0]["message"]["content"].strip()
            # 提取 JSON
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
            result = json.loads(content)
            return result

        except Exception as e:
            if attempt < MAX_RETRIES:
                print(f"[THEME] AI 聚类失败 ({attempt}/{MAX_RETRIES}): {e}, 重试...")
                time.sleep(3)
            else:
                print(f"[THEME] AI 聚类最终失败: {e}")
                return {"error": str(e)}

    return {"error": "未知错误"}


# ═══════════════════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════════════════

def run_theme_radar(trade_date: str = None, dry_run: bool = False):
    """主线雷达主流程。"""
    if trade_date:
        global TRADE_DATE
        TRADE_DATE = trade_date
    if dry_run:
        global DRY_RUN
        DRY_RUN = True

    print(f"\n{'='*60}")
    print(f"AlphaRadar V1 — 主线雷达  [{TRADE_DATE}]")
    if DRY_RUN:
        print("[DRY RUN] 干跑模式, 不写库")
    print(f"{'='*60}")

    conn = get_connection()
    try:
        # 1. TOP 100 提取
        print("\n[THEME] Step 1: TOP 100 提取...")
        top100 = get_top100_by_amount()
        if top100.empty:
            print("[THEME] 无数据, 退出")
            return None

        # 2. 三维标签
        print("\n[THEME] Step 2: 三维标签计算...")
        labeled = compute_3d_labels(top100, conn)
        print(f"  {len(labeled)} 只股票标签完成")

        # 打印 TOP 20 摘要
        print(f"\n  {'排名':>4} {'名称':<8} {'涨幅':>6} {'成交额':>8} {'霸榜':>6} {'K线':>8} {'海拔':>10}")
        print(f"  {'-'*60}")
        for s in labeled[:20]:
            print(
                f"  {s['rank']:>4} {s['name']:<8} "
                f"{s['pct_chg']:>+5.1f}% "
                f"{s['amount']/10000:>6.0f}千万 "
                f"{s['dominance_label']:>6} "
                f"{s['kline_mood']:>8} "
                f"{s['altitude_label']:>10}"
            )

        # 3. AI 聚类
        print(f"\n[THEME] Step 3: AI 语义聚类...")
        clusters = call_ai_clustering(labeled)

        if clusters and "error" not in clusters:
            print(f"  [OK] AI 聚类完成")
            mains = clusters.get("absolute_mainlines", [])
            emerging = clusters.get("emerging_themes", [])
            summary = clusters.get("market_style_summary", "")

            if mains:
                print(f"\n  ★ 绝对主线 ({len(mains)} 条):")
                for m in mains:
                    stocks_str = ", ".join(m.get("stocks", [])[:5])
                    print(f"    [{m.get('strength','?')}] {m.get('name','?')}: {stocks_str}")
                    print(f"      → {m.get('reason','')}")

            if emerging:
                print(f"\n  ★ 新主线发车 ({len(emerging)} 条):")
                for e in emerging:
                    stocks_str = ", ".join(e.get("stocks", [])[:3])
                    print(f"    {e.get('name','?')}: {stocks_str}")

            if summary:
                print(f"\n  ★ 市场风格: {summary}")

        # 4. 写入 SQLite
        if not DRY_RUN:
            print(f"\n[THEME] Step 4: 写入 SQLite...")

            # 4a: TOP 100 历史 (霸榜值累积)
            history_rows = []
            for s in labeled:
                history_rows.append({
                    "date": TRADE_DATE,
                    "ts_code": s["ts_code"],
                    "name": s["name"],
                    "amount": s["amount"],
                    "pct_chg": s["pct_chg"],
                })
            upsert_top_100_history(conn, history_rows)
            print(f"  top_100_history: {len(history_rows)} 行写入")

            # 4b: AI 雷达报告
            report_row = {
                "date": TRADE_DATE,
                "market_summary": clusters.get("market_style_summary", ""),
                "theme_clusters": json.dumps(clusters, ensure_ascii=False),
                "traffic_light": "",  # 由 market_radar 填充
                "style_analysis": "",
                "generated_at": datetime.now().isoformat(),
            }
            upsert_ai_radar_reports(conn, report_row)
            print(f"  ai_radar_reports: 已写入 ({TRADE_DATE})")

            conn.commit()
            print(f"  [OK] SQLite 写入完成")
        else:
            print(f"\n[THEME] Step 4: [SKIP] 干跑模式不写库")

        print(f"\n{'='*60}")
        print(f"[THEME] 主线雷达完成")
        print(f"{'='*60}")

        return {
            "top100_labeled": labeled,
            "clusters": clusters,
        }

    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    run_theme_radar(dry_run=DRY_RUN)
