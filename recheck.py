#!/usr/bin/env python3
"""Daily 3h assignment recheck for leads marked by the daily refresh.

Reads every "Email Marked …", "WA Marked …" and older "Marked …" tab, rechecks
unassigned leads in the CRM (read-only: no CRM activity is created or changed),
fills column O (time from click to BDA assignment), DMs Kush the full list of
still-unassigned leads, and updates the sheet.
Run:  ./venv/bin/python recheck.py [--dry-run]
"""
import datetime as dt
import re
import sys
import time

from neo.common import (S, PROGRAMS, program_by_prefix, CFG, IST, slack_dm, MARKED_OK, Browser, CRM, SessionExpired,
                        ingest_read, notify_owner, now_ist, parse_iso, session_expired_message, setup_log,
                        sheets, slack_dm_chunks)

DRY = "--dry-run" in sys.argv
log = setup_log("recheck")
SHEET_ID = CFG.get("SHEET_ID") or S["sheet_id"]
KUSH = CFG.get("KUSH_SLACK_ID") or S["slack_assigner_id"]
MAX_O_FILL = int(CFG.get("MAX_O_FILL", "800"))
TAB_RE = re.compile(r"^(?:IITR )?(Email Marked|WA Marked|Marked) (\d{1,2} [A-Z][a-z]{2} \d{4})$")
O_HEADER = "Time to BDA Assignment (from click)"
OWNER_RE = re.compile(r"Lead Owner changed from (.*?) to (.*?) by (.*)$", re.S)
ORANGE_FREE = {"red": 1, "green": 1, "blue": 1}


def col(row, i):
    return row[i].strip() if len(row) > i and row[i] is not None else ""


def parse_marked_at(s):
    s = (s or "").strip()
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d %b %Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d %b %Y, %H:%M"):
        try:
            return dt.datetime.strptime(s, f).replace(tzinfo=IST)
        except ValueError:
            pass
    d = parse_iso(s)
    return d


def hm(minutes):
    minutes = max(0, int(minutes))
    return f"{minutes // 60}.{minutes % 60:02d}"


def short_campaign(name):
    m = re.match(r"^ama_[a-z]+_(.+?)_december\d+$", name or "")
    return m.group(1) if m else (name or "")[:40]


def short_owner(o):
    return (o or "none").replace("@" + S.get("staff_email_domain", ""), "")




