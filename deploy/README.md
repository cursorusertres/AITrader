## Deployment (Linux server, systemd)

### 1) Requirements
- **Ubuntu 22.04/24.04**
- **Python 3.11+**
- If you use `charts.renderer: tv_lightweight` you must install Playwright browsers on the server.

### 2) Get the project on the server (recommended: git)
Target path: `/opt/anal2`

#### Option A (recommended): git clone
1) Create a private repo (GitHub/GitLab) and push this project there.
2) On the server:

```bash
sudo apt-get update -y
sudo apt-get install -y git
sudo mkdir -p /opt
cd /opt
sudo git clone <YOUR_REPO_URL> anal2
```

If the repo is private and uses SSH, ensure your server/user has access (deploy key or your SSH key).

#### Option B: upload ZIP
You can still upload a zip, but updates will be harder than `git pull`.

### 3) Configure environment
- Copy `env.example` to `.env` in the project root:
  - `/opt/anal2/.env`
- Fill at least:
  - `TELEGRAM_BOT_TOKEN`
- Optional (depends on enabled features in `src/config/config.yaml`):
  - `COINALYZE_API_KEY`, `CRYPTOPANIC_API_KEY`
  - `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`
  - `BYBIT_API_KEY` / `BYBIT_API_SECRET`

### 4) Create venv & install deps
From `/opt/anal2`:

```bash
python3.11 -m venv venv
./venv/bin/python -m pip install -U pip
./venv/bin/pip install -r requirements.txt
```

#### Playwright (only if charts use `tv_lightweight`)
```bash
./venv/bin/python -m playwright install --with-deps chromium
```

### 5) Create directories for runtime files
The bot writes runtime files to:
- `logs/` (example: `logs/signals.log`)
- `out/` (charts, journal, etc.)

Create them and set permissions:

```bash
mkdir -p logs out
chown -R anal2:anal2 logs out
```

### 6) Install systemd service
- Copy `deploy/systemd/anal2-bot.service` to `/etc/systemd/system/anal2-bot.service`
- Edit the paths/user if needed
- Enable & start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now anal2-bot.service
sudo systemctl status anal2-bot.service
```

### 8) Updating the bot (git pull + restart)
From the server:

```bash
sudo bash /opt/anal2/deploy/update_server.sh
```

### 7) Logs / troubleshooting
```bash
journalctl -u anal2-bot.service -f
```

Bot-specific logs:
- `/opt/anal2/logs/signals.log`
- `/opt/anal2/bot.log` / `/opt/anal2/bot_debug.log` (if configured)

