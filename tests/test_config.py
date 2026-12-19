"""Registry and config sanity checks, including the live-agent guard."""
import re

import pytest

from app import config


def test_seven_bots():
    assert config.bot_keys() == [
        "predue", "prerep_1a", "postrep_1b", "charges_1c", "dpd_prebounce", "dpd_overdue", "ptp_followup"]


def test_no_bot_points_at_a_live_agent():
    live = config.live_agent_ids()
    assert live == {"Updated-Tes-8a41e181-dc51", "Representat-7e4da22e-c407",
                    "Bucket-X-Ca-b004ee39-b703", "Bucket-X-PT-d9d68bad-7d95"}
    for key, b in config.bots()["bots"].items():
        assert b["agent_id"] not in live, f"{key} points at a LIVE agent"


def test_all_bots_are_drafts_until_committed():
    # Nothing is committed in Sarvam yet (PLAN.md 0.1). Update this test when
    # a version is recorded.
    for b in config.bots()["bots"].values():
        assert b["committed_version"] is None


def test_predue_zero_retries():
    assert config.bots()["bots"]["predue"]["retries"] == 0


@pytest.mark.parametrize("bot", config.bot_keys())
def test_cohort_has_every_required_column(bot):
    sources = {c["source"] for c in config.cohort(bot)["columns"]}
    missing = set(config.required_sources(bot)) - sources
    assert not missing


@pytest.mark.parametrize("bot", config.bot_keys())
def test_cohort_headers_unique(bot):
    headers = [c["header"] for c in config.cohort(bot)["columns"]]
    assert len(headers) == len(set(headers))


@pytest.mark.parametrize("bot", config.bot_keys())
def test_bot_nudges_exist(bot):
    ids = {n["id"] for n in config.nudges()}
    assert set(config.bots()["bots"][bot]["nudge_ids"]) <= ids


def test_twenty_nudges_all_pending():
    ns = config.nudges()
    assert [n["id"] for n in ns] == list(range(1, 21))
    assert all(n["status"] == "pending" for n in ns)
    assert {n["id"] for n in ns if n.get("compliance")} == {15, 16, 18}


def test_nudges_have_no_payment_links():
    for n in config.nudges():
        assert not re.search(r"https?://|www\.|@[a-z]+", n["script"], re.I)


@pytest.mark.parametrize("bot", config.bot_keys())
def test_dispositions_load(bot):
    d = config.dispositions(bot)
    assert d["priority"][0] == "death_case"
    assert d["priority"][-1] == "na"
    assert "ptp_date" in d["flags"]
    assert d["followups"]["death_case"] == "dnc"


def test_bot_specific_dispositions():
    assert "cycle_cleared_thanked" in config.dispositions("dpd_overdue")["priority"]
    assert "cycle_cleared_thanked" not in config.dispositions("predue")["priority"]
    assert "waiver_requested" in config.dispositions("charges_1c")["priority"]
    assert "cash_collection" in config.dispositions("postrep_1b")["priority"]


def test_oriya_maps_to_odia():
    assert config.language_map()["oriya"] == "Odia"


def test_calendar_bots_exist():
    keys = set(config.bot_keys())
    cal = config.calendar()
    used = {w["bot"] for w in cal["dpd_flow"]} | {cal[k]["bot"] for k in
                                                  ("predue", "overdue_predue", "charges", "ptp_followup")}
    assert used <= keys and set(cal["priority"]) == keys


def test_predue_bots_know_balance_and_cash_codes():
    # Codes the pre-due test agents send (16 Dec 2026 test calls)
    for bot in ("predue", "dpd_prebounce"):
        d = config.dispositions(bot)
        for code in ("will_maintain_balance", "already_maintain_balance", "will_not_maintain_balance",
                     "cash_collection", "already_paid"):
            assert code in d["priority"], (bot, code)
        assert d["followups"]["cash_collection"] == "field_pickup"
