#!/usr/bin/env python3
"""Runs one bot and records the run in Supabase (table bot_runs) for the dashboard.
Usage: runbot.py <bot> <script.py> [args…]   e.g. runbot.py clickbot refresh.py"""
import datetime as dt
import re
import subprocess
import sys

from neo.common import BASE, ingest

SCHEDULE = {"clickbot": (11, 0)}  # IST; assignbot runs every 3 hours at :40 (02:40, 05:40 … 23:40)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def scheduled_for(bot, now):
    if bot in SCHEDULE:
        h, m = SCHEDULE[bot]
        return now.replace(hour=h, minute=m, second=0, microsecond=0)
    if bot == "assignbot":
        t = now + dt.timedelta(minutes=2)  # the slot this run belongs to: 02:40 + n×3h
        midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
        mins = (t - midnight).total_seconds() // 60
        return midnight + dt.timedelta(minutes=160 + 180 * ((mins - 160) // 180))
    return None


bot, script, args = sys.argv[1], sys.argv[2], sys.argv[3:]
now = dt.datetime.now(IST)
sf = scheduled_for(bot, now)
run_id = None
try:
    run_id = ingest({"run_start": {"bot": bot, "scheduled_for": sf.isoformat() if sf else None}}).get("id")
except Exception as e:
    print(f"could not record run start: {e}")

p = subprocess.run([str(BASE / "venv/bin/python"), str(BASE / script), *args], cwd=BASE,
                   capture_output=True, text=True)
out = (p.stdout or "") + (p.stderr or "")
sys.stdout.write(out)

lines = [re.sub(r"^\d{4}-\d\d-\d\d [\d:,]+ \w+ ", "", l) for l in out.splitlines() if l.strip()]
if p.returncode == 0 and any("skipping" in l or "nothing to recheck" in l for l in lines[-3:]):
    status = "skipped"
elif p.returncode == 0:
    status = "success"
else:
    status = "failed"
# the summary is the block the script logs at the end (starts with "Daily refresh" / "3h recheck"), else the last lines
start = max([i for i, l in enumerate(lines) if l.startswith(("Daily refresh", "3h recheck"))] or [max(0, len(lines) - 6)])
summary = "\n".join(lines[start:])[-3500:]
details = {"exit_code": p.returncode}
m = re.findall(r"marked (\d+)", summary)
if m:
    details["marked"] = sum(int(x) for x in m)
m = re.search(r"Slack to Kush: (\d+)", summary)
if m:
    details["kush_messages"] = int(m.group(1))
if run_id:
    try:
        ingest({"run_end": {"id": run_id, "status": status, "summary": summary, "details": details}})
    except Exception as e:
        print(f"could not record run end: {e}")
sys.exit(p.returncode)
