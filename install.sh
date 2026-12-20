#!/usr/bin/env bash
# Installs everything on the Oracle server. Safe to run again.
set -e
cd "$(dirname "$0")"
chmod 600 config.env settings.json 2>/dev/null || true
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv xvfb x11vnc novnc websockify fonts-liberation >/dev/null
[ -d venv ] || python3 -m venv venv
./venv/bin/pip install -q --upgrade pip
./venv/bin/pip install -q playwright==1.49.1 requests google-api-python-client google-auth
sudo ./venv/bin/python -m playwright install-deps chromium >/dev/null
./venv/bin/python -m playwright install chromium
chmod +x login.sh refresh.py recheck.py check.py runbot.py bots/neo bots/cleanup.sh
mkdir -p logs
echo "INSTALL DONE ✓  Next: bash db/setup.sh (database), neo login (sign-ins), bash bots/install-bots.sh (schedules)"
