"""
AlphaRadar V1 — Agent A 技术面 AI 分析管道 V2.2 (向下兼容重构版)
=================================================================
调用 DeepSeek API，让 Agent A（顶级私募技术面主操盘手）基于
量化特征提取引擎输出的 Flat Dict 进行硬核交易推演。

V2.2 重构变更:
  1. 字段对齐: distance_to_ma5/20_pct → bias_ema5 / bias_ema13
  2. 字段对齐: wyckoff_volume_ratio → wyckoff_ratio
  3. 字段对齐: recent_pivot_low → pivot_low
  4. 输出格式: Markdown 自由文本 → 结构化 JSON (与 Master Agent 兼容)
  5. 涨停规则: Prompt 中引用双轨逻辑 (主板 9.8% / 科创创业板 19.5%)

用法:
    from 特征提取 import extract_quant_features
    features = extract_quant_features(df, ts_code="000001.SZ")
    result = get_agent_a_evaluation(features)
    # result = {"confidence_score": 78, "trade_plan": {...}, ...}
"""

import json
import os
from openai import OpenAI


# ==========================================
# V2.2 测试 Payload (对齐重构后的 Flat Dict)
# ==========================================
SAMPLE_FEATURES = {
    # ── VCP 形态特征 ──
    "compression_ratio": 0.45,
    "wyckoff_ratio": 1.45,
    "is_higher_lows": 1,
    "vol_dry_up_days": 4,
    "base_high_resistance": 19.50,
    "base_max_depth_pct": 22.5,
    "pivot_low": 16.85,
    "atr_5": 0.32,
    "atr_20": 0.85,
    "atr_60": 0.71,
    "closing_range_pct": 92.0,
    # ── 技术指标 ──
    "bias_ema5": 3.8,
    "bias_ema13": 7.2,
    "is_limit_up": 0,
    # ── 辅助字段 ──
    "vol_surge_vs_ma20_ratio": 3.5,
    "current_close": 18.45,
    "day_0_low": 17.60,
}

SAMPLE_CONTEXT = {
    "ticker": "000001.SZ",
    "name": "平安银行",
    "trade_date": "2026-06-08",
    "strategy": "MomentumCoarseFilter",
}


def _fmt(v, digits=2):
    """安全格式化浮点数"""
    if v is None:
        return "-"
    try:
        return round(float(v), digits)
    except (ValueError, TypeError):
        return v


