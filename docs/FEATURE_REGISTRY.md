# AlphaRadar V3.13 — 功能清单与模块地图

> **用途**：AI 修改代码前必须先查阅此文档，确认功能已存在及对应文件位置，避免重复开发或误改。
> **版本**: V3.13 | **更新**: 2026-07-04 — 已删除三维打分与 AI 看图模块；sentiment_only 轻量情绪匹配与 concept_only AI 概念聚类成为默认；前端表格简化为 代码/名称/涨幅/行业/概念，AI 市场总结移至主线 Tab

---

## 一、核心筛选与信号生成

### 1.1 五道关卡动量粗筛
**文件**: `src/engine/strategies.py` → `MomentumCoarseFilter.scan()`

| 关卡 | 功能 | 状态 |
|------|------|------|
| 关卡1 | MA20 多头排列 | ✅ 已实现 |
| 关卡2 | 流动性过滤（近20日均额>5亿 | 500,000千元） | ✅ 已实现 |
| 关卡3 | 百日海拔（首日突破确认） | ✅ 已实现 |
| 关卡4 | K线形态（排除大阴/长上影） | ✅ 已实现 |
| 关卡5 | 量能确认（量比1.2~3.0，分母取前一日MA5） | ✅ 已实现 |

**关键逻辑**：
- 首日突破确认：今日高点=100日高点（含今日），且昨日高点<昨日100日高点（排除今日）
- 关卡4三重条件：实体阳线（body>0）∧ 上影线<实体长度（绝对比较）∧ 涨幅≥3%
- 量比分母取前一日MA5：vol[-1] / vol_ma5[-2]，避免当日放量抬高分母导致失真

### 1.1-A 前置市值过滤 🆕 V3.12
**文件**: `scripts/scan_market.py` → `_fetch_large_cap_set()` + 主循环 `if` 跳过

| 条件 | 说明 |
|------|------|
| 阈值 | 总市值 ≥ 100亿（`total_mv >= 1,000,000` 万元） |
| 数据源 | Tushare `daily_basic` 接口，一次性拉取（1 次 API 调用） |
| 位置 | 在 K 线拉取 + daily_indicators 写入**之后**、`MomentumCoarseFilter.scan()` **之前** |
| 降级 | API 失败返回 `None` → 全线放行，不阻断管线 |

**关键设计**：小盘股照常拉 K 线、计算 MA/RS、写入 `daily_indicators`/`rs_daily`、参与 `market_breadth` 宽度统计——仅跳过五关筛选。K 线数据和 market_breadth 完全不受影响。

### 1.1-B MA10 极致缩量黄金坑（二次筛选）🆕 V3.14
**文件**: `src/engine/strategy_ma10_pit.py` → `MA10GoldenPitFilter.scan()`

| 条件 | 规则 | 状态 |
|------|------|------|
| 筛选范围 | 最近 15 个交易日内被 `MomentumCoarseFilter` 选中的股票 | ✅ 已实现 |
| 市值门槛 | 总市值 ≥ 300亿（`total_mv >= 3,000,000` 万元） | ✅ 已实现 |
| 非 ST | 代码/名称不含 ST | ✅ 已实现 |
| 旗杆前置 | 近 15 日最大累计涨幅 ≥ 20%（30/68 开头 ≥ 25%） | ✅ 已实现 |
| 回踩 MA10 | `0.97 <= close / ma10 <= 1.03` | ✅ 已实现 |
| 冰点缩量 | 当日成交量 < 0.9 × **前一日** MA5（与五关突破同一基准） | ✅ 已实现 |
| 趋势保护 | MA10 走平或向上（`ma10.iloc[-1] >= ma10.iloc[-2]`） | ✅ 已实现 |
| 非涨停 | 今日不能是涨停（仍在主升浪，非回踩） | ✅ 已实现 |
| 去重 | 同票同日只写一条 `ma10_golden_pit` | ✅ 已实现 |

**关键逻辑**：
- 该策略是**盘后候选版**，收盘后筛选符合洗盘特征的龙头，第二天 14:45-14:55 人工看盘口决定是否低吸
- 与 `MomentumCoarseFilter` 完全独立，命中后 `signals.strategy = 'ma10_golden_pit'`
- 前端拆分为两个表：上方「信号池 · 选股成果」（breakout），下方「MA10 黄金坑候选」（低吸）
- K 线弹窗头部新增 MA10 策略信息条：`旗杆 X% | 回踩MA10 X.XXX | 缩量至X.XX倍`
- `signals` 表新增 `flagpole_gain` / `ma10_ratio` / `vol_ratio_to_ma5` 三列
- AI 总结 / 概念标签 / 情绪匹配仅处理 `MomentumCoarseFilter` 信号，MA10 信号不参与

### 1.2 技术指标计算
**文件**: `src/engine/indicators.py` → `compute_indicators()`

| 指标 | 字段名 | 说明 |
|------|--------|------|
| 均线 | ma5, ma10, ma20, ma60 | 简单移动平均 |
| EMA | ema5, ema13 | 指数移动平均 |
| 乖离率 | bias_ema5, bias_ema13 | 收盘价偏离EMA百分比 |
| 量比 | vol_ratio | 当日成交量/5日均量 |
| 相对强度 | rs_strength | 通达信原始 RS，跑赢大盘力度（需传入上证指数） |
| K线形态 | body, upper_shadow, lower_shadow | 实体/上影/下影长度 |
| 形态识别 | is_doji, is_yang_doji, is_big_yang, is_limit_up | 十字星/阳十字/大阳/涨停 |
| 波动收缩 | volatility_contraction | 振幅收缩标记 |

