"""
AlphaRadar V3.0 — 宏观三维打分模块
====================================

三维宏观分解:
  1. 大盘趋势 (40分): 多头→40, 震荡→20, 空头→0
  2. 风格偏好匹配 (30分): 市值百分位 × 当前市场风格方向
  3. 主线匹配 (30分): Embedding 余弦相似度 / 关键词降级

数据依赖:
  - market_macro_daily 表 (来自 market_radar.py)
  - ai_radar_reports 表 (来自 theme_radar.py)
  - Tushare daily_basic (市值数据)
  - DeepSeek Embedding API (主线匹配)
"""

import sys
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
for _p in [_SRC_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
from core.db import get_connection
from config.settings import (
    DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL,
    DEEPSEEK_EMBEDDING_MODEL, CACHE_DIR,
    EMBEDDING_API_KEY, EMBEDDING_BASE_URL,
)

# ── 常量 ──────────────────────────────────────────────────────────────────────
# 风格匹配: 市值排名百分位阈值
LARGE_CAP_THRESHOLD = 85    # P_rank >= 85% → 大盘股
SMALL_CAP_THRESHOLD = 50    # P_rank <= 50% → 小盘股

# 主线匹配: 余弦相似度阈值
EMBEDDING_SIMILARITY_THRESHOLD = 0.75

# 市值缓存文件
MARKET_CAP_CACHE_FILE = CACHE_DIR / "market_cap_cache.csv"


# ═══════════════════════════════════════════════════════════════════════════════
#  4a: 大盘趋势分 (40分)
# ═══════════════════════════════════════════════════════════════════════════════

def _get_traffic_light_score(date: str) -> Dict[str, Any]:
    """从 market_macro_daily 读取当日趋势状态，返回分数。"""
    conn = get_connection()
    try:
        row = conn.execute(
            """SELECT traffic_climate, momentum_state, action_instruction
               FROM market_macro_daily WHERE date = ?""",
            (date,),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return {
            "score": 10,  # 无数据兜底：给 10 分（中性偏保守）
            "climate": "unknown",
            "momentum": "无数据",
            "reason": "大盘趋势数据缺失（market_macro_daily 表无当日记录），兜底10分",
        }

    climate = row[0] or "yellow"
    momentum = row[1] or ""
    action = row[2] or ""

    score_map = {"green": 40, "yellow": 20, "red": 0}
    score = score_map.get(climate, 10)

    reason_map = {
        "green": f"大盘多头趋势({momentum})，安全做多环境，得40分",
        "yellow": f"大盘震荡趋势({momentum})，震荡试探环境，得20分",
        "red": f"大盘空头趋势({momentum})，暴跌危险环境，得0分",
    }
    reason = reason_map.get(climate, f"大盘状态未知({climate})，兜底10分")

    return {
        "score": score,
        "climate": climate,
        "momentum": momentum,
        "action": action,
        "reason": reason,
    }


# ═══════════════════════════════════════════════════════════════════════════════
#  4b: 风格偏好匹配分 (30分)
# ═══════════════════════════════════════════════════════════════════════════════

def _is_a_share(ts_code: str) -> bool:
    """判断是否为 A 股主板/创业板/科创板（排除 B 股、北交所、新三板等）。"""
    code = ts_code.split(".")[0] if "." in ts_code else ts_code
    return (
        code.startswith("60")    # 上证主板
        or code.startswith("00")  # 深证主板
        or code.startswith("30")  # 创业板
        or code.startswith("68")  # 科创板
    )


def _fetch_market_cap(date: str) -> pd.DataFrame:
    """从 Tushare daily_basic 获取 A 股主板/创业板/科创板总市值，带缓存。"""
    # 检查缓存
    if MARKET_CAP_CACHE_FILE.exists():
        df = pd.read_csv(MARKET_CAP_CACHE_FILE, dtype={"ts_code": str, "trade_date": str})
        if date in df["trade_date"].values:
            cache_mtime = MARKET_CAP_CACHE_FILE.stat().st_mtime
            if datetime.fromtimestamp(cache_mtime).date() == datetime.now().date():
                df = df[df["trade_date"] == date]
                df = df[df["ts_code"].apply(_is_a_share)]
                return df

    # 调用 Tushare
    try:
        import tushare as ts
        from config.settings import TUSHARE_TOKEN

        ts.set_token(TUSHARE_TOKEN)
        pro = ts.pro_api()

        df = pro.daily_basic(
            trade_date=date,
            fields="ts_code,trade_date,total_mv",
        )
        if df is None or df.empty:
            return pd.DataFrame()

        # 只保留 A 股主板/创业板/科创板，排除 B 股/北交所/新三板
        before = len(df)
        df = df[df["ts_code"].apply(_is_a_share)]
        filtered = before - len(df)
        if filtered:
            print(f"  [MACRO] 过滤非 A 股样本: {filtered} 只")

        # 合并写入缓存（增量）
        if MARKET_CAP_CACHE_FILE.exists():
            existing = pd.read_csv(MARKET_CAP_CACHE_FILE, dtype={"ts_code": str, "trade_date": str})
            existing = existing[existing["ts_code"].apply(_is_a_share)]
            df = pd.concat([existing, df], ignore_index=True)
            df.drop_duplicates(subset=["ts_code", "trade_date"], keep="last", inplace=True)

        df.to_csv(MARKET_CAP_CACHE_FILE, index=False, encoding="utf-8-sig")
        time.sleep(0.3)

        # 只返回当日数据
        return df[df["trade_date"] == date]

    except Exception as e:
        print(f"  [MACRO] [WARN] Tushare daily_basic 调用失败: {e}")
        return pd.DataFrame()


def _compute_style_match_score(
    ts_code: str,
    date: str,
    market_cap_df: pd.DataFrame,
) -> Dict[str, Any]:
    """计算单只股票的风格偏好匹配分。

    算法:
      1. 从全市场市值数据计算该股票的市值排名百分位 P_rank
      2. 从 market_macro_daily 读取当日风格方向
      3. 匹配规则:
         - 风格=中大市值 且 股票=大盘股(P_rank≥85%) → 30分
         - 风格=中小盘 且 股票=小盘股(P_rank≤50%) → 30分
         - 风格=均衡 → 15分
         - 风格=撕裂 → 10分(极端行情不判定方向)
         - 错配 → 0分
    """
    # 获取市场风格方向
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT style_direction FROM market_macro_daily WHERE date = ?",
            (date,),
        ).fetchone()
    finally:
        conn.close()

    style = row[0] if row else "均衡"

    # 计算该股市值排名百分位
    if market_cap_df.empty:
        return {
            "score": 15,
            "style": style,
            "cap_percentile": None,
            "cap_label": "未知",
            "reason": f"市值数据缺失，兜底15分（风格={style}）",
        }

    pure_code = ts_code.split(".")[0] if "." in ts_code else ts_code

    # 在市值数据中查找该股票
    match_rows = market_cap_df[market_cap_df["ts_code"].str.startswith(pure_code)]
    if match_rows.empty:
        return {
            "score": 15,
            "style": style,
            "cap_percentile": None,
            "cap_label": "未知",
            "reason": f"该股不在当日市值数据中，兜底15分（风格={style}）",
        }

    stock_mv = match_rows["total_mv"].iloc[0]
    if pd.isna(stock_mv) or stock_mv <= 0:
        return {
            "score": 15,
            "style": style,
            "cap_percentile": None,
            "cap_label": "未知",
            "reason": f"该股市值数据无效，兜底15分（风格={style}）",
        }

    # 计算百分位: P_rank = (低于该股的股票数 / 总股票数) × 100
    all_mv = market_cap_df["total_mv"].dropna()
    all_mv = all_mv[all_mv > 0]
    p_rank = (all_mv < stock_mv).sum() / len(all_mv) * 100

    # 市值标签
    if p_rank >= LARGE_CAP_THRESHOLD:
        cap_label = "大盘股"
    elif p_rank <= SMALL_CAP_THRESHOLD:
        cap_label = "小盘股"
    else:
        cap_label = "中盘股"

    # 风格匹配
    score = 0
    if style == "撕裂":
        score = 10
        reason = f"市场风格撕裂(Delta≥2%)，不判定方向，得10分"
    elif style == "均衡":
        score = 15
        reason = "市场风格均衡，大小票同步，得15分"
    elif style == "中大市值":
        if cap_label == "大盘股":
            score = 30
            reason = f"市场偏好大票风格，该股为大盘股(P_rank={p_rank:.1f}%)，完美匹配，得30分"
        elif cap_label == "中盘股":
            score = 15
            reason = f"市场偏好大票风格，该股为中盘股(P_rank={p_rank:.1f}%)，中庸补偿，得15分"
        else:
            reason = f"市场偏好大票风格，该股为{cap_label}(P_rank={p_rank:.1f}%)，风格错配，得0分"
    elif style == "中小盘":
        if cap_label == "小盘股":
            score = 30
            reason = f"市场偏好小票风格，该股为小盘股(P_rank={p_rank:.1f}%)，完美匹配，得30分"
        elif cap_label == "中盘股":
            score = 15
            reason = f"市场偏好小票风格，该股为中盘股(P_rank={p_rank:.1f}%)，中庸补偿，得15分"
        else:
            reason = f"市场偏好小票风格，该股为{cap_label}(P_rank={p_rank:.1f}%)，风格错配，得0分"
    else:
        score = 15
        reason = f"风格方向未知({style})，兜底15分"

    return {
        "score": score,
        "style": style,
        "cap_percentile": round(p_rank, 1),
        "cap_label": cap_label,
        "total_mv": round(stock_mv, 0),
        "reason": reason,
    }


# ═══════════════════════════════════════════════════════════════════════════════
#  4c: 主线匹配分 (30分) — Embedding / 关键词降级
# ═══════════════════════════════════════════════════════════════════════════════

def _get_theme_clusters(date: str) -> List[Dict[str, Any]]:
    """从 ai_radar_reports 表读取当日主线聚类。"""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT theme_clusters FROM ai_radar_reports WHERE date = ?",
            (date,),
        ).fetchone()
    finally:
        conn.close()

    if not row or not row[0]:
        return []

    try:
        clusters = json.loads(row[0])
        # 兼容两种存储格式：纯 list 或 {"clusters": [...], "market_summary": "..."}
        if isinstance(clusters, list):
            return clusters
        if isinstance(clusters, dict):
            return clusters.get("clusters", [])
    except json.JSONDecodeError:
        pass
    return []


