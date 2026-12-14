# Vastu Voicebot Ops Dashboard: Build Plan v2 for Claude Code

**Status date:** 11 Dec 2026. Replaces BUILD_PLAN v1 (10 Dec), which covered 4 bots. This version covers all 6 bots, the shared PTP rules, the DPD stages and the Jan to Mar 2027 calendar.

**Goal:** an ops user uploads the client's files once per cycle. For each call day the dashboard:

1. Works out which bot calls which loan.
2. Calculates every per-call column (stage, PTP limits, carry-over).
3. Validates the upload.
4. Waits for a human "Approve & launch".
5. Pulls the Sarvam export.
6. Builds the client report.
7. Drafts the next day's uploads.

**How to use:** put this file in a new repo as `PLAN.md`, together with the folders listed in section 0.6. Build one phase at a time. Each phase ends with acceptance checks against real December files.

---

## 0. Context Claude Code needs

### 0.1 Current status (what exists today)

| Item | Status |
|---|---|
| 6 Sarvam bots (test clones) | Built and text-tested. **None committed, none on a live campaign.** Voice tests are pending except 1A. |
| Shared PTP rule block (4A/4B) | In all 6 bots, driven by 4 upload columns (section 0.4). Tested on Post-Rep. |
| DPD stage messaging | In DPD Overdue, driven by the `message_stage` column. Reminder, SARFAESI and cleared paths tested. |
| Cohort configs | 6 JSON files in `Cohort Configs/`. Money and PTP fields are `required: true`. |
| Nudge scripts | 20 lines in the approval doc "Vastu Collection Voicebot Flows - Jan to Mar 2027". **All Pending client approval.** Legal lines need compliance sign-off. |
| Reports | Python scripts exist: pre-due MTD and Date Wise, `rep_9dec_report.py` (Representation EOD pivot + loan-wise, 5,622 loans for 9 Dec). |
| Live agents | `Updated-Tes-8a41e181-dc51` (live pre-due) and `Representat-7e4da22e-c407` (live representation). **The dashboard must never edit these.** |
| Sarvam API | Not confirmed. The user had docs.sarvam.ai open; check whether an MCP server or REST endpoints exist (Phase 3). |

### 0.2 Bot registry (`config/bots.yaml`)

| Key | Stage label | Sarvam agent name | Agent ID | Extra required columns (on top of the shared ones) |
|---|---|---|---|---|
| `predue` | Pre-Due | Pre-Due Calling - 5th Dec Test | `Pre-Due-Cal-dd4693fe-5c83` | none |
| `prerep_1a` | 1A Pre-Representation | Representation Calling - 10th Dec Test | `Representat-3945ea62-46b9` | `representation_date` |
| `postrep_1b` | 1B Post-Representation | Post-Representation Calling - Dec Test | `Post-Repres-a1cd43b5-9c46` | `representation_date` |
| `charges_1c` | 1C Repeat Bounce Charges | Repeat Bounce Charges - Dec Test | `Repeat-Boun-83ccd475-a3c9` | `representation_date`, `total_charges`, `waiver_amount` |
| `dpd_prebounce` | 2A / 3A DPD Pre-Bounce | DPD Pre-Bounce Calling - Dec Test | `DPD-Pre-Bou-c82d2896-3376` | `segment`, `overdue_emis`, `total_overdue` (here `Due_date` = the cycle **presentation** date) |
| `dpd_overdue` | 2B / 3B DPD Overdue | DPD Overdue Calling - Dec Test | `DPD-Overdue-41303987-c1ce` | `segment`, `cycle_status`, `overdue_emis`, `total_overdue`, `total_charges`, `message_stage` |

**Shared columns (all bots):**
- Required: `Customer contact no.`, `Customer Name`, `EMI amt`, `Due_date`, `Loanappno`, and the 4 PTP columns in section 0.4.
- Optional: `LANGUAGE`, `Autopay`, `Lender Name`, `Loan Type`.

`bots.yaml` must also store `committed_version` for each bot. The launch step refuses a bot whose version is still a draft.

### 0.3 Calendar engine: which bot calls whom, and when

