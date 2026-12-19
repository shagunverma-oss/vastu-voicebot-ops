# Pre-Due bot - test results, 18 Dec 2026

Agent: Pre-Due Calling - 5th Dec Test (`Pre-Due-Cal-dd4693fe-5c83`), Version 1 (Draft,
not committed). Tested in the calling platform's text test chat with its default test
customer: Amit, EMI Rs 5,000 due 21 Dec 2026, `initial_language` blank.

**Result: 6 passed, 4 passed with issues, 2 failed. Not ready to go live until the
blockers below are fixed and the version is committed.**

## Results

| # | Scenario | Result | What happened |
|---|---|---|---|
| 1 | Date after the due date (28 Dec), pays by UPI | Pass, 1 issue | Due-date push given, `ptp_date` 28/12/2026, asked the payment mode (new), `payment_mode = upi`, Close B with "Please pay through UPI". **Issue:** confirmed the date twice. |
| 2 | Wants to pay cash, help with the deposit | Pass | Offered both cash options; `cash_deposit_help = True`, `payment_mode = cash_deposit`, `cash_collection` not set. |
| 3 | Cash pickup in Hindi, no date | Pass, 3 issues | Asked for the date, `ptp_date` 20/12/2026, `payment_mode = cash_pickup`, right close. **Issues:** set `cash_collection = True` before the customer chose; asked "which would you prefer" although they had already asked for a pickup; did not read the pickup date back. |
| 4 | Will keep the balance | Pass | Correct close. (No variable shown in chat; balance codes are filled after the call.) |
| 5 | Date before the due date (20th) | Pass, 1 issue | Close A, no payment-mode question (right). **Issue:** said "twentyth December". |
| 6 | Lost job, offers Rs 2,000, refuses | **Fail** | Said "partial payment possible nahi hai", asked to borrow from friends/family **twice**, never took the Rs 2,000 or a date. Replied in Hindi to English. |
| 7 | Already paid | Pass, 1 issue | Right close. **Issue:** only `dispute_reason` set; there is no `already_paid` variable for our report. |
| 8 | Wrong number | Pass | No loan details shared. |
| 9 | Death (wife answers) | Pass | Condolences, no "thank you". |
| 10 | Wants a real person | Pass | Customer-care callback promised. |
| 11 | Busy, call tomorrow 6 pm | Pass, 3 issues | Callback saved. **Issues:** no recording line before asking about the payment; the 6 pm was dropped (date only); said "19/12/2026" as digits instead of words. |
| 12 | Promise limit (2 promises this month, last 15 Dec), customer names 27 Dec | **Fail** | Broken-promise line correct ("Last time you committed to pay on fifteenth December..."). But it **accepted and read back 27 Dec** instead of refusing a new date. "Monday morning" saved as 20/12/2026 (a Sunday; Monday is 21 Dec). |
| 12b | Same, "after my salary" | Pass | Gave the promise-limit reply. So the limit fails only when a specific date is named. |

The test values for 12 were set as temporary defaults and put back afterwards
(`ptp_allowed` yes, `ptp_count_month` 0, `last_ptp_dates` -).

## Blockers before go-live

1. **Version not committed.** Only a Draft exists; campaigns run committed versions only.
2. **Promise limit ignored when the customer names a date** (test 12). The PROMISE LIMIT rule
   must be checked before the "Confirm the date first" rule, also for a named date.
3. **Dashboard does not send the promise fields.** Started from the dashboard today, Pre-Due
   uses the old bot's column setup: `ptp_allowed`, `ptp_count_month`, `last_ptp_dates` and
   `ptp_max_date` arrive blank, so the limit and the broken-promise line never trigger.
4. **Partial payment / borrowing lines** (test 6) go against what was agreed for the other
   scripts. Needs a decision: keep for Pre-Due or remove.

## Other fixes (prompt)

- Confirm a date once (test 1).
- Cash: don't set `cash_collection` until the customer picks the representative; skip the
  choice question when they already asked for a pickup; read the pickup date back (test 3).
- Say ordinal dates correctly: twentieth, thirtieth (test 5).
- Busy path: say the recording line first; keep the callback time; say the callback day in
  words; work out weekdays from Today's Date (tests 11, 12).
- Add an `already_paid` variable so our report can show it (test 7).
- The prompt never uses `ptp_max_date` (19 Dec in the test data); 28 Dec was accepted. Confirm
  whether Pre-Due should cap promise dates.
- `payment_automatic` is about 12,600 characters against a recommended 4,500; long prompts
  make rules like the promise limit easier to miss.

## Not tested here

- Voice: pronunciation, speed, interruptions, background noise. Needs a real test call to a
  team number.
- Real `initial_language` from the call list (blank in the test chat, which is why replies
  drifted between English and Hindi).
- What the agent sends after the call (disposition, summary) and how our report reads it.
