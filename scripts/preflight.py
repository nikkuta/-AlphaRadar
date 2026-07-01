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
import io
import subprocess
import argparse
from pathlib import Path
from datetime import datetime, timedelta

# Windows GBK 控制台兼容：强制 stdout/stderr 使用 UTF-8，无法编码字符用替换符
if sys.platform == "win32":
    # line_buffering=True 保证重定向到文件/管道时也能实时逐行刷新，避免后台日志 0 字节
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)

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
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        if result.returncode != 0:
            return False, f"L4 [FAIL] 冒烟测试失败:\n{result.stdout}\n{result.stderr}"
        return True, "L4 [OK] 冒烟测试通过"
    except subprocess.TimeoutExpired:
        return False, "L4 [FAIL] 冒烟测试超时 (>60s)"
    except Exception as e:
        return False, f"L4 冒烟测试执行异常: {e}"


def check_l5_xueqiu_gaps(date: str, lookback_days: int = 5) -> tuple[bool, str]:
    """L5: 检查最近 N 个交易日内大V摘要是否完整（日期 + 用户覆盖度）。"""
    try:
        import tushare as ts
        from settings import TUSHARE_TOKEN, XUEQIU_USER_IDS
        from core.db import get_connection

        ts.set_token(TUSHARE_TOKEN)
        pro = ts.pro_api()

        # 获取最近 lookback_days 个交易日
        end_dt = date
        start_dt = (datetime.strptime(date, "%Y%m%d") - timedelta(days=lookback_days * 2)).strftime("%Y%m%d")
        cal = pro.trade_cal(exchange='SSE', start_date=start_dt, end_date=end_dt, fields='cal_date,is_open')
        if cal is None or cal.empty:
            return True, "L5 [WARN] 无法获取交易日历，跳过大V摘要缺口检查"

        trading_days = cal[cal['is_open'] == 1]['cal_date'].tolist()
        trading_days = sorted(trading_days)[-lookback_days:]

        expected_users = set(XUEQIU_USER_IDS)
        if not expected_users:
            return True, "L5 [WARN] 未配置 XUEQIU_USER_IDS，跳过覆盖度检查"

        conn = get_connection()
        start_iso = f"{trading_days[0][:4]}-{trading_days[0][4:6]}-{trading_days[0][6:8]}"
        rows = conn.execute(
            "SELECT date, user_id FROM xueqiu_summaries WHERE date >= ? ORDER BY date",
            (start_iso,)
        ).fetchall()
        conn.close()

        existing_dates = {r[0] for r in rows}
        trading_days_iso = [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in trading_days]
        missing_dates = [d for d in trading_days_iso if d not in existing_dates]

        messages = []
        if missing_dates:
            cmds = "\n".join([f"  python scripts/pipeline.py {d.replace('-', '')}" for d in missing_dates])
            messages.append(
                f"L5 [WARN] 最近 {len(trading_days)} 个交易日中，"
                f"以下日期缺失大V摘要: {', '.join(missing_dates)}\n"
                f"  如需补跑，可执行:\n{cmds}"
            )

        # 用户覆盖度检查
        users_by_date: dict[str, set[str]] = {}
        for d, uid in rows:
            if d in trading_days_iso:
                users_by_date.setdefault(d, set()).add(uid)

        coverage_issues = []
        for d in trading_days_iso:
            actual_users = users_by_date.get(d, set())
            missing_users = expected_users - actual_users
            if missing_users:
                coverage_issues.append(f"{d}: 缺失 {len(missing_users)} 位大V ({', '.join(sorted(missing_users))})")

        if coverage_issues:
            messages.append(
                "L5 [WARN] 以下交易日大V摘要覆盖不完整:\n  "
                + "\n  ".join(coverage_issues)
            )

        if messages:
            return True, "\n".join(messages)
        return True, f"L5 [OK] 最近 {len(trading_days)} 个交易日大V摘要无缺失且用户覆盖完整"
    except Exception as e:
        return True, f"L5 [WARN] 大V摘要缺口检查失败: {e}"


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

    # L5（需要日期）
    if args.date:
        ok, msg = check_l5_xueqiu_gaps(args.date)
        print(msg)
        # L5 仅警告，不阻断
    else:
        print("L5 [WARN] 未指定日期，跳过大V摘要缺口检查")

    print()
    if all_pass:
        print("[PREFLIGHT] [OK] 全部通过，管线可以起飞")
        sys.exit(0)
    else:
        print("[PREFLIGHT] [FAIL] 存在阻塞项，管线终止")
        sys.exit(1)


if __name__ == "__main__":
    main()
