"""The ledger (app/ledger/store.py): what earlier calls leave behind, and who
drops out of the next list. Checks R4 and R5 of PHASE2_PLAN.md."""
import datetime as dt

import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.db import models as m
from app.db.session import make_engine
from app.ingest.exports import CallRecord
from app.ledger import store
from app.reports import eod
from app.validation.upload import validate_upload_frame

D1, D2 = dt.date(2026, 12, 12), dt.date(2026, 12, 13)


@pytest.fixture
def s():
    eng = make_engine("sqlite://")
    m.Base.metadata.create_all(eng)
    with Session(eng) as session:
        yield session


def call_list(bot, loans):
    vals = {"loan_no": None, "name": "Ravi Kumar", "phone": "9876543210", "emi_amount": "5000",
            "due_date": "5th December", "language": "Hindi", "state": "MP", "autopay": "ACH",
            "lender_name": "Vaastu Housing Finance", "loan_type": "Home Loan"}
    rows = []
    for i, no in enumerate(loans):
        r = {}
        for c in config.cohort(bot)["columns"]:
            v = vals.get(c["source"], c.get("default", "0"))
            r[c["header"]] = no if c["source"] == "loan_no" else (f"98765432{i:02d}" if c["source"] == "phone" else v)
        rows.append(r)
    return pd.DataFrame(rows)


def call(no, day, code, ptp=None, flags=None, connected=True):
    t = dt.datetime.combine(day, dt.time(11))
    return CallRecord(interaction_id=f"{no}-{day}-{code}", loan_no=no, phone="9876543210", app_id="x",
                      campaign_id="c", cohort_id="k", app_version="1", started_at=t, ended_at=t,
                      call_date=day, connected=connected, duration=60.0 if connected else 0.0,
                      disposition=code if connected else "na", summary="s", ptp_date=ptp,
                      flags=flags or {}, status="connected" if connected else "no_answer")


def build(s, bot, day, calls):
    loans = sorted({c.loan_no for c in calls})
    data = eod.assemble(bot, {day: call_list(bot, loans)}, {day: calls})
    return store.record(s, data)


def test_bucketx_next_list_follows_the_handover_rules(s):
    calls = [call("L1", D1, "ptp", ptp=D2 + dt.timedelta(days=3)),   # promise ahead -> left out
             call("L2", D1, "ptp", ptp=D1),                          # promise date came -> call again
             call("L3", D1, "death_case"),                           # never again, any bot
             call("L4", D1, "will_not_pay"),                         # final -> left out
             call("L5", D1, "call_back"),                            # keep set -> call again
             call("L6", D1, "na", connected=False)]                  # not answered -> call again
    counts = build(s, "legacy_bucketx", D1, calls)
    assert counts["promises"] == 2 and counts["dnc"] == 1 and counts["followups"] == 1   # the call back
    skip = store.skip_reasons(s, "legacy_bucketx", D2, ["L1", "L2", "L3", "L4", "L5", "L6", "L7"])
    assert set(skip) == {"L1", "L3", "L4"}
    assert skip["L1"].startswith("Promised to pay on 16 Dec")
    assert skip["L3"].startswith("Do not call: death case")
    assert skip["L4"] == "Already reached: Refused to Pay on 12 Dec"
    assert store.skip_reasons(s, "legacy_predue", D2, ["L3", "L4"]) == {"L3": skip["L3"]}   # death: every bot
    # Next month the month's outcomes no longer count; the death does.
    assert set(store.skip_reasons(s, "legacy_bucketx", dt.date(2027, 1, 2), ["L1", "L3", "L4"])) == {"L3"}


def test_record_is_safe_to_run_again(s):
    calls = [call("L1", D1, "ptp", ptp=D2), call("L2", D1, "death_case")]
    first = build(s, "legacy_bucketx", D1, calls)
    second = build(s, "legacy_bucketx", D1, calls)
    assert second == {**first, "dnc": 0}
    assert len(s.scalars(select(m.PtpLedger)).all()) == 1 and len(s.scalars(select(m.LoanOutcome)).all()) == 2
    assert len(s.scalars(select(m.DncEntry)).all()) == 1


def test_predue_drops_a_loan_once_it_has_a_final_answer(s):
    build(s, "legacy_predue", D1, [call("P1", D1, "will_maintain_balance"), call("P2", D1, "call_disconnected"),
                                   call("P3", D1, "human_callback")])
    assert set(store.skip_reasons(s, "legacy_predue", D2, ["P1", "P2", "P3"])) == {"P1"}


