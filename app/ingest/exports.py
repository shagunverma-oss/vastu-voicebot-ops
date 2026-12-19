"""Sarvam export parsing (PLAN.md Phase 2).

Two shapes:
  interactions  one row per CONNECTED call; agent variables as flat
                `agent_variables.<name>` columns. Seen in the Aug-Oct 2026 exports.
  unified       has `connectivity_status` (connected / no_answer / busy / failed),
                so every dialling attempt is a row. Checked against the 12 Dec
                2026 Bucket X export; not-connected rows have no start_datetime,
                only attempted_at.

parse_export() never writes anything. It returns normalised CallRecords plus
warnings for the operator to read before confirming.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from app import config
from app.calendar.speech import date_in_text, to_date_near
from app.dispositions import known
from app.validation.common import is_blank, norm_phone, read_table

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
AV = "agent_variables."
FLAG_NAMES = ("cash_collection", "waiver_requested", "waiver_offer_accepted", "legal_warning_given",
              "field_visit_warning_given", "death_case", "human_callback", "cash_deposit_help")
UNANALYSED_SHARE = 0.20      # warn when more than this share looks unanalysed
UNANALYSED_MIN_SECONDS = 20  # shorter calls often end before anything is said: no summary is normal
SETTLE_MINUTES = 15          # PLAN.md 0.5: never pull within 15 minutes of the campaign ending


@dataclass
class CallRecord:
    interaction_id: str
    loan_no: str
    phone: Optional[str]
    app_id: str
    campaign_id: str
    cohort_id: str
    app_version: str
    started_at: Optional[dt.datetime]      # IST, naive
    ended_at: Optional[dt.datetime]
    call_date: dt.date
    connected: bool
    duration: float
    disposition: str                        # "na" when the bot saved nothing
    summary: Optional[str]
    ptp_date: Optional[dt.date]
    flags: dict = field(default_factory=dict)
    agent_variables: dict = field(default_factory=dict)
    ptp_source: str = ""                    # bot / summary: where ptp_date came from
    status: str = ""                        # connected / no_answer / busy / failed (unified exports)


@dataclass
class ExportFile:
    shape: str
    calls: list[CallRecord]
    warnings: list[str]
    row_count: int
    app_ids: set[str]
    campaign_ids: set[str]


_FORMATS = ("%b %d, %Y, %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S",
            "%d-%m-%Y %H:%M:%S")


def parse_time(v) -> Optional[dt.datetime]:
    """Export timestamps -> naive IST. Naive text is taken as IST already (the
    Oct exports start at 09:00); text with an offset or Z is converted."""
    if is_blank(v):
        return None
    s = str(v).strip()
    if re.search(r"(Z|[+-]\d\d:?\d\d)$", s):
        t = pd.Timestamp(s)
        return t.tz_convert(IST).tz_localize(None).to_pydatetime()
    for fmt in _FORMATS:
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            pass
    return pd.Timestamp(s).to_pydatetime()


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes")


def _date(v, near: Optional[dt.date]) -> Optional[dt.date]:
    if is_blank(v):
        return None
    try:
        return to_date_near(v, near or dt.date.today(), future=True)
    except ValueError:
        return None


# Codes that mean "the customer promised a date". When the bot saved no date
# for one of these, the date written in the call summary is used.
PROMISE_CODES = {"ptp", "future_ptp", "promised_to_pay"}


def _ptp(av: dict, disposition: str, near: Optional[dt.date]) -> tuple[Optional[dt.date], str]:
    """Promised date: the bot's ptp_date, then promised_to_pay_date, then (for a
    promise) a date in the summary - the same reading the Dec 2026 reports used."""
    for key in ("ptp_date", "promised_to_pay_date"):
        d = _date(av.get(key), near)
        if d:
            return d, "bot"
    if disposition in PROMISE_CODES and near:
        d = date_in_text(str(av.get("summary") or ""), near)
        if d:
            return d, "summary"
    return None, ""


def detect_shape(columns) -> str:
    return "unified" if "connectivity_status" in columns else "interactions"


def parse_frame(df: pd.DataFrame, call_date: Optional[dt.date] = None,
                now: Optional[dt.datetime] = None, bot: Optional[str] = None) -> ExportFile:
    shape = detect_shape(df.columns)
    warnings: list[str] = []
    df = df.astype(object).where(~df.isna(), None)
    calls: list[CallRecord] = []
    bad_loan = 0
    seen: set[str] = set()
    dupes = 0
    for r in df.to_dict("records"):
        iid = str(r.get("interaction_id") or "").strip()
        if iid.upper() == "NO_INTERACTION_ID":   # placeholder on every failed attempt: not a real id
            iid = ""
        if iid and iid in seen:            # the platform sometimes lists one call twice
            dupes += 1
            continue
        if iid:
            seen.add(iid)
        av = {k[len(AV):]: v for k, v in r.items() if k.startswith(AV) and not is_blank(v)}
        loan_no = str(av.get("loan_account_number") or "").strip()
        if not loan_no:
            bad_loan += 1
            continue
        started = parse_time(r.get("start_datetime") or r.get("attempted_at"))
        ended = parse_time(r.get("end_datetime"))
        if shape == "unified":
            status = str(r.get("connectivity_status") or "").strip().lower() or "failed"
            status = "connected" if status == "answered" else status
        else:
            status = "connected"
        connected = status == "connected"
        disposition = str(av.get("disposition") or "na").strip() if connected else "not_answered"
        flags = {k: True for k in FLAG_NAMES if _truthy(av.get(k))}
        day = started.date() if started else call_date
        ptp_date, ptp_source = _ptp(av, disposition, day)
        calls.append(CallRecord(
            interaction_id=str(r.get("interaction_id") or ""), loan_no=loan_no,
            phone=norm_phone(r.get("user_contact")), app_id=str(r.get("app_id") or ""),
            campaign_id=str(r.get("campaign_id") or ""), cohort_id=str(r.get("cohort_id") or ""),
            app_version=str(r.get("app_version") or ""), started_at=started, ended_at=ended,
            call_date=day,
            connected=connected, duration=float(r.get("duration_in_seconds") or 0), status=status,
            disposition=disposition, summary=(None if is_blank(av.get("summary")) else str(av["summary"])),
            ptp_date=ptp_date, ptp_source=ptp_source, flags=flags, agent_variables=av))

    if bad_loan:
        warnings.append(f"{bad_loan} rows have no loan_account_number and were skipped")
    if dupes:
        warnings.append(f"{dupes} rows repeated an interaction_id and were counted once")
    app_ids = {c.app_id for c in calls}
    campaigns = {c.campaign_id for c in calls}
    if call_date:
        off = sum(1 for c in calls if c.call_date != call_date)
        if off:
            warnings.append(f"{off} calls started on a different day than {call_date}")
    if bot:
        expected = config.any_bot(bot)["agent_id"]
        others = app_ids - {expected}
        if others:
            warnings.append(f"export app_id {sorted(others)} is not the {bot} agent ({expected})")
        unknown = sorted({c.disposition for c in calls if c.connected and not known(bot, c.disposition)}
                         - {"na", "not_answered"})
        if unknown:
            warnings.append(f"disposition codes not in the {bot} config: {unknown}")
    if len(campaigns) > 1:
        warnings.append(f"export holds {len(campaigns)} campaigns: {sorted(campaigns)}")
    connected = [c for c in calls if c.connected]
    longer = [c for c in connected if c.duration >= UNANALYSED_MIN_SECONDS]
    unanalysed = [c for c in longer if c.disposition in ("call_disconnected", "na") and not c.summary]
    if longer and len(unanalysed) / len(longer) > UNANALYSED_SHARE:
        warnings.append(f"{len(unanalysed)} of {len(longer)} connected calls of {UNANALYSED_MIN_SECONDS}s or more "
                        f"have no summary: the post-call analysis may not have finished")
    ends = [c.ended_at or c.started_at for c in calls if (c.ended_at or c.started_at)]
    now = now or dt.datetime.now(IST).replace(tzinfo=None)
    if ends and (now - max(ends)) < dt.timedelta(minutes=SETTLE_MINUTES):
        warnings.append(f"the last call ended less than {SETTLE_MINUTES} minutes ago: pull the export again later")
    return ExportFile(shape, calls, warnings, len(df), app_ids, campaigns)


def parse_export(path_or_bytes, filename: str = "", call_date: Optional[dt.date] = None,
                 now: Optional[dt.datetime] = None, bot: Optional[str] = None) -> ExportFile:
    df = read_table(path_or_bytes, filename or str(path_or_bytes))
    return parse_frame(df, call_date, now, bot)
