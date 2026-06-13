"""回填集群价格 - 从 daily CSV 缓存读取 pct_chg/close"""
import json
import sqlite3
import sys
import pandas as pd
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "cache" / "alpha_radar.db"
DAILY_DIR = PROJECT_ROOT / "cache" / "daily"


def backfill_date(conn, date_str):
    row = conn.execute(
        "SELECT theme_clusters FROM ai_radar_reports WHERE date=?",
        (date_str,)
    ).fetchone()
    if not row:
        print(f"  [SKIP] {date_str}: 无数据")
        return False

    data = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    clusters = data.get("clusters", [])
    if not clusters:
        print(f"  [SKIP] {date_str}: clusters 为空")
        return False

    # 收集所有需要补全的 code
    needed = set()
    for c in clusters:
        for s in (c.get("stocks") or []):
            if s.get("pct_chg") is None or s.get("close") is None:
                needed.add(s.get("code", ""))

    if not needed:
        print(f"  [{date_str}] 全部已有价格")
        return False

    # 从 daily CSV 逐只读取
    price_map = {}
    for code in needed:
        # 尝试不同后缀
        for suffix in [".SZ", ".SH", ".BJ"]:
            fpath = DAILY_DIR / f"{code}{suffix}.csv"
            if fpath.exists():
                break
        else:
            print(f"    [MISS] {code}: daily CSV 不存在")
            continue

        try:
            df = pd.read_csv(fpath, dtype={"ts_code": str, "trade_date": str})
            target = str(date_str)
            # trade_date 可能是 int 或 str
            row_d = df[df["trade_date"].astype(str) == target]
            if row_d.empty:
                print(f"    [MISS] {code}: daily 中无 {date_str}")
                continue
            r = row_d.iloc[-1]
            price_map[code] = {
                "pct_chg": float(r["pct_chg"]),
                "close": float(r["close"]),
            }
        except Exception as e:
            print(f"    [ERR] {code}: {e}")

    print(f"  daily 价格映射: {len(price_map)}/{len(needed)} 只")

    # 补全
    updated = 0
    missing = 0
    for c in clusters:
        for s in (c.get("stocks") or []):
            if s.get("pct_chg") is not None and s.get("close") is not None:
                continue
            pm = price_map.get(s.get("code", ""))
            if not pm:
                missing += 1
                continue
            s["pct_chg"] = pm["pct_chg"]
            s["close"] = pm["close"]
            updated += 1

    if updated == 0:
        print(f"  [{date_str}] 无更新")
        return False

    new_json = json.dumps(data, ensure_ascii=False)
    conn.execute(
        "UPDATE ai_radar_reports SET theme_clusters=? WHERE date=?",
        (new_json, date_str)
    )
    conn.commit()
    print(f"  [{date_str}] 更新 {updated} 只, 未匹配 {missing} 只")
    return True


def main():
    dates = sys.argv[1:] if len(sys.argv) > 1 else ["20260610", "20260611"]
    conn = sqlite3.connect(str(DB_PATH))
    any_updated = False
    for d in dates:
        print(f"\n回填 {d}...")
        if backfill_date(conn, d):
            any_updated = True
    conn.close()
    if any_updated:
        print("\n[DONE] 请运行 scripts/sync_to_supabase.py")
    else:
        print("\n[DONE] 无需同步")


if __name__ == "__main__":
    main()
