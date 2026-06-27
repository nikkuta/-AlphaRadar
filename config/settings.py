"""
AlphaRadar V1 — 全局配置模块
============================
通过 python-dotenv 安全读取 .env 文件中的敏感变量。
所有 API Token 一律从环境变量注入，严禁硬编码。

使用前请确保：
  1. 已将 .env.example 复制为同级目录下的 .env
  2. 已在 .env 中填入真实的 TUSHARE_TOKEN
"""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# ── 定位并加载 .env 文件 ──────────────────────────────────────────────────────
# .env 与本文件 (settings.py) 位于同一目录：config/
_ENV_PATH = Path(__file__).resolve().parent / ".env"

if not _ENV_PATH.exists():
    print(
        f"[FATAL] 未找到环境配置文件：{_ENV_PATH}\n"
        f"  → 请先将 .env.example 复制为 .env，并填入真实 Token。\n"
        f"  → 示例命令：copy .env.example .env"
    )
    sys.exit(1)

load_dotenv(dotenv_path=_ENV_PATH)


# ── 安全读取函数 ───────────────────────────────────────────────────────────────
def _require_env(key: str, hint: str = "") -> str:
    """
    从环境变量中读取必填项。
    若缺失或为空，立即抛出带明确提示的异常，杜绝"带病运行"。
    """
    value = os.getenv(key, "").strip()
    if not value:
        raise EnvironmentError(
            f"[配置缺失] 环境变量 '{key}' 未设置或为空。\n"
            f"  → 请在 config/.env 中填入有效值。\n"
            f"  → 提示：{hint}"
        )
    return value


# ── 对外暴露的配置常量 ──────────────────────────────────────────────────────────

# Tushare 官方 API Token（积分越高，可调用的接口越多）
TUSHARE_TOKEN: str = _require_env(
    "TUSHARE_TOKEN",
    hint="前往 https://tushare.pro/register?reg=7 注册并获取 Token",
)

# Tushare API 限流配置
# 积分与频次对照：2000积分=200次/分钟, 5000积分=500次/分钟
# 如升级积分，在 .env 中设置 TUSHARE_CALLS_PER_MINUTE=500
TUSHARE_CALLS_PER_MINUTE: int = int(os.getenv("TUSHARE_CALLS_PER_MINUTE", "200"))
TUSHARE_API_SLEEP: float = 60.0 / TUSHARE_CALLS_PER_MINUTE

# DeepSeek API Key（可选，AI 打分模块使用）
DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_BASE_URL: str = os.getenv(
    "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
).strip()
DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()

# DeepSeek Embedding 模型 (主线匹配用，可选)
# DeepSeek 官方暂未提供独立 embedding 模型，主线匹配会自动降级为关键词匹配。
# 如需启用 embedding，在 .env 中填入实际可用的模型名（如硅基流动的 BAAI/bge-large-zh-v1.5）。
DEEPSEEK_EMBEDDING_MODEL: str = os.getenv("DEEPSEEK_EMBEDDING_MODEL", "").strip()

# Embedding 专用 API 配置（独立于 DeepSeek Chat，可指向第三方 embedding 服务）
# 默认复用 DeepSeek 的 Key 和 URL，接入硅基流动等第三方服务时单独配置。
EMBEDDING_API_KEY: str = os.getenv("EMBEDDING_API_KEY", DEEPSEEK_API_KEY).strip()
EMBEDDING_BASE_URL: str = os.getenv(
    "EMBEDDING_BASE_URL", DEEPSEEK_BASE_URL
).strip()

# Qwen 多模态 API（可选，AI 视觉图形评分模块使用）
# 获取地址：https://bailian.console.aliyun.com/ → 模型广场 → 开通 Qwen-VL
# 新用户有 100 万 Token 免费额度（调试够用）
QWEN_API_KEY: str = os.getenv("QWEN_API_KEY", "").strip()
QWEN_BASE_URL: str = os.getenv(
    "QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
).strip()
QWEN_VL_MODEL: str = os.getenv("QWEN_VL_MODEL", "qwen3.7-plus").strip()

# Kimi 多模态 API（Qwen-VL 超时/失败时的 fallback）
# 获取地址：https://platform.moonshot.cn/
KIMI_API_KEY: str = os.getenv("KIMI_API_KEY", "").strip()
KIMI_BASE_URL: str = os.getenv(
    "KIMI_BASE_URL", "https://api.moonshot.cn/v1"
).strip()
KIMI_VL_MODEL: str = os.getenv("KIMI_VL_MODEL", "kimi-k2.6").strip()

# Supabase 云数据库配置（阶段三：数据同步 + 前端读取）
SUPABASE_URL: str = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_KEY: str = os.getenv("SUPABASE_KEY", "").strip()

