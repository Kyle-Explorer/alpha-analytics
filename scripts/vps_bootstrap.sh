#!/usr/bin/env bash
# Ubuntu 22.04/24.04 轻量云首次初始化（在项目根目录执行: sudo bash scripts/vps_bootstrap.sh）
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "请使用 root 或: sudo bash scripts/vps_bootstrap.sh"
  exit 1
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends \
  python3 python3-venv python3-pip \
  git ca-certificates curl

# 2GB 机器建议加 swap，避免采集 + 看板偶发 OOM
if ! swapon --show | grep -q .; then
  if [[ ! -f /swapfile ]]; then
    fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048
    chmod 600 /swapfile
    mkswap /swapfile
  fi
  swapon /swapfile || true
  if ! grep -q '/swapfile' /etc/fstab; then
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
  echo "已启用 2GB swap"
fi

if [[ "$(id -u)" -eq 0 ]] && [[ -n "${SUDO_USER:-}" ]]; then
  chown -R "$SUDO_USER:$SUDO_USER" "$ROOT"
  RUN_USER="$SUDO_USER"
else
  RUN_USER="$(whoami)"
fi

sudo -u "$RUN_USER" bash -c "cd '$ROOT' && bash setup.sh"

sudo -u "$RUN_USER" bash -c "
  cd '$ROOT'
  source .venv/bin/activate
  python -m playwright install chromium
"
"$ROOT/.venv/bin/python" -m playwright install-deps chromium

if [[ ! -f config.local.yaml ]] && [[ -f config.vps-singapore.example.yaml ]]; then
  cp config.vps-singapore.example.yaml config.local.yaml
  chown "$RUN_USER:$RUN_USER" config.local.yaml
  echo "已生成 config.local.yaml（关代理、关外出守护）；请填写 alerts 邮箱密码"
fi

echo ""
echo "初始化完成。接下来（不要用 root）："
echo "  cd $ROOT"
echo "  # 复制本机 SMTP 密码等到 config.local.yaml"
echo "  export ALPHA_STREAMLIT_ADDRESS=0.0.0.0   # 仅在你用防火墙/Tailscale 限制访问时"
echo "  bash start_all.sh"
echo "  source .venv/bin/activate && python collector/scheduler.py --once"