"""Make PII-scrubbed fixture copies of real files (PLAN.md 0.6).

Replaced with consistent fake values (the same input always gives the same
output, so joins between files still work):
  loan numbers  -> "LN" + 10 hex chars           (same mapping in every file)
  phones        -> 10 digits starting with 9
  names         -> "Customer <n>"
  summaries, transcripts, free-text reasons -> "Summary <hash>" (+ any dates named) / dropped
Kept: dates, amounts, dispositions, flags, durations, campaign and cohort ids,
language and state.

The real files are only read, never changed. Output is ASCII-safe CSV/xlsx.

    python scripts/scrub.py oct3 "D:\\WORK\\voice bot" tests\\fixtures\\legacy_oct
    python scripts/scrub.py dec12 <upload.csv> <unified_export.csv> <sent.xlsx> tests\\fixtures\\bucketx_dec12
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import sys
from pathlib import Path

import openpyxl
import pandas as pd

# A fixed key keeps the mapping stable between runs. It is not a secret: the
# point is that fixtures can't be joined back to real loans without the
# originals, which never leave D:\WORK.
_KEY = os.environ.get("SCRUB_KEY", "vastu-fixtures-v1").encode()


def _h(kind: str, value) -> str:
    return hmac.new(_KEY, f"{kind}:{str(value).strip()}".encode(), hashlib.sha256).hexdigest()


def loan(v) -> str:
    return "" if _blank(v) else "LN" + _h("loan", v)[:10].upper()


def phone(v) -> str:
    return "" if _blank(v) else "9" + str(int(_h("phone", str(v)[-10:]), 16))[:9]


def name(v) -> str:
    return "" if _blank(v) else f"Customer {int(_h('name', v), 16) % 100000:05d}"


_DATE_WORDS = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}(?:st|nd|rd|th)?\b", re.I)


def text(v) -> str:
    """Free text -> "Summary <hash>", keeping any dates it names (a date alone
    identifies no one, and the reports read promised dates from summaries)."""
    if _blank(v):
        return ""
    dates = _DATE_WORDS.findall(str(v))
    return f"Summary {_h('text', v)[:8]}" + (f" (dates: {'; '.join(dates)})" if dates else "")


def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() in ("", "nan")


def scrub_upload(src: Path, dst: Path) -> int:
    df = pd.read_csv(src, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    df["Loanappno"] = df["Loanappno"].map(loan)
    df["Customer Name"] = df["Customer Name"].map(name)
    df["Customer contact no."] = df["Customer contact no."].map(phone)
    df.to_csv(dst, index=False)
    return len(df)


EXPORT_KEEP = ["interaction_id", "app_id", "app_version", "campaign_id", "cohort_id", "start_datetime",
               "end_datetime", "attempted_at", "duration_in_seconds", "retry_attempt", "language_name",
               "end_reason", "failure_reason", "user_contact", "connectivity_status"]
AV_TEXT = {"agent_variables.summary", "agent_variables.dispute_reason", "agent_variables.refused_to_pay_reason"}
AV_DROP = {"agent_variables.user_updated_number"}


def scrub_export(src: Path, dst: Path) -> int:
    df = pd.read_csv(src, dtype=str, keep_default_na=False)
    av = [c for c in df.columns if c.startswith("agent_variables.") and c not in AV_DROP]
    out = df[[c for c in EXPORT_KEEP if c in df.columns] + av].copy()
    out["user_contact"] = out["user_contact"].map(phone)
    out["agent_variables.loan_account_number"] = out["agent_variables.loan_account_number"].map(loan)
    if "agent_variables.customer_name" in out:
        out["agent_variables.customer_name"] = out["agent_variables.customer_name"].map(name)
    for c in AV_TEXT & set(out.columns):
        out[c] = out[c].map(text)
    out.to_csv(dst, index=False)
    return len(out)


# Summary text the report writes itself (no customer data): kept as is.
_GENERATED = re.compile(r"^(Called \d+ times|Customer disconnected early)")


def scrub_eod(src: Path, dst: Path, sheet: str = "Final PDM Sheet") -> int:
    """Scrub the Final sheet of a sent EOD report; copy the pivot as is."""
    wb = openpyxl.load_workbook(src)
    ws = wb[sheet]
    head = [c.value for c in ws[1]]
    col = {h: i for i, h in enumerate(head)}
    for row in ws.iter_rows(min_row=2):
        row[col["Loan No."]].value = loan(row[col["Loan No."]].value)
        row[col["Customer Name"]].value = name(row[col["Customer Name"]].value)
        row[col["Customer Contact No."]].value = phone(row[col["Customer Contact No."]].value)
        for h, i in col.items():
            if h.startswith("Summary (") and row[i].value not in (None, "-") \
                    and not _GENERATED.match(str(row[i].value)):
                row[i].value = text(row[i].value)
    wb.save(dst)
    return ws.max_row - 1


def oct3(src_dir: Path, out_dir: Path) -> None:
    """Sources of the 3 Oct 2026 pre-due EOD report (5th cycle, calls on 2-3 Oct)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = [
        (scrub_upload, "Voicebot Upload File - 2nd Oct (5th Oct Due).csv", "upload_2026-10-02.csv"),
        (scrub_upload, "automation/outbox/20261003_due5thOctober2026.csv", "upload_2026-10-03.csv"),
        (scrub_export, "Updated Testing Pre-Due Voice-Bot-2026-10-02.csv", "export_2026-10-02.csv"),
        (scrub_export, "Updated Testing Pre-Due Voice-Bot-2026-10-03.csv", "export_2026-10-03.csv"),
        (scrub_eod, "03Oct26 PDM Calling EOD Report - 5th Due Date.xlsx", "sent_eod_2026-10-03.xlsx"),
    ]
    for fn, src, dst in jobs:
        n = fn(src_dir / src, out_dir / dst)
        print(f"{dst}: {n} rows")


