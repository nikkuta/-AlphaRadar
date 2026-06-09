"""
AlphaRadar V1 — 全自动管线 (Pipeline)
============================================
纯盘后 Tushare 模式, 每日 17:00 定时执行。

流程:
  Step 1/4: scan_market.py         (全市场 Tushare 扫描 + 策略筛选)
  Step 2/4: star_scraper.py        (知识星球情绪抓取)
  Step 3/4: master_agent.py        (AI 多源融合打分)
  Step 4/4: sync_to_supabase.py    (Supabase 数据同步)

用法:
    python pipeline.py                          # 盘后全面板
    python pipeline.py --skip-star              # 跳过知识星球
    python pipeline.py --skip-sync              # 跳过 Supabase 同步
    python pipeline.py --skip-master            # 跳过 Master Agent
    python pipeline.py --scan-limit 100         # 调试: 只扫前100只
"""

import sys
import time
import subprocess
from datetime import datetime
from pathlib import Path

# ── 项目根目录 ─────────────────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ═══════════════════════════════════════════════════════════════════════════════
#  管线步骤执行器
# ═══════════════════════════════════════════════════════════════════════════════

def _run_step(step_name: str, cmd: list, timeout: int = 3600) -> dict:
    """执行单个管线步骤。

    参数:
        step_name: 步骤名称（日志用）
        cmd: 命令列表，如 ["python", "scan_market.py"]
        timeout: 超时秒数

    返回:
        {"success": bool, "duration": float, "message": str}
    """
    print(f"\n{'='*60}")
    print(f"[PIPELINE] {step_name}")
    print(f"[CMD] {' '.join(cmd)}")
    print(f"{'='*60}")

    start_time = time.time()

    try:
        result = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            timeout=timeout,
            capture_output=False,  # 让输出直接打印到终端
        )

        duration = time.time() - start_time
        success = result.returncode == 0

        if success:
            print(f"\n[OK] {step_name} 完成 ({duration:.1f}s)")
            return {"success": True, "duration": duration, "message": "OK"}
        else:
            print(f"\n[FAIL] {step_name} 退出码: {result.returncode} ({duration:.1f}s)")
            return {"success": False, "duration": duration, "message": f"Exit code: {result.returncode}"}

    except subprocess.TimeoutExpired:
        duration = time.time() - start_time
        print(f"\n[TIMEOUT] {step_name} 超时 ({timeout}s)")
        return {"success": False, "duration": duration, "message": f"Timeout ({timeout}s)"}

    except Exception as e:
        duration = time.time() - start_time
        print(f"\n[ERROR] {step_name} 异常: {e}")
        return {"success": False, "duration": duration, "message": str(e)}


# ═══════════════════════════════════════════════════════════════════════════════
#  主管线
# ═══════════════════════════════════════════════════════════════════════════════

