"""
AlphaRadar V1 — 知识星球纯文本爬虫 (V2)
==========================================
使用 DrissionPage (ChromiumPage) 接管本地 Chrome 浏览器，
盘后低频、安全地抓取知识星球指定圈子的当日纯文本小作文。

技术栈:
    Python 3.12 + DrissionPage 4.x (ChromiumPage)

安全红线:
    - 强制使用项目内 cache/chrome_profile 目录（不碰系统默认 Chrome）
    - 预留 9222 端口接管，防止端口冲突
    - 坚决不碰、不下载任何 PDF / 图片 / 链接附件
    - 仅提取纯文本小作文字符串

依赖:
    pip install DrissionPage

前置条件:
    1. 本地已安装 Chrome / Edge 浏览器
    2. .env 中已配置 STAR_CIRCLE_URL
    3. 首次运行需在弹出的浏览器中手动扫码登录（之后 Cookie 自动保持）

用法:
    python star_scraper.py                  # 抓取今天的帖子（自动去重存入全量存储）
    python star_scraper.py 20260607         # 抓取指定日期的帖子
    python star_scraper.py --since 24       # 时间窗模式: 回溯24h（昨天5PM→今天5PM）
    python star_scraper.py --since 48       # 时间窗模式: 回溯48h

接口:
    scrape_today_posts(target_date: str, since_dt: datetime | None) -> list[dict]
        输入 'YYYYMMDD'，返回帖子字典列表（含 content / datetime / content_hash）。
    scrape_since(hours_back: int = 24) -> list[dict]
        时间窗便捷接口，自动去重合并到全量存储 star_posts_all.json。
"""

import sys
import json
import re
import time
import hashlib
from pathlib import Path
from datetime import datetime, timedelta

