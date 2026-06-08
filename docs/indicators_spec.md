# AlphaRadar V1 — 指标工程蓝图（统一版）

> 版本：v3.0 | 最后更新：2026-06-06
> 设计原则：**先存后算** — 底层数据仓库全部搭好，策略只是从仓库里取数据做判断

---

## 架构总览

```
┌─────────────────────────────────────────────────────────────────┐
│                       数据源层（Tushare API）                     │
│  stock_basic + daily + daily_basic + index_daily                │
├─────────────────────────────────────────────────────────────────┤
│                      原始缓存层（CSV，可删可重建）                │
│  cache/stocks.csv              — 股票列表                       │
│  cache/daily/{code}.csv        — 个股日K线                      │
│  cache/daily_basic/{code}.csv  — 个股市值                      │
│  cache/index_daily/{code}.csv  — 大盘指数                      │
├─────────────────────────────────────────────────────────────────┤
│                  主存储层（SQLite 单文件数据库）                  │
│  cache/alpha_radar.db                                           │
│    表: market_breadth   — 市场温度计（每天一行）                 │
│    表: sector_strength  — 板块强度（每天每行业一行）              │
│    表: signals          — 个股信号（只存命中股）                  │
│    表: index_summary    — 指数摘要（每天每指数一行）              │
│                                                                  │
│  CSV 导出功能: 任意表可导出为 CSV 供 Excel 查看                  │
├─────────────────────────────────────────────────────────────────┤
│                       策略引擎层                                 │
│  策略1: MomentumCoarseFilter — Day 0 起爆（已实现）              │
│  策略2: 青山五阶段模式 — 波段低吸（待实现）                     │
└─────────────────────────────────────────────────────────────────┘
```

---

## 模块 A：市场温度计（Market Breadth）

### 目的
全市场聚合指标，决定**仓位轻重**。

### 指标定义

| 字段 | 类型 | 公式 | 所需数据 |
|---|---|---|---|
| `date` | str | 交易日 | trade_date |
| `valid_count` | int | 当日有交易数据的股票总数 | daily |
| `above_ma20_count` | int | close > MA20 的股票数 | close (需20天) |
| `above_ma20_pct` | float | above_ma20_count / valid_count * 100 | - |
| `above_ma50_count` | int | close > MA50 的股票数 | close (需50天) |
| `above_ma50_pct` | float | above_ma50_count / valid_count * 100 | - |
| `new_high_100` | int | 创百日新高 (high = 近100日max) 的股票数 | high (需100天) |
| `new_high_250` | int | 创一年新高 (high = 近250日max) 的股票数 | high (需250天) |
| `advance_count` | int | pct_chg > 0 的股票数 | pct_chg |
| `decline_count` | int | pct_chg < 0 的股票数 | pct_chg |
| `flat_count` | int | pct_chg == 0 的股票数 | pct_chg |
| `advance_ratio` | float | advance / (advance + decline) * 100 | - |
| `avg_close` | float | 全市场 close 均值（代理平均股价） | close |

### 信号参考（不作为过滤条件）

```
above_ma50_pct < 20  → 冰点区域（左侧可考虑加仓）
above_ma50_pct > 70  → 沸点区域（左侧可考虑减仓）
背离：指数创新高 + above_ma50_pct 下降 → 警惕回调
新高背离：普跌(advance < 1000) + new_high_250 上升 → 左侧寻底信号
new_high_250 < 20   → 可操作标的极少，建议空仓休息
```

### 存储位置

SQLite 表 `market_breadth`（主存储） + CSV 导出功能（辅助查看）

| 操作 | 命令 |
|---|---|
| 写入 | INSERT 一行到 market_breadth 表 |
| 查询 | `SELECT * FROM market_breadth WHERE date = '20260606'` |
| 回溯 | `SELECT * FROM market_breadth WHERE date BETWEEN '20260401' AND '20260430'` |
| 导出 | `python export.py market_breadth --date 20260606` → CSV |

---

## 模块 B：板块强度（Sector Strength）

### 目的
按 `stock_basic.industry` 分组聚合，定位**关注方向**。

### 指标定义

| 字段 | 类型 | 公式 | 所需数据 |
|---|---|---|---|
| `date` | str | 交易日 | - |
| `industry` | str | 行业名称（Tushare stock_basic.industry） | stock_basic |
| `stock_count` | int | 该行业股票总数 | stock_basic |
| `above_ma20_count` | int | 行业内 close > MA20 的股票数 | close |
| `above_ma20_pct` | float | 占比 | - |
| `new_high_100` | int | 行业内百日新高股票数 | high |
| `new_high_250` | int | 行业内一年新高股票数 | high |
| `avg_pct_chg_today` | float | 行业内当日 pct_chg 均值 | pct_chg |
| `avg_return_20` | float | 行业内所有股票近20日 pct_chg 均值的均值 | pct_chg (需20天) |
| `total_amount` | float | 行业内当日成交额合计（千元） | amount |

