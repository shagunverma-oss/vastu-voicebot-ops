"""Calendar engine against the DPD flow in PHASE2_PLAN.md section D (check R6).

The expected days below are typed in from that table, not read from
calendar.yaml, so a wrong edit to the yaml fails here:
  Pre-Due 4 days before the due date; overdue customers from the 1st until the
  presentation; then by DPD: A 1-4, C on 5 (one call), B 6-15, Section 25
  16-25, field visit 26-29, overdue reminder 30-44, SARFAESI 45-59, none 60+.
  Promise follow-up on the promised date and the day after wins any day.
"""
import datetime as dt

import pytest

from app.calendar.engine import stage_for
from app.domain import Loan, LoanMonthState, PtpEntry

D = dt.date


def loan(cycle):
    return Loan(loan_no="L", name="Test", phone="9876543210", cycle=cycle, emi_amount=5000)


def state(month, bucket, **kw):
    kw = {"total_charges": 590, "waiver_amount": 0, **kw}      # the charges file is in
    return LoanMonthState(loan_no="L", month=month, bucket=bucket, **kw)


def expected_from(ranges, last_day):
    """ranges: [(from, to, bot, message_stage)] -> {day: (bot, stage)}; other days -> (None, None)."""
    out = {day: (None, None) for day in range(1, last_day + 1)}
    for lo, hi, bot, ms in ranges:
        for day in range(lo, hi + 1):
            assert out[day] == (None, None), f"overlap in expected table on day {day}"
            out[day] = (bot, ms)
    return out


def run_month(cycle, st, year, month, last_day, promises=(), mark=True):
    """Day by day, recording the calls the way ingestion does (every call connects)."""
    got = {}
    for day in range(1, last_day + 1):
        d = D(year, month, day)
        r = stage_for(loan(cycle), st, d, promises=promises)
        got[day] = (r.bot, r.message_stage)
        if mark and r.thank_you and st.thanked_on is None:
            st.thanked_on = d
        if mark and r.bot == "charges_1c" and st.charges_called_on is None:
            st.charges_called_on = d
    return got


# --- January 2027: current list, bounced on the due date and on re-presentation

JAN_5 = [(1, 4, "predue", None), (6, 9, "prerep_1a", None), (10, 10, "charges_1c", None),
         (11, 20, "postrep_1b", None), (21, 30, "dpd_overdue", "legal_warning"),
         (31, 31, "dpd_overdue", "field_visit")]
JAN_10 = [(6, 9, "predue", None), (11, 14, "prerep_1a", None), (15, 15, "charges_1c", None),
          (16, 25, "postrep_1b", None), (26, 31, "dpd_overdue", "legal_warning")]


@pytest.mark.parametrize("cycle,table", [(5, JAN_5), (10, JAN_10)])
def test_january_unpaid_through_month(cycle, table):
    st = state("2027-01", "current", bounced_on_due=True, bounced_on_represent=True)
    assert run_month(cycle, st, 2027, 1, 31) == expected_from(table, 31)


def test_no_call_on_the_due_date():
    st = state("2027-01", "current", bounced_on_due=True)
    assert stage_for(loan(5), st, D(2027, 1, 5)).bot is None


def test_january_not_bounced_gets_only_predue():
    st = state("2027-01", "current", bounced_on_due=False)
    assert run_month(5, st, 2027, 1, 31) == expected_from([(1, 4, "predue", None)], 31)


def test_january_waits_for_bounce_file():
    r = stage_for(loan(5), state("2027-01", "current"), D(2027, 1, 6))
    assert r.bot is None and "bounce file" in r.reason


def test_b_waits_for_representation_result():
    st = state("2027-01", "current", bounced_on_due=True)
    r = stage_for(loan(5), st, D(2027, 1, 11))
    assert r.bot is None and "re-presentation result" in r.reason


def test_cleared_on_representation_gets_the_charges_call_once():
    st = state("2027-01", "current", bounced_on_due=True, bounced_on_represent=False, paid_on=D(2027, 1, 10))
    got = run_month(5, st, 2027, 1, 31)
    assert got == expected_from([(1, 4, "predue", None), (6, 9, "prerep_1a", None),
                                 (10, 10, "charges_1c", None)], 31)


