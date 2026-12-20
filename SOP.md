# SOP – Neovarsity + IITR marketing bots

Owner: Mukul Kaurani · Backup owner: Aayush Deva

Three bots, one codebase. The Click bot and the Assignment bot run on an Oracle Cloud VM; Campaign learnings runs as a Claude scheduled task.
Values in *italics* are settings (see `settings.example.json` and `config.env.example`).

## Rules that apply to every bot

1. **WebEngage is read-only.** Never create, edit, send, schedule or pause anything there.
2. **Never change a lead's owner, stage or fields** in the CRM. The only CRM write is creating a lead activity.
3. **Never message learners.** Slack messages go only to staff (Mukul, Kush).
4. **Never store or print secrets** (tokens, passwords, cookies) outside `config.env`, `state.json` and `google-sa.json` on the VM (mode 600).
5. **Sign-ins are made by a person.** The bots never type passwords or OTPs. If a session expires, the bot stops and DMs the owner.
6. When two rules conflict, the more conservative one wins: skip and flag for a human rather than write.

---

## 1. Click bot (`refresh.py`, daily 11:00 IST)

Purpose: put every WebEngage email/WhatsApp click on the lead's CRM timeline so the BDA sees it.

Rules, in order:

1. **Programs.** Only campaigns tagged *webengage_tag* (`neovarsity`, `iitr`). A campaign carrying both tags belongs to the first program in the list (Neovarsity).
2. **Window.** Only campaigns started in the last *PULL_DAYS* (10) days, status not DRAFT, with at least one successful send.
3. **Start date.** Mark clicks only for campaigns started on or after the program's *mark_from* (Neovarsity 6 Dec 2026, IITR 17 Dec 2026). Older campaigns are stored for reporting but not marked.
4. **One activity per learner + campaign + channel, ever.** Skip when:
   - the pair is already in the marking log (Supabase `v_marked_pairs`), or
   - the lead's timeline already has an activity whose note contains `WebEngage id <campaign id>`.
5. **Lead match.** The clicker's email must match a CRM lead exactly (case-insensitive; one retry). No match → row status `Pending – Manual Verification`; nothing is created.
6. **Create.** Activity type 443 *Email Link Clicked* (email) or 440 *WhatsApp Message Opened* (WhatsApp), at the click time, owner *crm_admin_owner_id*, note ≤ 999 characters: campaign, send date, subject/template, message summary, CTA clicked, context line for the BDA. `mx_Custom_2` = program label.
7. **Verify.** Re-read the timeline for up to 30 s. Not visible → `Action Failed – CRM Update Unsuccessful`.
8. **Record.** Log every pair to Supabase `crm_activity_log`; write one sheet tab per program and channel per day (`{IITR }Email Marked <date>`, `{IITR }WA Marked <date>`), rows with `Assigned to BDA = No` highlighted.
9. **Store engagement.** Campaign content and per-campaign totals to Supabase; every recipient's sent/delivered/open(read)/click status to Postgres on the VM; learner stats per channel and program to Supabase. A storage failure never blocks CRM marking.
10. **Report.** DM the owner only when something failed or needs manual verification, or storage failed.

BDA = lead owner whose email is in the program's *bda_usernames* list (or whose display name is in *extra_bda_owner_names*). Everyone else (admin, unassigned, other teams) counts as not with a BDA.

## 2. Assignment bot (`recheck.py`, every 3 h at :40 from 02:40 IST)

Purpose: check that clicked leads reach a BDA, measure how fast, and tell Kush which ones have not.

Rules, in order:

1. **Tabs.** Read every tab whose name matches `^(IITR )?(Email Marked|WA Marked|Marked) <d Mon yyyy>$`. Program comes from the prefix.
2. **Rows to recheck.** `Assigned to BDA = No`, status `Activity Marked in CRM – Sheet Updated`, marked at least 3 h ago.
3. **Rows to time.** Column O empty, `Not yet assigned…` or `click time not recorded` (at most *MAX_O_FILL* = 800 per run).
4. **Activity still there?** For each recheck row, look for the click activity on the timeline.
   - Missing, and WebEngage confirms the click → re-create it (same rules as Click bot 6–7) and append a note to the row and to the marking log.
   - Missing, and WebEngage shows no click → column J `Removed – not a click`; row excluded from Kush's list.
   - Re-create fails → row excluded this run; DM the owner.
5. **Owner.** Current owner from the CRM; BDA test as above. Now with a BDA → columns D (`BDA`), E (owner), K (`Yes`), M (`Assigned to <owner>`). Still not → M `Still unassigned – Slack sent`.
6. **Column O.** Hours (h.mm) from the click to the first *Owner Changed* activity to a BDA; `Not yet assigned` otherwise.
7. **Kush.** Build the list of rows still not with a BDA. Send it only when it differs from the last list sent (`.kush-last.json`): header with counts of new leads and leads now with BDAs, split into messages under 4,800 characters. When the list empties, send one "all clear".
8. **Report.** DM the owner only on repair failures or errors.

## 3. Campaign learnings (Claude scheduled task, daily 10:00 IST)

Rules: see `campaign-learnings/TASK.md` (the task's exact instructions). In short: Neovarsity email campaigns started 2–30 days ago with sends and no learnings row → one row each in `campaign_learnings`, every claim backed by numbers, text fields < 400 characters, notify the owner only when rows were written. Never touches the CRM, WebEngage or a browser.

---

## Stop, pause, restart (VM)

| Action | Command |
|---|---|
| Status of all bots | `neo status` |
| Run now / restart | `neo run clickbot` · `neo run assignbot` |
| Dry run (changes nothing) | `neo test clickbot` · `neo test assignbot` |
| Pause schedule | `neo stop clickbot` · `neo stop assignbot` |
| Resume | `neo start clickbot` · `neo start assignbot` |
| Stop a run in progress | `sudo systemctl stop neo-clickbot.service` |
| Test all connections | `neo check` |
| Re-sign in (WebEngage/CRM) | on the Mac: `ssh -N -L 6080:localhost:6080 oracle`; on the VM: `neo login`; open http://localhost:6080/vnc.html |

## Manual fallback

- **Click bot down:** fix the sign-in, then `neo run clickbot` – it covers the last 10 days and skips what is already marked. If the VM is down for longer: download each campaign's click report from WebEngage and add the 443/440 activity on each lead by hand.
- **Assignment bot down:** `neo run assignbot` catches up on all rows. If longer: Kush filters each Marked tab for `Assigned to BDA = No` and checks owners in the CRM.
- **Campaign learnings down:** Mukul reviews campaign results in WebEngage weekly.

## Who acts on each output

| Output | Who | By when |
|---|---|---|
| Click activity on the lead timeline | Lead's BDA | same day |
| Sheet row `Pending – Manual Verification` / `Action Failed` | Mukul | 1 working day |
| Kush's unassigned list | Kush assigns | same working day |
| Column O (time to assignment) | Mukul / AD reporting | weekly |
| Failure DM | Mukul | same day |
| Learnings row | Marketing (Mukul) | before the next send |
