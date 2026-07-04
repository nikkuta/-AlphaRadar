"""
AlphaRadar Harness — 文档漂移检测 (Doc-Drift Detector)
=======================================================
只读脚本：从代码中提取 SACRED 参数值，与白皮书/FR 文档声明对比。
发现不一致时输出告警，供人工复核。

文档白名单:
  - docs/FEATURE_REGISTRY.md
  - docs/核心金融业务逻辑与量化算子白皮书.md

用法:
    python scripts/audit_doc_drift.py
"""

import re
import sys
from pathlib import Path

# ── 路径 ─────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DOCS_DIR = _PROJECT_ROOT / "docs"
_SRC_DIR = _PROJECT_ROOT / "src"

_DOC_WHITELIST = [
    _DOCS_DIR / "FEATURE_REGISTRY.md",
    _DOCS_DIR / "核心金融业务逻辑与量化算子白皮书.md",
]


# ═══════════════════════════════════════════════════════════════════════
#  代码提取器
# ═══════════════════════════════════════════════════════════════════════


def _read_py(file_path: Path) -> str:
    return file_path.read_text(encoding="utf-8")


def _find_float(text: str, pattern: str) -> float | None:
    m = re.search(pattern, text)
    return float(m.group(1)) if m else None


def extract_code_vol_ratio() -> dict[str, float | None]:
    """从 strategies.py 提取量比范围。"""
    text = _read_py(_SRC_DIR / "engine" / "strategies.py")
    return {
        "VOL_RATIO_LOW": _find_float(text, r"([0-9.]+)\s*<=?\s*vol_ratio"),
        "VOL_RATIO_HIGH": _find_float(text, r"vol_ratio\s*<=?\s*([0-9.]+)"),
    }


def extract_code_limit_up() -> dict[str, float | None]:
    """从 indicators.py 提取涨停阈值。"""
    text = _read_py(_SRC_DIR / "engine" / "indicators.py")
    return {
        "LIMIT_UP_MAIN": _find_float(text, r"limit_threshold\s*=\s*\S+\s+if\s+.*?else\s+([0-9.]+)"),
        "LIMIT_UP_GEM": _find_float(text, r"limit_threshold\s*=\s*([0-9.]+)\s+if\s+ts_code\.startswith"),
    }


# ═══════════════════════════════════════════════════════════════════════
#  文档提取器
# ═══════════════════════════════════════════════════════════════════════


def _read_docs() -> str:
    """读取白名单文档的合并文本。"""
    parts = []
    for doc in _DOC_WHITELIST:
        if doc.exists():
            parts.append(doc.read_text(encoding="utf-8"))
    return "\n".join(parts)


def doc_find_float(doc_text: str, patterns: list[str]) -> float | None:
    for pat in patterns:
        m = re.search(pat, doc_text)
        if m:
            # 优先取 group(1)，如果没有捕获组或为空则从整个匹配中提取第一个数字
            val = m.group(1) if m.lastindex else None
            if val is not None:
                try:
                    return float(val)
                except (ValueError, TypeError):
                    pass
            nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", m.group(0))
            return float(nums[0]) if nums else None
    return None


def extract_doc_values() -> dict[str, float | None]:
    """从文档中提取预期的参数值。"""
    text = _read_docs()
    return {
        # 量比
        "VOL_RATIO_LOW": doc_find_float(text, [
            r"量比.*?([0-9.]+)\s*≤\s*VolRatio",
            r"([0-9.]+)\s*≤\s*vol_ratio",
            r"量比下限.*?([0-9.]+)",
        ]),
        "VOL_RATIO_HIGH": doc_find_float(text, [
            r"VolRatio\s*≤\s*([0-9.]+)",
            r"vol_ratio\s*≤\s*([0-9.]+)",
            r"量比上限.*?([0-9.]+)",
        ]),
        # 涨停
        "LIMIT_UP_MAIN": doc_find_float(text, [
            r"主板.*?([0-9.]+)%",
            r"9\.8%",
        ]),
        "LIMIT_UP_GEM": doc_find_float(text, [
            r"创业板/科创板.*?([0-9.]+)%",
            r"19\.5%",
        ]),
    }


