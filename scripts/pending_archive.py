"""
Pending 归档管理工具
====================
用于查看、恢复或清理 cache/pending/archive/ 下的历史 pending 文件。

用法:
    python scripts/pending_archive.py --list
    python scripts/pending_archive.py --retry 20260610
    python scripts/pending_archive.py --retry-all
    python scripts/pending_archive.py --purge --days 30
"""

import sys
import json
import shutil
from pathlib import Path
from datetime import datetime, timedelta

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PENDING_DIR = PROJECT_ROOT / "cache" / "pending"
ARCHIVE_DIR = PENDING_DIR / "archive"


def _parse_archive_name(path: Path):
    """从归档文件名解析日期。"""
    stem = path.stem
    # 支持 20260610_age_3d_v2 或 20260610_retries_5
    date_part = stem[:8]
    return date_part


def cmd_list():
    """列出所有归档文件。"""
    if not ARCHIVE_DIR.exists():
        print("[ARCHIVE] 归档目录不存在")
        return

    files = sorted(ARCHIVE_DIR.glob("*.json"))
    if not files:
        print("[ARCHIVE] 暂无归档文件")
        return

    print(f"[ARCHIVE] 共 {len(files)} 个归档文件:\n")
    for pf in files:
        with open(pf, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
            except Exception:
                data = {}
        stocks = data.get("stocks", []) if isinstance(data, dict) else []
        reason = data.get("reason", "unknown") if isinstance(data, dict) else "unknown"
        retries = data.get("retries", "?") if isinstance(data, dict) else "?"
        date = _parse_archive_name(pf)
        print(f"  {pf.name:50s} 日期={date} 股票数={len(stocks):4d} 原因={reason} retries={retries}")


def _move_to_active(date: str, pf: Path):
    """将归档文件移回 active pending 目录。"""
    target = PENDING_DIR / f"{date}.json"
    with open(pf, "r", encoding="utf-8") as f:
        data = json.load(f)

    # 统一格式
    if isinstance(data, list):
        data = {"version": 2, "retries": 0, "stocks": data}
    elif isinstance(data, dict):
        data["retries"] = 0  # 重置重试计数
        data["reason"] = "retried_from_archive"

    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    pf.unlink()
    print(f"[ARCHIVE] 已恢复 {pf.name} → {target.name}")


def cmd_retry(date: str):
    """恢复指定日期的归档 pending。"""
    if not ARCHIVE_DIR.exists():
        print(f"[ARCHIVE] 无归档文件")
        return

    matched = [f for f in ARCHIVE_DIR.glob("*.json") if _parse_archive_name(f) == date]
    if not matched:
        print(f"[ARCHIVE] 未找到 {date} 的归档文件")
        return

    for pf in matched:
        _move_to_active(date, pf)


def cmd_retry_all():
    """恢复所有归档 pending。"""
    if not ARCHIVE_DIR.exists():
        print("[ARCHIVE] 无归档文件")
        return

    files = sorted(ARCHIVE_DIR.glob("*.json"))
    if not files:
        print("[ARCHIVE] 暂无归档文件")
        return

    print(f"[ARCHIVE] 恢复 {len(files)} 个归档文件...")
    for pf in files:
        date = _parse_archive_name(pf)
        _move_to_active(date, pf)


def cmd_purge(days: int):
    """删除 N 天之前的归档文件。"""
    if not ARCHIVE_DIR.exists():
        print("[ARCHIVE] 无归档文件")
        return

    cutoff = datetime.now() - timedelta(days=days)
    removed = 0
    for pf in list(ARCHIVE_DIR.glob("*.json")):
        mtime = datetime.fromtimestamp(pf.stat().st_mtime)
        if mtime < cutoff:
            pf.unlink()
            removed += 1
    print(f"[ARCHIVE] 已删除 {removed} 个 {days} 天前的归档文件")


def main():
    args = sys.argv[1:]

    if "--list" in args:
        cmd_list()
        return

    if "--retry-all" in args:
        cmd_retry_all()
        return

    if "--retry" in args:
        idx = args.index("--retry")
        if idx + 1 >= len(args):
            print("[ERROR] --retry 需要指定日期，如 20260610")
            sys.exit(1)
        cmd_retry(args[idx + 1])
        return

    if "--purge" in args:
        days = 30
        if "--days" in args:
            idx = args.index("--days")
            if idx + 1 < len(args):
                days = int(args[idx + 1])
        cmd_purge(days)
        return

    print(__doc__)


if __name__ == "__main__":
    main()
