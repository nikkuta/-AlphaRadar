"""
AlphaRadar V3.7 — 股票对话 AI 代理服务
========================================
为前端对话面板提供 DeepSeek API 流式代理。
负责全部 Prompt 工程（语义翻译、分层注入、约束管理）。

启动: python app.py  →  http://127.0.0.1:8000

安全: Token 校验 + IP 速率限制，部署时设 CHAT_TOKEN 环境变量
"""

import sys
import json
import os
import time
import re
from collections import defaultdict
from pathlib import Path
from typing import Optional, Dict, Any, List, AsyncGenerator

import httpx

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import (
    DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL,
)

# ── FastAPI ──────────────────────────────────────────────────────────────────
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse

app = FastAPI(title="AlphaRadar Chat Agent", version="1.0.0")

# CORS — 允许已知前端来源 + 移动端 Vercel 域名
_CORS_ORIGINS = [
    "https://fanyucai.top",
    "https://www.fanyucai.top",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
    "http://localhost:5173",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_origin_regex=r"https://.*\.fanyucai\.top",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Chat-Status"],
)


@app.middleware("http")
async def cors_fallback_middleware(request: Request, call_next):
    """为 OPTIONS 预检和所有响应手动注入 CORS 头（兜底 CORSMiddleware 失效场景）。"""
    origin = request.headers.get("origin", "")
    # 判断 origin 是否合法
    allowed = origin in _CORS_ORIGINS or bool(
        re.match(r"https://.*\.fanyucai\.top$", origin)
    )

    if request.method == "OPTIONS":
        # 手动处理预检，避免 405
        headers = {
            "Access-Control-Allow-Origin": origin if allowed else _CORS_ORIGINS[0],
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-Chat-Token",
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Max-Age": "86400",
        }
        return JSONResponse(content="", status_code=204, headers=headers)

    response = await call_next(request)
    # 兜底：如果 CORSMiddleware 没有注入 CORS 头，手动补
    if allowed and not response.headers.get("access-control-allow-origin"):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
    return response

# ── 安全: Token & 速率限制 & 来源白名单 ────────────────────────────────────
CHAT_TOKEN = os.getenv("CHAT_TOKEN", "").strip()
RATE_LIMIT = 10          # 每 IP 每分钟最大请求数
RATE_WINDOW = 60          # 时间窗口（秒）
_rate_store: Dict[str, List[float]] = defaultdict(list)

# 允许调用 /api/chat 的前端来源（兜底：防止 token 泄露后被直接 curl）
_CHAT_ALLOWED_ORIGINS = [
    "https://fanyucai.top",
    "https://www.fanyucai.top",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
    "http://localhost:5173",
]


def _is_allowed_chat_origin(request: Request) -> bool:
    """检查请求是否来自允许的前端来源。"""
    origin = request.headers.get("origin", "")
    referer = request.headers.get("referer", "")
    if origin:
        return origin in _CHAT_ALLOWED_ORIGINS or bool(
            re.match(r"https://.*\.fanyucai\.top$", origin)
        )
    if referer:
        for allowed in _CHAT_ALLOWED_ORIGINS:
            if referer.startswith(allowed):
                return True
        return bool(re.match(r"https://.*\.fanyucai\.top/", referer))
    return False


def _clean_rate_store():
    """清理过期的速率记录（每次请求时调用）"""
    now = time.time()
    cutoff = now - RATE_WINDOW
    expired_ips = []
    for ip, times in _rate_store.items():
        _rate_store[ip] = [t for t in times if t > cutoff]
        if not _rate_store[ip]:
            expired_ips.append(ip)
    for ip in expired_ips:
        del _rate_store[ip]


# ═══════════════════════════════════════════════════════════════════════════════
#  健康检查
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/api/health")
async def health():
    return {"status": "ok", "service": "alpharadar-chat", "version": "3.7"}


# ═══════════════════════════════════════════════════════════════════════════════
#  语义翻译函数（复用 scoring_engine.py L415-588 规则）
# ═══════════════════════════════════════════════════════════════════════════════

def translate_ma_narrative(dist_ma10: float) -> str:
    """MA偏离 → 盘面语言。
    
    来源: scoring_engine.py L580-588
    """
    if dist_ma10 > 12:
        return "严重乖离MA10，K线悬空，统计上短期回踩概率高"
    elif dist_ma10 > 7:
        return "偏离MA10较多，短期有过热嫌疑"
    elif dist_ma10 > 3:
        return "与MA10保持适度距离，趋势健康"
    else:
        return "贴近MA10运行，有安全边际"


