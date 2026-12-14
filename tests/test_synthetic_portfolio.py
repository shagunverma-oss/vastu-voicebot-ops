"""Acceptance A3 / check R6: synthetic Jan-Mar 2027 portfolio. The stage per loan
per day must match the DPD flow in PHASE2_PLAN.md section D.

Runs the full intake path: client-file CSVs (client header spellings) ->
validators -> load_portfolio -> engine, every day 1 Jan to 31 Mar 2027.
Expected timelines are typed in by hand, per scenario and cycle.
"""
import datetime as dt
from pathlib import Path

import pytest

from app import synthetic
from app.portfolio import compress, simulate

D = dt.date
FIX = Path(__file__).parent / "fixtures" / "synthetic"

PD, A, B, C = "predue", "prerep_1a", "postrep_1b", "charges_1c"
PB, PTP = "dpd_prebounce", "ptp_followup"
LEG, FV, SAR = "dpd_overdue/legal_warning", "dpd_overdue/field_visit", "dpd_overdue/sarfaesi"
THANKS = "dpd_overdue/thank_you/thank_you"


def j(a, b, lab):
    return (D(2027, 1, a), D(2027, 1, b), lab)


def f(a, b, lab):
    return (D(2027, 2, a), D(2027, 2, b), lab)


def m(a, b, lab):
    return (D(2027, 3, a), D(2027, 3, b), lab)


# Typed in from PHASE2_PLAN.md section D. DPD counts from the January EMI.
# January, bounced twice and unpaid: Pre-Due 4 days before the due date, A on
# DPD 1-4, C (one call) on DPD 5, B on DPD 6-15, Section 25 on 16-25, field visit 26-29.
JAN = {5: [j(1, 4, PD), j(6, 9, A), j(10, 10, C), j(11, 20, B), j(21, 30, LEG), j(31, 31, FV)],
       10: [j(6, 9, PD), j(11, 14, A), j(15, 15, C), j(16, 25, B), j(26, 31, LEG)]}
# February (1-29): overdue pre-due until the presentation, then B as the overdue
# reminder (DPD 30-44), SARFAESI from DPD 45. March (30-59): DPD 59 is the last call.
FEB = {5: [f(1, 4, PB), f(5, 18, B), f(19, 28, SAR)],
       10: [f(1, 9, PB), f(10, 23, B), f(24, 28, SAR)]}
MAR = {5: [m(1, 4, PB), m(5, 5, SAR)],
       10: [m(1, 9, PB), m(10, 10, SAR)]}

EXPECTED = {
    ("paid_on_due", 5): [j(1, 4, PD)],
    ("paid_on_due", 10): [j(6, 9, PD)],
    # Paid late: the charges call waits for the charges file, which has no row for them.
    ("paid_in_1a", 5): [j(1, 4, PD), j(6, 7, A)],
    ("paid_in_1a", 10): [j(6, 9, PD), j(11, 12, A)],
    ("paid_in_1b", 5): [j(1, 4, PD), j(6, 9, A)],
    ("paid_in_1b", 10): [j(6, 9, PD), j(11, 14, A)],
    ("represent_cleared", 5): [j(1, 4, PD), j(6, 9, A)],
    ("represent_cleared", 10): [j(6, 9, PD), j(11, 14, A)],
    # The presentation result arrives on the cycle day; the thank-you call is the
    # next day, then the regular flow (the January EMI is still owed).
    ("cleared_feb", 5): JAN[5] + [f(1, 4, PB), f(5, 5, B), f(6, 6, THANKS), f(7, 18, B), f(19, 28, SAR)],
    ("cleared_feb", 10): JAN[10] + [f(1, 9, PB), f(10, 10, B), f(11, 11, THANKS), f(12, 23, B), f(24, 28, SAR)],
    ("unpaid_to_mar", 5): JAN[5] + FEB[5] + MAR[5],
    ("unpaid_to_mar", 10): JAN[10] + FEB[10] + MAR[10],
    # Promises for due+3 and representation+1: follow-up on the date and the day after.
    ("two_broken_ptps", 5): [j(1, 4, PD), j(6, 7, A), j(8, 9, PTP), j(10, 10, C), j(11, 12, PTP),
                             j(13, 20, B), j(21, 30, LEG), j(31, 31, FV)] + FEB[5] + MAR[5],
    ("two_broken_ptps", 10): [j(6, 9, PD), j(11, 12, A), j(13, 14, PTP), j(15, 15, C), j(16, 17, PTP),
                              j(18, 25, B), j(26, 31, LEG)] + FEB[10] + MAR[10],
    ("cleared_mar", 5): JAN[5] + FEB[5] + [m(1, 4, PB), m(5, 5, SAR), m(6, 6, THANKS)],
    ("cleared_mar", 10): JAN[10] + FEB[10] + [m(1, 9, PB), m(10, 10, SAR), m(11, 11, THANKS)],
    ("death_mid_jan", 5): [j(1, 4, PD), j(6, 9, A), j(10, 10, C), j(11, 13, B)],
    ("death_mid_jan", 10): [j(6, 9, PD), j(11, 14, A), j(15, 15, C), j(16, 18, B)],
}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    out = tmp_path_factory.mktemp("synthetic")
    synthetic.write(out)
    portfolio, index, issues = synthetic.load(out)
    return portfolio, index, issues, simulate(portfolio, D(2027, 1, 1), D(2027, 3, 31))


def test_every_scenario_has_an_expectation():
    assert {(s, c) for s in synthetic.SCENARIOS for c in (5, 10)} == set(EXPECTED)


def test_synthetic_files_pass_validation(run):
    _, index, issues, _ = run
    assert issues == []
    assert len(index) == 54


def test_stage_per_loan_per_day_matches_calendar(run):
    _, index, _, sim = run
    mismatches = []
    for meta in index:
        got = compress(sim[meta["loan_no"]])
        want = EXPECTED[(meta["scenario"], meta["cycle"])]
        if got != want:
            mismatches.append((meta["loan_no"], meta["scenario"], meta["cycle"], got))
    assert not mismatches, mismatches[:3]


def test_tenth_cycle_february_pending_then_known(run):
    portfolio, _, _, sim = run
    ln = synthetic.loan_no("unpaid_to_mar", 10, 0)
    assert sim[ln][D(2027, 2, 24)].cycle_status == "bounced"     # Feb result known on the 10th
    assert sim[ln][D(2027, 3, 10)].cycle_status == "pending"     # Mar result not in yet


def test_committed_fixtures_are_current():
    """tests/fixtures/synthetic is what the generator writes (regenerate with
    `python -m app.synthetic`)."""
    built = synthetic.build()
    for (ftype, month), rows in built["files"].items():
        path = FIX / f"{month}_{ftype}.csv"
        assert path.exists(), path
        assert sum(1 for _ in open(path, encoding="utf-8")) - 1 == len(rows)
