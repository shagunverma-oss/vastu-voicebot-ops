"""Validation of a bot upload file (PLAN.md Phase 1, validation screen).

Checks: required headers and values, 10-digit phones, duplicate loans and
phones, Oriya -> Odia, blank waiver_amount, representation_date = due + 5,
speech-text dates, PTP column values, payment links / UPI IDs, unmapped headers.

Columns are matched automatically (app/validation/automap.py): same name,
known names, then the values. Columns the dashboard can work out (the PTP
columns, representation_date) or that have a standard value are filled in.

Values that can be fixed without guessing (Oriya, +91 phones, ISO dates) are
fixed in the returned frame and listed with severity 'fixed'.

`ready` is the file for Sarvam: the rows with no errors, with exactly the
headers the bot's cohort config expects. `left_out` lists the other rows and why.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

from app import config
from app.calendar.speech import is_speech_date, ordinal, speech_date, to_date, to_date_near
from app.validation.automap import clean_name, key, match_columns, other_regions_language, region_languages
from app.validation.common import (Issue, is_blank, looks_like_payment_detail, norm_header, norm_language,
                                   money_text, norm_money, norm_phone, read_table, sheet_row)


@dataclass
class UploadValidation:
    bot: str
    frame: pd.DataFrame                      # cohort headers, fixes applied
    issues: list[Issue] = field(default_factory=list)
    row_count: int = 0
    unmapped: list[str] = field(default_factory=list)
    missing_headers: list[str] = field(default_factory=list)
    header_map: dict = field(default_factory=dict)          # Sarvam header -> file column
    how: dict = field(default_factory=dict)                 # Sarvam header -> how it was matched
    call_date: Optional[dt.date] = None
    ready: pd.DataFrame = field(default_factory=pd.DataFrame)
    left_out: pd.DataFrame = field(default_factory=pd.DataFrame)

    def _n(self, sev): return sum(1 for i in self.issues if i.severity == sev)

    @property
    def error_count(self): return self._n("error")

    @property
    def warning_count(self): return self._n("warning")

    @property
    def fixed_count(self): return self._n("fixed")

    @property
    def ok(self): return self.error_count == 0


def map_upload_headers(columns, bot: str, mapping: Optional[dict] = None) -> tuple[dict, list[str]]:
    """{cohort header: source column} and the unused columns (see automap)."""
    m = match_columns(pd.DataFrame(columns=list(columns)), bot, mapping)
    return m.mapping, m.unused


DERIVED = {"ptp_count_month", "last_ptp_dates", "ptp_allowed", "ptp_max_date", "representation_date"}


def _derive(out: pd.DataFrame, cols, missing: list[dict], call_date: dt.date, res: "UploadValidation",
            ledger: Optional[list] = None) -> list:
    """Fill columns the dashboard can work out. Returns the ones it could not."""
    from app.ledger.columns import ptp_columns
    ptp = ptp_columns([], "", call_date)     # with no promise history
    loan_h = _header_for(cols, "loan_no")
    per_loan = {}
    if ledger and loan_h:                    # the promise ledger: what earlier calls were told
        for no in out[loan_h].astype(str).str.strip().unique():
            per_loan[no] = ptp_columns(ledger, no, call_date)
    due_h, state_h = _header_for(cols, "due_date"), _header_for(cols, "state")
    offset = config.calendar()["representation_offset_days"]
    left = []
    for c in missing:
        h, src = c["header"], c["source"]
        if src == "language" and state_h and state_h in res.header_map:
            out[h] = out[state_h].map(lambda v: region_languages().get(key(v), ""))
            res.how[h] = "filled"
            if (out[h] == "").any():
                unknown = sorted({str(v) for v, lang in zip(out[state_h], out[h]) if not lang and str(v).strip()})
                other = other_regions_language()
                out[h] = out[h].where(out[h] != "", other)
                if unknown:
                    res.issues.append(Issue("warning", "language_guessed",
                                            f"regions {', '.join(unknown[:10])} have no language set, so they get {other or 'no language'}"
                                            " (change this in config/column_aliases.yaml)", column=h))
        elif "default" in c:
            out[h] = c["default"]
            res.how[h] = "default"
        elif src in ptp and per_loan:
            out[h] = out[loan_h].astype(str).str.strip().map(lambda n: str(per_loan.get(n, ptp)[src]))
            res.how[h] = "filled"
        elif src in ptp:
            out[h] = str(ptp[src])
            res.how[h] = "filled"
        elif src == "representation_date" and due_h:
            def rep(v):
                try:
                    return speech_date(to_date_near(v, call_date) + dt.timedelta(days=offset))
                except ValueError:
                    return ""
            out[h] = out[due_h].map(rep)
            res.how[h] = "filled"
        else:
            left.append(c)
    return left


def validate_upload_frame(df: pd.DataFrame, bot: str, mapping: Optional[dict] = None,
                          call_date: Optional[dt.date] = None, ledger: Optional[list] = None,
                          skip: Optional[dict] = None) -> UploadValidation:
    """ledger: earlier promises (PtpEntry) for the promise columns.
    skip: loan -> reason (or a function of the file's loan numbers giving that), for
    loans that earlier calls take off today's list."""
    cols = config.cohort(bot)["columns"]
    call_date = call_date or dt.date.today()
    match = match_columns(df, bot, mapping)
    header_map, unmapped = match.mapping, match.unused
    res = UploadValidation(bot, pd.DataFrame(), row_count=len(df), unmapped=unmapped,
                           header_map=dict(header_map), how=dict(match.how), call_date=call_date)
    add = res.issues.append

    for h in unmapped:
        add(Issue("warning", "unmapped_header", f"column {h!r} is not needed by this bot and is left out",
                  column=str(h)))
    out = pd.DataFrame({c["header"]: (df[header_map[c["header"]]].astype(object)
                                      if c["header"] in header_map else "") for c in cols})
    out = out.astype(object).where(~out.isna(), "")
    missing = _derive(out, cols, [c for c in cols if c["header"] not in header_map], call_date, res, ledger)
    for c in missing:
        res.how.setdefault(c["header"], "")
        if c.get("required"):
            res.missing_headers.append(c["header"])
            add(Issue("error", "missing_column", f"required column {c['header']!r} is missing",
                      column=c["header"]))
    filled = {h for h, how in res.how.items() if how in ("filled", "default")}
    branch_col = next((f for f in unmapped if key(f) == "branch"), None)
    letters = lambda v: re.sub(r"[^a-z]", "", str(v).lower())
    # Vastu sometimes puts a branch name in the name column (4,242 loans on 12 Nov 2026,
    # usually another branch's name), so any branch named in the file counts.
    branches = {letters(b) for b in df[branch_col]} - {""} if branch_col is not None else set()

    for i in range(len(out)):
        r = sheet_row(i)
        for c in cols:
            h = c["header"]
            if h not in header_map and h not in filled:
                continue
            v = out.at[i, h]
            if is_blank(v):
                if c.get("required"):
                    code = "blank_waiver" if c["source"] == "waiver_amount" else "blank_value"
                    msg = ("waiver_amount is blank: write 0 when there is no waiver"
                           if code == "blank_waiver" else f"{h} is blank")
                    add(Issue("error", code, msg, row=r, column=h))
                out.at[i, h] = ""
                continue
            s = str(v).strip()
            if looks_like_payment_detail(s):
                add(Issue("error", "payment_detail", "looks like a payment link or UPI ID", row=r, column=h, value=s))
            t = c.get("type")
            if t == "phone":
                p = norm_phone(s)
                if p is None:
                    add(Issue("error", "bad_phone", "phone must be 10 digits", row=r, column=h, value=s))
                elif p != s:
                    add(Issue("fixed", "phone", f"{s} -> {p}", row=r, column=h, value=s))
                    out.at[i, h] = p
            elif t == "money":
                try:
                    plain = money_text(norm_money(s))
                    if plain != s:
                        add(Issue("fixed", "money", f"{s} -> {plain}", row=r, column=h, value=s))
                        out.at[i, h] = plain
                except ValueError:
                    add(Issue("error", "bad_money", "not a number", row=r, column=h, value=s))
            elif t == "day_month":           # "5th December", as the live Bucket X lists
                try:
                    d = to_date_near(s, call_date)
                    fixed = f"{ordinal(d.day)} {d:%B}"
                    if fixed != s:
                        add(Issue("fixed", "date_format", f"{s} -> {fixed}", row=r, column=h, value=s))
                        out.at[i, h] = fixed
                except ValueError:
                    add(Issue("error", "bad_date", "not a date", row=r, column=h, value=s))
            elif t == "speech_date":
                if not is_speech_date(s):
                    try:
                        fixed = speech_date(to_date_near(v, call_date))
                        add(Issue("fixed", "date_format", f"{s} -> {fixed}", row=r, column=h, value=s))
                        out.at[i, h] = fixed
                    except ValueError:
                        add(Issue("error", "bad_date", "not a date", row=r, column=h, value=s))
            elif c["source"] == "name" and letters(s) in branches:
                add(Issue("error", "name_is_branch", "the name column has the branch name, not the customer's name",
                          row=r, column=h, value=s))
            elif c["source"] == "name":
                tidy = clean_name(s)
                if tidy != s:
                    add(Issue("fixed", "name", f"{s} -> {tidy}", row=r, column=h, value=s))
                    out.at[i, h] = tidy
            elif c["source"] == "language":
                fixed = norm_language(s)
                if fixed != s:
                    add(Issue("fixed", "language", f"{s} -> {fixed}", row=r, column=h, value=s))
                    out.at[i, h] = fixed
            elif c["source"] == "ptp_allowed" and s.lower() not in ("yes", "no"):
                add(Issue("error", "bad_value", "ptp_allowed must be yes or no", row=r, column=h, value=s))
            elif c["source"] == "ptp_count_month" and s not in ("0", "1", "2"):
                add(Issue("error", "bad_value", "ptp_count_month must be 0, 1 or 2", row=r, column=h, value=s))
            elif c["source"] == "message_stage" and s not in MESSAGE_STAGES:
                add(Issue("error", "bad_value", "message_stage must be one of " + ", ".join(MESSAGE_STAGES),
                          row=r, column=h, value=s))
            elif c["source"] == "cycle_status" and s not in ("cleared", "bounced", "pending"):
                add(Issue("error", "bad_value", "cycle_status must be cleared, bounced or pending",
                          row=r, column=h, value=s))
            elif c["source"] == "segment" and s not in ("1-29", "30-59"):
                add(Issue("error", "bad_value", "segment must be 1-29 or 30-59", row=r, column=h, value=s))

    loan_h = _header_for(cols, "loan_no")
    if skip is not None and loan_h in header_map:
        if callable(skip):                    # works out the reasons from the loans in this file
            skip = skip([str(v).strip() for v in out[loan_h]])
        for i, v in enumerate(out[loan_h]):
            why = skip.get(str(v).strip())
            if why:
                add(Issue("error", "earlier_call", why, row=sheet_row(i), column=loan_h, value=str(v)))
    _check_representation(out, cols, res)
    _check_duplicates(out, cols, res)
    res.frame = out
    _split(res)
    return res


MESSAGE_STAGES = ("reminder", "legal_warning", "field_visit", "sarfaesi", "thank_you")


def _split(res: UploadValidation) -> None:
    """Rows with an error are left out of the Sarvam file, with the reason.
    A missing column is not a row problem: then nothing is ready."""
    if res.missing_headers:
        res.ready, res.left_out = res.frame.iloc[0:0], pd.DataFrame()
        return
    bad: dict[int, list[str]] = {}
    for i in res.issues:
        if i.severity == "error" and i.row:
            bad.setdefault(i.row - 2, []).append(i.message if i.code == "earlier_call" else f"{i.column}: {i.message}")
        elif i.severity == "error" and i.code == "duplicate_loan":
            rows = [int(x) - 2 for x in re.findall(r"\d+", i.message.split("rows", 1)[-1])]
            for r in rows[1:]:          # keep the first copy of a duplicated loan
                bad.setdefault(r, []).append(f"{i.column}: same loan as row {rows[0] + 2}")
    keep = [i for i in range(len(res.frame)) if i not in bad]
    res.ready = res.frame.iloc[keep].reset_index(drop=True)
    lo = res.frame.iloc[sorted(bad)].copy()
    lo.insert(0, "Row in your file", [i + 2 for i in sorted(bad)])
    lo.insert(1, "Why it was left out", ["; ".join(bad[i]) for i in sorted(bad)])
    res.left_out = lo.reset_index(drop=True)


def _header_for(cols, source):
    return next((c["header"] for c in cols if c["source"] == source), None)


def _check_representation(out: pd.DataFrame, cols, res: UploadValidation) -> None:
    due_h, rep_h = _header_for(cols, "due_date"), _header_for(cols, "representation_date")
    if not due_h or not rep_h or rep_h not in out or due_h not in out:
        return
    offset = config.calendar()["representation_offset_days"]
    for i in range(len(out)):
        try:
            due, rep = to_date(out.at[i, due_h]), to_date(out.at[i, rep_h])
        except ValueError:
            continue  # already reported
        if rep != due + dt.timedelta(days=offset):
            res.issues.append(Issue("error", "representation_date",
                                    f"representation_date should be due date + {offset} "
                                    f"({speech_date(due + dt.timedelta(days=offset))})",
                                    row=sheet_row(i), column=rep_h, value=str(out.at[i, rep_h])))


def _check_duplicates(out: pd.DataFrame, cols, res: UploadValidation) -> None:
    for source, severity, code in (("loan_no", "error", "duplicate_loan"), ("phone", "warning", "duplicate_phone")):
        h = _header_for(cols, source)
        if not h or h not in out:
            continue
        vals = out[h].astype(str).str.strip()
        dup = out[vals.duplicated(keep=False) & (vals != "")]
        for v, grp in dup.groupby(vals[dup.index]):
            res.issues.append(Issue(severity, code, f"{h} {v} appears {len(grp)} times "
                                    f"(rows {[sheet_row(i) for i in grp.index]})", column=h, value=str(v)))


def validate_upload_file(path, bot: str, mapping: Optional[dict] = None, filename: str = "",
                         call_date: Optional[dt.date] = None) -> UploadValidation:
    raw = path if isinstance(path, bytes) else Path(path).read_bytes()
    df = read_table(raw, filename or str(path))
    df = df.astype(object).where(~df.isna(), "")
    return validate_upload_frame(df, bot, mapping, call_date)
