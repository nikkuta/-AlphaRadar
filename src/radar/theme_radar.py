"""
AlphaRadar V1 — 主线雷达模块 (盘后火控雷达)
=================================================
从 cache/snapshot_today.csv 读取全市场快照 (由 scan_market.py 生成) → TOP 100,
三维标签 (霸榜值 + K线情绪 + 趋势海拔),
AI语义聚类 → 绝对主线,
写入 SQLite top_100_history + ai_radar_reports

霸榜值查询策略 (三级降级):
  1. SQLite 本地 top_100_history（V3.16 起唯一来源）
  2. 降级 SQLite (本地缓存)
  3. 冷启动: 霸榜值=0, 打印警告

用法:
    python theme_radar.py              # 正常运行
    python theme_radar.py --dry        # 干跑模式: 只打印不写库
"""

import sys
import json
import time
from pathlib import Path
from datetime import datetime, timedelta

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from core.db import get_connection, upsert_top_100_history, upsert_ai_radar_reports
from core.data_fetcher import DAILY_CACHE_DIR
from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL


# 快照文件路径
SNAPSHOT_FILE = Path(__file__).resolve().parent.parent.parent / "cache" / "snapshot_today.csv"


def get_snapshot_file_for_date(trade_date: str, cache_dir: Path = None) -> Path:
    """根据交易日获取对应的快照文件路径。

    优先返回 cache/snapshot_YYYYMMDD.csv；不存在时回退到 snapshot_today.csv。
    回退场景下，调用方必须在读取后校验 data_date 列与 trade_date 一致，
    防止 snapshot_today.csv 被其他日期数据覆盖导致主线雷达日期错配。
    """
    cache_dir = cache_dir or Path(__file__).resolve().parent.parent.parent / "cache"
    dated = cache_dir / f"snapshot_{trade_date}.csv"
    if dated.exists():
        return dated
    return cache_dir / "snapshot_today.csv"

# 默认交易日期
if len(sys.argv) > 1 and len(sys.argv[1]) == 8 and sys.argv[1].isdigit():
    TRADE_DATE = sys.argv[1]
else:
    TRADE_DATE = datetime.now().strftime("%Y%m%d")

DRY_RUN = "--dry" in sys.argv

# DeepSeek API 配置
API_TIMEOUT = 90  # 聚类 prompt 较长
MAX_RETRIES = 2


# ═══════════════════════════════════════════════════════════════════════════════
#  4a: TOP 100 提取
# ═══════════════════════════════════════════════════════════════════════════════

def get_top100_by_amount(snapshot_file: Path = None, trade_date: str = "") -> pd.DataFrame:
    """从全市场实时快照中取成交额 TOP 100。

    优先按 trade_date 读取 cache/snapshot_YYYYMMDD.csv；不存在则回退 snapshot_today.csv。
    回退到 snapshot_today.csv 时，强制校验 data_date 列与 trade_date 一致，防止日期错配。

    标脏降权策略（防止 Tushare 数据延迟导致前端显示过期数据）:
      - data_date == trade_date: 正常参与
      - data_date == 前1日: [WARN] 标脏, 成交额 × 0.7 降权（惩罚性）, 不参与 TOP10
      - data_date ≤ 前2日: [BLOCK] 直接踢出
    """
    fpath = snapshot_file
    if fpath is None:
        fpath = get_snapshot_file_for_date(trade_date) if trade_date else SNAPSHOT_FILE

    if not fpath.exists():
        print(f"[THEME] 错误: 快照文件不存在: {fpath}")
        print("  请先运行 scan_market.py 生成快照")
        return pd.DataFrame()

    df = pd.read_csv(fpath, dtype={"ts_code": str})
    if df.empty:
        print("[THEME] 错误: 快照文件为空")
        return pd.DataFrame()

    # ── 日期强校验（回退到 snapshot_today.csv 时必须通过）─────────────────
    if trade_date and "data_date" in df.columns:
        actual_date = str(df["data_date"].iloc[0]) if len(df) > 0 else ""
        if fpath.name == "snapshot_today.csv" and actual_date and actual_date != trade_date:
            print(f"[THEME] [FATAL] 快照日期不匹配: snapshot_today.csv 的 data_date={actual_date}, "
                  f"但目标交易日={trade_date}")
            print("  请先运行: python scripts/scan_market.py {trade_date}")
            return pd.DataFrame()

    # ── 标脏降权 ──────────────────────────────────────────────────
    if trade_date and "data_date" in df.columns and "is_stale" in df.columns:
        stale_count = df["is_stale"].sum()
        if stale_count > 0:
            from datetime import datetime
            df["_drop"] = False
            df["_penalty"] = False
            try:
                target_dt = datetime.strptime(trade_date, "%Y%m%d")
                for idx in df[df["is_stale"]].index:
                    try:
                        data_dt = datetime.strptime(str(df.at[idx, "data_date"]), "%Y%m%d")
                        diff = (target_dt - data_dt).days
                        if diff >= 2:
                            df.at[idx, "_drop"] = True
                        elif diff == 1:
                            df.at[idx, "_penalty"] = True
                    except Exception:
                        pass
            except Exception:
                pass

            drop_n = int(df["_drop"].sum())
            if drop_n > 0:
                print(f"[THEME] [DROP] {drop_n} 只数据过期>=2天, 直接剔除")
            df = df[~df["_drop"]]
            penalty_n = int(df["_penalty"].sum())
            if penalty_n > 0:
                df.loc[df["_penalty"], "amount"] *= 0.7
                names = df[df["_penalty"]]["name"].tolist()
                print(f"[THEME] [WARN] {penalty_n} 只数据延迟1天, 成交额x0.7: {', '.join(names[:5])}")
            df = df.drop(columns=["_drop", "_penalty"], errors="ignore")

    # 按成交额降序, 取 TOP 100
    df = df.sort_values("amount", ascending=False).head(100).reset_index(drop=True)
    df["rank"] = range(1, len(df) + 1)
    print(f"[THEME] TOP 100 提取完成, 成交额门槛: {df['amount'].iloc[-1]:.0f} 千元")
    return df


