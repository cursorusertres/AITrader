#!/usr/bin/env bash
set -euo pipefail

# Update code via git and restart systemd service.
#
# Usage (on server):
#   sudo bash /opt/anal2/deploy/update_server.sh

APP_DIR="${APP_DIR:-/opt/anal2}"
APP_USER="${APP_USER:-anal2}"
SERVICE_NAME="${SERVICE_NAME:-anal2-bot.service}"

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo)."
  exit 1
fi

if [[ ! -d "$APP_DIR/.git" ]]; then
  echo "No git repo found in $APP_DIR"
  exit 1
fi

echo "[1/4] Pulling latest code…"
cd "$APP_DIR"
git fetch --all --prune
git pull --ff-only

echo "[2/4] Installing/refreshing Python deps…"
sudo -u "$APP_USER" -H bash -lc "
  cd \"$APP_DIR\"
  ./venv/bin/pip install -r requirements.txt
"

echo "[3/4] Restarting service…"
systemctl restart "$SERVICE_NAME"

echo "[4/4] Status:"
systemctl status "$SERVICE_NAME" --no-pager
