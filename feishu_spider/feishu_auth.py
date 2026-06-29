"""
飞书新版 OAuth v2 授权工具
===========================
一次性运行，完成以下操作：
1. 在浏览器中打开飞书授权页面
2. 你点击"同意授权"后，从回调 URL 中获取授权码
3. 自动将授权码交换为 access_token + refresh_token
4. 写入 .env 文件，后续自动刷新无需再次授权

使用方法：
    python feishu_auth.py

前提：
    - .env 中已配置 FEISHU_APP_ID 和 FEISHU_APP_SECRET
    - 飞书后台 → 安全设置 → 已添加重定向 URL：http://localhost:8888/callback
"""

import os
import sys
import json
import webbrowser
import urllib.parse
import requests
from pathlib import Path

try:
    from dotenv import load_dotenv, set_key
except ImportError:
    print("[FAIL] 请先安装 python-dotenv: pip install python-dotenv")
    sys.exit(1)

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=ENV_PATH)

APP_ID = os.getenv("FEISHU_APP_ID", "")
APP_SECRET = os.getenv("FEISHU_APP_SECRET", "")
REDIRECT_URI = "http://localhost:8888/callback"

# 请求用户授权的 scope（消息读取 + 离线刷新）
SCOPES = [
    "im:message:readonly",
    "im:message.group_msg:get_as_user",
    "offline_access",
]

# 飞书 OAuth 端点（v1 兼容格式，与 im/v1/messages 接口匹配）
AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
APP_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/app_access_token/internal"
EXCHANGE_URL = "https://open.feishu.cn/open-apis/authen/v1/access_token"
REFRESH_URL = "https://open.feishu.cn/open-apis/authen/v1/refresh_access_token"


def _build_authorize_url() -> str:
    """构造飞书新版授权页面 URL"""
    scope_str = " ".join(SCOPES)
    params = {
        "client_id": APP_ID,
        "redirect_uri": REDIRECT_URI,
        "state": "feishu_essay_auth",
        "scope": scope_str,
    }
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"


def _get_app_token() -> str:
    """获取 app_access_token，用于 v1 接口鉴权。"""
    resp = requests.post(
        APP_TOKEN_URL,
        json={"app_id": APP_ID, "app_secret": APP_SECRET},
        timeout=15,
    )
    return resp.json().get("app_access_token", "")


def _exchange_token(code: str) -> dict:
    """用授权码换取 v1 格式的 access_token + refresh_token"""
    app_token = _get_app_token()
    if not app_token:
        return {"code": -1, "msg": "获取 app_access_token 失败"}
    payload = {
        "app_access_token": app_token,
        "grant_type": "authorization_code",
        "code": code,
    }
    resp = requests.post(EXCHANGE_URL, json=payload, timeout=15)
    return resp.json()


def _refresh_token(refresh_tok: str) -> dict:
    """用 refresh_token 刷新 access_token（v1 端点）"""
    app_token = _get_app_token()
    if not app_token:
        return {"code": -1, "msg": "获取 app_access_token 失败"}
    payload = {
        "app_access_token": app_token,
        "grant_type": "refresh_token",
        "refresh_token": refresh_tok,
    }
    resp = requests.post(REFRESH_URL, json=payload, timeout=15)
    return resp.json()


def _save_tokens_to_env(access_token: str, refresh_token: str):
    """将 token 写入 .env 文件"""
    # 使用 dotenv 的 set_key 安全写入
    set_key(str(ENV_PATH), "FEISHU_USER_ACCESS_TOKEN", access_token)
    set_key(str(ENV_PATH), "FEISHU_REFRESH_TOKEN", refresh_token)
    print(f"\n[OK] Token 已写入 {ENV_PATH}")


