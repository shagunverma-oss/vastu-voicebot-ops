import datetime as dt
import json
from pathlib import Path

import pandas as pd
import pytest

from app.ingest.exports import CallRecord, parse_export, parse_frame, parse_time
from app.ingest.outcomes import best_call, best_code_across_days, day_outcomes, load_overrides

D = dt.date
OCT = Path(__file__).parent / "fixtures" / "legacy_oct"


def call(loan="L1", code="na", start="2027-01-07 10:00:00", dur=30.0, connected=True, iid=None, summary="x"):
    t = dt.datetime.fromisoformat(start)
    return CallRecord(iid or f"{loan}-{start}", loan, "9876543210", "app", "camp", "coh", "1", t, t,
                      t.date(), connected, dur, code, summary, None)


def test_parse_time_formats():
    assert parse_time("Oct 02, 2026, 09:22:46 AM") == dt.datetime(2026, 10, 2, 9, 22, 46)
    assert parse_time("2027-01-07T04:30:00Z") == dt.datetime(2027, 1, 7, 10, 0)     # UTC -> IST
    assert parse_time("2027-01-07T10:00:00+05:30") == dt.datetime(2027, 1, 7, 10, 0)
    assert parse_time("") is None


def test_parse_real_october_export():
    e = parse_export(OCT / "export_2026-10-03.csv", call_date=D(2026, 10, 3), bot="legacy_predue")
    assert e.shape == "interactions" and e.row_count == 716 == len(e.calls)
    assert all(c.connected and c.call_date == D(2026, 10, 3) for c in e.calls)
    assert e.app_ids == {"Updated-Tes-8a41e181-dc51"}
    ptps = [c for c in e.calls if c.ptp_date]
    assert ptps and all(isinstance(c.ptp_date, dt.date) for c in ptps)
    assert not any("not the legacy_predue agent" in w for w in e.warnings)


def test_warnings():
    rows = [{"interaction_id": "1", "app_id": "DPD-Overdue-41303987-c1ce", "start_datetime": "2027-01-07 10:00:00",
             "end_datetime": "2027-01-07 10:01:00", "duration_in_seconds": "60",
             "agent_variables.loan_account_number": "L1",
             "agent_variables.disposition": "call_disconnected"},
            {"interaction_id": "2", "app_id": "DPD-Overdue-41303987-c1ce", "start_datetime": "2027-01-06 10:00:00",
             "agent_variables.loan_account_number": "", "agent_variables.disposition": "x"},
            {"interaction_id": "3", "app_id": "Other", "start_datetime": "2027-01-07 10:02:00",
             "agent_variables.loan_account_number": "L3", "agent_variables.disposition": "made_up_code",
             "agent_variables.summary": "ok"}]
    e = parse_frame(pd.DataFrame(rows), call_date=D(2027, 1, 7), now=dt.datetime(2027, 1, 7, 10, 10),
                    bot="dpd_overdue")
    text = " | ".join(e.warnings)
    for part in ("no loan_account_number", "not the dpd_overdue agent", "made_up_code",
                 "post-call analysis", "less than 15 minutes"):
        assert part in text, part


def test_unified_shape_not_connected_rows():
    rows = [{"interaction_id": "1", "connectivity_status": "not_connected", "start_datetime": "2027-01-07 10:00:00",
             "agent_variables.loan_account_number": "L1"},
            {"interaction_id": "2", "connectivity_status": "connected", "start_datetime": "2027-01-07 10:05:00",
             "agent_variables.loan_account_number": "L2", "agent_variables.disposition": "will_pay_now"}]
    e = parse_frame(pd.DataFrame(rows))
    assert e.shape == "unified"
    assert [(c.loan_no, c.connected, c.disposition) for c in e.calls] == [
        ("L1", False, "not_answered"), ("L2", True, "will_pay_now")]


def test_best_call_priority_and_ties():
    calls = [call(code="no_response", start="2027-01-07 09:00:00"), call(code="future_ptp", start="2027-01-07 10:00:00"),
             call(code="will_pay_now", start="2027-01-07 11:00:00")]
    assert best_call("prerep_1a", calls).disposition == "will_pay_now"
    tie = [call(code="future_ptp", start="2027-01-07 09:00:00", iid="a"),
           call(code="future_ptp", start="2027-01-07 12:00:00", iid="b")]
    assert best_call("prerep_1a", tie).interaction_id == "b"      # ties go to the latest call
    assert best_call("prerep_1a", [call(connected=False)]) is None


def test_best_call_legacy_longest():
    calls = [call(code="will_maintain_balance", dur=20), call(code="call_disconnected", dur=90, start="2027-01-07 11:00:00")]
    assert best_call("legacy_predue", calls).disposition == "call_disconnected"


def test_death_beats_everything():
    calls = [call(code="will_pay_now"), call(code="death_case", start="2027-01-07 08:00:00")]
    assert best_call("charges_1c", calls).disposition == "death_case"


def test_day_outcomes_with_not_answered_and_override():
    out = day_outcomes("prerep_1a", D(2027, 1, 7), [call("L1", "na")], ["L1", "L2"],
                       overrides={"L1|2027-01-07": "future_ptp", "L1|2027-01-08": "will_pay_now"})
    assert out["L2"].code == "not_answered" and not out["L2"].connected
    assert (out["L1"].code, out["L1"].override_source) == ("future_ptp", "na_overrides")


def test_best_code_across_days_ties_newest():
    days = day_outcomes("legacy_predue", D(2026, 10, 2), [call("L1", "call_back", "2026-10-02 09:00:00")], ["L1"])
    days2 = day_outcomes("legacy_predue", D(2026, 10, 3), [call("L1", "future_ptp", "2026-10-03 09:00:00")], ["L1"])
    per = {D(2026, 10, 2): days["L1"], D(2026, 10, 3): days2["L1"]}
    assert best_code_across_days("legacy_predue", per) == "future_ptp"   # same tier -> newest day


def test_load_overrides(tmp_path):
    assert load_overrides(tmp_path / "missing.json") == {}
    p = tmp_path / "o.json"
    p.write_text(json.dumps({"L1|2027-01-07": "future_ptp"}))
    assert load_overrides(p) == {"L1|2027-01-07": "future_ptp"}
    p.write_text("[1]")
    with pytest.raises(ValueError):
        load_overrides(p)
