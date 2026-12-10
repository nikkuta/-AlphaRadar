"""
AlphaRadar V3.18 — 除权除息与行情防呆纯逻辑
============================================
与 I/O、环境变量无耦合的纯函数，供 data_fetcher.py、scan_market.py 与 tests/smoke_test.py 共用。
"""

import math


def is_valid_ohlc_row(row: dict) -> bool:
    """校验单日行情 OHLCV 基础合法性（非 NaN/inf、价格 > 0、high >= low）。"""
    try:
        o = float(row["open"])
        h = float(row["high"])
        l = float(row["low"])
        c = float(row["close"])
    except (KeyError, TypeError, ValueError):
        return False
    if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(l) and math.isfinite(c)):
        return False
    if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
        return False
    return True


def is_stale_ohlc_row(curr: dict, prev: dict, tolerance: float = 0.001) -> bool:
    """检测 Tushare 假数据：当日 OHLC 与前一日完全一致。

    若两行均提供 vol 字段，则仅在成交量也一致（或当日 vol <= 0）时判为假数据，
    避免误杀 1~2 元低价股在正常成交下的窄幅横盘日；未提供 vol 时按纯 OHLC 判定。
    """
    try:
        co, ch, cl, cc = float(curr["open"]), float(curr["high"]), float(curr["low"]), float(curr["close"])
        po, ph, pl, pc = float(prev["open"]), float(prev["high"]), float(prev["low"]), float(prev["close"])
    except (KeyError, TypeError, ValueError):
        return False

    if not all(math.isfinite(x) for x in (co, ch, cl, cc, po, ph, pl, pc)):
        return True

    ohlc_same = (
        abs(co - po) < tolerance
        and abs(ch - ph) < tolerance
        and abs(cl - pl) < tolerance
        and abs(cc - pc) < tolerance
    )
    if not ohlc_same:
        return False

    if "vol" in curr and "vol" in prev:
        try:
            cv = float(curr["vol"])
            pv = float(prev["vol"])
            if math.isfinite(cv) and math.isfinite(pv) and cv > 0 and abs(cv - pv) >= 1e-3:
                return False
        except (TypeError, ValueError):
            pass

    return True


def is_ex_dividend_event(
    ts_code: str,
    cache_last_close: float,
    daily_row: dict,
    adj_today_map: dict,
    adj_prev_map: dict,
    price_tol: float = 0.005,
) -> bool:
    """判断个股在当日是否发生除权除息。

    规则：
      1. 优先比对当日与前一交易日的 Tushare adj_factor，变化超过 1e-6 即判定除权；
      2. 辅助比对当日 pre_close 与旧缓存末行 close，偏差超过 0.5% 即判定复权基准断裂。
    """
    adj_t = adj_today_map.get(ts_code)
    adj_p = adj_prev_map.get(ts_code)
    if adj_t is not None and adj_p is not None:
        if abs(float(adj_t) - float(adj_p)) > 1e-6:
            return True

    pre_c = daily_row.get("pre_close")
    if pre_c is not None and cache_last_close and cache_last_close > 0:
        try:
            pre_c_f = float(pre_c)
            if pre_c_f > 0 and abs(pre_c_f - float(cache_last_close)) / float(cache_last_close) > price_tol:
                return True
        except (TypeError, ValueError):
            pass

    return False
