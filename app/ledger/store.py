"""What earlier calls leave behind, kept in the database.

record() runs every time a report is built from Sarvam results. For each loan
and day it saves the day's outcome, every promise to pay (the PTP ledger), the
follow-ups the bot's config asks for, and death cases (do-not-call list).
It is safe to run again: the rows for the report's days are replaced.

The "Files for Sarvam" step reads it back: skip_reasons() says which loans
drop out of the next list (config/recall.yaml), ptp_entries() gives the
promise history for the bots that need it.
"""
from __future__ import annotations

import datetime as dt
import re
from functools import lru_cache
from typing import Iterable, Optional

import yaml
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config
from app.db import models as m
from app.dispositions import NOT_ANSWERED, followup_map, label
from app.domain import PtpEntry
from app.ingest.exports import PROMISE_CODES

CHUNK = 900


def _chunks(items: list, n: int = CHUNK):
    for i in range(0, len(items), n):
        yield items[i:i + n]


@lru_cache
def recall_rules() -> dict:
    with open(config.CONFIG_DIR / "recall.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _cycle(due: str) -> int:
    m_ = re.search(r"\d{4}-\d{2}-(\d{2})", str(due)) or re.match(r"\s*(\d{1,2})", str(due))
    return int(m_.group(1)) if m_ else 0


def _ensure_loans(s: Session, loans: dict) -> None:
    """The ledger points at the loans table; add the loans it has not seen."""
    nos = list(loans)
    have = set()
    for part in _chunks(nos):
        have |= set(s.scalars(select(m.LoanRecord.loan_no).where(m.LoanRecord.loan_no.in_(part))))
    for no in nos:
        if no in have:
            continue
        L = loans[no]
        s.add(m.LoanRecord(loan_no=no, name=str(L.name or "")[:255], phone=str(L.phone or "")[:16],
                           language=L.language or None, state=L.state or None, cycle=_cycle(L.due),
                           emi_amount=float(L.emi or 0)))
    s.flush()


def record(s: Session, data) -> dict:
    """Save what a report's calls tell us. `data` is reports.eod.EodData."""
    bot, days, nos = data.bot, list(data.days), list(data.loans)
    kinds = followup_map(bot)
    for part in _chunks(nos):
        s.execute(delete(m.LoanOutcome).where(m.LoanOutcome.bot == bot, m.LoanOutcome.call_date.in_(days),
                                              m.LoanOutcome.loan_no.in_(part)))
        s.execute(delete(m.PtpLedger).where(m.PtpLedger.bot == bot, m.PtpLedger.call_date.in_(days),
                                            m.PtpLedger.loan_no.in_(part)))
        s.execute(delete(m.Followup).where(m.Followup.created_on.in_(days), m.Followup.loan_no.in_(part),
                                           m.Followup.kind.in_(set(kinds.values()) - {"dnc"})))
    _ensure_loans(s, data.loans)
    dnc = set()
    for part in _chunks(nos):
        dnc |= set(s.scalars(select(m.DncEntry.loan_no).where(m.DncEntry.loan_no.in_(part))))
    counts = {"outcomes": 0, "promises": 0, "followups": 0, "dnc": 0}
    for no, per_day in data.outcomes.items():
        for day, o in per_day.items():
            s.add(m.LoanOutcome(loan_no=no, call_date=day, bot=bot, best_disposition=o.code,
                                override_source=o.override_source))
            counts["outcomes"] += 1
            calls = [a for a in (o.attempts or ([o.call] if o.call else [])) if a and a.connected]
            promised = {(a.ptp_date, a.interaction_id) for a in calls if a.disposition in PROMISE_CODES and a.ptp_date}
            for ptp_date, call_id in sorted(promised, key=lambda x: x[0]):
                s.add(m.PtpLedger(loan_no=no, month=f"{day:%Y-%m}", call_id=str(call_id or "")[:64],
                                  call_date=day, bot=bot, ptp_date=ptp_date))
                counts["promises"] += 1
            for kind in sorted({kinds[a.disposition] for a in calls if a.disposition in kinds}
                               | {kinds[f] for a in calls for f, on in (a.flags or {}).items() if on and f in kinds}):
                if kind == "dnc":
                    if no not in dnc:
                        dnc.add(no)
                        s.add(m.DncEntry(loan_no=no, reason="death case", since=day,
                                         source=f"{label('death_case', bot)} on the {config.any_bot(bot).get('name', bot)} call"))
                        counts["dnc"] += 1
                else:
                    s.add(m.Followup(kind=kind, loan_no=no, created_on=day))
                    counts["followups"] += 1
    s.flush()
    return counts


def ptp_entries(s: Session, loan_nos: Optional[Iterable[str]] = None) -> list[PtpEntry]:
    q = select(m.PtpLedger)
    rows = []
    if loan_nos is None:
        rows = list(s.scalars(q))
    else:
        for part in _chunks(list(loan_nos)):
            rows += list(s.scalars(q.where(m.PtpLedger.loan_no.in_(part))))
    return [PtpEntry(r.loan_no, r.call_date, r.ptp_date, r.bot, r.call_id, r.kept) for r in rows]


def dnc_map(s: Session) -> dict[str, dt.date]:
    return {r.loan_no: r.since for r in s.scalars(select(m.DncEntry))}


def skip_reasons(s: Session, bot: str, call_date: dt.date, loan_nos: Iterable[str]) -> dict[str, str]:
    """Loan -> plain reason it is left out of today's list."""
    nos = [str(n) for n in loan_nos]
    out: dict[str, str] = {}
    for part in _chunks(nos):
        for r in s.scalars(select(m.DncEntry).where(m.DncEntry.loan_no.in_(part))):
            out[r.loan_no] = f"Do not call: {r.reason} reported on {r.since:%d %b %Y}"
    rule = recall_rules().get(bot)
    if not rule:
        return out
    start = call_date.replace(day=1)
    outcomes: dict[str, list] = {}
    for part in _chunks([n for n in nos if n not in out]):
        for r in s.scalars(select(m.LoanOutcome).where(
                m.LoanOutcome.bot == bot, m.LoanOutcome.loan_no.in_(part),
                m.LoanOutcome.call_date >= start, m.LoanOutcome.call_date < call_date)):
            outcomes.setdefault(r.loan_no, []).append(r)
    promises: dict[str, list] = {}
    for p in ptp_entries(s, list(outcomes)):
        if p.bot == bot and start <= p.call_date < call_date:
            promises.setdefault(p.loan_no, []).append(p)
    keep, drop = set(rule.get("keep") or []), set(rule.get("drop") or [])
    promise_codes = set(rule.get("promise_codes") or [])
    for no, rows in outcomes.items():
        rows.sort(key=lambda r: r.call_date, reverse=True)
        for r in rows:
            code = r.best_disposition
            if code in promise_codes:
                later = [p.ptp_date for p in promises.get(no, []) if p.ptp_date > call_date]
                if later:
                    out[no] = f"Promised to pay on {max(later):%d %b} (call on {r.call_date:%d %b})"
                    break
                continue                      # no date, or the date has come: call again
            if (keep and code not in keep) or (drop and code in drop):
                out[no] = f"Already reached: {label(code, bot)} on {r.call_date:%d %b}"
                break
    return out
