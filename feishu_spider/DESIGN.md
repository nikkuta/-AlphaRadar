# 飞书私域小作文拉取系统 — 设计文档

## 一、背景与约束

### 1.1 业务场景

杨总购买了一个飞书私域调研群，群内有第三方机器人每天高频推送个股调研小作文（"【调研信息】xxxxx"），内容涵盖产业链分析、个股推荐、行业趋势等。需要将群内消息实时/定时拉取到本地，送入 Master Agent 进行情绪共振评分。

### 1.2 核心约束

| 约束 | 说明 |
|------|------|
| **不能加机器人** | 群不是自己建的，加机器人会被群主踢出 — 这是安全红线 |
| **零痕迹** | 群主不能感知到任何异常读取行为 |
| **消息量大** | 群内已有数百条历史消息，每天持续推送，无法手动转发 |
| **消息格式复杂** | 飞书 post（富文本）消息内容经过双重 JSON 转义 |

---

## 二、技术方案总览

```
┌─────────────────────┐     ┌──────────────────────┐     ┌────────────────────┐
│  飞书私域小作文群    │     │   飞书 Open API       │     │   本地后端服务       │
│  (第三方调研机器人)   │────▶│   im/v1/messages      │────▶│   main.py            │
│                     │     │                       │     │   ├─ fetch_essays() │
│  杨总个人飞书账号    │     │   authen/v1/           │     │   └─ 消息解析       │
│  (普通群成员)        │     │   access_token         │     │                     │
└─────────────────────┘     └──────────────────────┘     └────────────────────┘
         ▲                          │                            │
         │                          │                            ▼
   ┌─────┴──────────┐              │                  ┌────────────────────┐
   │  feishu_auth.py │◀─────────────┘                  │  Master Agent      │
   │  OAuth 授权      │  authen/v1/refresh_access_token│  情绪共振评分       │
   │  首次授权+自动刷新│                                └────────────────────┘
   └────────────────┘
```

**核心理念**：以杨总个人飞书账号的**普通群成员**身份，通过飞书 User Access Token 走 API 读取群消息。整个过程对群主**完全透明**，群聊界面零异常。

---

## 三、关键技术决策

### 3.1 Token 选型：User Access Token vs Bot Token vs Tenant Token

| 方案 | 可行性 | 原因 |
|------|--------|------|
| 机器人应用 Token | ❌ | 需要将机器人加入群聊，会被踢 |
| Tenant Access Token | ❌ | 需要启用机器人能力，仍需群内可见 |
| **User Access Token** | ✅ | 以个人身份读取，零痕迹 |

**结论**：User Access Token 是唯一可行方案。

### 3.2 API 端点选型：v1 vs v2

飞书有两套 API 体系：

| | v2 OAuth (`authen/v2`) | v1 Auth (`authen/v1`) |
|---|---|---|
| Token 格式 | JWT（长字符串） | 短格式 (`u-xxxx`) |
| 兼容消息接口 | ❌ im/v1/messages 返回 99991668 | ✅ 完全兼容 |
| 获取方式 | `authen/v2/oauth/token` | `authen/v1/access_token` |

**关键发现**：`im/v1/messages`（读取群消息）只兼容 v1 格式的 access_token。如果用 v2 端点获取 JWT 格式 Token，调用消息接口会报 99991668 错误。因此必须使用 v1 端点。

### 3.3 响应解析：v1 的 data 字段

v1 接口的 token 响应会包裹在 `data` 内层：

```json
{
    "code": 0,
    "data": {
        "access_token": "u-4owSg...",
        "refresh_token": "ur-7e8Sd...",
        "expires_in": 6900
    }
}
```

这是一个容易踩坑的点：直接 `result["access_token"]` 拿到的是 `null`，必须 `result["data"]["access_token"]`。

---

## 四、文件结构与职责

```
backend/
├── .env                          # 凭证配置（3+1 个变量，安全核心）
│   ├── FEISHU_APP_ID             # 飞书自建应用 ID
│   ├── FEISHU_APP_SECRET         # 飞书自建应用密钥
│   ├── TARGET_CHAT_ID            # 目标小作文群 Chat ID (oc_xxxx)
│   ├── FEISHU_USER_ACCESS_TOKEN  # 自动写入，无需手动
│   └── FEISHU_REFRESH_TOKEN      # 自动写入，30 天有效
│
├── feishu_auth.py                # OAuth 授权工具（首次使用）
├── feishu_service/
│   └── pull_feishu_messages.py   # 消息拉取核心服务
├── main.py                       # 盘后主流水线入口
└── requirements.txt              # Python 依赖
```

### 4.1 feishu_auth.py — 授权工具

**职责**：首次 OAuth 授权，获取 User Access Token 和 Refresh Token，写入 .env。