def _update_target_chat_id():
    """引导用户设置目标群聊 ID"""
    print("\n" + "=" * 56)
    print("  设置目标小作文群的 Chat ID")
    print("=" * 56)
    print("  请输入你要监控的群聊 ID（以 oc_ 开头）")
    print("  获取方式：群设置 → 群信息 → 群 ID")
    print("  直接回车跳过（保留当前值）\n")

    current = os.getenv("TARGET_CHAT_ID", "")
    new_id = input(f"  Chat ID [{current}]: ").strip()
    if new_id and new_id.startswith("oc_"):
        set_key(str(ENV_PATH), "TARGET_CHAT_ID", new_id)
        print(f"  [OK] TARGET_CHAT_ID 已更新为: {new_id}")
    elif new_id:
        print(f"  [WARN]  格式不对，需要以 oc_ 开头，已跳过")
    else:
        print(f"  ℹ️  保持当前值: {current}")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main():
    if not APP_ID or not APP_SECRET:
        print("[FAIL] 请先在 .env 中配置 FEISHU_APP_ID 和 FEISHU_APP_SECRET")
        sys.exit(1)

    print("=" * 60)
    print("  飞书新版 OAuth v2 授权工具")
    print("=" * 60)

    # 检查是否已有 refresh_token 可以直接刷新
    existing_refresh = os.getenv("FEISHU_REFRESH_TOKEN", "")
    if existing_refresh:
        print(f"\n  发现已有 refresh_token，尝试直接刷新...")
        result = _refresh_token(existing_refresh)
        if result.get("code") == 0:
            # v1 响应格式：token 在 data 字段内
            inner = result.get("data", {})
            access = inner.get("access_token", "")
            refresh = inner.get("refresh_token", existing_refresh)
            _save_tokens_to_env(access, refresh)
            print(f"  [OK] Token 刷新成功！有效期 {inner.get('expires_in', '?')}s")
            print(f"\n  现在可以运行 python main.py 拉取小作文了。")
            return
        else:
            print(f"  [WARN]  刷新失败: {result.get('msg', '未知错误')}")
            print(f"  将重新发起授权流程...\n")

    # 构造授权链接
    auth_url = _build_authorize_url()

    print(f"\n  即将打开飞书授权页面，请在页面中点击【同意授权】")
    print(f"  授权后浏览器会跳转到: {REDIRECT_URI}")
    print(f"\n  如果页面无法打开，请手动复制以下链接到浏览器：")
    print(f"  {auth_url}")

    print(f"\n  正在打开浏览器...")
    webbrowser.open(auth_url)

    # 获取授权码
    print(f"\n" + "—" * 60)
    print(f"  授权后，浏览器地址栏会变成类似这样：")
    print(f"  {REDIRECT_URI}?code=xxxxxxxx&state=feishu_essay_auth")
    print(f"")
    print(f"  请从地址栏复制 code= 后面的值（到 & 号之前）")
    print(f"  然后粘贴到下方：")
    print(f"  " + "—" * 56)

    code = input("\n  请粘贴授权码 (code): ").strip()
    if not code:
        print("  [FAIL] 未输入授权码，退出。")
        sys.exit(1)

    # 交换 token
    print(f"\n  正在用授权码换取 Token...")
    result = _exchange_token(code)

    if result.get("code") != 0:
        print(f"  [FAIL] 换取 Token 失败: {result.get('msg', '未知错误')}")
        print(f"  完整响应: {json.dumps(result, ensure_ascii=False, indent=2)}")
        sys.exit(1)

    # v1 响应格式：token 在 data 字段内
    inner = result.get("data", {})
    access_token = inner.get("access_token", "")
    refresh_token = result.get("refresh_token", inner.get("refresh_token", ""))
    expires_in = inner.get("expires_in", "?")
    refresh_expires = inner.get("refresh_token_expires_in", "?")

    print(f"\n  [OK] 授权成功！")
    print(f"     access_token 有效期:  {expires_in}s")
    print(f"     refresh_token 有效期: {refresh_expires}s（约 {int(refresh_expires) // 86400 if isinstance(refresh_expires, int) else '?'} 天）")

    # 写入 .env
    _save_tokens_to_env(access_token, refresh_token)

    # 设置目标群
    _update_target_chat_id()

    print(f"\n{'=' * 60}")
    print(f"  [DONE] 全部完成！现在可以运行 python main.py 拉取小作文了。")
    print(f"  refresh_token 有效期内无需再次授权，脚本会自动刷新。")
    print(f"{'=' * 60}\n")


if __name__ == "__main__":
    main()
