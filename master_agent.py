"""
AlphaRadar V1 — Master Agent 多源融合决策引擎
================================================
升级版 AI 打分模块，从单源技术面分析升级为多源交叉验证：

  输入源:
    1. 技术面量化数据 (signals 表 — 必有)
    2. 基本面财报指标 (fina_indicator — 按需加载，可选)
    3. 私域情绪数据  (知识星球纯文本 — 可选)

  输出:
    {
      "master_confidence": 85,        # Master Agent 综合置信度
      "confidence_score": 78,         # 技术面单项分（兼容旧字段）
      "financial_alert": "研发费用+40%",  # 财报异动警报
      "private_sentiment": "星球热议订单超预期",  # 私域情绪摘要
      "ai_reason": "200字融合视角锐评..."
    }

降级策略:
    财报/情绪数据缺失时，退化为纯技术面打分（兼容 ai_scorer.py 逻辑）。

用法：
    python master_agent.py 20260606            # 对指定日期信号打分
    python master_agent.py 20260606 --dry      # 干跑模式：只生成prompt
    python master_agent.py --all               # 对所有未打分信号打分
    python master_agent.py --status            # 查看打分进度
    python master_agent.py 20260606 --no-fina  # 跳过财报数据
    python master_agent.py 20260606 --no-star  # 跳过知识星球数据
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
API_TIMEOUT = 60          # 单次请求超时秒数（融合 prompt 较长）
RATE_LIMIT_SLEEP = 2.0    # 两次请求间隔（秒）
MAX_RETRIES = 2           # 失败重试次数


# ═══════════════════════════════════════════════════════════════════════════════
#  多源数据加载
# ═══════════════════════════════════════════════════════════════════════════════

def _load_fina_data(ts_code: str) -> dict:
    """延迟加载财报指标（按需拉取单只股票）。"""
    try:
        from data_fetcher import get_fina_indicator
        return get_fina_indicator(ts_code)
    except Exception as e:
        return {"error": str(e)}


def _load_star_sentiment(target_date: str) -> str:
    """加载知识星球情绪摘要。"""
    try:
        from star_scraper import get_star_sentiment
        return get_star_sentiment(target_date)
    except Exception as e:
        return ""


def _summarize_fina(fina: dict) -> str:
    """将财报数据摘要为可读文本。"""
    if not fina or "error" in fina:
        return ""

    parts = []

    # 关键财务指标
    revenue_yoy = fina.get("revenue_yoy")
    if revenue_yoy is not None:
        parts.append(f"营收同比: {revenue_yoy}%")

    profit_yoy = fina.get("profit_yoy")
    if profit_yoy is not None:
        parts.append(f"净利润同比: {profit_yoy}%")

    roe = fina.get("roe")
    if roe is not None:
        parts.append(f"ROE: {roe}%")

    gross_margin = fina.get("grossprofit_margin")
    if gross_margin is not None:
        parts.append(f"毛利率: {gross_margin}%")

    rd_exp = fina.get("rd_exp")
    if rd_exp is not None:
        parts.append(f"研发费用: {rd_exp}")

    inventory_turnover = fina.get("inv_turn")
    if inventory_turnover is not None:
        parts.append(f"存货周转率: {inventory_turnover}")

    # 异动检测
    alerts = []
    if revenue_yoy is not None and abs(float(revenue_yoy)) > 50:
        alerts.append(f"营收异动({revenue_yoy}%)")
    if profit_yoy is not None and abs(float(profit_yoy)) > 80:
        alerts.append(f"利润异动({profit_yoy}%)")

    result = " | ".join(parts) if parts else ""
    if alerts:
        result += f" [警报: {', '.join(alerts)}]"

    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  多源融合 Prompt 构建
# ═══════════════════════════════════════════════════════════════════════════════

def build_master_prompt(
    signal_row: dict,
    fina_summary: str = "",
    star_sentiment: str = "",
) -> str:
    """构建 Master Agent 多源融合评估 Prompt。"""

    # 数据源标记
    has_fina = bool(fina_summary)
    has_star = bool(star_sentiment)

    source_count = 1 + (1 if has_fina else 0) + (1 if has_star else 0)
    source_desc = f"{source_count}源" + ("（技术面+基本面+情绪面）" if source_count == 3
                                          else "（技术面+基本面）" if has_fina
                                          else "（技术面+情绪面）" if has_star
                                          else "（纯技术面）")

    prompt = f"""你是 AlphaRadar 的 Master Agent（主智能体），负责融合{source_desc}信息进行交叉验证，输出最终交易决策。

