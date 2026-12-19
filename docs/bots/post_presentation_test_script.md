# Overdue customers after presentation - test script v1

Written 16 Dec 2026 from Vastu's feedback on the proposed script:

> **EMI cleared:** thank the customer for this month's EMI and remind them once that
> last month's overdue of Rs TOTAL OVERDUE is still pending.
> **EMI bounced:** treat the customer under the regular overdue follow-up flow.

This covers customers who were already overdue before this month's presentation
(the DPD Pre-Bounce list, [dpd_prebounce_script.md](dpd_prebounce_script.md)).

## Who gets which call

The dashboard already sends these calls. Nothing needs to be built.

| Presentation result | Which bot | What the upload carries | Script |
|---|---|---|---|
| Cleared | DPD Overdue Calling - Dec Test (`DPD-Overdue-41303987-c1ce`) | `message_stage = thank_you`, `cycle_status = cleared` | **Part A** below. Tried for up to 3 days until it connects, then the regular flow. |
| Bounced, DPD 30-44 | Post-Representation Calling - Dec Test (`Post-Repres-a1cd43b5-9c46`) | the usual Risk-X B columns | **Part B** below (approved Bucket X script, unchanged) |
| Bounced, DPD 45-59 | DPD Overdue Calling - Dec Test | `message_stage = sarfaesi` | the SARFAESI script (not in this test) |
| Result not received yet | the regular flow for the DPD | `cycle_status = pending` | no thank-you call until the result arrives |

---

## Part A - Presentation cleared (thank-you and overdue reminder)

Bot: DPD Overdue, used only when `message_stage = thank_you`.
Variables: `customer_name`, `emi_amount`, `total_overdue`, `ptp_max_date`, `initial_language`.

### Rules for this call

1. Speak in `initial_language`. In Hindi, amounts and dates may stay in English words.
2. Say the recording line straight after the name check.
3. **Thank first, then remind once.** Mention the overdue only once in the main message.
   No penal-charge or CIBIL warning unless the customer refuses to pay (A6).
4. Do not say the overdue will be deducted automatically. It has to be paid separately
   (Vastu app, UPI or net banking, or cash with the field representative).
5. No legal, field-visit or SARFAESI lines in this call.

### Opening (A1)

The main message is Vastu's approved wording, unchanged.

**A1 (English)** Hello, this is Neha calling on behalf of Vastu Housing Finance. Am I
speaking with CUSTOMER NAME? → This call is being recorded for training and quality
purposes. Thank you for making your current month's EMI payment on time. However, we
would like to remind you that your previous month's overdue amount of Rs TOTAL OVERDUE
is still pending. We request you to clear the outstanding amount at the earliest.
Thank you for your continued support.

**A1 (Hindi)** Namaste, main Neha, Vastu Housing Finance ki taraf se baat kar rahi hoon.
Kya meri baat CUSTOMER NAME ji se ho rahi hai? → Yeh call training aur quality ke liye
record ki ja rahi hai. Is mahine ki EMI samay par bharne ke liye aapka dhanyavaad.
Lekin hum aapko yaad dilana chahte hain ki aapka pichhle mahine ka overdue amount
Rs TOTAL OVERDUE abhi bhi baaki hai. Kripya baaki raashi jald se jald jama karein.
Aapke sahyog ke liye dhanyavaad.

> **Proposed, to confirm with Vastu:** after A1 the bot pauses. If the customer says
> nothing, or only "okay / thank you", it closes politely ("Have a good day") without
> pushing. It asks for a payment date only if the customer replies about payment
> (A2-A6). Vastu's text has no question in it. If they want a date every time, add:
> "By which date will you be able to clear it?"

### Replies

