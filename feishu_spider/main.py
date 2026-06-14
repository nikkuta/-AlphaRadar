"""
飞书小作文拉取 · 独立入口（周末/非交易日手动运行用）
=====================================================
与 pipeline 走同一套存储+过滤链路，数据写入 cache/news/ 日缓存 + 全量库。

运行方式：
    cd feishu_spider
    python main.py
"""

import sys
from pathlib import Path

# 注入项目根路径，以访问 src/crawlers/feishu_adapter
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.crawlers.feishu_adapter import fetch_feishu_essays


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def run_feishu_fetch():
    """拉取飞书小作文（含过滤+缓存），与 pipeline 同一条存储链路。"""

    DIVIDER = "=" * 64

    print(f"\n{DIVIDER}")
    print("  [飞书小作文] 独立拉取（过滤 + 缓存）")
    print(f"{DIVIDER}")

    essays = fetch_feishu_essays()

    if essays:
        print(f"\n{'—' * 64}")
        print(f"  有效小作文共 {len(essays)} 条，预览（前 5 条）：")
        print(f"{'—' * 64}")
        for i, essay in enumerate(essays[:5], 1):
            content_preview = essay["content"]
            if len(content_preview) > 100:
                content_preview = content_preview[:100] + "..."
            print(f"\n  #{i}  [{essay['datetime']}]")
            print(f"       {content_preview}")
        print(f"\n{'—' * 64}")
    else:
        print("\n[提示] 未获取到消息，当前群聊可能为空或仅有非文本消息。")

    print(f"\n{DIVIDER}")
    print("  [飞书小作文] 完成")
    print(f"{DIVIDER}\n")


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    run_feishu_fetch()
