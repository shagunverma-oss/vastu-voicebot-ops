"""Read-only Sarvam access, tested against a fake Sarvam (no network, no real key)."""
import datetime as dt
import functools
import json

import httpx
import pandas as pd
import pytest

from app.sarvam import client as sv
from tests.test_web import DEC, client  # noqa: F401  (fixture)

CFG = sv.SarvamSettings("test-key-not-real", "org1", "ws1")


def _utc(ist_text: str) -> str:
    """'Dec 12, 2026, 12:10:36 PM' (IST, as in the export) -> API style UTC, no offset."""
    if not ist_text:
        return None
    t = dt.datetime.strptime(ist_text, "%b %d, %Y, %I:%M:%S %p") - dt.timedelta(hours=5, minutes=30)
    return t.isoformat()


def api_items(export: pd.DataFrame) -> list[dict]:
    """The 12 Dec export rewritten as Analytics API attempts."""
    out = []
    for i, r in enumerate(export.to_dict("records")):
        out.append({
            "attempt_id": f"a{i}", "interaction_id": r["interaction_id"] or None,
            "campaign_id": r["campaign_id"], "cohort_id": "c1", "app_version": 1,
            "user_contact": r["user_contact"], "connectivity_status": r["connectivity_status"],
            "attempted_at": _utc(r["attempted_at"]), "start_datetime": _utc(r["start_datetime"]),
            "end_datetime": _utc(r["end_datetime"]), "duration_in_seconds": float(r["duration_in_seconds"] or 0),
            "is_debug_call": 0,
            "agent_variables": {k[len(sv.AV):]: v for k, v in r.items() if k.startswith(sv.AV) and v != ""}})
    return out


class FakeSarvam:
    """Answers GET .../attempts with offset/limit paging, like the docs say. Records every request."""

    def __init__(self, items, fail_first=None):
        self.items, self.seen, self.fail_first = items, [], list(fail_first or [])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.fail_first:
            return httpx.Response(self.fail_first.pop(0), headers={"Retry-After": "0"})
        if request.headers.get("X-API-Key") != CFG.api_key:
            return httpx.Response(401)
        q = request.url.params
        off, lim = int(q["offset"]), int(q["limit"])
        return httpx.Response(200, json={"items": self.items[off:off + lim], "total": len(self.items),
                                         "limit": lim, "offset": off})


def reader(fake):
    return sv.SarvamReader(CFG, transport=httpx.MockTransport(fake), sleep=lambda s: None)


def test_reads_every_page_with_get_only():
    items = [{"attempt_id": str(i), "is_debug_call": 0} for i in range(2500)]
    fake = FakeSarvam(items)
    got = reader(fake).day_attempts("Bucket-X-Ca-b004ee39-b703", dt.date(2026, 12, 12))
    assert len(got) == 2500 and len(fake.seen) == 3
    assert {r.method for r in fake.seen} == {"GET"}
    first = fake.seen[0]
    assert first.url.path == "/api/analytics/v1/org1/ws1/Bucket-X-Ca-b004ee39-b703/attempts"
    assert first.url.params["start_datetime"] == "2026-12-12T00:00:00+05:30"
    assert first.url.params["end_datetime"] == "2026-12-12T23:59:59+05:30"
    assert json.loads(first.url.params["filter_conditions"]) == [
        {"field": "is_debug_call", "operator": "equals", "value": "false"}]


def test_busy_then_ok_and_plain_errors():
    fake = FakeSarvam([{"attempt_id": "1"}], fail_first=[429, 503])
    assert len(reader(fake).day_attempts("x", dt.date(2026, 12, 12))) == 1
    bad = sv.SarvamReader(sv.SarvamSettings("wrong", "org1", "ws1"),
                          transport=httpx.MockTransport(FakeSarvam([])), sleep=lambda s: None)
    with pytest.raises(sv.SarvamError, match="did not accept the API key"):
        bad.day_attempts("x", dt.date(2026, 12, 12))