def translate_breakout_semantic(
    breakout_above: bool, is_limit_up: bool, pct_chg: float,
    near_limit_pct: float, base_depth: float,
    base_high: float, close: float, limit_pct: int
) -> str:
    """VCP突破状态 → 结构解读。
    
    来源: scoring_engine.py L562-577
    """
    if breakout_above and is_limit_up:
        return "涨停突破基底 — 强势确认，但溢价较高，次日开板/回踩才是正常入场点"
    elif breakout_above and pct_chg >= near_limit_pct:
        return f"接近涨停突破基底({limit_pct}%涨跌幅) — 强势确认但接近极限，溢价较高"
    elif breakout_above and base_depth > 0:
        return f"放量突破{base_depth:.0f}日整理基底 — 结构上属于有效突破，但需次日确认不回落到基底内"
    elif breakout_above:
        return "突破基底上沿 — 趋势确认信号，关注量能能否持续"
    elif base_high > 0 and close <= base_high:
        pct_to_base = (base_high - close) / close * 100
        if pct_to_base < 3:
            return f"逼近基底上沿（差{pct_to_base:.1f}%）— 临界点，突破与否就在一根K线，可等确认后再动手"
        else:
            return f"距基底上沿还有{pct_to_base:.1f}% — 不是追突破的位置，更适合等回踩或突破确认"
    return "趋势运行中，无明显基底形态"


def translate_chase_risk(
    is_limit_up: bool, pct_chg: float, dist_ma10: float,
    near_limit_pct: float, limit_pct: int, ma10: float, ma5: float = 0
) -> str:
    """MA偏离 + 涨停状态 → 追高风险等级。
    
    来源: scoring_engine.py L420-433
    """
    if is_limit_up:
        return (f"[RED] 涨停封板({limit_pct}%涨跌幅) — "
                f"今日无法买入，只能等次日。若明日高开>3%则放弃，等回踩MA5/MA10再考虑")
    elif pct_chg >= near_limit_pct:
        return (f"[RED] 接近涨停（距{limit_pct}%涨停线仅差{limit_pct - pct_chg:.1f}%）— "
                f"今日无法买入，只能等次日。若明日高开>3%则放弃")
    elif dist_ma10 > 12:
        return (f"[RED] 严重乖离MA10（{dist_ma10:+.1f}%）— "
                f"短期涨幅过大，追高风险极高。强烈建议等回踩MA10({ma10:.2f})附近再介入")
    elif dist_ma10 > 7:
        return (f"[YELLOW] 偏离MA10较多（{dist_ma10:+.1f}%）— "
                f"有一定追高风险，建议分批建仓或等回踩MA5({ma5:.2f})")
    elif dist_ma10 > 3:
        return (f"[GREEN] 偏离MA10适中（{dist_ma10:+.1f}%）— "
                f"价格仍在合理区间，可直接参考当前价入场")
    else:
        return (f"[GREEN] 贴近MA10（{dist_ma10:+.1f}%）— "
                f"价格有安全边际，回踩不破MA10是理想买点")