# 管线完成通知：飞书自定义机器人 webhook URL（可选）
# 获取方式：飞书群设置 → 添加自定义机器人 → 复制 webhook 地址
FEISHU_WEBHOOK_URL: str = os.getenv("FEISHU_WEBHOOK_URL", "").strip()

# 本地数据保留起始日期（影响 cache、SQLite、指标计算窗口）
# 2024-05-01 起保留，覆盖 2024-09-24 大行情及之后走势
LOCAL_DATA_START_DATE: str = "20240501"

# ── 路径配置 ────────────────────────────────────────────────────────────────────

# 项目根目录
BACKEND_ROOT: Path = Path(__file__).resolve().parent.parent

# 本地 CSV 缓存目录
CACHE_DIR: Path = BACKEND_ROOT / "cache"

# 确保缓存目录存在
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 新闻/情绪缓存目录
NEWS_CACHE_DIR: Path = CACHE_DIR / "news"
NEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 飞书爬虫目录（feishu_spider/ 自包含模块，凭证在 feishu_spider/.env 中）
FEISHU_SPIDER_DIR: Path = BACKEND_ROOT / "feishu_spider"

# ── 雪球大V动态抓取配置（V2.3 — JSON 用户清单）──────────────────────────────────
# Cookie 字符串：从浏览器登录 xueqiu.com 后复制，page≥2 需要登录态
XUEQIU_COOKIE_STR: str = os.getenv("XUEQIU_COOKIE_STR", "").strip()
# 每用户默认抓取条数（JSON 中未指定 fetch_limit 时的兜底）
XUEQIU_FETCH_LIMIT: int = int(os.getenv("XUEQIU_FETCH_LIMIT", "10"))
# 默认回看天数（JSON 中未指定 lookback_days 时的兜底）
XUEQIU_LOOKBACK_DAYS: int = int(os.getenv("XUEQIU_LOOKBACK_DAYS", "3"))

# ── 从 xueqiu_users.json 加载用户配置 ──────────────────────────────────────────
XUEQIU_USERS_FILE: Path = Path(__file__).resolve().parent / "xueqiu_users.json"


def _load_xueqiu_users() -> list[dict]:
    """从 JSON 文件加载大V配置，失败则回退到 .env 旧格式。"""
    if not XUEQIU_USERS_FILE.exists():
        print("[WARN] xueqiu_users.json 不存在，回退到 .env 配置")
        return _fallback_xueqiu_from_env()

    try:
        import json as _json
        with open(XUEQIU_USERS_FILE, "r", encoding="utf-8") as f:
            users = _json.load(f)
        if not isinstance(users, list) or not users:
            print("[WARN] xueqiu_users.json 格式错误或为空，回退到 .env")
            return _fallback_xueqiu_from_env()
        # 校验必要字段 + 填充默认值
        for u in users:
            if "user_id" not in u:
                print(f"[WARN] xueqiu_users.json 缺少 user_id，回退到 .env")
                return _fallback_xueqiu_from_env()
            u.setdefault("fetch_limit", XUEQIU_FETCH_LIMIT)
            u.setdefault("lookback_days", XUEQIU_LOOKBACK_DAYS)
        return users
    except (ValueError, TypeError) as e:
        print(f"[WARN] xueqiu_users.json 解析失败: {e}，回退到 .env")
        return _fallback_xueqiu_from_env()


def _fallback_xueqiu_from_env() -> list[dict]:
    """从 .env 旧格式构造用户配置列表（向后兼容）。"""
    _raw_ids = os.getenv("XUEQIU_USER_IDS", "").strip()
    _raw_config = os.getenv("XUEQIU_USER_CONFIG", "").strip()

    ids = [uid.strip() for uid in _raw_ids.split(",") if uid.strip()]
    config: dict[str, int] = {}
    for part in _raw_config.split(","):
        if ":" not in part:
            continue
        uid, limit_str = part.split(":", 1)
        try:
            config[uid.strip()] = int(limit_str.strip())
        except ValueError:
            pass

    return [
        {
            "user_id": uid,
            "name": "",
            "fetch_limit": config.get(uid, XUEQIU_FETCH_LIMIT),
            "lookback_days": XUEQIU_LOOKBACK_DAYS,
        }
        for uid in ids
    ]


XUEQIU_USERS: list[dict] = _load_xueqiu_users()
# 向下兼容：导出旧格式供已有代码使用
XUEQIU_USER_IDS: list[str] = [u["user_id"] for u in XUEQIU_USERS]
XUEQIU_USER_CONFIG: dict[str, int] = {u["user_id"]: u["fetch_limit"] for u in XUEQIU_USERS}
XUEQIU_USER_LOOKBACK: dict[str, int] = {u["user_id"]: u["lookback_days"] for u in XUEQIU_USERS}
