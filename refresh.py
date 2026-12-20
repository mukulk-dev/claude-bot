#!/usr/bin/env python3
"""Daily refresh + CRM marking for EMAIL clicks and WHATSAPP clicks, for every program in PROGRAMS
(Neovarsity and IITR): same CRM, same sheet, separate tabs per program.

WebEngage is READ-ONLY here: this script only reads from it.
Run:  ./venv/bin/python refresh.py            (normal)
      ./venv/bin/python refresh.py --dry-run  (pull + decide, but create/write nothing)
"""
import datetime as dt
import html as htmlmod
import re
import sys
import time

from neo.common import (S, ADMIN_OWNER_ID, PROGRAMS, CFG, MARKED_OK, Browser, CRM, SessionExpired,
                        WebEngage, fmt_ist, human_ist, ingest, ingest_read, notify_owner, now_ist,
                        parse_iso, session_expired_message, setup_log, sheets, tab_date)
from neo import db, store

DRY = "--dry-run" in sys.argv
log = setup_log("refresh")
PULL_DAYS = int(CFG.get("PULL_DAYS", "10"))
SHEET_ID = CFG.get("SHEET_ID") or S["sheet_id"]
HEADERS = ["Lead Email ID", "WebEngage Campaign Name", "WebEngage Campaign ID", "CRM Ownership", "Lead Owner",
           "Existing Marketing Activity", "Action Taken", "CRM Activity Marked", "Sheet Updated", "Status",
           "Assigned to BDA (Yes/No)", "Marked At (IST)", "3h Recheck", "Remarks"]
SOCIAL = re.compile(r"unsubscribe|facebook|instagram|linkedin|twitter|youtube|x\.com|mailto:|webengage\.com/(?!.*redirect)", re.I)


def clean_vars(s):
    s = re.sub(r"\{\{[^{}]*first_name[^{}]*\}\}", "<first name>", s or "")
    return re.sub(r"\{\{[^{}]*\}\}", "…", s)


def squash(s):
    return re.sub(r"\s+", " ", s or "").strip()


def html_text(h):
    h = re.sub(r"<(style|script)[\s\S]*?</\1>", " ", h or "", flags=re.I)
    return squash(htmlmod.unescape(re.sub(r"<[^>]+>", " ", h)))


def email_cta(h):
    for href, inner in re.findall(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>([\s\S]*?)</a>", h or "", re.I):
        if href.startswith("http") and not SOCIAL.search(href):
            return href, squash(html_text(inner))[:60]
    return "", ""


def trim(s, n):
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def email_note(c, v):
    subj = squash(clean_vars(v.get("subject")))
    body = clean_vars(html_text(v.get("html")))
    body = re.sub(r"^(Hi|Hey|Dear)\s+[^,]{0,40},\s*", "", body)
    href, txt = email_cta(v.get("html"))
    head = (f"{c['program']['label']} email click. Campaign: {c['title']} (WebEngage id {c['id']}), sent {human_ist(c['start'])}. "
            f"Subject: \"{subj}\". ")
    tail = (f" CTA clicked: \"{txt or 'email link'}\" ({trim(href, 90)}). "
            f"Context for BDA: learner clicked this email - warm interest in the topic; use it as the follow-up opener.")
    room = 990 - len(head) - len(tail) - len("Email offered: ")
    return head + "Email offered: " + trim(body, max(room, 80)) + tail, href


def wa_note(c, t):
    msg = squash(clean_vars(t.get("message")))
    for i, val in enumerate(t.get("templateData") or [], 1):  # fill {{1}} style placeholders if any
        msg = msg.replace("{{%d}}" % i, squash(str(val)))
    bd = (t.get("buttonDetails") or [{}])[0]
    btn = (((bd.get("buttons") or [{}])[0] if isinstance(bd, dict) else {"buttonText": str(bd)}) or {})
    if not isinstance(btn, dict):
        btn = {}
    bt, bu = btn.get("buttonText") or "button", btn.get("buttonUrlContent") or ""
    head = (f"{c['program']['label']} WhatsApp click. Campaign: {c['title']} (WebEngage id {c['id']}), sent {human_ist(c['start'])}. "
            f"Template: {t.get('templateName')}. ")
    tail = (f" Button clicked: \"{bt}\" ({trim(bu, 90)}). Context for BDA: learner tapped \"{bt}\" on this "
            f"WhatsApp - warm interest in the topic; use it as the follow-up opener.")
    room = 990 - len(head) - len(tail) - len("Message: ")
    return head + "Message: " + trim(msg, max(room, 80)) + tail, (bu or t.get("templateName") or "")


def pick_campaigns(we, kind, prog, seen):
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=PULL_DAYS)
    out = []
    for x in we.campaigns(kind, prog["tag"]):
        if x.get("id") in seen:  # campaign carries two program tags: it belongs to the first program
            continue
        seen.add(x.get("id"))
        st = parse_iso(x.get("startDate"))
        if not st or st < since or x.get("status") == "DRAFT":
            continue
        if not (x.get("sentStatus") or {}).get("successCount"):
            continue
        out.append({"id": x["id"], "title": x.get("title"), "start": st, "list": x, "program": prog})
    return out


