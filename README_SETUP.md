# AlphaRadar V1 — 首次运行避坑指南

> 本文档覆盖从零开始到 `python pipeline.py` 跑通的**全部必做步骤**。
> 请按顺序执行，跳步大概率报错。

---

## 第一步：安装 Python 环境

1. 前往 https://www.python.org/downloads/ 下载 **Python 3.11 或 3.12**（推荐最新稳定版）
2. 安装时 **务必勾选** `Add Python to PATH`（最关键的一步，不勾选则命令行找不到 python）
3. 安装完成后打开 PowerShell，验证：
   ```powershell
   python --version
   ```
   看到 `Python 3.11.x` 或 `Python 3.12.x` 即为成功。

---

## 第二步：一键安装依赖

在项目根目录（`D:\AlphaRadar_V1`）下执行：

```powershell
python -m pip install -r requirements.txt
```

> **Windows 注意：** 不要用 `pip install`，用 `python -m pip install`，避免 PATH 解析问题。

安装完成后验证关键包：

```powershell
python -c "import pandas, tushare, dotenv, supabase, DrissionPage; print('ALL OK')"
```

看到 `ALL OK` 即可。如果某个包报 `ModuleNotFoundError`，单独重装：

```powershell
python -m pip install 包名
```

---

## 第三步：配置 .env 文件

### 3.1 Tushare Token（必须）

1. 前往 https://tushare.pro/register?reg=7 注册账号
2. 登录后在「个人主页 → 接口TOKEN」处复制你的 Token
3. 打开 `alpha_radar_backend\config\.env`，填入：
   ```
   TUSHARE_TOKEN=你的token粘贴在这里
   ```

### 3.2 DeepSeek API Key（AI 打分用，可选）

1. 前往 https://platform.deepseek.com/ 注册并获取 API Key
2. 在 `.env` 中填入：
   ```
   DEEPSEEK_API_KEY=sk-你的key粘贴在这里
   ```
3. 如果暂时不用 AI 打分，留空即可，pipeline 会跳过打分步骤。

### 3.3 Supabase 云数据库（数据同步用，可选）

> **这一步是阶段三的核心前置条件。**

1. 前往 https://supabase.com/dashboard 注册账号（可用 GitHub 登录）
2. 点击 **New Project**，填写项目名称（如 `alpha-radar`），设置数据库密码，选择离你最近的区域（推荐 Northeast Asia / Southeast Asia）
3. 等待项目创建完成（约 1-2 分钟）

#### 3.3.1 执行建表 SQL

1. 在 Supabase Dashboard 左侧菜单点击 **SQL Editor**
2. 点击 **New query**
3. 打开本项目的 `alpha_radar_backend\config\supabase_schema.sql` 文件
4. **全选复制**里面全部内容
5. **粘贴**到 Supabase SQL Editor 的输入框中
6. 点击右下角 **Run** 按钮执行
7. 看到绿色 `Success` 提示即表示建表成功

可以在 SQL Editor 中执行以下命令验证表是否创建成功：

```sql
SELECT table_name FROM information_schema.tables
WHERE table_schema = 'public'
ORDER BY table_name;
```

应该看到 4 张表：`index_summary`、`market_breadth`、`sector_strength`、`signals`。

#### 3.3.2 获取 Supabase 连接信息

1. 在 Supabase Dashboard 左侧菜单点击 **Project Settings** (齿轮图标)
2. 点击 **API**
3. 复制以下两个值：
   - **Project URL**：形如 `https://abcdefg.supabase.co`
   - **service_role key**（在 `Project API keys` 区域，标注为 `secret` 的那个）

4. 在 `.env` 中填入：
   ```
   SUPABASE_URL=https://abcdefg.supabase.co
   SUPABASE_KEY=eyJhbGciOiJIUzI1NiIs...这里粘贴完整的service_role key...
   ```

> **安全提醒：** service_role key 权限极高，只用于本地数据写入，**绝对不要**提交到 GitHub。
> `.env` 已在 `.gitignore` 中排除，不会被误提交。

### 3.4 知识星球爬虫（可选）

如果你不需要私域情绪数据，跳过此步骤，pipeline 运行时加 `--skip-star` 即可。

