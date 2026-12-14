"""Shared bits for the client-file and upload validators."""
from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

import pandas as pd

from app import config


@dataclass
class Issue:
    severity: str          # error | warning | fixed
    code: str
    message: str
    row: Optional[int] = None      # spreadsheet row number (header = row 1)
    column: Optional[str] = None
    value: Optional[str] = None

    def as_dict(self) -> dict:
        return asdict(self)


def sheet_row(index: int) -> int:
    """DataFrame position -> spreadsheet row number (header is row 1)."""
    return index + 2


def norm_header(h) -> str:
    return re.sub(r"\s+", "", str(h)).lower()


def is_blank(v) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and pd.isna(v):
        return True
    return str(v).strip() in ("", "nan", "NaT", "None")


def norm_phone(v) -> Optional[str]:
    """Return a 10-digit phone or None. Strips +91 / 91 / leading 0 and
    Excel float artefacts like 9876543210.0."""
    if is_blank(v):
        return None
    s = str(v).strip()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".")[0]
    digits = re.sub(r"\D", "", s)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def norm_language(v) -> Optional[str]:
    if is_blank(v):
        return None
    s = str(v).strip()
    return config.language_map().get(s.lower(), s)


def norm_money(v) -> Optional[float]:
    if is_blank(v):
        return None
    s = re.sub(r"[,\s]|Rs\.?|INR", "", str(v), flags=re.I)
    return float(s)


def money_text(v) -> str:
    """5083.0 -> '5083', 5083.5 -> '5083.50'. Never blank: callers check first."""
    f = float(v)
    return str(int(f)) if f == int(f) else f"{f:.2f}"


_UPI = re.compile(r"\b[\w.\-]{2,}@(?:ok)?[a-z]{2,}\b", re.I)
_URL = re.compile(r"https?://|www\.|\bbit\.ly/|\bupi://", re.I)


def looks_like_payment_detail(v) -> bool:
    """Hard rule: no payment links or UPI IDs in uploads or reports."""
    if is_blank(v):
        return False
    s = str(v)
    return bool(_URL.search(s) or _UPI.search(s))


def read_table(path_or_bytes, filename: str = "", password_env: Optional[str] = None,
               sheet_prefix: Optional[str] = None, password: Optional[str] = None) -> pd.DataFrame:
    """Read CSV or xlsx (encrypted xlsx supported) into a DataFrame of strings/objects."""
    if isinstance(path_or_bytes, (str, Path)):
        filename = filename or str(path_or_bytes)
        data = Path(path_or_bytes).read_bytes()
    else:
        data = path_or_bytes
    name = filename.lower()
    if name.endswith(".csv"):
        return pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, encoding="utf-8-sig")
    buf = io.BytesIO(data)
    if _is_encrypted(data):
        import msoffcrypto
        pw = password or (os.environ.get(password_env or "") if password_env else None)
        if not pw:
            raise ValueError(f"file is encrypted: set the {password_env or 'password'} environment variable")
        office = msoffcrypto.OfficeFile(buf)
        office.load_key(password=pw)
        out = io.BytesIO()
        office.decrypt(out)
        buf = out
    xl = pd.ExcelFile(buf)
    sheet = xl.sheet_names[0]
    if sheet_prefix:
        sheet = next((s for s in xl.sheet_names if s.lower().startswith(sheet_prefix.lower())), sheet)
    return xl.parse(sheet, dtype=object)


def unlock(data: bytes, password: str) -> bytes:
    """Remove the password from an Excel file (in memory). Raises ValueError if it is wrong."""
    import msoffcrypto
    try:
        office = msoffcrypto.OfficeFile(io.BytesIO(data))
        office.load_key(password=password)
        out = io.BytesIO()
        office.decrypt(out)
    except Exception as e:
        raise ValueError("wrong password") from e
    return out.getvalue()


def is_locked(data: bytes) -> bool:
    return _is_encrypted(data)


def _is_encrypted(data: bytes) -> bool:
    # Encrypted OOXML files are OLE compound documents, not zip files.
    return data[:8] == bytes.fromhex("D0CF11E0A1B11AE1")
