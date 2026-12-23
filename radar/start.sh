#!/usr/bin/env bash
# ==============================================================================
# Titan-Pulse (代号：泰坦脉搏) - 生产级一键启动脚本
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 终端字符集检查
export LANG=zh_CN.UTF-8
export LC_ALL=zh_CN.UTF-8

# 自动检测代理环境 (可选)
if [ -n "${HTTP_PROXY:-}" ] || [ -n "${http_proxy:-}" ]; then
    echo "[Titan-Pulse] 检测到代理配置: ${HTTP_PROXY:-$http_proxy}"
fi

echo "[Titan-Pulse] 启动终极量化终端 v2.5 (搭载 AI 认知决策中枢)..."
exec python3 pulse_ultimate.py "$@"
