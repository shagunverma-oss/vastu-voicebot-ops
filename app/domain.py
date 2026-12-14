"""Plain data types shared by the engine, the calculator and the builder.

These are deliberately free of database code so the core rules can be tested
(and run) without Postgres. app/db/models.py maps them to tables.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Optional

Month = str  # "2027-01"


def month_of(d: dt.date) -> Month:
    return f"{d.year:04d}-{d.month:02d}"


@dataclass
class Loan:
    loan_no: str
    name: str
    phone: str
    cycle: int                       # 5 or 10
    emi_amount: float
    language: Optional[str] = None
    state: Optional[str] = None
    autopay: Optional[str] = None
    lender_name: Optional[str] = None
    loan_type: Optional[str] = None
    alt_phones: list[str] = field(default_factory=list)


@dataclass
class LoanMonthState:
    """What we know about a loan for one calendar month.

    Facts that arrive during the month carry the date they became known, so the
    engine can answer "what stage is this loan in on day X" for any X.
    """
    loan_no: str
    month: Month
    bucket: Optional[str]            # "current", "1-29", "30-59" or None (not in any list)
    overdue_emis: Optional[int] = None
    total_overdue: Optional[float] = None
    total_charges: Optional[float] = None
    waiver_amount: Optional[float] = None
    bounced_on_due: Optional[bool] = None         # None = bounce file not received yet
    bounced_on_represent: Optional[bool] = None   # None = re-presentation result not received yet
    cycle_status: Optional[str] = None            # "cleared" / "bounced" (DPD months)
    cycle_status_known_on: Optional[dt.date] = None  # date the presentation result arrived
    paid_on: Optional[dt.date] = None
    dnc_on: Optional[dt.date] = None              # e.g. death case reported on this date
    thanked_on: Optional[dt.date] = None          # cycle-cleared thank-you call connected
    oldest_due: Optional[dt.date] = None          # oldest unpaid EMI date (DPD counts from it)
    charges_called_on: Optional[dt.date] = None   # the one Risk-X C (charges) call

    @property
    def segment(self) -> Optional[str]:
        return self.bucket if self.bucket in ("1-29", "30-59") else None


@dataclass
class PtpEntry:
    """One promise to pay, saved by a bot on a call (any of the 6 bots)."""
    loan_no: str
    call_date: dt.date
    ptp_date: dt.date
    bot: str
    call_id: str = ""
    kept: bool = False               # set when a payment arrives


@dataclass
class StageResult:
    bot: Optional[str]               # None = not called today
    reason: str
    message_stage: Optional[str] = None
    cycle_status: Optional[str] = None   # value for the cycle_status column (DPD Overdue)
    thank_you: bool = False              # the cycle-cleared thank-you call
    dpd: Optional[int] = None            # days past due on the call date
    oldest_due: Optional[dt.date] = None # the EMI date the DPD counts from
    promise: Optional[dt.date] = None    # the promise date a follow-up call is about

    @property
    def called(self) -> bool:
        return self.bot is not None
