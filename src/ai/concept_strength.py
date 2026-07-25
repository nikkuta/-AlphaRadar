"""
AlphaRadar Daily Briefing Agent — 板块强度 / 消息热度 确定性计算
================================================================
设计文档：docs/Daily_Briefing_Agent_V2_改造设计_20260725.md 第 5 节

原则：所有数字由代码计算，大模型只负责归类和引用，不得自造强度值。

板块强度（type=板块，0~1）：
    涨幅分 = clamp(当日涨幅% / 5, -1, 1)          权重 0.35
    趋势分 = clamp((收盘/MA10 - 1) * 10, -1, 1)   权重 0.25
    量能分 = clamp(量比 / 2, 0, 1)（无数据取 0.5） 权重 0.25
    信号分 = clamp(入选信号家数 / 3, 0, 1)          权重 0.15
    强度 = 加权和，负值截断为 0

消息热度（type=消息，0~1）：
    热度 = (提及大V人数 + 提及小作文条数) / (当日有大V摘要人数 + 当日小作文总条数)
"""
import sys
from pathlib import Path

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ── 可调权重（调整会改变输出，调整需记录）────────────────────────────────────
W_GAIN = 0.35       # 涨幅分权重
W_TREND = 0.25      # 趋势分权重
W_VOLUME = 0.25     # 量能分权重
W_SIGNAL = 0.15     # 信号分权重

GAIN_CAP_PCT = 5.0      # 涨幅封顶：当日涨幅 5% 记满分
TREND_CAP_PCT = 10.0    # 趋势封顶：收盘偏离 MA10 达 10% 记满分
VOL_RATIO_CAP = 2.0     # 量能封顶：量比 2 倍记满分
SIGNAL_COUNT_CAP = 3    # 信号封顶：3 家成分股入选信号记满分

NO_VOLUME_NEUTRAL = 0.5  # 指数无成交量数据时的中性量能分


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def score_gain(pct_chg: float) -> float:
    """涨幅分：当日涨幅 5% 封顶，负涨幅给负分。"""
    return _clamp(pct_chg / GAIN_CAP_PCT, -1.0, 1.0)


def score_trend(close: float, ma10: float) -> float:
    """趋势分：收盘相对 MA10 偏离 10% 封顶。"""
    if not ma10:
        return 0.0
    return _clamp((close / ma10 - 1.0) * (100.0 / TREND_CAP_PCT), -1.0, 1.0)


def score_volume(vol: float, vol_ma5: float) -> float:
    """量能分：量比 2 倍封顶；数据缺失（None）取中性 0.5，真实 0 量给 0 分。"""
    if vol is None or vol_ma5 is None or vol_ma5 <= 0:
        return NO_VOLUME_NEUTRAL
    return _clamp((vol / vol_ma5) / VOL_RATIO_CAP, 0.0, 1.0)


def score_signal(member_signal_count: int) -> float:
    """信号分：3 家成分股入选信号封顶。"""
    return _clamp(member_signal_count / SIGNAL_COUNT_CAP, 0.0, 1.0)


def combine_sector_strength(gain: float, trend: float, volume: float, signal: float) -> float:
    """合成板块强度：加权和，负值截断为 0。"""
    total = W_GAIN * gain + W_TREND * trend + W_VOLUME * volume + W_SIGNAL * signal
    return max(0.0, round(total, 4))


def compute_news_heat(mention_essay_count: int, mention_bigv_count: int,
                      total_essays: int, total_bigvs: int) -> float:
    """消息热度 = 独立来源数 / 当日总来源数。

    独立来源数 = 提及该消息的大V人数 + 提及该消息的小作文条数
    总来源数   = 当日有摘要的大V人数 + 当日小作文总条数
    总来源数为 0 时返回 0（除零保护）。
    """
    denominator = total_bigvs + total_essays
    if denominator <= 0:
        return 0.0
    numerator = mention_bigv_count + mention_essay_count
    return round(min(numerator / denominator, 1.0), 4)


