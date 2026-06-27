# 雪球大V Tab 瀑布流改造方案

> 状态：已完成并推送（待部署 Vercel + 同步 Supabase）

## 一、背景与问题

原方案按"交易日汇总 + lookback_days=3"，导致：

- 相邻交易日 AI 摘要高度重复（0625 和 0626 所有大V摘要雷同）
- `sync_to_supabase.py` 周末全局拦截，假期大V动态无法同步到前端
- 大V Tab 与全局日期选择器绑定，逻辑复杂且易出错

## 二、设计思路

1. **每次抓取 = 一次独立数据沉淀**
   - 前端不关心交易日/周末，只按生成时间倒序展示
   - 大V Tab 与全局日期选择器解耦

2. **严格按日期过滤**
   - `xueqiu_summarizer.py` 改为 `p.get("date") == target_date`
   - 移除 `cutoff` 时间窗口，避免混入前一天 posts

3. **大卡片模式**
   - 前端按 `generated_at` 分组，每次扫描一张可折叠大卡片
   - 卡片内部列出所有大V摘要（按大V分块）
   - 不同批次的 Veget / metalslime 不会相邻排列，消除"重复感"

4. **取消大V表周末拦截**
   - `sync_to_supabase.py` 闸门仅对股票业务表生效

## 三、已完成改动

| 文件 | 改动 |
|---|---|
| `config/xueqiu_users.json` | `lookback_days`: 3 → 1 |
| `src/ai/xueqiu_summarizer.py` | `cutoff` 时间窗口 → 严格 `date == target_date` 过滤 |
| `scripts/sync_to_supabase.py` | 取消 `xueqiu_summaries`/`xueqiu_posts` 的周末/数据量闸门 |
| `frontend/index.html` | 大V Tab 改为大卡片折叠模式，按 `generated_at` 分组 |
| `src/core/db.py` | `xueqiu_summaries(generated_at)` 增加索引 |

### Commit 记录

| Commit | 内容 |
|---|---|
| `ee11050` | feat(xueqiu): waterfall + big-card foldable + lookback=1 + sync gate |
| `601916b` | fix(xueqiu): strict date filter — summaries only include target_date posts |
| `77f793f` | feat(frontend): xueqiu big-card — group by scan batch instead of individual users |

## 四、前端展示效果

```
┌────────────────────────────────────────────────────┐
│ ▾ 2026-06-26 分析      5位大V · 56条动态 · 08:33   │
├────────────────────────────────────────────────────┤
│  Joshua_ss                              10 条      │
│  强烈看好先导基电定增重组...                          │
│  metalslime                              31 条      │
│  科技（AI、先进封装）、白酒看空...                     │
│  抗枯竭战士                              10 条      │
│  AI已泡沫，看好国产算力...                            │
│  Veget                                   4 条      │
│  芯片半导体未到顶，持有为主...                         │
│  慢就是快sj                              1 条       │
│  选择巨头和正确行业...                                │
├────────────────────────────────────────────────────┤
│ ▸ 2026-06-25 分析      4位大V · 29条动态 · 08:33   │
└────────────────────────────────────────────────────┘
```

## 五、待用户执行

1. **同步 Supabase**（0626 摘要已重新生成）：
   ```powershell
   python scripts/sync_to_supabase.py 20260626 --table xueqiu_summaries
   ```

2. **部署 Vercel 前端**（大卡片折叠模式）：
   ```powershell
   cd D:\AlphaRadar_V1\frontend
   cmd /c "npx vercel --prod --token vcp_1AoKbG0K3o5QnafP5Uo0Kfsb9kYT3ob299IkE7QQ2hJWErz0r31pgtkP"
   ```

## 六、手动补跑命令

```bash
python src/crawlers/xueqiu_adapter.py 2026-06-25
python src/ai/xueqiu_summarizer.py 2026-06-25
python scripts/sync_to_supabase.py 20260625 --table xueqiu_summaries
```
