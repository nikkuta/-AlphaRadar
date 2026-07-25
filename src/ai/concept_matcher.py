"""
AlphaRadar Daily Briefing Agent — 概念/行业指数语义匹配器
================================================================
设计文档：docs/Daily_Briefing_Agent_V2_改造设计_20260725.md

职责：把 LLM 归纳的主题名/大V观点标的，映射到同花顺板块指数标准名。
解决字符串匹配无法处理的同义词问题（如「锂矿」→「盐湖提锂」、
「光模块」→「共封装光学(CPO)」）。

分工原则：
- LLM 只做语义归一（标的 → 指数标准名），不接触任何数值；
- 代码做最终校验：LLM 返回的名字必须真实存在于指数名单，否则丢弃，
  由调用方回退到字符串模糊匹配（fuzzy_lookup_concept）。
"""
import sys
import json
import urllib.request
from pathlib import Path

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "config")
for _p in [_SRC_DIR, _CONFIG_DIR, str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config.settings import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL  # noqa: E402

API_TIMEOUT = 90
MAX_RETRIES = 1
MAX_TARGETS_PER_CALL = 30  # 单次调用最多映射的标的数（超出分批）


def _call_deepseek_json(prompt: str, max_tokens: int = 2000) -> dict | None:
    """调用 DeepSeek，返回解析后的 JSON；失败返回 None。"""
    if not DEEPSEEK_API_KEY:
        return None

    url = f"{DEEPSEEK_BASE_URL}/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
    }
    payload = json.dumps({
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": "你是数据映射员，只做名称语义对应，不做任何投资判断。严格输出 JSON。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
    }).encode("utf-8")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            return json.loads(body["choices"][0]["message"]["content"].strip())
        except Exception as e:
            print(f"[CONCEPT-MATCH] [WARN] DeepSeek 调用失败 (attempt {attempt}): {e}")
            if attempt < MAX_RETRIES:
                continue
            return None
    return None


def validate_matches(mapping: dict, valid_names: set) -> dict:
    """校验 LLM 返回的映射：指数名必须真实存在于名单（原样精确匹配）。

    mapping: {"标的": "指数标准名" 或 null}
    返回: {"标的": "指数标准名"}（只保留通过校验的非空映射）
    """
    result = {}
    for target, index_name in (mapping or {}).items():
        if index_name and index_name in valid_names:
            result[target] = index_name
    return result


def _build_match_prompt(targets: list, index_names: list) -> str:
    """构建语义匹配 prompt。"""
    names_text = "、".join(index_names)
    targets_text = "、".join(targets)
    return f"""以下是同花顺板块指数的标准名列表（含概念指数和行业指数）：

【指数标准名列表】
{names_text}

以下是需要映射的标的（来自市场叙事归纳和大V观点，可能是俗称、同义词或上下游叫法）：

【待映射标的】
{targets_text}

请判断每个标的是否与列表中某个指数指的是同一个板块/行业。
要求：
1. 每个标的最多选 1 个最接近的指数标准名，**必须从上面的列表中原样照抄，不得改写**；
2. 考虑同义词和俗称（例如「锂矿」可能对应「盐湖提锂」，「光模块」可能对应「共封装光学」）；
3. 标的是个股名、宏观事件或与任何板块都不相关时，填 null，不要硬凑；
4. 输出严格 JSON 对象，键为原标的，值为指数标准名或 null：
{{"锂矿": "盐湖提锂", "某个股名": null}}"""


def semantic_match_concepts(targets: list) -> dict:
    """批量语义匹配：标的 → 同花顺指数记录。

    targets: 待映射的主题名/观点标的列表
    返回: {target: {"ts_code": str, "name": str, "index_type": str}}，
          未匹配上的标的不在返回 dict 中（调用方回退字符串匹配）。
    """
    from ai import agent_tools  # 延迟导入

    targets = [t for t in dict.fromkeys(targets) if t]
    if not targets:
        return {}

    # 汇总概念 + 行业指数名单（带缓存，标注来源类型）
    frames = []
    for index_type, label in (("N", "concept"), ("I", "industry")):
        df = agent_tools._get_ths_index(index_type)
        if df is not None:
            df = df.copy()
            df["_index_type"] = label
            frames.append(df)
    if not frames:
        return {}

    import pandas as pd
    all_df = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["name"])
    name_to_record = {
        row["name"]: {"ts_code": row["ts_code"], "name": row["name"],
                      "index_type": row["_index_type"]}
        for _, row in all_df.iterrows()
    }
    index_names = sorted(name_to_record.keys())
    valid_names = set(index_names)

    print(f"[CONCEPT-MATCH] 指数名单 {len(index_names)} 个，待映射标的 {len(targets)} 个")

    # 分批映射
    validated = {}
    for i in range(0, len(targets), MAX_TARGETS_PER_CALL):
        batch = targets[i:i + MAX_TARGETS_PER_CALL]
        prompt = _build_match_prompt(batch, index_names)
        result = _call_deepseek_json(prompt)
        if result is None:
            print("[CONCEPT-MATCH] [WARN] 语义匹配调用失败，本批次跳过")
            continue
        validated.update(validate_matches(result, valid_names))

    matched = {t: name_to_record[name] for t, name in validated.items()}
    print(f"[CONCEPT-MATCH] 语义匹配成功 {len(matched)}/{len(targets)} 个标的")
    return matched
