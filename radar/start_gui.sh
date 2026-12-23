#!/usr/bin/env bash
# ==============================================================================
# Titan-Pulse GUI (图形工作站一键启动脚本)
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
cd "$SCRIPT_DIR"

export LANG=zh_CN.UTF-8
export LC_ALL=zh_CN.UTF-8

echo "[Titan-Pulse] 正在启动现代化量化图形工作站..."
exec python3 gui_server.py "$@"
