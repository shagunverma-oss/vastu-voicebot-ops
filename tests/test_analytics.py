"""Analytics screen: copying attempts from the calling platform, and the numbers."""
import datetime as dt

import pytest
from sqlalchemy import func, select

from app import analytics as an
from app.db import models as m
from tests.test_campaigns import db  # noqa: F401
from tests.test_web import client  # noqa: F401

NOW = dt.datetime(2026, 12, 15, 11, 0)          # IST
BX = "Bucket-X-Ca-b004ee39-b703"


def att(i, status, minute, disp="", loan=None, camp="camp-1", debug=0):
    # API times are UTC without an offset: 11:00 IST = 05:30 UTC
    utc = dt.datetime(2026, 12, 15, 4, 0) + dt.timedelta(minutes=minute)
    return {"attempt_id": f"a{i}", "campaign_id": camp, "connectivity_status": status, "is_debug_call": debug,
            "start_datetime": utc.isoformat() if status else None, "duration_in_seconds": 40 if status == "connected" else 0,
            "agent_variables": {"loan_account_number": loan or f"L{i}", "disposition": disp}}


class FakeReader:
    def __init__(self, items):
        self.items, self.asked = items, []

    def attempts(self, app_id, start, end, filters=None):
        self.asked.append((app_id, start, end))
        assert {"field": "is_debug_call", "operator": "equals", "value": "false"} in filters
        return list(self.items) if len(self.asked) == 1 else []    # the platform answers each window once


class FakeWriter:
    def __init__(self, status="running"):
        self.status = status

    def all_campaigns(self):
        return [{"campaign_id": "camp-1", "name": "Bucket-X post bounce - 15 DEC", "app_id": BX,
                 "status": self.status, "start_timestamp": "2026-12-15T03:30:00Z"}]

    def create(self, *a, **k):                   # the sync must never write
        raise AssertionError("sync must only read")
    cancel = upload_cohort = create


ITEMS = [att(1, "connected", 0, "ptp"), att(2, "connected", 5, "call_back"), att(3, "no_answer", 10),
         att(4, "busy", 20), att(5, "failed", 70), att(6, "", 80),                 # never dialled: left out
         att(7, "connected", 90, "ptp", debug=1)]                                  # playground test: left out


def test_sync_copies_only_dialled_real_calls(db):  # noqa: F811
    r = FakeReader(ITEMS)
    got = an.sync(db, r, FakeWriter(), now=NOW)
    assert got == {"campaigns": 1, "attempts": 5}
    a1 = db.get(m.CallAttempt, "a1")
    assert a1.started_at == dt.datetime(2026, 12, 15, 9, 30) and a1.disposition == "ptp" and a1.loan_no == "L1"
    assert db.get(m.CallAttempt, "a3").disposition == "" and db.get(m.CallAttempt, "a6") is None
    assert db.get(m.PlatformCampaign, "camp-1").start_at == dt.datetime(2026, 12, 15, 9, 0)
    # first copy goes back 30 days, a day at a time
    assert r.asked[0][1].replace(tzinfo=None) == NOW - dt.timedelta(days=30) and len(r.asked) == 30


def test_next_round_rereads_the_last_hour_and_updates(db):  # noqa: F811
    an.sync(db, FakeReader(ITEMS), FakeWriter(), now=NOW)
    later = [att(2, "connected", 5, "ptp")]                       # analysis arrived late: now a promise
    r = FakeReader(later)
    an.sync(db, r, FakeWriter(), now=NOW + dt.timedelta(minutes=1))
    assert r.asked[0][1].replace(tzinfo=None) == NOW - dt.timedelta(hours=1) + dt.timedelta(minutes=0)
    assert db.get(m.CallAttempt, "a2").disposition == "ptp"
    assert db.scalar(select(func.count()).select_from(m.CallAttempt)) == 5      # updated, not duplicated


