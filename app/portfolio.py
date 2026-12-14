"""Portfolio: loans + per-month state + PTP ledger, built from client files.

load_portfolio() turns validated client files into LoanMonthState rows. The
same code path serves the synthetic fixtures and (once formats are confirmed)
the real client files. simulate() walks the calendar day by day.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Iterable, Optional

import pandas as pd

from app.calendar.engine import stage_for
from app.domain import Loan, LoanMonthState, PtpEntry, StageResult, month_of


@dataclass
class ClientFile:
    file_type: str
    month: str                  # "2027-01"
    data: pd.DataFrame          # canonical columns (ClientFileResult.data)


@dataclass
class Portfolio:
    loans: dict[str, Loan] = field(default_factory=dict)
    states: dict[tuple[str, str], LoanMonthState] = field(default_factory=dict)
    ledger: list[PtpEntry] = field(default_factory=list)
    dnc: dict[str, dt.date] = field(default_factory=dict)

    def state(self, loan_no: str, month: str) -> Optional[LoanMonthState]:
        return self.states.get((loan_no, month))

    def _state(self, loan_no: str, month: str) -> LoanMonthState:
        key = (loan_no, month)
        if key not in self.states:
            self.states[key] = LoanMonthState(loan_no=loan_no, month=month, bucket=None)
        return self.states[key]

    def stage(self, loan_no: str, d: dt.date) -> StageResult:
        promises = [p for p in self.ledger if p.loan_no == loan_no]
        return stage_for(self.loans[loan_no], self.state(loan_no, month_of(d)), d, promises=promises)


def _val(r: dict, k: str):
    v = r.get(k)
    return None if v is None or (isinstance(v, float) and pd.isna(v)) else v


def _upsert_loan(p: Portfolio, r: dict, cycle: int) -> None:
    ln = p.loans.get(r["loan_no"])
    fields = dict(name=_val(r, "name"), phone=_val(r, "phone"), emi_amount=_val(r, "emi_amount"),
                  language=_val(r, "language"), state=_val(r, "state"))
    if ln is None:
        p.loans[r["loan_no"]] = Loan(loan_no=r["loan_no"], cycle=cycle,
                                     **{k: v for k, v in fields.items()})
    else:
        ln.cycle = cycle
        for k, v in fields.items():
            if v is not None:
                setattr(ln, k, v)


def _set_paid(st: LoanMonthState, d: dt.date) -> None:
    if st.paid_on is None or d < st.paid_on:
        st.paid_on = d


ORDER = ["allocation", "dpd_allocation", "bounce", "representation_result",
         "charges_waiver", "presentation_result", "payments"]


def load_portfolio(files: Iterable[ClientFile], dnc: Optional[dict[str, dt.date]] = None,
                   ledger: Optional[list[PtpEntry]] = None) -> Portfolio:
    p = Portfolio(ledger=list(ledger or []), dnc=dict(dnc or {}))
    files = sorted(files, key=lambda f: (f.month, ORDER.index(f.file_type)))

    for f in files:
        rows = f.data.to_dict("records")
        if f.file_type == "allocation":
            for r in rows:
                _upsert_loan(p, r, r["due_date"].day)
                p._state(r["loan_no"], f.month).bucket = "current"

        elif f.file_type == "dpd_allocation":
            for r in rows:
                _upsert_loan(p, r, int(r["cycle"]))
                st = p._state(r["loan_no"], f.month)
                st.bucket = r["segment"]
                st.overdue_emis = _val(r, "overdue_emis")
                st.total_overdue = _val(r, "total_overdue")
                st.total_charges = _val(r, "total_charges")
                if _val(r, "oldest_due") is not None:
                    st.oldest_due = r["oldest_due"]

        elif f.file_type == "bounce":
            bounced = {r["loan_no"] for r in rows}
            for (loan_no, month), st in p.states.items():
                if month == f.month and st.bucket == "current":
                    st.bounced_on_due = loan_no in bounced

        elif f.file_type == "representation_result":
            for r in rows:
                st = p._state(r["loan_no"], f.month)
                st.bounced_on_represent = r["result"] == "bounced"
                if r["result"] == "cleared":
                    _set_paid(st, r["result_date"])

        elif f.file_type == "charges_waiver":
            for r in rows:
                st = p._state(r["loan_no"], f.month)
                st.total_charges = _val(r, "total_charges")
                st.waiver_amount = _val(r, "waiver_amount")

        elif f.file_type == "presentation_result":
            for r in rows:
                st = p._state(r["loan_no"], f.month)
                st.cycle_status = r["result"]
                st.cycle_status_known_on = r["result_date"]
                # Cleared pays this month's EMI only: the older overdue is still owed
                # (client point 1: thank them, then the regular flow).

        elif f.file_type == "payments":
            for r in rows:
                _set_paid(p._state(r["loan_no"], month_of(r["paid_on"])), r["paid_on"])

        else:
            raise ValueError(f"unknown file type {f.file_type}")

    for loan_no, d in p.dnc.items():
        for (ln, month), st in p.states.items():
            if ln == loan_no and month >= month_of(d):
                st.dnc_on = d
    return p


def label(r: StageResult) -> str:
    """Short text for tables: bot[/message_stage][/thank_you]."""
    if r.bot is None:
        return ""
    parts = [r.bot] + ([r.message_stage] if r.message_stage else []) + (["thank_you"] if r.thank_you else [])
    return "/".join(parts)


def simulate(p: Portfolio, start: dt.date, end: dt.date) -> dict[str, dict[dt.date, StageResult]]:
    """Run the engine for every loan and day. Treats every call as connected and
    records the thank-you and charges calls on the state, as ingestion will."""
    out: dict[str, dict[dt.date, StageResult]] = {ln: {} for ln in p.loans}
    d = start
    while d <= end:
        for loan_no in p.loans:
            r = p.stage(loan_no, d)
            out[loan_no][d] = r
            st = p.state(loan_no, month_of(d))
            if r.thank_you and st.thanked_on is None:
                st.thanked_on = d
            if r.bot == "charges_1c" and st.charges_called_on is None:
                st.charges_called_on = d
        d += dt.timedelta(days=1)
    return out


def compress(days: dict[dt.date, StageResult]) -> list[tuple[dt.date, dt.date, str]]:
    """Group consecutive days with the same label into ranges (skips not-called days)."""
    ranges: list[list] = []
    for d in sorted(days):
        lab = label(days[d])
        if ranges and ranges[-1][2] == lab and ranges[-1][1] + dt.timedelta(days=1) == d:
            ranges[-1][1] = d
        else:
            ranges.append([d, d, lab])
    return [(a, b, lab) for a, b, lab in ranges if lab]