### 排序参考

- 按 `new_high_100` 降序 → **容量排名**（哪些板块新高股最多）
- 按 `avg_return_20` 降序 → **强度排名**（哪些板块涨得最猛）
- 容量与强度往往重合，重合的板块重点关注

### 存储位置

SQLite 表 `sector_strength`（主存储） + CSV 导出

| 操作 | 命令 |
|---|---|
| 写入 | 每天 INSERT ~70 行（每行业一行） |
| 查询最强板块 | `SELECT * FROM sector_strength WHERE date='20260606' ORDER BY new_high_100 DESC LIMIT 10` |
| 导出 | `python export.py sector_strength --date 20260606` → CSV |

---

## 模块 C：个股信号库（Stock Signals）

### 目的
对全市场每只股票计算技术指标，**只存储当日通过策略筛选的命中股**。

### 策略引擎

个股信号由策略引擎（`strategies.py`）产生。当前已实现：

- **MomentumCoarseFilter**（五道关卡粗筛）：MA20 多头 + 流动性 5 亿 + 百日新高 + 坚实阳线 + 温和爆量

待实现（来自青山策略体系）：

- **青山五阶段模式**：上涨中继 / EMA5小平台 / EMA5大平台 / EMA13回踩 / 超跌企稳

### 信号字段定义

每行一条命中股，字段分为 5 类：

#### 基础行情（来自 daily）

| 字段 | 类型 | 说明 |
|---|---|---|
| `date` | str | 交易日 YYYYMMDD |
| `ts_code` | str | 股票代码 |
| `name` | str | 股票名称 |
| `industry` | str | 所属行业 |
| `open` | float | 开盘价 |
| `high` | float | 最高价 |
| `low` | float | 最低价 |
| `close` | float | 收盘价 |
| `vol` | float | 成交量（手） |
| `amount` | float | 成交额（千元） |
| `pct_chg` | float | 涨跌幅 (%) |

#### 均线系统（计算得出）

| 字段 | 类型 | 说明 |
|---|---|---|
| `ma5` | float | 5日均线（价格） |
| `ma10` | float | 10日均线 |
| `ma20` | float | 20日均线 |
| `ma60` | float | 60日均线 |
| `vol_ma5` | float | 5日成交量均线 |
| `vol_ma10` | float | 10日成交量均线 |
| `vol_ma20` | float | 20日成交量均线 |

#### EMA + 乖离率（计算得出）

| 字段 | 类型 | 说明 |
|---|---|---|
| `ema5` | float | 5日指数移动平均 |
| `ema13` | float | 13日指数移动平均 |
| `bias_ema5` | float | 对EMA5乖离率 (%) = (close - ema5) / ema5 * 100 |
| `bias_ema13` | float | 对EMA13乖离率 (%) |

#### 量比 + 动量（计算得出）

| 字段 | 类型 | 说明 |
|---|---|---|
| `vol_ratio` | float | 当日量比 = vol / vol_ma5(前一日) |
| `rs_rating` | float | RS动量 = 近20日收益率 (%) |

#### K线形态（计算得出，布尔值）

| 字段 | 类型 | 说明 |
|---|---|---|
| `body` | float | 实体长度 = abs(close - open) |
| `upper_shadow` | float | 上影线 = high - max(close, open) |
| `lower_shadow` | float | 下影线 = min(close, open) - low |
| `amplitude` | float | 振幅 = high - low |
| `is_doji` | int | 十字星 (0/1) |
| `is_yang_doji` | int | 阳十字星 (0/1) |
| `is_big_yang` | int | 大阳线 pct_chg>=5% 或 close接近high (0/1) |
| `is_limit_up` | int | 涨停 (0/1) |
| `volatility_contraction` | int | 波动收缩: 近5日振幅均值 < 近20日振幅均值*0.5 (0/1) |

#### 策略判定 + 预留

| 字段 | 类型 | 说明 |
|---|---|---|
| `strategy` | str | 产生信号的策略名 (如 "MomentumCoarseFilter" / "CONTINUATION") |
| `pattern_stage` | str | 青山五阶段: CONTINUATION / EMA5_SMALL / EMA5_LARGE / EMA13_PULL / OVERSOLD |
| `confidence_score` | float | AI 置信度评分（预留，初始填 0） |
| `ai_reason` | str | AI 判定理由（预留，初始填空） |

### 存储位置

SQLite 表 `signals`（主存储） + CSV 导出