**流程**：
1. 打开浏览器飞书授权页面 → 用户点击"同意授权"
2. 飞书回调 `localhost:8888/callback?code=xxx`
3. 用户手动复制 code 粘贴到终端
4. 脚本用 code 换取 access_token + refresh_token
5. 写入 .env 文件

**请求的 scope**：
- `im:message:readonly` — 消息读取
- `im:message.group_msg:get_as_user` — 以用户身份读取群消息
- `offline_access` — 离线刷新（获取 refresh_token）

**Token 刷新策略**：每次运行时先检查是否已有 refresh_token，若有则直接刷新，无需重新授权。

### 4.2 pull_feishu_messages.py — 消息拉取服务

**核心函数**：`fetch_latest_essays() → list[dict]`

**执行流程**：

```
1. 读取 .env 中的 User Access Token
   ↓ (若为空则自动刷新)
2. GET /im/v1/messages?container_id=oc_xxx&page_size=50
   ↓ (若 token 过期 → 自动刷新重试)
3. 解析消息列表
   ├─ 过滤非 text/post 消息
   ├─ content 字段双重 JSON 解析
   ├─ post 消息支持 body.content 格式
   └─ 时间戳转北京时间
4. 返回纯文本消息列表
```

**消息解析细节**：

飞书 post 消息的 content 在 `body.content` 中，而非 `content`。需要兼容两种格式：

```python
# 标准格式：item["content"]
# post 消息回退：item["body"]["content"]
if not raw_content:
    body = item.get("body", {})
    if isinstance(body, dict):
        body_content = body.get("content", "")
        if body_content:
            raw_content = json.dumps(body_content)
```

飞书 content 字段是**双重 JSON 转义**的富文本结构，需要两次 `json.loads` 才能提取纯文本。

**关于不过滤机器人消息**：小作文群的消息全部来自第三方调研机器人（`sender_type: "app"`），因此代码**不移除** app 类型消息。这一点与常规场景不同。

### 4.3 main.py — 盘后主流水线

**职责**：串联形态识别模块 → 飞书消息拉取 → 数据对齐 → Master Agent。

```python
def run_post_market_pipeline():
    # Step 1：形态识别（模拟 20 只突破个股）
    breakout_stocks = _simulate_breakout_stocks()

    # Step 2：飞书私域小作文拉取
    essays = fetch_latest_essays()

    # Step 3：数据对齐 → 送入打分引擎 (scoring_engine.py)
    # scoring_engine.run_scoring_engine(breakout_stocks, essays)
```

---

## 五、安全模型

### 5.1 对群主的隐蔽性

| 维度 | 状态 |
|------|------|
| 群成员列表 | 没有任何新增机器人 |
| 群聊界面 | 无"加入群聊"提示 |
| 已读状态 | API 不产生已读标记 |
| 正在输入 | API 不广播状态 |
| 群设置 → 机器人 | 无可察觉变化 |

**结论**：群主完全无法感知你在用 API 读取消息。

### 5.2 对飞书平台的风险

| 风险 | 评估 |
|------|------|
| 频率限制 | 每天 1-2 次盘后拉取，远低于阈值 |
| 权限滥用 | 使用合法 OAuth 授权的 scope |
| Token 泄露 | .env 未加入版本控制（.gitignore） |

**建议**：保持低频拉取（每天 ≤ 5 次），避免高频轮询。

### 5.3 Token 生命周期

```
首次授权 → access_token (6900s/~2h) + refresh_token (30天)
                    ↓ 过期
            自动用 refresh_token 刷新 → 新 access_token + 新 refresh_token
                    ↓ 30天后 refresh_token 也过期
            重新运行 feishu_auth.py 授权
```

---

## 六、使用指南

### 6.1 首次配置

```bash
# 1. 安装依赖
cd backend
pip install -r requirements.txt

# 2. 配置 .env（手动填写前三行）
FEISHU_APP_ID="cli_xxxx"
FEISHU_APP_SECRET="xxxx"
TARGET_CHAT_ID="oc_xxxx"

# 3. 完成 OAuth 授权（一次性）
python feishu_auth.py
# → 浏览器打开授权页面 → 点击同意 → 复制 code → 粘贴到终端

# 4. 验证拉取
python main.py
```

### 6.2 日常使用

```bash
python main.py
```

Token 过期自动刷新，无需反复授权。

### 6.3 故障排查

| 现象 | 原因 | 解决 |
|------|------|------|
| HTTP 403 · code=99991695 | 使用了 v2 JWT Token | 确认 feishu_auth.py 使用 v1 端点 |
| 0 条消息 | Token 有效但消息被过滤 | 检查 sender_type 过滤逻辑 |
| Token 刷新失败 | refresh_token 已过期 | 重新运行 feishu_auth.py |

---

## 七、设计要点总结

