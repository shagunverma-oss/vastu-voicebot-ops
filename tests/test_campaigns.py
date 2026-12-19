"""Home-screen flow: guess the call type, settings, Start (test mode), watch, report.
Everything runs against a fake Sarvam; conftest.py blocks the real one."""
import datetime as dt
import json

import httpx
import pandas as pd
import pytest
from sqlalchemy import func, select

from app import campaigns as cp, runs
from app.db import models as m
from app.sarvam import client as sv
from app.sarvam.campaigns import SarvamCampaigns
from tests.test_web import client, csv_bytes  # noqa: F401  (fixture)

CFG = sv.SarvamSettings("test-key-not-real", "org1", "ws1")
TEAM = "9000000001, +91 90000 00002"


def raw_bucketx(n=8):
    return pd.DataFrame([{"PROSPECTCODE": f"LP00000001{i:05d}", "Region": "Pune", "Branch": "B1",
                          "APPLICANT Name": f"CUSTOMER {chr(65 + i)}", "INSTALMENT_NO": "12",
                          "DUE_DATE": "2026-12-05 00:00:00", "EMI_AMT": "8962", "Reason Disc": "Insufficient Funds",
                          "APPLICANT Name Mobile no": f"98765{i:05d}"} for i in range(n)])


def raw_predue(n=4):
    return pd.DataFrame([{"LAN NO": f"LP00000002{i:05d}", "EMI AMOUNT": "5000", "Due Date": "10-12-2026",
                          "State": "Maharashtra", "Branch": "B2", "Common Language": "Marathi",
                          "Vernacular Language": "Marathi", "Customer name": f"Person {i}",
                          "Phone No. ": f"97654{i:05d}", "Vendor": "Resollect", "Mode of Contact": "Bot"}
                         for i in range(n)])


# ---------------------------------------------------------------- guessing

def test_guess_bucketx_and_predue():
    g = cp.guess_call_type(raw_bucketx(), "Pending Risk-X Post Bounce Copy.xlsx", dt.date(2026, 12, 13))
    assert g.bot == "legacy_bucketx" and g.sure
    assert any("Risk-X".lower() in r.lower() for r in g.reasons) and any("already due" in r for r in g.reasons)
    assert any("(05 Dec)" in r for r in g.reasons)                  # 2026-12-05 read year first, not 12 May
    g = cp.guess_call_type(raw_predue(), "Voicebot - Preliminary Data File - Nov.xlsx", dt.date(2026, 12, 6))
    assert g.bot == "legacy_predue" and g.sure and any("still to come" in r for r in g.reasons)


def test_guess_from_columns_and_dates_only():
    g = cp.guess_call_type(raw_predue(), "list.xlsx", dt.date(2026, 12, 6))
    assert g.bot == "legacy_predue" and g.sure
    g = cp.guess_call_type(pd.DataFrame([{"a": 1}]), "list.csv", dt.date(2026, 12, 6))
    assert not g.sure and "please check" in g.reasons[0]


# ---------------------------------------------------------------- settings

def test_settings_defaults_and_limits():
    st = cp.CampaignSettings.defaults("legacy_bucketx")
    assert (st.retries, st.retry_gap_minutes, st.start_time, st.end_time) == (2, 120, "08:00", "19:00")
    rc = st.retry_config()
    assert rc["max_retries"] == 2 and rc["retry_interval_minutes"] == [120, 120] and rc["retry_on"]["no_answer"]["enabled"]
    assert cp.CampaignSettings.defaults("legacy_predue").retry_config()["max_retries"] == 0
    st = cp.CampaignSettings.from_form("legacy_bucketx", {"retries": "3", "retry_gap_minutes": "60",
                                                          "start_time": "10:00", "end_time": "17:00",
                                                          "retry_short_calls": "on", "short_call_seconds": "25"})
    assert st.retry_config()["retry_on"]["short_duration"] == {"enabled": True, "threshold_seconds": 25}
    for bad in ({"retries": "9"}, {"retry_gap_minutes": "5"}, {"start_time": "07:00", "end_time": "18:00"},
                {"start_time": "18:00", "end_time": "10:00"}, {"retries": "two"}):
        with pytest.raises(cp.runs.PlainError):
            cp.CampaignSettings.from_form("legacy_bucketx", bad)