Each loan sits in one EMI cycle (5th or 10th) and one bucket for the month. The dashboard decides the stage from the **call date + cycle + bucket + the client's status files**. Bots never calculate dates.

**Month 1: EMI month (bucket = current). Example: January 2027**

| Stage | 5th cycle | 10th cycle | Who is in the list |
|---|---|---|---|
| Pre-Due | 1 to 5 Jan | 6 to 10 Jan | All loans due this cycle, minus DNC |
| 1A Pre-Representation | 6 to 9 Jan | 11 to 14 Jan | EMI bounced on the due date, not paid since |
| 1B Post-Representation | 10 to 11 Jan | 15 to 16 Jan | Bounced again on re-presentation (due date + 5) |
| 1C Charges awareness | 12 to 31 Jan | 17 to 31 Jan | Still unpaid after 1B |

**Month 2: 1-29 DPD (`segment` = `1-29`). Example: February 2027. Same dates for both cycles.**

| Stage | Dates | Bot | `message_stage` |
|---|---|---|---|
| Pre-Bounce | 1 to 4 Feb | `dpd_prebounce` | n/a |
| Cycle result | 5 Feb / 10 Feb | (client presentation result file) | sets `cycle_status` |
| Reminder | 3 to 15 Feb | `dpd_overdue` | `reminder` |
| Legal warning (Section 25) | 16 to 25 Feb | `dpd_overdue` | `legal_warning` |
| Field-visit warning | 26 Feb to month end | `dpd_overdue` | `field_visit` |

**Month 3: 30-59 DPD (`segment` = `30-59`). Example: March 2027**

| Stage | Dates | Bot | `message_stage` |
|---|---|---|---|
| Pre-Bounce | 1 to 4 Mar | `dpd_prebounce` | n/a |
| Reminder | 3 to 15 Mar (11 to 15 unconfirmed) | `dpd_overdue` | `reminder` |
| Legal warning (SARFAESI) | 16 to 31 Mar | `dpd_overdue` | `legal_warning` |

Rules:
- Paid at any point means the loan drops out of every later list. Source: the client payment or presentation file.
- `cycle_status` = `cleared` means one thank-you call (disposition `cycle_cleared_thanked`), then no more calls that month.
- 60+ DPD is out of scope.
- Implement the calendar as data (`config/calendar.yaml`), not code, so the windows can change without a deploy. It must handle 28, 30 and 31-day months.
- Reminder (3rd) and Pre-Bounce (1st to 4th) overlap. Pre-Bounce wins until the presentation date; after it, `dpd_overdue`. **Confirm with the client** (open question 3).

### 0.4 Per-call columns the dashboard calculates

| Column | Rule |
|---|---|
| `ptp_count_month` | Count of calls **this calendar month, across all 6 bots**, that ended with a saved `ptp_date` and no payment since. Values 0 / 1 / 2. |
| `last_ptp_dates` | Those dates as speech text, e.g. `8th December and 11th December`. Write `-` when there are none; the value must not be blank. |
| `ptp_allowed` | `no` if `ptp_count_month` >= 2 **or** the call date is after the 27th, else `yes`. |
| `ptp_max_date` | Call date + 3 days, as speech text: `13th December 2026`. |
| `message_stage` | From the calendar (section 0.3). DPD Overdue only. |
| `segment` | `1-29` or `30-59`, from the client DPD file. |
| `cycle_status` | `cleared` or `bounced`, from the presentation result. |
| `representation_date` | Due date + 5, as speech text. |

All dates sent to bots are speech text (`13th December 2026`), never ISO or Excel serials. Keep one formatter with unit tests.

**Agents cannot read each other's results.** Everything a bot needs to know about earlier calls must travel as an upload column. This makes the PTP ledger (`ptp_ledger` table) the heart of the system.

### 0.5 Dispositions and flags (`config/dispositions/<bot>.yaml`)

Priority order, highest first. The best call per loan per day wins; ties go to the latest call.