**独立函数**: `calculate_original_rs(stock_df, sh_index_df)` — 通达信 RS 逐日计算（前 19 天为 NaN），供 `scan_market.py` 全市场循环写入 `rs_daily` 表。

### 1.3 VCP 形态特征
**文件**: `src/engine/feature_extractor.py` → `extract_vcp_features()`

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

## 二、股票 AI 深度对话 🆕 V3.7
**文件**: `app.py`（FastAPI SSE 代理） + `frontend/index.html`（对话 UI）

**功能**: 从信号池点击 💬 按钮，开启基于管线数据的多轮 AI 对话分析。

**数据流**:
```
信号表 💬 点击 → 前端提取 signal 原始字段
     → POST /api/chat { signal_data, messages, chat_token }
     → [生产] Vercel Rewrite 同源代理 → ECS Caddy → 127.0.0.1:8000
     → [本地] 直连 http://localhost:8000
     → app.py: Prompt 构造（分层注入 + 语义翻译 + 约束管理）
     → DeepSeek API (stream=true, temperature=0.6)
     → SSE 逐 token 返回 → 前端流式渲染
```

**请求链路（生产环境）**:
```
手机/浏览器
  ↓ fetch('/api/chat')  ← 同源请求，无 CORS preflight！
https://fanyucai.top (Vercel)
  ↓ vercel.json rewrite: /api/chat → https://chat.fanyucai.top/api/chat
Chat API (Vercel 服务器解析 DNS → ECS)
  ↓ Caddy 反代
127.0.0.1:8000 (app.py)
  ↓ httpx async stream
DeepSeek API
```

> 设计要点：前端使用相对路径 `/api/chat` 发起同源请求，Vercel 通过 `vercel.json` 配置 Rewrite 代理到 ECS。
> 这彻底消除了跨域（CORS preflight）和手机运营商 DNS 不解析子域名的双重问题。

**后端 `app.py` 核心设计**:
- 复用 `config/settings.py` 的 DeepSeek 配置
- `POST /api/chat` 端点接收 `{signal_data, messages}`，构造分层 System Prompt + 数据注入模板
- 语义翻译函数（MA偏离→盘面语言、VCP→结构解读、追高风险等级）内置于 `app.py`，不依赖外部打分模块
- System Prompt 含知识边界声明、内化反思机制、反模式禁止列表、分析/讨论双模式切换
- 多轮对话超过 15 条时自动追加防遗忘提醒
- **安全**: Token 校验（Header `X-Chat-Token` 或 Body `chat_token`）+ 每 IP 每分钟 10 次速率限制
- CORS 兜底中间件：手动处理 OPTIONS 预检返回 204 + 正则域名白名单
- 前端三级降级策略：normal → no-header → text-plain（自动适配 CORS 受限环境）
- 本地启动: `python app.py` → `http://localhost:8000`
- **生产部署**: 阿里云 ECS（2C2G Ubuntu 24.04）+ Caddy 反向代理（`chat.fanyucai.top` → `127.0.0.1:8000`）+ 自动 Let's Encrypt HTTPS + systemd 保活

**前端设计**:
- 浮动对话面板：桌面端 420px 右侧滑入，移动端全屏覆盖
- 信号表行 💬 按钮独立于 K 线点击（`event.stopPropagation()`）
- 对话历史按 `ar_chat_{ts_code}_{trade_date}` 存 localStorage
- 日期标签显示当前数据日期，可切换历史

**启动方式**:

**本地开发**:
```powershell
# 终端1: 前端
cd frontend; python -m http.server 8080

# 终端2: 对话后端
python app.py
```

**生产部署（ECS + Caddy + Vercel Rewrite）**:
```
ECS: 47.95.194.238 (阿里云 2C2G Ubuntu 24.04)
├── app.py → 127.0.0.1:8000 (uvicorn, systemd 保活)
├── Caddy → 80/443, 自动 Let's Encrypt, 反代 chat.fanyucai.top → 127.0.0.1:8000
└── 一键部署: bash scripts/deploy_ecs.sh

Vercel: fanyucai.top
├── 静态前端 (index.html)
├── vercel.json: rewrite /api/* → https://chat.fanyucai.top/api/*
└── 收益: 同源无 CORS + 免子域名 DNS 依赖

DNS:
├── fanyucai.top → Vercel
└── chat.fanyucai.top → 47.95.194.238 (仅 Vercel 服务器使用，用户终端无需解析)
```

## 三、雪球大V动态抓取 🆕 V2.5

**设计文档**: `docs/雪球大V动态抓取管线接入方案.md`

### 核心定位
- 雪球大V动态作为**独立信息源展示**，**不参与信号打分**
- 与飞书私域完全平行、互不依赖
- 原始内容存本地 SQLite，AI 摘要同步 Supabase

### 版本变更

| 版本 | 变更 |
|------|------|
| V2.1 | 端到端实现：爬虫 → 适配器 → AI摘要 → Supabase → 前端 |
| V2.2 | `date` 字段修复为动态实际发布日期；摘要改为交易日汇总模式 |
| V2.3 | 配置迁移到 `config/xueqiu_users.json`；`lookback_days` 差异化配置 |
| V2.4 | 新增 ±7 天窗口过滤置顶帖；`XUEQIU_FAST_TEST` 快速测试模式 |
| V2.5 | `datetime_exact` 二次校验防跨天污染；抓取/摘要日志增强；`preflight.py` 新增 L5 大V摘要缺口检查；前端改为日期瀑布流 + 横向用户标签 |

### 文件结构