def test_paid_during_a_gets_charges_the_next_day_then_stops():
    st = state("2027-01", "current", bounced_on_due=True, paid_on=D(2027, 1, 7))
    got = run_month(5, st, 2027, 1, 31)
    assert got == expected_from([(1, 4, "predue", None), (6, 7, "prerep_1a", None),
                                 (8, 8, "charges_1c", None)], 31)


def test_charges_call_waits_for_the_charges_file():
    st = state("2027-01", "current", bounced_on_due=True, bounced_on_represent=True, total_charges=None)
    r = stage_for(loan(5), st, D(2027, 1, 10))
    assert r.bot is None and r.reason == "waiting for charges file"


def test_charges_call_retried_for_3_days_after_a_late_payment():
    st = state("2027-01", "current", bounced_on_due=True, paid_on=D(2027, 1, 7))
    got = run_month(5, st, 2027, 1, 31, mark=False)          # the call never connects
    assert [d for d, (b, _) in got.items() if b == "charges_1c"] == [8, 9, 10]


# --- February 2027: overdue list 1-29 (oldest unpaid EMI: January) -----------

FEB_5 = [(1, 4, "dpd_prebounce", None), (5, 18, "postrep_1b", None), (19, 28, "dpd_overdue", "sarfaesi")]
FEB_10 = [(1, 9, "dpd_prebounce", None), (10, 23, "postrep_1b", None), (24, 28, "dpd_overdue", "sarfaesi")]


@pytest.mark.parametrize("cycle,table", [(5, FEB_5), (10, FEB_10)])
def test_february_bounced(cycle, table):
    st = state("2027-02", "1-29", cycle_status="bounced", cycle_status_known_on=D(2027, 2, cycle))
    assert run_month(cycle, st, 2027, 2, 28) == expected_from(table, 28)


def test_dpd_counts_from_the_client_oldest_due_date():
    # Oldest unpaid EMI 10 Jan for a 5th-cycle loan: Feb 5 is DPD 26 -> field visit.
    st = state("2027-02", "1-29", oldest_due=D(2027, 1, 10))
    r = stage_for(loan(5), st, D(2027, 2, 5))
    assert (r.bot, r.message_stage, r.dpd, r.oldest_due) == ("dpd_overdue", "field_visit", 26, D(2027, 1, 10))
    assert stage_for(loan(5), st, D(2027, 2, 8)).message_stage == "field_visit"        # DPD 29
    assert stage_for(loan(5), st, D(2027, 2, 9)).bot == "postrep_1b"                    # DPD 30: overdue reminder


def test_cleared_presentation_thank_you_then_regular_flow():
    st = state("2027-02", "1-29", cycle_status="cleared", cycle_status_known_on=D(2027, 2, 5))
    got = run_month(5, st, 2027, 2, 28)
    assert got[5] == ("postrep_1b", None)                    # result not known yet
    assert got[6] == ("dpd_overdue", "thank_you")
    assert got[7] == ("postrep_1b", None)                    # then the regular flow
    assert got[19] == ("dpd_overdue", "sarfaesi")


def test_thank_you_retried_up_to_3_days_until_it_connects():
    st = state("2027-02", "1-29", cycle_status="cleared", cycle_status_known_on=D(2027, 2, 5))
    got = run_month(5, st, 2027, 2, 28, mark=False)
    assert [d for d, v in got.items() if v == ("dpd_overdue", "thank_you")] == [6, 7, 8]
    assert got[9] == ("postrep_1b", None)


def test_cycle_status_pending_before_the_result():
    st = state("2027-02", "1-29", oldest_due=D(2027, 1, 20), cycle_status="bounced",
               cycle_status_known_on=D(2027, 2, 12))
    r = stage_for(loan(10), st, D(2027, 2, 10))              # DPD 21, result not in yet
    assert (r.bot, r.message_stage, r.cycle_status) == ("dpd_overdue", "legal_warning", "pending")
    assert stage_for(loan(10), st, D(2027, 2, 13)).cycle_status == "bounced"