def _call_embedding_api(text: str) -> Optional[List[float]]:
    """调用 Embedding API 获取文本向量。
    
    优先使用 EMBEDDING_API_KEY / EMBEDDING_BASE_URL（可指向硅基流动等第三方），
    未单独配置时复用 DeepSeek 的 Key 和 URL。
    """
    import urllib.request
    import urllib.error

    api_key = EMBEDDING_API_KEY or DEEPSEEK_API_KEY
    if not api_key or not DEEPSEEK_EMBEDDING_MODEL:
        return None

    url = f"{EMBEDDING_BASE_URL}/v1/embeddings"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_EMBEDDING_MODEL,
        "input": text,
    }).encode("utf-8")

    try:
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return body["data"][0]["embedding"]
    except Exception:
        return None


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    """计算两个向量的余弦相似度。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _batch_ai_concept_label(signals: List[Dict[str, Any]], date: str) -> Dict[str, str]:
    """批量调用 DeepSeek 为信号股生成 AI 概念标签。

    用市场炒作用语替代 Tushare 静态行业分类，
    使主线匹配两端（股票概念 & 聚类主题）使用同一语义空间。

    Args:
        signals: 信号股列表，每项含 ts_code/name/industry
        date: 目标日期，用于读取当日聚类名称作参考上下文

    Returns:
        {ts_code: "光模块/CPO", ...} —— 失败时返回空 dict
    """
    if not DEEPSEEK_API_KEY or not signals:
        return {}

    import urllib.request
    import urllib.error

    # 构建股票列表
    stock_lines = []
    for sig in signals:
        code = sig.get("ts_code", "")
        name = sig.get("name", "")
        ind = sig.get("industry", "")
        stock_lines.append(f"- {code} {name}（行业：{ind}）")

    # 读取当日主线聚类名称（作为参考上下文，非强制）
    clusters = _get_theme_clusters(date)
    cluster_context = ""
    if clusters:
        cluster_names = [c.get("cluster_name", "") for c in clusters[:5] if c.get("cluster_name")]
        if cluster_names:
            cluster_context = f"\n今日市场热点方向（仅供参考，非强制约束）：{', '.join(cluster_names)}\n"

    prompt = f"""你是A股概念分析师。请为以下股票标注1-2个当前市场核心炒作概念。

