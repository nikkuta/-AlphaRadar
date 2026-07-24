"""
AlphaRadar Daily Briefing Agent — 记忆读写模块
================================================
负责 agent_memory 表的读取、写入和 30 天自动清理。
"""

import sys
import json
from pathlib import Path
from datetime import datetime, timedelta

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.db import (
    get_connection,
    upsert_agent_memory,
    get_agent_memory,
    get_agent_memory_range,
    delete_agent_memory_before,
)

MEMORY_RETENTION_DAYS = 30


def _json_loads_or_empty(value, default=None):
    """安全解析 JSON 字段，失败返回默认值。"""
    if default is None:
        default = []
    if not value:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


def save_memory(date: str, memory: dict) -> None:
    """保存当日记忆到 agent_memory 表。

    memory 字段预期:
        narratives: list
        big_v_views: list
        divergences: list
        overall_judgment: str
        confidence: float
        consensus_opportunities: list
        divergence_risks: list
        watch_tomorrow: list
        conclusion: str
        verified_yesterday: list
        raw_analysis: str
    """
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = {
        "date": date,
        "generated_at": now_str,
        "narratives": json.dumps(memory.get("narratives", []), ensure_ascii=False),
        "big_v_views": json.dumps(memory.get("big_v_views", []), ensure_ascii=False),
        "divergences": json.dumps(memory.get("divergences", []), ensure_ascii=False),
        "overall_judgment": memory.get("overall_judgment", ""),
        "confidence": memory.get("confidence", 0.0),
        "consensus_opportunities": json.dumps(memory.get("consensus_opportunities", []), ensure_ascii=False),
        "divergence_risks": json.dumps(memory.get("divergence_risks", []), ensure_ascii=False),
        "watch_tomorrow": json.dumps(memory.get("watch_tomorrow", []), ensure_ascii=False),
        "conclusion": memory.get("conclusion", ""),
        "verified_yesterday": json.dumps(memory.get("verified_yesterday", []), ensure_ascii=False),
        "raw_analysis": memory.get("raw_analysis", ""),
    }

    conn = get_connection()
    try:
        upsert_agent_memory(conn, row)
        conn.commit()
    finally:
        conn.close()


def load_memory(date: str) -> dict | None:
    """读取指定日期的记忆，反序列化 JSON 字段。"""
    conn = get_connection()
    try:
        row = get_agent_memory(conn, date)
    finally:
        conn.close()

    if row is None:
        return None

    return {
        "date": row["date"],
        "generated_at": row["generated_at"],
        "narratives": _json_loads_or_empty(row["narratives"]),
        "big_v_views": _json_loads_or_empty(row["big_v_views"]),
        "divergences": _json_loads_or_empty(row["divergences"]),
        "overall_judgment": row["overall_judgment"],
        "confidence": row["confidence"],
        "consensus_opportunities": _json_loads_or_empty(row["consensus_opportunities"]),
        "divergence_risks": _json_loads_or_empty(row["divergence_risks"]),
        "watch_tomorrow": _json_loads_or_empty(row["watch_tomorrow"]),
        "conclusion": row["conclusion"],
        "verified_yesterday": _json_loads_or_empty(row["verified_yesterday"]),
        "raw_analysis": row["raw_analysis"],
    }


def load_yesterday_memory(current_date: str) -> dict | None:
    """读取前一交易日的记忆。

    简化处理：按自然日往前找最近一条记录，不精确计算交易日。
    """
    conn = get_connection()
    try:
        # 找最近 7 天内的记录（避免跨周末/节假日找不到）
        start = (datetime.strptime(current_date, "%Y%m%d") - timedelta(days=7)).strftime("%Y%m%d")
        rows = get_agent_memory_range(conn, start, current_date)
    finally:
        conn.close()

    for row in rows:
        if row["date"] < current_date:
            return {
                "date": row["date"],
                "generated_at": row["generated_at"],
                "narratives": _json_loads_or_empty(row["narratives"]),
                "big_v_views": _json_loads_or_empty(row["big_v_views"]),
                "divergences": _json_loads_or_empty(row["divergences"]),
                "overall_judgment": row["overall_judgment"],
                "confidence": row["confidence"],
                "consensus_opportunities": _json_loads_or_empty(row["consensus_opportunities"]),
                "divergence_risks": _json_loads_or_empty(row["divergence_risks"]),
                "watch_tomorrow": _json_loads_or_empty(row["watch_tomorrow"]),
                "conclusion": row["conclusion"],
                "verified_yesterday": _json_loads_or_empty(row["verified_yesterday"]),
                "raw_analysis": row["raw_analysis"],
            }
    return None


def cleanup_old_memory(current_date: str) -> int:
    """删除超过 MEMORY_RETENTION_DAYS 天的记忆。

    返回删除的行数。
    """
    cutoff = (datetime.strptime(current_date, "%Y%m%d") - timedelta(days=MEMORY_RETENTION_DAYS)).strftime("%Y%m%d")
    conn = get_connection()
    try:
        deleted = delete_agent_memory_before(conn, cutoff)
        conn.commit()
    finally:
        conn.close()
    return deleted


if __name__ == "__main__":
    # 快速验证
    test_date = "20260720"
    save_memory(test_date, {
        "narratives": [{"theme": "测试叙事"}],
        "overall_judgment": "谨慎",
        "conclusion": "测试结论",
        "raw_analysis": "测试文本",
    })
    loaded = load_memory(test_date)
    print(f"saved and loaded: {loaded is not None}")
    if loaded:
        print(f"  date={loaded['date']}, conclusion={loaded['conclusion']}")
