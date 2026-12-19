"""EOD report: one engine for every bot (PLAN.md Phase 2).

The standard layout is the one Vastu receives today (the 12 Dec 2026 "Bucket X
Calling EOD Report"):

  Pivot        Best Code counts among connected loans; Connected vs Not
               Connected; Not Connected split into No Answer / Busy / Call
               Failed. COUNTIFS formulas when LibreOffice can recalculate,
               plain values otherwise.
  Final        one row per loan, in call-list order: loan details, Connect
               Status, Best Code, any bot-specific columns, Disposition /
               Summary / Duration for each call day (newest first), PTP Date.
  Requests     Field Collection / Callback / Waiver requests, one sheet each,
               for bots that can capture them.

Only these columns go out: Sarvam's other columns (transcripts, ids, audio
links, costs) are dropped. Links and UPI IDs are removed from summaries.

`report.layout: legacy` (the Aug-Nov pre-due bot) keeps the old layout so the
October reports rebuild exactly: "Not Answered" cells, rounded-to-2 durations,
rows grouped by Best Code, no PTP Date, no not-connected split.
"""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import openpyxl
import pandas as pd
from openpyxl.utils import get_column_letter

from app import config
from app.calendar.speech import to_date_near
from app.dispositions import NOT_ANSWERED, NOT_CALLED, label as _label, positive_codes
from app.ingest.exports import PROMISE_CODES, CallRecord
from app.ingest.outcomes import Outcome, best_code_across_days, day_outcomes
from app.reports import xlsx

LENDER = "Vastu Housing Finance"
_LINK = re.compile(r"https?://\S+|www\.\S+|\b[\w.\-]{2,}@(?:ok)?[a-z]{2,}\b", re.I)

# Upload header -> report field (same headers for every bot's cohort).
_UPLOAD_FIELDS = {"Loanappno": "loan_no", "Customer Name": "name", "State": "state", "LANGUAGE": "language",
                  "EMI amt": "emi", "Due_date": "due", "Customer contact no.": "phone",
                  "segment": "segment", "message_stage": "message_stage"}

# Not connected: the best result across the day's attempts, and its plain-words note.
NC_ORDER = ["busy", "no_answer", "failed"]
NC_LABEL = {"busy": "Busy", "no_answer": "No Answer", "failed": "Call Failed"}
NC_NOTE = {"busy": "Line was busy at least once - number is active.",
           "no_answer": "Phone rang but was not picked up.",
           "failed": "Call could not go through (switched off / not reachable / network)."}
NC_FOOTNOTE = ("Not Connected disposition = best result across all attempts: Busy (number active) > "
               "No Answer (rang, not picked) > Call Failed (switched off / not reachable).")
EMPTY_SUMMARY = "Customer disconnected early; no conversation recorded."

# Request sheets: (sheet name, request label, codes, flags)
REQUESTS = [
    ("Field Collection Requests", "Cash pickup", {"cash_collection"}, {"cash_collection"}),
    ("Cash Deposit Help", "Help with cash deposit", {"cash_deposit_help"}, {"cash_deposit_help"}),
    ("Callback Requests", "Call back", {"call_back", "human_callback"}, {"human_callback"}),
    ("Waiver Requests", "Waiver", {"waiver_requested"}, {"waiver_requested"}),
]
REQUEST_HEAD = ["Call Date", "Loan No.", "Customer Name", "Customer Contact No.", "State", "Language",
                "EMI Amount", "Due Date", "Request", "Preferred Date", "Summary"]


@dataclass
class ReportLoan:
    loan_no: str
    name: str = ""
    state: str = ""
    language: str = ""
    emi: Optional[float] = None
    due: str = ""
    phone: str = ""
    segment: str = ""
    message_stage: str = ""


@dataclass
class EodData:
    bot: str
    days: list[dt.date]                                  # newest first
    loans: dict[str, ReportLoan]                         # in call-list order
    outcomes: dict[str, dict[dt.date, Outcome]]          # loan -> day -> outcome
    uploaded: dict[dt.date, set[str]] = field(default_factory=dict)


@dataclass
class EodRow:
    loan: ReportLoan
    connected: bool
    best: str
    cells: list                                          # per day: label, summary, duration
    ptp_date: str = "-"
    nc_status: str = ""                                  # newest day's not-connected result
    payment_mode: str = "-"