# ---------------------------------------------------------------- readiness / safety

@pytest.fixture
def ready_to_test(monkeypatch):
    """Sarvam connected, team numbers set, a test agent configured for Bucket X."""
    monkeypatch.setattr(sv, "settings", lambda: CFG)
    monkeypatch.setenv("VASTU_TEST_NUMBERS", TEAM)
    base = cp.settings_file()
    patched = json.loads(json.dumps(base))
    patched["call_types"]["legacy_bucketx"]["agents"].insert(
        0, {"name": "Bucket X Test", "app_id": "Bucket-X-Test-0001", "version": 2, "live": False})
    monkeypatch.setattr(cp, "settings_file", lambda: patched)
    return patched


def test_start_is_off_until_set_up(monkeypatch):
    r = cp.readiness("legacy_bucketx")
    assert r.mode == "test" and len(r.problems) == 2        # not connected, no team numbers
    assert all("Sarvam" not in p for p in r.problems)
    monkeypatch.setattr(sv, "settings", lambda: CFG)
    monkeypatch.setenv("VASTU_TEST_NUMBERS", TEAM)
    r = cp.readiness("legacy_bucketx")
    assert not r.problems and r.app_id == "Bucket-X-Ca-b004ee39-b703" and r.version == 1


def test_agent_list_and_version(db, ready_to_test):
    assert [a["app_id"] for a in cp.agents("legacy_predue")] == ["Updated-Tes-8a41e181-dc51", "Pre-Due-Cal-dd4693fe-5c83"]
    st = cp.CampaignSettings.from_form("legacy_predue", {"agent": "Pre-Due-Cal-dd4693fe-5c83"})
    assert st.agent_version is None                       # not known: must be typed
    with pytest.raises(cp.runs.PlainError, match="pick an agent"):
        cp.CampaignSettings.from_form("legacy_predue", {"agent": "Bucket-X-Ca-b004ee39-b703"})
    st = cp.CampaignSettings.from_form("legacy_predue", {"agent": "Pre-Due-Cal-dd4693fe-5c83", "agent_version": "3"})
    assert (st.agent_id, st.agent_version) == ("Pre-Due-Cal-dd4693fe-5c83", 3)


def test_live_agent_in_test_mode_still_calls_only_the_team(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    st = cp.CampaignSettings.from_form("legacy_bucketx", {"agent": "Bucket-X-Ca-b004ee39-b703"})
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), st, "op", True,
                  writer=writer(fake), now=NOW, sleep=lambda s: None)
    assert c.mode == "test" and c.app_id == "Bucket-X-Ca-b004ee39-b703" and c.customers == 2
    sent = pd.read_csv(__import__("io").StringIO(fake.cohort_csv), dtype=str)
    assert set(sent["Customer contact no."]) == {"9000000001", "9000000002"}


def test_default_call_date():
    assert cp.default_call_date(dt.datetime(2026, 12, 13, 10, 0)) == dt.date(2026, 12, 13)
    assert cp.default_call_date(dt.datetime(2026, 12, 13, 18, 45)) == dt.date(2026, 12, 14)


def test_team_numbers_cleaned(monkeypatch):
    monkeypatch.setenv("VASTU_TEST_NUMBERS", "9000000001; 919000000002, 12345, +91 90000 00001")
    assert cp.test_numbers() == ["+919000000001", "+919000000002"]


# ---------------------------------------------------------------- launch

