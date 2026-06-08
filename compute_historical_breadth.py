"""
AlphaRadar V1 — 历史市场宽度时间序列计算
==========================================
向量化计算全市场宽度指标，供前端绘制趋势走势图。

输出指标（逐日时间序列）：
  • width_50    — 50日均线上方占比（%），类似同花顺"平均股价"趋势
  • count_250y  — 接近250日新高家数，类似同花顺"历史新高指数"
  • index_close — 中证全指 (000985.CSI) 收盘价

计算架构（严格遵循向量化规范）：
  Phase 1: 加载全市场面板数据 Panel Data（从本地缓存拼装）
  Phase 2: pre_close 推算隐含复权系数（零额外 API 调用）+ SMA50 + 250日新高
  Phase 3: groupby('date') 横向聚合 → 全局宽度时序
  Phase 4: 与中证全指对齐，输出 JSON + CSV

复权原理（pre_close 推算法）：
  除权日当天 pre_close ≠ 前一日 close，差值即为除权缺口。
  adj_event = pre_close[t] / close[t-1]  →  除权日 < 1.0
  累计复权系数 = adj_event.cumprod()
  后复权价 = close × 累计系数
  ⚠️ 仅覆盖面板窗口内的除权事件，更早的事件未纳入（影响极小）。

用法：
    python compute_historical_breadth.py            # 默认 END_DATE=今天，LOOKBACK=300天
    python compute_historical_breadth.py 20260606   # 指定截止日
    python compute_historical_breadth.py 20260606 365  # 指定截止日+回溯天数
"""

import sys
import json
from pathlib import Path

import pandas as pd

# ── 将 src/ 加入模块搜索路径 ────────────────────────────────────────────────────
_SRC_DIR = str(Path(__file__).resolve().parent / "alpha_radar_backend" / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from data_fetcher import get_index_data, DAILY_CACHE_DIR  # noqa: E402

# ── 常量配置 ────────────────────────────────────────────────────────────────────
WARMUP_BUFFER = 500          # 250日均线 + 充足预热期（交易日）
INDEX_CODE = "000985.CSI"    # 中证全指（主图指数）


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 1: 面板数据加载
# ═══════════════════════════════════════════════════════════════════════════════

def load_panel_from_cache(panel_start: str, end_date: str) -> pd.DataFrame:
    """
    从 cache/daily/*.csv 拼装全市场面板（仅加载必需列，最小化内存）。

    返回 MultiIndex(date, ts_code) DataFrame: [close, pre_close]
    """
    cache_dir = DAILY_CACHE_DIR
    if not cache_dir.exists():
        print(f"[FATAL] 日线缓存不存在: {cache_dir}")
        return pd.DataFrame()

    files = sorted(cache_dir.glob("*.csv"))
    print(f"[1/4] 加载面板: {len(files)} 只股票 (from {panel_start})")

    frames = []
    loaded = 0
    skipped = 0

    for i, fp in enumerate(files):
        if (i + 1) % 1000 == 0:
            print(f"  ... {i+1}/{len(files)}")

        ts_code = fp.stem
        try:
            df = pd.read_csv(
                fp,
                dtype={"ts_code": str, "trade_date": str},
                usecols=["trade_date", "close", "pre_close"],
            )
            df = df[df["trade_date"] >= panel_start]
            if df.empty:
                skipped += 1
                continue

            df["ts_code"] = ts_code
            frames.append(df[["trade_date", "ts_code", "close", "pre_close"]])
            loaded += 1
        except Exception:
            skipped += 1

    if not frames:
        print("[FATAL] 无有效面板数据")
        return pd.DataFrame()

    panel = pd.concat(frames, ignore_index=True)
    panel.rename(columns={"trade_date": "date"}, inplace=True)
    panel.set_index(["date", "ts_code"], inplace=True)
    panel.sort_index(inplace=True)

    print(f"  已加载: {loaded} 只 | 跳过: {skipped} | {len(panel):,} 行")
    return panel


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 2+3: 向量化复权 + 降维计算（全 Pandas，零 for 循环）
# ═══════════════════════════════════════════════════════════════════════════════

def compute_breadth_vectorized(panel: pd.DataFrame) -> pd.DataFrame:
    """
    全向量化计算管线：
      ① pre_close 推算隐含复权系数
      ② 后复权价 = close × 累计复权系数
      ③ SMA50 (groupby + transform + rolling)
      ④ 250日滚动最高价 (groupby + transform + rolling)
      ⑤ 横向聚合: width_50 + count_250y
    """
    print("[2/4] 隐含复权系数 + 向量化降维...")

    # ── Step 1: 检测除权事件 → 累计复权系数 ──
    # 前一天的收盘价
    prev_close = panel.groupby(level="ts_code")["close"].shift(1)

    # 除权比率: 正常交易日 ≈ 1.0，除权日 < 1.0（如送股后 0.5）
    ratio = panel["pre_close"] / prev_close

    # 只对显著偏离的事件应用复权（阈值 0.5%，覆盖四舍五入误差）
    ex_event = (ratio - 1.0).abs() > 0.005
    adj_event = ratio.where(ex_event, 1.0)

    # 累计后复权系数（逐日累积）
    panel["adj_cum"] = adj_event.groupby(level="ts_code").cumprod()

    # ── Step 2: 后复权价 ──
    panel["close_hfq"] = panel["close"] * panel["adj_cum"]

    ex_count = ex_event.sum()
    print(f"  ✓ 复权完成: 检测到 {ex_count:,} 个除权事件")

    price = panel["close_hfq"]

    # ── Step 3: SMA50 ──
    panel["sma50"] = price.groupby(level="ts_code").transform(
        lambda x: x.rolling(50, min_periods=50).mean()
    )
    print("  ✓ SMA50 完成")

    # ── Step 4: 250日滚动最高价 ──
    panel["high_250"] = price.groupby(level="ts_code").transform(
        lambda x: x.rolling(250, min_periods=60).max()
    )
    print("  ✓ 250日新高完成")

    # ═══════════════════════════════════════════════════════════════════════════
    #  Phase 4: 横向聚合 → 全局宽度时间序列
    # ═══════════════════════════════════════════════════════════════════════════
    print("[3/4] 横向聚合 → 全局宽度时序...")

    # width_50: 收盘 > SMA50 的股票占比
    above_sma50 = (panel["close_hfq"] > panel["sma50"]).astype(int)
    panel["above_50"] = above_sma50

    daily_count = panel.groupby(level="date").size()
    daily_above = panel.groupby(level="date")["above_50"].sum()
    width_50 = (daily_above / daily_count * 100).round(2)

    # count_250y: 收盘 >= 250日最高价 × 0.98 的家数
    near_high = (panel["close_hfq"] >= panel["high_250"] * 0.98).astype(int)
    count_250y = near_high.groupby(level="date").sum()

    result = pd.DataFrame({
        "width_50": width_50,
        "count_250y": count_250y.astype(int),
    })
    result.index.name = "date"

    # 清理临时列释放内存
    panel.drop(columns=["adj_cum", "close_hfq", "sma50", "high_250", "above_50"], inplace=True)

    print(f"  输出日期范围: {result.index.min()} ~ {result.index.max()}")
    print(f"  width_50:    {result['width_50'].min():.1f}% ~ {result['width_50'].max():.1f}%")
    print(f"  count_250y:  {result['count_250y'].min()} ~ {result['count_250y'].max()}")

    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  Phase 5: 指数合并 + 输出
# ═══════════════════════════════════════════════════════════════════════════════

def merge_and_export(breadth: pd.DataFrame, end_date: str, lookback: int):
    """拉取中证全指，合并后输出 JSON + CSV。"""
    print(f"[4/4] 拉取中证全指 ({INDEX_CODE}) + 输出...")

    idx_df = get_index_data(INDEX_CODE, "20200101", end_date)
    if idx_df.empty:
        print("  ⚠ 中证全指数据为空，仅输出宽度指标")
        output = breadth
    else:
        idx_series = idx_df.set_index("trade_date")["close"]
        idx_series.index.name = "date"
        output = breadth.join(idx_series.rename("index_close"), how="inner")

    # 截取输出窗口
    trade_dates = sorted(output.index.unique())
    cutoff = max(0, len(trade_dates) - lookback)
    output_dates = trade_dates[cutoff:]
    output = output.loc[output_dates]

    # 日期格式转换
    output.index = pd.to_datetime(output.index, format="%Y%m%d").strftime("%Y-%m-%d")

    # ── JSON 输出 ──
    records = output.reset_index().to_dict(orient="records")
    json_path = Path(__file__).resolve().parent / "exports" / "historical_breadth.json"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)

    # ── CSV 输出 ──
    csv_path = Path(__file__).resolve().parent / "exports" / "historical_breadth.csv"
    output.to_csv(csv_path, encoding="utf-8-sig")

    print(f"\n{'='*60}")
    print(f"[DONE] 历史宽度时间序列已生成")
    print(f"  日期范围: {output.index[0]} ~ {output.index[-1]} ({len(output)} 个交易日)")
    print(f"  JSON: {json_path}")
    print(f"  CSV:  {csv_path}")

    # 打印最后 5 天数据预览
    print(f"\n  最近 5 天预览:")
    print(f"  {'日期':<14} {'中证全指':>10} {'新高家数':>10} {'50日占比':>10}")
    print(f"  {'-'*48}")
    for date_str, row in output.tail(5).iterrows():
        idx_val = f"{row.get('index_close', 0):.2f}" if 'index_close' in output.columns else "N/A"
        print(f"  {date_str:<14} {idx_val:>10} {int(row['count_250y']):>10} {row['width_50']:>9.1f}%")

    print(f"{'='*60}")