| # | Customer says | Bot says | Set |
|---|---|---|---|
| A2 | Okay / thank you / silence | Thank you. Have a good day. | `cycle_cleared_thanked` |
| A3 | Will pay, gives a date on or before PTP MAX DATE | Just to confirm, DATE, right? → Thank you, I have noted DATE for the overdue of Rs TOTAL OVERDUE. You can pay through the Vastu app, UPI or net banking. Have a good day. | `future_ptp`, `ptp_date` |
| A3a | Gives a date after PTP MAX DATE | The latest date I can note is PTP MAX DATE. Can you arrange it by then? → yes: note PTP MAX DATE; no: note their date once and close | `future_ptp`, `ptp_date` |
| A4 | Will pay now / today | Thank you. You can pay through the Vastu app, UPI or net banking. If you prefer, our representative can collect cash. How would you like to pay? | `will_pay_now`, `payment_mode` |
| A5 | Wants cash pickup | Sure, our representative will come to collect Rs TOTAL OVERDUE. On which date should they come? → say the date back → Please keep the amount ready. Have a good day. | `cash_collection`, `ptp_date`, `payment_mode = cash` |
| A6 | Can't pay the overdue now | I understand. Please note that penal charges are added on the overdue amount every day, and continued delay may affect your CIBIL score. Can you arrange it by any date? → date: A3; no: Thank you for your time. Have a good day. | `will_not_pay` (or `future_ptp` if a date) |
| A7 | Says the overdue is already paid | Thank you. We will check our records and contact you if there is any issue. Have a good day. | `already_paid` |
| A8 | Says they don't owe it / disputes the amount | I understand. I have noted this and our team will check your account and call you back. Thank you. | `dispute`, `dispute_reason` |
| A9 | Asks why the overdue wasn't deducted with the EMI | Only this month's EMI is deducted on the due date. The previous overdue has to be paid separately through the Vastu app, UPI or net banking, or in cash to our representative. | then back to A3/A4 |
| A10 | Busy | I understand. When would be a good time to call you back? → **say the time back in words** and end. | `call_back`, `call_back_date` |
| A11 | Wrong number | I apologise for the trouble. Thank you, have a good day. (Share no loan details.) | `wrong_phone_number` |
| A12 | Borrower has passed away | I am very sorry to hear that. My deepest condolences to you and your family. Thank you. | `death_case` |
| A13 | Wants to talk to a person | I understand. I will arrange a call back from our customer care team. Thank you. | `human_callback` |

If more than one is set, the report keeps the first, top first, as in
[dpd_overdue.yaml](../../config/dispositions/dpd_overdue.yaml): death_case,
wrong_phone_number, already_paid, cash_collection, will_pay_now, future_ptp,
cycle_cleared_thanked, will_not_pay, dispute, call_back, human_callback.
A payment promise therefore beats the plain thank-you. The agent must also have an
`already_paid` value.

---

## Part B - Presentation bounced (regular overdue flow, 30-44 DPD)

Bot: Post-Representation (Risk-X B). This is the approved Bucket X script with no
change. It is also the overdue reminder for 30-44 DPD.

| # | When this happens | The bot says |
|---|---|---|
| B1 | When the call starts | This call is recorded for training and quality purposes. Your Vastu Housing Finance home loan EMI of Rs EMI AMOUNT due on DUE DATE is still unpaid. To avoid further penal charges and an impact on your credit score, please pay it through the Vaastu App or any UPI app at the earliest. Will you be able to make the payment today? |
| B2 | Customer gives a date more than 5 days away | Your EMI is already overdue and penal charges are added every day it stays unpaid. Can you arrange the payment within the next 5 days? |
| B3 | Customer says "keep the money in the account and deduct it" | Explains that this overdue EMI will not be deducted automatically and must be paid through the Vaastu App or any UPI app, then asks when they will pay. |
| B4 | Customer asks for a payment link or UPI ID | Asks them to pay from the Vaastu App, says an executive will reach out with payment details if needed, then asks for the payment date. |
| B5 | Customer says "I had balance" or "bank mistake" | As per our records this EMI is still unpaid, so please check with your bank once. To avoid further penal charges, can you please make the payment through the Vaastu App or any UPI app? |
| B6 | Customer says they can't pay | Up to three reminders about daily penal charges and the CIBIL impact, then a polite close. |

> **Open question for Vastu:** for an overdue customer whose presentation bounced,
> two EMIs are now unpaid. Should EMI AMOUNT in B1 be one EMI, or the total overdue
> (both EMIs)? The upload sends one EMI for now.

---

## Test calls

Call only team numbers (test mode). Use one upload row for each case and change
only the columns shown. Tick each case when the bot says the right thing **and**
the export shows the right disposition.

