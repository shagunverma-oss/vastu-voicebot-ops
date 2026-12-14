"""Best call per loan per day, and manual overrides. Pure functions: the
database layer (app/ingest/store.py) and the reports both use these.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from app.config import ROOT
from app.dispositions import NOT_ANSWERED, best_of_day_mode, rank, tie_mode
from app.ingest.exports import CallRecord


@dataclass
class Outcome:
    loan_no: str
    call_date: dt.date
    code: str                           # disposition, or not_answered
    call: Optional[CallRecord] = None   # the call that won (None when not answered)
    override_source: Optional[str] = None
    attempts: list = field(default_factory=list)   # every attempt that day (unified exports)

    @property
    def connected(self) -> bool:
        return self.call is not None and self.call.connected


def _sort_time(c: CallRecord):
    return c.started_at or dt.datetime.min


def best_call(bot: str, calls: list[CallRecord]) -> Optional[CallRecord]:
    """The call that represents a loan's day.
    priority mode: best disposition rank; ties go to the latest call, or the
    longest when the bot's config says `tie: longest`.
    longest mode (legacy reports): the longest connected call."""
    connected = [c for c in calls if c.connected]
    if not connected:
        return None
    if best_of_day_mode(bot) == "longest":
        return max(connected, key=lambda c: (c.duration, _sort_time(c)))
    if tie_mode(bot) == "longest":
        return min(connected, key=lambda c: (rank(bot, c.disposition), -c.duration))
    return min(connected, key=lambda c: (rank(bot, c.disposition), -_sort_time(c).timestamp()
                                         if c.started_at else 0))


def day_outcomes(bot: str, call_date: dt.date, calls: Iterable[CallRecord], upload_loans: Iterable[str],
                 overrides: Optional[dict[str, str]] = None) -> dict[str, Outcome]:
    """One Outcome per loan for the day: every loan in the upload, plus any loan
    that appears only in the export. Overrides are keyed 'loan|YYYY-MM-DD'."""
    by_loan: dict[str, list[CallRecord]] = {}
    for c in calls:
        by_loan.setdefault(c.loan_no, []).append(c)
    out = {}
    for loan_no in set(upload_loans) | set(by_loan):
        attempts = by_loan.get(loan_no, [])
        call = best_call(bot, attempts)
        out[loan_no] = Outcome(loan_no, call_date, call.disposition if call else NOT_ANSWERED, call,
                               attempts=attempts)
    for key, code in (overrides or {}).items():
        loan_no, _, day = key.partition("|")
        if day == call_date.isoformat() and loan_no in out:
            out[loan_no].code = code
            out[loan_no].override_source = "na_overrides"
    return out


def best_code_across_days(bot: str, per_day: dict[dt.date, Outcome]) -> str:
    """Best Code for a report: best rank across the days; ties go to the newest day."""
    best, best_rank = NOT_ANSWERED, rank(bot, NOT_ANSWERED)
    for day in sorted(per_day, reverse=True):
        r = rank(bot, per_day[day].code)
        if r < best_rank:
            best, best_rank = per_day[day].code, r
    return best


def load_overrides(path: Optional[Path] = None) -> dict[str, str]:
    """na_overrides.json: {"<loan>|<YYYY-MM-DD>": "<disposition code>"}.
    Format assumed until the real file arrives. Missing file -> no overrides."""
    path = path or Path(os.environ.get("NA_OVERRIDES_PATH", ROOT / "private" / "na_overrides.json"))
    if not Path(path).exists():
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("na_overrides.json must be an object keyed 'loan|YYYY-MM-DD'")
    return {str(k): str(v) for k, v in data.items()}