# ── 路径设置 ──────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "src")
_CONFIG_DIR = str(_PROJECT_ROOT / "alpha_radar_backend" / "config")
for _p in [_SRC_DIR, _CONFIG_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from settings import STAR_CIRCLE_URL, NEWS_CACHE_DIR  # noqa: E402

# ── 常量 ──────────────────────────────────────────────────────────────────────
MAX_SCROLL_TIMES = 20          # 最大滚动次数（防止无限滚动）
SCROLL_WAIT_SEC = 1.5          # 每次滚动后等待秒数
PAGE_LOAD_TIMEOUT = 30         # 页面加载超时秒数
LOGIN_DETECT_TIMEOUT = 5       # 登录态检测等待秒数
MIN_POST_LENGTH = 15           # 帖子最小有效长度（过滤导航/广告碎片）
MAX_POST_LENGTH = 2000         # 单帖截断上限
CHROME_LOCAL_PORT = 9222       # 预留接管端口

# Chrome 用户数据目录 —— 死锁在项目内，绝不使用系统默认路径
CHROME_PROFILE_DIR = str(_PROJECT_ROOT / "cache" / "chrome_profile")
COOKIE_JSON = _PROJECT_ROOT / "cache" / "chrome_profile" / "cookies.json"
ALL_POSTS_FILE = NEWS_CACHE_DIR / "star_posts_all.json"

# 帖子尾部需要清除的 UI 噪声行（匹配整行）
_TAIL_NOISE_LINES = {
    '展开全部', '收起', '文字观点', '查看详情', '芒果',
    '为我总结', '...', '展开全文',
}


# ═══════════════════════════════════════════════════════════════════════════════
#  浏览器生命周期管理
# ═══════════════════════════════════════════════════════════════════════════════

def _load_cookies_from_json(page) -> bool:
    """从 JSON 文件加载 Cookie 并注入浏览器。

    返回 True 表示加载成功，False 表示无可用 Cookie。
    """
    if not COOKIE_JSON.exists():
        return False
    try:
        with open(COOKIE_JSON, "r", encoding="utf-8") as f:
            data = json.load(f)
        # 优先用全量 Cookie，只有 0 条时才用 ZSXQ 子集
        cookies = data.get("all", []) or data.get("zsxq", [])
        if not cookies:
            print("  [COOKIE] cookies.json 存在但无有效 Cookie")
            return False
        # 注入 Cookie 到当前页面
        for c in cookies:
            try:
                page.set.cookies(c)
            except Exception:
                pass
        print(f"  [COOKIE] 已注入 {len(cookies)} 条 Cookie（来自 {COOKIE_JSON}）")
        return True
    except Exception as e:
        print(f"  [WARN] Cookie JSON 加载失败: {e}")
        return False


def _create_browser() -> "ChromiumPage":
    """创建 DrissionPage 浏览器实例。

    - 用户数据目录: cache/chrome_profile（项目内）
    - 本地端口: 9222
    - 防检测参数: 禁用自动化标记、禁用信息栏
    """
    try:
        from DrissionPage import ChromiumPage, ChromiumOptions
    except ImportError:
        print("[FATAL] 缺少 DrissionPage 库")
        print("  请执行: python -m pip install DrissionPage")
        return None

    co = ChromiumOptions()

    # ── 死锁本地配置目录 ──
    co.set_user_data_path(CHROME_PROFILE_DIR)
    co.set_local_port(CHROME_LOCAL_PORT)
    co.set_browser_path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')

    # ── 防检测 + 稳定参数 ──
    co.set_argument('--disable-infobars')            # 隐藏 "Chrome 正受自动化测试" 横幅
    co.set_argument('--disable-blink-features=AutomationControlled')  # 去掉 navigator.webdriver 标记
    co.set_argument('--no-sandbox')                  # 兼容 Windows
    co.set_argument('--disable-gpu')                 # 关闭 GPU 加速（服务器友好）
    co.set_argument('--disable-extensions')          # 关闭插件（防干扰）
    co.set_argument('--lang=zh-CN')                  # 强制中文

    # 确保用户数据目录存在
    Path(CHROME_PROFILE_DIR).mkdir(parents=True, exist_ok=True)

    try:
        page = ChromiumPage(addr_or_opts=co)
        print(f"[OK] Chrome 启动成功 (port={CHROME_LOCAL_PORT}, profile={CHROME_PROFILE_DIR})")
        return page
    except Exception as e:
        print(f"[FATAL] Chrome 启动失败: {e}")
        print("  排查清单:")
        print("    1. 确认已安装 Chrome 或 Edge 浏览器")
        print(f"    2. 确认端口 {CHROME_LOCAL_PORT} 未被占用:")
        print(f"       PowerShell: netstat -ano | findstr :{CHROME_LOCAL_PORT}")
        print("    3. 若有残留进程，关闭后重试")
        return None


# ═══════════════════════════════════════════════════════════════════════════════
#  登录态检测与冷启动授权
# ═══════════════════════════════════════════════════════════════════════════════

# 知识星球登录页特征关键词 / 选择器
_LOGIN_MARKERS_TEXT = [
    '扫码登录', '微信扫码登录', '手机号登录',
    '请使用微信', '扫描二维码', '微信扫一扫',
]
_LOGIN_MARKERS_CSS = [
    '.login-container', '.qrcode', '#login_qrcode',
    'img[class*="qrcode"]', 'div[class*="login"]',
    'input[placeholder*="手机"]', 'input[type="tel"]',
]


def _check_login_required(page) -> bool:
    """检测页面是否需要登录。

    通过文本特征 + CSS 选择器双重判定。
    返回 True 表示需要登录。
    """
    # 1) URL 特征
    if 'login' in page.url.lower() or 'auth' in page.url.lower():
        return True

    # 2) 文本关键词检测
    for marker in _LOGIN_MARKERS_TEXT:
        try:
            el = page.ele(f'text:{marker}', timeout=1)
            if el:
                return True
        except Exception:
            continue

    # 3) CSS 选择器检测（二维码 / 登录表单）
    for sel in _LOGIN_MARKERS_CSS:
        try:
            el = page.ele(sel, timeout=1)
            if el:
                return True
        except Exception:
            continue

    return False


def _prompt_manual_login() -> None:
    """打印醒目的人工授权提示。"""
    border = "!" * 60
    print(f"\n{border}")
    print(f"")
    print(f"  [需要人工授权] 知识星球登录态已失效或首次运行!")
    print(f"")
    print(f"  操作步骤:")
    print(f"    1. 在弹出的 Chrome 浏览器中手动完成微信扫码登录")
    print(f"    2. 登录成功进入圈子后，不要关闭浏览器")
    print(f"    3. 回到终端按 Enter 键继续")
    print(f"")
    print(f"{border}\n")


def _ensure_login(page) -> bool:
    """确保登录态。如果需要登录，提示用户手动操作。

    返回 True 表示已登录可继续，False 表示放弃。
    """
    # 等待页面初步加载
    try:
        page.wait.load_start(timeout=PAGE_LOAD_TIMEOUT)
    except Exception:
        pass

    page.wait(3)  # 额外等待 JS 渲染

    # 首次检测
    if not _check_login_required(page):
        print("[OK] 登录态有效")
        return True

    # 需要登录
    _prompt_manual_login()

    try:
        input("  >>> 登录完成后按 Enter 继续... ")
    except (EOFError, KeyboardInterrupt):
        print("\n[ABORT] 用户中断")
        return False

    # 二次检测
    page.wait(2)
    if _check_login_required(page):
        print("[FAIL] 登录似乎未完成，页面仍处于登录状态")
        print("  请重新运行脚本，确保在浏览器中完成微信扫码。")
        return False

    print("[OK] 登录成功，Cookie 已保存到 chrome_profile")
    return True


# ═══════════════════════════════════════════════════════════════════════════════
#  数据提取 —— 死守纯文本（body.text → 日期锚点切块）
# ═══════════════════════════════════════════════════════════════════════════════


def _expand_all_posts(page) -> None:
    """模拟真人点击展开按钮，加载完整内容。"""
    expand_selectors = [
        'text:查看全部',
        'text:展开全文',
        'text:展开',
        'a[class*="more"]',
        'span[class*="more"]',
        'button[class*="expand"]',
    ]
    for sel in expand_selectors:
        try:
            btns = page.eles(sel, timeout=2)
            if not btns:
                continue
            for btn in btns:
                try:
                    btn.click()
                    time.sleep(0.5)  # 模拟人类节奏
                except Exception:
                    pass
            print(f"  [OK] 已点击 '{sel}' ({len(btns)} 处)")
        except Exception:
            continue


def _scroll_to_load(page) -> int:
    """向下滚动加载历史帖子，返回实际滚动次数。"""
    scroll_count = 0
    for i in range(MAX_SCROLL_TIMES):
        prev_height = page.run_js('return document.body.scrollHeight')
        page.scroll.down(600)
        time.sleep(SCROLL_WAIT_SEC)
        scroll_count += 1

        new_height = page.run_js('return document.body.scrollHeight')
        # 页面高度不再增长 → 已到底部
        if new_height <= prev_height + 50:
            break

    if scroll_count > 0:
        print(f"  [OK] 已滚动 {scroll_count} 次加载更多内容")
    return scroll_count


def _clean_post(text: str) -> str:
    """清洗帖子尾部 UI 噪声：删除末尾的展开/收起/查看详情等 UI 行。"""
    lines = text.split('\n')
    # 从尾部倒序删除噪声行
    while lines and lines[-1].strip() in _TAIL_NOISE_LINES:
        lines.pop()
    result = '\n'.join(lines).strip()
    return result


def _parse_post_datetime(date_line: str) -> datetime | None:
    """从日期行解析完整时间戳。支持 '2026-06-07 20:11' 等格式。"""
    m = re.search(r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})', date_line)
    if m:
        try:
            return datetime.strptime(m.group(1), '%Y-%m-%d %H:%M')
        except ValueError:
            pass
    # 也支持 "6月7日" + 时间
    m = re.search(r'(\d{1,2})月(\d{1,2})日?\s*(\d{1,2}:\d{2})?', date_line)
    if m:
        try:
            now = datetime.now()
            month, day = int(m.group(1)), int(m.group(2))
            hour, minute = 0, 0
            if m.group(3):
                h, mi = m.group(3).split(':')
                hour, minute = int(h), int(mi)
            return datetime(now.year, month, day, hour, minute)
        except (ValueError, AttributeError):
            pass
    return None


