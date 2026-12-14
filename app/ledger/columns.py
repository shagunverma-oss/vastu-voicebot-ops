"""Per-call columns the dashboard calculates (PLAN.md 0.4).

Bots can't read each other's results, so everything a bot needs to know about
earlier calls travels as an upload column. The PTP ledger is the source.
"""
from __future__ import annotations

import datetime as dt
from typing import Iterable, Optional

from app import config
from app.calendar.speech import speech_date, speech_date_list
from app.domain import Loan, LoanMonthState, PtpEntry, StageResult


def promises_this_month(ledger: Iterable[PtpEntry], loan_no: str, d: dt.date,
                        mode: Optional[str] = None) -> list[PtpEntry]:
    """Promises made by any bot this calendar month, before d, not kept.

    mode 'open'   (default): every such promise.
    mode 'broken': only those whose promised date has passed (ptp_date < d).
    """
    mode = mode or config.calendar()["ptp"]["count_mode"]
    rows = [p for p in ledger
            if p.loan_no == loan_no and not p.kept
            and p.call_date < d and (p.call_date.year, p.call_date.month) == (d.year, d.month)]
    if mode == "broken":
        rows = [p for p in rows if p.ptp_date < d]
    elif mode != "open":
        raise ValueError(f"unknown ptp count_mode {mode!r}")
    rows.sort(key=lambda p: (p.call_date, p.ptp_date))
    return rows


def ptp_columns(ledger: Iterable[PtpEntry], loan_no: str, d: dt.date,
                mode: Optional[str] = None) -> dict:
    rules = config.calendar()["ptp"]
    cap = rules["max_promises_per_month"]
    open_ = promises_this_month(ledger, loan_no, d, mode)[-cap:]
    count = len(open_)
    allowed = "no" if count >= cap or d.day > rules["last_day_for_new_ptp"] else "yes"
    return {
        "ptp_count_month": count,
        "last_ptp_dates": speech_date_list([p.ptp_date for p in open_]),
        "ptp_allowed": allowed,
        "ptp_max_date": speech_date(d + dt.timedelta(days=rules["max_days_ahead"])),
    }


def due_date_for(loan: Loan, d: dt.date) -> dt.date:
    """Cycle date in the call month. For DPD bots this is the presentation date."""
    return dt.date(d.year, d.month, loan.cycle)


def representation_date(loan: Loan, d: dt.date) -> dt.date:
    return due_date_for(loan, d) + dt.timedelta(days=config.calendar()["representation_offset_days"])


def call_row(loan: Loan, state: LoanMonthState, stage: StageResult, d: dt.date,
             ledger: Iterable[PtpEntry]) -> dict:
    """Every canonical field a bot might need for this call. The builder picks
    the ones the bot's cohort config asks for."""
    due = due_for_bot(loan, stage, d)          # the EMI this call is about
    row = {
        "loan_no": loan.loan_no,
        "name": loan.name,
        "phone": loan.phone,
        "emi_amount": loan.emi_amount,
        "due_date": speech_date(due),
        "language": loan.language,
        "state": loan.state,
        "autopay": loan.autopay,
        "lender_name": loan.lender_name,
        "loan_type": loan.loan_type,
        "representation_date": speech_date(due + dt.timedelta(days=config.calendar()["representation_offset_days"])),
        "total_charges": state.total_charges,
        "waiver_amount": state.waiver_amount,
        "segment": state.segment,
        "overdue_emis": state.overdue_emis,
        "total_overdue": state.total_overdue,
        "cycle_status": stage.cycle_status,
        "message_stage": stage.message_stage,
    }
    row.update(ptp_columns(ledger, loan.loan_no, d))
    if stage.promise is not None:                 # promise follow-up (live PTP bot's columns)
        row.update(promise_columns(stage.promise, d))
    return row


# Bots that talk about the coming EMI (on the presentation date); the others
# talk about the overdue EMI that DPD counts from.
UPCOMING_EMI_BOTS = {"predue", "dpd_prebounce"}


def due_for_bot(loan: Loan, stage: StageResult, d: dt.date) -> dt.date:
    if stage.bot in UPCOMING_EMI_BOTS or stage.oldest_due is None:
        return due_date_for(loan, d)
    return stage.oldest_due


def promise_columns(promised: dt.date, d: dt.date) -> dict:
    """existing_ptp_date / ptp_type / push_ask, as the Nov 2026 PTP lists:
    'today' only when the promise is for the call day (the bot then says so);
    a promise that has passed is 'within_3_days' and the push is for today."""
    return {
        "existing_ptp_date": speech_date(promised, with_year=False),
        "ptp_type": "today" if promised == d else "within_3_days",
        "push_ask": "today itself",
    }
