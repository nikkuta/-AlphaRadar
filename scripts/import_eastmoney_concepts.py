"""
东财概念板块导入脚本
========================
读取东财导出的 Excel（股票代码、名称、概念、行业），清洗噪声概念后写入
SQLite 的 stock_concept_tags 表。

用法:
    python scripts/import_eastmoney_concepts.py
    python scripts/import_eastmoney_concepts.py --dry-run
    python scripts/import_eastmoney_concepts.py --excel "C:/Users/.../xxx.xlsx"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd

# 兼容直接运行和通过其他脚本导入
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT / "config") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "config"))
if str(_PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from core.db import get_connection, init_db

# ─────────────────────────────────────────────
# 默认配置
# ─────────────────────────────────────────────
DEFAULT_EXCEL_PATH = Path(r"C:\Users\yang\Desktop\股票和概念和行业板块.xlsx")
EXPORT_DIR = _PROJECT_ROOT / "exports"

# 噪声概念黑名单（可按类别扩展）
NOISE_PATTERNS = {
    "index_component": [
        r"^HS300_?",
        r"^MSCI",
        r"^上证\d+",
        r"^深证\d+R?",
        r"^深成\d+",
        r"^中证\d+",
        r"^创业板综",
        r"^富时罗素",
        r"^标准普尔",
        r"^证金持股",
        r"^汇金持股",
    ],
    "trading_financing": [
        r"融资融券",
        r"深股通",
        r"沪股通",
        r"北向资金",
        r"转融通",
        r"转债标的",
        r"破增发价",
        r"破发股",
        r"长期破净",
        r"破净股",
        r"参股新三板",
        r"参股期货",
        r"参股保险",
        r"^ST",
    ],
    "size_style": [
        r"^大盘股",
        r"^小盘股",
        r"^中盘股",
        r"^微盘股",
        r"^小盘成长",
        r"^小盘价值",
        r"^中盘成长",
        r"^中盘价值",
        r"^大盘成长",
        r"^大盘价值",
        r"^趋势股",
        r"^题材股",
        r"^周期股",
        r"^行业龙头",
        r"^权重股",
        r"^高股息",
        r"^低价股",
        r"^红利股",
        r"^价值股",
        r"^微利股",
        r"^超跌股",
        r"^风格$",
        r"风格$",
    ],
    "technical_price": [
        r"^昨日",
        r"^近期",
        r"^最近",
        r"^百日新高",
        r"^历史新高",
        r"^东方财富热股",
        r"^同花顺",
    ],
    "regional": [
        r"^长江三角",
        r"^粤港澳大湾区",
        r"^深圳特区",
        r"^深圳本地",
        r"^京津冀",
        r"^上海自贸",
        r"^海南自贸",
        r"^海峡两岸",
        r"^中俄贸易",
        r"^中欧经济",
        r"^中越经济",
        r"^中马经济",
        r"^滨海新区",
        r"^西部大开发",
        r"^雄安新区",
        r"^福建自贸区",
        r"^新疆振兴",
        r"^中部崛起",
        r"^东北振兴",
        r"^珠三角",
        r"^长三角",
        r"^湖北自贸",
        r"^广东自贸区",
        r"^深圳国企改革",
        r"^粤港自贸",
        r"^安徽三资改革",
    ],
    "financial_report": [
        r"年报预增",
        r"年报预减",
        r"年报扭亏",
        r"年报预亏",
        r"一季报",
        r"三季报",
        r"半年报",
        r"分红",
        r"高送转",
        r"预盈预增",
        r"预亏预减",
        r"连续亏损",
        r"扭亏为盈",
        r"送转预期",
        r"^摘帽",
    ],
    "corporate_actions": [
        r"股权激励",
        r"员工持股",
        r"回购",
        r"举牌",
        r"要约收购",
        r"并购重组",
        r"股权转让",
        r"纾困概念",
        r"债转股",
        r"定向增发",
        r"配股",
        r"优先股",
        r"壳资源",
        r"借壳上市",
        r"资产注入",
        r"整体上市",
        r"分拆上市",
        r"^AB股",
        r"^全流通股",
        r"限售解禁",
        r"^DR",
    ],
    "institution_holders": [
        r"QFII",
        r"社保基金",
        r"基金重仓",
        r"券商重仓",
        r"信托重仓",
        r"保险重仓",
        r"养老金持股",
        r"社保新进",
        r"机构重仓",
        r"外资背景",
        r"中外合资",
        r"国家队",
        r"重仓",
        r"新进",
    ],
    "generic_noise": [
        r"^民营医院",
        r"^民营银行",
        r"^独角兽",
        r"^养老金",
        r"^共同富裕",
        r"^人民币贬值",
        r"^贬值受益",
        r"^退税商店",
        r"^商汤概念",
    ],
}

# 显式黑名单（正则匹配不上的单独概念）
EXPLICIT_BLACKLIST = {
    "创业板综",
    "科创板做市股",
    "沪股通",
    "深股通",
    "融资融券",
    "富时罗素",
    "标准普尔",
    "MSCI中国",
    "HS300_",
    "证金持股",
    "汇金持股",
    "贬值受益",
    "创投",
    "参股银行",
    "参股券商",
    "参股保险",
    "参股新三板",
    "参股期货",
    "行业龙头",
    "超级品牌",
    "茅指数",
    "宁组合",
    "百元股",
    "股权激励",
    "员工持股",
    "回购",
    "举牌",
    "要约收购",
    "并购重组",
    "股权转让",
    "纾困概念",
    "债转股",
    "定向增发",
    "配股",
    "壳资源",
    "AB股",
    "全流通股",
    "限售解禁",
    "QFII重仓",
    "社保基金重仓",
    "基金重仓",
    "券商重仓",
    "信托重仓",
    "保险重仓",
    "养老金持股",
    "社保新进",
    "机构重仓",
    "国家队",
    "养老金",
    "共同富裕示范区",
    "独角兽",
    "民营医院",
    "民营银行",
    "退税商店",
    "预盈预增",
    "预亏预减",
    "连续亏损",
    "扭亏为盈",
    "送转预期",
    "摘帽",
    "商汤概念",
    "DRG",
    "DIP",
    "注册制次新股",
    "科技风格",
    "金融地产风格",
    "先进制造风格",
    "医药医疗风格",
    "红利股",
    "价值股",
    "微利股",
    "超跌股",
    "福建自贸区",
    "新疆振兴",
    "百度概念",
    "次新股",
    "雅下水电概念",
    "粤港自贸",
    "安徽三资改革",
    "深圳国企改革",
    "湖北自贸",
    "广东自贸区",
    "信托概念",
    "科创板做市商",
    "京东系",
    "Shopee电商",
    "Lazada电商",
    "塔筒",
    "AI反诈",
    "复合集流体",
    "租售同权",
    "AI4S",
    "锚链绳线",
    "一线酒企",
    "魔法原子",
    "农村电商",
    "海绵城市",
    "地摊经济",
    "电子后视镜",
    "动力系统",
    "儿童用药",
    "童装",
    "巨量转移",
    "神经康复",
    "高镍",
    "奶粉",
    "盛合晶微",
    "兵装重组概念",
}


def build_blacklist_regex(patterns: dict[str, list[str]]) -> re.Pattern:
    """把黑名单模式合并成一个大的正则。"""
    flat: list[str] = []
    for group in patterns.values():
        flat.extend(group)
    # 去重并转义，按长度降序避免短模式先匹配
    unique = sorted(set(flat), key=len, reverse=True)
    return re.compile("(?:" + "|".join(unique) + ")")


_BLACKLIST_RE = build_blacklist_regex(NOISE_PATTERNS)


def is_noise(concept: str) -> bool:
    """判断一个概念是否属于噪声。"""
    c = concept.strip()
    if not c:
        return True
    if c in EXPLICIT_BLACKLIST:
        return True
    if _BLACKLIST_RE.search(c):
        return True
    return False


def code_to_ts_code(code: str | int) -> Optional[str]:
    """把 6 位数字代码转成 ts_code 格式。"""
    s = str(int(code)).zfill(6)
    if not s.isdigit() or len(s) != 6:
        return None
    first = s[0]
    if first in ("0", "3"):
        return f"{s}.SZ"
    if first == "6":
        return f"{s}.SH"
    if first in ("4", "8", "9"):
        return f"{s}.BJ"
    return None


def load_excel(path: Path) -> pd.DataFrame:
    """读取东财 Excel 并标准化列名。"""
    if not path.exists():
        raise FileNotFoundError(f"Excel 文件不存在: {path}")

    df = pd.read_excel(path)
    # 东财默认列名：代码、名称、概念、所属行业总分类
    expected = ["代码", "名称", "概念", "所属行业总分类"]
    if len(df.columns) >= 4:
        df.columns = ["code", "name", "concepts", "industry"]
    else:
        raise ValueError(f"Excel 列数不足，期望至少 4 列，实际 {len(df.columns)}: {df.columns.tolist()}")

    df["code"] = df["code"].astype(str).str.strip().str.zfill(6)
    df["name"] = df["name"].astype(str).str.strip()
    df["concepts"] = df["concepts"].fillna("").astype(str)
    df["industry"] = df["industry"].fillna("").astype(str)
    df["ts_code"] = df["code"].apply(code_to_ts_code)

    before = len(df)
    df = df.dropna(subset=["ts_code"])
    dropped = before - len(df)
    if dropped:
        print(f"[WARN] 丢弃 {dropped} 条无法识别交易所的股票")
    return df


def load_whitelist(path: Optional[Path]) -> Optional[set[str]]:
    """加载用户指定的概念白名单。"""
    if not path or not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip() and not line.startswith("#")}


def clean_concepts(concepts_text: str, whitelist: Optional[set[str]] = None) -> list[str]:
    """把东财的概念字符串拆分成列表并清洗。"""
    raw = [c.strip() for c in re.split(r"[、,;；]", concepts_text) if c.strip()]
    cleaned = []
    for c in raw:
        if is_noise(c):
            continue
        if whitelist is not None and c not in whitelist:
            continue
        cleaned.append(c)
    return cleaned


def _parse_industry(industry_text: str) -> tuple[str, str, str, str]:
    """把 '一级-二级-三级' 拆成 (l1, l2, l3, full)。"""
    parts = [p.strip() for p in industry_text.split("-") if p.strip()]
    l1 = parts[0] if len(parts) > 0 else ""
    l2 = parts[1] if len(parts) > 1 else ""
    l3 = parts[2] if len(parts) > 2 else ""
    return l1, l2, l3, industry_text.strip()


def import_concepts(
    excel_path: Path,
    dry_run: bool = False,
    source: str = "eastmoney",
    version: int = 1,
    whitelist: Optional[set[str]] = None,
    top_n: Optional[int] = None,
) -> dict:
    """主导入流程。"""
    print(f"[IMPORT] Reading Excel: {excel_path}")
    df = load_excel(excel_path)

    print(f"[IMPORT] Total stocks: {len(df)}")
    print(f"[IMPORT] Cleaning concepts...")

    records = []
    all_clean_concepts: set[str] = set()
    per_stock_counts = []

    for _, row in df.iterrows():
        tags = clean_concepts(row["concepts"], whitelist=whitelist)
        per_stock_counts.append(len(tags))
        all_clean_concepts.update(tags)

        generated_at = datetime.now().isoformat(timespec="seconds")
        for tag in tags:
            records.append({
                "ts_code": row["ts_code"],
                "name": row["name"],
                "tag": tag,
                "raw_tag": tag,
                "confidence": 0.85,
                "source": source,
                "version": version,
                "generated_at": generated_at,
                "reason": "from Eastmoney concept export",
            })

    stats = {
        "total_stocks": len(df),
        "total_records": len(records),
        "unique_clean_concepts": len(all_clean_concepts),
        "avg_tags_per_stock": sum(per_stock_counts) / len(per_stock_counts) if per_stock_counts else 0,
        "max_tags_per_stock": max(per_stock_counts) if per_stock_counts else 0,
        "min_tags_per_stock": min(per_stock_counts) if per_stock_counts else 0,
        "stocks_with_zero_tags": sum(1 for x in per_stock_counts if x == 0),
    }

    # 如果指定 top_n，按频率截断白名单
    if top_n and top_n > 0:
        from collections import Counter
        tag_freq = Counter()
        for text in df["concepts"]:
            for tag in clean_concepts(text, whitelist=whitelist):
                tag_freq[tag] += 1
        keep = {tag for tag, _ in tag_freq.most_common(top_n)}
        if whitelist:
            keep = keep & whitelist
        print(f"[IMPORT] Top-{top_n} mode: keeping {len(keep)} concepts")
        # 重新清洗，只保留 top_n
        records.clear()
        per_stock_counts.clear()
        for _, row in df.iterrows():
            tags = [t for t in clean_concepts(row["concepts"], whitelist=whitelist) if t in keep]
            per_stock_counts.append(len(tags))
            generated_at = datetime.now().isoformat(timespec="seconds")
            for tag in tags:
                records.append({
                    "ts_code": row["ts_code"],
                    "name": row["name"],
                    "tag": tag,
                    "raw_tag": tag,
                    "confidence": 0.85,
                    "source": source,
                    "version": version,
                    "generated_at": generated_at,
                    "reason": "from Eastmoney concept export",
                })
        stats["total_records"] = len(records)
        stats["unique_clean_concepts"] = len(keep)
        stats["avg_tags_per_stock"] = sum(per_stock_counts) / len(per_stock_counts) if per_stock_counts else 0
        stats["max_tags_per_stock"] = max(per_stock_counts) if per_stock_counts else 0
        stats["min_tags_per_stock"] = min(per_stock_counts) if per_stock_counts else 0
        stats["stocks_with_zero_tags"] = sum(1 for x in per_stock_counts if x == 0)

    print(f"[IMPORT] Clean unique concepts: {stats['unique_clean_concepts']}")
    print(f"[IMPORT] Total tag records: {stats['total_records']}")
    print(f"[IMPORT] Avg tags per stock: {stats['avg_tags_per_stock']:.2f}")
    print(f"[IMPORT] Stocks with zero tags: {stats['stocks_with_zero_tags']}")

    if dry_run:
        print("[IMPORT] Dry run mode, skipping database write.")
        return stats

    # 写入数据库
    print("[IMPORT] Writing to SQLite")
    init_db()  # 确保表存在
    conn = get_connection()
    try:
        # 可选：清空旧版本同 source 数据
        cursor = conn.execute(
            "DELETE FROM stock_concept_tags WHERE source = ?",
            (source,),
        )
        print(f"[IMPORT] Deleted {cursor.rowcount} old records (source={source})")

        conn.executemany(
            """
            INSERT OR REPLACE INTO stock_concept_tags
                (ts_code, name, tag, raw_tag, confidence, source, version, generated_at, reason)
            VALUES
                (:ts_code, :name, :tag, :raw_tag, :confidence, :source, :version, :generated_at, :reason)
            """,
            records,
        )
        conn.commit()
        print(f"[IMPORT] Inserted {len(records)} records")
    finally:
        conn.close()

    return stats


def import_industries(
    excel_path: Path,
    dry_run: bool = False,
    source: str = "eastmoney",
) -> dict:
    """把东财行业分类导入 stock_industries 表。"""
    print(f"[INDUSTRY] Reading Excel: {excel_path}")
    df = load_excel(excel_path)
    print(f"[INDUSTRY] Total stocks: {len(df)}")

    records = []
    updated_at = datetime.now().isoformat(timespec="seconds")
    for _, row in df.iterrows():
        l1, l2, l3, full = _parse_industry(row["industry"])
        records.append({
            "ts_code": row["ts_code"],
            "name": row["name"],
            "industry_l1": l1,
            "industry_l2": l2,
            "industry_l3": l3,
            "industry_full": full,
            "source": source,
            "updated_at": updated_at,
        })

    stats = {
        "total_stocks": len(df),
        "total_records": len(records),
    }

    if dry_run:
        print("[INDUSTRY] Dry run mode, skipping database write.")
        return stats

    print("[INDUSTRY] Writing to SQLite")
    init_db()
    conn = get_connection()
    try:
        cursor = conn.execute("DELETE FROM stock_industries WHERE source = ?", (source,))
        print(f"[INDUSTRY] Deleted {cursor.rowcount} old records (source={source})")

        conn.executemany(
            """
            INSERT OR REPLACE INTO stock_industries
                (ts_code, name, industry_l1, industry_l2, industry_l3, industry_full, source, updated_at)
            VALUES
                (:ts_code, :name, :industry_l1, :industry_l2, :industry_l3, :industry_full, :source, :updated_at)
            """,
            records,
        )
        conn.commit()
        print(f"[INDUSTRY] Inserted {len(records)} records")
    finally:
        conn.close()

    return stats


def export_reports(stats: dict, df: Optional[pd.DataFrame] = None) -> None:
    """导出统计报告到 exports 目录。"""
    EXPORT_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 统计报告 JSON
    report_path = EXPORT_DIR / f"eastmoney_import_report_{timestamp}.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    print(f"[REPORT] {report_path}")

    # 如果有 DataFrame，导出清洗后的概念频数 CSV
    if df is not None:
        from collections import Counter
        all_tags = []
        for text in df["concepts"]:
            all_tags.extend(clean_concepts(text))
        counter = Counter(all_tags)
        freq_df = pd.DataFrame(counter.most_common(), columns=["concept", "count"])
        freq_path = EXPORT_DIR / f"eastmoney_concept_frequency_{timestamp}.csv"
        freq_df.to_csv(freq_path, index=False, encoding="utf-8-sig")
        print(f"[REPORT] {freq_path}")


def main():
    parser = argparse.ArgumentParser(description="Import Eastmoney concept data into SQLite")
    parser.add_argument("--excel", type=Path, default=DEFAULT_EXCEL_PATH, help="东财 Excel 路径")

    parser.add_argument("--dry-run", action="store_true", help="仅预览，不写入数据库")
    parser.add_argument("--source", default="eastmoney", help="数据来源标识")
    parser.add_argument("--version", type=int, default=1, help="数据版本号")
    parser.add_argument("--whitelist", type=Path, default=None, help="概念白名单文件路径（每行一个概念）")
    parser.add_argument("--top-n", type=int, default=None, help="只保留出现频率最高的 N 个概念")
    parser.add_argument("--skip-industries", action="store_true", help="跳过行业分类导入")
    args = parser.parse_args()

    whitelist = load_whitelist(args.whitelist)
    if whitelist:
        print(f"[IMPORT] Using whitelist with {len(whitelist)} concepts")

    concept_stats = import_concepts(
        excel_path=args.excel,
        dry_run=args.dry_run,
        source=args.source,
        version=args.version,
        whitelist=whitelist,
        top_n=args.top_n,
    )

    industry_stats = {"total_stocks": 0, "total_records": 0}
    if not args.skip_industries:
        industry_stats = import_industries(
            excel_path=args.excel,
            dry_run=args.dry_run,
            source=args.source,
        )

    stats = {
        "concepts": concept_stats,
        "industries": industry_stats,
    }

    # 重新读取 DataFrame 用于导出报告
    df = load_excel(args.excel)
    export_reports(concept_stats, df)


if __name__ == "__main__":
    main()
