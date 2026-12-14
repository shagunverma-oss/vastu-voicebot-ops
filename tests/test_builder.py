import datetime as dt
import json
from pathlib import Path

import pytest

from app import config, synthetic
from app.domain import Loan, LoanMonthState
from app.portfolio import Portfolio, simulate
from app.uploads.builder import build_uploads, write_uploads
from app.validation.upload import validate_upload_frame

D = dt.date
FIX = Path(__file__).parent / "fixtures" / "synthetic"


@pytest.fixture(scope="module")
def portfolio():
    p, _, issues = synthetic.load(FIX)
    assert not issues
    return p


@pytest.mark.parametrize("day", [D(2027, 1, 3), D(2027, 1, 7), D(2027, 1, 12), D(2027, 1, 15),
                                 D(2027, 2, 2), D(2027, 2, 6), D(2027, 2, 20), D(2027, 2, 27),
                                 D(2027, 3, 3), D(2027, 3, 10), D(2027, 1, 10)])
def test_built_uploads_pass_validation(portfolio, day):
    res = build_uploads(portfolio, day)
    assert res.uploads, "expected at least one bot on this day"
    for bot, up in res.uploads.items():
        assert list(up.frame.columns) == [c["header"] for c in config.cohort(bot)["columns"]]
        assert not up.blocked
        v = validate_upload_frame(up.frame, bot)
        assert v.error_count == 0, (bot, [i for i in v.issues if i.severity == "error"][:3])
        assert v.fixed_count == 0, (bot, v.issues[:3])   # builder output needs no fixes


def test_row_counts_match_engine(portfolio):
    day = D(2027, 1, 12)
    res = build_uploads(portfolio, day)
    called = sum(len(u.frame) for u in res.uploads.values())
    assert called + len(res.not_called) == len(portfolio.loans)
    # 5th cycle (DPD 7) in Risk-X B: the 4 twice-bounced unpaid scenarios x 3 copies;
    # 10th cycle (DPD 2) in Risk-X A: 8 bounced scenarios x 3; one promise due yesterday
    assert {b: len(u.frame) for b, u in res.uploads.items()} == {"postrep_1b": 12, "prerep_1a": 24, "ptp_followup": 3}


def test_charges_call_on_dpd_5_waits_for_the_charges_file(portfolio):
    res = build_uploads(portfolio, D(2027, 1, 10))
    assert set(res.uploads) == {"charges_1c"} and len(res.uploads["charges_1c"].frame) == 15
    reasons = dict(res.not_called)
    assert reasons[synthetic.loan_no("represent_cleared", 5, 0)] == "waiting for charges file"


def test_promise_follow_up_list(portfolio):
    ln = synthetic.loan_no("two_broken_ptps", 5, 0)
    f = build_uploads(portfolio, D(2027, 1, 11)).uploads["ptp_followup"].frame
    row = f[f["Loanappno"] == ln].iloc[0]
    assert (row["existing_ptp_date"], row["ptp_type"], row["push_ask"]) == ("11th January", "today", "today itself")
    f = build_uploads(portfolio, D(2027, 1, 12)).uploads["ptp_followup"].frame
    assert f[f["Loanappno"] == ln].iloc[0]["ptp_type"] == "within_3_days"


def replayed_to(day):
    """Fresh portfolio with every day before `day` already run, so the
    cycle-cleared thank-you calls are recorded (Phase 2 ingestion does this live)."""
    p, _, _ = synthetic.load(FIX)
    simulate(p, D(2027, 1, 1), day - dt.timedelta(days=1))
    return p


def test_dnc_paid_and_thanked_excluded():
    res = build_uploads(replayed_to(D(2027, 2, 7)), D(2027, 2, 7))
    reasons = dict(res.not_called)
    assert reasons[synthetic.loan_no("death_mid_jan", 5, 0)].startswith("DNC")
    called = {r["Loanappno"]: b for b, u in res.uploads.items() for r in u.frame.to_dict("records")}
    assert called[synthetic.loan_no("cleared_feb", 5, 0)] == "postrep_1b"   # thanked on the 6th, then the flow
    assert reasons[synthetic.loan_no("paid_on_due", 5, 0)] == "not in any list this month"


