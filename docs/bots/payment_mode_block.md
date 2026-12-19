# Payment mode confirmation - script block for all 7 bots

Written 18 Dec 2026 from Vastu's feedback:

- Confirm the payment mode once the customer gives a promise (PTP) or says they will pay today.
- Prefer digital payment modes.
- For cash: share cash deposit details digitally, explore sending payment details by
  WhatsApp / SMS during the call, or offer a callback from the team.

Paste this block into the prompt of every agent: Pre-Due, Risk-X A, Risk-X B,
Risk-X C, DPD Pre-Bounce, DPD Overdue and Promise follow-up. It replaces the
DPD Pre-Bounce reply P2a and extends P6 ([dpd_prebounce_script.md](dpd_prebounce_script.md)).

## New agent variables

Add these to each agent, with these exact names (the report reads them):

| Variable | Values | When |
|---|---|---|
| `payment_mode` | `app`, `upi`, `net_banking`, `cash_pickup`, `cash_deposit`, `not_sure` | after every promise or "will pay today" |
| `cash_deposit_help` | `true` / `false` | the customer wants to pay cash and asks for help depositing it |
| `cash_collection` | `true` / `false` | (existing) the customer wants a field agent to collect the cash |
| `cash_collection_date` | a date | (existing) the day the field agent should come |

## Rule for the whole call

**NEW - Confirm the payment mode.** As soon as the customer gives a payment date
(`future_ptp`) or says they will pay today or now (`will_pay_now`), and before you
close the call, ask how they will pay. Ask once. Don't ask a customer who only
agrees to keep the EMI balance in their account (`will_maintain_balance`): that
EMI is auto-debited.

## Replies

| # | Customer says | Bot says | Set |
|---|---|---|---|
| PM1 **NEW** | Gives a date, or says they will pay today | Thank you. How will you make the payment? The easiest way is the Vastu app, UPI or net banking. | |
| PM2 **NEW** | App / UPI / net banking | Thank you. Please make the payment of Rs AMOUNT through VASTU APP / UPI / NET BANKING by DATE. Have a good day. | `payment_mode` = `app` / `upi` / `net_banking` |
| PM3 **NEW** | Not sure / doesn't know how to pay online | You can pay easily through the Vastu app or any UPI app on your phone. Would you like to pay that way? → yes: PM2; no or cash: PM4 | `payment_mode = not_sure` if still not decided |
| PM4 **NEW** | Wants to pay in cash | Sure. You can pay in cash in two ways. Our representative can come and collect the cash from you, or our team can call you back to help you deposit the cash. Which would you prefer? | |
| PM5 | Representative to collect cash | Sure, our representative will come to collect the cash on DATE. Please keep the full amount of Rs AMOUNT ready. Have a good day. (If no date yet, ask for one first.) | `payment_mode = cash_pickup`, `cash_collection = true`, `cash_collection_date` |
| PM6 **NEW** | Help to deposit cash / call back | Sure. Our team will call you back to help you with the cash deposit. Please keep Rs AMOUNT ready by DATE. Thank you. | `payment_mode = cash_deposit`, `cash_deposit_help = true` |

Use digital first: offer cash only when the customer asks for it or says they
can't pay online. Never pressure a customer away from cash once they have chosen it.

## Waiting on Vastu

- **Cash deposit details to share** (branch address or bank account and its
  deposit steps). Until they're shared, the bot offers a team callback (PM6) and
  does not read out any account details.
- **WhatsApp / SMS during the call.** The calling platform's campaign API has no
  messaging. Sending payment details in real time needs a WhatsApp/SMS provider
  account for Vastu with approved message templates, and an agent tool that calls
  it during the call. It can't be ready for this go-live.

## What the report shows

- **Payment Mode** column in the Final Loan-wise Sheet (all 7 bots): Vastu app,
  UPI, Net banking, Cash pickup or Cash deposit, taken from the latest connected
  call that captured a mode.
- **Cash Deposit Help** sheet: every customer who asked for help to deposit cash,
  listed next to the **Field Collection Requests** sheet (cash pickups).
- On the dashboard, the results card has a "How customers said they will pay" breakdown.

## Pre-Due agent: exact text to paste

Agent `Pre-Due-Cal-dd4693fe-5c83`, state **payment_automatic**. The variables
`payment_mode` and `cash_deposit_help` were added on the calling platform on 18 Dec 2026
(Agent Updatable, saved to the draft, not committed).

Pre-Due is auto-debit: a date on or before the due date only means "keep the balance
in your account", so the payment mode is asked only for a date after the due date
(Close B: the EMI will bounce and the customer pays by hand) and for cash.

**1. Replace** the line that starts "User says they have cash in hand/ wants to pay in
cash or in person" with:

> User says they have cash in hand/ wants to pay in cash or in person : say "Sure. You can pay in cash in two ways. Our representative can come and collect the cash from you, or our team can call you back to help you deposit the cash. Which would you prefer?" If they choose the representative: update cash_collection to "True" and payment_mode to "cash_pickup", ask for the date if they have not given one, then ALWAYS set end_interaction to true and say "Sure, our representative will come to collect the cash on [the date]. Please keep the full amount ready. Thank you and have a good day." If they want help to deposit: update cash_deposit_help to "True" and payment_mode to "cash_deposit", then ALWAYS set end_interaction to true and say "Sure. Our team will call you back to help you with the cash deposit. Please keep the amount ready. Thank you and have a good day." Never read out any bank account or branch details.

**2. Add** this line directly under the Close B line:

> PAYMENT MODE (only with Close B, ask once): after the user confirms a date after the EMI due date, and before Close B, ask "How will you make the payment on [the date]? The easiest way is the Vastu app, UPI or net banking." Save the answer in payment_mode as "app", "upi" or "net_banking", then give Close B and add "Please pay through [the mode they said]." If the user is not sure or does not know how to pay online, say once "You can pay easily through the Vastu app or any UPI app on your phone", and save payment_mode as "not_sure" if they still do not decide. If they want to pay in cash, follow the cash rule. Do not ask this for Close A or when the user only agrees to keep the balance.