def campaign_row(c, d):
    l, s = c["list"], c["list"].get("stats") or {}
    seg = d.get("segmentInclusionDto") or {}
    return {"id": c["id"], "title": c["title"], "status": l.get("status"), "start_at": l.get("startDate"),
            "category": l.get("category"), "campaign_type": d.get("campaignType") or "PROMOTIONAL",
            "audience": {k: seg.get(k) or ([] if k != "logicalOperator" else None)
                         for k in ("segmentIds", "userListIds", "logicalOperator", "compositeSegmentIds")} if seg else None,
            "created_by": d.get("createdByUser"), "frequency_capping": bool(d.get("applyFrequencyCapping")),
            "total_count": (l.get("sentStatus") or {}).get("totalCount") or 0, "delivered": s.get("delivered") or 0,
            "opens": s.get("uniqueViews") or s.get("open") or 0, "clicks": s.get("click") or 0,
            "bounces": s.get("bounce") or 0, "unsubscribes": s.get("unsubscribe") or 0, "spam": s.get("spam") or 0,
            "conversions": s.get("clickThroughConversion") or 0, "revenue": s.get("clickThroughRevenue") or 0,
            "raw": {"list": l}, "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat()}


def variation_rows(c, d):
    rows = []
    for v in d.get("variations") or []:
        h = v.get("html") or ""
        hrefs = [x for x in re.findall(r"href=[\"']([^\"']+)[\"']", h, re.I) if x.startswith("http")]
        rows.append({"campaign_id": c["id"], "variation_id": v.get("id"), "name": v.get("name"),
                     "subject": v.get("subject"), "preheader": v.get("pretextHeader"),
                     "from_name": v.get("fromName"), "from_email": v.get("fromEmail"),
                     "ctas": list(dict.fromkeys(hrefs))[:20], "link_count": len(hrefs),
                     "body_text": html_text(h)[:20000], "body_html": h})
    return rows


def write_tab(sh, title, rows):
    meta = sh.get(spreadsheetId=SHEET_ID, fields="sheets.properties").execute()
    existing = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
    if title in existing:  # re-run on the same day: append below what is there
        sh.values().append(spreadsheetId=SHEET_ID, range=f"'{title}'!A1", valueInputOption="RAW",
                           insertDataOption="INSERT_ROWS", body={"values": rows}).execute()
        return existing[title]
    r = sh.batchUpdate(spreadsheetId=SHEET_ID, body={"requests": [{"addSheet": {"properties": {
        "title": title, "gridProperties": {"rowCount": max(100, len(rows) + 20), "columnCount": 14,
                                           "frozenRowCount": 1}}}}]}).execute()
    sid = r["replies"][0]["addSheet"]["properties"]["sheetId"]
    sh.values().update(spreadsheetId=SHEET_ID, range=f"'{title}'!A1", valueInputOption="RAW",
                       body={"values": [HEADERS] + rows}).execute()
    n = len(rows) + 1
    sh.batchUpdate(spreadsheetId=SHEET_ID, body={"requests": [
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0,
                                  "endColumnIndex": 14},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                        "fields": "userEnteredFormat.textFormat.bold"}},
        {"setBasicFilter": {"filter": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": n,
                                                 "startColumnIndex": 0, "endColumnIndex": 14}}}},
        {"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [{"sheetId": sid, "startRowIndex": 1, "endRowIndex": 5000, "startColumnIndex": 0,
                        "endColumnIndex": 14}],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": '=$K2="No"'}]},
                            "format": {"backgroundColor": {"red": 1, "green": 0.898, "blue": 0.8}}}}}},
        {"autoResizeDimensions": {"dimensions": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 0,
                                                 "endIndex": 14}}}]}).execute()
    return sid