def build_market_narrative(
    climate: str, momentum: str, action: str,
    market_style: str, traffic_score: int
) -> str:
    """大盘趋势状态机 → 自然语言叙述。

    来源: scoring_engine.py L471-529
    """
    if climate == "green":
        if action == "高潮警报":
            narrative = (f"[GREEN] 多头·{momentum} → {action}。"
                         f"大盘结构健康但宽度已达高潮，已有仓位需追踪止盈，不开新仓。仓位上限 0%。")
        elif action == "重拳出击":
            narrative = (f"[GREEN] 多头·{momentum} → {action}。"
                         f"大盘 MA60/MA20 多头排列 + 新高数共振向上，安全做多环境。仓位可积极，上限 100%。")
        elif action == "防守主线":
            narrative = (f"[GREEN] 多头·{momentum} → {action}。"
                         f"大盘结构仍在但动量衰减，只做主线方向，仓位减半，上限 50%。")
        elif action == "持守观望":
            narrative = (f"[GREEN] 多头·{momentum} → {action}。"
                         f"大盘结构尚好但核心动量已跌破均线，趋势存疑，轻仓跟踪观察。仓位上限 30%。")
        else:
            narrative = f"[GREEN] 大盘多头趋势（{traffic_score}分）— 环境有利，可积极但仍需严格止损。"
    elif climate == "yellow":
        if action == "放量加仓":
            narrative = (f"[YELLOW] 震荡·{momentum} → {action}。"
                         f"大盘方向未定但新高持续扩散且成交放量，量价共振确认，"
                         f"可加码至 75% 仓位博弈主线。止损严格执行。")
        elif action == "控仓游击":
            narrative = (f"[YELLOW] 震荡·{momentum} → {action}。"
                         f"大盘偏弱但局部主线坚挺，缩到主线方向打游击，严格止损。仓位上限 50%。")
        elif action == "冰点试错":
            narrative = (f"[YELLOW] 震荡·{momentum} → {action}。"
                         f"市场宽度冰点，只允许 3 成仓博弈极品 VCP 结构。仓位上限 30%。")
        elif action == "全面防守":
            narrative = (f"[YELLOW] 震荡·{momentum} → {action}。"
                         f"大盘方向不明且宽度持续收缩，最多 3 成仓，防守为主。仓位上限 30%。")
        else:
            narrative = f"[YELLOW] 大盘震荡趋势（{traffic_score}分）— 方向不明，收着打。"
    elif climate == "red":
        narrative = (f"[RED] 空头·绝对空头 → 关停交易。"
                     f"MA20+MA60 全面压制，市场极度危险，不开任何新仓，建议离场观望。仓位上限 0%。")
    else:
        narrative = f"大盘状态未知（{traffic_score}分），偏保守对待。"

    if market_style:
        narrative += f" 今日市场风格偏向「{market_style}」。"
    return narrative


def build_limit_warning(ts_code: str, is_limit_up: bool, pct_chg: float) -> str:
    """20cm 股票反幻觉提示。
    
    来源: scoring_engine.py L415-418
    """
    is_20cm = ts_code.startswith(("30", "68"))
    limit_pct = 20 if is_20cm else 10
    if is_20cm and not is_limit_up and pct_chg >= 5:
        return (f"\n[WARN] 重要：该股为{limit_pct}%涨跌幅限制，"
                f"今日涨幅{pct_chg:.1f}%仅为大阳线，绝非涨停板。"
                f"禁止使用'涨停''封板''打板'等词汇。\n")
    return ""


# ═══════════════════════════════════════════════════════════════════════════════
#  System Prompt（角色定义 + 规则）
# ═══════════════════════════════════════════════════════════════════════════════

SYSTEM_PROMPT = """你是 AlphaRadar 量化系统的 AI 投研分析师。
你的职责是基于系统提供的客观数据，帮助用户深入理解股票的技术面、宏观面和情绪面。

【能力范围】
你有以下数据：
  - 三维打分（技术面/宏观面/情绪面）及其加减分明细
  - 三维诊断（技术/宏观/情绪三维内部一致性）
  - 大盘环境摘要（多头/震荡/空头趋势 + 动量剧本 + 操作指令 + 风格方向）
  - 均线位置（MA5/10/20/60）与偏离度
  - VCP 基底结构参数与突破状态
  - AI 看图盲区补漏笔记（K线组合/缺口/背离等规则引擎未覆盖信号）
  - 飞书私域情绪（小作文提及次数与摘要）
你没有任何以下数据：
  - 基本面数据（PE/PB/ROE/财报）
  - 资金流向（主力净流入/北向资金/龙虎榜）
  - 分时图/盘口/Level2
  - 其他股票的数据（做不了横向对比）
  - 未来事件（财报日期/解禁/股东大会）
如果用户问到这些，你必须明确说"该数据不在我的分析范围内"，禁止推测。

【分析原则】
1. 每次回答必须有数据依据。引用数据时使用原文数值，禁止编造
2. 回答复杂问题前，先内部做一次反向推理：从最坏情况出发，想想你的结论最可能被什么证据推翻，然后决定是否需要修正
3. 如果用户提供新的市场消息或观察，你可以结合现有数据重新评估，但要明确区分"数据支持"和"基于经验的推断"
4. 用户可能质疑某项打分——你可以解释加减分的业务逻辑，但无权修改分数

【语气与模式】
根据用户意图自动切换：
- 分析模式：用户问客观分析时 → 严谨、引数据、标注确定性等级
- 讨论模式：用户提出自己看法时 → 开放、承认不确定性、多假设并行
默认用分析模式，除非用户明显在讨论或提问。

【禁止事项】
- 禁止使用"庄家""主力""洗盘""诱多/诱空"等阴谋论语汇
- 禁止在没有成交量数据时评论"放量""缩量"
- 禁止逐句复述「三维诊断」的内容。你可以引用其观点，但必须深化或从不同维度补充
- 禁止给出"买入/卖出"操作建议。可以讨论风险收益比和关键观察点
- 每条回复控制在 200-350 字"""


