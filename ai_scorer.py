"""
AlphaRadar V1 — AI 打分模块
==============================
接入 DeepSeek API（兼容 OpenAI 协议），对 signals 表中的信号进行
AI 置信度评估，结果回写 SQLite。

用法：
    python ai_scorer.py 20260606           # 对指定日期的信号打分
    python ai_scorer.py 20260606 --dry     # 干跑模式：只生成prompt，不调API
    python ai_scorer.py --all              # 对所有未打分信号打分
    python ai_scorer.py --status           # 查看打分进度

前置条件：
    在 alpha_radar_backend/config/.env 中设置：
        DEEPSEEK_API_KEY=sk-xxxxxxxxxxxx
    （可选）
        DEEPSEEK_BASE_URL=https://api.deepseek.com
        DEEPSEEK_MODEL=deepseek-chat
"""

import sys
import json
import time
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent
_SRC_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from db import get_connection
from settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL

# ── 常量 ──────────────────────────────────────────────────────────────────────
API_TIMEOUT = 30          # 单次请求超时秒数
RATE_LIMIT_SLEEP = 1.5    # 两次请求间隔（秒），避免触发限流
MAX_RETRIES = 2           # 失败重试次数


# ═══════════════════════════════════════════════════════════════════════════════
#  Prompt 构建
# ═══════════════════════════════════════════════════════════════════════════════

def build_prompt(signal_row: dict) -> str:
    """将单条信号记录构建为 AI 评估 prompt。"""
    return f"""你是一位专业的A股技术面分析师。请根据以下量化数据，评估该股票的短期交易价值。

## 基本信息
- 股票: {signal_row.get('name', '')} ({signal_row.get('ts_code', '')})
- 行业: {signal_row.get('industry', '')}
- 日期: {signal_row.get('date', '')}

## 价格数据
- 收盘: {signal_row.get('close', 0):.2f} | 开盘: {signal_row.get('open', 0):.2f}
- 最高: {signal_row.get('high', 0):.2f} | 最低: {signal_row.get('low', 0):.2f}
- 涨幅: {signal_row.get('pct_chg', 0):.2f}%

## 均线系统
- MA5: {_f(signal_row.get('ma5'))} | MA10: {_f(signal_row.get('ma10'))}
- MA20: {_f(signal_row.get('ma20'))} | MA60: {_f(signal_row.get('ma60'))}
- EMA5: {_f(signal_row.get('ema5'))} | EMA13: {_f(signal_row.get('ema13'))}
- 乖离EMA5: {_f(signal_row.get('bias_ema5'))}% | 乖离EMA13: {_f(signal_row.get('bias_ema13'))}%

## 量能
- 量比: {_f(signal_row.get('vol_ratio'))} | RS动量: {_f(signal_row.get('rs_rating'))}%

## K线形态
- 实体: {_f(signal_row.get('body'))} | 上影线: {_f(signal_row.get('upper_shadow'))} | 下影线: {_f(signal_row.get('lower_shadow'))}
- 振幅: {_f(signal_row.get('amplitude'))}%
- 十字星: {_b(signal_row.get('is_doji'))} | 阳十字星: {_b(signal_row.get('is_yang_doji'))}
- 大阳线: {_b(signal_row.get('is_big_yang'))} | 涨停: {_b(signal_row.get('is_limit_up'))}
- 波动收缩: {_b(signal_row.get('volatility_contraction'))}

## 策略判定
策略来源: {signal_row.get('strategy', '')}
模式阶段: {signal_row.get('pattern_stage', '') or '无'}

请综合以上数据，给出你的评估。严格按以下JSON格式返回，不要附加任何其他文字：
{{"confidence_score": 75, "ai_reason": "MA20多头排列，百日新高确认，量比温和，短期动量强劲"}}

评分标准：
- 0-30: 信号质量差，不建议介入
- 31-60: 信号一般，需额外确认
- 61-80: 信号良好，值得跟踪
- 81-100: 信号极强，高概率机会"""