class FakeSarvam:
    def __init__(self, rejected=0, cohort_status="completed", campaign_status="scheduled"):
        self.seen, self.rejected, self.cohort_status, self.campaign_status = [], rejected, cohort_status, campaign_status
        self.cohort_csv = None
        self.attempts = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        p = req.url.path
        if req.method == "POST" and p.endswith("/campaigns"):
            return httpx.Response(200, json={"campaign_id": "Camp-1", "status": "scheduled"})
        if req.method == "POST" and p.endswith("/cohorts/upload"):
            body = req.content.decode("utf-8", "replace")
            self.cohort_csv = body.split("text/csv\r\n\r\n", 1)[1].split("\r\n--", 1)[0]
            n = len(self.cohort_csv.strip().splitlines()) - 1
            return httpx.Response(200, json={"cohort_id": "Coh-1", "status": "processing",
                                             "result": {"total_records": n, "valid_records": n - self.rejected,
                                                        "rejected_records": self.rejected}})
        if req.method == "GET" and "/cohorts/" in p:
            n = len(self.cohort_csv.strip().splitlines()) - 1
            return httpx.Response(200, json={"cohort_id": "Coh-1", "status": self.cohort_status,
                                             "result": {"total_records": n, "valid_records": n - self.rejected,
                                                        "rejected_records": self.rejected}})
        if req.method == "PUT" and p.endswith("/status"):
            return httpx.Response(200, json={"status": "cancelled"})
        if req.method == "GET" and p.endswith("/campaigns/Camp-1"):
            return httpx.Response(200, json={"campaign_id": "Camp-1", "status": self.campaign_status})
        if req.method == "GET" and p.endswith("/attempts"):
            off = int(req.url.params["offset"])
            return httpx.Response(200, json={"items": self.attempts[off:off + 1000], "total": len(self.attempts)})
        return httpx.Response(404)

    def calls(self, method, end):
        return [r for r in self.seen if r.method == method and r.url.path.endswith(end)]


def writer(fake):
    return SarvamCampaigns(CFG, transport=httpx.MockTransport(fake), sleep=lambda s: None)


@pytest.fixture
def db(tmp_path, monkeypatch):
    from sqlalchemy.orm import Session
    from app.db.session import make_engine
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    eng = make_engine(f"sqlite:///{(tmp_path / 'c.db').as_posix()}")
    m.Base.metadata.create_all(eng)
    with Session(eng) as s:
        yield s


def _ready(s, day=dt.date(2026, 12, 13)):
    from app.validation.upload import validate_upload_frame
    df = raw_bucketx()
    src = cp.runs.save_file(s, "call_list", "Pending Risk-X Post Bounce.csv", df.to_csv(index=False).encode(), "op")
    res = validate_upload_frame(df.astype(object), "legacy_bucketx", call_date=day)
    assert len(res.ready) == 8
    return src, res.ready


NOW = dt.datetime(2026, 12, 13, 10, 0)


def test_test_campaign_calls_only_team_numbers(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    st = cp.CampaignSettings.defaults("legacy_bucketx")
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), st, "op", True,
                  writer=writer(fake), now=NOW, sleep=lambda s: None)
    assert c.status == "scheduled" and c.mode == "test" and c.customers == 2
    body = json.loads(fake.calls("POST", "/campaigns")[0].content)
    assert body["app_config"]["app_id"] == "Bucket-X-Test-0001" and body["app_config"]["app_version"] == 2
    assert body["name"].startswith("TEST Vastu Bucket X 13 Dec")
    assert body["start_timestamp"] == "2026-12-13T04:35:00Z"           # 10:05 IST
    assert body["end_timestamp"] == "2026-12-13T13:30:00Z"             # 19:00 IST
    assert body["app_config"]["retry_config"]["retry_interval_minutes"] == [120, 120]
    assert body["app_config"]["connection_configs"][0]["phone_numbers"] == ["+918047169593"]
    sent = pd.read_csv(__import__("io").StringIO(fake.cohort_csv), dtype=str)
    assert set(sent["Customer contact no."]) == {"9000000001", "9000000002"}       # team only
    assert not set(sent["Customer contact no."]) & set(ready["Customer contact no."])
    assert list(sent["Loanappno"]) == list(ready["Loanappno"].head(2))            # real details, for a real test
    assert not fake.calls("PUT", "/status")