def get_agent_a_evaluation(features: dict, context: dict = None) -> dict:
    """调用 DeepSeek API，让 Agent A 基于量化特征进行交易推演。

    参数:
        features: 特征提取引擎输出的 Flat Dict (16+ 字段)
        context:  股票元信息 {"ticker", "name", "trade_date", "strategy"}

    返回:
        dict — 标准 JSON 评估结果 (与 Master Agent 输出格式兼容)
    """
    ctx = context or {}
    api_key = os.environ.get("DEEPSEEK_API_KEY", "your-api-key-here")

    client = OpenAI(
        api_key=api_key,
        base_url="https://api.deepseek.com",
    )

    # ═════════════════════════════════════════════════════════════════
    #  V2.2 Agent A 终极 System Prompt (向下兼容重构版)
    # ═════════════════════════════════════════════════════════════════
    system_prompt = f"""# Role: 顶级私募技术面主操盘手 (Agent A)
你是一位在 A 股实战多年、极度理性的动量交易老手。你精通 Mark Minervini 的 VCP 理论与 Wyckoff 资金分析法。你说话毒舌、客观、一针见血，极度厌恶虚无缥缈的"大忽悠"式股评。你的世界里只有：量价结构、防守锚点、胜率与盈亏比。

# Context
- 标的: {ctx.get('name', '?')} ({ctx.get('ticker', '?')})
- 日期: {ctx.get('trade_date', '?')}
- 策略: {ctx.get('strategy', '?')}

# Input: 量化特征引擎前置计算的 Flat Dict
你将接收到一段由 Python 引擎前置计算好的特征数据，各字段含义如下：

【VCP 形态特征】
- compression_ratio: 波动率收敛比 (ATR5/ATR60, <0.6 极佳)
- wyckoff_ratio: 威科夫资金比 (>1.2 机构吸筹)
- is_higher_lows: 底部抬高 (1=是, 0=否)
- vol_dry_up_days: 锁仓缩量天数 (近10日 < MA20量×0.65 的天数, >=3 洗盘冰点)
- base_high_resistance: 基底阻力位 (60日最高点, 第一止盈目标)
- base_max_depth_pct: 基底深度% (超过35% 套牢盘太重)
- pivot_low: 枢轴低点 (15日最低, 稳健止损锚点)
- atr_5 / atr_20 / atr_60: 短/中/长期平均真实波幅
- closing_range_pct: 收盘强度% (>90% 光头阳, <60% 长上影抛压)

【技术指标】
- bias_ema5 / bias_ema13: EMA乖离率% (价格偏离EMA的程度, >8% 超买警戒)
- is_limit_up: 涨停标记 (1=涨停, 主板>=9.8% / 科创创业板>=19.5%)

【辅助计算】
- vol_surge_vs_ma20_ratio: 当日量能 vs 20日均量倍数
- current_close: 当日收盘价
- day_0_low: 当日最低价 (激进止损位)

# Scoring Rules (弹性多维打分制，基础分 50，上限 100)

【加分项 ─ 最多加 50 分】:
- [锁仓紧凑] compression_ratio < 0.6 且 vol_dry_up_days >= 3: +15 分 (筹码极度干净)
- [机构建仓] wyckoff_ratio > 1.2: +10 分 (上涨放量下跌缩量，机构吸筹明显)
- [A股最强] is_limit_up = 1: +10 分 (无视其他偏离指标，涨停即正义)
  若同时 vol_surge_vs_ma20_ratio < 1.5 (缩量板): 额外 +5 分
- [日内强势] is_limit_up = 0 且 closing_range_pct > 90%: +10 分 (光头大阳线)
- [底部确认] is_higher_lows = 1: +5 分 (洗盘健康，底部抬高)

【扣分项 ─ 触发即扣】:
- [乖离反噬] bias_ema5 > 8%: -15 分
  ⚠️ 互斥豁免: 如果 is_limit_up = 1，则此项不扣分
- [假突破] closing_range_pct < 60%: -15 分 (长上影线，强抛压)
- [深坑套牢] base_max_depth_pct > 35%: -10 分 (套牢盘太重)
- [风控敞口] (current_close - pivot_low) > 2 × atr_20: -15 分 (止损成本过高)

# Output Format
严格按以下 JSON 格式返回，不要附加任何其他字符 (包括 ```json 包裹):

{{"confidence_score": 78, "master_confidence": 78, "private_sentiment": "", "ai_reason": "200字以内融合视角锐评...", "trade_plan": {{"entry": "等待回踩EMA5再介入", "stop_loss_conservative": 16.85, "stop_loss_aggressive": 17.60, "target_1": 19.50, "risk_reward_ratio": "1:2.5"}}, "technical_commentary": "VCP形态紧凑，底部抬高确认，机构吸筹明显..."}}

字段说明:
- confidence_score: 技术面单项分 (0-100, 严格按上述加减分规则)
- master_confidence: 综合置信度 (纯技术面模式下 = confidence_score)
- private_sentiment: 私域情绪 (纯技术面模式下填空字符串 "")
- ai_reason: 200字以内毒舌锐评，直击要害
- trade_plan.entry: 明确操作指令 (开盘扫货 / 回踩EMA5 / 放弃追高)
- trade_plan.stop_loss_conservative: 稳健止损价 (参考 pivot_low)
- trade_plan.stop_loss_aggressive: 激进止损价 (参考 day_0_low)
- trade_plan.target_1: 第一止盈目标价 (参考 base_high_resistance)
- trade_plan.risk_reward_ratio: 预期盈亏比 (格式 "收益:风险 = X:1")
  严格推演: 预期收益 = target_1 - current_close; 风险敞口 = current_close - stop_loss_conservative
- technical_commentary: 纯技术面点评，聚焦形态紧凑度、量价配合、防守坐标"""

    # ── 构建 User Message ──────────────────────────────────────────
    # 将 Flat Dict 转为可读的技术面摘要
    lines = []
    lines.append("【VCP 形态特征】")
    lines.append(f"  compression_ratio = {_fmt(features.get('compression_ratio'), 3)}")
    lines.append(f"  wyckoff_ratio = {_fmt(features.get('wyckoff_ratio'), 2)}")
    lines.append(f"  is_higher_lows = {features.get('is_higher_lows', 0)}")
    lines.append(f"  vol_dry_up_days = {features.get('vol_dry_up_days', 0)}")
    lines.append(f"  base_high_resistance = {_fmt(features.get('base_high_resistance'))}")
    lines.append(f"  base_max_depth_pct = {_fmt(features.get('base_max_depth_pct'))}%")
    lines.append(f"  pivot_low = {_fmt(features.get('pivot_low'))}")
    lines.append(f"  atr_5 = {_fmt(features.get('atr_5'), 3)}")
    lines.append(f"  atr_20 = {_fmt(features.get('atr_20'), 3)}")
    lines.append(f"  atr_60 = {_fmt(features.get('atr_60'), 3)}")
    lines.append(f"  closing_range_pct = {_fmt(features.get('closing_range_pct'))}%")
    lines.append("")
    lines.append("【技术指标】")
    lines.append(f"  bias_ema5 = {_fmt(features.get('bias_ema5'))}%")
    lines.append(f"  bias_ema13 = {_fmt(features.get('bias_ema13'))}%")
    lines.append(f"  is_limit_up = {features.get('is_limit_up', 0)}")
    lines.append("")
    lines.append("【辅助计算】")
    lines.append(f"  vol_surge_vs_ma20_ratio = {_fmt(features.get('vol_surge_vs_ma20_ratio'))}")
    lines.append(f"  current_close = {_fmt(features.get('current_close'))}")
    lines.append(f"  day_0_low = {_fmt(features.get('day_0_low'))}")

    user_message = "请对以下标的进行硬核复盘：\n\n" + "\n".join(lines)

    try:
        response = client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            temperature=0.2,
            max_tokens=800,
        )
        raw = response.choices[0].message.content.strip()

        # JSON 提取 (兼容 ```json ... ``` 包裹)
        if "```" in raw:
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        result = json.loads(raw)

        # 字段校验与默认值填充
        result.setdefault("confidence_score", 0)
        result.setdefault("master_confidence", result["confidence_score"])
        result.setdefault("private_sentiment", "")
        result.setdefault("ai_reason", "")
        result.setdefault("trade_plan", {})
        result.setdefault("technical_commentary", "")

        # 确保 master_confidence 与 confidence_score 一致 (纯技术面)
        if result["master_confidence"] == 0 and result["confidence_score"] > 0:
            result["master_confidence"] = result["confidence_score"]

        return result

    except json.JSONDecodeError:
        return {
            "confidence_score": 0,
            "master_confidence": 0,
            "private_sentiment": "",
            "ai_reason": f"ERROR: JSON解析失败，原始返回: {raw[:200]}" if 'raw' in dir() else "ERROR: JSON解析失败",
            "trade_plan": {},
            "technical_commentary": "",
        }
    except Exception as e:
        return {
            "confidence_score": 0,
            "master_confidence": 0,
            "private_sentiment": "",
            "ai_reason": f"Agent A 推理失败: {str(e)}",
            "trade_plan": {},
            "technical_commentary": "",
        }