## 核心原则
- 技术面是交易的"安全垫"（权重60%），形态不过关则基础分不及格
- 基本面/情绪面是"催化剂"（乘数权重40%），与技术面共振时给予高溢价
- 交叉验证：如果技术面看多但基本面暴雷，必须降低置信度

## 股票信息
- 股票: {signal_row.get('name', '')} ({signal_row.get('ts_code', '')})
- 行业: {signal_row.get('industry', '')}
- 日期: {signal_row.get('date', '')}
- 策略来源: {signal_row.get('strategy', '')}

## [源1] 技术面量化数据
- 价格: 收盘 {signal_row.get('close', 0):.2f} | 涨幅 {signal_row.get('pct_chg', 0):.2f}%
- 均线: MA5={_f(signal_row.get('ma5'))} MA20={_f(signal_row.get('ma20'))} MA60={_f(signal_row.get('ma60'))}
- EMA: EMA5={_f(signal_row.get('ema5'))} EMA13={_f(signal_row.get('ema13'))}
- 乖离: BIAS_EMA5={_f(signal_row.get('bias_ema5'))}% BIAS_EMA13={_f(signal_row.get('bias_ema13'))}%
- 量能: 量比={_f(signal_row.get('vol_ratio'))} RS动量={_f(signal_row.get('rs_rating'))}%
- K线: 实体={_f(signal_row.get('body'))} 上影={_f(signal_row.get('upper_shadow'))} 振幅={_f(signal_row.get('amplitude'))}
- 形态: 十字星={_b(signal_row.get('is_doji'))} 大阳线={_b(signal_row.get('is_big_yang'))} 涨停={_b(signal_row.get('is_limit_up'))} 波动收缩={_b(signal_row.get('volatility_contraction'))}

## [源1b] VCP 形态深度分析 (量化引擎前置计算)
- 波动收敛比: {signal_row.get('compression_ratio', 0):.3f} (<0.6 极佳，筹码极度干净)
- 威科夫资金比: {signal_row.get('wyckoff_ratio', 0):.2f} (>1.2 上涨放量下跌缩量，机构吸筹)
- 底部抬高: {_b(signal_row.get('is_higher_lows'))} (60天左右半场低点对比)
- 缩量天数: {signal_row.get('vol_dry_up_days', 0)} (近10日低于均量65%的天数，>=3 洗盘冰点)
- 基底阻力位: {signal_row.get('base_high_resistance', 0):.2f} (60日最高点，第一止盈目标)
- 基底深度: {signal_row.get('base_max_depth_pct', 0):.2f}% (超过35%套牢盘重，拉升阻力大)
- 枢轴低点: {signal_row.get('pivot_low', 0):.2f} (15日最低点，稳健止损位)
- ATR系统: ATR5={signal_row.get('atr_5', 0):.3f} ATR20={signal_row.get('atr_20', 0):.3f} ATR60={signal_row.get('atr_60', 0):.3f}
- 收盘强度: {signal_row.get('closing_range_pct', 0):.2f}% (>90% 光头大阳线，<60% 长上影抛压)"""

    if has_fina:
        prompt += f"""

## [源2] 基本面财报数据
{fina_summary}"""

    if has_star:
        prompt += f"""

## [源{3 if has_fina else 2}] 私域情绪数据（知识星球纯文本）
以下是近期知识星球热议内容摘要：
{star_sentiment[:800]}"""

    prompt += f"""