# How the customer said they will pay (agent variable payment_mode). Digital first.
PAYMENT_MODES = {"app": "Vastu app", "vastu_app": "Vastu app", "upi": "UPI", "net_banking": "Net banking",
                 "netbanking": "Net banking", "digital": "Digital (mode not said)",
                 "cash": "Cash pickup", "cash_pickup": "Cash pickup", "field_cash": "Cash pickup",
                 "cash_deposit": "Cash deposit", "branch_cash": "Cash deposit", "branch": "Cash deposit"}


def payment_mode_label(raw) -> str:
    v = str(raw or "").strip()
    if not v or v.lower() in ("-", "na", "none", "null", "nan"):
        return "-"
    key = v.lower().replace(" ", "_").replace("-", "_")
    return PAYMENT_MODES.get(key, v.replace("_", " ").capitalize())


def payment_mode(per_day: dict) -> str:
    """Newest connected call that says how the customer will pay; a cash pickup request counts as cash."""
    for day in sorted(per_day, reverse=True):
        o = per_day[day]
        for a in reversed([a for a in (o.attempts or ([o.call] if o.call else [])) if a.connected]):
            m = payment_mode_label(a.agent_variables.get("payment_mode"))
            if m != "-":
                return m
            if a.disposition == "cash_collection" or (a.flags or {}).get("cash_collection"):
                return "Cash pickup"
    return "-"


def label(code: Optional[str], bot: Optional[str] = None) -> str:
    return _label(code, bot)


def legacy(bot: str) -> bool:
    return config.report_settings(bot).get("layout") == "legacy"


def _clean(text) -> str:
    if text is None or (isinstance(text, float) and pd.isna(text)) or str(text).strip() == "":
        return "-"
    return _LINK.sub("[removed]", str(text))


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _whole(v: float) -> int:
    return int(round(v))          # half to even, as in the sent reports (6.5 -> 6)


def due_iso(text: str, near: dt.date) -> str:
    """Upload due dates ("5th December", "13th December 2026", ISO, dd-mm-yyyy)
    -> "YYYY-MM-DD". A date without a year takes the year that puts it nearest
    to the call date. Unreadable text is returned unchanged."""
    if not text:
        return ""
    try:
        return to_date_near(text, near).isoformat()
    except ValueError:
        return text


def loans_from_uploads(uploads: dict[dt.date, pd.DataFrame]) -> tuple[dict[str, ReportLoan], dict[dt.date, set[str]]]:
    """Loan details from the upload rows; the newest day's row wins. Order: the
    newest call list first, then loans only in older lists."""
    loans, uploaded = {}, {}
    for day in sorted(uploads, reverse=True):
        df = uploads[day]
        uploaded[day] = set(df["Loanappno"].astype(str).str.strip())
        for r in df.to_dict("records"):
            f = {dst: ("" if r.get(src) is None else str(r.get(src)).strip())
                 for src, dst in _UPLOAD_FIELDS.items() if src in r}
            if f["loan_no"] not in loans:
                loans[f["loan_no"]] = ReportLoan(**{**f, "emi": _num(f.get("emi"))})
    return loans, uploaded


def assemble(bot: str, uploads: dict[dt.date, pd.DataFrame], calls: dict[dt.date, list[CallRecord]],
             overrides: Optional[dict[str, str]] = None) -> EodData:
    """In-memory path: uploads and parsed exports per call day -> EodData."""
    loans, uploaded = loans_from_uploads(uploads)
    days = sorted(set(uploads) | set(calls), reverse=True)
    outcomes: dict[str, dict[dt.date, Outcome]] = {}
    for day in days:
        for loan_no, o in day_outcomes(bot, day, calls.get(day, []), uploaded.get(day, set()), overrides).items():
            outcomes.setdefault(loan_no, {})[day] = o
            loans.setdefault(loan_no, ReportLoan(loan_no))
    return EodData(bot, days, loans, outcomes, uploaded)


def _not_connected(attempts: list[CallRecord]) -> list[CallRecord]:
    return [a for a in attempts if a.status in NC_LABEL]


def nc_status(attempts: list[CallRecord]) -> str:
    seen = {a.status for a in attempts}
    return next((s for s in NC_ORDER if s in seen), "")