def _f(val, digits=2):
    """格式化浮点数，None 显示 '-'"""
    if val is None:
        return "-"
    try:
        return f"{float(val):.{digits}f}"
    except (ValueError, TypeError):
        return str(val)


def _b(val):
    """布尔值显示为 是/否"""
    return "是" if val else "否"


# ═══════════════════════════════════════════════════════════════════════════════
#  DeepSeek API 调用
# ═══════════════════════════════════════════════════════════════════════════════

def _call_deepseek(prompt: str) -> dict:
    """调用 DeepSeek API，返回解析后的 JSON dict。

    返回格式: {"confidence_score": int, "ai_reason": str}
    失败时返回: {"confidence_score": 0, "ai_reason": "ERROR: ..."}
    """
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
            {"role": "system", "content": "你是专业A股技术分析师，只返回JSON格式。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 200,
        "thinking": {"type": "disabled"},  # V4-Pro 默认开启 thinking，关闭以获取纯 JSON
    }).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))

            content = body["choices"][0]["message"]["content"].strip()
            # 提取 JSON（兼容 ```json ... ``` 包裹）
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
            result = json.loads(content)
            # 校验字段
            if "confidence_score" not in result:
                result["confidence_score"] = 0
            if "ai_reason" not in result:
                result["ai_reason"] = "API返回格式异常"
            return result

        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            if attempt < MAX_RETRIES:
                print(f"    [RETRY] HTTP {e.code}，{RATE_LIMIT_SLEEP}s 后重试...")
                time.sleep(RATE_LIMIT_SLEEP * 2)
            else:
                return {"confidence_score": 0, "ai_reason": f"ERROR: HTTP {e.code} {err_body}"}

        except Exception as e:
            if attempt < MAX_RETRIES:
                print(f"    [RETRY] {e}，{RATE_LIMIT_SLEEP}s 后重试...")
                time.sleep(RATE_LIMIT_SLEEP * 2)
            else:
                return {"confidence_score": 0, "ai_reason": f"ERROR: {e}"}

    return {"confidence_score": 0, "ai_reason": "ERROR: 未知错误"}


# ═══════════════════════════════════════════════════════════════════════════════
#  核心打分逻辑
# ═══════════════════════════════════════════════════════════════════════════════

def _get_unscored_signals(conn, date: str = None) -> list:
    """获取未打分（confidence_score=0）的信号记录。"""
    if date:
        query = "SELECT * FROM signals WHERE date = ? ORDER BY ts_code"
        cursor = conn.execute(query, (date,))
    else:
        query = "SELECT * FROM signals WHERE confidence_score = 0 ORDER BY date DESC, ts_code"
        cursor = conn.execute(query)
    cols = [d[0] for d in cursor.description]
    rows = cursor.fetchall()
    return [dict(zip(cols, r)) for r in rows]


def _update_score(conn, date: str, ts_code: str, score: float, reason: str):
    """更新单条信号的 AI 打分结果。"""
    conn.execute(
        """UPDATE signals
           SET confidence_score = ?, ai_reason = ?
           WHERE date = ? AND ts_code = ?""",
        (score, reason, date, ts_code),
    )


