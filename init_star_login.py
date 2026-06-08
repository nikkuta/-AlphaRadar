"""
AlphaRadar V1 — 知识星球冷启动登录工具
========================================
一次性辅助脚本：启动沙箱 Chrome 完成微信扫码登录，
将 Cookie 导出为 JSON 文件永久保存。

用法：
    python init_star_login.py

⚠️  运行后请在弹出的 Chrome 窗口中手动扫码登录，
    确认看到完整帖子列表后，回到终端按 Enter。
    Cookie 会导出到 cache/chrome_profile/cookies.json
"""

import sys
import json
from pathlib import Path

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(_PROJECT_ROOT / "alpha_radar_backend" / "src"))
sys.path.insert(0, str(_PROJECT_ROOT / "alpha_radar_backend" / "config"))

from settings import STAR_CIRCLE_URL

# ── 常量 ──────────────────────────────────────────────────────────────────────
CHROME_PROFILE_DIR = str(_PROJECT_ROOT / "cache" / "chrome_profile")
CHROME_LOCAL_PORT = 9222
COOKIE_JSON = _PROJECT_ROOT / "cache" / "chrome_profile" / "cookies.json"


def main():
    # 1) 导入 DrissionPage
    try:
        from DrissionPage import ChromiumPage, ChromiumOptions
    except ImportError:
        print("[FATAL] 缺少 DrissionPage，请执行：")
        print("  python -m pip install DrissionPage")
        sys.exit(1)

    # 2) 配置浏览器
    co = ChromiumOptions()
    co.set_user_data_path(CHROME_PROFILE_DIR)
    co.set_local_port(CHROME_LOCAL_PORT)
    co.set_browser_path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
    co.set_argument('--disable-infobars')
    co.set_argument('--disable-blink-features=AutomationControlled')
    co.set_argument('--no-sandbox')
    co.set_argument('--disable-gpu')
    co.set_argument('--lang=zh-CN')

    Path(CHROME_PROFILE_DIR).mkdir(parents=True, exist_ok=True)

    # 3) 启动浏览器
    print("[START] 正在启动虚拟 Chrome...")
    try:
        page = ChromiumPage(addr_or_opts=co)
    except Exception as e:
        print(f"[FATAL] Chrome 启动失败: {e}")
        print(f"  请确认端口 {CHROME_LOCAL_PORT} 未被占用：")
        print(f"  PowerShell: netstat -ano | findstr :{CHROME_LOCAL_PORT}")
        sys.exit(1)

    # 4) 访问知识星球
    print(f"[OPEN] 正在打开: {STAR_CIRCLE_URL}")
    page.get(STAR_CIRCLE_URL)
    page.wait(3)

    # 5) 醒目提示
    border = "★" * 60
    print(f"\n{border}")
    print(f"")
    print(f"  [冷启动授权] 虚拟浏览器已弹出！")
    print(f"")
    print(f"  请在弹出的 Chrome 窗口中，使用微信扫码登录知识星球。")
    print(f"  确保能看到完整的帖子列表后，切回当前终端按下【回车键】确认！")
    print(f"")
    print(f"{border}\n")

    # 6) 阻塞等待用户操作
    try:
        input("  >>> 登录完成后按 Enter 键继续... ")
    except (EOFError, KeyboardInterrupt):
        print("\n[ABORT] 用户中断，正在关闭浏览器...")
        page.quit()
        sys.exit(0)

    # 7) 验证登录结果
    page.wait(2)
    login_indicators = ['扫码登录', '微信扫码登录', '手机号登录', '请使用微信']
    still_locked = False
    for marker in login_indicators:
        try:
            el = page.ele(f'text:{marker}', timeout=2)
            if el:
                still_locked = True
                break
        except Exception:
            continue

    if still_locked:
        print("[WARN] 页面仍显示登录提示，可能扫码未完成。")
        print("  未保存 Cookie，请重新运行本脚本。")
        page.quit()
        sys.exit(1)

    # 8) 导出 Cookie 为 JSON（绕过 Chrome 不可靠的磁盘写入）
    print("[COOKIE] 正在导出登录 Cookie...")
    try:
        raw_cookies = page.cookies()
        # 筛选知识星球相关 Cookie
        zsxq_cookies = [
            {"name": c["name"], "value": c["value"], "domain": c.get("domain", "")}
            for c in raw_cookies
            if "zsxq" in c.get("domain", "") or "zsxq" in c.get("name", "").lower()
        ]
        # 也保留全量 Cookie 作为兜底
        all_cookies = [
            {"name": c["name"], "value": c["value"], "domain": c.get("domain", "")}
            for c in raw_cookies
        ]

        cookie_data = {
            "zsxq": zsxq_cookies,
            "all": all_cookies,
            "exported_at": __import__("datetime").datetime.now().isoformat(),
        }

        with open(COOKIE_JSON, "w", encoding="utf-8") as f:
            json.dump(cookie_data, f, ensure_ascii=False, indent=2)

        print(f"  [OK] Cookie 已导出: {COOKIE_JSON}")
        print(f"  [OK] ZSXQ Cookie: {len(zsxq_cookies)} 条 | 全量: {len(all_cookies)} 条")

    except Exception as e:
        print(f"[ERROR] Cookie 导出失败: {e}")
        page.quit()
        sys.exit(1)

    # 9) 关闭浏览器
    print("[DONE] 登录完成，关闭浏览器...")
    try:
        page.quit()
    except Exception:
        pass

    print("=" * 60)
    print("  [成功] 登录态已永久保存！")
    print(f"  Cookie 文件: {COOKIE_JSON}")
    print("  后续运行 star_scraper.py 或 pipeline.py 将自动加载。")
    print("=" * 60)


if __name__ == "__main__":
    main()
