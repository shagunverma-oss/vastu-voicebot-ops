"""Regression R1: rebuild the 3 Oct 2026 pre-due EOD report (5th cycle, calls on
2 and 3 Oct) from the uploads and exports actually used, and compare it with
the report that was sent. Fixtures are PII-scrubbed copies (scripts/scrub.py).

The 9 Oct report named in PHASE2_PLAN.md can't be rebuilt: the 5 Oct export for
the 10th cycle was overwritten on disk. 3 Oct has every source file.
"""
import datetime as dt
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from app.ingest.exports import parse_export
from app.reports import eod

D = dt.date
OCT = Path(__file__).parent / "fixtures" / "legacy_oct"
DAYS = [D(2026, 10, 2), D(2026, 10, 3)]


@pytest.fixture(scope="module")
def data():
    uploads = {d: pd.read_csv(OCT / f"upload_{d}.csv", dtype=str, keep_default_na=False) for d in DAYS}
    calls = {d: parse_export(OCT / f"export_{d}.csv", call_date=d, bot="legacy_predue").calls for d in DAYS}
    return eod.assemble("legacy_predue", uploads, calls)


@pytest.fixture(scope="module")
def sent():
    wb = openpyxl.load_workbook(OCT / "sent_eod_2026-10-03.xlsx", read_only=True)
    it = wb["Final PDM Sheet"].iter_rows(values_only=True)
    head = list(next(it))
    return {r[0]: dict(zip(head, r)) for r in it}


def test_headline_counts(data):
    s = eod.summary(data)
    assert (s["loans"], s["connected"], s["not_connected"]) == (2607, 1602, 1005)


def test_every_loan_matches_sent_report(data, sent):
    mine = {r.loan.loan_no: r for r in eod.rows(data)}
    assert set(mine) == set(sent)
    diffs = []
    for loan_no, r in mine.items():
        s = sent[loan_no]
        got = ["Connected" if r.connected else "Not Connected", eod.label(r.best)] + r.cells
        want = [s["Connect Status"], s["Best Code"]]
        for d in sorted(DAYS, reverse=True):
            k = d.strftime("%d-%m-%Y")
            dur = s[f"Duration (In Seconds) ({k})"]
            want += [s[f"Disposition ({k})"], "-" if s[f"Summary ({k})"] in (None, "-") else s[f"Summary ({k})"],
                     dur if dur == "-" else round(float(dur), 2)]
        if got != want:
            diffs.append((loan_no, got, want))
    assert not diffs, f"{len(diffs)} loans differ, e.g. {diffs[:2]}"


def test_pivot_matches_sent_report(data, tmp_path):
    path = eod.write(data, tmp_path / "eod.xlsx", formulas=False)
    mine = eod.read_pivot(path)
    theirs = eod.read_pivot(OCT / "sent_eod_2026-10-03.xlsx")
    assert mine == theirs
    assert theirs["connect"] == {"Connected": 1602, "Not Connected": 1005, "Grand Total": 2607}


def test_sheet_layout(data, tmp_path):
    path = eod.write(data, tmp_path / "eod.xlsx", formulas=False)
    wb = openpyxl.load_workbook(path, read_only=True)
    assert wb.sheetnames == ["PDM Sheet Pivot", "Final PDM Sheet"]
    head = next(wb["Final PDM Sheet"].iter_rows(values_only=True))
    sent_head = next(openpyxl.load_workbook(OCT / "sent_eod_2026-10-03.xlsx", read_only=True)
                     ["Final PDM Sheet"].iter_rows(values_only=True))
    assert list(head) == list(sent_head)