def test_oriya_becomes_odia_and_no_blank_ptp_text(portfolio):
    res = build_uploads(portfolio, D(2027, 1, 7))
    for up in res.uploads.values():
        assert "Oriya" not in set(up.frame["LANGUAGE"])
        assert (up.frame["last_ptp_dates"] != "").all()


def test_two_broken_ptps_reach_the_upload(portfolio):
    ln = synthetic.loan_no("two_broken_ptps", 5, 0)
    up = build_uploads(portfolio, D(2027, 1, 13)).uploads["postrep_1b"].frame
    row = up[up["Loanappno"] == ln].iloc[0]
    assert row["ptp_count_month"] == "2"
    assert row["ptp_allowed"] == "no"
    assert row["last_ptp_dates"] == "8th January and 11th January"
    # Next month the count starts again
    up = build_uploads(portfolio, D(2027, 2, 2)).uploads["dpd_prebounce"].frame
    row = up[up["Loanappno"] == ln].iloc[0]
    assert (row["ptp_count_month"], row["ptp_allowed"], row["last_ptp_dates"]) == ("0", "yes", "-")


def test_waiver_zero_is_written_as_zero(portfolio):
    up = build_uploads(portfolio, D(2027, 1, 10)).uploads["charges_1c"].frame
    assert (up["waiver_amount"] != "").all()
    assert "0" in set(up["waiver_amount"])


def test_thank_you_call_is_made_once():
    p = replayed_to(D(2027, 2, 6))
    ln = synthetic.loan_no("cleared_feb", 5, 0)
    f = build_uploads(p, D(2027, 2, 6)).uploads["dpd_overdue"].frame
    row = f[f["Loanappno"] == ln].iloc[0]
    assert (row["cycle_status"], row["message_stage"]) == ("cleared", "thank_you")


def test_dpd_overdue_columns():
    up = build_uploads(replayed_to(D(2027, 2, 20)), D(2027, 2, 20)).uploads["dpd_overdue"]
    f = up.frame
    assert set(f["segment"]) == {"1-29"}
    assert set(f["message_stage"]) == {"sarfaesi"}             # 5th cycle, DPD 46
    assert set(f["cycle_status"]) == {"bounced", "cleared"}
    assert set(f["Due_date"]) == {"5th January 2027"}          # the overdue EMI DPD counts from


def test_blank_money_blocks_the_row():
    p = Portfolio()
    p.loans["X1"] = Loan("X1", "Test", "9876543210", 5, 5000)
    p.states[("X1", "2027-02")] = LoanMonthState("X1", "2027-02", "1-29", overdue_emis=1, total_overdue=None,
                                                 total_charges=590, cycle_status="bounced",
                                                 cycle_status_known_on=D(2027, 2, 5))
    up = build_uploads(p, D(2027, 2, 20)).uploads["dpd_overdue"]
    assert len(up.frame) == 0
    assert up.blocked == [("X1", "total_overdue is blank")]


def test_payment_detail_blocks_the_row():
    p = Portfolio()
    p.loans["X1"] = Loan("X1", "pay at abc@okhdfc", "9876543210", 5, 5000)
    p.states[("X1", "2027-01")] = LoanMonthState("X1", "2027-01", "current")
    up = build_uploads(p, D(2027, 1, 2)).uploads["predue"]
    assert len(up.frame) == 0 and "UPI" in up.blocked[0][1]


def test_write_uploads_and_manifest(portfolio, tmp_path):
    paths = write_uploads(build_uploads(portfolio, D(2027, 1, 3)), tmp_path)
    names = sorted(p.name for p in paths)
    assert names == ["20270103_manifest.json", "20270103_predue.csv"]
    m = json.loads((tmp_path / "20270103_manifest.json").read_text())
    assert m["bots"]["predue"]["retries"] == 0
    assert m["bots"]["predue"]["committed_version"] is None
    assert m["bots"]["predue"]["rows"] == 27   # all 5th-cycle loans before the due date