| 文件 | 职责 |
|------|------|
| `src/crawlers/xueqiu_spider.py` | 核心爬虫 `XueqiuCrawler`（从 `scripts/xueqiu_poc.py` 下沉） |
| `scripts/xueqiu_poc.py` | 向后兼容的薄 CLI 入口 |
| `src/crawlers/xueqiu_adapter.py` | 适配层：日缓存、写入 `xueqiu_posts`、按大V分组、幂等摘要检查、±7 天置顶帖过滤、按用户打印命中/漏抓日志 |
| `src/ai/xueqiu_summarizer.py` | DeepSeek AI 摘要，严格按 `target_date` 过滤，输出结构化 JSON，打印过滤前后条数与缓存命中日志 |
| `scripts/preflight.py` | L5 大V摘要缺口检查：近 5 个交易日缺失 `xueqiu_summaries` 时打印补跑命令 |
| `config/xueqiu_users.json` | 大V清单（user_id / name / fetch_limit / lookback_days） |

### 数据表

| 表 | 存储位置 | 同步 Supabase | 内容 |
|----|---------|--------------|------|
| `xueqiu_posts` | SQLite 本地 | ❌ | 大V原始动态 |
| `xueqiu_summaries` | SQLite 本地 + Supabase | ✅ | AI 结构化摘要（含 `posts_hash` 幂等缓存） |

### AI 摘要输出结构
```json
{
  "date": "20260624",
  "user_id": "2292705444",
  "user_name": "metalslime",
  "summary": "一句话总结（简洁，不硬限字数）",
  "key_points": ["要点1", "要点2"],
  "mentions_stocks": ["股票名:代码"],
  "mentions_sectors": ["行业/板块"],
  "action_signals": ["操作建议"],
  "post_count": 3,
  "posts_hash": "md5指纹",
  "model": "deepseek-chat",
  "generated_at": "2026-06-24T17:32:00+08:00"
}
```

### 管线集成
- **Step 2b/6**: 雪球大V动态抓取（与飞书并行，独立于 scan）
- **Step 2c/6**: 雪球大V AI 摘要（依赖 Step 2b，不依赖 scan）
- **Step 6/6**: `sync_to_supabase.py` 同步 `xueqiu_summaries`

### 日期与汇总策略（V2.2 → V2.5 严格化）

- **`xueqiu_posts.date` 字段**：使用动态**实际发布日期**（从 `datetime_exact` 解析），而不是 `target_date`
- **交易日汇总模式**：`xueqiu_summarizer.py` 仅汇总**真实发布日期等于 `target_date`** 的动态，不再跨天合并；`lookback_days` 仅决定爬虫抓取深度，不参与摘要拼接
- **`datetime_exact` 二次校验**：摘要生成时同时校验 `p.date == target_date` 与 `p.datetime_exact.startswith(target_date)`，拦截历史 `date` 字段错误导致的跨天污染
- **`posts_hash` 幂等**：基于过滤后的 posts 计算，同一交易日重复跑管不会重复调用 DeepSeek
- **周末/补跑**：周六/周日发帖不会自动合并到周一；如需纳入某交易日摘要，必须单独跑该日期管线并保证当天有抓到 post

### 过滤与测试模式（V2.4）

- **±7 天窗口过滤**：`xueqiu_adapter.py` 在爬虫返回后过滤掉超出 `target_date ± 7 天` 的置顶帖/精华帖，避免历史帖子重复混入
- **快速测试模式**：设置环境变量 `XUEQIU_FAST_TEST=1` 可缩短爬虫用户间/翻页间延迟，仅用于本地链路验证，不影响生产

### 健壮性与可观测性（V2.5）

- **抓取层日志**：`xueqiu_adapter.py` 打印缓存命中/重新抓取，按用户汇总目标日期命中条数；`target_date` 当天 0 条时 WARN；最新帖比目标日期新超过 1 天时提示可能漏抓历史 post
- **摘要层日志**：`xueqiu_summarizer.py` 每个用户打印「范围 X 条 → 过滤后 Y 条」、posts_hash 缓存命中、当天无动态、生成成功等状态
- **前置检查**：`scripts/preflight.py` L5 检查最近 5 个交易日哪些缺失 `xueqiu_summaries`，并输出补跑命令

### 前端
- 新增"大V"Tab，与大盘/主线/选股并列
- **日期瀑布流**：按交易日（`date`）纵向排列，每个交易日一张卡片；卡片头部显示该日期下最晚生成时间
- **横向用户标签**：每张卡片内用横向标签切换当天不同大V，默认展示当天有数据的第一位大V；无数据的大V不显示
- **手势切换**：内容区支持左右滑动切换用户
- 卡片内容：大V昵称 + 一句话总结 + 要点列表 + 动态数
- **不做股票跳转/高亮/Tab 联动**，完全解耦

---

## 六、市场温度计

### 3.1 市场宽度计算
**文件**: `src/engine/indicators.py` → `compute_market_breadth()`

**核心指标**:
- `count_250y`: 收盘在250日最高×0.98之内的股票数量（核心强度指标）
- `width_50`: 收盘在SMA50上方的占比（核心宽度指标）
- `advance_count` / `decline_count`: 上涨/下跌家数
- `advance_ratio`: 上涨比例
- 🆕 `total_amount`: 两市成交额（亿），来自 `market_macro_daily` 表，前端独立趋势图 + MA60 叠加

**用法**:
```python
from engine.indicators import compute_market_breadth
result = compute_market_breadth(all_stock_data, target_date)
```

---

## 七、大盘趋势 (V3.16 双指标宽度闸门)

**文件**: `src/radar/market_radar.py`