# ═══════════════════════════════════════════════════════════════════════════════
#  4b: 三维标签计算
# ═══════════════════════════════════════════════════════════════════════════════

def _query_dominance_sqlite(conn, codes: list, trade_date: str, days: int = 5) -> dict:
    """从 SQLite 查询近 N 个交易日 TOP100 霸榜值（不含当日，确保重跑幂等）。"""
    recent_dates = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT date FROM top_100_history WHERE date < ? ORDER BY date DESC LIMIT ?",
            (trade_date, days),
        ).fetchall()
    ]
    if not recent_dates:
        return {}

    date_ph = ",".join("?" * len(recent_dates))
    code_ph = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT ts_code, COUNT(*) as cnt FROM top_100_history "
        f"WHERE date IN ({date_ph}) AND ts_code IN ({code_ph}) "
        f"GROUP BY ts_code",
        recent_dates + codes,
    ).fetchall()

    return {r[0]: r[1] for r in rows}


def _compute_kline_mood(row: dict) -> str:
    """K线情绪底色判定。

    实体比例 = |close-open| / (high-low)
    - 实体>0.6 且涨>3% → [坚实大阳]
    - 跌>3% → [实体大阴]
    - 实体<0.3 且 high>>close → [长上影诱多]
    - 其他 → [中性]
    """
    open_p = float(row.get("open", 0))
    close = float(row.get("close", 0))
    high = float(row.get("high", 0))
    low = float(row.get("low", 0))
    pct_chg = float(row.get("pct_chg", 0))

    amplitude = high - low
    if amplitude <= 0:
        return "一字板"

    body_ratio = abs(close - open_p) / amplitude

    if body_ratio > 0.6 and pct_chg > 3:
        return "坚实大阳"
    elif pct_chg < -3:
        return "实体大阴"
    elif body_ratio < 0.3 and (high - max(close, open_p)) > amplitude * 0.5:
        return "长上影诱多"
    elif body_ratio < 0.3:
        return "十字星"
    elif pct_chg > 5:
        return "大阳突破"
    elif pct_chg < -5:
        return "大阴破位"
    else:
        return "中性"


def _compute_altitude(ts_code: str, trade_date: str = "") -> tuple:
    """趋势海拔计算。

    (250日最高 - close) / 250日最高
    <15% 且站上MA60 → [右侧新高附近]
    在MA60下且>30% → [左侧超跌脉冲]
    其他 → [中间地带]

    返回: (label, altitude_pct)
    """
    cache_file = DAILY_CACHE_DIR / f"{ts_code}.csv"
    if not cache_file.exists():
        return "无数据", 0

    try:
        df = pd.read_csv(cache_file, dtype={"trade_date": str})
        cutoff = trade_date or TRADE_DATE
        if cutoff:
            df = df[df["trade_date"] <= cutoff]
        df = df.sort_values("trade_date").reset_index(drop=True)

        if len(df) < 60:
            return "数据不足", 0

        close = df["close"]
        high = df["high"]

        # 250日最高
        high_250 = high.iloc[-min(250, len(high)):].max()
        cur_close = close.iloc[-1]

        # 回撤幅度
        altitude = round((high_250 - cur_close) / high_250 * 100, 1) if high_250 > 0 else 0

        # MA60
        ma60 = close.rolling(60).mean().iloc[-1]
        above_ma60 = cur_close > ma60 if pd.notna(ma60) else False

        if altitude < 15 and above_ma60:
            return "右侧新高附近", altitude
        elif not above_ma60 and altitude > 30:
            return "左侧超跌脉冲", altitude
        elif above_ma60:
            return "多头区间", altitude
        else:
            return "弱势区间", altitude

    except Exception:
        return "计算异常", 0


def _load_daily_indicators_price_map(
    conn, trade_date: str, codes: list
) -> dict[str, dict]:
    """从 daily_indicators 读取最新两交易日 close，计算 pct_chg 与 close。

    用于 AI 聚类中可能混入的非 TOP100 股票做第三级价格回退。
    返回: {ts_code: {"pct_chg": float, "close": float}, ...}
    """
    if not codes:
        return {}

    placeholders = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT date, ts_code, close FROM daily_indicators "
        f"WHERE ts_code IN ({placeholders}) AND date <= ? "
        f"ORDER BY ts_code, date DESC",
        codes + [trade_date],
    ).fetchall()

    grouped: dict[str, list[tuple[str, float]]] = {}
    for date, ts_code, close in rows:
        grouped.setdefault(ts_code, []).append((date, close))

    result = {}
    for ts_code, items in grouped.items():
        if not items or items[0][1] is None:
            continue
        # 严格校验最新一行必须是 trade_date，防止缺行时拿前一日价格冒充当日
        if str(items[0][0]) != str(trade_date):
            continue
        today_close = float(items[0][1])
        today_pct = 0.0
        if len(items) >= 2 and items[1][1] not in (None, 0):
            prev_close = float(items[1][1])
            today_pct = (today_close - prev_close) / prev_close * 100
        result[ts_code] = {
            "pct_chg": round(today_pct, 2),
            "close": round(today_close, 2),
        }
    return result