def _make_post_dict(text: str, dt: datetime | None) -> dict:
    """清洗文本并生成带哈希的帖子字典。"""
    content = _clean_post(text)
    content_hash = hashlib.md5(content.encode('utf-8')).hexdigest()
    return {
        "content": content,
        "datetime": dt.strftime("%Y-%m-%d %H:%M") if dt else "",
        "content_hash": content_hash,
    }


def _extract_post_texts(page, target_date: str, since_dt: datetime | None = None) -> list[dict]:
    """暴力全文提取：拿 body 全文 → 日期锚点切块 → 清洗 → 时间窗过滤 → 去重。

    不依赖任何 CSS 选择器，直接对浏览器渲染文本按日期标记切分。
    返回 list[dict]，每个 dict 含 content / datetime / content_hash。
    """
    posts_found: list[dict] = []
    seen_hashes: set[str] = set()

    # 1) 直接暴力获取整个 body 的可视文本
    print("  [BODY] 暴力提取 body 全文...")
    try:
        full_text = page.ele('tag:body').text
    except Exception:
        full_text = ""

    if not full_text:
        print("  [WARN] body 全文为空")
        return posts_found

    print(f"  [BODY] 全文长度: {len(full_text)} 字符")

    # 2) 日期锚点正则：匹配 ZSXQ 各种时间格式的行
    #    如: "6月7日" "今天 14:30" "昨天" "2026/6/7" "X分钟前"
    date_line_re = re.compile(
        r'^(?:\d{4}[\-/\d\s:]+'           # 2026-06-07 / 2026/6/7
        r'|\d{1,2}[月\-/.\s]\d{1,2}[日号]?'  # 6月7日 / 6-7 / 6.7
        r'|今天|昨天|前天'                      # 今天/昨天/前天
        r'|\d+\s*(?:分钟前|小时前|天前)'         # X分钟前/小时前/天前
        r'|昨天\s*\d{1,2}:\d{2})'             # 昨天 14:30
    )

    # 3) 按行分析：找到日期行位置，按日期行切块
    lines = full_text.split('\n')
    date_indices = []  # 日期行所在的行号
    for i, line in enumerate(lines):
        if date_line_re.match(line.strip()):
            date_indices.append(i)

    print(f"  [DATE] 找到 {len(date_indices)} 个日期行")

    if not date_indices:
        # 没有日期标记，回退：按长度过滤整个文本
        print("  [DATE] 无日期锚点，整体保留全文...")
        text = full_text.strip()
        if len(text) >= MIN_POST_LENGTH:
            if len(text) > MAX_POST_LENGTH:
                text = text[:MAX_POST_LENGTH] + "...[截断]"
            d = _make_post_dict(text, None)
            if d["content_hash"] not in seen_hashes:
                seen_hashes.add(d["content_hash"])
                posts_found.append(d)
        return posts_found

    # 4) 按日期行切块：从日期行到下一个日期行之前
    for idx, line_no in enumerate(date_indices):
        start = line_no
        end = date_indices[idx + 1] if idx + 1 < len(date_indices) else len(lines)
        block_lines = lines[start:end]
        text = '\n'.join(block_lines).strip()

        if len(text) < MIN_POST_LENGTH:
            continue
        if _is_navigation_garbage(text):
            continue
        if len(text) > MAX_POST_LENGTH:
            text = text[:MAX_POST_LENGTH] + "...[截断]"

        # 解析时间戳
        date_line = lines[line_no].strip()
        dt = _parse_post_datetime(date_line)

        # 时间窗过滤：若指定了 since_dt 且帖子时间早于它，跳过
        if since_dt and dt and dt < since_dt:
            continue

        # 清洗 + 哈希去重
        d = _make_post_dict(text, dt)
        if d["content_hash"] in seen_hashes:
            continue
        seen_hashes.add(d["content_hash"])
        posts_found.append(d)

    print(f"  [DEBUG] 暴力切分得到 {len(posts_found)} 个有效帖子")
    if posts_found:
        preview = posts_found[0]["content"][:80]
        print(f"  [DEBUG] 第 1 帖前 80 字: {preview}")

    return posts_found