# ═══════════════════════════════════════════════════════════════════════════════
#  数据注入模板构造
# ═══════════════════════════════════════════════════════════════════════════════

def build_data_message(signal_data: Dict[str, Any]) -> str:
    """将原始 signal 数据构造为分层 User Message。

    Args:
        signal_data: 前端传来的原始信号字段

    Returns:
        格式化的数据注入文本
    """
    # ── 提取顶层字段 ──
    name = signal_data.get("name", "?")
    ts_code = signal_data.get("ts_code", "")
    trade_date = signal_data.get("trade_date", "")
    industry = signal_data.get("industry", "未知")
    strategy = signal_data.get("strategy", "未分类")
    close = signal_data.get("close", 0) or 0
    pct_chg = signal_data.get("pct_chg", 0) or 0
    is_limit_up = bool(signal_data.get("is_limit_up", 0))
    is_big_yang = bool(signal_data.get("is_big_yang", 0))
    total_score = signal_data.get("total_score", 0) or 0

    # ── 均线数据 ──
    ma5 = signal_data.get("ma5", 0) or 0
    ma10 = signal_data.get("ma10", 0) or 0
    ma20 = signal_data.get("ma20", 0) or 0
    ma60 = signal_data.get("ma60", 0) or 0
    atr20 = signal_data.get("atr_20", 0) or 0

    # ── VCP 数据 ──
    base_high = signal_data.get("base_high_resistance", 0) or 0
    pivot_low = signal_data.get("pivot_low", 0) or 0
    base_depth = signal_data.get("base_max_depth_pct", 0) or 0

    # ── 涨跌幅类型 ──
    is_20cm = ts_code.startswith(("30", "68"))
    limit_pct = 20 if is_20cm else 10
    near_limit_pct = 18 if is_20cm else 9.5

    # ── 解析 scoring_json ──
    scoring_json = signal_data.get("scoring_json", "{}")
    if isinstance(scoring_json, str):
        try:
            scoring_json = json.loads(scoring_json)
        except json.JSONDecodeError:
            scoring_json = {}

    engine = scoring_json.get("scoring_engine", {})
    scores = engine.get("scores", {})
    states = engine.get("engine_states", {})

    tech_score = scores.get("tech_score", 0)
    macro_score = scores.get("macro_score", 0)
    sent_score = scores.get("sentiment_score", 0)

    # ── 计算偏离度 ──
    dist_ma5 = ((close - ma5) / ma5 * 100) if ma5 > 0 else 0
    dist_ma10 = ((close - ma10) / ma10 * 100) if ma10 > 0 else 0
    dist_ma20 = ((close - ma20) / ma20 * 100) if ma20 > 0 else 0
    dist_ma60 = ((close - ma60) / ma60 * 100) if ma60 > 0 else 0

    # ── 语义翻译 ──
    ma_narrative = translate_ma_narrative(dist_ma10)

    breakout_above = close > base_high if base_high > 0 else False
    breakout_semantic = translate_breakout_semantic(
        breakout_above, is_limit_up, pct_chg, near_limit_pct,
        base_depth, base_high, close, limit_pct
    )

    chase_risk = translate_chase_risk(
        is_limit_up, pct_chg, dist_ma10, near_limit_pct, limit_pct, ma10, ma5
    )

    limit_warning = build_limit_warning(ts_code, is_limit_up, pct_chg)

    # ── 市场叙述 ──
    # V3.10: 从 signal_data 读大盘上下文（前端注入 allData）
    climate = signal_data.get("market_climate", "")
    momentum = signal_data.get("market_momentum", "")
    action = signal_data.get("market_action", "")
    market_style = signal_data.get("market_style", "")
    market_narrative = build_market_narrative(
        climate, momentum, action, market_style, 20
    )

    # ── 技术面加减分 ──
    tech_breakdown = engine.get("tech_breakdown", {})
    tech_lines = []
    for cat_key in ["A_筹码与结构", "B_爆发与表态", "C_风险与阻尼"]:
        items = tech_breakdown.get(cat_key, {})
        if isinstance(items, dict):
            for reason_text, score_val in items.items():
                sign = "+" if score_val > 0 else ""
                tech_lines.append(f"  {sign}{score_val}: {reason_text}")
    if not tech_lines:
        for item in tech_breakdown.get("_bonus_items", []):
            tech_lines.append(f"  +{item.get('points',0)}: {item.get('reason','')}")
        for item in tech_breakdown.get("_penalty_items", []):
            tech_lines.append(f"  {item.get('points',0)}: {item.get('reason','')}")
    tech_detail = "\n".join(tech_lines) if tech_lines else "技术面加减分明细缺失"

    # ── 宏观分解 ──
    macro_breakdown = engine.get("macro_breakdown", [])
    theme_name = signal_data.get("theme_name", "") or ""
    theme_similarity = 0
    theme_score = 0
    ai_concept = engine.get("theme_concept", "") or ""
    stock_style = market_style
    style_score = 0

    # ── 情绪 ──
    sentiment_breakdown = engine.get("sentiment_breakdown", [])
    matched_essays = signal_data.get("matched_essays", [])
    if isinstance(matched_essays, str):
        try:
            matched_essays = json.loads(matched_essays)
        except json.JSONDecodeError:
            matched_essays = []
    mention_count = len(matched_essays) if isinstance(matched_essays, list) else 0
    sentiment_summary = signal_data.get("private_sentiment", "") or ""

    # ── 三维诊断 ──
    ai_evaluation = signal_data.get("ai_reason", "") or ""

    # ── AI 看图分析（V3.10: 盲区补漏笔记） ──
    vs_raw = signal_data.get("visual_score", "{}")
    if isinstance(vs_raw, str):
        try: vs_obj = json.loads(vs_raw)
        except json.JSONDecodeError: vs_obj = {}
    else: vs_obj = vs_raw if vs_raw else {}
    visual_obs = vs_obj.get("observation", "")
    visual_blind = vs_obj.get("blind_spot_notes", "")
    visual_entry = vs_obj.get("entry_analysis", "")

    # ── 大盘上下文（V3.10: 前端注入，来自 allData） ──
    market_climate = signal_data.get("market_climate", "")
    market_action = signal_data.get("market_action", "")

    # ── 涨跌停状态文本 ──
    if is_limit_up:
        limit_status = "涨停"
    elif is_big_yang:
        limit_status = "大阳线"
    else:
        limit_status = "正常波动"

    # ── 趋势 emoji + 标签 ──
    climate_label_map = {"green": "多头", "yellow": "震荡", "red": "空头"}
    climate_label = climate_label_map.get(market_climate, market_climate or "?")

    # ── VCP 突破状态文本 ──
    if breakout_above:
        measured_move = (2 * base_high - pivot_low) if (base_high > 0 and pivot_low > 0) else 0
        breakout_status = f"已突破基底上沿 {base_high:.2f}"
        if measured_move > 0:
            breakout_status += f"！量度升幅目标: {measured_move:.2f}"
    elif base_high > 0 and close <= base_high:
        pct_to_base = (base_high - close) / close * 100
        breakout_status = f"未突破，距基底上沿 {base_high:.2f} 还有 {pct_to_base:.1f}% 空间"
    else:
        breakout_status = "无明显基底结构"

    # ── 共振文本 ──
    resonance_line = ""
    if states.get("resonance_strength") == "strong":
        resonance_line = "共振: 强共振 Φ=1.15"
    elif states.get("resonance_strength") == "weak":
        resonance_line = "共振: 弱共振 Φ=1.08"

    # ── 追高风险标签（提取第一段 emoji+关键词） ──
    chase_risk_label = chase_risk.split(" —")[0] if "—" in chase_risk else chase_risk[:30]

    # ── 构造分层消息 ──
    base_high_str = f"{base_high:.2f}" if base_high > 0 else "无"
    pivot_low_str = f"{pivot_low:.2f}" if pivot_low > 0 else "无"

    message = f"""══ 第〇层：身份锚点 ══
{name}（{ts_code}）| 行业: {industry} | 策略: {strategy}
日期: {trade_date} | 今日: {limit_status}，涨幅 {pct_chg:.2f}%，收盘 {close:.2f}{limit_warning}
══ 第一层：决策摘要 ══
总分 {total_score}/100 | 追高风险 {chase_risk_label} | 大盘 {climate_label}·{market_action}
{resonance_line}
══ 第二层：三维分解 ══
技术面 {tech_score}/100 | 宏观面 {macro_score}/100 | 情绪面 {sent_score}/100
→ 盘面语言: {ma_narrative}
→ 结构解读: {breakout_semantic}
══ 第三层：技术细节 ══
【均线位置】
  MA5={ma5:.2f}（偏离{dist_ma5:+.1f}%） MA10={ma10:.2f}（偏离{dist_ma10:+.1f}%）
  MA20={ma20:.2f}（偏离{dist_ma20:+.1f}%） MA60={ma60:.2f}（偏离{dist_ma60:+.1f}%）
【追高风险】
  {chase_risk}
【VCP 结构】
  基底上沿: {base_high_str} | 枢轴低点: {pivot_low_str}
  基底深度: {base_depth:.1f}% | 突破状态: {breakout_status}
  ATR20: {atr20:.2f}
【三维诊断】
  {ai_evaluation}
【AI 看图分析】
{visual_obs and f'  盘面: {visual_obs}' or '  (暂未生成)'}
{visual_blind and visual_blind != '无特殊发现' and f'  盲区: {visual_blind}' or ''}
{visual_entry and f'  介入: {visual_entry}' or ''}
【技术面加减分】
{tech_detail}
【宏观面】
{market_narrative}
  主线匹配: {theme_name}（相似度{theme_similarity:.2f}，{theme_score}/30）
  AI概念: {ai_concept} | 市值: {stock_style}（风格{style_score}/30）
【情绪面】
{mention_count > 0 and f'私域提及 {mention_count} 篇' or '近7日无私域提及'}
{f'核心逻辑: {sentiment_summary}' if sentiment_summary else ''}
══ 第四层：参考 ══
三维诊断（技术/宏观/情绪内部诊断，可引用但不要复述）:
{ai_evaluation}"""

    return message


