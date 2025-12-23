#!/usr/bin/env bash
set -euo pipefail

# Minimal helper script for Ubuntu 22.04/24.04.
# It does NOT upload your project. You should place the project at /opt/anal2 beforehand.
#
# Usage:
#   sudo bash deploy/install_ubuntu.sh

APP_DIR="/opt/anal2"
APP_USER="anal2"
# Ubuntu 24.04 default is python3 (3.12). Project requires Python 3.11+.
PY_BIN="${PY_BIN:-python3}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root (sudo)."
  exit 1
fi

if [[ ! -d "$APP_DIR" ]]; then
  echo "Project directory not found: $APP_DIR"
  echo "Upload/copy the project there first."
  exit 1
fi

echo "[1/6] Installing OS packages…"
apt-get update -y
apt-get install -y \
  ca-certificates \
  curl \
  git \
  python3 python3-venv \
  python3-pip \
  unzip \
  build-essential

echo "[2/6] Ensuring user '$APP_USER' exists…"
id "$APP_USER" >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin "$APP_USER"

echo "[3/6] Creating runtime directories…"
mkdir -p "$APP_DIR/logs" "$APP_DIR/out"
chown -R "$APP_USER":"$APP_USER" "$APP_DIR"

echo "[4/6] Creating venv and installing Python deps…"
sudo -u "$APP_USER" -H bash -lc "
  cd \"$APP_DIR\"
  $PY_BIN -m venv venv
  ./venv/bin/python -m pip install -U pip
  ./venv/bin/pip install -r requirements.txt
"

echo "[5/6] Installing Playwright browser (Chromium)…"
sudo -u "$APP_USER" -H bash -lc "
  cd \"$APP_DIR\"
  ./venv/bin/python -m playwright install --with-deps chromium || true
"

echo "[6/6] Installing systemd unit…"
install -m 0644 "$APP_DIR/deploy/systemd/anal2-bot.service" /etc/systemd/system/anal2-bot.service
systemctl daemon-reload
systemctl enable --now anal2-bot.service

echo "Done."
echo "Check status: systemctl status anal2-bot.service"
echo "Follow logs:  journalctl -u anal2-bot.service -f"
