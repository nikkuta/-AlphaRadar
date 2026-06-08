# AlphaRadar V1 — 全系统参数与算法规格说明书

> 本文档详细记录每个模块的计算逻辑、参数定义及阈值，供逐条审查。

---

## 目录

1. [全市场扫描流程](#1-全市场扫描流程)
2. [股票筛选五道关卡](#2-股票筛选五道关卡-strategiespy)
3. [技术指标计算](#3-技术指标计算-indicatorspy)
4. [市场温度计（宽度指标）](#4-市场温度计宽度指标-indicatorspy)
5. [板块强度](#5-板块强度-indicatorspy)
6. [VCP 形态特征提取](#6-vcp-形态特征提取-feature_extractorpy)
7. [Master Agent AI 评分](#7-master-agent-ai-评分-master_agentpy)
8. [大盘红绿灯（traffic light）](#8-大盘红绿灯-traffic-light-market_radarpy)
9. [风格 Delta（大小盘对比）](#9-风格-delta大小盘对比-market_radarpy)
10. [主线雷达（TOP100 + AI 聚类）](#10-主线雷达top100--ai-聚类-theme_radarpy)
11. [完整数据管线流程](#11-完整数据管线流程)

---

## 1. 全市场扫描流程

**入口文件**: `scan_market.py`

| 参数 | 值 | 说明 |
|------|-----|------|
| `START_DATE` | `"20220101"` | K 线拉取起始日期 |
| `END_DATE` | 命令行参数或今天 | 截止日，格式 YYYYMMDD |
| `SCAN_LIMIT` | `0` | 0=全量扫描，>0 则只扫前 N 只（调试用） |
| 数据源 | Tushare 盘后日线 | 本地 CSV 缓存 `alpha_radar_backend/cache/daily/` |

**扫描逻辑**:
- 逐只股票调用 `get_daily_data(ts_code, start_date, end_date)`
- 缓存命中（`cache_max >= end_date`）→ 直接读 CSV，无 API 调用，无 sleep
- 缓存未命中 → 调 Tushare API 拉数据，写入缓存，sleep 0.3s（限流）
- 截取 `df[df["trade_date"] <= END_DATE]` 后传入策略引擎

---

## 2. 股票筛选五道关卡 (`strategies.py`)

**类**: `MomentumCoarseFilter`

### 前置校验

| 条件 | 参数 | 说明 |
|------|------|------|
| 最少数据量 | `len(df) >= 101` 行 | 需要 100 天回望 + 1 天当前 |
| 数据起始 | `20220101` ~ `end_date` | 约 1070 个交易日 |

### 关卡详解

#### 关卡 1：多头生命线（MA20 上升通道）

```
条件: close[-1] > MA20[-1]  且  MA20[-1] > MA20[-2]
```

| 参数 | 计算方式 |
|------|----------|
| `MA20` | `close.rolling(window=20).mean()` |
| 判断 | 收盘价必须在 MA20 之上（多头排列）；MA20 今天必须高于昨天（上升通道） |

#### 关卡 2：流动性门槛

```
条件: 近 20 日均成交额 > 5 亿
```

| 参数 | 值 | 说明 |
|------|-----|------|
| `avg_amount_20` | `amount.iloc[-20:].mean()` | Tushare amount 单位: **千元** |
| 阈值 | `500000` 千元 = **5 亿元** | 剔除流动性差的僵尸股 |

#### 关卡 3：百日海拔（首日突破 100 日新高）

```
条件A: today_high >= max(high[-100:])       # 今天创新高
条件B: yesterday_high < max(high[-101:-1])  # 昨天未创新高（首日突破确认）
```

| 参数 | 计算方式 | 说明 |
|------|----------|------|
| `high_100` | `high.iloc[-100:].max()` | 含今天的 100 日最高价 |
| `prev_100_max` | `high.iloc[-101:-1].max()` | 昨天往前 100 天（不含今天）的最高价 |
| 条件B 含义 | 昨天不能是百日新高 | 确保是**首日突破**，排除连续拉高 |

#### 关卡 4：坚实度与动量跨越

```
条件A: body > 0                  # 实体阳线 (收盘 > 开盘)
条件B: upper_shadow < body       # 上影线 < 实体（无长上影抛压）
条件C: pct_chg >= 3.0            # 涨幅 ≥ 3%
```

| 参数 | 计算公式 |
|------|----------|
| `body` | `close - open` |
| `upper_shadow` | `high - max(open, close)` |
| `pct_chg` | Tushare 自带字段（百分比） |

#### 关卡 5：温和爆量引擎

```
条件: 1.2 <= vol_ratio <= 3.0
```

| 参数 | 计算公式 | 说明 |
|------|----------|------|
| `vol_ratio` | `vol.iloc[-1] / vol_ma5.iloc[-2]` | 用**昨天**的 MA5 做分母（避免今天放量抬高分母） |
| `vol_ma5` | `vol.rolling(window=5).mean()` | 5 日均量 |
| 下限 1.2x | 放量确认 | 突破需有资金配合 |
| 上限 3.0x | 排除异常放量 | 避免主力出货/游资抢筹 |

### RS Rating（参考指标，不参与关卡）

```
rs_rating = (close[-1] / close[-21] - 1) × 100
```

- 含义：近 20 日绝对动量收益率
- 用途：排序参考，不直接影响筛选

---

## 3. 技术指标计算 (`indicators.py`)

**函数**: `compute_indicators(df)` → 返回 dict

### 均线系统

| 指标 | 计算 | 说明 |
|------|------|------|
| `MA5` | `close.rolling(5).mean()` | 5 日均线 |
| `MA10` | `close.rolling(10).mean()` | 10 日均线 |
| `MA13` | `close.rolling(13).mean()` | 13 日均线 |
| `MA20` | `close.rolling(20).mean()` | 20 日均线 |
| `MA60` | `close.rolling(60).mean()` | 60 日均线 |
| `VOL_MA5/10/20` | `vol.rolling(N).mean()` | 量能均线 |

### EMA + 乖离率

| 指标 | 计算 | 说明 |
|------|------|------|
| `EMA5` | `close.ewm(span=5, adjust=False).mean()` | 5 日指数移动平均 |
| `EMA13` | `close.ewm(span=13, adjust=False).mean()` | 13 日指数移动平均 |
| `BIAS_EMA5` | `(close - EMA5) / EMA5 × 100` | EMA5 乖离率（%） |
| `BIAS_EMA13` | `(close - EMA13) / EMA13 × 100` | EMA13 乖离率（%） |

### 量比 + RS

| 指标 | 计算 | 说明 |
|------|------|------|
| `vol_ratio` | `vol[-1] / vol_ma5[-2]` | 量比（用昨天 MA5 做分母） |
| `rs_rating` | `(close[-1] / close[-21] - 1) × 100` | 20 日动量 |

### K 线形态

| 指标 | 计算逻辑 | 阈值 |
|------|----------|------|
| `body` | `abs(close - open)` | 实体大小 |
| `upper_shadow` | `high - max(close, open)` | 上影线 |
| `lower_shadow` | `min(close, open) - low` | 下影线 |
| `amplitude` | `high - low` | 振幅 |
| `is_doji` | 实体 < 振幅/3 **且** 上下影差 < 振幅/3 | 十字星 |
| `is_yang_doji` | 十字星 + 收盘 >= 开盘 | 阳十字星 |
| `is_big_yang` | 涨幅 ≥ 5% **或** (收盘≈最高 + 实体 > 振幅×80%) | 大阳线 |
| `is_limit_up` | 主板 pct ≥ 9.8%，创业板/科创 pct ≥ 19.5% | 涨停（`ts_code` 以 30/68 开头为创业板/科创板） |
| `volatility_contraction` | 近 5 日均振幅 < 近 20 日均振幅 × 50% | 波动收缩 |

---

## 4. 市场温度计/宽度指标 (`indicators.py`)

**函数**: `compute_market_breadth(df_list, date)` → 返回 dict

### 核心指标

| 指标 | 计算方式 | 说明 |
|------|----------|------|
| `above_ma20_pct` | `收盘 > MA20 的股票数 / 有效股票总数 × 100` | 全市场多头占比 |
| `new_high_100` | `high[-1] >= max(high[-100:])` 的股票数 | 百日新高家数 |
| `width_50` | `收盘 > SMA50 的股票数 / 总数 × 100` | 中线宽度（50 日均线以上占比） |
| `count_250y` | `收盘 >= 250日滚动最高 × 0.98` 的股票数 | **年度新高家数**（核心指标） |
| `advance_count` | 当日涨幅 > 0 的股票数 | 上涨家数 |
| `decline_count` | 当日涨幅 < 0 的股票数 | 下跌家数 |

### 后复权处理

宽度指标使用**后复权**收盘价计算（防止除权导致 MA 失真）：

```
ratio = pre_close / prev_close
如果 abs(ratio - 1.0) > 0.005 → 视为除权事件
adj_cum = 累计复权因子
复权价 = 原始收盘价 × adj_cum
```

如果无 `pre_close` 列（如新上市），降级使用原始收盘价。

### count_250y 的具体算法

```python
high_250_ref = priced.rolling(250, min_periods=60).max().iloc[-1]
if priced.iloc[-1] >= high_250_ref * 0.98:
    count_250y += 1
```

- `rolling(250, min_periods=60)`：至少 60 天数据即可计算
- `× 0.98`：收盘在 250 日最高价的 98% 以内即视为年度新高（容错 2%）

---

## 5. 板块强度 (`indicators.py`)

**函数**: `compute_sector_strength(df_list, stock_industry, date)`

### 按行业聚合

| 指标 | 计算 | 说明 |
|------|------|------|
| `avg_pct_chg_today` | 板块内所有股票当日涨幅均值 | 板块整体涨跌 |
| `above_ma20_pct` | 板块内收盘 > MA20 的占比 | 板块多头宽度 |
| `new_high_100` | 板块内创 100 日新高的家数 | 板块突破强度 |
| `new_high_250` | 板块内创 250 日新高的家数 | 板块年度新高数 |
| `avg_return_20` | 板块内各股票 20 日收益率均值 | 板块中期动量 |
| `total_amount` | 板块内所有股票成交额之和 | 板块成交规模 |

### 行业分类来源

Tushare `stock_basic` 接口的 `industry` 字段（申万二级行业，约 110 个行业）。

---

## 6. VCP 形态特征提取 (`feature_extractor.py`)

**函数**: `extract_vcp_features(df)` → 返回 11 个字段的 dict

### 理论基础

基于 Mark Minervini 的 VCP (Volatility Contraction Pattern) + Wyckoff 资金分析法。

### 特征详解

#### 6.1 波动收敛比 `compression_ratio`

```
ATR5[-2] / ATR60[-2]
```

| 参数 | 计算 |
|------|------|
| `ATR` (真实波幅) | `max(High, Prev_Close) - min(Low, Prev_Close)` |
| `ATR5` | `ATR.rolling(5).mean()` |
| `ATR20` | `ATR.rolling(20).mean()` |
| `ATR60` | `ATR.rolling(60).mean()` |
| 取值位置 | `iloc[-2]`（突破前一天，避免突破当天大阳线扭曲） |

| 阈值 | 含义 |
|------|------|
| < 0.6 | 极佳，筹码极度干净 |
| 0.6 ~ 0.8 | 良好 |
| > 1.0 | 波动放大，非 VCP 形态 |

#### 6.2 威科夫资金比 `wyckoff_ratio`

```
近 20 天上涨日总成交量 / 下跌日总成交量（排除突破当天）
```

| 阈值 | 含义 |
|------|------|
| > 1.2 | 上涨放量、下跌缩量，机构吸筹 |
| < 0.8 | 相反，出货嫌疑 |
| 99.9 | 下跌日无成交量的兜底值 |

#### 6.3 底部抬高 `is_higher_lows`

```
60天切为左右两半:
  left_base_low = df[-61:-31].low.min()   # 左半段最低
  right_base_low = df[-31:-1].low.min()   # 右半段最低
is_higher_lows = 1 if right_base_low > left_base_low else 0
```

#### 6.4 锁仓缩量天数 `vol_dry_up_days`

```
突破前 10 天内，当日成交量 < vol_ma20 × 0.65 的天数
```

| 阈值 | 含义 |
|------|------|
| >= 3 | 洗盘冰点，筹码锁定 |
| 0 | 无缩量，可能还在放量 |

#### 6.5 基底阻力位 `base_high_resistance`

```
近 60 天最高价（排除突破当天）
```

含义：第一止盈目标参考位。

#### 6.6 基底深度 `base_max_depth_pct`

```
(base_high - base_low) / base_high × 100
```

| 阈值 | 含义 |
|------|------|
| < 25% | 基底紧凑，拉升阻力小 |
| 25% ~ 35% | 中等深度 |
| > 35% | 套牢盘重，拉升阻力大（AI 扣分项） |

#### 6.7 枢轴低点 `pivot_low`

```
近 15 个交易日最低价（排除突破当天）
```

含义：稳健止损位参考。

#### 6.8 收盘强度 `closing_range_pct`

```
(Close - Low) / (High - Low) × 100
```

| 阈值 | 含义 |
|------|------|
| > 90% | 光头大阳线，收盘极强 |
| 60% ~ 90% | 正常阳线 |
| < 60% | 长上影抛压（AI 扣分项） |
| 100% | 一字涨停板 |
| 0% | 一字跌停板/停牌 |

**一字板特殊处理**: `High == Low` 时分母为 0，通过涨幅判断：
- 涨幅 ≥ 阈值×0.95（主板 9.8%×0.95，创业板 19.5%×0.95）→ 100%
- 否则 → 0%（停牌/异常）

---

## 7. Master Agent AI 评分 (`master_agent.py`)

### 评分框架

| 字段 | 含义 | 范围 |
|------|------|------|
| `master_confidence` | Master Agent 综合置信度 | 0~100 |
| `confidence_score` | 技术面单项分（兼容旧字段） | 0~100 |
| `financial_alert` | 财报异动警报 | 文本 |
| `private_sentiment` | 知识星球情绪摘要 | 文本 |
| `ai_reason` | 200 字融合视角锐评 | 文本 |
| `trade_plan` | 操作计划 JSON | 结构化 |
| `technical_commentary` | 技术面点评 | 文本 |

### 评分标准（0-100）

| 分数区间 | 含义 |
|----------|------|
| 0~30 | 信号质量差，多源矛盾或技术面破位 |
| 31~60 | 信号一般，仅单源支撑 |
| 61~80 | 信号良好，双源共振 |
| 81~100 | 信号极强，三源共振高概率机会 |

### 数据源权重

| 数据源 | 角色 | 权重 |
|--------|------|------|
| 技术面（signals 表） | 安全垫 | 60% |
| 基本面（fina_indicator） | 催化剂（乘数） | 40% |
| 情绪面（知识星球） | 催化剂（乘数） | 40% |

默认模式：纯技术面（`--fina` 需显式传参才加载财报）。

### VCP 加分项（Prompt 内置规则）

| 条件 | 加分 |
|------|------|
| `compression_ratio < 0.6` 且 `vol_dry_up_days >= 3` | +15 |
| `wyckoff_ratio > 1.2`（机构建仓明显） | +10 |
| `is_higher_lows = true`（底部抬高确认） | +5 |
| `closing_range_pct > 90%`（光头大阳线） | +10 |
| `is_limit_up = true`（涨停即正义） | +10（豁免乖离扣分） |

### VCP 扣分项

| 条件 | 扣分 |
|------|------|
| `BIAS_EMA5 > 8%` 且未涨停（乖离反噬） | -15 |
| `closing_range_pct < 60%`（长上影抛压） | -15 |
| `base_max_depth_pct > 35%`（套牢盘重） | -10 |
| `(close - pivot_low) > 2 × ATR20`（止损成本过高） | -15 |

### API 调用参数

| 参数 | 值 |
|------|-----|
| `model` | `deepseek-v4-pro`（来自 .env） |
| `temperature` | `0.3` |
| `max_tokens` | `800` |
| `thinking` | `disabled`（V4 默认开启，关闭以获取标准 JSON） |
| 请求间隔 | `2.0s` |
| 重试次数 | `2` |

### trade_plan 输出字段

| 字段 | 含义 |
|------|------|
| `entry` | 操作指令（如"等待回踩MA5再介入"） |
| `stop_loss_conservative` | 保守止损价（参考 pivot_low） |
| `stop_loss_aggressive` | 激进止损价（参考 day_0_low） |
| `target_1` | 第一目标价（参考 base_high_resistance） |
| `risk_reward_ratio` | 盈亏比（如 "1:2.5"） |

---

## 8. 大盘红绿灯 (Traffic Light) (`market_radar.py`)

### 输入参数

| 参数 | 来源 | 计算方式 |
|------|------|----------|
| `ma20_direction` | 中证全指 `000985.CSI` | MA20 今日 vs 昨日（变化 > 0.1% → up，< -0.1% → down，其余 → flat） |
| `ma60_direction` | 中证全指 | MA60 今日 vs 昨日（同上） |
| `count_250y` | SQLite `market_breadth` 表 | 全市场年度新高家数 |
| `count_250y_ma10` | SQLite `market_breadth` 表 | 近 10 天 count_250y 均值 |
| `width_50` | SQLite `market_breadth` 表 | 全市场 50 日新高占比 |
| `below_ma20_days` | 中证全指历史 | 连续在 MA20 下方天数 |

### 状态机（按优先级从高到低）

| 优先级 | 灯色 | 状态 | 触发条件 | 操作建议 | 仓位上限 |
|--------|------|------|----------|----------|----------|
| 1 | 🔴 RED | 关停交易 | MA20↓ **且** MA60↓ **且** count_250y < **100** | 清仓离场 | 0% |
| 2 | 🟡 YELLOW | 全面退潮 | MA20↓ **且** count_250y < **200** | 全面防守 | 0% |
| 3 | 🟡 YELLOW | 恶性背离 | MA20↑ **且** (count_250y < MA10×**0.6** 或 width_50=冰点) | 持股不进攻 | 30% |
| 4 | 🟡 YELLOW | 局部抱团 | MA20=flat **且** count_250y > **300** | 控仓游击 | 30% |
| 5 | 🟢 GREEN | 共振向上 | MA20↑ **且** count_250y > MA10 | 重拳出击 | 100% |
| 6 | 🟢 GREEN | 良性轮动 | MA20↑ 或 flat（兜底绿） | 防守主线 | 50% |
| 兜底 | 🟡 YELLOW | 全面退潮 | 以上皆不满足 | 全面防守 | 0% |

### width_50 极端值检测

| 条件 | 标签 | 含义 |
|------|------|------|
| 当前 width_50 > 近 10 日均值 × **1.5** 且 > **70%** | 高潮 | 市场极度亢奋 |
| 当前 width_50 < 近 10 日均值 × **0.5** 且 < **30%** | 冰点 | 市场极度悲观 |

---

## 9. 风格 Delta（大小盘对比）(`market_radar.py`)

### 对比标的

| 指数 | 代码 | 代表 |
|------|------|------|
| 科创创业50 | `931643.CSI` | 中大市值 |
| 国证2000 | `399303.SZ` | 中小盘（代理中证2000） |

### 计算方式

| 指标 | 计算 |
|------|------|
| `today_cy50` | 科创创业50 今日涨跌幅 |
| `today_2000` | 国证2000 今日涨跌幅 |
| `cum_return_cy50_3d` | 科创创业50 近 3 日累计涨幅（不含今日） |
| `cum_return_2000_3d` | 国证2000 近 3 日累计涨幅（不含今日） |
| `delta` | `abs(today_cy50 - today_2000)` |
| `stable` | `delta < 0.8` |

### 风格判定规则（按优先级）

| 优先级 | 条件 | 判定 |
|--------|------|------|
| 1 | `delta >= 2.0%` | **撕裂** |
| 2 | 3日累计 双创50 > 国证2000 + **1.0%** | **中大市值** |
| 3 | 3日累计 国证2000 > 双创50 + **1.0%** | **中小盘** |
| 4 | 今日 双创50 > 国证2000 + **0.5%** | **中大市值** |
| 5 | 今日 国证2000 > 双创50 + **0.5%** | **中小盘** |
| 6 | `delta < 0.8%` | **均衡** |
| 7 | 其他 | **撕裂**（delta ≥ 1.5%）或 **均衡** |

---

## 10. 主线雷达（TOP100 + AI 聚类）(`theme_radar.py`)

### Step 1: TOP 100 提取

从 `scan_market.py` 生成的 `snapshot_today.csv` 按成交额降序取前 100 名。

### Step 2: 三维标签计算

#### 维度 1：霸榜值（历史上榜频次）

查询近 5 天 TOP100 出现次数，三级降级（Supabase → SQLite → 冷启动=0）。

| 出现次数 | 标签 |
|----------|------|
| >= 3 | 常驻中军 |
| 1~2 | 插班生 |
| 0 | 新晋 |

#### 维度 2：K 线情绪底色

| 条件 | 标签 |
|------|------|
| 实体比例 > 0.6 且涨幅 > 3% | 坚实大阳 |
| 涨幅 < -3% | 实体大阴 |
| 实体比例 < 0.3 且上影 > 振幅×50% | 长上影诱多 |
| 实体比例 < 0.3 | 十字星 |
| 涨幅 > 5% | 大阳突破 |
| 涨幅 < -5% | 大阴破位 |
| 振幅 = 0（一字板） | 一字板 |
| 其他 | 中性 |

```
实体比例 = |close - open| / (high - low)
```

#### 维度 3：趋势海拔

```
altitude = (250日最高 - 当前收盘) / 250日最高 × 100
```

| 条件 | 标签 |
|------|------|
| altitude < 15% 且 站上 MA60 | 右侧新高附近 |
| 未站上 MA60 且 altitude > 30% | 左侧超跌脉冲 |
| 站上 MA60 | 多头区间 |
| 其他 | 弱势区间 |

### Step 3: AI 语义聚类（DeepSeek API）

将 TOP100 三维标签数据压缩为紧凑文本，发送给 DeepSeek V4-Pro 分析。

#### 聚类规则

| 概念类型 | 条件 |
|----------|------|
| **绝对主线** | 同一概念 ≥ 5 只股票进入 TOP100，且有 [常驻中军] 坐镇 |
| **新主线发车** | 同概念 3~4 只，多为 [新晋] 或 [插班生]，首次集体上榜 |
| **轮动噪音** | 同概念仅 1~2 只，或分散在不同概念 |

#### AI 输出结构

```json
{
  "absolute_mainlines": [{"name": "概念名", "stocks": [...], "reason": "...", "strength": "strong|medium|weak"}],
  "emerging_themes": [{"name": "概念名", "stocks": [...], "reason": "..."}],
  "market_style_summary": "今日市场风格一句话总结",
  "top3_attention": ["最值得关注3只股票及理由"]
}
```

#### API 参数

| 参数 | 值 |
|------|-----|
| `temperature` | `0.3` |
| `max_tokens` | `1500` |
| `thinking` | `disabled` |
| 超时 | `90s` |
| 重试 | `2 次` |

### Step 4: 写入 SQLite

| 表 | 内容 |
|-----|------|
| `top_100_history` | TOP100 历史（用于霸榜值累积） |
| `ai_radar_reports` | AI 聚类结果 JSON + 市场风格摘要 |

---

## 11. 完整数据管线流程

```
scan_market.py          → 全市场扫描 + 筛选 + 温度计 + 板块强度 + TOP100快照
     ↓
market_radar.py         → 红绿灯 + 风格 Delta
     ↓
theme_radar.py          → TOP100 三维标签 + AI 聚类
     ↓
master_agent.py         → 对筛选出的突破股 AI 打分
     ↓
sync_to_supabase.py     → 同步到 Supabase 云
```

### Pipeline 调度顺序 (`pipeline.py`)

| Step | 脚本 | 超时 | 可跳过 |
|------|------|------|--------|
| 1/4 | `scan_market.py` | 3600s | ❌ |
| 2/4 | `star_scraper.py` | 300s | ✅ `--skip-star` |
| 3/4 | `master_agent.py` | 1800s | ✅ `--skip-master` |
| 4/4 | `sync_to_supabase.py` | 600s | ✅ `--skip-sync` |

> 注意：`market_radar.py` 和 `theme_radar.py` 目前**不在** pipeline.py 自动调度中，需手动执行。

---

## 关键参数速查表

| 参数 | 当前值 | 位置 |
|------|--------|------|
| K 线起始日 | `20220101` | `scan_market.py` |
| MA20 窗口 | 20 天 | `strategies.py` |
| 流动性阈值 | 5 亿（500000 千元） | `strategies.py` |
| 百日新高回望 | 100 天 | `strategies.py` |
| 涨幅下限 | 3% | `strategies.py` |
| 量比范围 | 1.2x ~ 3.0x | `strategies.py` |
| count_250y 宽容度 | 98%（`× 0.98`） | `indicators.py` |
| 红灯 count_250y | < 100 | `market_radar.py` |
| 黄灯 count_250y | < 200 | `market_radar.py` |
| width_50 高潮阈值 | > 均值×1.5 且 > 70% | `market_radar.py` |
| width_50 冰点阈值 | < 均值×0.5 且 < 30% | `market_radar.py` |
| Delta 撕裂阈值 | ≥ 2.0% | `market_radar.py` |
| Delta 稳定阈值 | < 0.8% | `market_radar.py` |
| VCP 收敛比极佳 | < 0.6 | `feature_extractor.py` |
| VCP 缩量系数 | vol_ma20 × 0.65 | `feature_extractor.py` |
| AI temperature | 0.3 | `master_agent.py` / `theme_radar.py` |
| AI 打分间隔 | 2.0s | `master_agent.py` |
| Tushare API 限流 | 0.3s（仅 API 调用时） | `data_fetcher.py` |