def verify_and_repair(br, crm, rows, leads, acts):
    """Before anyone is told about a lead, make sure its CRM activity really exists.
    Missing + the learner really clicked -> re-create the activity (same note format as the daily
    refresh, original click time). Missing + not a click -> exclude. Returns {id(row): result}."""
    from neo.common import ADMIN_OWNER_ID, WebEngage, human_ist, ingest
    from refresh import email_note, wa_note
    out, missing = {}, []
    for x in rows:
        lead = leads.get(x["email"], (None, None))[0]
        if not lead or not x["cid"]:
            continue
        aid = "443" if x["ch"] == "email" else "440"
        if not any(str(a.get("activityId")) == aid and f"WebEngage id {x['cid']}" in (a.get("activityNote") or "")
                   for a in acts.get(lead["leadUuid"], [])):
            missing.append((x, lead))
    if not missing:
        return out
    log.info(f"{len(missing)} rows have no CRM activity – checking WebEngage clicks")
    we, camps = WebEngage(br), {}
    logs = []
    for x, lead in missing:
        kind = "emails" if x["ch"] == "email" else "whatsapp-messages"
        if x["cid"] not in camps:
            try:
                d = we.detail(kind, x["cid"])
                start = parse_iso(d.get("startDate"))
                clicks = {r[0].lower(): r[7] for r in we.users(kind, x["cid"], start) if r[6]}
                camps[x["cid"]] = {"id": x["cid"], "title": d.get("title") or x["name"], "start": start,
                                   "program": x["prog"], "detail": d, "clicks": clicks}
            except Exception as e:
                camps[x["cid"]] = {"error": str(e)}
        c = camps[x["cid"]]
        if "error" in c:
            out[id(x)] = ("failed", f"WebEngage: {c['error'][:100]}")
            continue
        click_at = c["clicks"].get(x["email"])
        if not click_at:
            out[id(x)] = ("not_click",)
            log.info(f"{x['email']} {x['cid']}: no activity and not a click – excluded")
            continue
        if DRY:
            out[id(x)] = ("remarked", "DRY-RUN")
            continue
        v = (c["detail"].get("variations") or [{}])[0]
        note, link = email_note(c, v) if x["ch"] == "email" else wa_note(c, v.get("template") or {})
        aid = 443 if x["ch"] == "email" else 440
        s, new_id, txt = crm.create_activity(lead["leadUuid"], aid, {
            "ActivityTime": click_at, "ActivityNote": note[:999], "mx_Custom_1": link,
            "mx_Custom_2": x["prog"]["label"], "OwnerId": ADMIN_OWNER_ID})
        found = None
        if s == 200:
            for _ in range(10):
                lst = crm.activities_many([lead["leadUuid"]], [aid])[lead["leadUuid"]]
                found = next((a for a in lst if a.get("leadActivityUuid") == new_id or
                              f"WebEngage id {x['cid']}" in (a.get("activityNote") or "")), None)
                if found:
                    break
                time.sleep(3)
        if found:
            out[id(x)] = ("remarked", found["leadActivityUuid"])
            owner = ((lead.get("owner") or {}).get("email") or "").lower()
            logs.append({"email": x["email"], "campaign_id": x["cid"], "channel": x["ch"],
                         "crm_activity_uuid": found["leadActivityUuid"], "note": f"re-marked {now_ist():%Y-%m-%d}",
                         "row": {"processed_at": dt.datetime.now(dt.timezone.utc).isoformat(), "email": x["email"],
                         "campaign_id": x["cid"], "campaign_name": c["title"], "channel": x["ch"],
                         "crm_lead_uuid": lead["leadUuid"], "crm_ownership": "Admin / Unassigned",
                         "lead_owner": owner or None, "assigned": False, "is_test": False, "sheet_updated": True,
                         "activity_time": click_at, "existing_activity": False, "crm_activity_marked": True,
                         "crm_activity_uuid": found["leadActivityUuid"], "outcome": MARKED_OK,
                         "action_taken": f"Re-created {aid} activity (original missing in CRM)",
                         "remarks": f"re-marked by 3h recheck; marked_at={now_ist().isoformat()}; event_at={click_at}"}})
            log.info(f"{x['email']} {x['cid']}: activity re-created {found['leadActivityUuid']}")
        else:
            out[id(x)] = ("failed", f"HTTP {s}: {txt[:100]}" if s != 200 else "not visible within 30s")
            log.warning(f"{x['email']} {x['cid']}: re-create failed {out[id(x)][1]}")
    if logs:
        try:  # one marked row per lead+campaign: update it (or insert if there is none)
            ingest({"remark": logs})
        except Exception as e:  # never lose the rest of the run over the log
            log.error(f"Supabase log for re-marked activities failed: {e}")
    return out