def test_start_needs_the_tick_and_is_never_doubled(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    st = cp.CampaignSettings.defaults("legacy_bucketx")
    with pytest.raises(cp.runs.PlainError, match="tick"):
        cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), st, "op", False, writer=writer(fake), now=NOW)
    assert not fake.seen
    cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), st, "op", True, writer=writer(fake), now=NOW)
    with pytest.raises(cp.runs.PlainError, match="already started"):
        cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), st, "op", True, writer=writer(fake), now=NOW)
    assert len(fake.calls("POST", "/campaigns")) == 1


def test_too_late_or_past_date_refused(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    st = cp.CampaignSettings.defaults("legacy_bucketx")
    with pytest.raises(cp.runs.PlainError, match="too late"):
        cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), st, "op", True,
                  writer=writer(fake), now=dt.datetime(2026, 12, 13, 18, 50))
    with pytest.raises(cp.runs.PlainError, match="passed"):
        cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 12), st, "op", True, writer=writer(fake), now=NOW)
    assert not fake.seen


def test_tomorrow_starts_at_opening_time(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 14), cp.CampaignSettings.defaults("legacy_bucketx"),
              "op", True, writer=writer(fake), now=dt.datetime(2026, 12, 13, 20, 0))
    assert json.loads(fake.calls("POST", "/campaigns")[0].content)["start_timestamp"] == "2026-12-14T02:30:00Z"


def test_rejected_rows_cancel_the_campaign(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam(rejected=1)
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), cp.CampaignSettings.defaults("legacy_bucketx"),
                  "op", True, writer=writer(fake), now=NOW, sleep=lambda s: None)
    assert c.status == "failed" and "turned down 1" in c.message and "cancelled, so nobody is called" in c.message
    assert json.loads(fake.calls("PUT", "/status")[0].content) == {"action": "cancel"}


def test_live_mode_only_when_signed_off(db, ready_to_test, monkeypatch):
    ready_to_test["call_types"]["legacy_bucketx"]["live_signed_off"] = True
    src, ready = _ready(db)
    fake = FakeSarvam()
    st = cp.CampaignSettings.from_form("legacy_bucketx", {"agent": "Bucket-X-Ca-b004ee39-b703"})
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), st,
                  "op", True, writer=writer(fake), now=NOW, sleep=lambda s: None)
    assert c.mode == "live" and c.customers == 8 and c.app_id == "Bucket-X-Ca-b004ee39-b703"
    sent = pd.read_csv(__import__("io").StringIO(fake.cohort_csv), dtype=str)
    assert list(sent["Customer contact no."]) == list(ready["Customer contact no."])


# ---------------------------------------------------------------- watching and the report

def _attempts(cohort_csv):
    rows = pd.read_csv(__import__("io").StringIO(cohort_csv), dtype=str).to_dict("records")
    out = []
    for i, r in enumerate(rows):
        out.append({"attempt_id": f"a{i}", "campaign_id": "Camp-1", "interaction_id": f"20261213/{i}",
                    "connectivity_status": "connected", "attempted_at": "2026-12-13T05:00:00",
                    "start_datetime": "2026-12-13T05:00:00", "end_datetime": "2026-12-13T05:01:30",
                    "duration_in_seconds": 90, "is_debug_call": 0, "user_contact": "+91" + r["Customer contact no."],
                    "agent_variables": {"loan_account_number": r["Loanappno"], "disposition": "already_paid",
                                        "summary": "Customer says already paid."}})
    return out


