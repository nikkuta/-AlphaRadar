"""
AlphaRadar V3.13 — 信号池板块雷达
=================================
基于近 N 日 signals 的 AI 概念标签做统计，可选 LLM 合并同义概念并生成人话摘要，
结果写入 ai_radar_reports.signal_theme_summary。

用法:
    python scripts/signal_theme_summary.py 20260703 --days 5
    python scripts/signal_theme_summary.py 20260703 --days 5 --llm --save
"""
import sys
import io
import json
import sqlite3
import argparse
from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict, Counter

import requests

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [str(_PROJECT_ROOT), _SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection, upsert_ai_radar_reports  # noqa: E402
from settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="信号池板块雷达（统计版）")
    parser.add_argument(
        "date",
        nargs="?",
        default=datetime.now().strftime("%Y%m%d"),
        help="目标日期 YYYYMMDD",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=5,
        help="回溯交易日数（默认 5）",
    )
    parser.add_argument(
        "--min-mentions",
        type=int,
        default=2,
        help="概念最少出现次数才展示（默认 2）",
    )
    parser.add_argument(
        "--top-n",
        type=int,
        default=10,
        help="每类展示前 N 个板块（默认 10，0 表示全部）",
    )
    parser.add_argument(
        "--json-output",
        type=str,
        default=None,
        help="将完整 JSON 结果写入指定文件",
    )
    parser.add_argument(
        "--llm",
        action="store_true",
        help="调用 DeepSeek 生成概念合并 + 人话摘要",
    )
    parser.add_argument(
        "--llm-model",
        type=str,
        default="deepseek-chat",
        help="LLM 模型（默认 deepseek-chat）",
    )
    parser.add_argument(
        "--save",
        action="store_true",
        help="将结果写入 ai_radar_reports.signal_theme_summary",
    )
    return parser.parse_args()


def _get_trading_dates(conn: sqlite3.Connection, end_date: str, n: int) -> list[str]:
    """从 daily_indicators 取近 n 个交易日（含 end_date）。"""
    cursor = conn.execute(
        "SELECT DISTINCT date FROM daily_indicators WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (end_date, n),
    )
    rows = cursor.fetchall()
    return sorted([r[0] for r in rows], reverse=False)  # 旧 → 新


def _load_signals(conn: sqlite3.Connection, dates: list[str]) -> list[dict]:
    """加载指定日期 signals，解析 ai_concepts。"""
    if not dates:
        return []
    placeholders = ",".join("?" * len(dates))
    query = f"""
        SELECT date, ts_code, name, scoring_json, pct_chg, amount
        FROM signals
        WHERE date IN ({placeholders}) AND is_hidden = 0
        ORDER BY date, ts_code
    """
    cursor = conn.execute(query, dates)
    rows = cursor.fetchall()

    signals = []
    for r in rows:
        date, ts_code, name, scoring_json, pct_chg, amount = r
        concepts = []
        if scoring_json:
            try:
                sj = json.loads(scoring_json)
                concepts_obj = sj.get("scoring_engine", {}).get("ai_concepts", [])
                if isinstance(concepts_obj, list):
                    concepts = [str(c.get("tag", c)) for c in concepts_obj if c]
            except Exception:
                pass

        signals.append({
            "date": date,
            "ts_code": ts_code,
            "name": name,
            "concepts": concepts,
            "pct_chg": pct_chg or 0,
            "amount": amount or 0,
        })
    return signals


def _save_to_db(date: str, result: dict) -> None:
    """把结果写入 ai_radar_reports.signal_theme_summary。"""
    conn = get_connection()
    try:
        upsert_ai_radar_reports(
            conn,
            {
                "date": date,
                "market_summary": "",
                "theme_clusters": "",
                "signal_theme_summary": json.dumps(result, ensure_ascii=False),
                "traffic_light": "",
                "style_analysis": "",
                "generated_at": datetime.now().isoformat(),
            },
        )
        conn.commit()
        print(f"\n[OK] 已写入 ai_radar_reports.signal_theme_summary date={date}")
    finally:
        conn.close()