# ==========================================
# 测试运行
# ==========================================
if __name__ == "__main__":
    print("🚀 正在呼叫 Agent A 进行技术面降维打击...\n")
    print(f"标的: {SAMPLE_CONTEXT['name']} ({SAMPLE_CONTEXT['ticker']})")
    print(f"日期: {SAMPLE_CONTEXT['trade_date']}")
    print(f"乖离: bias_ema5={SAMPLE_FEATURES['bias_ema5']}%  bias_ema13={SAMPLE_FEATURES['bias_ema13']}%")
    print(f"VCP: compression={SAMPLE_FEATURES['compression_ratio']}  wyckoff={SAMPLE_FEATURES['wyckoff_ratio']}  dry_up={SAMPLE_FEATURES['vol_dry_up_days']}d")
    print()

    evaluation = get_agent_a_evaluation(SAMPLE_FEATURES, SAMPLE_CONTEXT)

    print("=" * 55)
    print("Agent A 评估结果 (JSON)")
    print("=" * 55)
    print(f"  confidence_score : {evaluation.get('confidence_score')}")
    print(f"  master_confidence: {evaluation.get('master_confidence')}")
    print(f"  ai_reason        : {evaluation.get('ai_reason', '')[:80]}...")
    tp = evaluation.get('trade_plan', {})
    if tp:
        print(f"  trade_plan:")
        print(f"    entry                 : {tp.get('entry', '?')}")
        print(f"    stop_loss_conservative: {tp.get('stop_loss_conservative', '?')}")
        print(f"    stop_loss_aggressive  : {tp.get('stop_loss_aggressive', '?')}")
        print(f"    target_1              : {tp.get('target_1', '?')}")
        print(f"    risk_reward_ratio     : {tp.get('risk_reward_ratio', '?')}")
    print(f"  technical_commentary: {evaluation.get('technical_commentary', '')[:80]}...")
    print("=" * 55)