def _enrich_clusters(
    conn,
    trade_date: str,
    cluster_list: list,
    labeled: list,
    snapshot_file: Path = None,
) -> list:
    """为 AI 聚类结果补全 pct_chg / close，并剔除无法验证的股票。

    回退优先级:
      1. labeled TOP100 数据
      2. snapshot_YYYYMMDD.csv（非 stale 行；不存在则回退 snapshot_today.csv 并校验日期）
      3. daily_indicators 表（最新两交易日计算涨幅）

    最终仍无价格的 stock 将被从集群中移除并打印警告。
    """
    if not cluster_list:
        return cluster_list

    # 1) TOP100 价格表
    price_map = {
        s["ts_code"]: {"pct_chg": s["pct_chg"], "close": s["close"]}
        for s in labeled
    }
    top100_codes = set(price_map.keys())

    # 2) 快照回退表（AI 聚类可能包含不在 TOP100 的关联票）
    fpath = snapshot_file
    if fpath is None:
        fpath = get_snapshot_file_for_date(trade_date) if trade_date else SNAPSHOT_FILE
    snap_map = {}
    if fpath.exists():
        _snap = pd.read_csv(fpath, dtype={"ts_code": str})
        # 若回退到 snapshot_today.csv，强制校验日期，避免跨天数据错配
        if trade_date and fpath.name == "snapshot_today.csv" and "data_date" in _snap.columns:
            actual_date = str(_snap["data_date"].iloc[0]) if len(_snap) > 0 else ""
            if actual_date and actual_date != trade_date:
                print(f"[THEME] [FATAL] 集群富化快照日期不匹配: "
                      f"snapshot_today.csv 的 data_date={actual_date}, 目标交易日={trade_date}")
                print("  跳过快照回退，仅使用 labeled / daily_indicators 数据")
                _snap = pd.DataFrame()
        if "is_stale" in _snap.columns:
            _stale_n = int(_snap["is_stale"].sum())
            if _stale_n > 0:
                _snap = _snap[~_snap["is_stale"]]
                print(f"[THEME] 集群富化: 已过滤 {_stale_n} 只 stale 快照行")
        snap_map = {
            r["ts_code"]: {"pct_chg": r["pct_chg"], "close": r["close"]}
            for _, r in _snap.iterrows()
        }

    # 3) daily_indicators 回退表：为格式异常导致 labeled/snapshot 未命中的 TOP100 股票兜底
    needs_daily_lookup = []
    for c in cluster_list:
        for s in (c.get("stocks") or []):
            code = s.get("code", "")
            if not code:
                continue
            candidates = [code, code + ".SZ", code + ".SH", code + ".BJ"]
            is_top100 = any(c in top100_codes for c in candidates)
            if not is_top100:
                continue
            if any((key in price_map or key in snap_map) for key in candidates):
                continue
            needs_daily_lookup.extend(candidates)
    needs_daily_lookup = list({c for c in needs_daily_lookup if "." in c})
    daily_map = _load_daily_indicators_price_map(conn, trade_date, needs_daily_lookup)

    def _lookup_price(code: str) -> dict | None:
        """按优先级查找价格。"""
        for src in (price_map, snap_map, daily_map):
            for key in (code, code + ".SZ", code + ".SH", code + ".BJ"):
                if key in src:
                    return src[key]
        return None

    cleaned_clusters = []
    for c in cluster_list:
        kept_stocks = []
        seen_codes = set()
        for s in (c.get("stocks") or []):
            code = str(s.get("code", "")).strip()
            if not code:
                continue
            code6 = code.split(".")[0]
            if code6 in seen_codes:
                continue
            seen_codes.add(code6)

            # SACRED: 主线雷达集群只允许 TOP100 股票。
            # AI 可能基于产业联想引入非 TOP100 关联票，必须在此过滤，防止前端展示无数据来源的股票。
            candidates = [code, code + ".SZ", code + ".SH", code + ".BJ"]
            is_top100 = any(c in top100_codes for c in candidates)
            if not is_top100:
                name = s.get("name", "?")
                print(
                    f"[THEME] [DROP] 集群 '{c.get('cluster_name', '?')}' 中 "
                    f"{name}({code}) 不在 TOP100，已剔除"
                )
                continue

            pm = _lookup_price(code)
            if pm:
                s["pct_chg"] = pm["pct_chg"]
                s["close"] = pm["close"]
                kept_stocks.append(s)
            else:
                name = s.get("name", "?")
                print(
                    f"[THEME] [DROP] 集群 '{c.get('cluster_name', '?')}' 中 "
                    f"{name}({code}) 无法匹配价格数据，已剔除"
                )
        if kept_stocks:
            c["stocks"] = kept_stocks
            cleaned_clusters.append(c)
        else:
            print(
                f"[THEME] [DROP] 集群 '{c.get('cluster_name', '?')}' 所有股票均无法验证，已清空"
            )

    return cleaned_clusters


