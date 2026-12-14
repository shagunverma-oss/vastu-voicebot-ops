# Vastu Voicebot Ops

The ops dashboard for the six Vastu collection voicebots. The full build plan is in [PLAN.md](PLAN.md), and the approved Phase 1 plan is in [PHASE1_PLAN.md](PHASE1_PLAN.md).

**Status: Phase 1 is built.** It has the calendar engine, the per-call columns, the upload builder and the validation screen. Nothing calls Sarvam.

## Setup (Windows)

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
```

## Use

```powershell
.venv\Scripts\python -m app.cli stage-table                     # 5 sample loans, 1 Jan - 31 Mar 2027
.venv\Scripts\python -m app.cli build --date 2027-01-12         # drafts from the synthetic portfolio -> out\uploads
.venv\Scripts\python -m app.cli validate FILE.csv --bot prerep_1a
.venv\Scripts\python -m app.cli client-file FILE.xlsx --type allocation
.venv\Scripts\python -m uvicorn app.web.main:app --port 8765    # validation screen
```

- Without `DATABASE_URL`, the app uses SQLite in `out\dev.db`.
- With Docker, `docker compose up` runs Postgres and the app, and applies the migrations on start.

## Where things live

| Path | What |
|---|---|
| `config/bots.yaml` | The 6 bots, the live agent deny-list, committed versions (all null = draft) |
| `config/calendar.yaml` | Which bot calls on which day. Edit this, not the code |
| `config/cohorts/*.json` | Upload headers per bot. **Provisional**: replace with the real Cohort Configs |
| `config/client_files.yaml` | Client file column names. Formats marked `TBC` are guesses |
| `config/dispositions/*.yaml`, `config/nudges.yaml` | Disposition priority and the 20 nudges (all pending) |
| `app/calendar/` | `speech.py` (the one date formatter) and `engine.py` (`stage_for`) |
| `app/ledger/columns.py` | PTP columns, representation date, per-call row |
| `app/portfolio.py`, `app/synthetic.py` | Client files to loan states, the day-by-day simulator, and the synthetic Jan-Mar 2027 portfolio |
| `app/uploads/builder.py` | One Sarvam-ready CSV per bot per day, plus a manifest |
| `app/validation/` | Client-file and upload validators |
| `app/web/` | The validation screen |
| `docs/sarvam_api.md` | What the Sarvam API offers and the risks (for Phase 3) |
| `private/` | Real client files go here. Git ignores this folder |

## Rules the code enforces

- Live agent IDs fail the tests.
- Pre-due uses 0 retries.
- `Oriya` becomes `Odia`.
- Dates are sent as speech text.
- `last_ptp_dates` is never blank.
- Money fields are never blank (a waiver of 0 is written as `0`).
- Rows with payment links or UPI IDs are blocked.
- Loans that are DNC, paid, or cleared and thanked are excluded.
- CLI output is ASCII only.
