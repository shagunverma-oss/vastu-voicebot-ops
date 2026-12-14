import datetime as dt

import pytest

from app.calendar.engine import stage_for
from app.domain import Loan, LoanMonthState, PtpEntry
from app.ledger.columns import call_row, ptp_columns

D = dt.date


def p(call, ptp, bot="prerep_1a", kept=False, loan="L1"):
    return PtpEntry(loan_no=loan, call_date=call, ptp_date=ptp, bot=bot, kept=kept)


def test_no_promises():
    c = ptp_columns([], "L1", D(2026, 12, 10))
    assert c == {"ptp_count_month": 0, "last_ptp_dates": "-", "ptp_allowed": "yes",
                 "ptp_max_date": "13th December 2026"}


def test_plan_example_two_promises():
    led = [p(D(2026, 12, 6), D(2026, 12, 8)), p(D(2026, 12, 9), D(2026, 12, 11), bot="postrep_1b")]
    c = ptp_columns(led, "L1", D(2026, 12, 12))
    assert c["ptp_count_month"] == 2
    assert c["last_ptp_dates"] == "8th December and 11th December"
    assert c["ptp_allowed"] == "no"


def test_ledger_check_two_open_promises_blocks_every_bot():
    """PLAN.md Phase 2 acceptance 2, run early: 2 open promises -> ptp_allowed = no
    in the next upload, whichever bot calls."""
    led = [p(D(2027, 1, 7), D(2027, 1, 9), bot="prerep_1a"),
           p(D(2027, 1, 10), D(2027, 1, 12), bot="postrep_1b")]
    ln = Loan("L1", "Test", "9876543210", 5, 5000)
    st = LoanMonthState("L1", "2027-01", "current", bounced_on_due=True, bounced_on_represent=True,
                        total_charges=590, waiver_amount=0)
    d = D(2027, 1, 13)
    stage = stage_for(ln, st, d)
    assert stage.bot == "postrep_1b"            # DPD 8: Risk-X B
    assert call_row(ln, st, stage, d, led)["ptp_allowed"] == "no"
    for other_day in (D(2027, 1, 20), D(2027, 1, 31)):
        assert ptp_columns(led, "L1", other_day)["ptp_allowed"] == "no"


def test_one_promise_still_allowed():
    c = ptp_columns([p(D(2027, 1, 7), D(2027, 1, 9))], "L1", D(2027, 1, 8))
    assert (c["ptp_count_month"], c["ptp_allowed"], c["last_ptp_dates"]) == (1, "yes", "9th January")


def test_kept_promises_do_not_count():
    led = [p(D(2027, 1, 7), D(2027, 1, 9), kept=True), p(D(2027, 1, 10), D(2027, 1, 12))]
    assert ptp_columns(led, "L1", D(2027, 1, 13))["ptp_count_month"] == 1


def test_previous_month_promises_do_not_count():
    led = [p(D(2027, 1, 30), D(2027, 2, 2)), p(D(2027, 1, 31), D(2027, 2, 3))]
    c = ptp_columns(led, "L1", D(2027, 2, 2))
    assert c["ptp_count_month"] == 0 and c["ptp_allowed"] == "yes"


def test_other_loans_and_same_day_calls_do_not_count():
    led = [p(D(2027, 1, 7), D(2027, 1, 9), loan="L2"), p(D(2027, 1, 8), D(2027, 1, 9))]
    assert ptp_columns(led, "L1", D(2027, 1, 8))["ptp_count_month"] == 0


def test_count_capped_at_two_shows_latest():
    led = [p(D(2027, 1, 2), D(2027, 1, 3)), p(D(2027, 1, 4), D(2027, 1, 5)), p(D(2027, 1, 6), D(2027, 1, 8))]
    c = ptp_columns(led, "L1", D(2027, 1, 9))
    assert c["ptp_count_month"] == 2
    assert c["last_ptp_dates"] == "5th January and 8th January"


@pytest.mark.parametrize("day,allowed", [(27, "yes"), (28, "no"), (31, "no")])
def test_no_new_promise_after_27th(day, allowed):
    assert ptp_columns([], "L1", D(2027, 1, day))["ptp_allowed"] == allowed


def test_max_date_crosses_month_and_year():
    assert ptp_columns([], "L1", D(2026, 12, 30))["ptp_max_date"] == "2nd January 2027"
    assert ptp_columns([], "L1", D(2027, 2, 27))["ptp_max_date"] == "2nd March 2027"


def test_broken_mode_counts_only_past_dates():
    led = [p(D(2027, 1, 7), D(2027, 1, 9)), p(D(2027, 1, 10), D(2027, 1, 14))]
    assert ptp_columns(led, "L1", D(2027, 1, 12), mode="open")["ptp_count_month"] == 2
    assert ptp_columns(led, "L1", D(2027, 1, 12), mode="broken")["ptp_count_month"] == 1


def test_call_row_dates_are_speech_text():
    ln = Loan("L1", "Test", "9876543210", 10, 4321)
    st = LoanMonthState("L1", "2027-01", "current", bounced_on_due=True)
    d = D(2027, 1, 12)
    row = call_row(ln, st, stage_for(ln, st, d), d, [])
    assert row["due_date"] == "10th January 2027"
    assert row["representation_date"] == "15th January 2027"
    assert row["ptp_max_date"] == "15th January 2027"


def test_dpd_due_date_is_presentation_date():
    ln = Loan("L1", "Test", "9876543210", 10, 4321)
    st = LoanMonthState("L1", "2027-02", "1-29", overdue_emis=1, total_overdue=4321)
    d = D(2027, 2, 2)
    row = call_row(ln, st, stage_for(ln, st, d), d, [])
    assert row["due_date"] == "10th February 2027"
    assert row["segment"] == "1-29"
