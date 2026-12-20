#!/usr/bin/env python3
"""Move per-recipient email history from Supabase to the Oracle database.

  migrate.py          copy every campaign, verify counts (safe to rerun)
  migrate.py --purge  after a verified copy, delete those rows from Supabase
"""
import json, os, sys, time
sys.path.insert(0, os.path.expanduser("~/neo-automation"))
from neo.common import ingest
from neo import db

HERE = os.path.dirname(os.path.abspath(__file__))
VERIFIED = os.path.join(HERE, "verified.json")


def main():
    purge = "--purge" in sys.argv
    conn = db.connect()
    seed = json.load(open(os.path.join(HERE, "campaigns_seed.json")))
    db.upsert_campaigns(conn, [dict(id=r[0], channel=r[1], program=r[2], title=r[3], status=r[4], start_at=r[5],
                                    total_count=r[6], subject=r[7], cta_links=r[8]) for r in seed])
    counts = ingest({"export_counts": True})["counts"]
    have = {r["campaign_id"]: r["n"] for r in db.query(conn, "select campaign_id, count(*) n from events where channel='email' group by 1")}
    verified = set(json.load(open(VERIFIED))) if os.path.exists(VERIFIED) else set()
    todo = [c for c, n in counts.items() if have.get(c, 0) < n]
    print(f"Supabase: {len(counts)} campaigns, {sum(counts.values())} rows. To copy: {len(todo)}", flush=True)
    t0 = time.time()
    for i, cid in enumerate(todo, 1):
        rows = ingest({"export_campaign": cid})["rows"]
        tup = [("email", cid, r[0], r[1], r[2], r[3], r[4] or 0, r[5], r[6] or 0, r[7], r[8] or 0, r[9]) for r in rows]
        db.upsert_events(conn, tup)
        if i % 25 == 0:
            print(f"  {i}/{len(todo)} campaigns, {time.time() - t0:.0f}s", flush=True)
    have = {r["campaign_id"]: r["n"] for r in db.query(conn, "select campaign_id, count(*) n from events where channel='email' group by 1")}
    bad = {c: (n, have.get(c, 0)) for c, n in counts.items() if have.get(c, 0) < n}
    ok = [c for c, n in counts.items() if have.get(c, 0) >= n]
    verified |= set(ok)
    json.dump(sorted(verified), open(VERIFIED, "w"))
    total = db.query(conn, "select count(*) n from events where channel='email'")[0]["n"]
    print(f"Oracle now has {total} email rows; verified {len(ok)}/{len(counts)} campaigns; mismatched: {bad or 'none'}", flush=True)
    if purge:
        if bad:
            print("Not purging: some campaigns did not match."); return 1
        ids = [c for c in counts if c in verified]
        deleted = 0
        for i in range(0, len(ids), 10):
            deleted += ingest({"purge_campaigns": ids[i:i + 10]}).get("deleted") or 0
        print(f"Deleted {deleted} rows from Supabase.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
