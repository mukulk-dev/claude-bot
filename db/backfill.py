#!/usr/bin/env python3
"""One-off history backfill (WebEngage is only read, never changed).

Stores every Neovarsity and IITR email + WhatsApp campaign that the Oracle database does not have yet:
content -> Supabase, every recipient -> Oracle. Safe to rerun; it skips what is already stored.
  backfill.py [--channel email|whatsapp] [--limit N]
"""
import os, sys, time
sys.path.insert(0, os.path.expanduser("~/neo-automation"))
from neo.common import PROGRAMS, Browser, WebEngage, parse_iso, setup_log
from neo import db, store

log = setup_log("backfill")
args = sys.argv[1:]
only = args[args.index("--channel") + 1] if "--channel" in args else None
limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 10 ** 6
KINDS = [("email", "emails"), ("whatsapp", "whatsapp-messages")]


def main():
    conn = db.connect()
    have = {(r["channel"], r["campaign_id"]) for r in db.query(conn, "select distinct channel, campaign_id from events")}
    todo = []
    with Browser() as br:
        we = WebEngage(br)
        we.check()
        for ch, kind in KINDS:
            if only and ch != only:
                continue
            seen = set()
            for prog in PROGRAMS:
                for x in we.campaigns(kind, prog["tag"], pages=300):
                    cid = x.get("id")
                    if not cid or cid in seen:
                        continue
                    seen.add(cid)
                    if x.get("status") == "DRAFT" or not (x.get("sentStatus") or {}).get("successCount"):
                        continue
                    if (ch, cid) in have:
                        continue
                    st = parse_iso(x.get("startDate"))
                    if st:
                        todo.append((ch, kind, {"id": cid, "title": x.get("title"), "start": st, "list": x, "program": prog}))
            log.info(f"{ch}: {len(seen)} campaigns listed")
    todo = todo[:limit]
    log.info(f"to backfill: {len(todo)} campaigns")
    t0, total = time.time(), 0
    for i in range(0, len(todo), 8):  # small chunks so the bots can take the browser between chunks
        chunk = todo[i:i + 8]
        with Browser() as br:
            we = WebEngage(br)
            for ch, kind, c in chunk:
                try:
                    c["detail"] = we.detail(kind, c["id"])
                    c["rows"] = we.users(kind, c["id"], c["start"])
                except Exception as e:  # WebEngage sometimes errors on one old campaign: skip it, keep going
                    c["skip"] = str(e)[:150]
                    log.warning(f"skipped {ch} {c['id']}: {c['skip']}")
        for ch in ("email", "whatsapp"):
            for c in [c for cch, _, c in chunk if cch == ch and "skip" not in c]:
                try:
                    total += store.store(conn, [c], ch)
                except Exception as e:  # one odd campaign must not stop the backfill
                    conn.rollback()
                    log.warning(f"skipped {ch} {c['id']}: {e}")
        log.info(f"{min(i + 8, len(todo))}/{len(todo)} campaigns, {total} recipient rows, {time.time() - t0:.0f}s")
    n = store.push_campaign_engagement(conn)
    tot, changed = store.push_learners(conn)
    log.info(f"done: {total} rows; campaign summaries {n}; learners {tot} ({changed} updated in Supabase)")


if __name__ == "__main__":
    main()