def test_r4_two_open_promises_from_any_bot_mean_no_new_promise(s):
    """R4: promises made to two different bots this month -> the next list says no new promise."""
    build(s, "legacy_bucketx", dt.date(2027, 1, 6), [call("L1", dt.date(2027, 1, 6), "ptp", ptp=dt.date(2027, 1, 8))])
    build(s, "legacy_predue", dt.date(2027, 1, 9), [call("L1", dt.date(2027, 1, 9), "future_ptp", ptp=dt.date(2027, 1, 12))])
    day = dt.date(2027, 1, 14)
    res = validate_upload_frame(call_list("dpd_overdue", ["L1", "L2"]).drop(
        columns=[c["header"] for c in config.cohort("dpd_overdue")["columns"]
                 if c["source"] in ("ptp_count_month", "last_ptp_dates", "ptp_allowed", "ptp_max_date")]),
        "dpd_overdue", call_date=day, ledger=store.ptp_entries(s))
    head = {c["source"]: c["header"] for c in config.cohort("dpd_overdue")["columns"]}
    r1, r2 = res.frame.iloc[0], res.frame.iloc[1]
    assert (r1[head["ptp_count_month"]], r1[head["ptp_allowed"]]) == ("2", "no")
    assert (r2[head["ptp_count_month"]], r2[head["ptp_allowed"]]) == ("0", "yes")


def test_r5_requests_and_death_land_in_the_right_place(s):
    """R5 on the new bots: cash pickup, waiver, callback and death -> the report's request
    sheets and the follow-up list; the death drops the loan from every later list."""
    day = dt.date(2027, 1, 20)
    od = [call("A1", day, "cash_collection", flags={"cash_collection": True}),
          call("A2", day, "human_callback"), call("A3", day, "death_case")]
    data = eod.assemble("dpd_overdue", {day: call_list("dpd_overdue", ["A1", "A2", "A3"])}, {day: od})
    sheets = eod.requests(data)
    assert [r[1] for r in sheets["Field Collection Requests"]] == ["A1"]
    assert [r[1] for r in sheets["Callback Requests"]] == ["A2"]
    store.record(s, data)
    ch = [call("C1", day, "waiver_requested")]
    data = eod.assemble("charges_1c", {day: call_list("charges_1c", ["C1"])}, {day: ch})
    assert [r[1] for r in eod.requests(data)["Waiver Requests"]] == ["C1"]
    store.record(s, data)
    kinds = sorted((f.loan_no, f.kind) for f in s.scalars(select(m.Followup)))
    assert kinds == [("A1", "field_pickup"), ("A2", "callback"), ("C1", "waiver_request")]
    for bot in ("predue", "dpd_overdue", "legacy_bucketx"):
        assert list(store.skip_reasons(s, bot, day + dt.timedelta(days=1), ["A3"])) == ["A3"]


def test_payment_mode_and_cash_deposit_help(s, tmp_path):
    """18 Dec 2026 feedback: the report says how each customer will pay, and cash-deposit
    help requests get their own sheet and a callback follow-up, on every new bot."""
    import dataclasses
    import openpyxl
    day = dt.date(2027, 1, 20)
    upi = dataclasses.replace(call("A1", day, "future_ptp", ptp=dt.date(2027, 1, 22)),
                              agent_variables={"payment_mode": "UPI"})
    dep = dataclasses.replace(call("A2", day, "future_ptp", ptp=dt.date(2027, 1, 23),
                                   flags={"cash_deposit_help": True}),
                              agent_variables={"payment_mode": "cash_deposit"})
    pick = call("A3", day, "cash_collection", flags={"cash_collection": True})
    data = eod.assemble("dpd_prebounce", {day: call_list("dpd_prebounce", ["A1", "A2", "A3", "A4"])},
                        {day: [upi, dep, pick]})
    assert {r.loan.loan_no: r.payment_mode for r in eod.rows(data)} == {
        "A1": "UPI", "A2": "Cash deposit", "A3": "Cash pickup", "A4": "-"}
    assert [r[1] for r in eod.requests(data)["Cash Deposit Help"]] == ["A2"]
    assert eod.summary(data)["payment_modes"] == {"UPI": 1, "Cash deposit": 1, "Cash pickup": 1}
    ws = openpyxl.load_workbook(eod.write(data, tmp_path / "r.xlsx", formulas=False))["Final Loan-wise Sheet"]
    head = [c.value for c in ws[1]]
    assert head[-2:] == ["PTP Date", "Payment Mode"]
    store.record(s, data)
    assert sorted((f.loan_no, f.kind) for f in s.scalars(select(m.Followup))) == [
        ("A2", "callback"), ("A3", "field_pickup")]
    for bot in ("predue", "prerep_1a", "postrep_1b", "charges_1c", "dpd_prebounce", "dpd_overdue", "ptp_followup"):
        assert "Cash Deposit Help" in eod.request_sheets(bot) and "Field Collection Requests" in eod.request_sheets(bot)
        assert config.report_settings(bot).get("payment_mode") is True
    # The Bucket X report layout sent to Vastu is unchanged.
    assert not config.report_settings("legacy_bucketx").get("payment_mode")
    assert "Cash Deposit Help" not in eod.request_sheets("legacy_bucketx")