## 输出要求
严格按以下 JSON 格式返回，不要附加任何其他文字：
{{"master_confidence": 85, "confidence_score": 78, "financial_alert": "研发费用同比+40%，存货周转正常", "private_sentiment": "星球热议该股订单超预期，发酵度中等", "ai_reason": "200字融合视角锐评...", "trade_plan": {{"entry": "等待回踩MA5再介入", "stop_loss_conservative": 16.85, "stop_loss_aggressive": 17.60, "target_1": 19.50, "risk_reward_ratio": "1:2.5"}}, "technical_commentary": "VCP形态紧凑，底部抬高确认，机构吸筹明显..."}}

评分标准（0-100）：
- 0-30: 信号质量差，多源矛盾或技术面破位
- 31-60: 信号一般，仅单源支撑
- 61-80: 信号良好，双源共振
- 81-100: 信号极强，三源共振高概率机会

VCP 加分参考：
- compression_ratio < 0.6 且 vol_dry_up_days >= 3：筹码极度干净（+15分）
- wyckoff_ratio > 1.2：机构建仓明显（+10分）
- is_higher_lows = true：底部抬高确认（+5分）
- closing_range_pct > 90%：光头大阳线（+10分）
- is_limit_up = true：涨停即正义（+10分，豁免乖离扣分）

VCP 扣分参考：
- BIAS_EMA5 > 8% 且未涨停：乖离反噬（-15分）
- closing_range_pct < 60%：长上影线抛压（-15分）
- base_max_depth_pct > 35%：套牢盘太重（-10分）
- (close - pivot_low) > 2 * ATR20：止损成本过高（-15分）