1. **零机器人痕迹** — 用个人身份 + API 替代机器人加入群聊
2. **v1 API 兼容** — 使用 `authen/v1` 端点获取兼容 `im/v1/messages` 的短格式 Token
3. **双重 JSON 解析** — 正确处理飞书 post 消息的嵌套富文本格式
4. **Token 自动刷新** — refresh_token 30 天有效期内无需手动干预
5. **不过滤 app 消息** — 针对小作文群的特殊处理，保留第三方机器人推送内容
6. **低频安全拉取** — 盘后一次性拉取，避免高频限流

---

## 八、交接指南：如何接入现有股票项目

> 本节写给接手此爬虫的 AI Coding 工具或开发者。

### 8.1 背景

股票项目原本使用知识星球爬虫获取调研消息，现替换为飞书爬虫。飞书爬虫已独立剥离，与任何前端项目无关，是一个纯 Python 服务。

### 8.2 文件清单

`
feishu_spider/
├── .env                          # 凭证（新环境需修改）
├── main.py                       # 演示入口（不需要改动）
├── feishu_auth.py                # OAuth 授权（新环境用一次）
├── requirements.txt              # Python 依赖
├── DESIGN.md                     # 本文档
└── feishu_service/
    ├── __init__.py
    └── pull_feishu_messages.py   # 核心：唯一需要 import 的文件
`

### 8.3 唯一对外接口

`python
from feishu_service.pull_feishu_messages import fetch_latest_essays

essays = fetch_latest_essays()
`

**返回值**：list[dict]，每个元素格式：
`python
{
     time: 2026-06-09 13:44:02,   # 北京时间，字符串
    content: 【调研信息】MLCC涨价...  # 纯文本，已去控制字符和多余空白
}
`

**无消息时**返回空列表 []。Token 过期时内部自动刷新，无需外部处理。

### 8.4 新环境部署步骤（严格按顺序）

1. **复制整个 eishu_spider/ 到股票项目目录下**（如 stock_project/feishu_spider/）
2. **安装依赖**：
   `ash
   pip install requests python-dotenv
   `
3. **修改 .env**：
   - FEISHU_APP_ID — 保持不变（飞书自建应用 ID，跨机器通用）
   - FEISHU_APP_SECRET — 保持不变
   - TARGET_CHAT_ID — 如果是同一个群则不变，否则改为目标群 Chat ID
   - 删除 FEISHU_USER_ACCESS_TOKEN 和 FEISHU_REFRESH_TOKEN（新机器需要重新授权）
4. **首次授权**：
   `ash
   cd feishu_spider
   python feishu_auth.py
   `
   浏览器打开 → 登录飞书 → 点击同意授权 → 从地址栏复制 code → 粘贴到终端。
5. **验证拉取**：
   `ash
   python main.py
   `
   看到 共获取到 N 条小作文 即成功。

### 8.5 接入现有数据管道

找到原知识星球爬虫的调用点，替换为飞书调用：

`python
import sys
from pathlib import Path

# 确保能 import feishu_service（按实际 feishu_spider 所在路径调整）
FEISHU_DIR = str(Path(__file__).resolve().parent / feishu_spider)
if FEISHU_DIR not in sys.path:
    sys.path.insert(0, FEISHU_DIR)

from feishu_service.pull_feishu_messages import fetch_latest_essays

# 原来的调用：
# essays = zhishixingqiu.fetch_messages()

# 改为：
essays = fetch_latest_essays()

# 后续处理逻辑完全不变：
# for e in essays:
#     print(e[time], e[content])
`

### 8.6 重要注意事项

| 事项 | 说明 |
|------|------|
| **不要改目录结构** | pull_feishu_messages.py 内部用相对路径 Path(__file__).parent.parent / .env 定位 .env，挪动文件会导致读不到配置 |
| **不要往群里加机器人** | 会被群主踢出 |
| **拉取频率** | 每天 1-2 次盘后拉取，不要高频轮询 |
| **首次授权需要浏览器** | 家里电脑必须能打开浏览器 + 能登录飞书 |
| **Token 生命周期** | access_token 约 2 小时，refresh_token 30 天，内部自动刷新 |
| **Python 版本** | 3.8 以上即可，无需额外环境 |

### 8.7 常见问题

| 现象 | 原因 | 解决 |
|------|------|------|
| No module named 'dotenv' | 依赖未安装 | pip install python-dotenv |
| API 返回错误码 | Token 失效 | python feishu_auth.py 重新授权 |
| 返回 0 条消息 | Token 有效但无内容 | 检查群 ID 是否正确，群内是否有消息 |
| 拉不到某些消息 | — | 小作文群消息全是机器人发的，代码已不过滤 app 类型 |
| PowerShell 看不到输出 | PowerShell 截断 Python 输出 | 正常现象，python main.py > output.txt 写入文件查看 |