def compute_3d_labels(top100: pd.DataFrame, conn, trade_date: str = "") -> list:
    """为 TOP 100 每只股票计算三维标签。

    1. 历史霸榜值: 近 5 天上榜次数
    2. K线情绪底色
    3. 趋势海拔
    """
    target_date = trade_date or TRADE_DATE
    codes = top100["ts_code"].tolist()

    # ── 霸榜值查询 (SQLite → 冷启动) ──
    print("[THEME] 查询霸榜值...")
    dominance = _query_dominance_sqlite(conn, codes, target_date)
    source = "SQLite"

    if not dominance:
        print(f"[WARN] 霸榜值冷启动: 所有标的均为 [新晋/插班生], 5天后数据将自动累积")
        source = "冷启动"
    else:
        print(f"[THEME] 霸榜值来源: {source}, 有数据: {len(dominance)} 只")

    # ── 逐只计算 ──
    labeled = []
    for _, row in top100.iterrows():
        ts_code = row["ts_code"]
        name = row.get("name", "")

        # 维度1: 霸榜值
        dom_count = dominance.get(ts_code, 0)
        if dom_count >= 3:
            dom_label = "常驻中军"
        elif dom_count >= 1:
            dom_label = "插班生"
        else:
            dom_label = "新晋"

        # 维度2: K线情绪
        mood = _compute_kline_mood(row.to_dict())

        # 维度3: 趋势海拔（显式透传 target_date，避免依赖全局变量）
        alt_label, alt_pct = _compute_altitude(ts_code, trade_date=target_date)

        labeled.append({
            "rank": int(row.get("rank", 0)),
            "ts_code": ts_code,
            "name": name,
            "amount": round(float(row.get("amount", 0)), 0),
            "pct_chg": round(float(row.get("pct_chg", 0)), 2),
            "close": round(float(row.get("close", 0)), 2),
            "dominance_count": dom_count,
            "dominance_label": dom_label,
            "kline_mood": mood,
            "altitude_label": alt_label,
            "altitude_pct": alt_pct,
        })

    return labeled


# ═══════════════════════════════════════════════════════════════════════════════
#  4c: AI 语义聚类
# ═══════════════════════════════════════════════════════════════════════════════

# 固定概念板块白名单（用于 TOP100 跨日概念热力图，每只股票只打一次主概念并持久化，杜绝跨日漂移）
FIXED_CONCEPT_WHITELIST = [
    "半导体设备与材料",
    "国产AI算力芯片",
    "晶圆制造与封测",
    "存储芯片",
    "北美AI算力/光模块",
    "PCB与铜缆高速连接",
    "华为算力/鸿蒙信创",
    "AI应用/大模型/网安",
    "消费电子与端侧AI",
    "机器人/人形机器人",
    "新能源汽车与锂电",
    "光伏风电与储能",
    "创新药与医药医疗",
    "白酒与食品饮料",
    "家用电器与家居",
    "银行/保险/高股息",
    "电力/煤炭/石油石化",
    "黄金与有色金属",
    "券商与金融科技",
    "军工与商业航天",
    "化工与新材料",
    "地产/基建/交通运输",
    "其他/独立逻辑",
]