death_case, medical_issue, abused, wrong_phone_number, paid_after_bounce, cycle_cleared_thanked (DPD Overdue), cash_collection, will_pay_now, future_ptp, waiver_requested (1C), bounce_reason_dispute, will_not_pay, non_committal, loan_closed, disbursement_related_issue, dispute, call_back, left_message, human_callback, call_disconnected, no_response, na.

Flags:
- `cash_collection` (1B, DPD Overdue)
- `waiver_requested` and `waiver_offer_accepted` (1C)
- `legal_warning_given` and `field_visit_warning_given` (DPD Overdue)
- `ptp_date` (all bots, saved by the bot itself)

Ingestion notes:
- Sarvam shows `call_disconnected` and an empty summary until its post-call analysis finishes (1 to 3 minutes). Never pull an export within 15 minutes of the campaign ending.
- The disposition sits only in the Agent Variables of a call.

Follow-ups the dashboard must create:
- `cash_collection` goes to a **field pickup list**.
- `waiver_requested` goes to a **waiver request list** for the client.
- `death_case` goes to the DNC list.
- `human_callback` goes to a **callback list**.

### 0.6 Files to copy into the repo

- `Cohort Configs/*.json` + `README.md` go to `config/cohorts/`. They are the source of truth for column mapping.
- Bot change logs (`*_ChangeLog.md`) go to `docs/bots/`. Read-only context.
- Report scripts go to `legacy/`: `predue_reports.py`, `build_predue_dec.py`, `rep_9dec_report.py`, `bx*_report.py` and `na_overrides.json`. Port them; don't import them.
- Fixtures go to `tests/fixtures/`, as **PII-scrubbed** copies: December pre-due uploads and exports, and the 9 Dec representation cohort + interactions export, plus the sent reports.

### 0.7 Hard rules (encode as guards and tests)

- **Campaigns:** never launch, pause, stop, cancel or edit a campaign without an explicit per-action approval by an approver in the UI. The connector refuses live agent IDs outright.
- **Pre-due:** 0 retries, nearest cohort only.
- **Language:** `Oriya` becomes `Odia` on upload.
- **Reports:** recording-link columns are blank.
- **Payment details:** no payment links or UPI IDs anywhere: not in uploads, not in reports.
- **Manual fixes:** `na_overrides.json` (keyed `loan|date`) is applied before any report.
- **DNC:** death cases are excluded from every later upload.
- **Money fields:** money fields are required. A waiver of 0 means no waiver and is never blank.
- **Approved scripts only:** a bot cannot launch until every nudge it uses is `Approved` in the nudge register (section 2).
- **Secrets:** encrypted client xlsx passwords live in env or secret storage only. Never commit them. Never reuse browser cookies or tokens for API calls.
- **Logs:** CLI and log output is ASCII only (no Indic script). The UI may show it.

---

## 1. Architecture (unchanged from v1)

```
Browser UI (upload, review, approve, reports)
        |
FastAPI backend -- Postgres (loans, uploads, campaigns, calls, ptp_ledger, reports, audit log)
        |
Worker (APScheduler): build daily drafts -> wait for approval -> launch -> poll -> pull export -> report
        |
Sarvam connector (interface; option B manual first, option A API later)
        |
Report engine (pandas + openpyxl; LibreOffice headless recalculation so formulas have cached values)
```

**Stack:** Python 3.11, FastAPI, SQLAlchemy + Alembic, Postgres, APScheduler, pandas + openpyxl, LibreOffice headless, a small HTMX or React frontend, Docker Compose.

**Roles:**
- `operator`: upload, review.
- `approver`: launch, send reports, approve nudges.

**Audit log:** every action.

---

## 2. Data model

