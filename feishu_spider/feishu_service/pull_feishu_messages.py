"""
飞书群聊小作文拉取服务（新版 User Token + 自动刷新）
=====================================================
以杨总个人飞书身份，直接读取小作文群聊消息。
支持 refresh_token 自动续期，无需反复手动授权。

首次使用：
    1. 运行 python feishu_auth.py 完成一次授权
    2. 之后运行 python main.py 即可自动拉取

依赖：
    pip install requests python-dotenv
"""

import os
import re
import json
import requests
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    from dotenv import load_dotenv, set_key
except ImportError:
    def load_dotenv(dotenv_path=None):
        path = dotenv_path or Path(__file__).resolve().parent.parent / ".env"
        if not Path(path).exists():
            return
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, _, value = line.partition("=")
                    key = key.strip()
                    value = value.strip().strip("'\"")
                    if key and key not in os.environ:
                        os.environ[key] = value

    def set_key(dotenv_path, key, value):
        """简易 set_key 降级"""
        lines = []
        found = False
        if Path(dotenv_path).exists():
            with open(dotenv_path, encoding="utf-8") as f:
                for line in f:
                    stripped = line.strip()
                    if stripped.startswith(f"{key}=") or stripped.startswith(f'{key} ='):
                        lines.append(f'{key}="{value}"\n')
                        found = True
                    else:
                        lines.append(line)
        if not found:
            lines.append(f'\n{key}="{value}"\n')
        with open(dotenv_path, "w", encoding="utf-8") as f:
            f.writelines(lines)

# ---------------------------------------------------------------------------
# 环境初始化
# ---------------------------------------------------------------------------
_env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=_env_path)

FEISHU_APP_ID: str = os.getenv("FEISHU_APP_ID", "")
FEISHU_APP_SECRET: str = os.getenv("FEISHU_APP_SECRET", "")
TARGET_CHAT_ID: str = os.getenv("TARGET_CHAT_ID", "")

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
FEISHU_API_URL = "https://open.feishu.cn/open-apis/im/v1/messages"
FEISHU_APP_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/app_access_token/internal"
FEISHU_REFRESH_URL = "https://open.feishu.cn/open-apis/authen/v1/refresh_access_token"
TOKEN_EXPIRED_CODE = 99914014
PAGE_SIZE = 50                 # 飞书 API 单页上限（硬限制）
MAX_PAGES = 10                # 分页安全阀（50×10=500 条，覆盖一天消息量）
PAGE_DELAY = 0.3              # 翻页间隔（秒），避免触发频率风控
REQUEST_TIMEOUT = 15         # HTTP 请求超时（秒）

_BJT = timezone(timedelta(hours=8))


# ---------------------------------------------------------------------------
# Token 自动刷新
# ---------------------------------------------------------------------------

def _get_app_access_token() -> str:
    """获取临时的 app_access_token，用于 v1 Token 刷新。"""
    try:
        resp = requests.post(
            FEISHU_APP_TOKEN_URL,
            json={"app_id": FEISHU_APP_ID, "app_secret": FEISHU_APP_SECRET},
            timeout=REQUEST_TIMEOUT,
        )
        return resp.json().get("app_access_token", "")
    except Exception:
        return ""


def _refresh_user_token() -> str:
    """
    用 refresh_token 自动刷新一枚有效的 user_access_token（v1 端点）。
    刷新成功后自动写回 .env，下次运行无需再次授权。

    Returns:
        有效的 user_access_token；失败返回空字符串。
    """
    refresh_tok = os.getenv("FEISHU_REFRESH_TOKEN", "").strip().strip("'\"")
    if not refresh_tok:
        return ""

    if not FEISHU_APP_ID or not FEISHU_APP_SECRET:
        return ""

    # 先获取 app_access_token
    app_token = _get_app_access_token()
    if not app_token:
        print("[飞书服务] [WARN] 获取 app_access_token 失败")
        return ""

    try:
        resp = requests.post(
            FEISHU_REFRESH_URL,
            json={
                "app_access_token": app_token,
                "grant_type": "refresh_token",
                "refresh_token": refresh_tok,
            },
            timeout=REQUEST_TIMEOUT,
        )
        data = resp.json()
    except Exception as e:
        print(f"[飞书服务] [WARN] Token 刷新网络异常：{e}")
        return ""

    if data.get("code") != 0:
        print(f"[飞书服务] [WARN] Token 刷新失败：{data.get('msg', '未知错误')}")
        return ""

    # v1 响应包裹在 data 中
    inner = data.get("data", {})
    new_access = inner.get("access_token", "")
    new_refresh = inner.get("refresh_token", refresh_tok)
    expires = inner.get("expires_in", "?")

    if new_access:
        # 写回 .env
        set_key(str(_env_path), "FEISHU_USER_ACCESS_TOKEN", new_access)
        if new_refresh != refresh_tok:
            set_key(str(_env_path), "FEISHU_REFRESH_TOKEN", new_refresh)
        # 同步更新运行时环境变量
        os.environ["FEISHU_USER_ACCESS_TOKEN"] = new_access
        os.environ["FEISHU_REFRESH_TOKEN"] = new_refresh
        print(f"[飞书服务] [OK]  User Token 自动刷新成功（有效期 {expires}s）")
        return new_access

    return ""