def test_watch_moves_on_and_builds_a_test_report_outside_the_ledger(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), cp.CampaignSettings.defaults("legacy_bucketx"),
                  "op", True, writer=writer(fake), now=NOW, sleep=lambda s: None)
    reader = sv.SarvamReader(CFG, transport=httpx.MockTransport(fake), sleep=lambda s: None)
    fake.campaign_status = "active"
    cp.watch_once(db, reader, writer(fake), now=NOW + dt.timedelta(minutes=10))
    assert c.status == "calling"
    fake.campaign_status, fake.attempts = "ended", _attempts(fake.cohort_csv)
    cp.watch_once(db, reader, writer(fake), now=dt.datetime(2026, 12, 13, 11, 0))
    assert c.status == "finishing" and c.results_at == dt.datetime(2026, 12, 13, 11, 15)
    cp.watch_once(db, reader, writer(fake), now=dt.datetime(2026, 12, 13, 11, 10))
    assert c.status == "finishing"                                    # waits for Sarvam's analysis
    cp.watch_once(db, reader, writer(fake), now=dt.datetime(2026, 12, 13, 11, 16))
    assert c.status == "report_ready", c.message
    run = db.get(m.ReportRun, c.report_run_id)
    assert run.is_test and run.title.startswith("TEST") and run.report_file_id and run.summary["loans"] == 2
    assert run.summary["connected"] == 2
    assert db.scalar(select(func.count()).select_from(m.LoanOutcome)) == 0      # test calls never in the ledger
    q = [r for r in fake.seen if r.url.path.endswith("/attempts")][0]
    assert {"field": "campaign_id", "operator": "equals", "value": "Camp-1"} in json.loads(q.url.params["filter_conditions"])


def test_report_now_skips_the_wait_once_calls_are_over(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), cp.CampaignSettings.defaults("legacy_bucketx"),
                  "op", True, writer=writer(fake), now=NOW, sleep=lambda s: None)
    reader = sv.SarvamReader(CFG, transport=httpx.MockTransport(fake), sleep=lambda s: None)
    # still calling on the platform: refused, nothing built
    fake.campaign_status = "active"
    with pytest.raises(runs.PlainError, match="still going"):
        cp.report_now(db, c, reader, writer(fake), now=NOW + dt.timedelta(minutes=10))
    assert c.report_run_id is None
    # stopped on the platform: built at once, no 15-minute wait
    fake.campaign_status, fake.attempts = "cancelled", _attempts(fake.cohort_csv)
    cp.report_now(db, c, reader, writer(fake), now=NOW + dt.timedelta(minutes=11))
    assert c.status == "report_ready", c.message
    run = db.get(m.ReportRun, c.report_run_id)
    assert run.is_test and run.report_file_id and run.summary["loans"] == 2
    with pytest.raises(runs.PlainError, match="already ready"):
        cp.report_now(db, c, reader, writer(fake), now=NOW + dt.timedelta(minutes=12))


def test_created_time_is_ist_like_the_other_times(db, ready_to_test):
    src, ready = _ready(db)
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), cp.CampaignSettings.defaults("legacy_bucketx"),
                  "op", True, writer=writer(FakeSarvam()), now=NOW, sleep=lambda s: None)
    db.flush(); db.refresh(c)
    assert c.created_at == NOW                     # not the database clock (UTC in Docker)


def test_report_now_while_finishing_needs_no_platform_check(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), cp.CampaignSettings.defaults("legacy_bucketx"),
                  "op", True, writer=writer(fake), now=NOW, sleep=lambda s: None)
    reader = sv.SarvamReader(CFG, transport=httpx.MockTransport(fake), sleep=lambda s: None)
    fake.campaign_status, fake.attempts = "ended", _attempts(fake.cohort_csv)
    cp.watch_once(db, reader, writer(fake), now=dt.datetime(2026, 12, 13, 11, 0))
    assert c.status == "finishing"
    cp.report_now(db, c, reader, writer(fake), now=dt.datetime(2026, 12, 13, 11, 1))
    assert c.status == "report_ready" and db.get(m.ReportRun, c.report_run_id).summary["connected"] == 2