- **`bots`**: key, agent_id, committed_version, cohort_config, required_columns, nudge_ids, active.
- **`nudges`**: id (1 to 20, as in the approval doc), stage, script text, status (pending / approved / change_needed), approved_by, approved_at, version.
- **`client_files`**: type (allocation, bounce, representation_result, charges_waiver, dpd_allocation, presentation_result, payments), cycle, received_at, hash, row_count.
- **`loans`**: loan_no, phone(s), name, language, cycle (5 / 10), emi_amount.
- **`loan_month_state`**: loan, month, bucket/segment, overdue_emis, total_overdue, total_charges, waiver_amount, cycle_status, paid_on, current_stage, dnc.
- **`ptp_ledger`**: loan, month, call_id, bot, ptp_date, kept (bool, set when payment arrives).
- **`uploads`**, **`upload_rows`**, **`campaigns`**, **`calls`**, **`loan_outcomes`**, **`reports`**, **`dnc_list`**, **`followups`** (pickup / waiver / callback lists), **`audit_log`**.

---

## 3. Phases

### Phase 1: Repo, registry, calendar engine, upload builder (no Sarvam calls)

- Repo skeleton, `config/bots.yaml`, `config/cohorts/`, `config/calendar.yaml`, `config/dispositions/`.
- Client file intake with a validator per file type. Encrypted xlsx is supported via msoffcrypto, with the password from env.
- **Calendar engine:** `stage_for(loan, call_date)` returns a bot key, or none.
  - Unit tests cover every row of the Jan, Feb and Mar 2027 tables in 0.3, both cycles, and 28 / 30 / 31-day months.
- **Column calculator** for section 0.4, plus the speech-date formatter.
- **Upload builder:** for a call date, one Sarvam-ready CSV per bot.
  - Headers are exactly those in the cohort config.
  - Excluded: DNC, paid and cleared-and-thanked loans.
- **Validation screen:**
  - Missing or blank required values.
  - Bad phones (must be 10 digits).
  - Duplicate loans and phones.
  - `Oriya` → `Odia`.
  - `waiver_amount` blank.
  - `representation_date` ≠ due date + 5.
  - Unmapped headers, with a mapping dropdown saved per client template.

**Acceptance:**
1. Rebuild the 9 Dec representation upload: 5,622 rows, zero false errors.
2. Rebuild the December pre-due uploads: same row counts as actually sent.
3. For a synthetic Jan to Mar 2027 portfolio (about 50 loans across both cycles and all outcomes), the stage per loan per day matches the calendar tables.

### Phase 2: Export ingestion, PTP ledger, reports

- Ingest both export shapes:
  - the unified report (has `connectivity_status`);
  - the interactions export (connected calls only). Not-connected loans = the upload minus the loans in the export.
- Parse the disposition, flags and `ptp_date` from Agent Variables. Write to `calls`, `loan_outcomes`, `ptp_ledger` and `followups`.
- Port the reports into `app/reports/`, with the disposition hierarchy taken from config:
  - Pre-due Daily MTD and Date Wise Consolidated, using the existing templates.
  - The EOD Report Pivot + Final Loan-wise Sheet for 1A, 1B, 1C, DPD Pre-Bounce and DPD Overdue. DPD Overdue adds `segment` and `message_stage` columns. All loans come from the upload. Values are COUNTIF formulas, recalculated by LibreOffice.
  - Daily follow-up sheets: field pickups (cash), waiver requests, callbacks, DNC additions.

**Acceptance (regression):**
1. Rebuild the 01 to 08 Dec pre-due MTDs and the 9 Dec representation EOD from the stored exports. All counts must match the sent files. For 9 Dec: 5,622 called, 2,660 connected, 1,270 positive.
2. Ledger test: a loan with 2 open promises gets `ptp_allowed` = `no` in its next upload, from any bot.

### Phase 3: Sarvam connector

1. Investigate first and write `docs/sarvam_api.md`. Check docs.sarvam.ai for an MCP server or REST endpoints for these operations: create a campaign, upload a cohort, start it, read its status, download the export, read the agent version. Report the findings before building option A.
2. Build the interface: `create_campaign`, `upload_cohort`, `start`, `status`, `download_export`, `agent_version`.
3. **Option B** (ship first): the dashboard shows the files and settings. The operator creates the campaign in Sarvam and pastes the campaign ID back. The export is uploaded by the operator.
4. **Option A:** the same buttons call the API, using an API key issued by Sarvam.
5. **Guards:**
   - Refuse any live agent ID.
   - Refuse a draft (uncommitted) bot version.
   - Refuse a bot with unapproved nudges.
   - Refuse a second start on a running campaign.
   - Every launch needs a fresh approver token.