# The unified export carries ~90 columns; the report needs these.
UNIFIED_KEEP_AV = ["agent_variables." + c for c in (
    "loan_account_number", "disposition", "summary", "ptp_date", "promised_to_pay_date", "call_back_date", "cash_collection",
    "human_callback", "death_case")]
UNIFIED_KEEP = ["interaction_id", "app_id", "campaign_id", "connectivity_status", "start_datetime", "end_datetime",
                "attempted_at", "duration_in_seconds", "user_contact"]


def scrub_unified(src: Path, dst: Path) -> int:
    df = pd.read_csv(src, dtype=str, keep_default_na=False, low_memory=False)
    keep = [c for c in UNIFIED_KEEP if c in df.columns]
    tmp = dst.with_suffix(".full.csv")
    df[keep + [c for c in UNIFIED_KEEP_AV if c in df.columns]].to_csv(tmp, index=False)
    try:
        return scrub_export(tmp, dst)
    finally:
        tmp.unlink()


def dec12(upload: Path, export: Path, sent: Path, out_dir: Path) -> None:
    """Sources of the 12 Dec 2026 Bucket X EOD report (Risk-X post bounce, one call day).
    upload: the full call list ("...12th Dec_1.csv"; the other 12 Dec file is an earlier, partial copy)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    print("upload_2026-12-12.csv:", scrub_upload(upload, out_dir / "upload_2026-12-12.csv"), "rows")
    print("export_2026-12-12.csv:", scrub_unified(export, out_dir / "export_2026-12-12.csv"), "rows")
    print("sent_eod_2026-12-12.xlsx:", scrub_eod(sent, out_dir / "sent_eod_2026-12-12.xlsx", "Final Bucket X Sheet"), "rows")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "oct3":
        oct3(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) == 6 and sys.argv[1] == "dec12":
        dec12(*(Path(a) for a in sys.argv[2:]))
    else:
        sys.exit(__doc__)