def test_never_dialled_retries_left_out():
    items = [{"attempt_id": "1", "connectivity_status": "no_answer", "agent_variables": {"loan_account_number": "L1"}},
             {"attempt_id": "2", "connectivity_status": None, "failure_reason": "Campaign Ended",
              "agent_variables": {"loan_account_number": "L1"}}]
    assert list(sv.attempts_to_frame(items, "x")["attempt_id"]) == ["1"]


def test_key_never_printed():
    assert "test-key-not-real" not in repr(CFG)


def test_settings_from_env(monkeypatch, tmp_path):
    monkeypatch.setattr(sv, "ENV_FILE", tmp_path / ".env")
    for k in ("SARVAM_API_KEY", "SARVAM_ORG_ID", "SARVAM_WORKSPACE_ID"):
        monkeypatch.delenv(k, raising=False)
    assert sv.settings() is None
    (tmp_path / ".env").write_text("SARVAM_API_KEY=k1\nSARVAM_ORG_ID=o\nSARVAM_WORKSPACE_ID=w\n")
    assert sv.settings() == sv.SarvamSettings("k1", "o", "w")


def _summary(client, url):  # noqa: F811
    from app.db import models as m
    from app.db.session import session_scope
    with session_scope() as s:
        run = s.get(m.ReportRun, int(url.rsplit("/", 1)[1]))
        return {k: run.summary[k] for k in run.summary if k != "ledger"}


def test_report_from_sarvam_matches_the_uploaded_export(client, tmp_path, monkeypatch):  # noqa: F811
    """Step 2 by API gives the same report numbers as uploading the export file."""
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    from app.web import main
    up = pd.read_csv(DEC / "upload_2026-12-12.csv", dtype=str, keep_default_na=False).head(300)
    ex = pd.read_csv(DEC / "export_2026-12-12.csv", dtype=str, keep_default_na=False)
    ex = ex[ex["agent_variables.loan_account_number"].isin(set(up["Loanappno"]))]
    fake = FakeSarvam(api_items(ex))
    monkeypatch.setattr(main.sarvam, "settings", lambda: CFG)
    monkeypatch.setattr(main.sarvam, "SarvamReader",
                        functools.partial(sv.SarvamReader, transport=httpx.MockTransport(fake), sleep=lambda s: None))

    def new_report():
        r = client.post("/reports/new", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                        files={"file": ("list.csv", up.to_csv(index=False).encode(), "text/csv")})
        assert "Get call results" in r.text
        return str(r.url)

    by_file = new_report()
    r = client.post(by_file + "/results", data={"call_date": "2026-12-12"},
                    files={"file": ("export.csv", ex.to_csv(index=False).encode(), "text/csv")})
    assert "Report ready" in r.text
    by_api = new_report()
    r = client.post(by_api + "/results-from-sarvam", data={"call_date": "2026-12-12"})
    assert "Report ready" in r.text and "(fetched)" in r.text
    assert {q.method for q in fake.seen} == {"GET"}
    assert _summary(client, by_api) == _summary(client, by_file)
    assert client.get(by_api + "/download").content[:2] == b"PK"


def test_no_calls_yet_is_plain(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    from app.web import main
    monkeypatch.setattr(main.sarvam, "settings", lambda: CFG)
    monkeypatch.setattr(main.sarvam, "SarvamReader",
                        functools.partial(sv.SarvamReader, transport=httpx.MockTransport(FakeSarvam([])),
                                          sleep=lambda s: None))
    up = pd.read_csv(DEC / "upload_2026-12-12.csv", dtype=str, keep_default_na=False).head(5)
    r = client.post("/reports/new", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("list.csv", up.to_csv(index=False).encode(), "text/csv")})
    r = client.post(str(r.url) + "/results-from-sarvam", data={"call_date": "2026-12-12"})
    assert "no calls from" in r.text


def test_button_hidden_when_not_connected(client, monkeypatch):  # noqa: F811
    from app.web import main
    monkeypatch.setattr(main.sarvam, "settings", lambda: None)
    up = pd.read_csv(DEC / "upload_2026-12-12.csv", dtype=str, keep_default_na=False).head(5)
    r = client.post("/reports/new", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("list.csv", up.to_csv(index=False).encode(), "text/csv")})
    assert "Get call results" not in r.text and "Upload results" in r.text