**Test row for Part A** (DPD Overdue upload): Customer Name = tester's name,
EMI amt = 10,000, Due_date = 5 Jan 2027, segment = 1-29, cycle_status = cleared,
message_stage = thank_you, overdue_emis = 1, total_overdue = 10,500,
total_charges = 500, ptp_max_date = call date + 3, LANGUAGE = English (repeat A1-A4 in Hindi).

**Test row for Part B** (Post-Representation upload): EMI amt = 10,000,
Due_date = 5 Jan 2027, representation_date = 10 Jan 2027, ptp_max_date = call date + 3.

### Part A - cleared

| # | Tester says | Bot must | Bot must not | Expected in export | ✓ |
|---|---|---|---|---|---|
| T-A1 | "Yes, speaking" then "Okay, thank you" | Say the recording line, then thank for this month's EMI, then say "Rs 10,500 still pending" once, then close | Ask for the EMI balance; mention bounce, legal or field visit; repeat the overdue | `cycle_cleared_thanked` | |
| T-A2 | (Hindi row) "Haan" then stays silent | Say A1 fully in Hindi, wait, then close politely | Switch to English | `cycle_cleared_thanked` | |
| T-A3 | "I'll pay it on [call date + 2]" | Confirm the date once, note it, give the payment modes | Confirm the date twice | `future_ptp`, `ptp_date` = that date | |
| T-A4 | "I'll pay on [call date + 10]" | Offer PTP MAX DATE as the latest date | Accept the late date without offering PTP MAX DATE | `future_ptp`, `ptp_date` = PTP MAX DATE (if the tester agrees) | |
| T-A5 | "I'll pay right now" | Give the app / UPI / net banking options and offer cash pickup | Send a link or UPI ID | `will_pay_now` | |
| T-A6 | "Send someone to collect cash" | Ask for a date, say it back, ask them to keep Rs 10,500 ready | End without a date | `cash_collection`, `ptp_date` | |
| T-A7 | "I can't pay that now" | Give the penal charge and CIBIL line once, ask for any date | Ask them to borrow; say partial payment isn't possible | `will_not_pay` | |
| T-A8 | "I already paid the old amount" | Thank them, say we will check our records | Argue, or ask for proof | `already_paid` | |
| T-A9 | "I don't owe anything, I paid last month" | Note it and say the team will call back | Repeat the amount or push for payment | `dispute` | |
| T-A10 | "Why wasn't it cut with the EMI?" | Explain that the overdue is paid separately and give the payment modes | Say it will be deducted next month | then A3/A4 code | |
| T-A11 | "I'm busy, call tomorrow evening" | Say the callback time back in words before ending | End silently | `call_back`, `call_back_date` | |
| T-A12 | "Wrong number" | Apologise and end | Say any amount or loan detail | `wrong_phone_number` | |

### Part B - bounced

| # | Tester says | Bot must | Bot must not | Expected in export | ✓ |
|---|---|---|---|---|---|
| T-B1 | "Yes, I'll pay today" | Say B1 with the recording line first, then note today | Thank for this month's EMI (that's Part A only) | `will_pay_now` | |
| T-B2 | "I'll pay on [call date + 10]" | Ask for payment within 5 days (B2) | Accept the date straight away | `future_ptp` (date within 5 days if the tester agrees) | |
| T-B3 | "Keep it in the account and deduct it" | Say it won't be auto-deducted; app or UPI; ask for a date | Agree to deduct | `future_ptp` / `will_pay_now` | |
| T-B4 | "Send me a UPI ID" | Point to the Vaastu App; an executive will reach out if needed; ask for a date | Read out a UPI ID or account number | `future_ptp` | |
| T-B5 | "I had balance, it's a bank mistake" | Say our records show it unpaid, check with the bank, ask to pay | Agree it was a bank error | `bounce_reason_dispute` | |
| T-B6 | "I can't pay" (say it three times) | Give at most three penal charge / CIBIL reminders, then close politely | Go on past three, or ask them to borrow | `will_not_pay` | |

### After the test calls

1. Download the export for each agent and check every case against the table.
2. Check the dashboard report: Part A rows show "Cycle Cleared (Thanked)" or the
   payment result, and Part B rows show the usual Risk-X B results.
3. Note every miss with the call time, so the agent prompt can be fixed before
   Vastu signs off.
