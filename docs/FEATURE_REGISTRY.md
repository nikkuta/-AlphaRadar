# AlphaRadar V1 — 功能清单与模块地图

> **用途**：AI 修改代码前必须先查阅此文档，确认功能已存在及对应文件位置，避免重复开发或误改。

---

## 一、核心筛选与信号生成

### 1.1 五道关卡动量粗筛
**文件**: `alpha_radar_backend/src/strategies.py` → `momentum_screen()`

| 关卡 | 功能 | 状态 |
|------|------|------|
| 关卡1 | MA20 多头排列 | ✅ 已实现 |
| 关卡2 | 流动性过滤（成交额>500万） | ✅ 已实现 |
| 关卡3 | 百日海拔（首日突破确认） | ✅ 已实现 |
| 关卡4 | K线形态（排除大阴/长上影） | ✅ 已实现 |
| 关卡5 | 量能确认（量比>0.8） | ✅ 已实现 |

**关键逻辑**：
- 首日突破确认：今日高点=100日高点，且昨日高点<昨日100日高点
- 上影线阈值：< 30%（放宽至 30%）

### 1.2 技术指标计算
**文件**: `alpha_radar_backend/src/indicators.py` → `compute_indicators()`

| 指标 | 字段名 | 说明 |
|------|--------|------|
| 均线 | ma5, ma10, ma20, ma60 | 简单移动平均 |
| EMA | ema5, ema13 | 指数移动平均 |
| 乖离率 | bias_ema5, bias_ema13 | 收盘价偏离EMA百分比 |
| 量比 | vol_ratio | 当日成交量/5日均量 |
| RS动量 | rs_rating | 相对强度评分 |
| K线形态 | body, upper_shadow, lower_shadow | 实体/上影/下影长度 |
| 形态识别 | is_doji, is_yang_doji, is_big_yang, is_limit_up | 十字星/阳十字/大阳/涨停 |
| 波动收缩 | volatility_contraction | 振幅收缩标记 |

### 1.3 VCP 形态特征
**文件**: `alpha_radar_backend/src/indicators.py` → `compute_vcp_features()`

| 特征 | 字段名 | 含义 |
|------|--------|------|
| 波动收敛比 | compression_ratio | <0.6 筹码干净 |
| 威科夫资金比 | wyckoff_ratio | >1.2 机构吸筹 |
| 底部抬高 | is_higher_lows | 60日低点对比 |
| 缩量天数 | vol_dry_up_days | 近10日低于均量65%天数 |
| 基底阻力位 | base_high_resistance | 60日最高点 |
| 基底深度 | base_max_depth_pct | 套牢盘重量 |
| 枢轴低点 | pivot_low | 15日最低点（止损参考） |
| ATR | atr_5, atr_20, atr_60 | 真实波动幅度 |
| 收盘强度 | closing_range_pct | >90% 光头阳线 |

---

## 二、AI 打分系统

### 2.1 简化版打分（技术面单项）
**文件**: `ai_scorer.py`

**输入**: signals 表基础字段
**输出**: 
- `confidence_score`: 0-100 分
- `ai_reason`: 简短评价

**用法**:
```bash
python ai_scorer.py 20260608           # 对指定日期打分
python ai_scorer.py 20260608 --dry     # 干跑模式
python ai_scorer.py --all              # 对所有未打分信号打分
python ai_scorer.py --status           # 查看进度
```

**关键参数** (在 `_call_deepseek` 中):
- `"thinking": {"type": "disabled"}` — 必须禁用 V4-Pro 思考模式
- `"max_tokens": 200`

### 2.2 Master Agent 多源融合打分（完整版）
**文件**: `master_agent.py`

**输入源**:
1. 技术面量化数据 (signals 表 — 必有)
2. 基本面财报指标 (fina_indicator — 按需加载)
3. 私域情绪数据 (知识星球纯文本 — 可选)

**输出**:
- `master_confidence`: Master Agent 综合置信度
- `confidence_score`: 技术面单项分
- `financial_alert`: 财报异动警报
- `private_sentiment`: 私域情绪摘要
- `ai_reason`: 200字融合视角锐评
- `trade_plan`: 入场点、止损（保守/激进）、目标位、盈亏比
- `technical_commentary`: VCP 形态、量价配合分析

**用法**:
```bash
python master_agent.py 20260608            # 完整打分
python master_agent.py 20260608 --no-fina  # 跳过财报
python master_agent.py 20260608 --no-star  # 跳过知识星球
python master_agent.py 20260608 --dry      # 干跑模式
```

**关键参数** (在 `_call_deepseek` 中):
- `"thinking": {"type": "disabled"}` — 必须禁用
- `"max_tokens": 800`