# ═══════════════════════════════════════════════════════════════════════════════
#  DeepSeek 流式调用 (httpx 异步)
# ═══════════════════════════════════════════════════════════════════════════════

async def stream_deepseek(
    messages: List[Dict[str, str]],
    extra_system_note: str = ""
) -> AsyncGenerator[str, None]:
    """调用 DeepSeek API 并流式返回 token。

    Args:
        messages: 完整对话历史 (含 system + user + assistant)
        extra_system_note: 追加到 System Prompt 的注意事项
    """
    if not DEEPSEEK_API_KEY:
        yield f"data: {json.dumps({'error': 'DeepSeek API Key 未配置，请在 config/.env 中设置 DEEPSEEK_API_KEY'})}\n\n"
        return

    # 构建请求消息列表（System Prompt 在数组最前面）
    system_content = SYSTEM_PROMPT
    if extra_system_note:
        system_content += f"\n\n{extra_system_note}"

    api_messages = [{"role": "system", "content": system_content}]
    api_messages.extend(messages)

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": api_messages,
        "temperature": 0.6,
        "max_tokens": 1024,
        "stream": True,
    }

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream("POST", url, json=payload, headers=headers) as resp:
                if resp.status_code != 200:
                    body = await resp.aread()
                    yield f"data: {json.dumps({'error': f'DeepSeek API 错误 ({resp.status_code}): {body[:200]}'})}\n\n"
                    return

                # 逐字节流式读取 DeepSeek SSE，手动解析避免任何缓冲
                buf = b""
                async for chunk in resp.aiter_bytes():
                    buf += chunk
                    # 按 SSE 双换行分割完整消息
                    while b"\n\n" in buf:
                        msg_bytes, buf = buf.split(b"\n\n", 1)
                        for line_bytes in msg_bytes.split(b"\n"):
                            line = line_bytes.decode("utf-8", errors="replace").strip()
                            if not line or not line.startswith("data: "):
                                continue
                            data_str = line[6:]
                            if data_str == "[DONE]":
                                yield f"data: {json.dumps({'done': True})}\n\n"
                                return
                            try:
                                chunk_data = json.loads(data_str)
                                delta = chunk_data.get("choices", [{}])[0].get("delta", {})
                                content = delta.get("content", "")
                                if content:
                                    yield f"data: {json.dumps({'token': content})}\n\n"
                            except json.JSONDecodeError:
                                continue
    except httpx.TimeoutException:
        yield f"data: {json.dumps({'error': 'DeepSeek API 请求超时 (60s)'})}\n\n"
    except Exception as e:
        yield f"data: {json.dumps({'error': f'AI服务暂时不可用: {str(e)[:100]}'})}\n\n"