**核心逻辑** (V3.16 重构):
1. 读取市场宽度 `count_250y` 及其滚动 MA10 → 判断强势股动能是否处于扩张
2. 读取市场宽度 `width_50` 及其滚动 MA10 → 判断市场宽度是否处于扩张
3. 双强则 `breadth_gate = OPEN`，允许开新仓；否则 `CLOSED`，禁止开新仓（含一强一弱）
4. 风格 Delta（科创创业50 vs 国证2000）继续保留，作为大小盘风格提示
5. 写入 `market_macro_daily` 表

**闸门规则**:
| 条件 | breadth_gate | 说明 |
|------|--------------|------|
| count_250y ≥ MA10 ∧ width_50 ≥ MA10 | OPEN | 强势股动能 + 市场宽度双扩张，允许开新仓 |
| count_250y < MA10 | CLOSED/c250 | 强势股动能退潮，回避 |
| width_50 < MA10 | CLOSED/w50 | 市场宽度退潮，回避 |
| 双破 | CLOSED/both | 系统性退潮 |
| MA10 为 0/None | CLOSED/insufficient | 数据不足 |

> 注：V3.8-L 及更早的红绿灯二级状态机已移除；旧字段 `traffic_climate`、`momentum_state`、`action_instruction`、`max_position_pct` 在 `market_macro_daily` 表中保留以兼容历史数据，但新数据不再写入。

**用法**:
```bash
python src/radar/market_radar.py 20260610
```

---

## 八、风格偏好分析（Style Delta）V3.0

**文件**: `src/radar/market_radar.py` → `compute_style_delta()`

**核心逻辑**:
- 对比科创创业50 vs 国证2000 的 3 日累计涨幅（含今日）和今日涨跌幅
- Delta = |今日双创50涨幅 - 今日国证2000涨幅|（百分比绝对值）
- V3.0 七级优先级风格判定：

| 优先级 | 条件 | 风格 | 设计意图 |
|--------|------|------|----------|
| 1 | Delta ≥ 2.0% | 撕裂 | 大小票严重背离，极端行情 |
| 2 | 3日 双创 > 国证 + 1.0% | 中大市值 | 中期趋势偏大票 |
| 3 | 3日 国证 > 双创 + 1.0% | 中小盘 | 中期趋势偏小票 |
| 4 | 今日 双创 > 国证 + 0.5% | 中大市值 | 日内偏大票 |
| 5 | 今日 国证 > 双创 + 0.5% | 中小盘 | 日内偏小票 |
| 6 | Delta < 0.8% | 均衡 | 大小票同步，稳定 |
| 7 | Delta ≥ 1.5% | 撕裂 | 次极端撕裂 |
| 兜底 | 其他 | 均衡 | 默认 |

**指数配置**:
- 科创创业50: `931643.CSI`
- 国证2000: `399303.SZ`

**参数速查**: Delta撕裂≥2.0%, Delta稳定<0.8%, 3日领先>1.0%, 当日领先>0.5%, 兜底撕裂≥1.5%

**前端语义转换 (V3.8-L+)**: 后端存储 `style_direction` + `style_stable` 原始值，前端合并为人话标签：

| 组合 | 显示 | 配色 |
|------|------|------|
| 中大市值+稳定 | 大票主导 | 蓝底亮字 |
| 中大市值+波动 | 大票偏强 | 蓝底淡字 |
| 中小盘+稳定 | 小票主导 | 橙底亮字 |
| 中小盘+波动 | 小票偏强 | 橙底淡字 |
| 均衡+稳定 | 同步 | 灰底 |
| 均衡+波动 | 混沌 | 灰底斜体 |
| 撕裂+任意 | 撕裂 | 红底亮字 |

---

## 九、主线雷达 TOP100 + AI 语义聚类 (V3.0)

**文件**: `src/radar/theme_radar.py`

**功能**:
1. 提取当日成交额 TOP100 股票
2. 计算三维标签（霸榜值、K线形态、海拔位置）
3. AI 语义聚类 — V3.0 Prompt（四大规则：聚类定性/允许无主线/概念命名规范/强制JSON输出）
4. 生成市场风格判断

**V3.0 聚类类型** (`clusters[]` 扁平数组，`cluster_type` 区分):
- **今日绝对主线**: 同一细分逻辑 ≥3只，必须含 [常驻中军] + [坚实大阳]
- **新主线发车**: ≥3只，全部 [新晋/插班生] + [右侧新高附近] + 成交额 ≥15亿
- **防守阵地**: 高股息/大盘权重，缺乏 [坚实大阳]
- **轮动/诱多噪音**: 逻辑松散，大面积 [左侧超跌脉冲]/[长上影诱多]
- **允许"无主线"**: 行情低迷时一票否决

**V3.0 JSON 格式**: `clusters[]` 替代旧版 `absolute_mainlines[] + emerging_themes[]`，股票用对象 `{"code","name","tags"}` 替代纯字符串

**前端 UI (V3.7)**:
- 卡片流 grid 布局，左右分栏：左列固定（名称+涨跌幅），右列统一滑动（标签 `max-w-[9em]`）
- 折叠按钮：主线类默认展开，防守/噪音默认折叠
- 信号池表格 `overflow-x:auto` 水平滑动，行业列移至最右，表头 `whitespace-nowrap` 防换行

**霸榜值逻辑**:
- 查近 5 天 `top_100_history` 表出现次数
- ≥ 3 次：常驻中军
- 1~2 次：插班生
- 0 次：新晋

**存储**:
- `top_100_history` 表：TOP100 历史数据
- `ai_radar_reports` 表：AI 聚类报告（`theme_clusters` 字段存 JSON）

