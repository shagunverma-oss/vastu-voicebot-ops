# Vastu Voicebot Ops: Phase 2 plan, revised after client feedback (for approval)

**Date:** 14 Dec 2026 (replaces the Phase 2 plan of the same date)
**Inputs:**
- the proposed plan shared with the client ("Collection Voicebot Plan and Scripts (Proposed)", 11 Dec);
- the client's feedback;
- the demo report "Vastu - Bucket X Calling EOD Report - 12th Dec";
- your notes: simple words, clear buttons, easy navigation, no complex workflows.

---

## 1. What's already done in Phase 2

- **The export reader:** both Sarvam export types (interactions, and the unified report with every dialling attempt).
- **The best-call rules**, plus manual fixes from `na_overrides.json`.
- **The report engine.**
- **The October check passes.** I rebuilt the 3 Oct 2026 pre-due report you sent from the stored files, and every one of the 2,607 loans matches, plus every pivot number. (The 9 Oct report couldn't be used: its 5 Oct export was overwritten on disk.)

## 2. What changes

### A. The report people download = your demo report
- **Two sheets:**
  - Pivot: the result counts, Connected vs Not Connected, and **Not Connected split into No Answer, Busy and Call Failed**;
  - Final sheet: one row per loan.
- **Only these 13 columns:** Loan No., Customer Name, State, Language, EMI Amount, Due Date, Customer Contact No., Connect Status, Best Code, Disposition, Summary, Duration, **PTP Date**. Everything else Sarvam sends is dropped: transcripts, costs, IDs, audio links and so on.
- **Plain labels,** as in the demo: PTP, Disconnected Early, Already Paid, Message Left with Relative, Refused to Pay, and so on.
- **Summary for not-connected loans** in plain words: "Called 3 times (2 no answer, 1 failed)".
- **Header line:** call date, EMI due dates, lender, the list name and the loan count.
- **Formulas:** COUNTIFS, exactly as in the demo.
- **New sheet "Field Collection Requests"** (client point 4): customers who asked for cash pickup, with loan, name, phone, due amount and any preferred date or time the bot captured. **Waiver Requests** and **Callback Requests** sheets alongside it.
- **Check:** I'll rebuild your **12 Dec Bucket X report** from the two 12 Dec call lists and the Sarvam unified export, both found in Downloads and Desktop. A prototype already matches all **20,965 loans** on Connected vs Not Connected and on the No Answer / Busy / Call Failed split. The remaining check is the Best Code when a loan had 2 or more connected attempts in a day (1,335 loans). I'll work out the rule from the demo itself.

### B. A simple main screen
One page, three numbered steps, one button each, no technical words:

> **1. Call list we sent** (the CSV uploaded to Sarvam): *Upload*
> **2. Sarvam results** (the export file from Sarvam): *Upload*
> **3. Report**: *Download report*

- After step 2 a short card shows: called, connected, promises to pay, already paid, cash pickup requests, and the files used.
- Problems show as one plain sentence each, for example "Sarvam may still be processing 210 calls. Download the export again in 15 minutes."
- Below that, a list of past reports, each with a Download button.
- **Top menu:** Reports | Call Lists | Scripts | Help.
  - The detailed file checks from Phase 1 move under Call Lists, behind a "Check a list" button.
  - Nothing else shows on the main screen.
- No logins, approvals or launch buttons yet. Those stay in later phases.

### C. Scripts on the dashboard
- A **Scripts** page with one card per call type (Pre-Due, Risk-X A, B, C, Legal and Field Visit, Promise Follow-up).
- On each card: upload the script document (PDF or Word), see the version and status (Draft, Sent to Vastu, Approved by Vastu), download it.
- Each report records which script version was live that day.

### D. The new call flow (from your proposed plan + the client's feedback)
The calendar moves from "dates in a month" to **days past due (DPD)**, as in the proposed plan. It's still a settings file, not code.

| Call | When |
|---|---|
| Pre-Due reminder | Before the due date: 1st to 4th (5th cycle) / 6th to 9th (10th cycle) |
| Pre-Due for overdue customers *(client point 1)* | From the 1st of the month until the presentation date: the previous overdue + the coming EMI |
| Risk-X A, before re-presentation | DPD 1 to 4 |
| Risk-X C, charges awareness | From DPD 1, for everyone who missed the due date, paid or not. Charges are paid **separately** (point 2). The waiver needs the **next 6 EMIs on time** (point 3) |
| Risk-X B, after re-presentation | DPD 6 to 15 |
| Legal warning (Section 25) | DPD 16 to 25 |
| Field visit warning | DPD 26 to 29 |
| Overdue reminder | DPD 30 to 44 |
| Legal warning (SARFAESI) | DPD 45 to 59 |
| Payment promise follow-up | Any day a promise is due or broken |
| After the presentation *(point 1)* | Cleared: thank them, mention the previous overdue once, then the normal flow. Bounced: the normal flow |

- **Cash pickup** is offered in every collection call (field collection works everywhere, point 4).
- **The script lines to change** (C1, C2, C4, C8 for charges and the 6-EMI waiver) go on the Scripts page as a new draft. They aren't changed in Sarvam from here.

**Suggested order:** do **A, B and C first**. They're useful right away, need no further answers, and match your real 12 Dec report. **D** needs a few answers (section 4), so it comes after them in this phase.

---

## 3. Checks at the end

| # | Check | Can run now? |
|---|---|---|
| R1 | Rebuild the 3 Oct pre-due report | **Done, matches** |
| R1b | Rebuild the 12 Dec Bucket X report: all 20,965 loans and every pivot number match the demo | Yes |
| R4 | 2 open promises from any bot: the next call list says no new promise | Yes |
| R5 | Test exports for every call type: every outcome, cash pickup, waiver, callback and death lands in the right sheet; a death removes the loan from later lists | Yes |
| R6 | The new DPD calendar: stage per loan per day for Jan to Mar 2027 matches the table in 2D | After your answers |
| R3 | Rebuild the 9 Dec representation report (5,622 / 2,660 / 1,270) | The 10 Dec exports are in Downloads. I still need the 9 Dec report that was sent |

## 4. Questions (my default is used if you don't answer)

| # | Question | My default |
|---|---|---|
| Q1 | "Script uploaded on the dashboard": does that mean the **call script documents**, or the **Sarvam export file** that the report is built from? | Both: the Scripts page (C) and the Sarvam export upload (B) |
| Q2 | Field collection, waiver and callback requests: sheets in the same report, or a separate file? | Sheets in the same report |
| Q3 | Risk-X C overlaps Risk-X A (both from DPD 1). Is C one call or repeated, and on which day? | One call per customer: the first day after Risk-X A ends, or the day after payment if they paid during A |
| Q4 | There are 10 call types but 6 bots in Sarvam. Which bot carries which call? | Pre-Due (+ overdue pre-due): predue. A: prerep_1a. B + overdue reminder: postrep_1b (same script, as the plan says). C: charges_1c. Legal, field visit and SARFAESI: dpd_overdue. Promise follow-up: a **new 7th bot** |
| Q5 | One call per customer per day: when two calls are due on the same day, which wins? | Promise follow-up > legal and field > B > A > Pre-Due > C |
| Q6 | The pre-due window moves from 1st–5th to **1st–4th** (and 6th–9th): no call on the due date itself? | Yes, as in the proposed plan |

The earlier defaults (P1 to P5) still apply. For example, a thank-you call that doesn't connect is retried for up to 3 days.

## 5. What I need from you
For A, B and C: **nothing**. The 12 Dec files are already on this laptop (two call lists, the unified export, the sent report). Only scrubbed copies go into the project.
For R3: the 9 Dec representation report that was sent.