| 操作 | 命令 |
|---|---|
| 写入 | 每天 INSERT 当天命中的股票 |
| 查某股历史信号 | `SELECT * FROM signals WHERE ts_code='002421.SZ' ORDER BY date DESC` |
| 查某天所有命中 | `SELECT * FROM signals WHERE date='20260606'` |
| 查特定策略 | `SELECT * FROM signals WHERE strategy='MomentumCoarseFilter'` |
| 导出 | `python export.py signals --date 20260606` → CSV |

### 幂等策略

- INSERT 前先检查 `(date, ts_code)` 是否已存在
- 已存在则 UPDATE，不存在则 INSERT（UPSERT 语义）

---

## 模块 D：大盘指数缓存（Index Daily）

### 目的
存储主要指数日线数据，用于市场趋势判断和背离检测。

### 指数清单

| 指数名称 | 代码 | 用途 |
|---|---|---|
| 上证指数 | 000001.SH | 大盘风向 |
| 深证成指 | 399001.SZ | 大盘风向 |
| 创业板指 | 399006.SZ | 成长风格 |
| 科创50 | 000688.SH | 科技风格 |
| 沪深300 | 000300.SH | 权重风格 |
| 中证500 | 000905.SH | 中盘风格 |
| 中证1000 | 000852.SH | 小盘风格 |
| 国证2000 | 399303.SZ | 微盘风格 |

### 数据获取

使用 Tushare `index_daily` 接口，字段与 daily 相同（ts_code, trade_date, open, high, low, close, vol, amount, pct_chg）。

### 缓存策略

- 每只指数一个 CSV：`cache/index_daily/{ts_code}.csv`
- 缓存逻辑与个股 daily 完全一致（命中则读，未命中则拉+缓存）
- 时间范围：与个股 K 线一致（20220101 ~ 今天）

### 衍生指标（按需计算，不单独存储）

| 指标 | 公式 | 说明 |
|---|---|---|
| 指数 MA5/MA13 | close.rolling(5/13).mean() | EMA5/EMA13 趋势判断 |
| 指数 above/below EMA | close > EMA5 且 EMA5 > EMA13 | 近期新高指数趋势状态 |
| 背离检测 | 指数创新高 + above_ma50_pct 下降 | 市场温度计配合使用 |

---

## 模块 E：市值数据（Daily Basic）— 待接入

### 目的
获取个股总市值、流通市值，用于流动性判断和市值风格分析。

### 数据获取

使用 Tushare `daily_basic` 接口（2000 积分可用）。

关键字段：`ts_code, trade_date, total_mv, circ_mv, turnover_rate, pe, pb`

### 缓存策略

- 每只股票一个 CSV：`cache/daily_basic/{ts_code}.csv`
- 与 daily 缓存逻辑一致
- **注意限频**：daily_basic 也有调用频率限制，需要和 daily 一样加 sleep

### 与信号库的关系

信号 CSV 中预留了 `total_mv` 和 `circ_mv` 字段，后续接入 daily_basic 后回补。
当前阶段先不接入，优先级低于模块 A~D。

---

## SQLite 表结构定义

所有数据存储在单个文件：`cache/alpha_radar.db`（Python 内置 sqlite3，零依赖）

### market_breadth 表

```sql
CREATE TABLE IF NOT EXISTS market_breadth (
    date             TEXT PRIMARY KEY,
    valid_count      INTEGER,
    above_ma20_count INTEGER,
    above_ma20_pct   REAL,
    above_ma50_count INTEGER,
    above_ma50_pct   REAL,
    new_high_100     INTEGER,
    new_high_250     INTEGER,
    advance_count    INTEGER,
    decline_count    INTEGER,
    flat_count       INTEGER,
    advance_ratio    REAL,
    avg_close        REAL
);
```

### sector_strength 表

```sql
CREATE TABLE IF NOT EXISTS sector_strength (
    date                TEXT,
    industry            TEXT,
    stock_count         INTEGER,
    above_ma20_count    INTEGER,
    above_ma20_pct      REAL,
    new_high_100        INTEGER,
    new_high_250        INTEGER,
    avg_pct_chg_today   REAL,
    avg_return_20       REAL,
    total_amount        REAL,
    PRIMARY KEY (date, industry)
);
```

### signals 表