def main():
    t0 = time.time()
    sh = sheets()
    meta = sh.get(spreadsheetId=SHEET_ID, fields="sheets(properties,conditionalFormats)").execute()
    tabs = []
    for s in meta["sheets"]:
        p = s["properties"]
        m = TAB_RE.match(p["title"])
        if m:
            tabs.append({"title": p["title"], "sid": p["sheetId"], "kind": m.group(1), "date": m.group(2),
                         "prog": program_by_prefix(p["title"]),
                         "cols": p["gridProperties"]["columnCount"], "cf": s.get("conditionalFormats") or []})
    if not tabs:
        log.info("no marked tabs")
        return
    vals = sh.values().batchGet(spreadsheetId=SHEET_ID, ranges=[f"'{t['title']}'!A1:O" for t in tabs]).execute()
    for t, vr in zip(tabs, vals["valueRanges"]):
        t["rows"] = vr.get("values") or []

    # ---- column O on tabs that do not have it yet
    struct = []
    for t in tabs:
        if len(t["rows"]) <= 1:
            continue
        if t["cols"] < 15:
            struct.append({"appendDimension": {"sheetId": t["sid"], "dimension": "COLUMNS", "length": 15 - t["cols"]}})
            t["cols"] = 15
        if col(t["rows"][0], 14) != O_HEADER:
            struct += [
                {"copyPaste": {"source": {"sheetId": t["sid"], "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 13, "endColumnIndex": 14},
                               "destination": {"sheetId": t["sid"], "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 14, "endColumnIndex": 15},
                               "pasteType": "PASTE_FORMAT"}},
                {"updateCells": {"start": {"sheetId": t["sid"], "rowIndex": 0, "columnIndex": 14},
                                 "rows": [{"values": [{"userEnteredValue": {"stringValue": O_HEADER}}]}],
                                 "fields": "userEnteredValue"}},
                {"repeatCell": {"range": {"sheetId": t["sid"], "startRowIndex": 1, "startColumnIndex": 14, "endColumnIndex": 15},
                                "cell": {"userEnteredFormat": {"numberFormat": {"type": "TEXT"}}},
                                "fields": "userEnteredFormat.numberFormat"}}]
            for i, rule in enumerate(t["cf"]):
                if any(r.get("endColumnIndex") == 14 for r in rule.get("ranges", [])):
                    for r in rule["ranges"]:
                        if r.get("endColumnIndex") == 14:
                            r["endColumnIndex"] = 15
                    struct.append({"updateConditionalFormatRule": {"index": i, "sheetId": t["sid"], "rule": rule}})
    if struct and not DRY:
        sh.batchUpdate(spreadsheetId=SHEET_ID, body={"requests": struct}).execute()
        log.info(f"added/extended column O ({len(struct)} requests)")

    # ---- decide which rows to look at
    now = now_ist()
    recheck, ofill, young = [], [], []
    for t in tabs:
        ch = "whatsapp" if t["kind"] == "WA Marked" else "email"
        for i, r in enumerate(t["rows"][1:], start=2):
            email = col(r, 0).lower()
            if not email:
                continue
            item = {"tab": t, "prog": t["prog"], "row": i, "ch": ch, "n": col(r, 13), "email": email, "name": col(r, 1), "cid": col(r, 2),
                    "owner": col(r, 4), "status": col(r, 9), "k": col(r, 10), "marked_at": col(r, 11),
                    "m": col(r, 12), "o": col(r, 14)}
            if item["k"] == "No" and item["status"].replace("-", "–") == MARKED_OK:
                ma = parse_marked_at(item["marked_at"])
                if ma and now - ma < dt.timedelta(hours=3):
                    young.append(item)
                else:
                    recheck.append(item)
            o = item["o"]
            if not o or o.startswith("Not yet assigned") or "click time not recorded" in o:
                ofill.append(item)
    if len(ofill) > MAX_O_FILL:
        log.info(f"column O: {len(ofill)} rows need filling, doing {MAX_O_FILL} this run")
        ofill = sorted(ofill, key=lambda x: x in recheck, reverse=True)[:MAX_O_FILL]
    log.info(f"recheck {len(recheck)} rows, under 3h {len(young)}, column O fill {len(ofill)}")
    if not recheck and not ofill:
        msg = f"3h recheck {now:%d %b %Y}: nothing to recheck" + (f" ({len(young)} rows still under 3h)" if young else "")
        log.info(msg)
        return

    # ---- CRM lookups (read-only)
    with Browser() as br:
        crm = CRM(br)
        crm.check()
        emails = list({x["email"] for x in recheck + ofill})
        leads = crm.find_leads(emails)
        names = {pg["key"]: set(pg["extra_bda_names"]) for pg in PROGRAMS}
        for lead, _ in leads.values():
            ow = (lead or {}).get("owner") or {}
            for pg in PROGRAMS:
                if (ow.get("email") or "").lower() in pg["bdas"] and ow.get("fullName"):
                    names[pg["key"]].add(ow["fullName"].strip())
        uuids = list({leads[x["email"]][0]["leadUuid"] for x in ofill + recheck if leads[x["email"]][0]})
        acts = crm.activities_many(uuids, [286, 443, 440]) if uuids else {}
        repaired = verify_and_repair(br, crm, recheck, leads, acts)
    wa_ids = list({x["cid"] for x in ofill if x["ch"] == "whatsapp" and x["cid"]})
    wa_click = {(r["email"], r["campaign_id"]): parse_iso(r.get("click_at"))
                for r in (ingest_read("wa_click_times", wa_ids) if wa_ids else [])}

    def cur_owner(x):
        lead = leads.get(x["email"], (None, None))[0]
        ow = (lead or {}).get("owner") or {}
        return lead, (ow.get("email") or "").lower(), (ow.get("fullName") or "").strip()

    # ---- column O
    updates = {}  # (title,row,col) -> value

    for x in ofill:
        lead, oemail, oname = cur_owner(x)
        if not lead:
            continue
        is_bda_now = oemail in x["prog"]["bdas"]
        bda_names = names[x["prog"]["key"]]
        alist = acts.get(lead["leadUuid"], [])
        if x["ch"] == "email":
            a = next((a for a in alist if str(a.get("activityId")) == "443" and
                      f"WebEngage id {x['cid']}" in (a.get("activityNote") or "")), None)
            click = parse_iso(a.get("activityTime")) if a else None
        else:
            click = wa_click.get((x["email"], x["cid"]))
        if not click:
            val = "Assigned to BDA (click time not recorded)" if is_bda_now else "Not yet assigned (click time not recorded)"
        else:
            changes = []
            for a in alist:
                if str(a.get("activityId")) != "286":
                    continue
                m = OWNER_RE.search(a.get("activityNote") or "")
                at = parse_iso(a.get("activityTime"))
                if m and at:
                    changes.append((at, m.group(1).strip(), m.group(2).strip()))
            changes.sort()
            after = [c for c in changes if c[0] >= click]
            owner_at_click_bda = (after[0][1] in bda_names) if after else is_bda_now
            if owner_at_click_bda:
                val = "Already assigned before click"
            else:
                first = next((c for c in after if c[2] in bda_names), None)
                if first:
                    val = hm((first[0] - click).total_seconds() // 60)
                else:
                    val = "Assigned to BDA (time not found)" if is_bda_now else "Not yet assigned"
            if (val == "Already assigned before click" or re.fullmatch(r"\d+\.\d\d", val)) and not is_bda_now:
                val += f" – later moved off BDA to {short_owner(oemail or oname)}"
        if val != x["o"]:
            updates[(x["tab"]["title"], x["row"], "O")] = val

    # ---- recheck results
    newly, still = [], []
    for x in recheck:
        rep = repaired.get(id(x))
        if rep:
            T, R = x["tab"]["title"], x["row"]
            if rep[0] == "remarked":
                updates[(T, R, "G")] = "Re-created activity (original was missing in CRM)"
                updates[(T, R, "N")] = (x.get("n", "") + f"; re-marked {now:%d %b %Y} – activity {rep[1]}").lstrip("; ")
            elif rep[0] == "not_click":
                updates[(T, R, "J")] = "Removed – not a click (activity not in CRM)"
                updates[(T, R, "M")] = "Excluded from Slack – not a click"
                continue
            else:  # failed: do not send Kush a lead without an activity
                updates[(T, R, "M")] = "Activity missing in CRM – re-mark failed, not sent"
                continue
        lead, oemail, oname = cur_owner(x)
        if not lead:
            still.append((x, x["owner"]))
            continue
        if oemail in x["prog"]["bdas"]:
            newly.append(x)
            m_val = f"Assigned to {oemail}" + (" (after Slack)" if x["m"].startswith("Still unassigned") else "")
            updates[(x["tab"]["title"], x["row"], "D")] = "BDA"
            updates[(x["tab"]["title"], x["row"], "E")] = oemail
            updates[(x["tab"]["title"], x["row"], "K")] = "Yes"
            updates[(x["tab"]["title"], x["row"], "M")] = m_val
            x["new_owner"] = oemail
        else:
            still.append((x, oemail or x["owner"]))
            updates[(x["tab"]["title"], x["row"], "M")] = "Still unassigned – Slack sent"
            if oemail and oemail != x["owner"].lower():
                updates[(x["tab"]["title"], x["row"], "E")] = oemail

    # ---- Slack to Kush (before writing the sheet)
    # Runs every 3 hours: Kush gets the list only when it changed since his last message.
    import json as _json
    from neo.common import LOG_DIR
    last_file = LOG_DIR / ".kush-last.json"
    try:
        last = {tuple(k) for k in _json.loads(last_file.read_text())["keys"]}
    except Exception:
        last = set()
    cur = {(x["email"], x["cid"], x["ch"]) for x, _ in still}
    new_since, gone_since = cur - last, last - cur
    n_msgs, kush_note = 0, ""
    if still and not new_since and not gone_since:
        kush_note = "no change since Kush's last message – not sent again"
    elif not still and last:
        if not DRY:
            slack_dm(KUSH, f"Update {now:%d %b %H:%M}: all {len(last)} leads from my last message are now with BDAs. Nothing unassigned right now.")
            last_file.write_text(_json.dumps({"keys": [], "at": now.isoformat()}))
        n_msgs = 1
    if still and (new_since or gone_since):
        rep = [s for s in still if s[0]["m"].startswith("Still unassigned")]
        lines, last_grp = [], None
        order = {pg["key"]: i for i, pg in enumerate(PROGRAMS)}
        for x, ow in sorted(still, key=lambda s: (order[s[0]["prog"]["key"]], dt.datetime.strptime(s[0]["tab"]["date"], "%d %b %Y"), s[0]["ch"], s[0]["email"])):
            grp = f"*{x['prog']['label']} · {x['tab']['date']} – {'WhatsApp' if x['ch'] == 'whatsapp' else 'Email'}*"
            if grp != last_grp:
                lines.append(grp)
                last_grp = grp
            obs = " (deactivated account)" if ow.endswith(".obsolete") else ""
            since = f" (flagged since {x['tab']['date']})" if x["m"].startswith("Still unassigned") else ""
            lines.append(f"• {x['email']} — {'WhatsApp' if x['ch'] == 'whatsapp' else 'Email'} — "
                         f"{short_campaign(x['name'])} — {short_owner(ow)}{obs}, {x['marked_at']}{since}")
        header = (f"Unassigned leads (Neovarsity + IITR) – {now:%d %b %H:%M}: {len(still)} still not owned by a BDA. "
                  f"Since my last message: {len(new_since)} new" + (f", {len(gone_since)} now with BDAs or resolved" if gone_since else "") + ".")
        if not DRY:
            n_msgs = slack_dm_chunks(KUSH, lines, header)
            last_file.write_text(_json.dumps({"keys": sorted(cur), "at": now.isoformat()}))
        log.info(f"Slack to Kush: {n_msgs} message(s)")

    # ---- write the sheet
    if updates and not DRY:
        data = [{"range": f"'{t}'!{c}{r}", "values": [[v]]} for (t, r, c), v in updates.items()]
        for i in range(0, len(data), 2000):
            sh.values().batchUpdate(spreadsheetId=SHEET_ID, body={"valueInputOption": "RAW", "data": data[i:i + 2000]}).execute()
        # tabs that colour rows with a static fill instead of a conditional rule
        clear = [{"repeatCell": {"range": {"sheetId": x["tab"]["sid"], "startRowIndex": x["row"] - 1, "endRowIndex": x["row"],
                                           "startColumnIndex": 0, "endColumnIndex": x["tab"]["cols"]},
                                 "cell": {"userEnteredFormat": {"backgroundColor": ORANGE_FREE}},
                                 "fields": "userEnteredFormat.backgroundColor"}}
                 for x in newly if not x["tab"]["cf"]]
        if clear:
            sh.batchUpdate(spreadsheetId=SHEET_ID, body={"requests": clear}).execute()
        log.info(f"sheet: {len(updates)} cells updated")

    # ---- report
    lines = [f"3h recheck, Neovarsity + IITR, {now:%d %b %Y} ({'DRY RUN, ' if DRY else ''}{int(time.time() - t0)}s, Oracle server)"]
    for t in tabs:
        rc = [x for x in recheck if x["tab"] is t]
        if not rc and not any(x["tab"] is t for x in young):
            continue
        nw = [x for x in newly if x["tab"] is t]
        st = [s for s in still if s[0]["tab"] is t]
        mins = []
        for x in nw:
            m = re.match(r"^(\d+)\.(\d\d)", updates.get((t["title"], x["row"], "O"), x["o"]))
            if m:
                mins.append(int(m.group(1)) * 60 + int(m.group(2)))
        mins.sort()
        med = f", median click→BDA {hm(mins[len(mins) // 2])}" if mins else ""
        lines.append(f"• {t['title']}: rechecked {len(rc)}, newly assigned {len(nw)}{med}, "
                     f"still unassigned {len(st)} ({sum(1 for s in st if not s[0]['m'].startswith('Still'))} new), "
                     f"under 3h {sum(1 for x in young if x['tab'] is t)}")
    lines.append(f"• Slack to Kush: {n_msgs} message(s)" + (f" ({kush_note})" if kush_note else "") if still else "• All rechecked leads are now with BDAs")
    lines.append(f"• Column O filled/updated: {sum(1 for k in updates if k[2] == 'O')}")
    if repaired:
        kinds = [r[0] for r in repaired.values()]
        lines.append(f"• CRM activity was missing for {len(kinds)} rows: re-created {kinds.count('remarked')}, "
                     f"not a real click (excluded) {kinds.count('not_click')}, failed {kinds.count('failed')}"
                     + (" – failed ones were NOT sent to Kush" if "failed" in kinds else ""))
    msg = "\n".join(lines)
    log.info(msg)
    # you only hear from the bot when something needs you (the dashboard shows every run)
    if repaired and any(r[0] == "failed" for r in repaired.values()):
        notify_owner(":warning: Assignment bot: some CRM activities were missing and could not be re-created.\n" + msg)


if __name__ == "__main__":
    try:
        main()
    except SessionExpired as e:
        log.error(f"session expired: {e}")
        notify_owner(session_expired_message("3h recheck", e))
        sys.exit(2)
    except Exception as e:
        log.exception("recheck failed")
        notify_owner(f":x: 3h recheck (Neovarsity + IITR) failed on the Oracle server: {e}\nLog: ~/neo-automation/logs/")
        sys.exit(1)
