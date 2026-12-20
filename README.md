# Neovarsity + IITR marketing bots

| Bot | What | Where / when |
|---|---|---|
| Click bot (`refresh.py`) | Reads WebEngage email + WhatsApp clicks (read-only) and adds a click activity on each lead in the CRM; daily sheet tabs; stores engagement | Oracle Cloud VM, daily 11:00 IST |
| Assignment bot (`recheck.py`) | Rechecks clicked leads' owner, fills time-to-BDA, sends Kush the unassigned list, repairs missing click activities | Oracle Cloud VM, every 3 h at :40 |
| Campaign learnings (`campaign-learnings/TASK.md`) | Writes one learnings row per Neovarsity email campaign | Claude scheduled task, daily 10:00 IST |

Owner: Mukul Kaurani · Backup: Aayush Deva

- Rules: [SOP.md](SOP.md)
- Changes: [CHANGELOG.md](CHANGELOG.md)
- APIs: [api-inventory.yaml](api-inventory.yaml)
- Settings (masked): [settings.example.json](settings.example.json), [config.env.example](config.env.example)

## Layout

```
refresh.py            click bot
recheck.py            assignment bot
runbot.py             wrapper: records each run (start, end, result) for the status dashboard
check.py              connection test (neo check)
login.sh / login.py   browser sign-in on the VM through noVNC (a person signs in)
neo/common.py         settings, headless browser, WebEngage + CRM clients, Sheets, Slack
neo/store.py          saving campaign content, engagement and learner stats
neo/db.py             Postgres on the VM
db/                   schema, one-off migration and history backfill
bots/                 systemd timers, the `neo` command, weekly cleanup + backup
edge/neo-ingest/      Supabase edge function the bots write through
campaign-learnings/   the scheduled task's instructions
```

## Setup on a new VM

1. `install.sh` (Python venv, Playwright Chromium), `db/setup.sh` (Postgres).
2. Copy `config.env.example` → `config.env` and `settings.example.json` → `settings.json`, fill in, `chmod 600`.
3. Put the Google service-account key at `google-sa.json` (`chmod 600`).
4. `neo login` and sign in to WebEngage and the CRM (a person does this).
5. `bash bots/install-bots.sh`, then `neo check`.

Never commit `config.env`, `settings.json`, `state.json`, `google-sa.json` or anything in `logs/` or `backups/` (see `.gitignore`).

## Known gap

The deployed `neo-ingest` function still has the ingest token written inline; this repo's version reads it from the `INGEST_TOKEN` function secret. Switch-over pending (needs the secret set in the Supabase dashboard).