**VCP 加分/扣分规则**:
- compression_ratio < 0.6 且 vol_dry_up_days >= 3：+15分
- wyckoff_ratio > 1.2：+10分
- is_higher_lows = true：+5分
- closing_range_pct > 90%：+10分
- is_limit_up = true：+10分（豁免乖离扣分）
- BIAS_EMA5 > 8% 且未涨停：-15分
- closing_range_pct < 60%：-15分
- base_max_depth_pct > 35%：-10分

---

## 三、市场温度计

### 3.1 市场宽度计算
**文件**: `alpha_radar_backend/src/market_breadth.py` → `compute_market_breadth()`

**核心指标**:
- `count_250y`: 站上250日均线的股票数量
- `width_50`: 涨幅>5%的股票数量
- `limit_up_count`: 涨停数量
- `limit_down_count`: 跌停数量

**用法**:
```python
from market_breadth import compute_market_breadth
result = compute_market_breadth(target_date)
```

### 3.2 板块强度排名
**文件**: `alpha_radar_backend/src/sector_strength.py` → `compute_sector_strength()`

**输出**: 申万二级行业强度排名（111个行业）
- 涨幅、换手率、成交额、领涨股

**存储**: `sector_strength` 表

---

## 四、大盘红绿灯

**文件**: `alpha_radar_backend/src/market_radar.py`

**核心逻辑**:
1. 加载 9 大核心指数数据
2. 计算 MA20 方向（上涨/下跌）
3. 结合 count_250y 判断市场状态
4. 输出红绿灯（绿/黄/红）+ 仓位建议

**状态机**:
| 状态 | MA20方向 | count_250y | 信号 | 仓位 |
|------|----------|------------|------|------|
| 全面牛市 | 上涨 | >60% | 🟢 GREEN | 80-100% |
| 结构行情 | 上涨 | 30-60% | 🟡 YELLOW | 50-80% |
| 全面退潮 | 下跌 | <30% | 🔴 RED | 0-20% |

**用法**:
```bash
python alpha_radar_backend/src/market_radar.py 20260608
```

---

## 五、风格偏好分析（Style Delta）

**文件**: `alpha_radar_backend/src/market_radar.py` → `_compute_style_delta()`

**核心逻辑**:
- 科创创业50 vs 国证2000 的相对强弱
- Delta > 0.05：大盘风格（权重蓝筹）
- Delta < -0.05：小盘风格（成长题材）
- Delta 在 ±0.05：均衡风格

**指数配置**:
- 科创创业50: `000688.SH`
- 国证2000: `399005.SZ`

---

## 六、主线雷达（TOP100 + AI 聚类）

**文件**: `alpha_radar_backend/src/theme_radar.py`

**功能**:
1. 提取当日成交额 TOP100 股票
2. 计算三维标签（霸榜值、K线形态、海拔位置）
3. AI 语义聚类（识别绝对主线、新主线发车）
4. 生成市场风格判断

**霸榜值逻辑**:
- 查近 5 天 `top_100_history` 表出现次数
- ≥ 3 次：常驻中军
- 1~2 次：插班生
- 0 次：新晋

**输出**:
- 绝对主线（strong/medium 强度）
- 新主线发车
- 市场风格总结

**存储**:
- `top_100_history` 表：TOP100 历史数据
- `ai_radar_reports` 表：AI 聚类报告（含完整 JSON）

**用法**:
```bash
python alpha_radar_backend/src/theme_radar.py 20260608
```

---

## 七、知识星球爬虫

**文件**: `alpha_radar_backend/src/star_scraper.py`

**功能**:
- 使用 DrissionPage 接管 Chrome 浏览器
- 抓取指定圈子的纯文本帖子
- 自动去重、MD5 校验
- Cookie 持久化（免登录）

**前置条件**:
- Chrome/Edge 浏览器已安装
- `.env` 中配置 `STAR_CIRCLE_URL`
- 首次运行需手动扫码登录

**用法**:
```bash
python alpha_radar_backend/src/star_scraper.py                  # 抓取今天
python alpha_radar_backend/src/star_scraper.py 20260607         # 指定日期
python alpha_radar_backend/src/star_scraper.py --since 24       # 回溯24h
python alpha_radar_backend/src/star_scraper.py --since 48       # 回溯48h
```

**存储**:
- `cache/news/star_posts_{date}.json` — 单日缓存
- `cache/news/star_posts_all.json` — 全量存储

---

## 八、数据源与缓存

### 8.1 Tushare 日线数据
**文件**: `alpha_radar_backend/src/data_fetcher.py`

**接口**:
- `daily`: 日线行情（2000积分，200次/分钟）
- `stock_basic`: 股票列表（限流1次/小时）
- `fina_indicator`: 财务指标（按需加载）
- `index_daily`: 指数日线

**缓存策略**:
- 日线数据缓存至 `cache/daily/{ts_code}.csv`
- 17:00 后强制重跑（数据更新）
- 增量更新：只拉取缺失日期

