#!/usr/bin/env bash
# Turns the jobs into separate named bots (systemd timers) and installs the `neo` command.
set -e
D=/home/ubuntu/neo-automation
PY="$D/venv/bin/python"

unit() {  # name, description, command, schedule, persistent
  sudo tee /etc/systemd/system/neo-$1.service >/dev/null <<EOF
[Unit]
Description=$2
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=$D
ExecStart=$3
TimeoutStartSec=3h
EOF
  sudo tee /etc/systemd/system/neo-$1.timer >/dev/null <<EOF
[Unit]
Description=Schedule for: $2

[Timer]
OnCalendar=$4
Persistent=$5
RandomizedDelaySec=0

[Install]
WantedBy=timers.target
EOF
}

unit clickbot    "Click bot – marks Neovarsity + IITR email/WhatsApp clicks in the CRM, writes the sheet" "$PY $D/runbot.py clickbot refresh.py"   "*-*-* 11:00:00"        true
unit assignbot   "Assignment bot – every 3h: checks CRM activity + owner, fills column O, DMs Kush unassigned leads" "$PY $D/runbot.py assignbot recheck.py" "*-*-* 02/3:40:00" false
unit cleanupbot  "Cleanup bot – deletes old logs, backs up the Oracle database (keeps 4)"            "/bin/bash $D/bots/cleanup.sh" "Sun *-*-* 03:00:00" false

# the old cron lines are replaced by the timers
( crontab -l 2>/dev/null | grep -v neo-automation || true ) | crontab -

sudo install -m 755 "$D/bots/neo" /usr/local/bin/neo
sudo systemctl daemon-reload
# login bot retired: the 3-hourly assignment bot keeps the CRM login warm, and both bots DM you if a login fails
sudo systemctl disable --now neo-loginbot.timer >/dev/null 2>&1 || true
sudo rm -f /etc/systemd/system/neo-loginbot.timer /etc/systemd/system/neo-loginbot.service
for b in clickbot assignbot cleanupbot; do sudo systemctl enable --now neo-$b.timer >/dev/null 2>&1; done
echo "BOTS INSTALLED ✓"
neo status