def nc_summary(attempts: list[CallRecord]) -> str:
    n = Counter(a.status for a in attempts)
    parts = ", ".join(f"{n[s]} {s.replace('_', ' ')}" for s in ("no_answer", "busy", "failed") if n[s])
    return f"Called {len(attempts)} times ({parts}). {NC_NOTE[nc_status(attempts)]}"


def _day_cells(bot: str, o: Optional[Outcome], listed: bool, old: bool) -> list:
    if o is not None and o.connected:
        summ = _clean(o.call.summary)
        if old:
            return [label(o.code, bot), summ, round(o.call.duration, 2)]
        return [label(o.code, bot), EMPTY_SUMMARY if summ == "-" else summ, _whole(o.call.duration)]
    if o is not None and o.override_source:
        return [label(o.code, bot), "-", "-"]
    attempts = _not_connected(o.attempts) if o is not None else []
    if attempts and not old:
        return [NC_LABEL[nc_status(attempts)], nc_summary(attempts), "-"]
    if listed or o is not None:
        return [label(NOT_ANSWERED, bot), "-", "-"]
    return [label(NOT_CALLED, bot), "-", "-"]


def rows(data: EodData) -> list[EodRow]:
    bot, old = data.bot, legacy(data.bot)
    out = []
    for loan_no, loan in data.loans.items():
        per_day = data.outcomes.get(loan_no, {})
        cells = []
        for day in data.days:
            cells += _day_cells(bot, per_day.get(day), loan_no in data.uploaded.get(day, set()), old)
        connected = any(o.connected for o in per_day.values())
        best = best_code_across_days(bot, per_day)
        ptp = "-"
        if best in PROMISE_CODES:       # PTP Date is filled only when the Best Code is a promise
            for day in sorted(per_day, reverse=True):
                o = per_day[day]
                if o.code == best and o.call is not None and o.call.ptp_date:
                    ptp = o.call.ptp_date.strftime("%d-%m-%Y")
                    break
        newest = per_day.get(data.days[0]) if data.days else None
        nc = "" if connected or newest is None else nc_status(_not_connected(newest.attempts))
        out.append(EodRow(loan, connected, best, cells, ptp, nc, payment_mode(per_day)))
    if old:
        volume = Counter(label(r.best, bot) for r in out)
        na = label(NOT_ANSWERED, bot)
        order = {c: i for i, c in enumerate([na] + [c for c, _ in volume.most_common() if c != na])}
        out.sort(key=lambda r: (order[label(r.best, bot)], r.loan.name, r.loan.loan_no))
    return out


def request_sheets(bot: str) -> list[str]:
    """The request sheets a bot can fill: those whose codes or flags it knows."""
    if legacy(bot):
        return []
    d = config.dispositions(bot)
    known = {c for e in d["priority"] for c in (e if isinstance(e, list) else [e])} | set(d.get("flags") or [])
    return [name for name, _, codes, flags in REQUESTS if known & (codes | flags)]


def callback_when(av: dict) -> str:
    """The after-call callback_date (dd-mm-yyyy) and callback_time ("7:00 PM"), joined; "" when not set."""
    day = str(av.get("callback_date") or "").strip()
    if day in ("", "-"):
        return ""
    time = str(av.get("callback_time") or "").strip()
    return f"{day} {time}" if time not in ("", "-") else day


def requests(data: EodData) -> dict[str, list[list]]:
    """Sheet name -> rows. A request in ANY connected call of the day counts,
    not only the call that decided the Best Code."""
    sheets = {name: [] for name in request_sheets(data.bot)}
    wanted = [r for r in REQUESTS if r[0] in sheets]
    for loan_no, per_day in data.outcomes.items():
        L = data.loans[loan_no]
        for day in sorted(per_day, reverse=True):
            o = per_day[day]
            calls = [a for a in (o.attempts or ([o.call] if o.call else [])) if a.connected]
            for name, what, codes, flags in wanted:
                hit = next((a for a in calls if a.disposition in codes or flags & set(a.flags)), None)
                if hit is None:
                    continue
                av = hit.agent_variables
                when = callback_when(av) or av.get("call_back_date") or av.get("cash_collection_date") \
                    or av.get("preferred_date")
                if not when and hit.ptp_date:
                    when = hit.ptp_date.strftime("%d-%m-%Y")
                request = label(hit.disposition, data.bot) if hit.disposition in codes else what
                sheets[name].append([day.strftime("%d-%m-%Y"), L.loan_no, L.name, L.phone, L.state, L.language,
                                     L.emi, due_iso(L.due, day), request, when or "-", _clean(hit.summary)])
    return sheets