### Phase 4: Daily automation

- Every evening the worker builds the next day's drafts for all six bots, using the calendar, the client files and the ledger.
- In the morning the approver reviews them. Each bot card shows the row count, stage, `message_stage` mix, retries and the nudges used. The approver clicks Approve & launch.
- After a campaign ends (+15 minutes), the worker pulls the export, builds the reports and notifies ops.
- Sending to the client is a one-click approver action.
- **Calendar view** by month and cycle, showing which bot runs which day (mirrors the approval doc's flow charts).

### Phase 5: Nudge register and change control

- Screen listing the 20 nudges with status. The approver marks them approved or change needed.
- Changing a script in Sarvam needs a new version. The dashboard records `committed_version` and blocks launches until the register is approved again for that bot.
- Export the register as PDF for the client.

### Phase 6: Hardening

- PII encrypted at rest and masked in the UI.
- Retention policy for raw exports.
- Backups.
- Idempotent jobs.
- Alerts.
- Load test: 10k-row uploads and 20k-call exports.

---

## 4. Repo layout

```
app/            FastAPI (routes, auth, schemas)
app/calendar/   stage engine + speech-date formatter
app/ledger/     PTP ledger + per-call column calculator
app/sarvam/     connector interface, option_b_manual.py, option_a_api.py
app/validation/ client-file and upload validators
app/reports/    predue_mtd.py, predue_datewise.py, eod_report.py (one engine, per-bot config), followups.py
config/         bots.yaml, calendar.yaml, cohorts/*.json, dispositions/*.yaml, templates/
docs/           sarvam_api.md, bots/*_ChangeLog.md
legacy/         original report scripts (reference only)
worker/         scheduled jobs
web/            frontend
tests/fixtures/ PII-scrubbed December files
```

---

## 5. Work outside Claude Code (in Sarvam, by ops)

These block go-live but not the build:

1. Voice-test the 5 bots that have not had one: Pre-Due, 1B, 1C, DPD Pre-Bounce, DPD Overdue.
2. Commit all 6 bots and record the versions in `bots.yaml`.
3. Get client approval of the 20 nudges, and compliance sign-off on nudges 15, 16 and 18.
4. Fix the live bot's death-case handling (9 Dec, loan HL0000000217022: the bot kept asking for payment), or move to the new bots.

---

## 6. Open questions (answer during Phase 1)

1. **Sarvam API / MCP:** what exists, and can Sarvam issue an API key? This decides option A vs B.
2. **Client files:** exact formats for the bounce file, re-presentation result, charges + waiver file, DPD allocation file (segment, overdue EMIs, total overdue, charges) and presentation result.
3. **Overlap:** on the 3rd and 4th of Months 2 and 3, does the loan get Pre-Bounce, Reminder, or both?
4. **30-59 DPD, 11th to 15th:** reminder (current assumption) or something else?
5. **After two broken promises:** callback only (current), human callback, or a field visit?
6. **1A:** does the 3-day PTP cap override the re-presentation date? Assumed yes.
7. **Risk-X mapping:** confirm that Pre-Due runs before the due date, and that 1A runs 6th to 9th / 11th to 14th.
8. **Hosting and users:** where it runs, who the operators and approvers are, and whether reports are emailed from the dashboard or by ops.

---

## 7. First prompt to give Claude Code

> Read PLAN.md. Build Phase 1 only:
> - the repo skeleton and configs (bots.yaml for the 6 bots, cohorts, calendar.yaml for the Jan to Mar 2027 tables, dispositions);
> - the calendar engine and the per-call column calculator, with unit tests;
> - the speech-date formatter;
> - the upload builder and the validation screen.
>
> Use `tests/fixtures/` for acceptance. Do not write any Sarvam calls. Stop after Phase 1 and show me:
> - test results;
> - the rebuilt 9 Dec upload row count;
> - a table of stage-per-day for 5 sample loans from 1 Jan to 31 Mar 2027.