def main():
    t0 = time.time()
    with Browser() as br:
        we, crm = WebEngage(br), CRM(br)
        we.check()
        crm.check()
        log.info("logins OK")

        # ---------------- 1. WebEngage pull
        pulled = {}
        for ch, kind in (("email", "emails"), ("whatsapp", "whatsapp-messages")):
            camps, seen_ids = [], set()
            for prog in PROGRAMS:
                camps += pick_campaigns(we, kind, prog, seen_ids)
            for c in camps:
                c["detail"] = we.detail(kind, c["id"])
                c["rows"] = we.users(kind, c["id"], c["start"])
                log.info(f"{c['program']['label']} {ch} {c['id']} {c['title']}: {len(c['rows'])} rows, "
                         f"{sum(1 for r in c['rows'] if r[6])} clickers")
            pulled[ch] = camps

        stored = {}
        if not DRY:
            # content -> Supabase, every recipient (email + WhatsApp) -> Oracle database
            try:
                conn = db.connect()
                for ch in ("email", "whatsapp"):
                    stored[ch] = store.store(conn, pulled[ch], ch)
                n = store.push_campaign_engagement(conn, [c["id"] for ch in pulled for c in pulled[ch]])
                trimmed = store.trim_supabase(conn)
                log.info(f"stored recipients {stored}; campaign summaries pushed {n}; old Supabase rows trimmed {trimmed}")
            except Exception as e:  # storage problems must not stop CRM marking
                log.exception("storing campaign data failed")
                stored["error"] = str(e)[:200]

        # ---------------- 2. CRM marking
        mark = {ch: [c for c in pulled[ch] if c["start"] >= parse_iso(c["program"]["mark_from"])] for ch in pulled}
        ids = [c["id"] for ch in mark for c in mark[ch]]
        done = {(r["channel"], r["campaign_id"], r["email"]) for r in ingest_read("marked_pairs", ids)} if ids else set()
        pairs = []
        for ch in ("email", "whatsapp"):
            for c in mark[ch]:
                seen = set()
                for r in c["rows"]:
                    e = (r[0] or "").lower()
                    if r[6] and e and e not in seen and (ch, c["id"], e) not in done:
                        seen.add(e)
                        pairs.append({"ch": ch, "c": c, "email": e, "click_at": r[7]})
        log.info(f"pairs to process: {len(pairs)}")

        leads = crm.find_leads([p["email"] for p in pairs]) if pairs else {}
        uu = {ch: list({leads[p["email"]][0]["leadUuid"] for p in pairs if p["ch"] == ch and leads[p["email"]][0]})
              for ch in ("email", "whatsapp")}
        acts = {"email": crm.activities_many(uu["email"], [443]) if uu["email"] else {},
                "whatsapp": crm.activities_many(uu["whatsapp"], [440]) if uu["whatsapp"] else {}}

        logs, tab_rows = [], {(pg["key"], ch): [] for pg in PROGRAMS for ch in ("email", "whatsapp")}
        for p in pairs:
            ch, c, e = p["ch"], p["c"], p["email"]
            lead, err = leads[e]
            owner = ((lead or {}).get("owner") or {}).get("email") or ""
            is_bda = owner.lower() in c["program"]["bdas"]
            row = {"processed_at": dt.datetime.now(dt.timezone.utc).isoformat(), "email": e, "campaign_id": c["id"],
                   "campaign_name": c["title"], "channel": ch, "crm_lead_uuid": (lead or {}).get("leadUuid"),
                   "crm_ownership": "BDA" if is_bda else "Admin / Unassigned", "lead_owner": owner or None,
                   "assigned": is_bda, "is_test": False, "sheet_updated": True,
                   "activity_time": p["click_at"], "existing_activity": False, "crm_activity_marked": False}
            act_id = 443 if ch == "email" else 440
            if not lead:
                row.update(outcome="Pending – Manual Verification", action_taken="Lead not found in CRM",
                           remarks=f"lookup: {err}")
            elif any(f"WebEngage id {c['id']}" in (a.get("activityNote") or "") for a in acts[ch].get(lead["leadUuid"], [])):
                row.update(outcome="Ignored – Activity Already Exists", existing_activity=True,
                           action_taken="Skipped - activity already on timeline", crm_activity_marked=True)
            elif DRY:
                row.update(outcome="DRY RUN – would mark", action_taken=f"Would create {act_id}")
            else:
                if ch == "email":
                    v = (c["detail"].get("variations") or [{}])[0]
                    note, link = email_note(c, v)
                else:
                    note, link = wa_note(c, (c["detail"].get("variations") or [{}])[0].get("template") or {})
                s, aid, txt = crm.create_activity(lead["leadUuid"], act_id, {
                    "ActivityTime": p["click_at"], "ActivityNote": note[:999], "mx_Custom_1": link,
                    "mx_Custom_2": c["program"]["label"], "OwnerId": ADMIN_OWNER_ID})
                found = None
                if s == 200:
                    for _ in range(10):
                        lst = crm.activities_many([lead["leadUuid"]], [act_id])[lead["leadUuid"]]
                        found = next((a for a in lst if a.get("leadActivityUuid") == aid or
                                      f"WebEngage id {c['id']}" in (a.get("activityNote") or "")), None)
                        if found:
                            break
                        time.sleep(3)
                if found:
                    row.update(outcome=MARKED_OK, crm_activity_marked=True, crm_activity_uuid=found["leadActivityUuid"],
                               action_taken=f"Created {act_id} {'Email Link Clicked' if ch == 'email' else 'WhatsApp Message Opened'} activity")
                else:
                    row.update(outcome="Action Failed – CRM Update Unsuccessful", action_taken=f"Create {act_id} failed",
                               remarks=f"HTTP {s}: {txt}" if s != 200 else "not visible on timeline within 30s")
            marked_at = now_ist()
            extra = row.pop("remarks", "")
            row["remarks"] = (f"assigned={'BDA' if is_bda else 'unassigned'}; marked_at={marked_at.isoformat()}; "
                              f"owner={owner or 'none'}; event_at={p['click_at']}" + (f"; {extra}" if extra else ""))
            logs.append(row)
            ok = row["outcome"] == MARKED_OK
            tab_rows[(c["program"]["key"], ch)].append([e, c["title"], c["id"], row["crm_ownership"], owner,
                                 "Yes" if row["existing_activity"] else "No", row["action_taken"],
                                 "Yes" if row["crm_activity_marked"] else "No", "Yes", row["outcome"],
                                 "Yes" if is_bda else "No", fmt_ist(marked_at),
                                 "Pending" if (ok and not is_bda) else "",
                                 f"Click {fmt_ist(parse_iso(p['click_at']), '%d %b %Y %H:%M')} IST" +
                                 (f"; activity {row.get('crm_activity_uuid')}" if row.get("crm_activity_uuid") else "") +
                                 (f"; {extra}" if extra else "")])
            log.info(f"{c['program']['label']} {ch} {c['id']} {e}: {row['outcome']}")
            row["_program"] = c["program"]["key"]

        if logs and not DRY:
            for i in range(0, len(logs), 500):
                ingest({"log": [{k: v for k, v in l.items() if not k.startswith("_")} for l in logs[i:i + 500]]})

    # ---------------- 3. Sheet tabs (one pair of tabs per program)
    links = {}
    if not DRY and any(tab_rows.values()):
        sh = sheets()
        for pg in PROGRAMS:
            for ch, name in (("email", "Email Marked"), ("whatsapp", "WA Marked")):
                rows = tab_rows[(pg["key"], ch)]
                if rows:
                    sid = write_tab(sh, f"{pg['tab_prefix']}{name} {tab_date()}", rows)
                    links[(pg["key"], ch)] = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid={sid}"

    # ---------------- 4. refresh learners
    learners = None
    if not DRY:
        try:
            total, changed = store.push_learners(db.connect())
            learners = f"{total} learners, {changed} updated in Supabase"
        except Exception as e:
            log.warning(f"learner stats failed: {e}")
            stored["error"] = stored.get("error") or f"learner stats: {str(e)[:200]}"

    # ---------------- 5. report
    lines = [f"Daily refresh {tab_date()} ({'DRY RUN, ' if DRY else ''}{int(time.time() - t0)}s, Oracle server)"]
    worth = False
    for pg in PROGRAMS:
        lines.append(f"*{pg['label']}*")
        for ch, nm in (("email", "Email"), ("whatsapp", "WhatsApp")):
            camps = [c for c in pulled[ch] if c["program"] is pg]
            rows = [l for l in logs if l["channel"] == ch and l["_program"] == pg["key"]]
            cnt = lambda o: sum(1 for l in rows if l["outcome"].startswith(o))
            un = sum(1 for l in rows if l["outcome"] == MARKED_OK and not l["assigned"])
            worth |= bool(cnt("Action Failed") or cnt("Pending"))  # only problems reach you
            lines.append(f"• {nm}: {len(camps)} campaigns / {sum(len(c['rows']) for c in camps)} rows pulled; "
                         f"marked {cnt('Activity Marked')}, already existed {cnt('Ignored')}, failed {cnt('Action Failed')}, "
                         f"pending manual {cnt('Pending')}; unassigned awaiting 3h recheck {un}"
                         + (f" — {links[(pg['key'], ch)]}" if (pg["key"], ch) in links else ""))
    if learners is not None:
        lines.append(f"• learners: {learners}")
    if stored.get("error"):
        lines.append(f"• storing campaign data failed: {stored['error']}")
    msg = "\n".join(lines)
    log.info(msg)
    if worth:
        notify_owner(":warning: Click bot: some clicks could not be marked in the CRM.\n" + msg)
    elif stored.get("error"):
        notify_owner(":warning: Click bot marked the CRM fine, but storing campaign data failed.\n" + msg)


if __name__ == "__main__":
    try:
        main()
    except SessionExpired as e:
        log.error(f"session expired: {e}")
        notify_owner(session_expired_message("daily refresh", e))
        sys.exit(2)
    except Exception as e:
        log.exception("refresh failed")
        notify_owner(f":x: Daily refresh (Neovarsity + IITR) failed on the Oracle server: {e}\nLog: ~/neo-automation/logs/")
        sys.exit(1)
