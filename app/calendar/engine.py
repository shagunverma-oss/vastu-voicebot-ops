"""Calendar engine: which bot (if any) calls a loan on a given day.

The rules live in config/calendar.yaml (read its header for the order of
checks). Bots never calculate dates; this module does, from the call date,
the loan's cycle and list, and what the client's files and earlier calls say.

The flow is by days past due (DPD), counted from the oldest unpaid EMI.
"""
from __future__ import annotations

import calendar as _cal
import datetime as dt
import re
from typing import Iterable, Optional

from app import config
from app.domain import Loan, LoanMonthState, PtpEntry, StageResult, month_of

_TOKEN = re.compile(r"^cycle_day\s*([+-])\s*(\d+)$")

_REQUIRES_LABEL = {
    "bounced_on_due": "bounce file",
    "bounced_on_represent": "re-presentation result",
}
DPD_LISTS = ("1-29", "30-59")


def month_end(d: dt.date) -> int:
    return _cal.monthrange(d.year, d.month)[1]


def resolve_day(token, d: dt.date, cycle: int) -> int:
    if isinstance(token, int):
        return token
    t = str(token).strip()
    if t == "month_end":
        return month_end(d)
    if t == "cycle_day":
        return cycle
    m = _TOKEN.match(t)
    if m:
        n = int(m[2])
        return cycle + n if m[1] == "+" else cycle - n
    if t.isdigit():
        return int(t)
    raise ValueError(f"calendar.yaml: unknown day token {token!r}")


def _in(window: dict, d: dt.date, cycle: int) -> bool:
    return resolve_day(window["from"], d, cycle) <= d.day <= resolve_day(window["to"], d, cycle)


def _months_back(d: dt.date, n: int) -> tuple[int, int]:
    y, m = d.year, d.month - n
    while m < 1:
        y, m = y - 1, m + 12
    return y, m


def oldest_due(loan: Loan, state: LoanMonthState, d: dt.date, cal: Optional[dict] = None) -> dt.date:
    """The EMI date DPD counts from: the client's value, else by list (calendar.yaml)."""
    if state.oldest_due is not None:
        return state.oldest_due
    cal = cal or config.calendar()
    y, m = _months_back(d, cal["oldest_due_months_back"].get(state.bucket, 0))
    return dt.date(y, m, min(loan.cycle, _cal.monthrange(y, m)[1]))


def _status_known(state: LoanMonthState, d: dt.date) -> bool:
    return state.cycle_status is not None and (
        state.cycle_status_known_on is None or state.cycle_status_known_on < d)


def _unmet(window: dict, state: LoanMonthState) -> dict:
    return {k: v for k, v in (window.get("requires") or {}).items() if getattr(state, k) != v}


def stage_for(loan: Loan, state: Optional[LoanMonthState], d: dt.date,
              cal: Optional[dict] = None, promises: Iterable[PtpEntry] = ()) -> StageResult:
    cal = cal or config.calendar()

    if state is None or state.bucket is None:
        return StageResult(None, "not in any list this month")
    if state.month != month_of(d):
        raise ValueError(f"state is for {state.month}, call date is {d}")
    if state.dnc_on is not None and state.dnc_on < d:
        return StageResult(None, f"DNC since {state.dnc_on}")

    due0 = oldest_due(loan, state, d, cal)
    dpd = (d - due0).days
    cycle_day = min(loan.cycle, month_end(d))
    rank = {b: i for i, b in enumerate(cal["priority"])}
    found: list[StageResult] = []
    waiting: list[str] = []

    def add(bot, reason, **kw):
        found.append(StageResult(bot, reason, dpd=dpd if dpd > 0 else None, oldest_due=due0, **kw))

    paid = state.paid_on is not None and state.paid_on < d

    # Charges (Risk-X C): one call, also for a loan paid late.
    ch = cal["charges"]
    if state.charges_called_on is None or state.charges_called_on == d:
        late = (paid and state.bounced_on_due and
                state.paid_on < d <= state.paid_on + dt.timedelta(days=ch["after_late_payment_days"]))
        due_now = not paid and dpd == ch["dpd"] and state.bucket == "current" and state.bounced_on_due
        if (late or due_now) and any(getattr(state, f) is None for f in ch.get("needs", [])):
            waiting.append("charges file")
        elif late:
            add(ch["bot"], f"charges call after the late payment on {state.paid_on}")
        elif due_now:
            add(ch["bot"], f"charges call on DPD {dpd}")

    if paid:
        if found:
            return found[0]
        if waiting:
            return StageResult(None, f"paid on {state.paid_on}; charges call waiting for charges file")
        return StageResult(None, f"paid on {state.paid_on}")

    # Promise follow-up: on the promised date and the day after.
    after = dt.timedelta(days=cal["ptp_followup"]["days_after"])
    due_promises = [p.ptp_date for p in promises
                    if p.loan_no == loan.loan_no and not p.kept and p.ptp_date <= d <= p.ptp_date + after]
    if due_promises:
        add(cal["ptp_followup"]["bot"], "promise follow-up", promise=max(due_promises))

    if d.day < cycle_day:
        # Before this month's presentation.
        w = cal["overdue_predue"] if state.bucket in DPD_LISTS else cal["predue"]
        if _in(w, d, loan.cycle):
            add(w["bot"], "overdue customer before the presentation" if state.bucket in DPD_LISTS
                else "before the due date")
    else:
        cleared = state.bucket in DPD_LISTS and _status_known(state, d) and state.cycle_status == "cleared"
        known = state.cycle_status_known_on or due0
        thank = (cleared and state.thanked_on in (None, d)        # retried until it connects
                 and (d - known).days <= cal["thank_you_days"])
        if state.bucket == "current" and state.bounced_on_due is not True:
            if state.bounced_on_due is None and dpd > 0:
                waiting.append(_REQUIRES_LABEL["bounced_on_due"])
        elif thank:
            add("dpd_overdue", "presentation cleared: thank-you call", message_stage="thank_you",
                cycle_status="cleared", thank_you=True)
        elif dpd > 0:
            for w in cal["dpd_flow"]:
                if not (w["from"] <= dpd <= w["to"]):
                    continue
                unmet = _unmet(w, state)
                if unmet:
                    waiting += [_REQUIRES_LABEL.get(k, k) for k in unmet if getattr(state, k) is None]
                    continue
                r = dict(message_stage=w.get("message_stage"))
                if w["bot"] == "dpd_overdue":
                    r["cycle_status"] = state.cycle_status if _status_known(state, d) else "pending"
                add(w["bot"], f"DPD {dpd}", **r)
                break

    if found:
        found.sort(key=lambda r: rank.get(r.bot, len(rank)))
        return found[0]
    if waiting:
        return StageResult(None, "waiting for " + ", ".join(sorted(set(waiting))), dpd=dpd, oldest_due=due0)
    if dpd >= 60:
        return StageResult(None, f"DPD {dpd}: not called by the voicebot", dpd=dpd, oldest_due=due0)
    return StageResult(None, "no calling window today", dpd=dpd if dpd > 0 else None, oldest_due=due0)
