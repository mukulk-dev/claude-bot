"""Storing campaign data, split between the two databases.

Supabase (small, read by the dashboard and the learnings task):
  campaigns, campaign_variations (content of every email and WhatsApp), campaign_engagement
  (per-campaign outcome counts), learners (per-person stats and program tags).
Oracle Postgres (big): every recipient of every campaign, email and WhatsApp (events table).
"""
import datetime as dt
import hashlib
import html as htmlmod
import json
import re

from . import db
from .common import ingest

PROGRAM_KEY = {"neovarsity": "neovarsity", "iitr": "iitr"}


def squash(s):
    return re.sub(r"\s+", " ", s or "").strip()


def html_text(h):
    h = re.sub(r"<(style|script)[\s\S]*?</\1>", " ", h or "", flags=re.I)
    return squash(htmlmod.unescape(re.sub(r"<[^>]+>", " ", h)))


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def campaign_row(c, d, channel):
    """c: {id, title, list, program}; d: WebEngage detail."""
    l, s = c["list"], c["list"].get("stats") or {}
    seg = d.get("segmentInclusionDto") or {}
    return {"id": c["id"], "title": c["title"], "status": l.get("status"), "start_at": l.get("startDate"),
            "category": l.get("category"), "campaign_type": d.get("campaignType") or "PROMOTIONAL",
            "audience": {k: seg.get(k) or ([] if k != "logicalOperator" else None)
                         for k in ("segmentIds", "userListIds", "logicalOperator", "compositeSegmentIds")} if seg else None,
            "created_by": d.get("createdByUser"), "frequency_capping": bool(d.get("applyFrequencyCapping")),
            "total_count": (l.get("sentStatus") or {}).get("totalCount") or 0, "delivered": s.get("delivered") or 0,
            "opens": s.get("uniqueViews") or s.get("open") or s.get("read") or 0, "clicks": s.get("click") or 0,
            "bounces": s.get("bounce") or 0, "unsubscribes": s.get("unsubscribe") or 0, "spam": s.get("spam") or 0,
            "conversions": s.get("clickThroughConversion") or 0, "revenue": s.get("clickThroughRevenue") or 0,
            "raw": {"list": l}, "fetched_at": now(), "channel": channel, "program": c["program"]["key"]}


def variation_rows(c, d, channel):
    rows = []
    for v in d.get("variations") or []:
        if channel == "email":
            h = v.get("html") or ""
            hrefs = [x for x in re.findall(r"href=[\"']([^\"']+)[\"']", h, re.I) if x.startswith("http")]
            rows.append({"campaign_id": c["id"], "variation_id": v.get("id"), "name": v.get("name"), "channel": "email",
                         "subject": v.get("subject"), "preheader": v.get("pretextHeader"),
                         "from_name": v.get("fromName"), "from_email": v.get("fromEmail"),
                         "ctas": list(dict.fromkeys(hrefs))[:20], "link_count": len(hrefs),
                         "body_text": html_text(h)[:20000], "body_html": h})
        else:
            t = v.get("template") or {}
            if not isinstance(t, dict):
                t = {}
            msg = t.get("message") or ""
            for i, val in enumerate(t.get("templateData") or [], 1):
                msg = msg.replace("{{%d}}" % i, squash(str(val)))
            buttons = []
            for bd in (t.get("buttonDetails") or []):
                if isinstance(bd, str):  # some templates store a plain label
                    buttons.append({"text": bd, "type": None, "url": None})
                    continue
                for b in ((bd or {}).get("buttons") or []) if isinstance(bd, dict) else []:
                    if isinstance(b, dict):
                        buttons.append({"text": b.get("buttonText"), "type": b.get("buttonType") or b.get("type"),
                                        "url": b.get("buttonUrlContent")})
            urls = [b["url"] for b in buttons if b.get("url")]
            rows.append({"campaign_id": c["id"], "variation_id": v.get("id") or "default", "name": v.get("name"),
                         "channel": "whatsapp", "template_name": t.get("templateName"), "buttons": buttons,
                         "ctas": urls, "link_count": len(urls), "body_text": msg[:20000],
                         "subject": t.get("templateName")})
    return rows


def store(conn, camps, channel):
    """Save content (Supabase) + every recipient (Oracle) for pulled campaigns.
    camps: [{id, title, list, program, detail, rows}] where rows are WebEngage list-users tuples."""
    if not camps:
        return 0
    ingest({"table": "campaigns", "rows": [campaign_row(c, c["detail"], channel) for c in camps]})
    vr = [v for c in camps for v in variation_rows(c, c["detail"], channel)]
    for i in range(0, len(vr), 200):
        ingest({"table": "campaign_variations", "rows": vr[i:i + 200]})
    meta = []
    for c in camps:
        vs = variation_rows(c, c["detail"], channel)
        v = vs[0] if vs else {}
        meta.append({"id": c["id"], "channel": channel, "program": c["program"]["key"], "title": c["title"],
                     "status": c["list"].get("status"), "start_at": c["list"].get("startDate"),
                     "total_count": (c["list"].get("sentStatus") or {}).get("totalCount") or 0,
                     "subject": v.get("subject"), "template_name": v.get("template_name"), "cta_links": v.get("ctas")})
    db.upsert_campaigns(conn, meta)
    n, ts = 0, now()
    for c in camps:
        tup = [(channel, c["id"], r[0], r[1], r[2], r[3], r[4] or 0, r[5], r[6] or 0, r[7], 0, ts) for r in c["rows"] if r[0]]
        n += db.upsert_events(conn, tup)
        # recent email detail is also kept in Supabase (the campaign-learnings task reads it); trimmed after 40 days
        if channel == "email" and start_recent(c["list"].get("startDate")):
            et = [[c["id"], *r] for r in c["rows"] if r[0]]
            for i in range(0, len(et), 1000):
                ingest({"table": "events_tuples", "rows": et[i:i + 1000]})
    return n


