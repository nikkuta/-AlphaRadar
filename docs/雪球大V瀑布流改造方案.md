# 雪球大V Tab 瀑布流改造方案

## 一、背景与问题

当前雪球大V摘要采用"按交易日汇总"模式：

- `xueqiu_summarizer.py` 生成摘要时会读取 `target_date` 及之前 `lookback_days` 天的动态
- 当前 `config/xueqiu_users.json` 中 `lookback_days=3`
- 这导致相邻交易日（如 0625 与 0626）的 AI 摘要高度重复
- 同时 `sync_to_supabase.py` 对周末日期有全局拦截，导致周末/假期的大V动态无法同步到前端

用户希望改成更简单的"瀑布流"模式：
- 不区分交易日/周末
- 每次抓取/摘要都是独立的一次沉淀
- 前端大V Tab 始终显示最近若干次不重复的 AI 摘要
- 往下滑动加载更早的内容

## 二、设计思路

### 核心原则

1. **一次抓取 = 一次独立数据沉淀**
   - 每次跑 `xueqiu_adapter.py` + `xueqiu_summarizer.py` 都会生成一个 `date` + `posts_hash` 的记录
   - 前端不关心这是交易日还是周末，只按生成时间倒序展示

2. **摘要只基于当天 posts**
   - 把 `lookback_days` 从 3 改为 1
   - 保证单次摘要不会混入前几天的动态，避免相邻两天摘要意思雷同
   - 如果某天没跑，那天的摘要就缺失；需要手动补跑，而不是滚到第二天

3. **前端按时间瀑布流展示**
   - 查询 `xueqiu_summaries` 按 `generated_at` 倒序
   - 限制最近 10 条（或更多）
   - 按 `posts_hash` 去重，完全相同 posts 集合生成的摘要只显示一次
   - 每张卡片显示原始日期、大V名字、post_count、摘要、要点

4. **取消对大V表的周末同步拦截**
   - `sync_to_supabase.py` 的周末/数据量闸门只应用于股票业务表
   - `xueqiu_summaries`、`xueqiu_posts` 作为独立信息源，不受交易日限制

## 三、具体改动 Plan

| 步骤 | 文件 | 改动内容 | 优先级 |
|---|---|---|---|
| 1 | `scripts/sync_to_supabase.py` | 取消 `xueqiu_summaries`、`xueqiu_posts` 的周末/数据量拦截；仅对股票业务表保留 | 高 |
| 2 | `config/xueqiu_users.json` | `lookback_days` 从 3 改为 1 | 高 |
| 3 | `frontend/index.html` | 大V Tab 改为瀑布流：按 `generated_at` 倒序取最近 10 条，按 `posts_hash` 去重，卡片显示原始日期 | 高 |
| 4 | `src/core/db.py` | 给 `xueqiu_summaries(generated_at)` 加索引（可选） | 中 |
| 5 | 本地验证 | 重新生成 0625/0626 摘要并同步到 Supabase，验证瀑布流效果 | 高 |
| 6 | Git | 提交推送所有改动 | 高 |

## 四、边界情况

1. **去重不是"意思去重"**
   - 只能按 `posts_hash` 去重
   - 如果两天 posts 有重叠但不同，生成的摘要意思可能仍相似
   - 文本级意思去重成本高、效果不稳定，暂不做

2. **漏跑日期需要手动补**
   - 改成 `lookback_days=1` 后，0625 没跑的话 0626 摘要不包含 0625 内容
   - 补跑方式：
     ```bash
     python src/crawlers/xueqiu_adapter.py 2026-06-25
     python src/ai/xueqiu_summarizer.py 2026-06-25
     python scripts/sync_to_supabase.py 20260625
     ```

3. **周末/假期动态**
   - 周末可以正常跑爬虫和摘要
   - sync 不再拦截周末，前端正常显示

## 五、已确认事项

- **瀑布流最近显示条数**：默认 10 个卡片
- **卡片显示日期**：显示 `generated_at`（抓取/分析时间），而不是原始 post 日期
- **按日期筛选**：不保留，大V Tab 与全局日期选择器解耦