**用法**:
```bash
python src/radar/theme_radar.py 20260610
```

---

## 十、飞书私域爬虫

### 7.1 飞书消息拉取服务
**文件**: `feishu_spider/feishu_service/pull_feishu_messages.py`

**功能**:
- 以个人飞书账号身份（User Access Token）读取指定群聊消息
- 支持 text 和 post（富文本）两种消息类型解析
- Token 自动刷新（refresh_token 30 天有效期）
- 双重 JSON 解析（处理飞书富文本嵌套格式）
- `REQUEST_TIMEOUT = 15` 秒 HTTP 超时保护（5 处请求统一使用）

**前置条件**:
- `feishu_spider/.env` 中配置 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`TARGET_CHAT_ID`
- 首次运行 `python feishu_spider/feishu_auth.py` 完成 OAuth 授权

**核心接口**:
```python
from feishu_service.pull_feishu_messages import fetch_latest_essays
essays = fetch_latest_essays()  # 返回 [{"time": "YYYY-MM-DD HH:mm:ss", "content": "纯文本"}, ...]
```

**注意**：`fetch_latest_essays()` 返回原始未过滤数据，生产环境应通过 `feishu_adapter.fetch_feishu_essays()` 调用以获得过滤+缓存。

### 7.2 飞书数据适配器
**文件**: `src/crawlers/feishu_adapter.py`

**功能**:
- 将飞书消息格式 `{"time", "content"}` 适配为老格式 `{"content", "datetime", "content_hash"}`
- 噪音过滤：`_is_valid_essay()` 自动过滤系统消息、空标签、图片占位（去标签后 < 20 字符视为噪音）
- 本地 JSON 缓存（日缓存 + 全量累积，MD5 去重）
- 30 天自动清理：过期日缓存文件删除 + 全量库超期条目裁剪（每次写入时触发）
- 情绪摘要接口：`get_feishu_sentiment(date)` → 拼接 Prompt 文本

**用法**:
```bash
python src/crawlers/feishu_adapter.py                  # 拉取今天的小作文（管线调用入口）
python feishu_spider/main.py                           # 同上（周末/非交易日手动运行入口，行为完全一致）
python src/crawlers/feishu_adapter.py 20260607         # 指定日期
python src/crawlers/feishu_adapter.py --clear-cache    # 清除当日缓存后重新拉取
```

**存储**:
- `cache/news/feishu_essays_{date}.json` — 日缓存（保留 30 天）
- `cache/news/feishu_essays_all.json` — 全量累积存储（保留 30 天，MD5 去重）

---

## 十一、数据源与缓存

### 8.1 Tushare 日线数据（前复权）
**文件**: `src/core/data_fetcher.py`

**接口**:
- `pro_bar(adj='qfq')`: 日线行情（前复权）
- `stock_basic`: 股票列表（限流1次/小时）
- `index_daily`: 指数日线

**复权策略**:
- 统一使用 Tushare `ts.pro_bar(adj='qfq')` 获取前复权 OHLC，消除分红/送股/拆股造成的 K 线缺口
- `src/engine/indicators.py` 不再做本地二次复权，直接使用 `df["close"]`

**缓存策略**:
- 日线数据缓存至 `cache/daily/{ts_code}.csv`
- 本地数据保留起始日：`config/settings.py` 中 `LOCAL_DATA_START_DATE = "20240501"`
- 增量更新：只拉取缺失日期
- 假数据拦截：连续交易日 OHLC 完全相同时丢弃（防止 Tushare 非交易日返回前一日副本）

### 8.2 新闻数据
**文件**: `src/crawlers/feishu_adapter.py` — 飞书私域小作文拉取（替代已废弃的知识星球爬虫）。

---

## 十二、存储与同步

### 9.1 SQLite 主存储
**文件**: `cache/alpha_radar.db`

**核心表**:
| 表名 | 说明 | 关键字段 |
|------|------|----------|
| signals | 突破信号 | date, ts_code, scoring_json, confidence_score, trade_plan（V3.13 起三维打分/AI看图模块已删除，旧字段保留兼容但默认不再更新） |
| market_breadth | 市场宽度 | date, count_250y, width_50 |
| index_summary | 指数摘要 | date, ts_code, close, pct_chg |
| market_macro_daily | 趋势状态 | date, breadth_gate, count_250y, count_250y_ma10, width_50, width_50_ma10, style_direction（旧字段 traffic_climate/momentum_state/action_instruction/max_position_pct 保留兼容历史数据） |
| top_100_history | TOP100历史 | date, ts_code, name, amount, pct_chg |
| ai_radar_reports | AI聚类报告 | date, theme_clusters (JSON) |
| daily_indicators | 全市场每日指标 | date, ts_code, open, high, low, close, vol, vol_ma5, ma5, ma10, ma20 |
| rs_daily | 全市场每日相对强度 | date, ts_code, rs |
| feishu_essays | 全量小作文（仅本地，不同步云端） | date, essay_id, content, published_at（V2.0 新增：消息真实发布时间）, created_at（抓取时间） |
| essay_daily_digest | 小作文每日结构化摘要 🆕 V2.0 | date, total_essays, digest_json |
| agent_memory | Daily Briefing Agent 记忆 | date, narratives, big_v_views, conclusion, raw_analysis |

**V3.0 新增表**: `daily_indicators`, `rs_daily`（全市场逐日时序数据，前端图表数据源）