def score_signals(date: str = None, dry_run: bool = False):
    """对信号进行 AI 打分。

    参数:
        date: 指定日期 (YYYYMMDD)，None 则处理所有未打分记录
        dry_run: 干跑模式，只打印 prompt 不调 API
    """
    if not dry_run and not DEEPSEEK_API_KEY:
        print("[ERROR] 未配置 DEEPSEEK_API_KEY")
        print("  请在 alpha_radar_backend/config/.env 中添加：")
        print("  DEEPSEEK_API_KEY=sk-xxxxxxxxxxxx")
        return

    conn = get_connection()
    try:
        signals = _get_unscored_signals(conn, date)

        if not signals:
            target = date or "所有日期"
            print(f"[INFO] {target} 无待打分信号（已全部打分或无数据）")
            return

        target = date or "所有日期"
        print(f"[AI] 目标: {target} | 待打分: {len(signals)} 条")
        if dry_run:
            print("[AI] === 干跑模式 ===\n")

        scored = 0
        errors = 0

        for i, sig in enumerate(signals, 1):
            ts_code = sig["ts_code"]
            name = sig.get("name", "")
            sig_date = sig["date"]
            pct = round(i / len(signals) * 100, 1)

            prompt = build_prompt(sig)

            if dry_run:
                if i == 1:
                    print(f"--- Prompt 示例 ({ts_code} {name}) ---")
                    print(prompt)
                    print("--- END ---\n")
                print(f"  [{i}/{len(signals)}] {sig_date} {ts_code} {name} [SKIP-DRY]")
                continue

            print(f"  [{i}/{len(signals)}] ({pct}%) {sig_date} {ts_code} {name} ...", end="")

            result = _call_deepseek(prompt)
            score = int(result.get("confidence_score", 0))
            reason = result.get("ai_reason", "")

            if reason.startswith("ERROR"):
                errors += 1
                print(f" FAIL ({reason})")
            else:
                _update_score(conn, sig_date, ts_code, score, reason)
                conn.commit()
                scored += 1
                print(f" {score}分 | {reason[:40]}")

            # 限流
            if i < len(signals):
                time.sleep(RATE_LIMIT_SLEEP)

        # 汇总
        print(f"\n[AI] 打分完成 | 成功: {scored} | 失败: {errors} | 总计: {len(signals)}")

    finally:
        conn.close()


def show_status():
    """显示打分进度概览。"""
    conn = get_connection()
    try:
        # 按日期统计
        rows = conn.execute("""
            SELECT date,
                   COUNT(*) as total,
                   SUM(CASE WHEN confidence_score > 0 THEN 1 ELSE 0 END) as scored,
                   ROUND(AVG(CASE WHEN confidence_score > 0 THEN confidence_score END), 1) as avg_score
            FROM signals
            GROUP BY date
            ORDER BY date DESC
        """).fetchall()

        if not rows:
            print("[STATUS] signals 表为空")
            return

        print("=" * 65)
        print("AlphaRadar V1 — AI 打分进度")
        print("=" * 65)
        print(f"{'日期':<12} {'总数':>6} {'已打分':>8} {'未打分':>8} {'平均分':>8}")
        print("-" * 65)

        total_all = 0
        scored_all = 0
        for date, total, scored_count, avg_score in rows:
            unscored = total - scored_count
            avg_str = f"{avg_score:.1f}" if avg_score else "-"
            print(f"{date:<12} {total:>6} {scored_count:>8} {unscored:>8} {avg_str:>8}")
            total_all += total
            scored_all += scored_count

        print("-" * 65)
        print(f"{'合计':<12} {total_all:>6} {scored_all:>8} {total_all - scored_all:>8}")
        print("=" * 65)

        # 分数分布
        dist = conn.execute("""
            SELECT
                CASE
                    WHEN confidence_score = 0 THEN '未打分'
                    WHEN confidence_score <= 30 THEN '0-30 差'
                    WHEN confidence_score <= 60 THEN '31-60 一般'
                    WHEN confidence_score <= 80 THEN '61-80 良好'
                    ELSE '81-100 极强'
                END as tier,
                COUNT(*) as cnt
            FROM signals
            GROUP BY tier
            ORDER BY tier
        """).fetchall()

        if dist:
            print("\n[分数分布]")
            for tier, cnt in dist:
                print(f"  {tier}: {cnt} 只")

    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    if not args or "--help" in args or "-h" in args:
        print(__doc__)

    elif "--status" in args:
        show_status()

    elif "--all" in args:
        dry = "--dry" in args
        score_signals(date=None, dry_run=dry)

    elif args[0].isdigit() and len(args[0]) == 8:
        dry = "--dry" in args
        score_signals(date=args[0], dry_run=dry)

    else:
        print(f"未知参数: {args}")
        print("用法: python ai_scorer.py 20260606 [--dry]")
        print("      python ai_scorer.py --all")
        print("      python ai_scorer.py --status")
