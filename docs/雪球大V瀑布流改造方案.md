# 雪球大V Tab 日期瀑布流改造方案

> 状态：已完成并推送（待部署 Vercel）
> 版本：V2.5（日期瀑布流 + 横向用户标签）

## 一、背景与问题

V2.4 大V Tab 采用"每次扫描一批大卡片"的展示方式：

- 同一批次内所有大V堆在一张可折叠卡片里
- 相邻批次（如 0626 08:33、0626 09:05）产生两张外观雷同的大卡片
- 用户需要在不同卡片间反复展开/折叠，才能看到某天所有大V的摘要
- 大V跨天重复内容的根因虽已修复（`date == target_date`），但展示层仍未按"交易日"清晰组织

## 二、设计思路

1. **交易日中心化**
   - 前端按 `date`（交易日）聚合，不按 `generated_at` 分卡片
   - 一个交易日只有一张卡片，消除重复感

2. **卡片内横向切换用户**
   - 每张日期卡片顶部展示当天有数据的大V标签
   - 点击标签或左右滑动内容区切换用户
   - 无数据的大V不显示标签

3. **头部时间稳定**
   - 卡片头部显示该日期下最晚的 `generated_at`
   - 切换用户时头部时间不跳动

4. **保留严格日期过滤**
   - `xueqiu_summarizer.py` 继续用 `date == target_date` + `datetime_exact.startswith(target_date)` 双重校验
   - 从数据源上保证不同交易日内容不重复

## 三、已完成改动

| 文件 | 改动 |
|---|---|
| `frontend/index.html` | 大V Tab 重构为日期瀑布流 + 卡片内横向用户标签；支持左右滑动切换 |
| `src/ai/xueqiu_summarizer.py` | 增加 `datetime_exact` 二次校验；打印「范围 X 条 → 过滤后 Y 条」日志 |
| `src/crawlers/xueqiu_adapter.py` | 增加按用户打印 target_date 命中条数、漏抓 WARN 日志 |
| `scripts/preflight.py` | 新增 L5 检查：近 5 个交易日缺失 `xueqiu_summaries` 时打印补跑命令 |
| `scripts/sync_to_supabase.py` | 已同步 0626 修正后的摘要（删除 `慢就是快sj` 错误 0626 摘要并重新生成） |

### Commit 记录

| Commit | 内容 |
|---|---|
| `ee11050` | feat(xueqiu): waterfall + big-card foldable + lookback=1 + sync gate |
| `601916b` | fix(xueqiu): strict date filter — summaries only include target_date posts |
| `77f793f` | feat(frontend): xueqiu big-card — group by scan batch instead of individual users |
| `<latest>` | refactor(frontend): 大V Tab 改为日期瀑布流 + 横向用户标签；增强后端日志与校验 |

## 四、前端展示效果

```
┌────────────────────────────────────────────────────┐
│  [大盘]  [主线]  [选股]  [大V]                     │
├────────────────────────────────────────────────────┤
│  ┌────────────────────────────────────────────┐    │
│  │ 📅 2026-06-26                              │    │
│  │ 摘要生成于 2026-06-27 08:33                │    │
│  │ [metalslime] [Joshua_ss] [冲向流动性] ...  │    │
│  │ ────────────────────────────────────────   │    │
│  │                                            │    │
│  │  metalslime                                │    │
│  │  看好半导体设备国产替代...                 │    │
│  │  • 北方华创订单超预期                      │    │
│  │  • 光伏硅料价格继续下行                    │    │
│  │                                            │    │
│  │  📊 3 条动态                               │    │
│  │                                            │    │
│  └────────────────────────────────────────────┘    │
│  ┌────────────────────────────────────────────┐    │
│  │ 📅 2026-06-25                              │    │
│  │ 摘要生成于 2026-06-26 08:31                │    │
│  │ [Joshua_ss] [Veget] [慢就是快sj]           │    │
│  │  ...                                       │    │
│  └────────────────────────────────────────────┘    │
└────────────────────────────────────────────────────┘
```

## 五、待用户执行

1. **同步 Supabase**（0626 摘要已重新生成）：
   ```powershell
   python scripts/sync_to_supabase.py 20260626 --table xueqiu_summaries
   ```

2. **部署 Vercel 前端**（日期瀑布流 + 横向标签模式）：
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

## 七、设计局限（方案 A）

- 若某天未跑管线，次日补跑时爬虫 `fetch_limit` 可能无法覆盖到前一天全部动态，导致该交易日摘要缺失
- 周末/节假日发帖不会自动合并到下一交易日；如需展示必须单独跑对应日期管线
- 目前仍需人工每日触发管线，未实现自动调度
- 上述风险通过 L5 前置检查、抓取/摘要日志、按日期聚合展示等方式降低，但不根除