> ✅ 历史数据已通过回填脚本补充完毕：SQLite 约 277 万行（2024-05-01 起），Supabase 约 272 万行（最近 250 个交易日）。前端 K 线图、宽度趋势图均从 Supabase 实时查询，无 Mock 降级。
>
> **数据保留策略**：本地 SQLite 与 CSV 缓存保留 2024-05-01 之后数据；Supabase Free Plan 限制下，`daily_indicators` / `rs_daily` 只同步最近 250 个交易日，小表（`signals` / `market_breadth` / `index_summary` / `market_macro_daily` / `top_100_history` / `ai_radar_reports`）全量同步。

**V3.0 新增字段**:

| 表 | 字段 | 变更说明 |
|----|------|----------|
| signals | rs_strength | 替换 rs_rating，存储通达信原始 RS 指标值 |
| signals | visual_score | V3.8-L 新增，JSON 存储 AI 视觉评分；V3.13 起 AI 看图模块已删除，新 schema 不再创建该字段，旧 DB 保留兼容 |

### 9.2 Supabase 云端同步
**文件**: `scripts/sync_to_supabase.py`

**功能**:
- 本地 SQLite → Supabase PostgreSQL 同步
- MD5 强去重
- 增量同步（只传新增数据）
- 🆕 2024-06 改造：
  - `daily_indicators` / `rs_daily` 大表仅同步最近 250 个交易日（控制 Supabase Free Plan 500MB 空间）
  - 增加指数退避重试，自动处理 `PGRST002` 等瞬断错误
  - 已迁移到新的 Supabase Project，前端 `frontend/index.html` 同步更新
- 🆕 V3.9+ 修复：`_LEGACY_DROP` 不再丢弃 `market_macro_daily` 的 `total_amount` / `amount_ratio` 列（需先 ALTER TABLE 加列）


**用法**:
```bash
python scripts/sync_to_supabase.py                 # 同步全部表
python scripts/sync_to_supabase.py --table signals # 只同步 signals
python scripts/sync_to_supabase.py --check         # 检查差异
```

---

## 十三、管线入口

### 10.1 scan_market.py（核心扫描）
**文件**: `scripts/scan_market.py`

**执行流程**:
1. 拉取全市场日线数据
2. 计算技术指标
3. 五道关卡筛选
4. VCP 特征提取
5. 计算市场宽度
6. 写入 signals 表 + snapshot_today.csv
7. 全市场每日指标写入 daily_indicators + rs_daily（逐日时序，前端图表数据源）

> **前端数据流 (V3.1)**：
>
> - **日期选择**：前端 `loadAvailableDates()` 从 Supabase `signals` 表查询所有管线运行过的日期，构建日期下拉列表
> - **空窗日处理**：选中无数据日期时，`getNearestDate()` 自动 fallback 到最近一个有数据的交易日，页面顶部标注"数据来源: YYYYMMDD"
> - **无数据提示**：管线从未运行过 → 直接提示"管线未运行 — 该日期无分析数据"，**不再编造 Mock 假数据**
> **K 线图**：`fetchKlineFromSupabase()` 从 `daily_indicators` 表拉取最新 250 天（约 1 年）OHLCV + MA，`rs_daily` 查询可选（查询失败不影响 K 线展示）
>
> 🆕 **V3.5 移动端适配**：底部第三格 grid 改用 `bottom: 16` 像素硬性留白替代 `height: '14%'` 百分比（手机 320px 容器下原设计仅剩 12.8px 给 X 轴标签，现固定保留 16px）；resize handler 从 Lightweight Charts 的 `applyOptions()` API 修正为 ECharts 标准的 `resize()`。
>
> > ⚠️ **重要**：scan 每次只写**当天**一行/股到 `daily_indicators` / `rs_daily`。新环境首次 scan 后这两个表只有 1 天数据，需执行回填脚本补充历史。
>
> 🆕 **V3.0+ 自动回溯**：`scan_market.py` 内置 `market_breadth` 缺口检测。若上次记录日期与本次 END_DATE 之间有交易日缺失，自动从 CSV 缓存补算缺失日期的宽度数据（零 API 调用），确保前端趋势图连续性。

**分批扫描**（全量重建场景）：
```bash
python scripts/scan_market.py 20260610 --offset=0 --scan-limit=300    # 第 1 批
python scripts/scan_market.py 20260610 --offset=300 --scan-limit=300  # 第 2 批
# ...
```
- 分批模式下自动跳过 snapshot、market_breadth、指数摘要等非必需步骤，降低内存与 API 压力
- 全部批次完成后，再跑一次无 `--scan-limit` 的全量 scan 生成 market_breadth / index_summary / snapshot

**用法**:
```bash
python scripts/scan_market.py 20260610
```

### 10.2 pipeline.py（完整流水线 V3.8-L → V3.13）
**文件**: `scripts/pipeline.py`

**执行流程**:
1. `scan_market.py` — 全市场 Tushare 扫描 + 策略筛选
2. `feishu_adapter.py` — 飞书私域小作文拉取
3. `market_radar.py` — 大盘趋势（V3.0 新接入管线）
4. `theme_radar.py` — 主线雷达 TOP100+AI聚类（V3.0 新接入管线）
4b. `sentiment_only.py` — 🆕 V3.13 轻量情绪匹配 + 小作文摘要（默认启用）
4c. `concept_only.py` — 🆕 V3.13 AI 个股概念聚类（默认启用）
5. `sync_to_supabase.py` — Supabase 数据同步
5b. `sync_to_supabase.py --table signals` — signals 表全量同步兜底
5b-essay. `essay_summarizer.py` — 🆕 V2.0 小作文分析 Agent（降噪器，受 ENABLE_DAILY_BRIEFING 开关控制）
5c. `daily_briefing_agent.py` — 🆕 V2.0 Daily Briefing Agent（受 ENABLE_DAILY_BRIEFING 开关控制）
6. `app.py` — 后台启动对话代理服务（FastAPI + SSE）