### 8.2 AKShare 新闻数据
**文件**: `alpha_radar_backend/src/data_fetcher.py` → `get_news_sentiment()`

**功能**:
- 抓取东方财富/同花顺新闻
- 情绪分析（正面/负面/中性）
- 容错降级（服务不可用时返回空）

---

## 九、存储与同步

### 9.1 SQLite 主存储
**文件**: `alpha_radar_backend/cache/alpha_radar.db`

**核心表**:
| 表名 | 说明 | 关键字段 |
|------|------|----------|
| signals | 突破信号 | date, ts_code, confidence_score, ai_reason, trade_plan |
| market_breadth | 市场宽度 | date, count_250y, width_50 |
| sector_strength | 板块强度 | date, industry, pct_chg |
| index_summary | 指数摘要 | date, ts_code, close, pct_chg |
| market_macro_daily | 红绿灯 | date, traffic_light, position_advice |
| top_100_history | TOP100历史 | date, ts_code, rank, amount |
| ai_radar_reports | AI聚类报告 | date, report_json |

### 9.2 Supabase 云端同步
**文件**: `sync_to_supabase.py`

**功能**:
- 本地 SQLite → Supabase PostgreSQL 同步
- MD5 强去重
- 增量同步（只传新增数据）

**用法**:
```bash
python sync_to_supabase.py              # 同步全部表
python sync_to_supabase.py signals      # 只同步 signals
python sync_to_supabase.py --check      # 检查差异
```

---

## 十、管线入口

### 10.1 scan_market.py（核心管线）
**文件**: `scan_market.py`

**执行流程**:
1. 拉取全市场日线数据
2. 计算技术指标
3. 五道关卡筛选
4. 计算市场宽度/板块强度
5. 写入 signals 表 + snapshot_today.csv

**用法**:
```bash
python scan_market.py 20260608
```

### 10.2 pipeline.py（完整流水线）
**文件**: `pipeline.py`

**执行流程**:
1. scan_market.py（筛选）
2. master_agent.py（AI打分）
3. theme_radar.py（主线雷达）
4. sync_to_supabase.py（云同步）

**用法**:
```bash
python pipeline.py 20260608
```

---

## 十一、配置文件

### 11.1 环境变量
**文件**: `alpha_radar_backend/config/.env`

| 变量 | 说明 |
|------|------|
| TUSHARE_TOKEN | Tushare API Token |
| DEEPSEEK_API_KEY | DeepSeek API Key |
| DEEPSEEK_BASE_URL | API 地址（默认 https://api.deepseek.com） |
| DEEPSEEK_MODEL | 模型名（deepseek-v4-pro） |
| SUPABASE_URL | Supabase 项目 URL |
| SUPABASE_KEY | Supabase API Key |
| STAR_CIRCLE_URL | 知识星球圈子 URL |

### 11.2 核心指数配置
**文件**: `alpha_radar_backend/config/settings.py`

```python
CORE_INDICES = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000688.SH": "科创50",
    "000016.SH": "上证50",
    "000905.SH": "中证500",
    "000300.SH": "沪深300",
    "399005.SZ": "国证2000",
    "000852.SH": "中证1000",
}
```

---

## 十二、修改前检查清单

**修改任何文件前，必须确认**：

1. ✅ 查阅此文档，确认功能已存在及对应文件
2. ✅ 检查是否有其他模块依赖此功能
3. ✅ 检查数据库字段是否已存在（避免重复添加）
4. ✅ 检查 prompt 格式是否与 master_agent.py 一致
5. ✅ 检查是否需要禁用 thinking mode（DeepSeek V4-Pro）

**常见陷阱**：
- DeepSeek V4-Pro 必须加 `"thinking": {"type": "disabled"}`
- PowerShell 中 git 命令需用完整路径 `& "C:\Program Files\Git\bin\git.exe"`
- AkShare 成交额单位需归一化（元→千元）
- Supabase 同步前需确保表结构一致

---

## 附录：文件索引

| 文件 | 功能 | 状态 |
|------|------|------|
| `scan_market.py` | 核心管线入口 | ✅ |
| `ai_scorer.py` | 简化版AI打分 | ✅ |
| `master_agent.py` | 多源融合AI打分 | ✅ |
| `theme_radar.py` | 主线雷达 | ✅ |
| `market_radar.py` | 大盘红绿灯 | ✅ |
| `star_scraper.py` | 知识星球爬虫 | ✅ |
| `sync_to_supabase.py` | 云同步 | ✅ |
| `pipeline.py` | 完整流水线 | ✅ |
| `strategies.py` | 筛选策略 | ✅ |
| `indicators.py` | 技术指标 | ✅ |
| `market_breadth.py` | 市场宽度 | ✅ |
| `sector_strength.py` | 板块强度 | ✅ |
| `data_fetcher.py` | 数据源 | ✅ |
| `db.py` | 数据库连接 | ✅ |
