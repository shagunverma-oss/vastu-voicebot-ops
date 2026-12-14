# Vastu Voicebot Ops: Phase 1 plan (for approval)

**Date:** 11 Dec 2026
**Sources:** `Vastu_Voicebot_Dashboard_BUILD_PLAN_v2.md` (copied in as `PLAN.md`) and the approval PDF "Vastu Collection Voicebot Flows - Jan to Mar 2027".
**Scope:** Phase 1 only (BUILD_PLAN section 7). No Sarvam calls, no network, nothing that touches a live agent. I stop after Phase 1 and report.

---

## 1. What I found before planning

| Finding | Effect on the plan |
|---|---|
| The project folder is empty and is not a git repo. | I start from scratch. I'll run `git init` but won't commit unless you ask. |
| **The input files in BUILD_PLAN 0.6 are not on this laptop.** I searched C: and D: and found none of: `Cohort Configs/*.json`, the `*_ChangeLog.md` files, `predue_reports.py`, `build_predue_dec.py`, `rep_9dec_report.py`, `bx*_report.py`, `na_overrides.json`, the December pre-due uploads and exports, or the 9 Dec representation cohort. (The file ledger is from 27 Nov, so it doesn't list them either.) | Acceptance checks 1 and 2 (rebuild the 9 Dec upload with 5,622 rows, rebuild the December pre-due counts) **can't run until you give me these files**. Everything else can be built now. Section 5 covers how. |
| There is an older automation in `D:\WORK\voice bot\automation` (Aug to Nov pre-due). It has a SQLite ledger, `rules.yaml`, date and language formatting in `common.py`, and a `sarvam.py` client. That client calls Sarvam endpoints with an `X-API-Key` header: cohort upload, campaign status, and an analytics `attempts` feed. | This is useful context. I'll **read it, not import it**, and copy the speech-date and language handling ideas. It suggests a Sarvam REST API exists and that we once had a key, which partly answers open question 1. That matters for Phase 3, not now. |
| Python 3.13 and Docker are installed. Python 3.11, Postgres and LibreOffice are not. | I'll target Python 3.11 or later (develop on 3.13, with a 3.11 Docker image). Postgres runs in Docker Compose. LibreOffice isn't needed until Phase 2 reports. |

---

## 2. What Phase 1 delivers

### 2.1 Repo skeleton
Layout as in BUILD_PLAN section 4: `app/`, `app/calendar/`, `app/ledger/`, `app/validation/`, `app/uploads/`, `config/`, `docs/`, `legacy/`, `tests/`, `web/`. Also:
- `docker-compose.yml` (api + Postgres);
- `pyproject.toml` (FastAPI, SQLAlchemy 2, Alembic, pandas, openpyxl, msoffcrypto-tool, PyYAML, Jinja2, pytest);
- `.env.example`;
- a `.gitignore` that keeps out `private/`, `.env` and every real client file.

`legacy/` and `docs/bots/` stay empty placeholders until you give me the files.

### 2.2 Configs (data, not code)
- **`config/bots.yaml`:** the 6 bots from section 0.2, with key, stage label, agent name, agent ID, extra required columns, nudge IDs (from the PDF) and `committed_version: null` (every bot is a draft today). It also has a `live_agent_ids` deny-list with `Updated-Tes-8a41e181-dc51` and `Representat-7e4da22e-c407`. A test fails if any bot key points at one of those IDs.
- **`config/cohorts/<bot>.json`:** I'll write these from section 0.2 for now. **When you give me the real `Cohort Configs/*.json`, those replace mine.** They are the source of truth for the exact header order and spelling.
- **`config/calendar.yaml`:** the Jan, Feb and Mar 2027 windows as rules that apply to any month. The three buckets are `current`, `1-29` and `30-59`. Each window has a cycle (5 or 10 or both), a start day, an end day (a number or `month_end`), a bot and a `message_stage`. Example:
  ```yaml
  current:
    - {bot: predue,      cycle: 5,  from: 1,  to: 5}
    - {bot: predue,      cycle: 10, from: 6,  to: 10}
    - {bot: prerep_1a,   cycle: 5,  from: 6,  to: 9,  requires: bounced_on_due}
    - {bot: prerep_1a,   cycle: 10, from: 11, to: 14, requires: bounced_on_due}
    - {bot: postrep_1b,  cycle: 5,  from: 10, to: 11, requires: bounced_on_represent}
    ...
    - {bot: charges_1c,  cycle: 5,  from: 12, to: month_end, requires: bounced_on_represent}
  "1-29":
    - {bot: dpd_prebounce, cycle: both, from: 1, to: 4}
    - {bot: dpd_overdue,   cycle: both, from: 3,  to: 15, message_stage: reminder}
    - {bot: dpd_overdue,   cycle: both, from: 16, to: 25, message_stage: legal_warning}
    - {bot: dpd_overdue,   cycle: both, from: 26, to: month_end, message_stage: field_visit}
  ```
  A small `overlap_policy` key decides the 3rd and 4th (see decision D1).
- **`config/dispositions/<bot>.yaml`:** the priority list from 0.5 (a bot-specific code appears only in its own bot's file), the flags, and the follow-up routing (cash → pickup, waiver → waiver list, death → DNC, human_callback → callback). Phase 1 only loads and validates these. Phase 2 uses them.
- **`config/nudges.yaml`:** the 20 nudges from the PDF, all `pending`. Phase 1 only stores them. The launch guard comes later.

### 2.3 Speech-date formatter (`app/calendar/speech.py`)
- `speech_date(d)` returns `13th December 2026`. It handles 1st, 2nd, 3rd, 11th, 12th, 13th, 21st, 22nd, 23rd and 31st.
- `speech_date_list([d1, d2])` returns `8th December and 11th December`, and `-` when the list is empty.
- It accepts dates, ISO strings, Excel serial numbers and `dd-mm-yyyy` input. Its output is always speech text.
- The tests cover every ordinal, a leap year, and 28, 30 and 31-day months.

### 2.4 Calendar engine (`app/calendar/engine.py`)
- `stage_for(loan_state, call_date) -> StageResult | None`
- `StageResult` holds the bot key, `message_stage` (DPD Overdue only), and the reason the loan was included or excluded. The reason feeds the validation screen and the stage table.
- `loan_state` comes from `loan_month_state`: cycle, bucket or segment, `bounced_on_due`, `bounced_on_represent`, `cycle_status`, `paid_on`, `dnc`, and `thanked_on`.
- **Exclusion runs first**, in this order: DNC, then paid on or before the call date, then cycle cleared and already thanked. After that, the window lookup in `calendar.yaml`.
- `cycle_status = cleared` with no thank-you yet gives one `dpd_overdue` call (the thank-you). After that, no calls that month.
- **Tests:**
  - every row of the Jan, Feb and Mar tables, for both cycles, including the first and last day of each window;
  - 28, 30 and 31-day months, including a made-up 31-day month in the 1-29 bucket so "field visit to month end" reaches day 31;
  - paid mid-month, death, and cleared-then-thanked.

### 2.5 Column calculator (`app/ledger/columns.py`)
For a loan, a call date and the `ptp_ledger` rows, it calculates:
- `ptp_count_month`: promises across all 6 bots, in the call date's calendar month, not kept, capped at 2;
- `last_ptp_dates`: those dates as speech text, or `-`;
- `ptp_allowed`: `no` when the count is 2 or more or the call date is after the 27th, else `yes`;
- `ptp_max_date`: the call date + 3 days, as speech text;
- `representation_date`: the due date + 5, as speech text;
- `message_stage`, `segment` and `cycle_status`, passed through from the engine or the loan state.

The tests include the Phase 2 ledger check, run early: a loan with 2 open promises gets `ptp_allowed = no` from any bot. In Phase 1 the `ptp_ledger` table only holds test rows. Real promises start arriving when Phase 2 ingests exports.

### 2.6 Client file intake (`app/validation/client_files.py`)
- There is one validator per file type: allocation, bounce, representation_result, charges_waiver, dpd_allocation, presentation_result, payments. Each one checks the required columns, the types, and duplicate loan numbers. It saves the hash and row count to `client_files`.
- Encrypted xlsx files are opened with msoffcrypto. The password comes from an environment variable named in `.env`, and is never written to the repo.
- **The exact formats of the bounce, re-presentation, charges, DPD and presentation files are unknown** (open question 2). I'll write their validators against a column map in `config/client_files.yaml`, with my best-guess headers marked `TBC`, so that real headers can be dropped in without code changes.

### 2.7 Upload builder (`app/uploads/builder.py`)
- `build_uploads(call_date)` returns one Sarvam-ready CSV per bot that has rows. The file name is `YYYYMMDD_<bot>.csv`.
- **Headers** match the cohort config exactly, in its order.
- **Rows:**
  - exclude DNC, paid, and cleared-and-thanked loans;
  - change `Oriya` to `Odia`;
  - make phones 10 digits;
  - never leave money fields blank (a `waiver_amount` of 0 is written as `0`);
  - never include a payment link or UPI ID. A guard rejects any column or value that looks like a UPI ID or URL.
- **Pre-due** uses the nearest cohort only, and the file notes the 0 retries.
- The output is UTF-8 CSV. Log lines are ASCII only.

### 2.8 Validation screen (`web/`, FastAPI + Jinja + HTMX)
- One page: upload a file (or pick a generated draft), choose the bot, and see the checks.
- **Errors:**
  - missing or blank required values;
  - phones that aren't 10 digits;
  - duplicate loans and duplicate phones;
  - a blank `waiver_amount`;
  - `representation_date` that isn't the due date + 5.
- **Auto-fixes,** listed on the page: `Oriya` becomes `Odia`.
- **Unmapped headers:** each one gets a dropdown of the cohort's columns. The mapping is saved per client template in `header_mappings`.
- There are no approve or launch buttons in Phase 1.
- No login yet: `operator` and `approver` are stubbed so the audit log has a user. Real auth comes with Phase 4.

### 2.9 Data model
SQLAlchemy models and the first Alembic migration for the tables in BUILD_PLAN section 2. Phase 1 only writes to these: `bots`, `nudges`, `client_files`, `loans`, `loan_month_state`, `ptp_ledger`, `uploads`, `upload_rows`, `dnc_list`, `header_mappings` and `audit_log`. The others are created empty.

### 2.10 Synthetic Jan to Mar 2027 portfolio (`tests/fixtures/synthetic/`)
A seeded generator makes about 50 loans across both cycles. They cover:
- paid on the due date;
- bounced, then paid in 1A;
- bounced, then paid in 1B;
- still unpaid in 1C and moves to Feb;
- Feb presentation cleared (one thank-you call, then nothing);
- Feb unpaid through the field-visit warning, then moves to Mar;
- Mar SARFAESI;
- death in the middle of January;
- 2 broken promises.

It writes the client files that would produce those states. The test then runs the engine for every day from 1 Jan to 31 Mar and compares the result with the expected stage per loan per day.

---

## 3. Acceptance at the end of Phase 1

| # | Check | Can run now? |
|---|---|---|
| A1 | Rebuild the 9 Dec representation upload: 5,622 rows, zero false errors | **No.** Needs the 9 Dec cohort file and the 1A or Rep cohort config. |
| A2 | Rebuild the December pre-due uploads with the same row counts as sent | **No.** Needs the December allocation and the uploads actually sent. |
| A3 | Synthetic Jan to Mar portfolio: stage per loan per day matches the calendar tables | Yes |
| | All unit tests (formatter, engine, calculator, validators, builder, live-ID guard) | Yes |

**What I'll show you at the stop point (as asked in BUILD_PLAN section 7):**
1. The pytest results.
2. The rebuilt 9 Dec upload row count, if you have given me the files by then. If not, I'll say plainly that it hasn't run.
3. A stage-per-day table for 5 sample loans from 1 Jan to 31 Mar 2027. I'll write it as a CSV and also show it in a compact form, grouped into date ranges per loan.

---

## 4. Decisions for you (my default is used if you don't answer)

| # | Question | My default |
|---|---|---|
| **D1** | **The 10th cycle in Months 2 and 3.** The tables say Pre-Bounce runs 1st to 4th for both cycles, and Reminder runs from the 3rd. But BUILD_PLAN 0.3 says "Pre-Bounce wins until the presentation date". For the 10th cycle, the presentation is on the 10th, so for **days 5 to 9** we have no presentation result yet and no `cycle_status`. | I'll follow the tables: `dpd_prebounce` runs 1st to 4th for both cycles, and Pre-Bounce wins on the 3rd and 4th. From the 5th it's `dpd_overdue` with `message_stage = reminder`, and for the 10th cycle `cycle_status` stays `pending` until the 10th. I'll flag this as open question 3 for the client. It's one switch in `calendar.yaml`. |
| D2 | Should `ptp_count_month` count *every* open promise this month (BUILD_PLAN 0.4), or only *broken* ones whose date has passed (the PDF: "two broken promises")? | Follow BUILD_PLAN and count every open promise. The calculator keeps both counts, so switching is one line. |
| D3 | Database for development and tests | Postgres in Docker Compose for the app. The engine, calculator and builder are pure functions, so most tests need no database. |
| D4 | Frontend | Server-rendered Jinja + HTMX. There's no build step, and it's enough for the upload, review and approve screens. |
| D5 | Git | `git init` with nothing committed. Say so if you want a commit at the end of Phase 1 or a GitHub remote. |

---

## 5. What I need from you

1. **Where the December files are.** These are the Cohort Configs folder, the bot change logs, the 5 report scripts plus `na_overrides.json`, the December pre-due uploads and exports, and the 9 Dec representation cohort, interactions export and sent report. They may be on another machine or in a shared drive. If you copy them into `private/inbox/` (which stays out of git), I'll:
   - copy the configs and change logs into place;
   - write a scrub script that replaces names and phones with consistent fake values and keeps loan numbers, amounts and dates;
   - save only the scrubbed copies to `tests/fixtures/`.
2. **The env var name for any encrypted client xlsx password**, if one of these files is encrypted. Don't paste the password itself into chat.

Nothing in section 5 blocks starting. I can build 2.1 to 2.10 now and run A1 and A2 when the files arrive.

---

## 6. Out of scope for Phase 1
- Export ingestion, reports, LibreOffice (Phase 2).
- Any Sarvam call, including reads (Phase 3). I'll make **no** network calls to Sarvam, and I won't touch the old `sarvam.py`.
- Scheduling, launch buttons, real auth (Phase 4).
- The nudge register screen (Phase 5).

## 7. Order of work
1. Skeleton, configs, and the live-ID guard test.
2. Speech-date formatter and tests.
3. Calendar engine and the Jan to Mar tests.
4. Column calculator and ledger tests.
5. Synthetic portfolio and check A3, plus the 5-loan stage table.
6. Data model and migration.
7. Client file validators and the upload builder.
8. Validation screen.
9. Checks A1 and A2 (when the files arrive). Then report and stop.