```sql
CREATE TABLE IF NOT EXISTS signals (
    date                    TEXT,
    ts_code                 TEXT,
    name                    TEXT,
    industry                TEXT,
    -- 基础行情
    open                    REAL,
    high                    REAL,
    low                     REAL,
    close                   REAL,
    vol                     REAL,
    amount                  REAL,
    pct_chg                 REAL,
    -- 均线系统
    ma5                     REAL,
    ma10                    REAL,
    ma20                    REAL,
    ma60                    REAL,
    vol_ma5                 REAL,
    vol_ma10                REAL,
    vol_ma20                REAL,
    -- EMA + 乖离率
    ema5                    REAL,
    ema13                   REAL,
    bias_ema5               REAL,
    bias_ema13              REAL,
    -- 量比 + 动量
    vol_ratio               REAL,
    rs_rating               REAL,
    -- K线形态
    body                    REAL,
    upper_shadow            REAL,
    lower_shadow            REAL,
    amplitude               REAL,
    is_doji                 INTEGER DEFAULT 0,
    is_yang_doji            INTEGER DEFAULT 0,
    is_big_yang             INTEGER DEFAULT 0,
    is_limit_up             INTEGER DEFAULT 0,
    volatility_contraction  INTEGER DEFAULT 0,
    -- 策略判定 + 预留
    strategy                TEXT,
    pattern_stage           TEXT,
    confidence_score        REAL DEFAULT 0,
    ai_reason               TEXT DEFAULT '',
    PRIMARY KEY (date, ts_code)
);
```

### index_summary 表

```sql
CREATE TABLE IF NOT EXISTS index_summary (
    date        TEXT,
    ts_code     TEXT,
    name        TEXT,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    vol         REAL,
    amount      REAL,
    pct_chg     REAL,
    ma5         REAL,
    ma13        REAL,
    ema5        REAL,
    ema13       REAL,
    PRIMARY KEY (date, ts_code)
);
```

### 索引（加速查询）

```sql
CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(date);
CREATE INDEX IF NOT EXISTS idx_signals_code ON signals(ts_code);
CREATE INDEX IF NOT EXISTS idx_signals_strategy ON signals(strategy);
CREATE INDEX IF NOT EXISTS idx_sector_date ON sector_strength(date);
CREATE INDEX IF NOT EXISTS idx_index_date ON index_summary(date);
```

### CSV 导出功能

```python
# export.py — 将 SQLite 表导出为 CSV
def export_table(table_name, date=None, output_dir="exports/"):
    """导出指定表/日期为 CSV，方便 Excel 查看"""
    import sqlite3, pandas as pd
    conn = sqlite3.connect("cache/alpha_radar.db")
    query = f"SELECT * FROM {table_name}"
    if date:
        query += f" WHERE date = '{date}'"
    df = pd.read_sql(query, conn)
    path = f"{output_dir}/{table_name}_{date or 'all'}.csv"
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print(f"导出完成: {path} ({len(df)} 行)")
```

---

## 实现优先级

| 阶段 | 模块 | 工作量 | 说明 |
|---|---|---|---|
| **已完成** | 数据源 + CSV 缓存 | - | daily + stock_basic 缓存已就绪 |
| **已完成** | MomentumCoarseFilter | - | 五道关卡粗筛已实现 |
| **Phase 1** | SQLite 初始化 + 表创建 | 小 | 建库建表 + DB 模块封装 |
| **Phase 1** | 模块 A: 市场温度计 | 中 | 全量扫描时顺带算，INSERT 到 SQLite |
| **Phase 1** | 模块 B: 板块强度 | 小 | 按 industry 分组聚合 |
| **Phase 1** | 模块 C: 信号库字段扩充 | 中 | signals 表加入均线/EMA/形态字段 |
| **Phase 2** | 模块 D: 大盘指数 | 小 | get_index_data() + 8 指数缓存 |
| **Phase 2** | CSV 导出工具 | 小 | export.py 命令行工具 |
| **Phase 3** | 模块 E: 市值数据 | 中 | daily_basic 接口 + 缓存 |
| **Phase 4** | 青山五阶段模式 | 大 | 五种 pattern 判定逻辑 |
| **Phase 5** | AI 打分 | - | 数据齐了再接 DeepSeek API |

---

## 附录：计算公式速查

```python
# 均线
ma_n = close.rolling(window=n).mean()       # MA5/10/20/50/60

# EMA
ema_n = close.ewm(span=n, adjust=False).mean()  # EMA5/EMA13

# 乖离率
bias = (close - ema_n) / ema_n * 100

# 量比
vol_ratio = vol / vol_ma5.shift(1)           # 当日量 / 前一日MA5量

# RS Rating (代理)
rs = (close / close.shift(21) - 1) * 100     # 近20日收益率

# 新高判定
is_new_high_100 = high >= high.rolling(100).max()
is_new_high_250 = high >= high.rolling(250).max()

# 十字星
body = abs(close - open)
amplitude = high - low
is_doji = (body < amplitude / 3) and (abs(upper_shadow - lower_shadow) < amplitude / 3)

# 大阳线
is_big_yang = (pct_chg >= 5.0) or (close == high and body > amplitude * 0.8)

# 波动收缩
avg_amp_5 = (high - low).rolling(5).mean()
avg_amp_20 = (high - low).rolling(20).mean()
vol_contraction = avg_amp_5 < avg_amp_20 * 0.5

# 全市场平均股价（替代通达信平均股价指数）
avg_close = all_stocks_close_today.mean()
```