# ═══════════════════════════════════════════════════════════════════════════════
#  主入口
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    from datetime import datetime, timedelta

    end_date = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y%m%d")
    lookback = int(sys.argv[2]) if len(sys.argv) > 2 else 300

    print("=" * 60)
    print("AlphaRadar V1 — 历史市场宽度时间序列")
    print("=" * 60)
    print(f"  END_DATE:  {end_date}")
    print(f"  LOOKBACK:  {lookback} 个交易日")
    print(f"  WARMUP:    {WARMUP_BUFFER} 个交易日 (250MA预热)")
    print(f"  INDEX:     {INDEX_CODE} (中证全指)")
    print(f"  复权方式:  pre_close 隐含推算 (零额外API调用)")
    print("=" * 60)

    # 计算面板起始日（end_date 往前推 WARMUP_BUFFER + lookback 个交易日）
    # 用日历日 × 1.6 作为缓冲（覆盖周末+节假日）
    calendar_days_back = int((WARMUP_BUFFER + lookback) * 1.6)
    panel_start_dt = datetime.strptime(end_date, "%Y%m%d") - timedelta(days=calendar_days_back)
    panel_start = panel_start_dt.strftime("%Y%m%d")

    print(f"\n  面板起始日: {panel_start} (约 {calendar_days_back} 个日历日)")
    print()

    # Phase 1: 加载面板
    panel = load_panel_from_cache(panel_start, end_date)
    if panel.empty:
        return

    # Phase 2+3+4: 向量化复权 + 降维 + 聚合
    breadth = compute_breadth_vectorized(panel)

    # Phase 5: 指数合并 + 导出
    merge_and_export(breadth, end_date, lookback)


if __name__ == "__main__":
    main()
