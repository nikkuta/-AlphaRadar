"""
盘后主流水线 · 全链路打通入口
================================
1. 模拟接收今日 20 只形态突破个股
2. 同步触发飞书私域小作文拉取
3. 数据对齐后打印汇总，准备送入 MasterAgent 情绪共振评分

运行方式：
    cd backend
    python main.py
"""

import sys
from pathlib import Path

# 确保 backend 目录在 sys.path 中，支持直接 python main.py 执行
_backend_dir = str(Path(__file__).resolve().parent)
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from feishu_service.pull_feishu_messages import fetch_latest_essays


# ---------------------------------------------------------------------------
# 模拟：盘后形态识别模块输出
# ---------------------------------------------------------------------------
def _simulate_breakout_stocks() -> list[str]:
    """模拟返回今日 20 只形态突破个股代码。"""
    # 实际场景中，此处接入行情识别模块的输出
    return [
        "002475", "300750", "603259", "600745", "002371",
        "300124", "603986", "600584", "002049", "300661",
        "603160", "300496", "002230", "600588", "300033",
        "002415", "300782", "603501", "600406", "300408",
    ]


# ---------------------------------------------------------------------------
# 盘后主流水线
# ---------------------------------------------------------------------------
def run_post_market_pipeline():
    """执行盘后主流水线：形态识别 + 飞书情绪拉取 + 数据对齐"""

    DIVIDER = "=" * 64

    print(f"\n{DIVIDER}")
    print("  [盘后主流水线] 启动 · 数据对齐与情绪采集")
    print(f"{DIVIDER}\n")

    # Step 1：接收形态突破个股
    breakout_stocks = _simulate_breakout_stocks()
    print(f"[形态识别] 今日捕获到形态突破个股共 {len(breakout_stocks)} 只")
    print(f"           代码示例：{', '.join(breakout_stocks[:5])} ...")

    # Step 2：同步触发飞书私域小作文拉取
    print("\n[飞书服务] 正在拉取私域纯文本情绪小作文...")
    essays = fetch_latest_essays()

    # Step 3：数据对齐 & 打印结果
    print(f"\n[数据对齐成功] 今日捕获到飞书私域小作文共 {len(essays)} 条，"
          f"准备送入 Master Agent 进行情绪共振评分。")

    # 预览前 5 条小作文
    if essays:
        print(f"\n{'—' * 64}")
        print("  飞书小作文预览（前 5 条）：")
        print(f"{'—' * 64}")
        for i, essay in enumerate(essays[:5], 1):
            content_preview = essay["content"]
            if len(content_preview) > 100:
                content_preview = content_preview[:100] + "..."
            print(f"\n  #{i}  [{essay['time']}]")
            print(f"       {content_preview}")
        print(f"\n{'—' * 64}")
    else:
        print("\n[提示] 未获取到消息，当前群聊可能为空或仅有非文本消息。")
        print("  请往你的私有群发送几条测试文本消息，再运行一次即可验证全链路。")

    # Step 4（占位）：送入三维融合打分引擎
    # 实际生产环境中，由 pipeline.py → scoring_engine.py 统一调度，
    # 本文件仅用于 feishu_spider 独立模块的功能测试和验证

    print(f"\n{DIVIDER}")
    print("  [盘后主流水线] 执行完毕")
    print(f"{DIVIDER}\n")


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    run_post_market_pipeline()