注意事项：
- financial_alert 只填异动，无异常填空字符串
- private_sentiment 只填与该股相关的情绪，无相关内容填空字符串
- ai_reason 必须融合所有可用数据源，200字以内
- trade_plan.entry 给出明确操作指令
- trade_plan.stop_loss_conservative 参考 pivot_low，stop_loss_aggressive 参考 day_0_low
- trade_plan.target_1 参考 base_high_resistance
- trade_plan.risk_reward_ratio 输出格式为 "收益:风险 = X:1"
- technical_commentary 聚焦形态紧凑度、底部抬高、量价配合等纯技术面分析"""

    return prompt


# ═══════════════════════════════════════════════════════════════════════════════
#  DeepSeek API 调用
# ═══════════════════════════════════════════════════════════════════════════════

def _call_deepseek(prompt: str) -> dict:
    """调用 DeepSeek API，返回解析后的 JSON dict。"""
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
            {"role": "system", "content": "你是 AlphaRadar Master Agent，专业A股多源融合分析师，只返回JSON格式。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 800,
        "thinking": {"type": "disabled"},  # V4 默认开启 thinking，关闭以获取纯 JSON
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

            # 字段校验与默认值
            result.setdefault("master_confidence", 0)
            result.setdefault("confidence_score", 0)
            result.setdefault("financial_alert", "")
            result.setdefault("private_sentiment", "")
            result.setdefault("ai_reason", "API返回格式异常")
            result.setdefault("trade_plan", {})
            result.setdefault("technical_commentary", "")

            # 如果没有 confidence_score 但有 master_confidence，同步填入
            if result["confidence_score"] == 0 and result["master_confidence"] > 0:
                result["confidence_score"] = result["master_confidence"]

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
                return {
                    "master_confidence": 0, "confidence_score": 0,
                    "financial_alert": "", "private_sentiment": "",
                    "ai_reason": f"ERROR: HTTP {e.code} {err_body}",
                }

        except Exception as e:
            if attempt < MAX_RETRIES:
                print(f"    [RETRY] {e}，{RATE_LIMIT_SLEEP}s 后重试...")
                time.sleep(RATE_LIMIT_SLEEP * 2)
            else:
                return {
                    "master_confidence": 0, "confidence_score": 0,
                    "financial_alert": "", "private_sentiment": "",
                    "ai_reason": f"ERROR: {e}",
                }

    return {
        "master_confidence": 0, "confidence_score": 0,
        "financial_alert": "", "private_sentiment": "",
        "ai_reason": "ERROR: 未知错误",
    }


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
#  核心打分逻辑
# ═══════════════════════════════════════════════════════════════════════════════

def _get_unscored_signals(conn, date: str = None) -> list:
    """获取未打分的信号记录（master_confidence=0 或 confidence_score=0）。"""
    if date:
        query = """SELECT * FROM signals
                   WHERE date = ? AND (master_confidence = 0 OR master_confidence IS NULL)
                   ORDER BY ts_code"""
        cursor = conn.execute(query, (date,))
    else:
        query = """SELECT * FROM signals
                   WHERE (master_confidence = 0 OR master_confidence IS NULL)
                   ORDER BY date DESC, ts_code"""
        cursor = conn.execute(query)
    cols = [d[0] for d in cursor.description]
    rows = cursor.fetchall()
    return [dict(zip(cols, r)) for r in rows]


def _update_master_score(conn, date: str, ts_code: str, result: dict):
    """更新 Master Agent 打分结果到 signals 表。"""
    # trade_plan 序列化为 JSON 字符串
    trade_plan = result.get("trade_plan", {})
    trade_plan_str = json.dumps(trade_plan, ensure_ascii=False) if isinstance(trade_plan, dict) else str(trade_plan)

    # 更新 SQLite（本地存储）
    conn.execute(
        """UPDATE signals SET
           confidence_score = ?,
           master_confidence = ?,
           financial_alert = ?,
           private_sentiment = ?,
           ai_reason = ?,
           trade_plan = ?,
           technical_commentary = ?
           WHERE date = ? AND ts_code = ?""",
        (
            result.get("confidence_score", 0),
            result.get("master_confidence", 0),
            result.get("financial_alert", ""),
            result.get("private_sentiment", ""),
            result.get("ai_reason", ""),
            trade_plan_str,
            result.get("technical_commentary", ""),
            date,
            ts_code,
        ),
    )


def score_signals(
    date: str = None,
    dry_run: bool = False,
    use_fina: bool = True,
    use_star: bool = True,
):
    """Master Agent 多源融合打分。

    参数:
        date: 指定日期 (YYYYMMDD)，None 则处理所有未打分记录
        dry_run: 干跑模式，只打印 prompt 不调 API
        use_fina: 是否加载财报数据
        use_star: 是否加载知识星球数据
    """
    if not dry_run and not DEEPSEEK_API_KEY:
        print("[ERROR] 未配置 DEEPSEEK_API_KEY")
        print("  请在 alpha_radar_backend/config/.env 中添加：")
        print("  DEEPSEEK_API_KEY=sk-xxxxxxxxxxxx")
        return

    conn = get_connection()

    # 预加载知识星球情绪（全局共享，避免每只股票重复爬取）
    star_sentiment = ""
    if use_star:
        target_date = date or datetime.now().strftime("%Y%m%d")
        print("[MASTER] 加载知识星球情绪数据...")
        star_sentiment = _load_star_sentiment(target_date)
        if star_sentiment:
            print(f"  [OK] 获取到 {len(star_sentiment)} 字情绪数据")
        else:
            print("  [SKIP] 无知识星球数据（降级为双源/单源模式）")

    try:
        signals = _get_unscored_signals(conn, date)

        if not signals:
            target = date or "所有日期"
            print(f"[INFO] {target} 无待打分信号（已全部打分或无数据）")
            return

        target = date or "所有日期"
        source_desc = "技术面"
        if use_fina:
            source_desc += "+基本面"
        if star_sentiment:
            source_desc += "+情绪面"

        print(f"[MASTER] 目标: {target} | 待打分: {len(signals)} 条 | 数据源: {source_desc}")
        if dry_run:
            print("[MASTER] === 干跑模式 ===\n")

        scored = 0
        errors = 0

        for i, sig in enumerate(signals, 1):
            ts_code = sig["ts_code"]
            name = sig.get("name", "")
            sig_date = sig["date"]
            pct = round(i / len(signals) * 100, 1)

            # 加载财报数据（按需，每只股票独立拉取）
            fina_summary = ""
            if use_fina:
                fina = _load_fina_data(ts_code)
                fina_summary = _summarize_fina(fina)

            # 构建多源融合 Prompt
            prompt = build_master_prompt(sig, fina_summary, star_sentiment)

            if dry_run:
                if i == 1:
                    print(f"--- Master Prompt 示例 ({ts_code} {name}) ---")
                    print(prompt[:2000])
                    print("--- END ---\n")
                print(f"  [{i}/{len(signals)}] {sig_date} {ts_code} {name} [SKIP-DRY]")
                continue

            print(f"  [{i}/{len(signals)}] ({pct}%) {sig_date} {ts_code} {name} ...", end="")

            result = _call_deepseek(prompt)
            master_score = int(result.get("master_confidence", 0))
            tech_score = int(result.get("confidence_score", 0))
            ai_reason = result.get("ai_reason", "")

            if ai_reason.startswith("ERROR"):
                errors += 1
                print(f" FAIL ({ai_reason})")
            else:
                _update_master_score(conn, sig_date, ts_code, result)
                conn.commit()
                scored += 1
                print(f" Master:{master_score} Tech:{tech_score} | {ai_reason[:40]}")

            # 限流
            if i < len(signals):
                time.sleep(RATE_LIMIT_SLEEP)

        print(f"\n[MASTER] 打分完成 | 成功: {scored} | 失败: {errors} | 总计: {len(signals)}")

    finally:
        conn.close()


def show_status():
    """显示打分进度概览。"""
    conn = get_connection()
    try:
        rows = conn.execute("""
            SELECT date,
                   COUNT(*) as total,
                   SUM(CASE WHEN master_confidence > 0 THEN 1 ELSE 0 END) as master_scored,
                   SUM(CASE WHEN confidence_score > 0 THEN 1 ELSE 0 END) as tech_scored,
                   ROUND(AVG(CASE WHEN master_confidence > 0 THEN master_confidence END), 1) as avg_master,
                   ROUND(AVG(CASE WHEN confidence_score > 0 THEN confidence_score END), 1) as avg_tech
            FROM signals
            GROUP BY date
            ORDER BY date DESC
        """).fetchall()

        if not rows:
            print("[STATUS] signals 表为空")
            return

        print("=" * 75)
        print("AlphaRadar V1 — Master Agent 打分进度")
        print("=" * 75)
        print(f"{'日期':<12} {'总数':>6} {'Master':>8} {'Tech':>8} {'Master均分':>10} {'Tech均分':>10}")
        print("-" * 75)

        total_all = 0
        master_all = 0
        for date, total, master_s, tech_s, avg_m, avg_t in rows:
            avg_m_str = f"{avg_m:.1f}" if avg_m else "-"
            avg_t_str = f"{avg_t:.1f}" if avg_t else "-"
            print(f"{date:<12} {total:>6} {master_s:>8} {tech_s:>8} {avg_m_str:>10} {avg_t_str:>10}")
            total_all += total
            master_all += master_s

        print("-" * 75)
        print(f"{'合计':<12} {total_all:>6} {master_all:>8}")
        print("=" * 75)

    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    use_fina = "--fina" in args     # 默认关闭，需显式传 --fina 才加载财报
    use_star = "--no-star" not in args

    if not args or "--help" in args or "-h" in args:
        print(__doc__)

    elif "--status" in args:
        show_status()

    elif "--all" in args:
        dry = "--dry" in args
        score_signals(date=None, dry_run=dry, use_fina=use_fina, use_star=use_star)

    elif args[0].isdigit() and len(args[0]) == 8:
        dry = "--dry" in args
        score_signals(date=args[0], dry_run=dry, use_fina=use_fina, use_star=use_star)

    else:
        print(f"未知参数: {args}")
        print("用法: python master_agent.py 20260606 [--dry] [--no-fina] [--no-star]")
        print("      python master_agent.py --all")
        print("      python master_agent.py --status")
