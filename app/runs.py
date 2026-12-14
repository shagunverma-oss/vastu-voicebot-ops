"""Reports as the operator sees them (the main screen).

One report = a call type + one or more call days. For each day the operator
gives two files: the call list sent to Sarvam, then the Sarvam results file.
As soon as a day has both, the report is (re)built and ready to download.

Everything the operator reads comes from here in plain words: PlainError for
"this can't be used, here is why", and notes for "worth knowing".
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import tempfile
from pathlib import Path
from typing import Optional

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.calendar.speech import ordinal
from app.db import models as m
from app.db.session import ROOT, audit
from app.ingest.exports import parse_export
from app.ingest.outcomes import load_overrides
from app.reports import eod
from app.validation.common import read_table


class PlainError(ValueError):
    """A problem the operator can fix, worded for them."""


def files_dir() -> Path:
    d = Path(os.environ.get("VASTU_FILES_DIR", ROOT / "out" / "files"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def call_types() -> list[tuple[str, str]]:
    """(bot key, plain name) for every call type a report can be made for."""
    out = [(k, b.get("name") or b["stage_label"]) for k, b in config.bots()["bots"].items() if b.get("active", True)]
    out += [(k, b.get("name") or b["stage_label"]) for k, b in (config.bots().get("legacy_bots") or {}).items()]
    return out


def call_type_name(bot: str) -> str:
    return dict(call_types()).get(bot, bot)


# ---- files

def save_file(s: Session, kind: str, filename: str, data: bytes, user: str) -> m.StoredFile:
    sha = hashlib.sha256(data).hexdigest()
    path = files_dir() / sha
    if not path.exists():
        path.write_bytes(data)
    f = m.StoredFile(kind=kind, filename=Path(filename).name or kind, sha256=sha, size=len(data), created_by=user)
    s.add(f)
    s.flush()
    return f


def file_path(f: m.StoredFile) -> Path:
    path = files_dir() / f.sha256
    if not path.exists():
        raise PlainError(f"The file {f.filename} is no longer on the server. Please upload it again.")
    return path


# ---- reports

def new_run(s: Session, bot: str, user: str, is_test: bool = False) -> m.ReportRun:
    if bot not in dict(call_types()):
        raise PlainError("Please pick which call this report is for.")
    title = ("TEST - " if is_test else "") + call_type_name(bot)
    run = m.ReportRun(bot=bot, title=title, status="waiting", created_by=user, summary={}, notes=[], is_test=is_test)
    s.add(run)
    s.flush()
    audit(s, user, "operator", "report_started", run=run.id, bot=bot)
    return run


def days(s: Session, run: m.ReportRun) -> list[m.ReportDay]:
    return list(s.scalars(select(m.ReportDay).where(m.ReportDay.run_id == run.id).order_by(m.ReportDay.call_date)))


def _read_call_list(data: bytes, filename: str) -> pd.DataFrame:
    try:
        df = read_table(data, filename)
    except Exception:
        raise PlainError("This file could not be opened. Please upload the call list as a .csv or .xlsx file.")
    if "Loanappno" not in df.columns:
        raise PlainError("This file has no 'Loanappno' column. Is it the call list that was used for the calls?")
    df["Loanappno"] = df["Loanappno"].astype(str).str.strip()
    df = df[df["Loanappno"].ne("") & df["Loanappno"].ne("nan")]
    if df.empty:
        raise PlainError("This call list has no customers in it.")
    return df


def add_call_list(s: Session, run: m.ReportRun, filename: str, data: bytes, call_date: dt.date,
                  user: str) -> m.ReportDay:
    df = _read_call_list(data, filename)
    f = save_file(s, "call_list", filename, data, user)
    day = s.scalar(select(m.ReportDay).where(m.ReportDay.run_id == run.id, m.ReportDay.call_date == call_date))
    if day is None:
        day = m.ReportDay(run_id=run.id, call_date=call_date, call_list_file_id=f.id)
        s.add(day)
    else:                       # a corrected call list replaces the old one; results must be loaded again
        day.call_list_file_id, day.results_file_id, day.calls = f.id, None, 0
    day.loans = len(df)
    s.flush()
    audit(s, user, "operator", "call_list_added", run=run.id, call_date=call_date.isoformat(), loans=len(df),
          file=f.sha256[:12])
    _rebuild(s, run, user)
    return day


def _plain_notes(warnings: list[str], parsed_days: set, call_date: dt.date) -> list[str]:
    """Export warnings -> plain sentences. Unknown ones are passed on as they are."""
    out = []
    for w in warnings:
        if "post-call analysis" in w:
            out.append("The calling platform may still be writing up some calls (summaries are missing). "
                       "If the calls ended recently, download the results again in 15 minutes and re-upload.")
        elif "less than 15 minutes" in w:
            out.append("The last call ended less than 15 minutes ago. Download the results again in "
                       "15 minutes and re-upload, so late calls are included.")
        elif "different day" in w:
            other = ", ".join(sorted(d.strftime("%d %b") for d in parsed_days if d != call_date))
            out.append(f"Some calls in this file are from another day ({other}). Only {call_date:%d %b} is used.")
        elif "no loan_account_number" in w:
            out.append(w.split(" rows")[0] + " rows have no loan number and were left out.")
        elif "campaigns" in w:
            out.append("This file holds more than one campaign. Check it is the right download.")
        elif "disposition codes not in" in w:
            out.append("The bot saved some results the dashboard does not know yet; they are shown as they are. "
                       "(" + w.split(": ", 1)[-1] + ")")
        else:
            out.append(w)
    return out


def add_results(s: Session, run: m.ReportRun, call_date: dt.date, filename: str, data: bytes,
                user: str, expected_app: Optional[str] = None) -> list[str]:
    """expected_app: the agent the calls came from, when it is not the call type's
    usual agent (a test campaign runs on a test agent)."""
    day = s.scalar(select(m.ReportDay).where(m.ReportDay.run_id == run.id, m.ReportDay.call_date == call_date))
    if day is None:
        raise PlainError("Please upload the call list for this day first (step 1).")
    try:
        export = parse_export(data, filename, call_date=call_date, bot=run.bot)
    except Exception:
        raise PlainError("This file could not be read as a call results file. Please download the "
                         "'unified report' (or 'interactions') CSV from the calling platform and upload it as it is.")
    if not export.calls:
        raise PlainError("This results file has no calls in it.")
    expected = expected_app or config.any_bot(run.bot)["agent_id"]
    if expected not in export.app_ids:
        other = [config.bot_for_agent_id(a) for a in export.app_ids]
        named = ", ".join(call_type_name(o) for o in other if o) or "another bot"
        raise PlainError(f"This results file is from {named}, not {run.title}. Please upload the right file.")
    todays = [c for c in export.calls if c.call_date == call_date]
    if not todays:
        found = sorted({c.call_date for c in export.calls if c.call_date})
        raise PlainError(f"This file has no calls on {call_date:%d %b %Y}. It has calls on "
                         f"{', '.join(d.strftime('%d %b') for d in found)}. Check the call date in step 1.")
    listed = set(_read_call_list(file_path(s.get(m.StoredFile, day.call_list_file_id)).read_bytes(),
                                 s.get(m.StoredFile, day.call_list_file_id).filename)["Loanappno"])
    called = {c.loan_no for c in todays}
    notes = _plain_notes([w for w in export.warnings if f"not the {run.bot} agent" not in w],
                         {c.call_date for c in export.calls}, call_date)
    missing, extra = len(listed - called), len(called - listed)
    if missing and export.shape == "unified":
        notes.append(f"{missing:,} customers from the call list have no calls in this file. "
                     f"They show as 'Not Answered'.")
    if extra:
        notes.append(f"{extra:,} customers in this file were not in the call list. They are added to the report.")
    f = save_file(s, "results", filename, data, user)
    day.results_file_id, day.calls = f.id, len(todays)
    audit(s, user, "operator", "results_added", run=run.id, call_date=call_date.isoformat(), calls=len(todays),
          file=f.sha256[:12])
    run.notes = notes
    _rebuild(s, run, user)
    return notes


def report_filename(run: m.ReportRun, last_day: dt.date) -> str:
    title = config.report_settings(run.bot)["title"]
    return f"Vastu - {title} - {ordinal(last_day.day)} {last_day:%b}.xlsx"


def _rebuild(s: Session, run: m.ReportRun, user: str) -> None:
    ready = [d for d in days(s, run) if d.results_file_id]
    run.updated_at = dt.datetime.now()
    if not ready:
        run.status, run.report_file_id, run.summary = "waiting", None, {}
        return
    uploads, calls = {}, {}
    for d in ready:
        cl = s.get(m.StoredFile, d.call_list_file_id)
        rs = s.get(m.StoredFile, d.results_file_id)
        uploads[d.call_date] = _read_call_list(file_path(cl).read_bytes(), cl.filename).astype(str)
        calls[d.call_date] = [c for c in parse_export(file_path(rs).read_bytes(), rs.filename,
                                                      call_date=d.call_date, bot=run.bot).calls
                              if c.call_date == d.call_date]
    data = eod.assemble(run.bot, uploads, calls, load_overrides())
    from app.ledger import store
    kept = {} if run.is_test else store.record(s, data)   # test calls never reach the ledger
    last = max(d.call_date for d in ready)
    with tempfile.TemporaryDirectory() as tmp:
        path = eod.write(data, Path(tmp) / "report.xlsx")
        f = save_file(s, "report", report_filename(run, last), path.read_bytes(), user)
    run.report_file_id = f.id
    run.summary = {**eod.summary(data), "ledger": kept}
    run.status = "ready" if len(ready) == len(days(s, run)) else "waiting"
    from app import scripts
    sc = scripts.live_script(s, run.bot)
    run.script_id = sc.id if sc else None
    audit(s, user, "operator", "report_built", run=run.id, file=f.sha256[:12], loans=run.summary["loans"])


def recent_runs(s: Session, limit: int = 30) -> list[m.ReportRun]:
    return list(s.scalars(select(m.ReportRun).order_by(m.ReportRun.id.desc()).limit(limit)))


def next_step(s: Session, run: m.ReportRun) -> tuple[int, Optional[m.ReportDay]]:
    """1: needs a call list, 2: the day shown needs its results, 3: ready to download."""
    ds = days(s, run)
    if not ds:
        return 1, None
    waiting = [d for d in ds if not d.results_file_id]
    return (2, waiting[0]) if waiting else (3, ds[-1])