def test_watch_survives_sarvam_errors(db, ready_to_test):
    src, ready = _ready(db)
    fake = FakeSarvam()
    c = cp.launch(db, src, ready, "legacy_bucketx", dt.date(2026, 12, 13), cp.CampaignSettings.defaults("legacy_bucketx"),
                  "op", True, writer=writer(fake), now=NOW, sleep=lambda s: None)
    broken = SarvamCampaigns(CFG, transport=httpx.MockTransport(lambda r: httpx.Response(500)), sleep=lambda s: None)
    cp.watch_once(db, None, broken, now=NOW + dt.timedelta(minutes=10))
    assert c.status == "scheduled" and "tries again" in c.message


# ---------------------------------------------------------------- the screens

def test_home_flow_end_to_end(client, tmp_path, monkeypatch, ready_to_test):  # noqa: F811
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    fake = FakeSarvam()
    monkeypatch.setattr(cp, "SarvamCampaigns", lambda cfg: writer(fake))
    monkeypatch.setattr(cp, "now_ist", lambda: NOW)
    r = client.post("/start", files={"file": ("Pending Risk-X Post Bounce.csv", raw_bucketx().to_csv(index=False).encode(), "text/csv")})
    t = r.text
    assert r.status_code == 200 and "Picked: <b>Bucket X Test &middot; v2</b>" in t and "already due" in t
    assert "Is this the right agent?" in t and "8 customers ready to call" in t and "TEST campaign" in t
    assert "Configuration" in t and "2 retries · every 120/120 min" in t and "+918047169593" in t
    assert "08:00&ndash;19:00 &middot; Every day" in t and "Sarvam" not in t
    assert "CUSTOMER A" in t and "...0001" in t
    page = str(r.url)
    assert "date=2026-12-13" in page                                   # no date asked: today
    fid = page.split("/start/")[1].split("?")[0]
    # pick another agent: it sets the call type too
    t = client.get(page + "&pick=legacy_predue::Updated-Tes-8a41e181-dc51").text
    assert "Agent: <b>Updated Testing Pre-Due Voice-Bot &middot; v17</b>" in t and "You picked this" in t
    # Start without the tick: refused, nothing sent
    r = client.post(f"/start/{fid}/launch", data={"bot": "legacy_bucketx", "agent": "Bucket-X-Test-0001",
                                                  "call_date": "2026-12-13"})
    assert "Please tick" in r.text and not fake.seen
    r = client.post(f"/start/{fid}/launch", data={"bot": "legacy_bucketx", "agent": "Bucket-X-Test-0001",
                                                  "call_date": "2026-12-13", "confirm": "yes",
                                                  "start_time": "09:00", "end_time": "18:00", "retries": "1",
                                                  "retry_gap_minutes": "90", "short_call_seconds": "30",
                                                  "calls_per_second": "2", "name": "Bucket X trial 13 Dec"})
    assert "/campaigns/" in str(r.url) and "Waiting to start" in r.text and "Calls start at 10:05" in r.text
    assert "try again 1 more time, 90 minutes apart" in r.text and "Sarvam" not in r.text
    body = json.loads(fake.calls("POST", "/campaigns")[0].content)
    assert body["app_config"]["retry_config"]["max_retries"] == 1 and body["name"] == "TEST Bucket X trial 13 Dec"
    home = client.get("/").text
    assert "TEST" in home and "Waiting to start" in home
    assert "already started for this date" in client.get(page).text


def test_home_asks_for_the_agent_when_unclear(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    rows = [{"Loan": f"LP{i}", "Name": "A B", "Mobile": "9876543210", "Amount": "100"} for i in range(2)]
    r = client.post("/start", files={"file": ("list.csv", csv_bytes(rows), "text/csv")})
    assert "doesn't make it clear which agent" in r.text and "- choose -" in r.text
    assert "customers ready to call" not in r.text                       # nothing chosen for them


def test_home_start_off_without_setup(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    r = client.post("/start", files={"file": ("Voicebot - Preliminary Data File.csv",
                                              raw_predue().to_csv(index=False).encode(), "text/csv")})
    assert "Picked: <b>Updated Testing Pre-Due Voice-Bot" in r.text
    assert "Start is off until this is fixed" in r.text and "calling platform is not connected" in r.text
