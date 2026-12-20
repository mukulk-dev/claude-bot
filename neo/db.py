"""Oracle-side Postgres (database "neo", local socket, peer auth as ubuntu).

Holds the heavy per-recipient data (email + WhatsApp). Supabase keeps only summaries.
"""
import json
import psycopg2
import psycopg2.extras

EVENT_COLS = ("channel", "campaign_id", "email", "message_status", "sent_at", "delivered_at",
              "open_count", "last_open_at", "click_count", "last_click_at", "conversions", "fetched_at")


def connect():
    c = psycopg2.connect(dbname="neo")
    c.autocommit = False
    return c


def upsert_events(conn, rows, page=2000):
    """rows: tuples in EVENT_COLS order. Later values win; counts never go down."""
    if not rows:
        return 0
    sql = f"""insert into events ({','.join(EVENT_COLS)}) values %s
      on conflict (channel, campaign_id, email) do update set
        message_status = coalesce(excluded.message_status, events.message_status),
        sent_at = coalesce(excluded.sent_at, events.sent_at),
        delivered_at = coalesce(excluded.delivered_at, events.delivered_at),
        open_count = greatest(excluded.open_count, events.open_count),
        last_open_at = greatest(excluded.last_open_at, events.last_open_at),
        click_count = greatest(excluded.click_count, events.click_count),
        last_click_at = greatest(excluded.last_click_at, events.last_click_at),
        conversions = greatest(excluded.conversions, events.conversions),
        fetched_at = excluded.fetched_at"""
    # same key twice in one statement is an error: keep the last
    d = {}
    for r in rows:
        d[(r[0], r[1], r[2])] = r
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, sql, list(d.values()), page_size=page)
    conn.commit()
    return len(d)


def upsert_campaigns(conn, rows):
    """rows: dicts with id, channel, program, title, status, start_at, total_count, subject, template_name, cta_links"""
    if not rows:
        return 0
    cols = ("id", "channel", "program", "title", "status", "start_at", "total_count", "subject", "template_name", "cta_links")
    vals = [tuple(json.dumps(r.get(k)) if k == "cta_links" and r.get(k) is not None else r.get(k) for k in cols) for r in rows]
    sql = f"""insert into campaigns ({','.join(cols)}) values %s on conflict (id) do update set
      {', '.join(f'{k} = coalesce(excluded.{k}, campaigns.{k})' for k in cols[1:])}, updated_at = now()"""
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, sql, vals)
    conn.commit()
    return len(vals)


def query(conn, sql, args=None):
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, args)
        return cur.fetchall()
