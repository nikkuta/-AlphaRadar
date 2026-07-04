"""
AlphaRadar V1 — 主线雷达历史日期修复工具
==========================================

用途：
  当 ai_radar_reports 某日期出现价格错配（theme_clusters 中股价与 top_100_history
  不一致）时，一键重新生成并同步该日期的主线雷达数据。

典型场景：
  旧版 theme_radar.py 固定读取 snapshot_today.csv，导致历史日期被写入错误日期的
  TOP100/涨跌幅/聚类结果。本工具会自动判断是否需要重新 scan，然后重新生成并同步。

用法：
    python scripts/repair_theme_radar.py 20260702
    python scripts/repair_theme_radar.py 20260702 --skip-sync   # 只修复本地，不同步云端
    python scripts/repair_theme_radar.py 20260702 --dry         # 干跑，打印将要执行的命令
"""

import sys
import subprocess
from pathlib import Path
from datetime import datetime

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [str(_PROJECT_ROOT), _SRC_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import get_connection  # noqa: E402


def _run(cmd: list[str], dry_run: bool = False) -> int:
    """执行命令，干跑模式只打印。"""
    print("  " + " ".join(cmd))
    if dry_run:
        return 0
    result = subprocess.run(cmd, cwd=str(_PROJECT_ROOT))
    return result.returncode


def repair_date(trade_date: str, skip_sync: bool = False, dry_run: bool = False):
    """修复指定交易日期的主线雷达数据。"""
    if not (len(trade_date) == 8 and trade_date.isdigit()):
        print(f"[ERROR] 日期格式错误: {trade_date}，应为 YYYYMMDD")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"AlphaRadar V1 — 修复主线雷达数据 [{trade_date}]")
    print(f"{'='*60}\n")

    snapshot_file = _PROJECT_ROOT / "cache" / f"snapshot_{trade_date}.csv"

    # 1. 判断是否需要重新 scan
    if snapshot_file.exists():
        print(f"[OK] 日期化快照已存在: {snapshot_file}")
        print("[INFO] 跳过 scan_market.py，直接重新生成 theme_radar\n")
    else:
        print(f"[WARN] 日期化快照不存在: {snapshot_file}")
        print("[INFO] 需要先执行 scan_market.py 生成快照\n")
        if _run([sys.executable, "-u", "scripts/scan_market.py", trade_date], dry_run) != 0:
            print("[FATAL] scan_market.py 执行失败，退出")
            sys.exit(1)

    # 2. 重新生成 theme_radar
    print("\n[INFO] 重新生成主线雷达...")
    if _run([sys.executable, "-u", "src/radar/theme_radar.py", trade_date], dry_run) != 0:
        print("[FATAL] theme_radar.py 执行失败，退出")
        sys.exit(1)

    # 3. 同步到 Supabase
    if not skip_sync:
        print("\n[INFO] 同步 ai_radar_reports / top_100_history 到 Supabase...")
        if _run([sys.executable, "-u", "scripts/sync_to_supabase.py", trade_date,
                 "--table", "ai_radar_reports"], dry_run) != 0:
            print("[FATAL] 同步 ai_radar_reports 失败")
            sys.exit(1)
        if _run([sys.executable, "-u", "scripts/sync_to_supabase.py", trade_date,
                 "--table", "top_100_history"], dry_run) != 0:
            print("[FATAL] 同步 top_100_history 失败")
            sys.exit(1)
    else:
        print("\n[INFO] --skip-sync 已设置，跳过云端同步")

    print(f"\n{'='*60}")
    print(f"[DONE] {trade_date} 主线雷达修复完成")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    args = sys.argv[1:]
    date_arg = None
    skip_sync = "--skip-sync" in args
    dry_run = "--dry" in args

    for a in args:
        if a.startswith("--"):
            continue
        if len(a) == 8 and a.isdigit():
            date_arg = a

    if not date_arg:
        print(__doc__)
        print("[ERROR] 请指定日期，例如: python scripts/repair_theme_radar.py 20260702")
        sys.exit(1)

    repair_date(date_arg, skip_sync=skip_sync, dry_run=dry_run)