def compute_sector_strength_from_daily(daily_rows: list, member_signal_count: int,
                                       date: str = None) -> dict | None:
    """根据概念指数日线记录计算板块强度（纯函数，便于测试）。

    daily_rows: ths_daily 返回的记录列表（需含 close/pct_change/vol，trade_date 升/降序均可）
    member_signal_count: 该概念成分股中当日入选选股信号的家数
    date: 目标交易日；None 时取记录中最新一天

    返回: {"strength": float, "gain": float, "trend": float,
           "volume": float, "signal": float} 或 None（无数据）
    """
    if not daily_rows:
        return None

    rows = sorted(daily_rows, key=lambda r: r.get("trade_date", ""))
    if date:
        rows = [r for r in rows if r.get("trade_date", "") <= date]
    if not rows:
        return None

    today = rows[-1]
    closes = [r.get("close") for r in rows if r.get("close")]
    vols = [r.get("vol") for r in rows if r.get("vol")]

    close = today.get("close") or 0.0
    pct_chg = today.get("pct_change") or 0.0

    # MA10：记录不足 10 天时用已有记录均值
    ma10 = sum(closes[-10:]) / len(closes[-10:]) if closes else 0.0

    vol = today.get("vol")
    vol_ma5 = (sum(vols[-6:-1]) / len(vols[-6:-1])) if len(vols) >= 2 else None

    gain = score_gain(pct_chg)
    trend = score_trend(close, ma10)
    volume = score_volume(vol, vol_ma5)
    signal = score_signal(member_signal_count)

    return {
        "strength": combine_sector_strength(gain, trend, volume, signal),
        "gain": round(gain, 4),
        "trend": round(trend, 4),
        "volume": round(volume, 4),
        "signal": round(signal, 4),
    }


def _theme_name_candidates(theme_name: str) -> list:
    """兼容入口：实际实现已移至 agent_tools，此处转发保持测试与旧调用可用。"""
    from ai.agent_tools import _theme_name_candidates as _impl
    return _impl(theme_name)


def compute_sector_strength(theme_name: str, date: str, breakout_codes: set = None,
                            concept: dict = None) -> dict | None:
    """完整流程：主题名 → 概念/行业指数 → 板块强度（含 Tushare 调用）。

    theme_name: LLM 归纳的板块主题名
    date: 交易日 YYYYMMDD
    breakout_codes: 当日入选选股信号的股票代码集合（用于信号分）
    concept: 预先解析好的指数记录（语义匹配结果），传入则跳过模糊匹配

    返回: {"strength", "gain", "trend", "volume", "signal",
           "concept_ts_code", "concept_name"} 或 None（概念未匹配，降级按消息处理）
    """
    from ai import agent_tools  # 延迟导入避免循环依赖

    if concept is None:
        concept = agent_tools.fuzzy_lookup_concept(theme_name)
    if not concept:
        return None

    # 只拉最近 40 个自然日（约 28 个交易日），足够算 MA10 和 5 日均量
    from datetime import datetime, timedelta
    end = datetime.strptime(date, "%Y%m%d")
    start = (end - timedelta(days=40)).strftime("%Y%m%d")
    daily = agent_tools.get_concept_daily(concept["ts_code"], start, date)
    daily = sorted(daily, key=lambda r: r.get("trade_date", ""))[-15:]

    member_signal_count = 0
    if breakout_codes:
        members = agent_tools.get_concept_members(concept["ts_code"])
        # 成分股代码与信号代码统一去交易所后缀（如 000001.SZ → 000001）再比对
        member_codes = {str(m.get("con_code", "")).split(".")[0] for m in members}
        stripped_breakout = {str(c).split(".")[0] for c in breakout_codes}
        member_signal_count = len(stripped_breakout & member_codes)

    result = compute_sector_strength_from_daily(daily, member_signal_count, date)
    if result is None:
        return None

    result["concept_ts_code"] = concept["ts_code"]
    result["concept_name"] = concept["name"]
    return result