规则：
1. 用市场炒作用语（非行业分类），如"光模块/CPO"、"低空经济"、"液冷"、"AI算力"、"华为链"、"固态电池"
2. 严禁使用行业分类词如"通信设备"、"电子元件"、"汽车零部件"
3. 每只股票1-2个标签，用"/"分隔
4. 返回纯JSON对象，key为股票代码（含后缀），value为概念标签字符串
{cluster_context}
股票列表（共{len(signals)}只）：
{chr(10).join(stock_lines)}

请直接返回JSON，不需要markdown代码块包裹："""

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是AlphaRadar概念标注引擎。只返回JSON，不要任何解释。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 1500,
        "thinking": {"type": "disabled"},
    }).encode("utf-8")

    try:
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"].strip()
        # 清理可能的 markdown 代码块包裹
        if content.startswith("```"):
            lines = content.split("\n")
            content = "\n".join(lines[1:]) if len(lines) > 1 else content[3:]
            if content.rstrip().endswith("```"):
                content = content.rstrip()[:-3]
        concepts = json.loads(content)
        if isinstance(concepts, dict):
            return concepts
    except Exception as e:
        print(f"  [MACRO] [WARN] AI 概念标注失败: {e}")

    return {}


def _keyword_match_stock_to_theme(
    stock_name: str,
    industry: str,
    clusters: List[Dict[str, Any]],
    ai_concept: str = "",
) -> Dict[str, Any]:
    """关键词降级匹配：用股票名+概念标签在主线聚类中做子串匹配。

    Args:
        ai_concept: AI 概念标签（优先级高于 industry）
    """
    if not clusters:
        return {
            "score": 0,
            "similarity": 0,
            "matched_theme": None,
            "method": "keyword",
            "ai_concept": ai_concept or None,
            "reason": "无主线数据（ai_radar_reports 表为空）",
        }

    stock_keywords = set()
    if stock_name:
        stock_keywords.add(stock_name)
    # 优先用 AI 概念标签做关键词匹配（按 /、,、空格等分隔符拆词，避免逐字匹配）
    if ai_concept:
        for part in re.split(r'[/、,，\s]+', ai_concept):
            part = part.strip()
            if part:
                stock_keywords.add(part)
    elif industry:
        stock_keywords.add(industry)

    best_similarity = 0.0
    best_cluster = None

    for cluster in clusters:
        cluster_name = cluster.get("cluster_name", "")
        core_logic = cluster.get("core_logic", "")
        combined = f"{cluster_name} {core_logic}"

        # 简单的 Jaccard 式匹配: 共同字符 / 总字符
        hits = sum(1 for kw in stock_keywords if kw and kw in combined)
        total = len(stock_keywords) if stock_keywords else 1
        sim = hits / total if total > 0 else 0

        if sim > best_similarity:
            best_similarity = sim
            best_cluster = cluster

    if best_similarity >= 0.5:
        theme_name = best_cluster.get("cluster_name", "未知") if best_cluster else ""
        return {
            "score": 30,
            "similarity": round(best_similarity, 2),
            "matched_theme": theme_name,
            "method": "keyword",
            "ai_concept": ai_concept or None,
            "reason": f"关键词匹配主线'{theme_name}'(相似度={best_similarity:.2f})，得30分",
        }
    else:
        return {
            "score": 0,
            "similarity": round(best_similarity, 2),
            "matched_theme": None,
            "method": "keyword",
            "ai_concept": ai_concept or None,
            "reason": "未匹配到任何主线（关键词相似度不足），得0分",
        }


def _compute_theme_match_score(
    stock_name: str,
    industry: str,
    date: str,
    ai_concept: str = "",
) -> Dict[str, Any]:
    """计算主线匹配分：优先 AI 概念标签 Embedding，降级 Tushare 行业 Embedding，再降级关键词。

    Embedding 输入:
      - 股票描述: f"{stock_name} {ai_concept}" (优先) 或 f"{stock_name} {industry}" (降级)
      - 主线描述: 聚类 name + core_logic 拼接
    """
    clusters = _get_theme_clusters(date)
    if not clusters:
        return {
            "score": 0,
            "similarity": 0,
            "matched_theme": None,
            "method": "none",
            "ai_concept": ai_concept or None,
            "reason": "无主线聚类数据（请先运行 theme_radar.py）",
        }

    # 构建股票描述：优先 AI 概念标签，降级 Tushare 行业
    concept = ai_concept.strip() if ai_concept else industry
    stock_desc = f"{stock_name} {concept}".strip()
    if not stock_desc:
        stock_desc = stock_name or "未知"

    # 构建主线描述（取前3个主线，避免 token 过大）
    theme_descs = []
    for c in clusters[:3]:
        ctype = c.get("cluster_type", "")
        cname = c.get("cluster_name", "")
        clogic = c.get("core_logic", "")
        # 过滤防守阵地和噪音（只匹配有效主线）
        if ctype in ("防守阵地", "轮动/诱多噪音"):
            continue
        theme_descs.append(f"{cname}: {clogic}")

    if not theme_descs:
        return {
            "score": 0,
            "similarity": 0,
            "matched_theme": None,
            "method": "none",
            "ai_concept": ai_concept or None,
            "reason": "当日无有效主线（仅防守阵地/噪音），得0分",
        }

    # 尝试 Embedding API
    stock_embedding = _call_embedding_api(stock_desc)

    if stock_embedding:
        best_sim = 0
        best_theme = None
        for theme_desc in theme_descs:
            theme_embedding = _call_embedding_api(theme_desc)
            if theme_embedding:
                sim = _cosine_similarity(stock_embedding, theme_embedding)
                if sim > best_sim:
                    best_sim = sim
                    best_theme = theme_desc.split(":")[0]

        if best_sim >= EMBEDDING_SIMILARITY_THRESHOLD:
            return {
                "score": 30,
                "similarity": round(best_sim, 2),
                "matched_theme": best_theme,
                "method": "embedding",
                "ai_concept": ai_concept or None,
                "reason": f"Embedding匹配主线'{best_theme}'(相似度={best_sim:.2f}≥0.75)，得30分",
            }
        else:
            return {
                "score": 0,
                "similarity": round(best_sim, 2),
                "matched_theme": best_theme,
                "method": "embedding",
                "ai_concept": ai_concept or None,
                "reason": f"Embedding相似度{best_sim:.2f}<0.75，未达主线匹配阈值，得0分",
            }

    # Embedding 不可用 → 关键词降级
    return _keyword_match_stock_to_theme(stock_name, industry, clusters, ai_concept)


# ═══════════════════════════════════════════════════════════════════════════════
#  4: 宏观总入口
# ═══════════════════════════════════════════════════════════════════════════════

def compute_macro_score(
    ts_code: str,
    stock_name: str,
    industry: str,
    date: str,
    market_cap_df: pd.DataFrame = None,
    ai_concept: str = "",
) -> Dict[str, Any]:
    """计算单只股票的宏观三维得分。

    Args:
        ts_code: 股票代码
        stock_name: 股票名称
        industry: Tushare 行业（仅作兜底）
        date: 目标日期 "YYYYMMDD"
        market_cap_df: 预加载的市值 DataFrame（批量模式下复用）
        ai_concept: AI 概念标签（优先级高于 industry，用于主线匹配）

    Returns:
        {
            "score": int,                     # 0-100 宏观总分
            "traffic_light": {...},           # 红绿灯分 (40)
            "style_match": {...},             # 风格匹配分 (30)
            "theme_match": {...},             # 主线匹配分 (30)
            "reason": str,                    # 一句话宏观原因
        }
    """
    # 4a: 红绿灯
    traffic = _get_traffic_light_score(date)

    # 4b: 风格匹配
    if market_cap_df is None:
        market_cap_df = _fetch_market_cap(date)
    style = _compute_style_match_score(ts_code, date, market_cap_df)

    # 4c: 主线匹配
    theme = _compute_theme_match_score(stock_name, industry, date, ai_concept)

    total = traffic["score"] + style["score"] + theme["score"]

    reason = (
        f"宏观{total}分=红绿灯{traffic['score']}"
        f"+风格{style['score']}+主线{theme['score']}"
    )

    return {
        "score": total,
        "traffic_light": traffic,
        "style_match": style,
        "theme_match": theme,
        "reason": reason,
    }


def batch_compute_macro(
    signals: List[Dict[str, Any]],
    date: str,
) -> Dict[str, Dict[str, Any]]:
    """批量计算多只股票的宏观得分（共享市值数据 I/O）。

    Returns:
        {ts_code: macro_result_dict, ...}
    """
    # 一次性拉取全市场市值数据
    market_cap_df = _fetch_market_cap(date)
    if not market_cap_df.empty:
        print(f"  [MACRO] 市值数据: {len(market_cap_df)} 只股票")
    else:
        print("  [MACRO] [WARN] 市值数据获取失败，风格匹配将降级")

    # AI 概念标注（批量一次调用，替代 Tushare 静态行业）
    print("  [MACRO] AI 概念标注...")
    concept_map = _batch_ai_concept_label(signals, date)
    if concept_map:
        print(f"  [MACRO] AI 概念标注完成: {len(concept_map)}/{len(signals)} 只")
    else:
        print("  [MACRO] [WARN] AI 概念标注失败，降级使用 Tushare 行业")

    results = {}
    for sig in signals:
        code = sig.get("ts_code", "")
        name = sig.get("name", "")
        industry = sig.get("industry", "")
        ai_concept = concept_map.get(code, "")
        if not code:
            continue
        results[code] = compute_macro_score(code, name, industry, date, market_cap_df, ai_concept)

    return results


# ── 快速验证 ──────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    from datetime import datetime
    test_date = datetime.now().strftime("%Y%m%d")
    print(f"测试日期: {test_date}\n")

    # 测试红绿灯
    traffic = _get_traffic_light_score(test_date)
    print(f"红绿灯: {traffic['score']}分 — {traffic['reason']}")

    # 测试风格匹配
    mcap_df = _fetch_market_cap(test_date)
    if not mcap_df.empty:
        style = _compute_style_match_score("000001.SZ", test_date, mcap_df)
        print(f"\n风格匹配(000001.SZ 平安银行): {style['score']}分 — {style['reason']}")
        style2 = _compute_style_match_score("300308.SZ", test_date, mcap_df)
        print(f"风格匹配(300308.SZ 中际旭创): {style2['score']}分 — {style2['reason']}")

    # 测试主线匹配
    theme = _compute_theme_match_score("中际旭创", "通信设备", test_date)
    print(f"\n主线匹配(中际旭创): {theme['score']}分 — {theme['reason']} "
          f"(方法={theme.get('method')}, 相似度={theme.get('similarity')})")

    # 完整宏观打分
    result = compute_macro_score("300308.SZ", "中际旭创", "通信设备", test_date, mcap_df)
    print(f"\n完整宏观: {result['score']}分")
    print(f"  明细: {result['reason']}")