如需启用：
1. 在 `.env` 中填入你要监控的知识星球圈子 URL：
   ```
   STAR_CIRCLE_URL=https://wx.zsxq.com/group/xxxxx
   ```

---

## 第四步：知识星球 Chrome 登录授权（仅首次）

> **DrissionPage 工作原理：** 它会接管你本地已打开的 Chrome 浏览器。
> 所以你必须先手动在 Chrome 里登录好知识星球，让 Cookie 保存在本地。

### 操作步骤

1. **手动打开** 你电脑上的 Chrome 浏览器
2. 访问 https://wx.zsxq.com （知识星球网页版）
3. 用微信扫码登录你的知识星球账号
4. 登录成功后，进入你要监控的星球圈子页面
5. **保持 Chrome 不要关闭**（Cookie 已保存在 Chrome 用户数据中）
6. 首次运行爬虫时，`star_scraper.py` 会自动使用一个独立的 Chrome 用户数据目录（`cache/chrome_profile/`），它会弹出新的 Chrome 窗口
7. 在弹出的 Chrome 窗口中再次扫码登录一次
8. 登录成功后 Cookie 会自动保存在 `cache/chrome_profile/` 中，**后续运行无需重复登录**

> **避坑：** 不要在爬虫运行过程中手动关闭弹出的 Chrome 窗口，会导致连接断开。

---

## 第五步：运行验证

### 5.1 最小验证：只跑扫描（不依赖 Supabase 和爬虫）

```powershell
python scan_market.py
```

这会执行全市场扫描，结果写入本地 SQLite。看到 `[DONE] 扫描完成` 即成功。

### 5.2 验证 Supabase 同步

```powershell
python sync_to_supabase.py
```

看到 `[DONE] 同步完成` 且成功数 > 0 即表示云端写入正常。

### 5.3 验证 Master Agent 打分（干跑模式，不调 API）

```powershell
python master_agent.py 20260606 --dry --no-star
```

看到 `--- Master Prompt 示例 ---` 输出即表示 Prompt 构建正常。

### 5.4 完整管线（一键全自动）

```powershell
# 最简模式：扫描 + AI打分 + Supabase同步（跳过爬虫）
python pipeline.py --skip-star

# 全自动模式：扫描 + 爬虫 + AI打分 + Supabase同步
python pipeline.py

# 调试模式：只扫前100只股票
python pipeline.py --skip-star --scan-limit 100
```

---

## 常见问题排查

| 报错信息 | 原因 | 解决方法 |
|---|---|---|
| `ModuleNotFoundError: No module named 'pandas'` | 依赖未安装 | `python -m pip install -r requirements.txt` |
| `'pip' 不是内部或外部命令` | PATH 问题 | 改用 `python -m pip install ...` |
| `环境变量 'TUSHARE_TOKEN' 未设置` | .env 文件缺失或 Token 为空 | 检查 `alpha_radar_backend\config\.env` |
| `Supabase 未配置` | .env 中 SUPABASE_URL/KEY 为空 | 按第三步 3.3 节配置 |
| `HTTP 401` / `Invalid API key` | Supabase Key 错误或过期 | 重新从 Dashboard 复制 service_role key |
| `无法启动 Chrome 浏览器` | Chrome 未安装 | 下载安装 Chrome：https://www.google.com/chrome/ |
| `API 调用失败: 频次` | Tushare 限流 | 等待 1 分钟后重试，或升级 Tushare 积分 |
| `signals 表为空` | 还没跑过扫描 | 先执行 `python scan_market.py` |

---

## 第六步：Windows 任务计划程序配置（每日自动运行）

> **为什么不用 Python 定时死循环？**  
> Python 的 `while True + time.sleep()` 方案长时间运行容易内存泄漏、崩溃后无法自愈。
> Windows 原生「任务计划程序」是操作系统级别的定时引擎，稳定可靠，崩溃后下次自动重启。

### 6.1 打开任务计划程序

**方法一（推荐）：**
1. 按键盘 `Win + R`，输入 `taskschd.msc`，回车

**方法二：**
1. 点击「开始」菜单，搜索「任务计划程序」

### 6.2 创建每日 17:00 定时任务