def _analyze(signals: list[dict], min_mentions: int) -> dict:
    """统计分析板块/概念热度。"""
    if not signals:
        return {"error": "无信号数据"}

    dates = sorted({s["date"] for s in signals})
    n_days = len(dates)
    split_idx = max(1, n_days // 2)
    early_dates = set(dates[:split_idx])
    recent_dates = set(dates[split_idx:])

    # 概念 → 每日出现次数
    theme_by_day = defaultdict(lambda: defaultdict(int))
    # 概念 → 股票列表（去重）
    theme_stocks = defaultdict(dict)
    # 概念 → 总次数
    theme_total = Counter()

    for s in signals:
        for c in s["concepts"]:
            theme_by_day[c][s["date"]] += 1
            theme_total[c] += 1
            theme_stocks[c][s["ts_code"]] = s["name"]

    # 过滤低频概念
    themes = {c for c, cnt in theme_total.items() if cnt >= min_mentions}

    # 分类
    emerging = []      # 近期出现且早期没有
    persistent = []    # 多日持续出现
    cooling = []       # 早期有，近期无

    for c in sorted(themes):
        days = set(theme_by_day[c].keys())
        early_cnt = sum(theme_by_day[c][d] for d in days if d in early_dates)
        recent_cnt = sum(theme_by_day[c][d] for d in days if d in recent_dates)
        stocks = theme_stocks[c]

        info = {
            "theme": c,
            "total_mentions": theme_total[c],
            "active_days": sorted(days),
            "recent_mentions": recent_cnt,
            "early_mentions": early_cnt,
            "stocks": list(stocks.values())[:8],
            "stock_count": len(stocks),
        }

        if recent_cnt > 0 and early_cnt == 0:
            emerging.append(info)
        elif recent_cnt > 0 and early_cnt > 0:
            persistent.append(info)
        elif early_cnt > 0 and recent_cnt == 0:
            cooling.append(info)

    # 简单排序：总次数降序
    emerging.sort(key=lambda x: (-x["recent_mentions"], -x["total_mentions"]))
    persistent.sort(key=lambda x: (-x["total_mentions"], -len(x["active_days"])))
    cooling.sort(key=lambda x: -x["total_mentions"])

    return {
        "date_range": f"{dates[0]} ~ {dates[-1]}",
        "total_signals": len(signals),
        "unique_stocks": len({s["ts_code"] for s in signals}),
        "emerging": emerging,
        "persistent": persistent,
        "cooling": cooling,
    }


def _print_report(result: dict, top_n: int = 10) -> None:
    """打印_readable 报告。"""
    if "error" in result:
        print(f"[ERROR] {result['error']}")
        return

    print("=" * 60)
    print("信号池板块雷达（统计版 / 无 LLM）")
    print(f"时间窗口: {result['date_range']}")
    print(f"信号总数: {result['total_signals']} 只（去重 {result['unique_stocks']} 只）")
    print("=" * 60)

    def _slice(items):
        if top_n <= 0:
            return items
        return items[:top_n]

    print("\n🔥 新兴板块（近半窗口首次出现）")
    if result["emerging"]:
        for t in _slice(result["emerging"]):
            print(f"  • {t['theme']}: 近段 {t['recent_mentions']} 次 / 累计 {t['total_mentions']} 次 / 涉及 {t['stock_count']} 只")
            print(f"    标的: {', '.join(t['stocks'])}")
    else:
        print("  无")

    print("\n📈 持续板块（前后半窗口均有出现）")
    if result["persistent"]:
        for t in _slice(result["persistent"]):
            print(f"  • {t['theme']}: 近段 {t['recent_mentions']} 次 / 早期 {t['early_mentions']} 次 / 涉及 {t['stock_count']} 只")
            print(f"    标的: {', '.join(t['stocks'])}")
    else:
        print("  无")

    print("\n🧊 降温板块（仅早期出现）")
    if result["cooling"]:
        for t in _slice(result["cooling"]):
            print(f"  • {t['theme']}: 早期 {t['early_mentions']} 次 / 涉及 {t['stock_count']} 只")
            print(f"    标的: {', '.join(t['stocks'])}")
    else:
        print("  无")

    print("\n" + "=" * 60)


def _generate_llm_summary(result: dict, date: str, model: str = "deepseek-chat") -> str:
    """调用 DeepSeek 合并同义概念并生成人话摘要。"""
    if not DEEPSEEK_API_KEY:
        return "[LLM] DEEPSEEK_API_KEY 未配置，跳过摘要生成"

    url = f"{DEEPSEEK_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }

    payload_input = {
        "date_range": result["date_range"],
        "total_signals": result["total_signals"],
        "emerging": [{"theme": t["theme"], "mentions": t["total_mentions"], "stocks": t["stocks"]} for t in result["emerging"]],
        "persistent": [{"theme": t["theme"], "mentions": t["total_mentions"], "early": t["early_mentions"], "recent": t["recent_mentions"], "stocks": t["stocks"]} for t in result["persistent"]],
        "cooling": [{"theme": t["theme"], "mentions": t["total_mentions"], "stocks": t["stocks"]} for t in result["cooling"]],
    }

    system_prompt = """你是一位 A 股短线复盘助手。请基于提供的信号池概念统计数据，完成两件事：

1. 合并同义/上下位概念：
   - 把"半导体设备"、"半导体材料"、"功率半导体"、"IGBT"、"汽车芯片"、"AI芯片"、"EDA"、"芯片设计"等统一合并到"半导体"下
   - 把"新能源汽车"、"新能源车"、"汽车零部件"、"汽车电子"、"充电桩"、"锂电池"等统一合并到"汽车产业链"下
   - 把"创新药"、"生物医药"、"抗癌药"、"ADC"、"双抗"等统一合并到"创新药/医药"下
   - 其他你认为明显同义或强相关的概念也请合并

2. 输出一段不超过 200 字的人话摘要，要求：
   - 指出近半窗口**新出现**的板块
   - 指出**持续活跃**的板块
   - 指出**降温**的板块
   - 给出 1-2 条简洁的选股启示

输出格式要求：
- 先用 2-3 个 bullet 列出合并后的大类
- 最后一段是"总结"
- 不要列出所有细类，只保留值得注意的
"""

    user_prompt = f"""信号池板块统计数据（截至 {date}）：

{json.dumps(payload_input, ensure_ascii=False, indent=2)}

请合并同义概念并生成摘要。"""

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 500,
    }

    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=60)
        if resp.status_code != 200:
            return f"[LLM] API 错误 {resp.status_code}: {resp.text[:200]}"
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"[LLM] 调用失败: {e}"


def main():
    args = _parse_args()
    date = args.date
    days = args.days
    min_mentions = args.min_mentions

    if len(date) != 8 or not date.isdigit():
        print(f"[ERROR] 日期格式错误: {date}")
        sys.exit(1)

    conn = get_connection()
    try:
        trading_dates = _get_trading_dates(conn, date, days)
        if len(trading_dates) < days:
            print(f"[WARN] 仅取到 {len(trading_dates)} 个交易日，不足 {days} 天")

        signals = _load_signals(conn, trading_dates)
        result = _analyze(signals, min_mentions)
        _print_report(result, top_n=args.top_n)

        if args.llm:
            print("\n🤖 LLM 合并摘要")
            print("-" * 60)
            summary = _generate_llm_summary(result, date, model=args.llm_model)
            print(summary)
            print("-" * 60)
            result["llm_summary"] = summary

        if args.json_output:
            with open(args.json_output, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            print(f"\n[OK] JSON 已写入: {args.json_output}")

        if args.save:
            _save_to_db(date, result)

    finally:
        conn.close()


if __name__ == "__main__":
    main()