# --- March 2027: overdue list 30-59 (oldest unpaid EMI: January) ------------

MAR_5 = [(1, 4, "dpd_prebounce", None), (5, 5, "dpd_overdue", "sarfaesi")]
MAR_10 = [(1, 9, "dpd_prebounce", None), (10, 10, "dpd_overdue", "sarfaesi")]


@pytest.mark.parametrize("cycle,table", [(5, MAR_5), (10, MAR_10)])
def test_march_bounced(cycle, table):
    st = state("2027-03", "30-59", cycle_status="bounced", cycle_status_known_on=D(2027, 3, cycle))
    assert run_month(cycle, st, 2027, 3, 31) == expected_from(table, 31)


def test_60_dpd_and_over_not_called():
    st = state("2027-03", "30-59", cycle_status="bounced", cycle_status_known_on=D(2027, 3, 5))
    r = stage_for(loan(5), st, D(2027, 3, 6))
    assert r.bot is None and r.dpd == 60 and "not called" in r.reason


# --- Promise follow-up -------------------------------------------------------

def test_promise_follow_up_on_the_date_and_the_day_after_wins():
    st = state("2027-01", "current", bounced_on_due=True, bounced_on_represent=True)
    promises = [PtpEntry("L", D(2027, 1, 18), D(2027, 1, 22), "postrep_1b")]
    got = run_month(5, st, 2027, 1, 31, promises=promises)
    assert got[21] == ("dpd_overdue", "legal_warning")
    assert got[22] == got[23] == ("ptp_followup", None)
    assert got[24] == ("dpd_overdue", "legal_warning")
    r = stage_for(loan(5), st, D(2027, 1, 22), promises=promises)
    assert r.promise == D(2027, 1, 22)


def test_kept_promise_or_paid_loan_gets_no_follow_up():
    st = state("2027-01", "current", bounced_on_due=True, bounced_on_represent=True)
    kept = [PtpEntry("L", D(2027, 1, 18), D(2027, 1, 22), "postrep_1b", kept=True)]
    assert stage_for(loan(5), st, D(2027, 1, 22), promises=kept).bot == "dpd_overdue"
    st.paid_on, st.charges_called_on = D(2027, 1, 20), D(2027, 1, 10)
    open_ = [PtpEntry("L", D(2027, 1, 18), D(2027, 1, 22), "postrep_1b")]
    assert stage_for(loan(5), st, D(2027, 1, 22), promises=open_).bot is None


# --- Exclusions --------------------------------------------------------------

def test_no_list_means_no_call():
    assert stage_for(loan(5), state("2027-02", None), D(2027, 2, 2)).bot is None
    assert stage_for(loan(5), None, D(2027, 2, 2)).bot is None


def test_paid_drops_out_from_next_day():
    st = state("2027-01", "current", bounced_on_due=True, bounced_on_represent=True, paid_on=D(2027, 1, 20),
               charges_called_on=D(2027, 1, 10))
    assert stage_for(loan(5), st, D(2027, 1, 20)).bot == "postrep_1b"   # list was built before the payment
    r = stage_for(loan(5), st, D(2027, 1, 21))
    assert r.bot is None and r.reason.startswith("paid")


def test_dnc_drops_out_from_next_day():
    st = state("2027-01", "current", bounced_on_due=True, bounced_on_represent=True, dnc_on=D(2027, 1, 13))
    assert stage_for(loan(5), st, D(2027, 1, 13)).bot == "postrep_1b"
    assert stage_for(loan(5), st, D(2027, 1, 14)).bot is None


def test_february_has_no_31st_and_cycle_dates_hold():
    st = state("2027-02", "1-29", cycle_status="bounced", cycle_status_known_on=D(2027, 2, 10))
    assert stage_for(loan(10), st, D(2027, 2, 28)).message_stage == "sarfaesi"


def test_wrong_month_state_rejected():
    with pytest.raises(ValueError):
        stage_for(loan(5), state("2027-01", "current"), D(2027, 2, 1))
