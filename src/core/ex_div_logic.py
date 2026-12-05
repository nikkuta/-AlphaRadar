"""
AlphaRadar V3.16 — 除权除息检测纯逻辑
======================================
与 I/O、环境变量无耦合的纯函数，供 data_fetcher.py 与 tests/smoke_test.py 共用。
"""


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