def sync_top100_fixed_concepts(
    conn,
    stocks: list[tuple[str, str]] | None = None,
    retag_other: bool = False,
) -> int:
    """为尚未入库的 TOP100 股票分配唯一固定概念并持久化至独立表 top100_fixed_concepts。

    默认已存在记录的股票绝不覆盖，保证同一股票跨日概念分类 100% 稳定；
    当人工扩充 FIXED_CONCEPT_WHITELIST 后，可传 retag_other=True 仅重标
    当前落入“其他/独立逻辑”的股票。
    """
    if not conn or not DEEPSEEK_API_KEY:
        return 0

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS top100_fixed_concepts (
            ts_code         TEXT PRIMARY KEY,
            name            TEXT,
            concept         TEXT NOT NULL,
            raw_concept     TEXT,
            updated_at      TEXT
        )
        """
    )

    if retag_other:
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT ts_code FROM top100_fixed_concepts WHERE concept != '其他/独立逻辑'"
            ).fetchall()
        }
        other_rows = conn.execute(
            "SELECT ts_code, name FROM top100_fixed_concepts WHERE concept = '其他/独立逻辑'"
        ).fetchall()
        candidate_stocks = list(stocks or []) + [(r[0], r[1] or r[0]) for r in other_rows]
    else:
        if not stocks:
            return 0
        existing = {
            r[0]
            for r in conn.execute("SELECT ts_code FROM top100_fixed_concepts").fetchall()
        }
        candidate_stocks = list(stocks)

    missing = []
    seen = set()
    for code, name in candidate_stocks:
        if code and code not in existing and code not in seen:
            seen.add(code)
            missing.append((code, name or code))

    if not missing:
        return 0

    import urllib.request

    whitelist_str = "、".join(FIXED_CONCEPT_WHITELIST)
    valid_set = set(FIXED_CONCEPT_WHITELIST)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    written = 0
    write_sql = (
        """
        INSERT OR REPLACE INTO top100_fixed_concepts
        (ts_code, name, concept, raw_concept, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """
        if retag_other
        else """
        INSERT OR IGNORE INTO top100_fixed_concepts
        (ts_code, name, concept, raw_concept, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """
    )

    # 分批调用（每批最多 60 只，防止超长截断）
    batch_size = 60
    for i in range(0, len(missing), batch_size):
        batch = missing[i : i + batch_size]
        stock_lines = "\n".join(f"{code} {name}" for code, name in batch)
        prompt = f"""请将以下 A 股股票按市场主流游资/机构认知，分别归入且仅归入下面白名单中的 1 个最核心概念板块：

白名单（必须严格一字不差地从以下列表中选择）：
{whitelist_str}

待分类股票：
{stock_lines}

严格返回 JSON 对象（键为 ts_code，值为白名单中的概念名，不要输出任何解释）：
{{"688012.SH": "半导体设备与材料"}}"""

        url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        }
        payload = json.dumps(
            {
                "model": DEEPSEEK_MODEL,
                "messages": [
                    {"role": "system", "content": "你是 A 股概念板块分类器，只返回标准 JSON 对象。"},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 2500,
                "thinking": {"type": "disabled"},
            }
        ).encode("utf-8")

        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
            mapping = json.loads(content)
            name_map = dict(batch)
            rows_to_insert = []
            for code, raw_tag in mapping.items():
                if code not in name_map:
                    continue
                tag = raw_tag if raw_tag in valid_set else "其他/独立逻辑"
                rows_to_insert.append(
                    (code, name_map[code], tag, raw_tag, now_str)
                )
            if rows_to_insert:
                conn.executemany(write_sql, rows_to_insert)
                conn.commit()
                written += len(rows_to_insert)
        except Exception as e:
            print(f"[THEME] [WARN] 固定概念增量打标失败 (batch {i//batch_size + 1}): {e}")

    if written:
        action_label = "重标/新增" if retag_other else "新增"
        print(f"  top100_fixed_concepts: {action_label} {written} 只股票固定主概念")
    return written


def _build_5d_continuity_context(conn, labeled_top100: list, trade_date: str) -> str:
    """构建近 5 日 TOP100 跨日股票池迁徙上下文（不附 L3 行业词，避免干扰 AI 用市场概念板块语言做跨日聚类）。"""
    if not conn or not labeled_top100 or not trade_date:
        return ""
    try:
        prev_date_rows = conn.execute(
            "SELECT DISTINCT date FROM top_100_history WHERE date < ? ORDER BY date DESC LIMIT 4",
            (trade_date,),
        ).fetchall()
        prev_dates = [r[0] for r in reversed(prev_date_rows)]
        if not prev_dates:
            return ""

        ph = ",".join("?" for _ in prev_dates)
        hist_rows = conn.execute(
            f"SELECT date, ts_code, name, amount, pct_chg FROM top_100_history WHERE date IN ({ph}) ORDER BY date ASC, amount DESC",
            prev_dates,
        ).fetchall()

        by_date: dict[str, list[tuple]] = {d: [] for d in prev_dates}
        for r in hist_rows:
            by_date[r[0]].append((r[1], r[2], r[3] or 0.0, r[4] or 0.0))

        all_dates = prev_dates + [trade_date]
        by_date[trade_date] = [
            (s["ts_code"], s["name"], float(s.get("amount") or 0.0), float(s.get("pct_chg") or 0.0))
            for s in labeled_top100
        ]

        # 计算日间重合度与常驻核心股
        overlaps = []
        prev_set = None
        freq_map: dict[str, dict] = {}
        for d in all_dates:
            items = by_date[d]
            cur_set = {x[0] for x in items}
            if prev_set is not None:
                overlaps.append(f"{d[4:6]}/{d[6:8]}重合{len(cur_set & prev_set)}只")
            prev_set = cur_set
            for code, name, amt, pct in items:
                if code not in freq_map:
                    freq_map[code] = {"name": name, "days": 0, "pct": pct, "amt": amt}
                freq_map[code]["days"] += 1
                freq_map[code]["pct"] = pct
                freq_map[code]["amt"] = amt

        # 读取前 3 日 AI 已识别的概念主线，辅助跨日题材延续/退潮对照
        radar_dates = prev_dates[-3:]
        r_ph = ",".join("?" for _ in radar_dates)
        radar_rows = conn.execute(
            f"SELECT date, theme_clusters FROM ai_radar_reports WHERE date IN ({r_ph}) ORDER BY date ASC",
            radar_dates,
        ).fetchall()
        prior_themes = []
        for rd, raw in radar_rows:
            try:
                obj = json.loads(raw or "{}")
                c_str = "、".join(
                    f"{c.get('cluster_name', '')}[{c.get('cluster_type', '')}]"
                    for c in obj.get("clusters", [])[:5]
                )
                if c_str:
                    prior_themes.append(f"  - {rd[4:6]}/{rd[6:8]}: {c_str}")
            except Exception:
                pass

        min_days = min(4, len(all_dates))
        core = sorted(
            [v for v in freq_map.values() if v["days"] >= min_days],
            key=lambda x: (x["days"], x["amt"]),
            reverse=True,
        )[:15]
        core_str = "、".join(f"{x['name']}({x['days']}天,{x['pct']:+.1f}%)" for x in core)

        last_set = {x[0] for x in by_date[trade_date]}
        yest_items = by_date[prev_dates[-1]]
        yest_set = {x[0] for x in yest_items}
        entered = [x for x in by_date[trade_date] if x[0] not in yest_set][:10]
        exited = [x for x in yest_items if x[0] not in last_set][:10]
        ent_str = "、".join(f"{x[1]}({x[3]:+.1f}%)" for x in entered)
        ext_str = "、".join(f"{x[1]}" for x in exited)

        lines = [
            f"## 附：近 {len(all_dates)} 日 TOP100 跨日资金迁徙（请完全按市场概念板块聚类归纳，严禁照搬申万/东财行业名）",
            f"- 日间重合度: {', '.join(overlaps)}",
            *([f"- 前 {len(prior_themes)} 日概念主线演变:"] + prior_themes if prior_themes else []),
            f"- 近{len(all_dates)}日常驻核心股(>={min_days}天): {core_str or '无'}",
            f"- 今日新进 TOP100: {ent_str or '无'}",
            f"- 今日掉出 TOP100: {ext_str or '无'}",
        ]
        return "\n".join(lines)
    except Exception as e:
        print(f"[THEME] [WARN] 构建近5日跨日上下文失败: {e}")
        return ""


def _build_clustering_prompt(labeled_top100: list, continuity_context: str = "") -> str:
    """构建 AI 聚类 Prompt (V3.0 设计文档对齐版 + V3.19 跨日资金迁徙上下文)。"""

    # 压缩数据为紧凑文本 (含成交额, 方便 AI 判断 15 亿门槛; Tushare amount 单位为千元，1e5 千元 = 1 亿)
    lines = []
    for s in labeled_top100:
        amount_yi = s['amount'] / 1e5  # 千元转为亿
        lines.append(
            f"#{s['rank']} {s['name']}({s['ts_code']}) "
            f"涨幅{s['pct_chg']:+.1f}% 成交额{amount_yi:.1f}亿 "
            f"[{s['dominance_label']}][{s['kline_mood']}][{s['altitude_label']}]"
        )

    data_text = "\n".join(lines)
    extra_ctx = f"\n\n{continuity_context}\n" if continuity_context else ""

    prompt = f"""你是 A 股顶级量化私募的盘后分析大脑。请基于游资视角的当前产业逻辑（无视死板申万分类），对以下带标签的 TOP 100 数据进行语义聚类。你必须严格遵守以下四大维度的规则：

{data_text}{extra_ctx}

## 规则一: 聚类定性规则 (判定它是谁)

0. **【数据来源限制 —— 最高优先级】**：你输出的 `clusters[].stocks` 必须严格来自我提供的 TOP 100 列表。`code` 和 `name` 必须与列表完全一致，**严禁引入列表外的股票**。如果某个产业逻辑在 TOP 100 中没有足够标的，请将其归类为【轮动/诱多噪音】或直接在 clusters 中省略，不要编造关联股票。

1. **【今日绝对主线】**：单一细分逻辑下必须扎堆出现 >= 3 只股票，且其中必须包含带有 [常驻中军] 和 [坚实大阳] 标签的标的。缺一不可！

2. **【新主线发车】**：单一细分逻辑下必须扎堆出现 >= 3 只股票，且全部带有 [新晋] 或 [插班生] 标签和 [右侧新高附近] 标签。同时要求这些股票的成交额 >= 15 亿。

3. **【轮动/诱多噪音】**：逻辑松散，或大面积带有 [左侧超跌脉冲]、[长上影诱多] 标签的板块。

4. **【防守阵地】**：由高股息、大盘权重组成，缺乏攻击性（无 [坚实大阳]），在市场缩量时被动顶榜。

穷尽与排序: 市场可能同时存在 1-2 条绝对主线和多条支线。请穷尽提取具有辨识度的产业逻辑，并按资金强度（成交额与红盘密度）降序排列。禁止使用"电子/通信"等废话，必须精确到具体产业（如"北美 AI 算力"）。

## 规则二: 最高指令 —— 允许"无主线" (杜绝强迫症)

市场行情低迷时，极有可能没有任何一个板块满足【今日绝对主线】或【新主线发车】的严苛条件。此时，你拥有一票否决权！绝不许强行将【轮动噪音】或【防守阵地】拔高为主线。你必须在 market_summary 中明确给出结论："今日资金如一盘散沙，无绝对主线确认。"

## 规则三: 概念命名规范 (给它贴上游资标签)

你生成的聚类名称，必须高度凝练，直接指向核心炒作逻辑，严禁使用"电子元件"、"汽车零部件"等陈旧词汇。

- 命名公式: [核心驱动力/地缘属性] + [细分产业/产品]
- 正确示范: "北美 AI 光模块"、"低空经济飞行器"、"华为智选车产业链"、"固态电池新技术"
- 错误示范: "通信设备"（太宽泛）、"新能源车"（不够细分）

## 规则四: 强制 JSON 结构化输出 (为了前端渲染)

请收起所有废话和散文式的分析。你必须输出一个标准的 JSON 数组，以便下游系统直接解析渲染。JSON 结构如下：

{{
  "market_summary": "一句话概括今天 TOP 100 的资金扎堆偏好。",
  "cross_day_summary": "2~3句大白话：基于近5日TOP100常驻核心股、前3日主线延续与今日新进/掉出标的，直接按市场概念板块（如国产替代、华为算力、北美AI光模块、高股息红利、消费家电等）归类总结：当前资金是在持续强化哪条概念主线、从哪个概念退潮、还是无序大风车轮动。严禁出现“数字芯片设计”“通信网络设备”“IT服务”等死板行业分类词。",
  "clusters": [
    {{
      "cluster_name": "北美 AI 光模块",
      "cluster_type": "今日绝对主线",
      "core_logic": "英伟达加单预期，核心中军放量大阳线共振。",
      "stocks": [
        {{"code": "300308", "name": "中际旭创", "tags": ["[坚实大阳]", "[常驻中军]"]}},
        {{"code": "300502", "name": "新易盛", "tags": ["[坚实大阳]", "[常驻中军]"]}}
      ]
    }},
    {{
      "cluster_name": "老基建/高股息",
      "cluster_type": "防守阵地",
      "core_logic": "避险资金抱团，缺乏攻击性，多为长上影。",
      "stocks": [
        {{"code": "600900", "name": "长江电力", "tags": ["[左侧超跌脉冲]"]}}
      ]
    }}
  ]
}}"""
    return prompt


def call_ai_clustering(labeled_top100: list, continuity_context: str = "") -> dict:
    """调用 DeepSeek API 进行 AI 语义聚类。"""
    if not DEEPSEEK_API_KEY:
        print("[THEME] DEEPSEEK_API_KEY 未配置, 跳过 AI 聚类")
        return {}

    prompt = _build_clustering_prompt(labeled_top100, continuity_context=continuity_context)

    if DRY_RUN:
        print("\n[THEME] === AI 聚类 Prompt ===")
        print(prompt[:3000])
        print("=== END ===\n")
        return {"dry_run": True, "prompt_length": len(prompt)}

    import urllib.request
    import urllib.error

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是 AlphaRadar 主线雷达, 只返回JSON格式。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 3000,
        "thinking": {"type": "disabled"},
    }).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))

            content = body["choices"][0]["message"]["content"].strip()
            # 提取 JSON
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
            result = json.loads(content)
            return result

        except Exception as e:
            if attempt < MAX_RETRIES:
                print(f"[THEME] AI 聚类失败 ({attempt}/{MAX_RETRIES}): {e}, 重试...")
                time.sleep(3)
            else:
                print(f"[THEME] AI 聚类最终失败: {e}")
                return {"error": str(e)}

    return {"error": "未知错误"}


# ═══════════════════════════════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════════════════════════════

def run_theme_radar(trade_date: str = None, dry_run: bool = False):
    """主线雷达主流程。"""
    global TRADE_DATE, DRY_RUN
    if trade_date:
        TRADE_DATE = trade_date
    DRY_RUN = bool(dry_run)

    print(f"\n{'='*60}")
    print(f"AlphaRadar V1 — 主线雷达  [{TRADE_DATE}]")
    if DRY_RUN:
        print("[DRY RUN] 干跑模式, 不写库")
    print(f"{'='*60}")

    conn = get_connection()
    try:
        # 1. TOP 100 提取
        print("\n[THEME] Step 1: TOP 100 提取...")
        top100 = get_top100_by_amount(trade_date=TRADE_DATE)
        if top100.empty:
            print("[THEME] 无数据, 退出")
            return None

        # 2. 三维标签
        print("\n[THEME] Step 2: 三维标签计算...")
        labeled = compute_3d_labels(top100, conn, trade_date=TRADE_DATE)
        print(f"  {len(labeled)} 只股票标签完成")

        # 打印 TOP 20 摘要
        print(f"\n  {'排名':>4} {'名称':<8} {'涨幅':>6} {'成交额':>8} {'霸榜':>6} {'K线':>8} {'海拔':>10}")
        print(f"  {'-'*60}")
        for s in labeled[:20]:
            print(
                f"  {s['rank']:>4} {s['name']:<8} "
                f"{s['pct_chg']:>+5.1f}% "
                f"{s['amount']/10000:>6.0f}千万 "
                f"{s['dominance_label']:>6} "
                f"{s['kline_mood']:>8} "
                f"{s['altitude_label']:>10}"
            )

        # 3. AI 聚类（注入近 5 日 TOP100 跨日资金迁徙上下文）
        print(f"\n[THEME] Step 3: AI 语义聚类...")
        continuity_ctx = _build_5d_continuity_context(conn, labeled, TRADE_DATE)
        clusters = call_ai_clustering(labeled, continuity_context=continuity_ctx)

        if clusters and "error" not in clusters:
            print(f"  [OK] AI 聚类完成")
            cluster_list = clusters.get("clusters", [])
            summary = clusters.get("market_summary", "")

            # ── 校验 cluster_type 字段，防止 AI 输出不规范值导致前端展示异常 ──
            VALID_CLUSTER_TYPES = frozenset(["今日绝对主线", "新主线发车", "防守阵地", "轮动/诱多噪音"])
            for c in cluster_list:
                ct = c.get("cluster_type", "")
                if ct not in VALID_CLUSTER_TYPES:
                    print(f"[WARNING] AI 返回不规范 cluster_type='{ct}'（集群：{c.get('cluster_name','?')}），降级为'轮动/诱多噪音'")
                    c["cluster_type"] = "轮动/诱多噪音"

            # ── 用 labeled / 快照 / daily_indicators 三级回退补全价格，并剔除无数据股票 ──
            cluster_list = _enrich_clusters(
                conn, TRADE_DATE, cluster_list, labeled,
                get_snapshot_file_for_date(TRADE_DATE)
            )
            # 后置门槛复核：剔除非 TOP100 幻觉股后，主线类集群若不足 3 只则降级为轮动噪音
            for c in cluster_list:
                if c.get("cluster_type") in ("今日绝对主线", "新主线发车") and len(c.get("stocks") or []) < 3:
                    print(
                        f"[THEME] [WARN] 集群 '{c.get('cluster_name', '?')}' 清洗后仅剩 "
                        f"{len(c.get('stocks') or [])} 只 (<3)，降级为'轮动/诱多噪音'"
                    )
                    c["cluster_type"] = "轮动/诱多噪音"
            # 写回清洗后的集群，避免非 TOP100 幻觉集群被持久化到 SQLite
            clusters["clusters"] = cluster_list

            # 按 cluster_type 分类展示
            mains = [c for c in cluster_list if c.get("cluster_type") == "今日绝对主线"]
            emerging = [c for c in cluster_list if c.get("cluster_type") == "新主线发车"]
            defense = [c for c in cluster_list if c.get("cluster_type") == "防守阵地"]
            noise = [c for c in cluster_list if c.get("cluster_type") in ("轮动/诱多噪音", "轮动噪音")]

            if mains:
                print(f"\n  [*] 绝对主线 ({len(mains)} 条):")
                for m in mains:
                    stocks_info = m.get("stocks", [])
                    stocks_str = ", ".join(
                        [f"{s['name']}({s.get('code','')})" if isinstance(s, dict) else str(s)
                         for s in stocks_info[:5]]
                    )
                    print(f"    {m.get('cluster_name', '?')}: {stocks_str}")
                    print(f"      → {m.get('core_logic', '')}")

            if emerging:
                print(f"\n  [*] 新主线发车 ({len(emerging)} 条):")
                for e in emerging:
                    stocks_info = e.get("stocks", [])
                    stocks_str = ", ".join(
                        [f"{s['name']}" if isinstance(s, dict) else str(s)
                         for s in stocks_info[:3]]
                    )
                    print(f"    {e.get('cluster_name', '?')}: {stocks_str}")

            if defense:
                print(f"\n  [*] 防守阵地 ({len(defense)} 条):")
                for d in defense:
                    stocks_info = d.get("stocks", [])
                    stocks_str = ", ".join(
                        [f"{s['name']}" if isinstance(s, dict) else str(s)
                         for s in stocks_info[:3]]
                    )
                    print(f"    {d.get('cluster_name', '?')}: {stocks_str}")

            if noise:
                print(f"\n  [*] 轮动噪音 ({len(noise)} 条)")

            if summary:
                print(f"\n  [*] 市场总结: {summary}")

        # 4. 写入 SQLite
        if not DRY_RUN:
            print(f"\n[THEME] Step 4: 写入 SQLite...")

            # 4a: TOP 100 历史 (霸榜值累积) — 同事务先清当日旧行再写，保证重跑完全幂等
            conn.execute("DELETE FROM top_100_history WHERE date = ?", (TRADE_DATE,))
            history_rows = []
            for s in labeled:
                history_rows.append({
                    "date": TRADE_DATE,
                    "ts_code": s["ts_code"],
                    "name": s["name"],
                    "amount": s["amount"],
                    "pct_chg": s["pct_chg"],
                })
            upsert_top_100_history(conn, history_rows)
            print(f"  top_100_history: {len(history_rows)} 行写入")

            # 4a-2: 增量补齐 TOP100 新面孔的固定主概念（只增不改，保证跨日概念热力图零漂移）
            sync_top100_fixed_concepts(conn, [(s["ts_code"], s["name"]) for s in labeled])
            # 自动维护提醒：若当日 TOP100 中落入“其他/独立逻辑” >= 10 只，提示可能出现新大主线需扩充白名单
            other_cnt = conn.execute(
                """
                SELECT COUNT(*) FROM top_100_history t
                JOIN top100_fixed_concepts s ON t.ts_code = s.ts_code
                WHERE t.date = ? AND s.concept = '其他/独立逻辑'
                """,
                (TRADE_DATE,),
            ).fetchone()[0]
            if other_cnt >= 10:
                print(
                    f"  [WARN] 当日 TOP100 中 '其他/独立逻辑' 达 {other_cnt} 只 (>=10)，"
                    "可能出现新大题材，建议扩充 FIXED_CONCEPT_WHITELIST 后运行 "
                    "python src/radar/theme_radar.py --retag-other"
                )

            # 4b: AI 雷达报告（AI 调用失败时不覆盖已有有效报告）
            if clusters and "error" not in clusters:
                report_row = {
                    "date": TRADE_DATE,
                    "market_summary": clusters.get("market_summary", ""),
                    "theme_clusters": json.dumps(clusters, ensure_ascii=False),
                    "traffic_light": "",  # 由 market_radar 填充
                    "style_analysis": "",
                    "generated_at": datetime.now().isoformat(),
                }
                upsert_ai_radar_reports(conn, report_row)
                print(f"  ai_radar_reports: 已写入 ({TRADE_DATE})")
            else:
                print(f"  [WARN] AI 聚类失败或为空，跳过写入 ai_radar_reports ({TRADE_DATE})")

            conn.commit()
            print(f"  [OK] SQLite 写入完成")
        else:
            print(f"\n[THEME] Step 4: [SKIP] 干跑模式不写库")

        print(f"\n{'='*60}")
        print(f"[THEME] 主线雷达完成")
        print(f"{'='*60}")

        return {
            "top100_labeled": labeled,
            "clusters": clusters,
        }

    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    if "--retag-other" in sys.argv:
        init_db()
        _conn = get_connection()
        try:
            n = sync_top100_fixed_concepts(_conn, stocks=[], retag_other=True)
            print(f"[THEME] [OK] 重标 '其他/独立逻辑' 完成，更新 {n} 只")
        finally:
            _conn.close()
    else:
        run_theme_radar(dry_run=DRY_RUN)
