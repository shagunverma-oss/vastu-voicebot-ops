"""Match the columns of whatever file the ops team uploads to the columns a
bot's Sarvam cohort needs, so nobody has to rename headers by hand.

Order, per Sarvam column:
  1. saved     a match chosen on the screen before for this file layout
  2. same      the same header (case and spacing ignored)
  3. known     a known name for that field (config/column_aliases.yaml)
  4. values    the values give it away (10-digit numbers = phone, ...) and
               exactly one unused column fits
Anything still unmatched is asked on the screen, once per file layout.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

import pandas as pd
import yaml

from app import config
from app.calendar.speech import to_date
from app.validation.common import is_blank, norm_money, norm_phone

HOW = {"saved": "chosen before", "same": "same name", "known": "known name", "values": "from the values",
       "filled": "filled in by the dashboard", "default": "standard value", "": "not found"}


def key(h) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h).lower())


@lru_cache
def aliases() -> dict[str, list[str]]:
    """Known names per field, in order of preference (the first one found wins)."""
    with open(config.CONFIG_DIR / "column_aliases.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {src: [key(a) for a in names] for src, names in data.items() if isinstance(names, list)}


@lru_cache
def other_regions_language() -> str:
    with open(config.CONFIG_DIR / "column_aliases.yaml", encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("other_regions", "")


@lru_cache
def region_languages() -> dict[str, str]:
    with open(config.CONFIG_DIR / "column_aliases.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {key(k): v for k, v in (data.get("region_languages") or {}).items()}


def clean_name(v: str) -> str:
    """'SOHAN  K.' -> 'SOHAN K' (what the team did by hand before upload)."""
    return " ".join(str(v).replace(".", " ").split())


@dataclass
class ColumnMatch:
    mapping: dict[str, str] = field(default_factory=dict)       # Sarvam header -> file column
    how: dict[str, str] = field(default_factory=dict)           # Sarvam header -> HOW key
    unused: list[str] = field(default_factory=list)             # file columns not used


# ---- value tests: share of non-blank sample values that fit

def _sample(s: pd.Series, n: int = 200) -> list[str]:
    vals = [str(v).strip() for v in s.tolist() if not is_blank(v)]
    return vals[:n]


def _share(vals: list[str], test) -> float:
    if not vals:
        return 0.0
    ok = 0
    for v in vals:
        try:
            ok += bool(test(v))
        except (ValueError, TypeError, OverflowError):
            pass
    return ok / len(vals)


def _is_date(v: str) -> bool:
    if re.fullmatch(r"\d+(\.\d+)?", v) and not re.fullmatch(r"\d{5}(\.0+)?", v):
        return False
    try:
        to_date(v)
        return True
    except ValueError:
        return bool(re.fullmatch(r"\d{1,2}(st|nd|rd|th)?\s+[A-Za-z]{3,9}", v))


def _looks(source: str, s: pd.Series, header: str) -> bool:
    vals = _sample(s)
    if not vals:
        return False
    h = key(header)
    if source == "phone":
        return _share(vals, norm_phone) >= 0.9
    if source == "due_date":
        return _share(vals, _is_date) >= 0.9 and ("due" in h or "date" in h)
    if source == "emi_amount":
        return _share(vals, lambda v: norm_money(v) > 0) >= 0.95 and ("emi" in h or "amount" in h or "amt" in h)
    if source == "language":
        langs = {k.lower() for k in config.language_map()} | {v.lower() for v in config.language_map().values()} \
            | {"hindi", "english", "telugu", "tamil", "kannada", "marathi", "gujarati", "bengali", "odia",
               "malayalam", "punjabi"}
        return _share(vals, lambda v: v.lower() in langs) >= 0.9
    if source == "loan_no":
        distinct = len(set(vals)) == len(vals)
        return distinct and _share(vals, lambda v: re.fullmatch(r"[A-Za-z]{0,6}\d{5,}", v.replace("/", ""))) >= 0.95
    if source == "name":
        return _share(vals, lambda v: re.fullmatch(r"[A-Za-z .'\-]{3,}", v) and " " in v.strip()) >= 0.8 \
            and len(set(vals)) > 0.5 * len(vals)
    return False


SNIFFABLE = ("phone", "loan_no", "due_date", "emi_amount", "language", "name")


def match_columns(df: pd.DataFrame, bot: str, saved: Optional[dict] = None) -> ColumnMatch:
    cols = config.cohort(bot)["columns"]
    files = [c for c in df.columns if str(c).strip() and not str(c).startswith("Unnamed")]
    by_key = {}
    for c in files:
        by_key.setdefault(key(c), c)
    m = ColumnMatch()
    used: set = set()

    def take(header, col, how):
        m.mapping[header], m.how[header] = col, how
        used.add(col)

    for c in cols:                                      # 1 saved, 2 same name
        h = c["header"]
        if saved and saved.get(h) in files and saved[h] not in used:
            take(h, saved[h], "saved")
        elif key(h) in by_key and by_key[key(h)] not in used:
            take(h, by_key[key(h)], "same")
    for c in cols:                                      # 3 known names
        h = c["header"]
        if h in m.mapping:
            continue
        free = {key(f): f for f in reversed(files) if f not in used}
        hit = next((free[a] for a in aliases().get(c["source"], []) if a in free), None)
        if hit is not None:
            take(h, hit, "known")
    for c in cols:                                      # 4 the values
        h = c["header"]
        if h in m.mapping or c["source"] not in SNIFFABLE:
            continue
        fits = [f for f in files if f not in used and _looks(c["source"], df[f], f)]
        if len(fits) == 1:
            take(h, fits[0], "values")
    m.unused = [f for f in files if f not in used]
    return m