_NAV_GARBAGE = {'我的足迹', '我的收藏', '管理后台', '我的文章', '退出登录',
                '笔记', '星球管理后台', '榜单', '加入的星球', '创建/管理的星球',
                '更多优质星球', '畅销榜', '实力榜', '续期榜', '更多优质内容',
                '点击发表主题', '添加表情', '添加图片', '普通文件'}

def _is_navigation_garbage(text: str) -> bool:
    """检查文本是否主要是导航/UI 垃圾。"""
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    if not lines:
        return True
    garbage_count = sum(1 for l in lines if l in _NAV_GARBAGE)
    # 超过一半的行是已知导航元素 → 丢弃
    return garbage_count > 0 and garbage_count >= len(lines) * 0.4


# ═══════════════════════════════════════════════════════════════════════════════
#  缓存层
# ═══════════════════════════════════════════════════════════════════════════════

def _get_cache_path(target_date: str) -> Path:
    """获取缓存文件路径。"""
    NEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return NEWS_CACHE_DIR / f"star_posts_{target_date}.json"


def _load_cache(target_date: str) -> list[dict] | None:
    """读取缓存，命中则返回帖子字典列表，未命中返回 None。"""
    cache_file = _get_cache_path(target_date)
    if cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data and isinstance(data, list):
                return data
        except Exception as e:
            print(f"  [WARN] 缓存读取失败: {e}")
    return None


