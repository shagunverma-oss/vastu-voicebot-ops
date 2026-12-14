"""Loads the YAML/JSON configs in config/. Everything policy-like lives there."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


def _yaml(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def bots() -> dict:
    return _yaml("bots.yaml")


@lru_cache
def calendar() -> dict:
    return _yaml("calendar.yaml")


@lru_cache
def client_files() -> dict:
    return _yaml("client_files.yaml")


@lru_cache
def nudges() -> list[dict]:
    return _yaml("nudges.yaml")["nudges"]


@lru_cache
def cohort(bot_key: str) -> dict:
    fname = any_bot(bot_key)["cohort_config"]
    with open(CONFIG_DIR / "cohorts" / fname, encoding="utf-8") as f:
        return json.load(f)


@lru_cache
def dispositions(bot_key: str) -> dict:
    return _yaml(f"dispositions/{bot_key}.yaml")


def bot_keys() -> list[str]:
    return list(bots()["bots"].keys())


def live_agent_ids() -> set[str]:
    return set(bots()["live_agent_ids"])


def required_sources(bot_key: str) -> list[str]:
    """Canonical field names a bot's upload must carry, non-blank."""
    b = bots()
    return list(b["shared_columns"]["required"]) + list(b["bots"][bot_key]["extra_required"])


def language_map() -> dict[str, str]:
    return client_files()["languages"]


def legacy_bots() -> dict:
    return bots().get("legacy_bots") or {}


def any_bot(key: str) -> dict:
    """One of the 6 bots or a read-only legacy bot."""
    b = bots()["bots"].get(key) or legacy_bots().get(key)
    if b is None:
        raise KeyError(f"unknown bot {key!r}")
    return b


def all_bot_keys() -> list[str]:
    return bot_keys() + list(legacy_bots())


def is_legacy(key: str) -> bool:
    return key in legacy_bots()


def bot_for_agent_id(agent_id: str) -> str | None:
    for key in all_bot_keys():
        if any_bot(key)["agent_id"] == agent_id:
            return key
    return None


@lru_cache
def labels() -> dict[str, str]:
    return _yaml("dispositions/_labels.yaml")


def report_settings(key: str) -> dict:
    b = any_bot(key)
    default = {"title": f"{b['stage_label']} EOD Report", "pivot_sheet": "EOD Report Pivot",
               "final_sheet": "Final Loan-wise Sheet"}
    return {**default, **(b.get("report") or {})}