#### 图形界面方式（推荐新手）

1. 在右侧「操作」面板中，点击 **「创建基本任务...」**
2. **名称**：`AlphaRadar 盘后管线`
3. **描述**：`每天下午 5 点执行全自动扫描+爬虫+打分+同步`
4. **触发器**：选择「每天」，点击下一步
5. **开始时间**：设置为 `17:00`，间隔 `1` 天，点击下一步
6. **操作**：选择「启动程序」，点击下一步
7. **程序或脚本**：填入 Python 完整路径（见下方）
8. **添加参数**：`pipeline.py`
9. **起始于**：`D:\AlphaRadar_V1`
10. 点击「完成」

#### 程序路径填写指南

先确认你的 Python 安装路径，在 PowerShell 中运行：

```powershell
where.exe python
```

通常会输出类似 `C:\Users\yang\AppData\Local\Programs\Python\Python312\python.exe` 的路径。

> **常见 Python 路径参考：**
> - 微软商店版：`C:\Users\你的用户名\AppData\Local\Programs\Python\Python312\python.exe`
> - 官网安装版：`C:\Python312\python.exe`
> - Anaconda：`C:\Users\你的用户名\anaconda3\python.exe`

#### PowerShell 命令行方式（一条命令搞定）

以管理员身份打开 PowerShell，执行：

```powershell
$pythonPath = (where.exe python | Select-Object -First 1).Trim()

$action = New-ScheduledTaskAction `
    -Execute $pythonPath `
    -Argument "pipeline.py" `
    -WorkingDirectory "D:\AlphaRadar_V1"

$trigger = New-ScheduledTaskTrigger -Daily -At 17:00

Register-ScheduledTask `
    -TaskName "AlphaRadar 盘后管线" `
    -Action $action `
    -Trigger $trigger `
    -Description "每天下午5点执行全自动扫描+爬虫+打分+同步"
```

### 6.3 验证定时任务

1. 在「任务计划程序」左侧 → **「任务计划程序库」**，找到 `AlphaRadar 盘后管线`
2. 右键 → **「运行」**，手动触发一次测试
3. 观察 PowerShell 窗口是否正常弹出并执行
4. 执行完毕后检查 `alpha_radar_backend/cache/news/star_posts_all.json` 是否有数据

### 6.4 调整执行时间

如果想改成其他时间（如收盘后 15:30），在「任务计划程序库」中找到任务 → 右键「属性」→ 「触发器」选项卡 → 编辑 → 修改时间即可。

### 6.5 时间窗说明

管线默认以 **24 小时时间窗** 模式运行（`--since 24`），即：
- 每天 17:00 执行时，自动抓取「昨天 17:00 → 今天 17:00」之间的帖子
- 帖子按 MD5 哈希去重，同一内容不会重复存储
- 本地全量存在 `star_posts_all.json`，云端同步到 Supabase `star_posts` 表

如需全量抓取某天全部帖子（不定时回溯），使用：
```powershell
python pipeline.py 20260606 --since 0
```

---

## 项目文件速查

```
AlphaRadar_V1/
├── pipeline.py              ← 一键全自动管线入口
├── scan_market.py           ← 全市场扫描（Step 1）
├── master_agent.py          ← Master Agent 多源融合打分（Step 3）
├── sync_to_supabase.py      ← Supabase 数据同步（Step 4）
├── export.py                ← CSV 导出工具
├── compute_historical_breadth.py  ← 历史宽度时序计算
├── requirements.txt         ← 依赖清单
├── alpha_radar_backend/
│   ├── config/
│   │   ├── .env             ← 你的密钥配置（不提交Git）
│   │   ├── .env.example     ← 配置模板
│   │   ├── settings.py      ← 配置加载模块
│   │   └── supabase_schema.sql  ← Supabase 建表SQL
│   └── src/
│       ├── data_fetcher.py  ← Tushare 数据拉取 + 缓存
│       ├── db.py            ← SQLite 数据库模块
│       ├── indicators.py    ← 技术指标计算
│       ├── strategies.py    ← 策略引擎
│       └── star_scraper.py  ← 知识星球爬虫（Step 2）
└── alpha_radar_frontend/    ← 前端（阶段四开发）
```