# ═══════════════════════════════════════════════════════════════════════
#  对比与报告
# ═══════════════════════════════════════════════════════════════════════


def _fmt(val) -> str:
    if val is None:
        return "N/A"
    if isinstance(val, bool):
        return "Yes" if val else "No"
    if isinstance(val, float):
        return f"{val:g}"
    return str(val)


def _compare(name: str, code_val, doc_val, tolerance: float = 0.001) -> tuple[str, str]:
    """返回 (icon, detail)。使用 ASCII 兼容符号。"""
    if code_val is None:
        return ("[WARN]", f"{name}: 代码中未提取到值")
    if doc_val is None:
        return ("[WARN]", f"{name}: 文档中未提及 (代码={_fmt(code_val)})")
    if isinstance(code_val, bool):
        if code_val == doc_val:
            return ("[OK]", f"{name}: 代码={_fmt(code_val)} 文档={_fmt(doc_val)}")
        return ("[FAIL]", f"{name}: 代码={_fmt(code_val)} 文档={_fmt(doc_val)}")
    if isinstance(code_val, (int, float)) and isinstance(doc_val, (int, float)):
        c, d = float(code_val), float(doc_val)
        if abs(c - d) < tolerance:
            return ("[OK]", f"{name}: 代码={_fmt(code_val)} 文档={_fmt(doc_val)}")
        if abs(c * 100 - d) < tolerance * 100 or abs(c - d * 100) < tolerance * 100:
            return ("[OK]", f"{name}: 代码={_fmt(code_val)} 文档={_fmt(doc_val)} (单位换算一致)")
        return ("[FAIL]", f"{name}: 代码={_fmt(code_val)} 文档={_fmt(doc_val)} 不一致!")
    if str(code_val) == str(doc_val):
        return ("[OK]", f"{name}: 代码={_fmt(code_val)} 文档={_fmt(doc_val)}")
    return ("[FAIL]", f"{name}: 代码={_fmt(code_val)} 文档={_fmt(doc_val)} 不一致!")


def main():
    print("[AUDIT] AlphaRadar 文档漂移检测开始...")
    print("=" * 60)

    code_vol = extract_code_vol_ratio()
    code_limit = extract_code_limit_up()

    doc_vals = extract_doc_values()

    findings = []

    # 1. 量比
    for k in ("VOL_RATIO_LOW", "VOL_RATIO_HIGH"):
        icon, detail = _compare(k, code_vol.get(k), doc_vals.get(k))
        findings.append((icon, detail))

    # 2. 涨停阈值 (文档中通常是百分比形式，如 9.8% → 0.098)
    icon, detail = _compare("LIMIT_UP_MAIN", code_limit.get("LIMIT_UP_MAIN"),
                            doc_vals.get("LIMIT_UP_MAIN", 9.8) if doc_vals.get("LIMIT_UP_MAIN") is None else doc_vals.get("LIMIT_UP_MAIN"))
    findings.append((icon, detail))
    icon, detail = _compare("LIMIT_UP_GEM", code_limit.get("LIMIT_UP_GEM"),
                            doc_vals.get("LIMIT_UP_GEM", 19.5) if doc_vals.get("LIMIT_UP_GEM") is None else doc_vals.get("LIMIT_UP_GEM"))
    findings.append((icon, detail))

    # 输出
    issues = 0
    warnings = 0
    for icon, detail in findings:
        print(f"{icon} {detail}")
        if icon == "[FAIL]":
            issues += 1
        elif icon == "[WARN]":
            warnings += 1

    print("=" * 60)
    if issues == 0 and warnings == 0:
        print("[AUDIT] [OK] 全部一致，无文档漂移")
        sys.exit(0)
    else:
        print(f"[AUDIT] 检测完成: {issues} 项不一致, {warnings} 项警告")
        sys.exit(1 if issues > 0 else 0)


if __name__ == "__main__":
    main()
