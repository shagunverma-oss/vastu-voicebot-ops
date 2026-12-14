"""Client file intake: one validator per file type, driven by config/client_files.yaml.

validate_client_file() maps the client's headers onto canonical field names,
coerces types, and reports problems. It never guesses silently: every fix is
listed as an Issue with severity 'fixed'.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from app import config
from app.calendar.speech import to_date
from app.validation.common import (Issue, is_blank, norm_header, norm_language, norm_money,
                                   norm_phone, read_table, sheet_row)

FILE_TYPES = ("allocation", "bounce", "representation_result", "charges_waiver",
              "dpd_allocation", "presentation_result", "payments")


@dataclass
class ClientFileResult:
    file_type: str
    data: pd.DataFrame                  # canonical columns, coerced values, bad rows dropped
    issues: list[Issue] = field(default_factory=list)
    row_count: int = 0                  # rows in the source file
    sha256: str = ""
    header_map: dict = field(default_factory=dict)   # canonical -> source header

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)


def spec(file_type: str) -> dict:
    types = config.client_files()["file_types"]
    if file_type not in types:
        raise ValueError(f"unknown client file type {file_type!r}; expected one of {FILE_TYPES}")
    return types[file_type]


def map_headers(columns, file_type: str, overrides: Optional[dict] = None) -> tuple[dict, list[str]]:
    """Return ({canonical: source_header}, [unmapped source headers])."""
    s = spec(file_type)
    overrides = overrides or {}
    by_norm = {norm_header(c): c for c in columns}
    mapping = {}
    for canon, f in s["fields"].items():
        if canon in overrides and overrides[canon] in columns:
            mapping[canon] = overrides[canon]
            continue
        for alias in [canon] + list(f["aliases"]):
            if norm_header(alias) in by_norm:
                mapping[canon] = by_norm[norm_header(alias)]
                break
    used = set(mapping.values())
    return mapping, [c for c in columns if c not in used]


def _segment(v) -> str:
    s = re.sub(r"\s+", "", str(v)).lower().replace("to", "-").replace("dpd", "")
    m = re.fullmatch(r"0?(\d+)-(\d+)", s)
    if m:
        lo, hi = int(m[1]), int(m[2])
        if lo in (0, 1) and hi in (29, 30):
            return "1-29"
        if lo in (30, 31) and hi in (59, 60):
            return "30-59"
    raise ValueError(f"segment {v!r} is not 1-29 or 30-59")


def _cycle(v) -> int:
    if not is_blank(v) and re.fullmatch(r"\d{1,2}(\.0+)?", str(v).strip()):
        n = int(float(v))
    else:
        n = to_date(v).day
    if n not in (5, 10):
        raise ValueError(f"cycle day {n} is not 5 or 10")
    return n


def _enum(v, values: dict) -> str:
    s = str(v).strip().lower()
    for canon, words in values.items():
        if s == canon or s in [w.lower() for w in words]:
            return canon
    raise ValueError(f"{v!r} is not one of {sorted(values)}")


def _coerce(v, f: dict):
    t = f.get("type")
    if t == "phone":
        p = norm_phone(v)
        if p is None:
            raise ValueError("phone must be 10 digits")
        return p
    if t == "money":
        return norm_money(v)
    if t == "date":
        return to_date(v)
    if t == "int":
        return int(float(v))
    if t == "cycle":
        return _cycle(v)
    if t == "segment":
        return _segment(v)
    if t == "enum":
        return _enum(v, f["values"])
    return str(v).strip()


def validate_frame(df: pd.DataFrame, file_type: str, overrides: Optional[dict] = None) -> ClientFileResult:
    s = spec(file_type)
    mapping, unmapped = map_headers(list(df.columns), file_type, overrides)
    res = ClientFileResult(file_type, pd.DataFrame(), row_count=len(df), header_map=mapping)

    for h in unmapped:
        res.issues.append(Issue("warning", "unmapped_header", f"column {h!r} is not used", column=str(h)))
    missing = [c for c, f in s["fields"].items() if f.get("required") and c not in mapping]
    for c in missing:
        res.issues.append(Issue("error", "missing_column",
                                f"required column {c!r} not found (accepted: {s['fields'][c]['aliases']})",
                                column=c))
    if missing:
        return res

    out, bad_rows = [], set()
    for i, raw in enumerate(df.to_dict("records")):
        row = {}
        for canon, src in mapping.items():
            f = s["fields"][canon]
            v = raw.get(src)
            if is_blank(v):
                if f.get("required"):
                    res.issues.append(Issue("error", "blank_value", f"{canon} is blank",
                                            row=sheet_row(i), column=src))
                    bad_rows.add(i)
                row[canon] = None
                continue
            try:
                row[canon] = _coerce(v, f)
            except (ValueError, TypeError) as e:
                res.issues.append(Issue("error", "bad_value", str(e), row=sheet_row(i), column=src,
                                        value=str(v)))
                bad_rows.add(i)
                continue
            if canon == "language":
                fixed = norm_language(v)
                if fixed != str(v).strip():
                    res.issues.append(Issue("fixed", "language", f"{v} -> {fixed}", row=sheet_row(i),
                                            column=src, value=str(v)))
                row[canon] = fixed
        if i not in bad_rows:
            row["_row"] = sheet_row(i)
            out.append(row)

    data = pd.DataFrame(out, columns=list(mapping) + ["_row"])
    if s.get("key") and not data.empty:
        dup = data[data.duplicated(s["key"], keep=False)]
        for key, grp in dup.groupby(s["key"]):
            res.issues.append(Issue("error", "duplicate_loan",
                                    f"{s['key']} {key} appears {len(grp)} times (rows {list(grp['_row'])})",
                                    column=mapping.get(s["key"]), value=str(key)))
    res.data = data
    return res


def validate_client_file(path_or_bytes, file_type: str, filename: str = "",
                         overrides: Optional[dict] = None) -> ClientFileResult:
    s = spec(file_type)
    raw = path_or_bytes if isinstance(path_or_bytes, bytes) else open(path_or_bytes, "rb").read()
    df = read_table(raw, filename or str(path_or_bytes), s.get("password_env"), s.get("sheet_prefix"))
    res = validate_frame(df, file_type, overrides)
    res.sha256 = hashlib.sha256(raw).hexdigest()
    return res