**V3.12 Pending 回填优化**:
- 默认只处理最近 **3 个交易日**的 pending，避免历史僵尸 pending 无限拖累管线
- 超期 pending 自动归档到 `cache/pending/archive/`，不删除、可恢复
- 单只股票最大重试 **5 次**，超过后归档为永久失败
- 每个 pending 文件独立开/关连接，并执行 WAL checkpoint，避免锁竞争
- 管理脚本: `scripts/pending_archive.py`

**管线完成通知（V3.12+）**:
- `scripts/pipeline.py` 执行完毕后，调用 `src/core/notify.py` 发送飞书自定义机器人消息
- 通知内容包括：成功/失败状态、总耗时、各步骤耗时与结果
- 配置方式：在 `config/.env` 中设置 `FEISHU_WEBHOOK_URL`；未配置则静默跳过，不影响管线运行
- 发送失败仅打印日志，不阻断管线、不抛出异常

**用法**:
```bash
python scripts/pipeline.py 20260610                            # 完整管线（含 6b signals 全量同步）
python scripts/pipeline.py 20260610 --skip-feishu              # 跳过飞书拉取
python scripts/pipeline.py 20260610 --skip-radar               # 跳过趋势判定
python scripts/pipeline.py 20260610 --skip-theme               # 跳过主线雷达
python scripts/pipeline.py 20260610 --skip-sync                # 跳过云同步（含 6b）
python scripts/pipeline.py 20260610 --skip-chat                # 跳过对话代理启动
python scripts/pipeline.py 20260610 --skip-backfill            # 跳过 pending 历史回填
python scripts/pipeline.py 20260610 --backfill-days 5          # 只回填最近 5 个交易日 pending
python scripts/pipeline.py 20260610 --scan-limit 100           # 调试: 只扫前100只

# pending 归档管理
python scripts/pending_archive.py --list                       # 查看归档
python scripts/pending_archive.py --retry-all                  # 全部恢复重试
python scripts/pending_archive.py --retry 20260610             # 恢复指定日期
python scripts/pending_archive.py --purge --days 30            # 删除 30 天前归档
```

### 10.3 backfill_historical_indicators.py（历史指标回填）🆕
**文件**: `scripts/backfill_historical_indicators.py`

**用途**: 从本地 CSV 缓存反算 `daily_indicators` 和 `rs_daily` 的历史数据。零 API 调用，纯本地 CSV → SQLite。

**为什么需要**: scan_market.py 每次只写当天数据，新环境首次 scan 后 daily_indicators/rs_daily 只有 1 天数据，前端 250 天（约 1 年）K线图和 RS 趋势线无法渲染。

**前置条件**: 需已有 `cache/daily/*.csv`（5296 个）和 `cache/index_daily/000001.SH.csv`（即先跑完 scan_market.py）。

**用法**:
```bash
python scripts/backfill_historical_indicators.py        # 默认最近 250 天（约 1 年）
python scripts/backfill_historical_indicators.py 200    # 最近 200 天
python scripts/backfill_historical_indicators.py 0      # 全部历史（~1072 天）
```

**性能**: 250 天 ≈ 5.5 分钟 | 1072 天全量 ≈ 60 分钟（纯本地 IO，无需联网）

---

## 十五、Daily Briefing Agent（盘后分析）🆕 V2.0

**设计文档**: `docs/Daily_Briefing_Agent_V2_改造设计_20260725.md`

**核心定位**: 每日盘后把系统确定性数据与舆情数据汇总，由大模型生成人类可读的盘后综合分析。
总原则：**大模型只干语义活（归纳、比对），所有数字由代码算（计数、公式）**。

**模块结构**:
| 文件 | 职责 |
|------|------|
| `src/ai/essay_summarizer.py` | 小作文分析 Agent（降噪器）：按真实发布时间过滤当日小作文，LLM 归类主题，代码复核提及条数，产出 `essay_daily_digest` |
| `src/ai/concept_strength.py` | 板块强度（概念指数公式：涨幅/趋势/量能/信号加权）与消息热度（来源计数）确定性计算 |
| `src/ai/concept_matcher.py` | 指数语义匹配器：LLM 批量把主题/观点标的映射到同花顺指数标准名（解决同义词），代码校验返回名必须真实存在，字符串模糊匹配兜底 |
| `src/ai/agent_tools.py` | 输入层：大盘（含成交额 MA10/指数 MA10 现算）、完整聚类+市场总结、分组选股、信号池总结、大V 摘要、小作文摘要 |
| `src/ai/agent_prompts.py` | 全部 prompt 模板 |
| `src/ai/daily_briefing_agent.py` | 主流程编排：叙事归纳 → 代码算强度 → LLM 观点提取（替代关键词匹配）→ 观点验证（板块类强制概念指数二次验证）→ 分歧检测 → 昨日验证+综合生成 |
| `src/ai/agent_memory.py` | agent_memory 表读写与 30 天清理 |

**关键机制**:
- 小作文发布时间：`feishu_essays.published_at`（飞书 create_time），历史数据由 `scripts/backfill_essay_published_at.py` 从 JSON 缓存回填
- 大V 观点方向：LLM 语义判断（看多/看空/中性），V1 的关键词匹配已删除
- 强度口径：板块强度可复算（概念指数涨幅/MA10 偏离/量比/信号家数），消息热度 = 独立来源数 ÷ 总来源数
- 开关：`.env` 中 `ENABLE_DAILY_BRIEFING=true` 启用