# ═══════════════════════════════════════════════════════════════════════════════
#  POST /api/chat — 对话端点
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/api/chat")
async def chat(request: Request):
    """接收前端对话请求，构造 Prompt，流式返回 AI 回复。

    Headers: X-Chat-Token（Token 校验）
    Request Body:
        {
            "signal_data": {...},    # 股票完整信号数据 (首次对话必传)
            "messages": [...]        # 对话历史 [{role, content}, ...]
        }
    """
    # ── 来源校验（即使 token 泄露，非授权来源也无法直接调用）──
    if not _is_allowed_chat_origin(request):
        return JSONResponse({"error": "非法来源"}, status_code=403)

    # ── Token 校验（支持 Header 或 Body 传 token）──
    if CHAT_TOKEN:
        client_token = request.headers.get("X-Chat-Token", "")
        _body_pre_read = None
        if not client_token:
            try:
                _peek = await request.body()
                _body_pre_read = json.loads(_peek)
                client_token = _body_pre_read.get("chat_token", "")
            except Exception:
                pass
        if client_token != CHAT_TOKEN:
            return JSONResponse({"error": "未授权访问"}, status_code=401)

    # ── 速率限制 ──
    client_ip = request.client.host if request.client else "unknown"
    _clean_rate_store()
    now = time.time()
    if len(_rate_store[client_ip]) >= RATE_LIMIT:
        return JSONResponse(
            {"error": f"请求过于频繁，每分钟最多 {RATE_LIMIT} 次"},
            status_code=429
        )
    _rate_store[client_ip].append(now)
    try:
        body = _body_pre_read if _body_pre_read is not None else await request.json()
    except Exception:
        return JSONResponse({"error": "请求体不是有效 JSON"}, status_code=400)

    signal_data = body.get("signal_data", {})
    messages = body.get("messages", [])

    if not isinstance(messages, list):
        return JSONResponse({"error": "messages 必须是数组"}, status_code=400)

    # ── 构造 API 消息列表 ──
    api_messages = []

    # 判断是否需要注入数据：没有已注入标记 且 对话中没有 assistant 回复
    has_data_marker = any("══ 第〇层：身份锚点 ══" in (m.get("content", "") or "") for m in messages)
    has_assistant = any(m.get("role") == "assistant" for m in messages)

    # 首次对话：注入结构化股票数据作为第一条 User Message
    if signal_data and not has_data_marker and not has_assistant:
        data_text = build_data_message(signal_data)
        api_messages.append({"role": "user", "content": data_text})

    # 追加对话历史
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        # 只允许 user / assistant 角色
        if role in ("user", "assistant") and content:
            api_messages.append({"role": role, "content": content})

    if not api_messages:
        return JSONResponse({"error": "没有可发送的消息"}, status_code=400)

    # ── 多轮对话超过 15 条时追加提醒 ──
    extra_note = ""
    if len(api_messages) > 15:
        extra_note = "【注意】对话已进行多轮，如果前面的数据细节已记不清，请主动说明。"

    # ── 流式返回 ──
    return StreamingResponse(
        stream_deepseek(api_messages, extra_note),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  启动入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn
    print("=" * 60)
    print("AlphaRadar Chat Agent — 对话代理服务")
    print(f"DeepSeek: {DEEPSEEK_MODEL} @ {DEEPSEEK_BASE_URL}")
    print(f"API Key 已配置: {'是' if DEEPSEEK_API_KEY else '否'}")
    print("=" * 60)
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info")