def run_pipeline(
    date: str = None,
    skip_star: bool = False,
    skip_master: bool = False,
    skip_sync: bool = False,
    scan_limit: int = 0,
    since_hours: int = None,
):
    """执行完整的盘后全自动管线: scan → star → master → sync。"""
    if date is None:
        date = datetime.now().strftime("%Y%m%d")

    # 无显式日期且未指定 since_hours → 默认 24h 时间窗
    if since_hours is None:
        since_hours = 24

    total_start = time.time()
    results = {}

    print(f"\n{'#'*60}")
    print(f"#  AlphaRadar V1 — 盘后全自动管线")
    print(f"#  日期: {date}")
    print(f"#  选项: skip_star={skip_star} skip_master={skip_master} skip_sync={skip_sync}")
    if scan_limit > 0:
        print(f"#  调试: scan_limit={scan_limit}")
    print(f"{'#'*60}")

    # ── Step 1: 全市场扫描 ────────────────────────────────
    scan_cmd = [sys.executable, "scripts/scan_market.py", date]
    results["scan"] = _run_step("Step 1/4: 全市场扫描 (Tushare)", scan_cmd)

    if not results["scan"]["success"]:
        print("[PIPELINE] 扫描失败，后续步骤仍尝试执行...")

    # ── Step 2: 知识星球爬虫 ────────────────────────────────────────────────
    if skip_star:
        print(f"\n[SKIP] Step 2/4: 知识星球爬虫 (--skip-star)")
        results["star"] = {"success": True, "duration": 0, "message": "Skipped"}
    else:
        star_script = str(PROJECT_ROOT / "src" / "crawlers" / "star_scraper.py")
        if since_hours:
            star_cmd = [sys.executable, star_script, "--since", str(since_hours)]
        else:
            star_cmd = [sys.executable, star_script, date]
        results["star"] = _run_step("Step 2/4: 知识星球爬虫", star_cmd, timeout=300)

    # ── Step 3: Master Agent 打分 ───────────────────────────────────────────
    if skip_master:
        print(f"\n[SKIP] Step 3/4: Master Agent 打分 (--skip-master)")
        results["master"] = {"success": True, "duration": 0, "message": "Skipped"}
    else:
        master_cmd = [sys.executable, "src/ai/master_agent.py", date]
        # 如果没有配置知识星球，自动跳过情绪数据
        if skip_star:
            master_cmd.append("--no-star")
        results["master"] = _run_step("Step 3/4: Master Agent 多源融合打分", master_cmd, timeout=1800)

    # ── Step 4: Supabase 同步 ──────────────────────────────────────────────
    if skip_sync:
        print(f"\n[SKIP] Step 4/4: Supabase 同步 (--skip-sync)")
        results["sync"] = {"success": True, "duration": 0, "message": "Skipped"}
    else:
        sync_cmd = [sys.executable, "scripts/sync_to_supabase.py", date]
        results["sync"] = _run_step("Step 4/4: Supabase 数据同步", sync_cmd, timeout=600)

    # ── 汇总报告 ──────────────────────────────────────────────────────────
    total_duration = time.time() - total_start

    print(f"\n{'#'*60}")
    print(f"#  AlphaRadar V1 — 管线执行报告")
    print(f"{'#'*60}")
    print(f"  日期: {date}")
    print(f"  总耗时: {total_duration:.1f}s ({total_duration/60:.1f}分钟)")
    print(f"")

    all_ok = True
    for step_name, result in results.items():
        status = "OK" if result["success"] else "FAIL"
        if not result["success"]:
            all_ok = False
        duration_str = f"{result['duration']:.1f}s" if result['duration'] > 0 else "-"
        print(f"  [{status:>4}] {step_name:<12} {duration_str:>8}  {result['message']}")

    print(f"")
    if all_ok:
        print(f"  [DONE] 全部步骤成功完成")
    else:
        failed = [k for k, v in results.items() if not v["success"]]
        print(f"  [WARN] 以下步骤失败: {', '.join(failed)}")
        print(f"  失败步骤不影响其他步骤的数据，可单独重试。")

    print(f"{'#'*60}\n")

    return all_ok


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    date = None
    skip_star = "--skip-star" in args
    skip_master = "--skip-master" in args
    skip_sync = "--skip-sync" in args
    scan_limit = 0
    since_hours = None

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--scan-limit" and i + 1 < len(args):
            i += 1
            scan_limit = int(args[i])
        elif arg in ("--since", "--since-hours") and i + 1 < len(args):
            i += 1
            try:
                since_hours = int(args[i])
            except ValueError:
                print(f"[ERROR] --since 需要整数参数，收到: {args[i]}")
                sys.exit(1)
        elif arg in ("--help", "-h"):
            print(__doc__)
            sys.exit(0)
        elif len(arg) == 8 and arg.isdigit():
            date = arg
        i += 1

    success = run_pipeline(
        date=date,
        skip_star=skip_star,
        skip_master=skip_master,
        skip_sync=skip_sync,
        scan_limit=scan_limit,
        since_hours=since_hours,
    )

    sys.exit(0 if success else 1)