---

## 十四、配置文件

### 11.1 环境变量
**文件**: `config/.env`

| 变量 | 说明 |
|------|------|
| TUSHARE_TOKEN | Tushare API Token |
| DEEPSEEK_API_KEY | DeepSeek API Key |
| DEEPSEEK_BASE_URL | API 地址（默认 https://api.deepseek.com） |
| DEEPSEEK_MODEL | 对话模型名（deepseek-chat 可配置） |
| DEEPSEEK_EMBEDDING_MODEL | Embedding 模型名（V3.0 新增，默认为空，自动降级为关键词匹配） |
| SUPABASE_URL | Supabase 项目 URL |
| SUPABASE_KEY | Supabase API Key |
| FEISHU_SPIDER_DIR | 飞书爬虫模块目录路径（自动计算） |

### 11.2 核心指数配置
**文件**: `config/settings.py` 与 `src/core/data_fetcher.py`

```python
# data_fetcher.py 中的 INDEX_LIST:
INDEX_LIST = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000688.SH": "科创50",
    "931643.CSI": "科创创业50",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000985.CSI": "中证全指",
    "000852.SH": "中证1000",
    "399303.SZ": "国证2000",
}
```

---

## 十五、修改前检查清单

**修改任何文件前，必须确认**：

1. ✅ 查阅此文档，确认功能已存在及对应文件
2. ✅ 检查是否有其他模块依赖此功能
3. ✅ 检查数据库字段是否已存在（避免重复添加）
4. ✅ sys.path 中必须使用字符串路径而非 Path 对象（`str(_PROJECT_ROOT)` 而非 `_PROJECT_ROOT`）
5. ✅ 从项目根目录导入 `config.settings` 时需确保 `config/__init__.py` 存在且 sys.path 包含项目根
6. ✅ 检查是否需要禁用 thinking mode（DeepSeek API）

**常见陷阱**：
- DeepSeek API 必须加 `"thinking": {"type": "disabled"}`
- PowerShell 中命令分隔符用 `;` 而非 `&&`
- Supabase 同步前需确保表结构一致
- **Supabase URL 不能带 `/rest/v1/` 后缀**（SDK 内部自动拼接，双路径导致 PGRST125）
- **`.env` 用 `service_role` key**（后端写入），**前端 `index.html` 用 `anon public` key**（前端只读），混用会导致 401 或权限不足
- **Supabase CDN SDK 自带全局 `supabase` 变量**，前端代码中避免声明同名变量（应命名为 `sbClient` 等）
- `ModuleNotFoundError: No module named 'config'` → 检查 sys.path 是否包含项目根目录
- **新环境首次 setup**：跑完 `scan_market.py` 后需执行 `scripts/backfill_historical_indicators.py` 回填历史 K 线/RS 数据，否则前端无法展示 250 天（约 1 年）趋势图；回填后执行 `sync_signal_klines.py` 同步信号股 K 线至云端

---

## 附录：文件索引

| 文件 | 功能 | 状态 |
|------|------|------|
| `scripts/scan_market.py` | 核心管线入口 | ✅ |
| `scripts/pipeline.py` | 完整流水线（V3.13 已删除 scoring/visual 模块） | ✅ |
| `scripts/sentiment_only.py` | 轻量情绪匹配 + 小作文摘要 🆕 V3.13 | ✅ |
| `scripts/concept_only.py` | AI 个股概念聚类 🆕 V3.13 | ✅ |

| `scripts/export.py` | CSV导出工具 | ✅ |
| `scripts/sync_to_supabase.py` | 云同步 | ✅ |
| `scripts/backfill_historical_indicators.py` | 历史指标回填（CSV→daily_indicators+rs_daily）🆕 | ✅ |
| `scripts/compute_historical_breadth.py` | 历史宽度计算 | ✅ |
| `scripts/init_star_login.py` | ~~知识星球登录~~ | ❌ 已废弃 |
| `src/ai/sentiment_summarizer.py` | Agent D 私域情绪摘要员（V3.0 新增） | ✅ |
| `src/radar/market_radar.py` | 大盘趋势 (V3.0) | ✅ |
| `src/radar/theme_radar.py` | 主线雷达 (V3.0) | ✅ |
| `src/engine/strategies.py` | 筛选策略 | ✅ |
| `src/engine/indicators.py` | 技术指标+市场宽度 | ✅ |
| `src/engine/feature_extractor.py` | VCP形态特征 | ✅ |
| `src/core/data_fetcher.py` | 数据源 | ✅ |
| `src/core/db.py` | 数据库连接 | ✅ |
| ~~`src/crawlers/star_scraper.py`~~ | ~~知识星球爬虫~~ | ❌ 已废弃 |
| `src/crawlers/feishu_adapter.py` | 飞书私域数据适配器 | ✅ |
| `feishu_spider/` | 飞书消息拉取服务（独立模块） | ✅ |
| `config/settings.py` | 全局配置 | ✅ |
| `config/.env` | 环境变量 | ✅ |
| `app.py` | 对话代理 API（FastAPI + SSE）🆕 V3.7 | ✅ |
| `frontend/index.html` | 前端单文件（V3.13 隐藏三维打分列与分析 Tab、按成交额排序、新增 AI 概念列、AI 市场总结移至主线 Tab） | ✅ |
| ~~`ai_scorer.py`~~ | ~~简化版AI打分~~ | ❌ 已移除 |
| ~~`src/patterns.py`~~ | ~~青山五阶段~~ | ❌ 已移除 |
| ~~`alpha_radar_backend/`~~ | ~~旧后端目录~~ | ❌ 已重构 |
