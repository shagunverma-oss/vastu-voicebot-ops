"""The one place that turns dates into the text the bots speak.

All dates sent to bots are speech text ("13th December 2026"), never ISO
strings or Excel serial numbers (PLAN.md 0.4).
"""
from __future__ import annotations

import datetime as dt
import re

_EXCEL_EPOCH = dt.date(1899, 12, 30)
_SPEECH_RE = re.compile(r"^\s*(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})\s*$")


def ordinal(n: int) -> str:
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def to_date(value) -> dt.date:
    """Accepts date, datetime, pandas Timestamp, ISO string, dd-mm-yyyy,
    dd/mm/yyyy, speech text, or an Excel serial number."""
    if value is None:
        raise ValueError("date is empty")
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if hasattr(value, "to_pydatetime"):  # pandas Timestamp
        return value.to_pydatetime().date()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not 20000 < value < 80000:
            raise ValueError(f"not a plausible Excel date serial: {value!r}")
        return _EXCEL_EPOCH + dt.timedelta(days=int(value))
    s = str(value).strip()
    if not s:
        raise ValueError("date is empty")
    if re.fullmatch(r"\d{5}(\.0+)?", s):
        return to_date(float(s))
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return dt.date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", s)
    if m:  # Indian order: day first
        return dt.date(int(m[3]), int(m[2]), int(m[1]))
    m = _SPEECH_RE.match(s)
    if m:
        for fmt in ("%d %B %Y", "%d %b %Y"):
            try:
                return dt.datetime.strptime(f"{m[1]} {m[2]} {m[3]}", fmt).date()
            except ValueError:
                pass
    raise ValueError(f"unrecognised date: {value!r}")


_MONTHS = ("january february march april may june july august september october november december").split()
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
_DAY_MONTH_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"\b", re.I)
_MONTH_DAY_RE = re.compile(r"\b" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)


def _month(name: str) -> int:
    return next(i for i, m in enumerate(_MONTHS, start=1) if m.startswith(name.lower()[:3]))


def _pick_year(day: int, month: int, near: dt.date, future: bool) -> dt.date | None:
    cands = []
    for y in (near.year - 1, near.year, near.year + 1):
        try:
            cands.append(dt.date(y, month, day))
        except ValueError:
            pass
    if future:
        cands = [d for d in cands if d >= near] or cands
        return min(cands, key=lambda d: abs((d - near).days)) if cands else None
    return min(cands, key=lambda d: abs((d - near).days)) if cands else None


def to_date_near(value, near: dt.date, future: bool = False) -> dt.date:
    """Like to_date, but also reads a day and month with no year ("5th December",
    "December 20th"): the year is the one nearest `near` (with future=True,
    the nearest on or after it)."""
    try:
        return to_date(value)
    except ValueError:
        pass
    s = str(value).strip()
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON, s, re.I)
    if m:
        d = _pick_year(int(m[1]), _month(m[2]), near, future)
    else:
        m = re.fullmatch(_MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?", s, re.I)
        d = _pick_year(int(m[2]), _month(m[1]), near, future) if m else None
    if d is None:
        raise ValueError(f"unrecognised date: {value!r}")
    return d


def date_in_text(text: str, near: dt.date) -> dt.date | None:
    """The last day-and-month written in free text ("... pay by December 20th"),
    on or after `near`. None when the text names no date."""
    found = [(m.start(), int(m[1]), _month(m[2])) for m in _DAY_MONTH_RE.finditer(text or "")]
    found += [(m.start(), int(m[2]), _month(m[1])) for m in _MONTH_DAY_RE.finditer(text or "")]
    for _, day, month in sorted(found, reverse=True):
        d = _pick_year(day, month, near, future=True)
        if d is not None:
            return d
    return None


def speech_date(value, with_year: bool = True) -> str:
    """13th December 2026 (or 13th December with with_year=False)."""
    d = to_date(value)
    text = f"{ordinal(d.day)} {d:%B}"
    return f"{text} {d.year}" if with_year else text


def speech_date_list(values) -> str:
    """['2026-12-08', '2026-12-11'] -> '8th December and 11th December'.
    Empty -> '-' (the column must never be blank)."""
    ds = [to_date(v) for v in values]
    if not ds:
        return "-"
    parts = [speech_date(d, with_year=False) for d in ds]
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def is_speech_date(text: str) -> bool:
    m = _SPEECH_RE.match(str(text))
    if not m:
        return False
    try:
        return speech_date(to_date(text)) == str(text).strip()
    except ValueError:
        return False