KEEP_DAYS = 40


def start_recent(s):
    try:
        st = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return st > dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_DAYS)
    except Exception:
        return False


def trim_supabase(conn):
    """Delete per-recipient email rows from Supabase for campaigns older than KEEP_DAYS,
    but only where the Oracle copy has at least as many rows."""
    counts = ingest({"export_counts": True})["counts"]
    if not counts:
        return 0
    ora = {r["campaign_id"]: (r["n"], r["start_at"]) for r in db.query(conn, """
        select e.campaign_id, count(*) n, max(c.start_at) start_at from events e left join campaigns c on c.id = e.campaign_id
        where e.channel = 'email' and e.campaign_id = any(%s) group by 1""", (list(counts),))}
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_DAYS)
    old = [cid for cid, n in counts.items()
           if cid in ora and ora[cid][0] >= n and ora[cid][1] is not None and ora[cid][1] < cutoff]
    deleted = 0
    for i in range(0, len(old), 10):
        deleted += ingest({"purge_campaigns": old[i:i + 10]}).get("deleted") or 0
    return deleted


# ---------------------------------------------------------------- summaries pushed to Supabase
def push_campaign_engagement(conn, campaign_ids=None):
    sql = "select * from v_campaign_engagement" + (" where campaign_id = any(%s)" if campaign_ids else "")
    rows = db.query(conn, sql, (list(campaign_ids),) if campaign_ids else None)
    out = [dict(r, updated_at=now()) for r in rows]
    for i in range(0, len(out), 1000):
        ingest({"table": "campaign_engagement", "rows": out[i:i + 1000]})
    return len(out)


LEARNERS_SQL = """
with e as (
  select ev.*, c.program from events ev left join campaigns c on c.id = ev.campaign_id
), s as (
  select email,
    array_agg(distinct program order by program) filter (where program is not null) programs,
    count(*) filter (where channel='email' and sent_at > now() - interval '7 days') e7,
    count(*) filter (where channel='email' and sent_at > now() - interval '30 days') e30,
    count(*) filter (where channel='email' and sent_at > now() - interval '90 days') e90,
    count(*) filter (where channel='email') etot,
    count(*) filter (where channel='email' and open_count > 0) eopn,
    count(*) filter (where channel='email' and click_count > 0) eclk,
    max(last_open_at) filter (where channel='email') lo,
    max(last_click_at) filter (where channel='email') lc,
    count(*) filter (where channel='whatsapp') wtot,
    count(*) filter (where channel='whatsapp' and open_count > 0) wread,
    count(*) filter (where channel='whatsapp' and click_count > 0) wclk,
    max(last_click_at) filter (where channel='whatsapp') wlc,
    count(*) filter (where click_count > 0 and sent_at > now() - interval '30 days') c30,
    count(*) filter (where click_count > 0 and sent_at > now() - interval '60 days') c60,
    count(*) filter (where click_count > 0 and sent_at > now() - interval '90 days') c90,
    count(*) filter (where open_count > 0 and sent_at > now() - interval '30 days') o30,
    bool_or(channel='email' and (message_status ilike 'unsub%' or message_status ilike 'bounc%' or message_status ilike 'fail%')) sup
  from e group by email)
select email, programs,
  case when programs = array['iitr','neovarsity'] then 'Both' when programs = array['iitr'] then 'IITR'
       when programs = array['neovarsity'] then 'Neovarsity' end programme,
  e7 emails_7d, e30 emails_30d, e90 emails_90d, etot emails_total, eopn opened_campaigns, eclk clicked_campaigns,
  lo last_open_at, lc last_click_at, wtot wa_total, wread wa_read, wclk wa_clicked, wlc last_wa_click_at,
  round(e7 * 3 + e30 - 5 * least(1, c30), 1) fatigue_score,
  case when sup then 'Suppressed'
       when c60 >= 2 then 'Hot'
       when e7 >= 3 or e30 >= 8 then 'Over-Communicated'
       when c90 >= 1 or o30 >= 3 then 'Warm'
       when etot + wtot >= 10 and eopn + wread = 0 then 'Unresponsive'
       else 'Cold' end segment,
  coalesce(sup, false) suppressed
from s where email <> ''
"""


def push_learners(conn, full=False):
    """Recompute every learner on Oracle; send Supabase only the rows that changed since the last push."""
    with conn.cursor() as cur:
        cur.execute("create table if not exists learners_pushed (email text primary key, h text)")
    conn.commit()
    rows = db.query(conn, LEARNERS_SQL)
    old = {} if full else {r["email"]: r["h"] for r in db.query(conn, "select email, h from learners_pushed")}
    send, hashes = [], []
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, (dt.datetime, dt.date)):
                r[k] = v.isoformat()
            elif v is not None and not isinstance(v, (str, int, float, bool, list)):
                r[k] = float(v)
        h = hashlib.md5(json.dumps(r, sort_keys=True, default=str).encode()).hexdigest()
        if old.get(r["email"]) != h:
            send.append(dict(r, updated_at=now()))
            hashes.append((r["email"], h))
    for i in range(0, len(send), 2000):
        ingest({"table": "learners", "rows": send[i:i + 2000]})
    if hashes:
        import psycopg2.extras
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, "insert into learners_pushed (email, h) values %s "
                                                "on conflict (email) do update set h = excluded.h", hashes)
        conn.commit()
    seg = {}
    for r in rows:
        seg[r["segment"]] = seg.get(r["segment"], 0) + 1
    ingest({"snapshot": {"kind": "learner_segments", "payload": seg}})
    return len(rows), len(send)
