"""Disposition ranking and labels, driven by config/dispositions/<bot>.yaml.

`priority` is highest first. An entry may be a list: codes in one list rank
equal (used by the legacy bot). Codes not listed rank after every listed code;
`not_answered` (no connected call) ranks last of all. Ties go to the newest call.
"""
from __future__ import annotations

from functools import lru_cache

from app import config

NOT_ANSWERED = "not_answered"
NOT_CALLED = "not_called"


@lru_cache
def _ranks(bot: str) -> dict[str, int]:
    ranks = {}
    for i, entry in enumerate(config.dispositions(bot)["priority"]):
        for code in (entry if isinstance(entry, list) else [entry]):
            ranks[code] = i
    return ranks


def rank(bot: str, code: str | None) -> int:
    """Lower is better."""
    r = _ranks(bot)
    if code in (None, NOT_ANSWERED, NOT_CALLED):
        return len(r) + 2
    return r.get(code, len(r) + 1)


def known(bot: str, code: str) -> bool:
    return code in _ranks(bot)


def best_of_day_mode(bot: str) -> str:
    return config.dispositions(bot).get("best_of_day", "priority")


def tie_mode(bot: str) -> str:
    """Two calls with the same result on one day: 'latest' (default) or 'longest'."""
    return config.dispositions(bot).get("tie", "latest")


def label(code: str | None, bot: str | None = None) -> str:
    """Report label. A bot's own `labels` win over the shared _labels.yaml."""
    code = code or NOT_ANSWERED
    own = (config.dispositions(bot).get("labels") or {}) if bot else {}
    return own.get(code) or config.labels().get(code, code.replace("_", " ").title())


def positive_codes(bot: str) -> set[str]:
    return set(config.dispositions(bot).get("positive") or [])


def followup_map(bot: str) -> dict[str, str]:
    return dict(config.dispositions(bot).get("followups") or {})
