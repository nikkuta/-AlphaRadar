"""
AlphaRadar — 复盘精简纪要飞书推送脚本
====================================
薄 CLI 封装：读取指定 Markdown 摘要文件（或标准输入），复用 src/core/notify.py
的 send_feishu_card() 发送飞书卡片消息。

用法:
    python scripts/push_review_feishu.py 20261211 reports/review_20261211_brief.md
    python scripts/push_review_feishu.py 20261211 reports/review_20261211_brief.md --dry
"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from core.notify import send_feishu_card  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="推送复盘精简版卡片到飞书")
    parser.add_argument("date", help="交易日 YYYYMMDD")
    parser.add_argument("file", help="精简版 Markdown 文件路径")
    parser.add_argument("--title", default=None, help="可选：自定义卡片标题")
    parser.add_argument("--template", default="blue", help="卡片颜色模板 (blue/green/orange/red)")
    parser.add_argument("--dry", action="store_true", help="演练模式：只打印不发送")
    args = parser.parse_args()

    load_dotenv(PROJECT_ROOT / "config" / ".env")
    webhook_url = os.getenv("FEISHU_WEBHOOK_URL", "").strip()

    md_path = Path(args.file)
    if not md_path.exists():
        print(f"[FAIL] Summary file not found: {md_path}", file=sys.stderr)
        return 1

    content = md_path.read_text(encoding="utf-8").strip()
    if not content:
        print("[FAIL] Summary file is empty.", file=sys.stderr)
        return 1

    title = args.title or f"AlphaRadar 深度复盘 ({args.date})"

    if args.dry:
        print(f"[DRY] Title: {title} (template={args.template})")
        print(content)
        return 0

    if not webhook_url:
        print("[WARN] FEISHU_WEBHOOK_URL not configured in config/.env; skip push.")
        return 1

    ok = send_feishu_card(webhook_url, title=title, content=content, template=args.template)
    if ok:
        print(f"[OK] Feishu review card sent for {args.date}")
        return 0
    print(f"[FAIL] Failed to send Feishu review card for {args.date}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