def _get_access_token() -> str:
    """
    获取可用的 user_access_token：
    1. 先尝试读取 .env 中的现有 token
    2. 若为空，自动用 refresh_token 刷新
    """
    token = os.getenv("FEISHU_USER_ACCESS_TOKEN", "").strip().strip("'\"")
    if token:
        return token

    # 没有 token，尝试刷新
    print("[飞书服务] ℹ️  User Token 为空，尝试自动刷新...")
    return _refresh_user_token()


# ---------------------------------------------------------------------------
# 内容解析
# ---------------------------------------------------------------------------

def _parse_feishu_text(raw_content: str) -> str:
    """解析飞书 text 消息的双重转义 JSON content。"""
    if not raw_content:
        return ""
    try:
        inner = json.loads(raw_content)
        if isinstance(inner, dict):
            text = inner.get("text", "")
            if text:
                return text.strip()
        if isinstance(inner, str):
            try:
                inner2 = json.loads(inner)
                if isinstance(inner2, dict):
                    return inner2.get("text", inner).strip()
            except (json.JSONDecodeError, TypeError):
                return inner.strip()
        return str(inner).strip()
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    match = re.search(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_content)
    if match:
        captured = match.group(1)
        try:
            return json.loads(f'"{captured}"').strip()
        except (json.JSONDecodeError, ValueError):
            return captured.replace("\\n", "\n").replace('\\"', '"').strip()

    return raw_content.strip()


def _parse_feishu_post(raw_content: str) -> str:
    """
    解析飞书 post（富文本）消息。
    支持带语言包裹（zh_cn）和直接结构（body.content）两种格式。
    """
    if not raw_content:
        return ""
    try:
        data = json.loads(raw_content)
        if not isinstance(data, dict):
            return ""

        post = data.get("zh_cn") or data.get("en_us") or data.get("ja_jp")
        if not post and "content" in data:
            post = data
        if not post:
            return ""

        parts: list[str] = []
        title = post.get("title", "")
        if title:
            parts.append(title)

        for line in post.get("content", []):
            line_parts: list[str] = []
            for element in line:
                tag = element.get("tag", "")
                if tag == "text":
                    line_parts.append(element.get("text", ""))
                elif tag == "at":
                    name = element.get("user_name", "")
                    if name:
                        line_parts.append(f"@{name}")
                elif tag == "a":
                    href_text = element.get("text", "") or element.get("href", "")
                    if href_text:
                        line_parts.append(href_text)
            line_text = "".join(line_parts).strip()
            if line_text:
                parts.append(line_text)

        return "\n".join(parts).strip()
    except (json.JSONDecodeError, TypeError, ValueError, AttributeError):
        return ""


def _strip_control_chars(text: str) -> str:
    """剔除不可见控制字符，合并多余空白。"""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    return text.strip()


def _format_timestamp(ms_timestamp: str | int | None) -> str:
    """毫秒级时间戳 → 北京时间 YYYY-MM-DD HH:mm:ss"""
    if ms_timestamp is None:
        return "未知时间"
    try:
        ts_int = int(ms_timestamp)
        dt = datetime.fromtimestamp(ts_int / 1000, tz=_BJT)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OSError, OverflowError):
        return "未知时间"


def _print_token_expired_warning():
    """大字打印 Token 过期提示。"""
    border = "=" * 66
    print(f"\n{border}")
    print("【提示】您的 User Token 已过期且 refresh_token 也失效了，")
    print("        请重新运行 python feishu_auth.py 完成一次授权！")
    print(f"{border}\n")


# ---------------------------------------------------------------------------
# 对外公开函数
# ---------------------------------------------------------------------------

