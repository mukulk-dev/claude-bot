# Changelog

All changes made by Mukul Kaurani with Claude (AI assistant). Approver: Mukul (no separate approver yet – open decision for AD).

| Date (IST) | Bot | What changed | Why |
|---|---|---|---|
| 2026-12-06 (approx.) | Click bot | CRM marking of Neovarsity email clicks starts (activity 443), as a scheduled Claude task on Mukul's laptop. | BDAs could not see email clicks on the lead. |
| 2026-12-16 (approx.) | Click bot | WhatsApp clicks marked too (activity 440). | Same, for WhatsApp. |
| 2026-12-16 – 17 | Click, Assignment | Moved from the laptop to an Oracle Cloud VM (headless browser, systemd timers). | Run when the laptop is off. |
| 2026-12-17 | Assignment bot | 3-hour recheck of owner, column O (hours from click to BDA), unassigned list to Kush. | Measure and speed up assignment. |
| 2026-12-17 | Click, Assignment | IITR added (campaigns from 17 Dec), own BDA list, `IITR ` sheet tabs. | Same process for IITR. |
| 2026-12-17 | Campaign learnings | Task created. | Record what worked per campaign. |
| 2026-12-18 | Click, Assignment | CRM sign-in handling fixed (single session file, save after each token refresh, no parallel refresh). | Session was being revoked. |
| 2026-12-18 | Assignment bot | Check and repair of missing click activities; Kush messaged only when the list changes; owner DMs only on failures. | 18 activities were found missing. |
| 2026-12-18 | Click bot | Schedule 11:00 IST daily; assignment bot every 3 h at :40; separate login bot retired. | Requested schedule. |
| 2026-12-18 | Campaign learnings | Moved to 10:00 IST. | Before the click bot. |
| 2026-12-18 | Click bot | Per-recipient engagement moved from Supabase to Postgres on the VM; WhatsApp engagement and content stored; campaigns and learners tagged Neovarsity / IITR / Both; Supabase keeps 40 days of email detail; weekly DB backup. | Supabase free-plan size limit; WhatsApp reporting. |
| 2026-12-18 | All | Staff emails and internal IDs moved out of code into `settings.json` (not committed); code published to GitHub. | Bot Auditor intake. |
| 2026-12-20 | Click bot, backfill | Google Sheets calls now retry automatically on temporary Google errors; the history backfill skips a campaign WebEngage cannot return instead of stopping. The day's two IITR tabs (186 rows) were rebuilt from the marking log the same afternoon; all 186 CRM activities had already been created. | Google Sheets returned "service unavailable" at 11:19. |
