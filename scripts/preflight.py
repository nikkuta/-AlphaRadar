"""
AlphaRadar Harness — 管线前置校验 (Pipeline Pre-flight)
==========================================================
在 pipeline 真正执行前做 10 秒的"起飞检查"，任何一项不通过则拒绝运行。

用法:
    python scripts/preflight.py 20260624    # 检查指定日期
    python scripts/preflight.py --quick      # 仅检查环境配置
"""

import sys
import os
import subprocess
import argparse
from pathlib import Path

# ── 路径注入 ──────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_CONFIG_DIR, _SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ═══════════════════════════════════════════════════════════════════════
#  层级检查函数
# ═══════════════════════════════════════════════════════════════════════


def check_l0_env() -> tuple[bool, str]:
    """L0: 检查 .env 中必填环境变量是否存在。"""
    try:
        from settings import TUSHARE_TOKEN, SUPABASE_URL
        missing = []
        if not TUSHARE_TOKEN or TUSHARE_TOKEN.startswith("你的"):
            missing.append("TUSHARE_TOKEN")
        if not SUPABASE_URL:
            missing.append("SUPABASE_URL")
        if missing:
            return False, f"L0 环境变量缺失: {', '.join(missing)}"
        return True, "L0 [OK] 环境变量已配置"
    except Exception as e:
        return False, f"L0 配置加载失败: {e}"


def check_l1_trading_day(date: str) -> tuple[bool, str]:
    """L1: 检查目标日期是否为交易日。"""
    try:
        import tushare as ts
        from settings import TUSHARE_TOKEN
        ts.set_token(TUSHARE_TOKEN)
        pro = ts.pro_api()
        cal = pro.trade_cal(exchange='SSE', start_date=date, end_date=date, fields='cal_date,is_open')
        if cal is None or cal.empty:
            return False, f"L1 [FAIL] 无法获取 {date} 交易日历"
        if cal['is_open'].iloc[0] != 1:
            return False, f"L1 [FAIL] {date} 非交易日（周末或节假日）"
        return True, f"L1 [OK] {date} 是交易日"
    except Exception as e:
        return False, f"L1 交易日历查询失败: {e}"


def check_l2_schema() -> tuple[bool, str]:
    """L2: 检查 SQLite signals 表是否包含关键字段。"""
    try:
        from core.db import get_connection
        conn = get_connection()
        cursor = conn.execute("PRAGMA table_info(signals)")
        cols = {row[1] for row in cursor.fetchall()}
        conn.close()

        required = {"tracker_status", "tracker_days", "tracker_warning", "scoring_json"}
        missing = required - cols
        if missing:
            return False, f"L2 [FAIL] signals 表缺少字段: {', '.join(missing)} -> 请运行 init_db()"
        return True, "L2 [OK] signals 表 schema 完整"
    except Exception as e:
        return False, f"L2 schema 检查失败: {e}"


def check_l3_cache() -> tuple[bool, str]:
    """L3: 检查 cache/daily/ 目录是否存在且有文件。"""
    cache_dir = _PROJECT_ROOT / "cache" / "daily"
    if not cache_dir.exists():
        return True, "L3 [WARN] cache/daily/ 目录不存在（首次运行或已清理）"
    files = list(cache_dir.glob("*.csv"))
    if not files:
        return True, "L3 [WARN] cache/daily/ 为空（首次运行或已清理）"
    return True, f"L3 [OK] cache/daily/ 包含 {len(files)} 个文件"


def check_l4_smoke() -> tuple[bool, str]:
    """L4: 运行冒烟测试（快速模式）。"""
    smoke_script = _PROJECT_ROOT / "tests" / "smoke_test.py"
    if not smoke_script.exists():
        return False, "L4 [FAIL] 冒烟测试文件不存在: tests/smoke_test.py"
    try:
        result = subprocess.run(
            [sys.executable, str(smoke_script), "--quick"],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            return False, f"L4 [FAIL] 冒烟测试失败:\n{result.stdout}\n{result.stderr}"
        return True, "L4 [OK] 冒烟测试通过"
    except subprocess.TimeoutExpired:
        return False, "L4 [FAIL] 冒烟测试超时 (>60s)"
    except Exception as e:
        return False, f"L4 冒烟测试执行异常: {e}"


# ═══════════════════════════════════════════════════════════════════════
#  主入口
# ═══════════════════════════════════════════════════════════════════════


def main():
    parser = argparse.ArgumentParser(description="AlphaRadar 管线前置校验")
    parser.add_argument("date", nargs="?", help="目标日期 YYYYMMDD")
    parser.add_argument("--quick", action="store_true", help="仅检查环境配置 (L0)")
    args = parser.parse_args()

    print("[PREFLIGHT] AlphaRadar 管线前置校验开始...\n")
    all_pass = True

    # L0（总是检查）
    ok, msg = check_l0_env()
    print(msg)
    if not ok:
        all_pass = False

    if args.quick:
        print("\n[PREFLIGHT] --quick 模式，跳过 L1~L4")
        sys.exit(0 if all_pass else 1)

    # L1（需要日期）
    if args.date:
        ok, msg = check_l1_trading_day(args.date)
        print(msg)
        if not ok:
            all_pass = False
    else:
        print("L1 [WARN] 未指定日期，跳过交易日校验")

    # L2
    ok, msg = check_l2_schema()
    print(msg)
    if not ok:
        all_pass = False

    # L3
    ok, msg = check_l3_cache()
    print(msg)
    # L3 仅警告，不阻断

    # L4
    ok, msg = check_l4_smoke()
    print(msg)
    if not ok:
        all_pass = False

    print()
    if all_pass:
        print("[PREFLIGHT] [OK] 全部通过，管线可以起飞")
        sys.exit(0)
    else:
        print("[PREFLIGHT] [FAIL] 存在阻塞项，管线终止")
        sys.exit(1)


if __name__ == "__main__":
    main()
