"""
AlphaRadar V1 — 主线雷达历史日期修复工具
==========================================

用途：
  当 ai_radar_reports 某日期出现价格错配（theme_clusters 中股价与 top_100_history
  不一致）时，一键重新生成该日期的主线雷达数据。

用法：
    python scripts/repair_theme_radar.py 20260702
    python scripts/repair_theme_radar.py 20260702 --dry
"""

import sys
import subprocess
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [str(_PROJECT_ROOT), _SRC_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection  # noqa: E402


def _run(cmd: list[str], dry_run: bool = False) -> int:
    print("  " + " ".join(cmd))
    if dry_run:
        return 0
    result = subprocess.run(cmd, cwd=str(_PROJECT_ROOT))
    return result.returncode


def repair_date(trade_date: str, dry_run: bool = False):
    if not (len(trade_date) == 8 and trade_date.isdigit()):
        print(f"[ERROR] 日期格式错误: {trade_date}，应为 YYYYMMDD")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"AlphaRadar V1 — 修复主线雷达数据 [{trade_date}]")
    print(f"{'='*60}\n")

    snapshot_file = _PROJECT_ROOT / "cache" / f"snapshot_{trade_date}.csv"

    if snapshot_file.exists():
        print(f"[OK] 日期化快照已存在: {snapshot_file}")
        print("[INFO] 跳过 scan_market.py，直接重新生成 theme_radar\n")
    else:
        print(f"[WARN] 日期化快照不存在: {snapshot_file}")
        print("[INFO] 需要先执行 scan_market.py 生成快照\n")
        if _run([sys.executable, "-u", "scripts/scan_market.py", trade_date], dry_run) != 0:
            print("[FATAL] scan_market.py 执行失败，退出")
            sys.exit(1)

    print("\n[INFO] 重新生成主线雷达...")
    if _run([sys.executable, "-u", "src/radar/theme_radar.py", trade_date], dry_run) != 0:
        print("[FATAL] theme_radar.py 执行失败，退出")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"[DONE] {trade_date} 主线雷达修复完成（V3.16 无云同步）")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    args = sys.argv[1:]
    date_arg = None
    dry_run = "--dry" in args

    for a in args:
        if a.startswith("--"):
            continue
        if len(a) == 8 and a.isdigit():
            date_arg = a

    if not date_arg:
        print("[ERROR] 用法: python scripts/repair_theme_radar.py YYYYMMDD [--dry]")
        sys.exit(1)

    repair_date(date_arg, dry_run=dry_run)
