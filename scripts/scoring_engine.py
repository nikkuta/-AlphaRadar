"""
AlphaRadar V3.0 — 三维决策打分融合引擎 CLI 入口
================================================

用法:
    python scripts/scoring_engine.py 20260610        # 单日打分
    python scripts/scoring_engine.py 20260610 --dry   # 干跑模式（不写库）
    python scripts/scoring_engine.py                  # 默认今天
"""

import sys
from pathlib import Path

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine.scoring_engine import run_scoring_engine

if __name__ == "__main__":
    args = sys.argv[1:]

    date = None
    dry_run = "--dry" in args

    for a in args:
        if len(a) == 8 and a.isdigit():
            date = a
            break

    results = run_scoring_engine(date=date, dry_run=dry_run)

    if results and len(results) <= 3:
        import json
        for r in results:
            print(json.dumps(r, ensure_ascii=False, indent=2))