def summary(data: EodData) -> dict:
    """Numbers for the results card on the dashboard."""
    rs = rows(data)
    conn = [r for r in rs if r.connected]
    pos = positive_codes(data.bot)
    return {"loans": len(rs), "connected": len(conn), "not_connected": len(rs) - len(conn),
            "positive": sum(1 for r in conn if r.best in pos),
            "ptp": sum(1 for r in rs if r.ptp_date != "-"),
            "best_codes": dict(Counter(label(r.best, data.bot) for r in conn)),
            "requests": {k: len(v) for k, v in requests(data).items()},
            "payment_modes": dict(Counter(r.payment_mode for r in rs if r.payment_mode != "-"))
            if config.report_settings(data.bot).get("payment_mode") else {}}


def _header_line(data: EodData, rs: list[EodRow], s: dict) -> str:
    chrono = sorted(data.days)
    dates = ", ".join(d.strftime("%d-%m-%Y") for d in chrono)
    if legacy(data.bot):
        due = next((L.due for L in data.loans.values() if L.due), "")
        return f"Call Dates: {dates}   |   EMI Due Date: {due}   |   Lender: {LENDER}"
    near = chrono[-1] if chrono else dt.date.today()
    dues = sorted({due_iso(r.loan.due, near) for r in rs if r.loan.due})
    shown = " & ".join(dt.date.fromisoformat(d).strftime("%d-%m-%Y") if re.fullmatch(r"\d{4}-\d\d-\d\d", d)
                       else d for d in dues)
    name = s.get("list_name") or config.any_bot(data.bot).get("stage_label", "")
    return (f"Call Dates: {dates}   |   EMI Due Dates: {shown}   |   Lender: {LENDER}   |   "
            f"Allocation: {name} ({len(rs):,} loans)")


