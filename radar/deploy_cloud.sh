#!/usr/bin/env bash
set -euo pipefail

PASS="${1:-CHANGE_ME_STRONG_PASS}"

echo "[1/4] 安装系统依赖 (requests / jwt / cryptography)..."
sudo apt-get update -qq
sudo apt-get install -y python3-requests python3-jwt python3-cryptography

echo "[2/4] 配置服务账号密钥目录..."
mkdir -p "$HOME/.dsh"
if [ -f "$HOME/gcp_vertex_sa.json" ]; then
    mv "$HOME/gcp_vertex_sa.json" "$HOME/.dsh/gcp_vertex_sa.json"
    chmod 600 "$HOME/.dsh/gcp_vertex_sa.json"
fi

echo "[3/4] 写入 systemd 24小时后台守护进程 (最小权限非 root 运行，仅监听 127.0.0.1:8888 供 Nginx 反代)..."
WORK_DIR="$HOME/titan-cloud"
APP_USER="${SUDO_USER:-$USER}"
sudo tee /etc/systemd/system/titan-pulse.service >/dev/null <<EOF
[Unit]
Description=Titan-Pulse Pro Quant Server
After=network.target

[Service]
Type=simple
User=${APP_USER}
WorkingDirectory=${WORK_DIR}/radar
Environment="HOME=${HOME}"
Environment="TITAN_HOST=127.0.0.1"
Environment="TITAN_PORT=8888"
Environment="TITAN_PASS=${PASS}"
ExecStart=/usr/bin/python3 ${WORK_DIR}/radar/gui_server.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

echo "[4/4] 启动 Titan-Pulse 24小时服务..."
sudo systemctl daemon-reload
sudo systemctl enable titan-pulse
sudo systemctl restart titan-pulse
sleep 2
sudo systemctl status titan-pulse --no-pager | head -n 15

echo ""
echo "====================================================="
echo "部署完成！请确保 GCP 防火墙已勾选【允許 HTTP 流量】"
echo "登录账号: titan   登录密码: ${PASS}"
echo "====================================================="
