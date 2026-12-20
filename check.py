#!/usr/bin/env python3
"""Quick health check: logins, Supabase, Google Sheet, Slack. Changes nothing (Slack sends you one test DM)."""
import sys
from neo.common import S, Browser, CRM, CFG, WebEngage, ingest, notify_owner, sheets

ok = True
def step(name, fn):
    global ok
    try:
        r = fn()
        print(f"✓ {name}" + (f": {r}" if r else ""))
    except Exception as e:
        ok = False
        print(f"✗ {name}: {e}")

with Browser() as br:
    step("WebEngage login", lambda: WebEngage(br).check())
    step("CRM login", lambda: CRM(br).check())
step("Supabase (neo-ingest)", lambda: f"{len(ingest({'read': 'wa_click_times', 'campaign_ids': ['x']})['rows'])} rows test read")
def _oracle_db():
    from neo import db
    return f"{db.query(db.connect(), 'select count(*) n from campaigns')[0]['n']} campaigns stored"
step("Oracle database", _oracle_db)
step("Google Sheet", lambda: sheets().get(spreadsheetId=CFG.get("SHEET_ID") or S["sheet_id"],
                                         fields="properties.title").execute()["properties"]["title"])
if "--no-slack" not in sys.argv:
    step("Slack DM to you", lambda: "sent" if notify_owner("✅ Neovarsity Oracle server: Slack test message.") else (_ for _ in ()).throw(RuntimeError("not sent – check SLACK_BOT_TOKEN")))
print("\nALL GOOD" if ok else "\nSome checks failed – send me a screenshot.")
