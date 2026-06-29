#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════════
# AlphaRadar V3.7 — ECS 对话代理一键部署脚本
# 用法: 在 ECS (Ubuntu 22.04/24.04) 上以 root 执行
#   chmod +x deploy_ecs.sh && ./deploy_ecs.sh
# ═══════════════════════════════════════════════════════════════════════════

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
NC='\033[0m'

log()  { echo -e "${CYAN}[ECS]${NC} $1"; }
ok()   { echo -e "${GREEN}[ ✓ ]${NC} $1"; }
err()  { echo -e "${RED}[ ✗ ]${NC} $1"; exit 1; }

# ── 检查 ──────────────────────────────────────────────────────────────────
if [ "$EUID" -ne 0 ]; then err "请用 root 执行: sudo ./deploy_ecs.sh"; fi

# ── 配置变量（部署前按需修改） ──────────────────────────────────────────
APP_DIR="/opt/alpharadar"
DOMAIN="chat.fanyucai.top"
CADDYFILE="/etc/caddy/Caddyfile"

# DeepSeek API Key — 从你本地 config/.env 复制
# CHAT Token — 不再硬编码在前端，需自行设置一个复杂随机字符串
if [ -z "$DEEPSEEK_API_KEY" ]; then
    log "请在下方输入你的 DeepSeek API Key（从本地 config/.env 复制）："
    read -r DEEPSEEK_API_KEY
fi

if [ -z "$CHAT_TOKEN" ]; then
    log "请在下方输入 AI 对话 Token（建议 32 位以上随机字符串，不再使用默认值）："
    read -r CHAT_TOKEN
fi

if [ -z "$CHAT_TOKEN" ]; then
    error "CHAT_TOKEN 不能为空，已中止部署。"
    exit 1
fi

log "安装系统依赖..."
apt-get update -qq

# ── 1. 安装 Python ───────────────────────────────────────────────────────
log "安装 Python 3 + pip..."
apt-get install -y -qq python3 python3-pip python3-venv git > /dev/null
ok "Python $(python3 --version)"

# ── 2. 安装 Caddy ────────────────────────────────────────────────────────
if ! command -v caddy &> /dev/null; then
    log "安装 Caddy Web Server..."
    apt-get install -y -qq debian-keyring debian-archive-keyring apt-transport-https > /dev/null
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | tee /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq
    apt-get install -y -qq caddy > /dev/null
    ok "Caddy $(caddy version | head -1)"
else
    ok "Caddy 已安装"
fi

# ── 3. 克隆项目 ──────────────────────────────────────────────────────────
log "部署项目代码..."
if [ -d "$APP_DIR" ]; then
    log "目录已存在，执行 git pull..."
    cd "$APP_DIR"
    git pull origin master
else
    mkdir -p "$APP_DIR"
    git clone https://github.com/nikkuta/-AlphaRadar.git "$APP_DIR"
fi
cd "$APP_DIR"
ok "项目代码就绪: $APP_DIR"

# ── 4. 安装 Python 依赖 ──────────────────────────────────────────────────
log "安装 Python 依赖..."
pip3 install -q --break-system-packages httpx fastapi uvicorn python-dotenv
# 安装项目 requirements
if [ -f requirements.txt ]; then
    pip3 install -q --break-system-packages -r requirements.txt 2>/dev/null || true
fi
ok "Python 依赖安装完成"

# ── 5. 创建 .env ─────────────────────────────────────────────────────────
log "创建环境配置..."
cat > "$APP_DIR/config/.env" << ENVEOF
# AlphaRadar ECS 对话代理环境变量
# 自动生成于 $(date)
DEEPSEEK_API_KEY=$DEEPSEEK_API_KEY
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-pro
CHAT_TOKEN=$CHAT_TOKEN
ENVEOF
chmod 600 "$APP_DIR/config/.env"
ok ".env 已配置（仅 root 可读）"

# ── 6. 配置 Caddy 反向代理 ───────────────────────────────────────────────
log "配置 Caddy 反向代理 ($DOMAIN → 127.0.0.1:8000)..."
cat > "$CADDYFILE" << CADDYEOF
# AlphaRadar Chat Agent — Caddy 反向代理
# 自动 HTTPS (Let's Encrypt)
${DOMAIN} {
    reverse_proxy 127.0.0.1:8000
    encode gzip
    header {
        X-Content-Type-Options nosniff
        X-Frame-Options DENY
        -Server
    }
}
CADDYEOF
ok "Caddyfile 已写入 $CADDYFILE"

# ── 7. 创建 systemd 服务 ─────────────────────────────────────────────────
log "创建 systemd 服务..."
cat > /etc/systemd/system/alpharadar-chat.service << SERVICEEOF
[Unit]
Description=AlphaRadar Chat Agent (app.py)
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/config/.env
ExecStart=/usr/bin/python3 $APP_DIR/app.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
SERVICEEOF
ok "systemd 服务文件已创建"

# ── 8. 启动服务 ──────────────────────────────────────────────────────────
log "启动服务..."
systemctl daemon-reload
systemctl enable alpharadar-chat
systemctl restart alpharadar-chat
systemctl reload caddy 2>/dev/null || systemctl restart caddy

sleep 2

# ── 9. 验证 ───────────────────────────────────────────────────────────────
echo ""
echo "========================================"
echo "  部署验证"
echo "========================================"

# 检查 app.py 状态
if systemctl is-active --quiet alpharadar-chat; then
    ok "alpharadar-chat 服务运行中"
else
    err "alpharadar-chat 服务未启动，检查: journalctl -u alpharadar-chat -n 20"
fi

# 检查 Caddy 状态
if systemctl is-active --quiet caddy; then
    ok "Caddy 运行中"
else
    err "Caddy 未启动，检查: journalctl -u caddy -n 20"
fi

# 本地健康检查
sleep 1
if curl -sf http://127.0.0.1:8000/api/health > /dev/null 2>&1; then
    ok "本地健康检查通过 (127.0.0.1:8000/api/health)"
else
    echo -e "${RED}[ ✗ ]${NC} 本地健康检查失败，检查: journalctl -u alpharadar-chat -n 20"
fi

echo ""
echo "========================================"
echo -e "${GREEN}  部署完成！${NC}"
echo "========================================"
echo ""
echo "下一步操作:"
echo "  1. 在 fanyucai.top 的 DNS 添加 A 记录:"
echo "     chat.fanyucai.top → $(curl -s ifconfig.me)"
echo "  2. 等待 DNS 生效（1-10 分钟）"
echo "  3. 访问 https://fanyucai.top 打开 K 线 Modal"
echo "  4. 切换到「💬 对话」Tab 开始对话"
echo ""
echo "服务管理:"
echo "  重启对话: sudo systemctl restart alpharadar-chat"
echo "  查看日志: sudo journalctl -u alpharadar-chat -f"
echo "  重启 Caddy: sudo systemctl reload caddy"
echo ""
