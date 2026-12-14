"""Regression R1b: rebuild the 12 Dec 2026 Bucket X EOD report (Risk-X post
bounce, one call day, the live Bucket X bot) from the call list and the Sarvam
unified export, and compare it with the report sent to Vastu: every cell of the
Final sheet, the row order, and every pivot number. Fixtures are PII-scrubbed
copies (scripts/scrub.py dec12).
"""
import datetime as dt
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from app.ingest.exports import parse_export
from app.reports import eod

DEC = Path(__file__).parent / "fixtures" / "bucketx_dec12"
DAY = dt.date(2026, 12, 12)
BOT = "legacy_bucketx"


@pytest.fixture(scope="module")
def data():
    upload = pd.read_csv(DEC / "upload_2026-12-12.csv", dtype=str, keep_default_na=False)
    export = parse_export(DEC / "export_2026-12-12.csv", call_date=DAY, bot=BOT)
    return eod.assemble(BOT, {DAY: upload}, {DAY: export.calls})


@pytest.fixture(scope="module")
def sent():
    wb = openpyxl.load_workbook(DEC / "sent_eod_2026-12-12.xlsx", read_only=True)
    it = wb["Final Bucket X Sheet"].iter_rows(values_only=True)
    head = list(next(it))
    return head, [list(r) for r in it]


@pytest.fixture(scope="module")
def built(data, tmp_path_factory):
    path = eod.write(data, tmp_path_factory.mktemp("dec") / "eod.xlsx", formulas=False)
    return openpyxl.load_workbook(path, read_only=True)


def test_headline_counts(data):
    s = eod.summary(data)
    assert (s["loans"], s["connected"], s["not_connected"], s["ptp"]) == (20965, 7578, 13387, 1639)


def test_every_cell_matches(built, sent):
    """Every cell of every loan matches, with two known gaps in the sent report:
    - 44 PTP dates: 42 were typed in by hand from the conversation ("Next
      month", "tomorrow or Friday") where neither the bot nor the summary gives
      a date, and 2 differ from the date the bot / summary gives.
    - 3 summaries in the sent report differ from Sarvam's text for that call.
    Row order: the sent report's order follows no rule we could find (not the
    call list, the export, or any column), so rows are matched by loan and the
    dashboard keeps call-list order."""
    head, want = sent
    it = built["Final Bucket X Sheet"].iter_rows(values_only=True)
    assert list(next(it)) == head
    got = {r[0]: list(r) for r in it}
    assert set(got) == {r[0] for r in want}
    ptp, summ = head.index("PTP Date"), head.index("Summary (12-12-2026)")
    other, ptp_diff, summ_diff = [], [], []
    for w in want:
        g = got[w[0]]
        for i, (a, b) in enumerate(zip(g, w)):
            if a == b:
                continue
            (ptp_diff if i == ptp else summ_diff if i == summ else other).append((w[0], head[i], a, b))
    assert not other, f"{len(other)} cells differ, e.g. {other[:3]}"
    assert len(ptp_diff) == 44 and len(summ_diff) == 3


def test_bot_saved_ptp_dates_all_match(data, sent):
    head, want = sent
    sent_ptp = {r[0]: r[head.index("PTP Date")] for r in want}
    checked, differ = 0, 0
    for r in eod.rows(data):
        o = data.outcomes[r.loan.loan_no][DAY]
        if r.ptp_date != "-" and o.call.ptp_source == "bot":
            checked += 1
            differ += r.ptp_date != sent_ptp[r.loan.loan_no]
    # one loan: the bot saved 15 Dec, the sent report says 20 Dec
    assert (checked, differ) == (1625, 1)


def test_pivot_matches(built, sent):
    mine = eod.read_pivot_ws(built.worksheets[0])
    # The sent pivot is formulas only: count the sent Final sheet the same way.
    head, want = sent
    status, best, disp = head.index("Connect Status"), head.index("Best Code"), head.index("Disposition (12-12-2026)")
    conn = [r for r in want if r[status] == "Connected"]
    from collections import Counter
    assert mine["best_codes"] == {**Counter(r[best] for r in conn), "Grand Total": len(conn)}
    assert mine["connect"] == {"Connected": len(conn), "Not Connected": len(want) - len(conn),
                               "Grand Total": len(want)}
    nc = Counter(r[disp] for r in want if r[status] == "Not Connected")
    assert mine["not_connected"] == {"No Answer": nc["No Answer"], "Busy": nc["Busy"],
                                     "Call Failed": nc["Call Failed"], "Grand Total": len(want) - len(conn)}


def test_pivot_layout_matches_sent(built):
    sent_piv = openpyxl.load_workbook(DEC / "sent_eod_2026-12-12.xlsx", read_only=True).worksheets[0]
    want = [[c for c in r[:1]] for r in sent_piv.iter_rows(values_only=True)]
    got = [[c for c in r[:1]] for r in built.worksheets[0].iter_rows(values_only=True)]
    assert got == want            # titles, header line, row labels, order, footnote
    assert built.sheetnames[:2] == ["Bucket X Sheet Pivot", "Final Bucket X Sheet"]


def test_callback_requests_sheet(built, sent):
    head, want = sent
    best = head.index("Best Code")
    ws = built["Callback Requests"]
    rows = list(ws.iter_rows(min_row=2, values_only=True))
    # every loan whose best result was a callback is listed (other calls that day may add more)
    listed = {r[1] for r in rows}
    assert {r[0] for r in want if r[best] in ("Call Back Requested", "Human Callback Requested")} <= listed


def test_formulas_match_sent_pattern(data, tmp_path):
    """With formulas on (LibreOffice present), the pivot carries the same COUNTIFS
    formulas as the sent report. Only the formula text is checked here."""
    from unittest import mock
    with mock.patch("app.reports.xlsx.recalculate"):
        path = eod.write(data, tmp_path / "f.xlsx", formulas=True)
    mine = openpyxl.load_workbook(path).worksheets[0]
    sent_piv = openpyxl.load_workbook(DEC / "sent_eod_2026-12-12.xlsx").worksheets[0]
    got = [(c.coordinate, c.value) for r in mine.iter_rows() for c in r if str(c.value).startswith("=")]
    want = [(c.coordinate, c.value) for r in sent_piv.iter_rows() for c in r if str(c.value).startswith("=")]
    assert got == want