def _save_cache(target_date: str, posts: list[dict]) -> None:
    """写入缓存。"""
    cache_file = _get_cache_path(target_date)
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(posts, f, ensure_ascii=False, indent=2)
        print(f"  [CACHE] 已缓存 {len(posts)} 条 → {cache_file}")
    except Exception as e:
        print(f"  [WARN] 缓存写入失败: {e}")


def _load_all_posts() -> list[dict]:
    """加载全量历史帖子（跨日期累积）。"""
    if not ALL_POSTS_FILE.exists():
        return []
    try:
        with open(ALL_POSTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        print(f"  [WARN] 全量帖子加载失败: {e}")
        return []


def _save_all_posts(posts: list[dict]) -> None:
    """保存全量历史帖子（按时间戳排序）。"""
    ALL_POSTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    posts_sorted = sorted(posts, key=lambda d: d.get("datetime", ""))
    try:
        with open(ALL_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump(posts_sorted, f, ensure_ascii=False, indent=2)
        print(f"  [ALL] 全量已保存 {len(posts_sorted)} 条 → {ALL_POSTS_FILE}")
    except Exception as e:
        print(f"  [WARN] 全量帖子保存失败: {e}")


def _merge_all_posts(new_posts: list[dict]) -> int:
    """合并新帖子到全量存储（按 content_hash 去重），返回新增数量。"""
    existing = _load_all_posts()
    existing_hashes = {d.get("content_hash", "") for d in existing}

    added = 0
    for d in new_posts:
        h = d.get("content_hash", "")
        if h and h not in existing_hashes:
            existing.append(d)
            existing_hashes.add(h)
            added += 1

    if added > 0:
        _save_all_posts(existing)
        print(f"  [ALL] 新增 {added} 条帖子（去重后）")
    else:
        print(f"  [ALL] 无新增帖子（全部已存在）")

    return added


# ═══════════════════════════════════════════════════════════════════════════════
#  Cookie 持久化验证
# ═══════════════════════════════════════════════════════════════════════════════

def _verify_cookie_persistence() -> None:
    """验证 Chrome Cookie 是否已成功写入 chrome_profile。"""
    import sqlite3
    cookies_db = Path(CHROME_PROFILE_DIR) / "Default" / "Cookies"
    if not cookies_db.exists():
        print("  [WARN] Cookies 文件不存在，登录态可能未保存！")
        return
    size = cookies_db.stat().st_size
    if size == 0:
        print("  [WARN] Cookies 文件为空（0 bytes）！登录态未成功持久化。")
        print("  下次运行爬虫时需要重新登录。")
    else:
        try:
            conn = sqlite3.connect(str(cookies_db))
            count = conn.execute("SELECT COUNT(*) FROM cookies").fetchone()[0]
            conn.close()
            print(f"  [OK] Cookie 持久化成功 ({count} 条, {size} bytes)")
        except Exception:
            print(f"  [OK] Cookies 文件大小 {size} bytes（非0，视为有效）")


# ═══════════════════════════════════════════════════════════════════════════════
#  核心公开接口
# ═══════════════════════════════════════════════════════════════════════════════

def scrape_today_posts(target_date: str = None, since_dt: datetime | None = None) -> list[dict]:
    """抓取知识星球当日纯文本帖子。

    参数:
        target_date: 'YYYYMMDD' 格式日期字符串，默认今天
        since_dt:   时间窗起点，早于此时间的帖子会被过滤（用于定时窗口抓取）

    返回:
        list[dict] — 帖子字典列表，每个 dict 含 content / datetime / content_hash
    """
    if not STAR_CIRCLE_URL:
        print("[ERROR] 未配置 STAR_CIRCLE_URL")
        print("  请在 alpha_radar_backend/config/.env 中添加:")
        print("    STAR_CIRCLE_URL=https://wx.zsxq.com/group/xxxxxx")
        return []

    if target_date is None:
        target_date = datetime.now().strftime("%Y%m%d")

    # 缓存命中（无时间窗过滤时可用）
    if since_dt is None:
        cached = _load_cache(target_date)
        if cached is not None:
            print(f"[CACHE HIT] {target_date}: {len(cached)} 条帖子")
            return cached

    print(f"\n{'─'*50}")
    print(f"[SCRAPER] 知识星球纯文本爬虫 V2")
    print(f"  目标日期: {target_date}")
    if since_dt:
        print(f"  时间窗:   since {since_dt.strftime('%Y-%m-%d %H:%M')}")
    print(f"  圈子 URL: {STAR_CIRCLE_URL}")
    print(f"  Chrome:   port={CHROME_LOCAL_PORT}, profile=cache/chrome_profile")
    print(f"{'─'*50}")

    # 启动浏览器
    page = _create_browser()
    if page is None:
        return []

    posts = []
    try:
        # 注入 JSON Cookie（绕过 Chrome 不可靠的磁盘写入）
        cookie_loaded = _load_cookies_from_json(page)

        # 访问目标圈子
        print("[SCRAPER] 正在打开知识星球...")
        page.get(STAR_CIRCLE_URL)

        # 登录态检测与授权（有 JSON Cookie 时跳过人工登录）
        if cookie_loaded:
            print("[SCRAPER] 已注入 Cookie，跳过登录检测...")
            page.wait(3)
        elif not _ensure_login(page):
            return []

        # 等待帖子流渲染
        page.wait(3)

        # 点击展开
        print("[SCRAPER] 展开帖子内容...")
        _expand_all_posts(page)

        # 滚动加载更多
        print("[SCRAPER] 滚动加载历史帖子...")
        _scroll_to_load(page)

        # 提取纯文本（带时间窗过滤）
        print("[SCRAPER] 提取纯文本帖子...")
        posts = _extract_post_texts(page, target_date, since_dt=since_dt)

        print(f"[SCRAPER] 完成: {len(posts)} 条纯文本帖子 (日期: {target_date})")

        # 写入日缓存
        if posts:
            _save_cache(target_date, posts)

        # 合并到全量存储（去重）
        if posts:
            _merge_all_posts(posts)

    except KeyboardInterrupt:
        print("\n[ABORT] 用户中断 (Ctrl+C)")
    except Exception as e:
        print(f"[ERROR] 爬虫执行异常: {e}")
        import traceback
        traceback.print_exc()
    finally:
        # 关闭浏览器释放资源（Cookie 已通过 JSON 文件保存，无需等待落盘）
        try:
            page.quit()
        except Exception:
            pass

    return posts


def scrape_since(hours_back: int = 24) -> list[dict]:
    """从指定小时前到现在的时间窗口抓取帖子，自动去重合并到全量存储。

    典型用法：每天下午 5 点执行 scrape_since(24)，抓取昨天 5PM ~ 今天 5PM 的所有帖子。

    参数:
        hours_back: 回溯小时数，默认 24

    返回:
        list[dict] — 本次时间窗内抓到的帖子（已自动存入全量存储）
    """
    now = datetime.now()
    since_dt = now - timedelta(hours=hours_back)
    target_date = now.strftime("%Y%m%d")

    print(f"\n[SCRAPER] 时间窗模式: 回溯 {hours_back}h")
    print(f"[SCRAPER] 窗口: {since_dt.strftime('%Y-%m-%d %H:%M')} → {now.strftime('%Y-%m-%d %H:%M')}")

    return scrape_today_posts(target_date=target_date, since_dt=since_dt)


# ═══════════════════════════════════════════════════════════════════════════════
#  Master Agent 接口（供 master_agent.py 调用）
# ═══════════════════════════════════════════════════════════════════════════════

def get_star_sentiment(target_date: str = None) -> str:
    """获取知识星球情绪摘要（供 Master Agent 使用）。

    返回: 拼接的纯文本摘要字符串，可直接嵌入 Prompt。
          无数据时返回空字符串。
    """
    posts = scrape_today_posts(target_date)
    if not posts:
        return ""

    lines = []
    for i, d in enumerate(posts[:10], 1):  # 最多取 10 条
        text = d.get("content", "") if isinstance(d, dict) else str(d)
        lines.append(f"[帖子{i}] {text[:300]}")

    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
#  命令行入口
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    args = sys.argv[1:]

    target_date = None
    since_hours = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--help", "-h"):
            print(__doc__)
            sys.exit(0)
        elif arg in ("--since", "--since-hours"):
            i += 1
            if i < len(args):
                try:
                    since_hours = int(args[i])
                except ValueError:
                    print(f"[ERROR] --since 需要整数参数，收到: {args[i]}")
                    sys.exit(1)
        elif len(arg) == 8 and arg.isdigit():
            target_date = arg
        i += 1

    if since_hours is not None:
        posts = scrape_since(hours_back=since_hours)
    else:
        posts = scrape_today_posts(target_date)

    if posts:
        print(f"\n{'='*60}")
        print(f"  抓取结果预览 ({len(posts)} 条纯文本帖子)")
        print(f"{'='*60}")
        for i, d in enumerate(posts[:5], 1):
            text = d.get("content", "") if isinstance(d, dict) else str(d)
            dt = d.get("datetime", "") if isinstance(d, dict) else ""
            ts = f" [{dt}]" if dt else ""
            print(f"\n  [{i}]{ts} {text[:200]}...")
        if len(posts) > 5:
            print(f"\n  ... 还有 {len(posts) - 5} 条")
    else:
        print("\n[INFO] 未抓取到帖子（可能是非交易日或圈子无新帖）")