def test_ended_agents_are_left_alone(db):  # noqa: F811
    an.sync(db, FakeReader(ITEMS), FakeWriter("ended"), now=NOW + dt.timedelta(days=2))
    r = FakeReader([])
    an.sync(db, r, FakeWriter("ended"), now=NOW + dt.timedelta(days=2, minutes=1))
    assert r.asked == []


def test_numbers(db):  # noqa: F811
    an.sync(db, FakeReader(ITEMS), FakeWriter(), now=NOW)
    d = an.data(db, "today", now=NOW)
    k = d["kpis"]
    assert (k["attempted"], k["connected"], k["pickup"]) == (5, 2, 40.0)
    assert (k["called"], k["reached"], k["promised"], k["talk"]) == (5, 2, 1, 40)
    assert {r["label"]: r["n"] for r in d["not_connected"]} == {"No answer": 1, "Busy": 1, "Call failed": 1}
    assert sum(r["n"] for r in d["results"]) == 2
    c = d["campaigns"][0]
    assert (c["name"], c["agent"], c["attempted"], c["connected"], c["not_connected"], c["pickup"]) == \
        ("Bucket-X post bounce - 15 DEC", "Bucket X Calling", 5, 2, 3, 40.0)
    assert d["live"][0]["status"] == "Calling" and d["live"][0]["attempted"] == 5
    assert [h["hour"] for h in d["hours"]] == ["09:00", "10:00"] and d["hours"][0]["connected"] == 2
    # another agent: nothing
    assert an.data(db, "today", "Other-agent", now=NOW)["kpis"]["attempted"] == 0
    # yesterday's range start: today only
    assert an.data(db, "today", now=NOW + dt.timedelta(days=1))["kpis"]["attempted"] == 0
    assert an.data(db, "7d", now=NOW + dt.timedelta(days=1))["kpis"]["attempted"] == 5


def test_screen_and_feed(client):  # noqa: F811
    r = client.get("/analytics")
    assert r.status_code == 200 and "Analytics" in r.text and "Calling now" in r.text and "Sarvam" not in r.text
    assert "not connected" in r.text                                  # no API key in tests
    d = client.get("/analytics/data?range=7d").json()
    assert d["range"] == "7d" and d["kpis"]["attempted"] == 0 and d["campaigns"] == []
    r = client.post("/analytics/refresh").json()
    assert r["ok"] is False and "not connected" in r["message"]


def test_date_range(db):  # noqa: F811
    an.sync(db, FakeReader(ITEMS), FakeWriter(), now=NOW)
    later = NOW + dt.timedelta(days=5)
    d = an.data(db, "today", now=later, start_day="2026-12-15", end_day="2026-12-15")
    assert d["range"] == "custom" and d["range_name"] == "15 Dec 2026" and d["kpis"]["attempted"] == 5
    assert (d["start"], d["end"]) == ("2026-12-15", "2026-12-15")
    # both ends are counted; the order of the two dates does not matter
    d = an.data(db, "today", now=later, start_day="2026-12-16", end_day="2026-12-10")
    assert d["range_name"] == "10 Dec to 16 Dec 2026" and d["kpis"]["attempted"] == 5
    assert an.data(db, "today", now=later, start_day="2026-12-16", end_day="2026-12-19")["kpis"]["attempted"] == 0
    assert an.data(db, "today", now=later, start_day="2026-12-01", end_day="2026-12-14")["kpis"]["attempted"] == 0
    # a bad date falls back to the preset range
    d = an.data(db, "30d", now=later, start_day="not-a-date", end_day="")
    assert d["range"] == "30d" and d["kpis"]["attempted"] == 5 and d["end"] == "2026-12-20"


def test_feed_takes_dates_and_tile_is_green(client):  # noqa: F811
    d = client.get("/analytics/data?start=2026-12-01&end=2026-12-12").json()
    assert d["range"] == "custom" and d["range_name"] == "01 Dec to 12 Dec 2026"
    r = client.get("/analytics").text
    assert 'id="d-from"' in r and 'id="d-to"' in r and 'class="kpi good"' in r