def fetch_latest_essays() -> list[dict]:
    """
    以杨总个人身份，拉取飞书小作文群聊中的最新文本消息。
    支持 text 和 post（富文本）两种消息类型。
    自动翻页：通过 has_more + page_token 逐页读取，上限 {MAX_PAGES} 页。

    Returns:
        list[dict]：每个元素形如 {"time": "YYYY-MM-DD HH:mm:ss", "content": "纯文本"}
    """
    if not TARGET_CHAT_ID:
        print("[飞书服务] [FAIL] TARGET_CHAT_ID 未配置，请检查 backend/.env")
        return []

    # 获取可用 token（自动刷新）
    access_token = _get_access_token()
    if not access_token:
        print("[飞书服务] [FAIL] 无可用 Token，请先运行 python feishu_auth.py 完成授权。")
        return []

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=utf-8",
    }

    # ── 内部函数：请求单页（含 Token 过期自动刷新） ──────────────────────
    def _request_page(page_token=None):
        nonlocal access_token, headers

        _params = {
            "container_id_type": "chat",
            "container_id": TARGET_CHAT_ID,
            "page_size": PAGE_SIZE,
            "sort_type": "ByCreateTimeDesc",
        }
        if page_token:
            _params["page_token"] = page_token

        resp = None
        data = None

        # ── HTTP 请求（含网络异常处理） ──
        try:
            resp = requests.get(
                FEISHU_API_URL,
                headers=headers,
                params=_params,
                timeout=REQUEST_TIMEOUT,
            )
        except requests.exceptions.Timeout:
            print(f"[飞书服务] [FAIL] 请求超时（>{REQUEST_TIMEOUT}s）")
            return None
        except requests.exceptions.ConnectionError as e:
            print(f"[飞书服务] [FAIL] 网络连接失败：{e}")
            return None
        except requests.exceptions.RequestException as e:
            print(f"[飞书服务] [FAIL] 请求异常：{e}")
            return None

        # ── JSON 解析 ──
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError):
            print(f"[飞书服务] [FAIL] HTTP {resp.status_code}，响应非 JSON：{resp.text[:300]}")
            return None

        # ── Token 过期自动刷新重试一次 ──
        err_code = data.get("code", -1)
        if err_code == TOKEN_EXPIRED_CODE or resp.status_code == 401:
            print("[飞书服务] ℹ️  Token 已过期，尝试刷新...")
            new_token = _refresh_user_token()
            if new_token:
                access_token = new_token
                headers["Authorization"] = f"Bearer {new_token}"
                try:
                    resp = requests.get(
                        FEISHU_API_URL, headers=headers, params=_params, timeout=REQUEST_TIMEOUT
                    )
                    data = resp.json()
                except Exception as e:
                    print(f"[飞书服务] [FAIL] 重试失败：{e}")
                    return None
            else:
                _print_token_expired_warning()
                return None

        # ── HTTP 状态码检查 ──
        if resp.status_code != 200:
            err_code = data.get("code", -1)
            if err_code == TOKEN_EXPIRED_CODE:
                _print_token_expired_warning()
            else:
                print(f"[飞书服务] [FAIL] HTTP {resp.status_code} · code={err_code}, msg={data.get('msg', '未知错误')}")
            return None

        # ── 业务错误码检查 ──
        code = data.get("code", -1)
        if code != 0:
            if code == TOKEN_EXPIRED_CODE:
                _print_token_expired_warning()
            else:
                print(f"[飞书服务] [FAIL] API 业务错误：code={code}, msg={data.get('msg', '未知错误')}")
            return None

        return data
    # ── end _request_page ────────────────────────────────────────────────

    # ── 分页循环 ────────────────────────────────────────────────────────────
    essays: list[dict] = []
    page_token = None
    page_count = 0

    while page_count < MAX_PAGES:
        page_count += 1

        data = _request_page(page_token)
        if data is None:
            break

        items = data.get("data", {}).get("items", [])
        if not items:
            if page_count == 1:
                print("[飞书服务] ℹ️  群聊暂无消息记录。")
            break

        for item in items:
            msg_type = item.get("msg_type", "")

            # 只处理 text 和 post（富文本）类型
            if msg_type not in ("text", "post"):
                continue

            # 提取消息内容（小作文群消息来自第三方机器人，不过滤 sender_type）
            sender = item.get("sender", {})

            raw_content = item.get("content", "")
            # 飞书 post 消息的实际内容可能在 body.content 中
            if not raw_content:
                body = item.get("body", {})
                if isinstance(body, dict):
                    body_content = body.get("content", "")
                    if body_content:
                        raw_content = json.dumps(body_content) if isinstance(body_content, dict) else str(body_content)

            if msg_type == "text":
                text = _parse_feishu_text(raw_content)
            else:
                text = _parse_feishu_post(raw_content)

            text = _strip_control_chars(text)

            if not text:
                continue

            formatted_time = _format_timestamp(item.get("create_time"))
            essays.append({
                "time": formatted_time,
                "content": text,
            })

        # ── 翻页检查 ──
        has_more = data.get("data", {}).get("has_more", False)
        page_token = data.get("data", {}).get("page_token", "")

        if not has_more or not page_token:
            break

        if page_count < MAX_PAGES:
            time.sleep(PAGE_DELAY)

    if page_count > 1:
        print(f"[飞书服务] [OK] 分页完成，共 {page_count} 页、{len(essays)} 条消息")

    return essays


# ---------------------------------------------------------------------------
# 直接运行测试
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    print("[飞书服务] 独立测试模式启动（User Token + 自动刷新）...\n")
    results = fetch_latest_essays()
    print(f"\n共获取到 {len(results)} 条小作文：\n")
    for i, essay in enumerate(results, 1):
        print(f"  [{i}] {essay['time']}")
        preview = essay["content"][:150]
        if len(essay["content"]) > 150:
            preview += "..."
        print(f"      {preview}\n")