def write(data: EodData, path: Path, formulas: Optional[bool] = None) -> Path:
    """Write the workbook. formulas=None: use COUNTIFS formulas if LibreOffice is
    available to recalculate them, else plain values."""
    if formulas is None:
        formulas = xlsx.soffice() is not None
    bot, old = data.bot, legacy(data.bot)
    s = config.report_settings(bot)
    extra = list(s.get("extra_columns") or [])
    rs = rows(data)
    near = min(data.days) if data.days else dt.date.today()

    wb = openpyxl.Workbook()
    piv = wb.active
    piv.title = s["pivot_sheet"]
    ws = wb.create_sheet(s["final_sheet"])

    head = ["Loan No.", "Customer Name", "State", "Language", "EMI Amount", "Due Date", "Customer Contact No.",
            "Connect Status", "Best Code"] + [e.replace("_", " ").title() for e in extra]
    first_day_col = len(head) + 1
    for day in data.days:
        d = day.strftime("%d-%m-%Y")
        head += [f"Disposition ({d})", f"Summary ({d})", f"Duration (In Seconds) ({d})"]
    pay = not old and bool(s.get("payment_mode"))
    if not old:
        head.append("PTP Date")
    if pay:
        head.append("Payment Mode")
    ws.append(head)
    for c in ws[1]:
        c.fill, c.font, c.alignment = xlsx.HDR_FILL, xlsx.HDR_FONT, xlsx.CENTER_WRAP
    ws.row_dimensions[1].height = 30
    for r in rs:
        L = r.loan
        emi = L.emi
        if not old and emi is not None and float(emi).is_integer():
            emi = int(emi)
        ws.append([L.loan_no, L.name, L.state, L.language, emi, L.due if old else due_iso(L.due, near), L.phone,
                   "Connected" if r.connected else "Not Connected", label(r.best, bot)]
                  + [getattr(L, e, "") for e in extra] + r.cells + ([] if old else [r.ptp_date]) + ([r.payment_mode] if pay else []))
    for i in range(2, ws.max_row + 1):
        ws.cell(i, 5).number_format = "#,##0"
        if old:
            for b in range(len(data.days)):
                ws.cell(i, first_day_col + 2 + 3 * b).number_format = "0.00"
    widths = [18, 30, 15, 11, 12, 20 if old else 13, 18, 15, 26] + [16] * len(extra) \
        + [26 if old else 13, 62, 16] * len(data.days) + ([] if old else [13]) + ([16] if pay else [])
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(head))}{ws.max_row}"

    # ---- pivot
    piv["A1"] = s["title"]
    piv["A1"].font = xlsx.TITLE
    piv["A2"] = _header_line(data, rs, s)
    piv["A2"].font = xlsx.SUBTITLE
    sheet = f"'{s['final_sheet']}'"
    n = ws.max_row
    status_rng, best_rng = f"{sheet}!$H$2:$H${n}", f"{sheet}!$I$2:$I${n}"
    conn = [r for r in rs if r.connected]

    def block(start: int, title: str, pairs: list[tuple[str, int]], formula) -> int:
        piv.cell(start, 1, title).font = xlsx.BOLD
        piv.cell(start, 2, "Count of Loan No.").font = xlsx.BOLD
        row = start + 1
        for name, count in pairs:
            piv.cell(row, 1, name).font = xlsx.BODY
            piv.cell(row, 2, formula(row) if formulas else int(count)).font = xlsx.BODY
            row += 1
        piv.cell(row, 1, "Grand Total").font = xlsx.BOLD
        total = (f"=SUM(B{start + 1}:B{row - 1})" if row > start + 1 else 0) if formulas \
            else sum(c for _, c in pairs)
        piv.cell(row, 2, total).font = xlsx.BOLD
        return row

    best_counts = Counter(label(r.best, bot) for r in conn).most_common()
    connect = [("Connected", len(conn)), ("Not Connected", len(rs) - len(conn))]
    if old:
        end = block(4, "Row Labels", best_counts,
                    lambda row: f'=COUNTIFS({status_rng},"Connected",{best_rng},A{row})')
        block(end + 3, "Row Labels", connect, lambda row: f"=COUNTIF({status_rng},A{row})")
    else:
        end = block(4, "Row Labels", best_counts,
                    lambda row: f'=COUNTIFS({best_rng},A{row},{status_rng},"Connected")')
        end = block(end + 3, "Row Labels", connect, lambda row: f"=COUNTIFS({status_rng},A{row})")
        if data.days:
            col = get_column_letter(first_day_col)
            disp_rng = f"{sheet}!${col}$2:${col}${n}"
            nc = Counter(r.nc_status for r in rs if not r.connected)
            end = block(end + 3, "Not Connected - Disposition",
                        [(NC_LABEL[k], nc[k]) for k in ("no_answer", "busy", "failed")],
                        lambda row: f'=COUNTIFS({disp_rng},A{row},{status_rng},"Not Connected")')
            piv.cell(end + 2, 1, NC_FOOTNOTE).font = xlsx.SUBTITLE
    piv.column_dimensions["A"].width = 32
    piv.column_dimensions["B"].width = 18

    # ---- request sheets
    for name, items in requests(data).items():
        rq = wb.create_sheet(name)
        rq.append(REQUEST_HEAD)
        for c in rq[1]:
            c.fill, c.font, c.alignment = xlsx.HDR_FILL, xlsx.HDR_FONT, xlsx.CENTER_WRAP
        for item in items:
            rq.append(item)
        if not items:
            rq.append(["No requests on these days."])
        for i, w in enumerate([12, 18, 30, 18, 15, 11, 12, 13, 22, 16, 62], start=1):
            rq.column_dimensions[get_column_letter(i)].width = w
        rq.freeze_panes = "A2"
    wb.active = 0

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    if formulas:
        xlsx.recalculate(path)
    return path


def read_pivot(path: Path) -> dict:
    """Read the pivot blocks back (values, so a recalculated file or a
    plain-value file both work). Used by tests and the regressions."""
    return read_pivot_ws(openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0])


def read_pivot_ws(ws) -> dict:
    blocks, cur = [], None
    for r in ws.iter_rows(values_only=True):
        a, b = (list(r) + [None, None])[:2]
        if b == "Count of Loan No.":
            cur = {}
            blocks.append(cur)
        elif cur is not None and a == "Grand Total":
            cur["Grand Total"] = b
            cur = None
        elif cur is not None and a:
            cur[a] = b
    out = {"best_codes": blocks[0] if blocks else {}, "connect": blocks[1] if len(blocks) > 1 else {}}
    if len(blocks) > 2:
        out["not_connected"] = blocks[2]
    return out
