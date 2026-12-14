"""Call scripts on the dashboard: upload a document per call type, keep every
version, and mark where it stands (Draft -> Sent to Vastu -> Approved by Vastu).

The dashboard never changes a bot in Sarvam from here: a script is a document
the team keeps and shares. Each report records the script version that was live
(the newest approved one, else the newest one).
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import models as m
from app.db.session import audit
from app.runs import PlainError, save_file

# key, plain name, bots whose calls use this script
SCRIPT_TYPES = [
    ("predue", "Pre-Due reminder", ["predue", "legacy_predue"]),
    ("overdue_predue", "Pre-Due for overdue customers", ["dpd_prebounce"]),
    ("risk_x_a", "Risk-X A: before re-presentation", ["prerep_1a"]),
    ("risk_x_b", "Risk-X B: after re-presentation, and overdue reminder", ["postrep_1b", "legacy_bucketx"]),
    ("risk_x_c", "Risk-X C: charges awareness", ["charges_1c"]),
    ("legal", "Legal and field visit warnings", ["dpd_overdue"]),
    ("promise", "Payment promise follow-up", ["ptp_followup"]),
    ("common", "Lines used in every call", []),
]
STATUSES = {"draft": "Draft", "sent": "Sent to Vastu", "approved": "Approved by Vastu"}
ALLOWED = (".pdf", ".docx", ".doc", ".txt", ".md", ".xlsx", ".odt")
MAX_BYTES = 20 * 1024 * 1024


def type_name(key: str) -> str:
    return next((n for k, n, _ in SCRIPT_TYPES if k == key), key)


def upload(s: Session, call_type: str, filename: str, data: bytes, note: str, user: str) -> m.Script:
    if call_type not in {k for k, _, _ in SCRIPT_TYPES}:
        raise PlainError("Please pick which call this script is for.")
    if not data:
        raise PlainError("Please choose a script file to upload.")
    if not filename.lower().endswith(ALLOWED):
        raise PlainError("Scripts can be PDF, Word, text or Excel files.")
    if len(data) > MAX_BYTES:
        raise PlainError("This file is larger than 20 MB.")
    f = save_file(s, "script", filename, data, user)
    last = s.scalar(select(m.Script.version).where(m.Script.call_type == call_type)
                    .order_by(m.Script.version.desc()).limit(1)) or 0
    sc = m.Script(call_type=call_type, version=last + 1, file_id=f.id, status="draft", note=note.strip(),
                  uploaded_by=user)
    s.add(sc)
    s.flush()
    audit(s, user, "operator", "script_uploaded", call_type=call_type, version=sc.version, file=f.sha256[:12])
    return sc


def set_status(s: Session, script_id: int, status: str, user: str) -> m.Script:
    sc = s.get(m.Script, script_id)
    if sc is None or status not in STATUSES:
        raise PlainError("That script was not found.")
    sc.status, sc.status_by, sc.status_at = status, user, dt.datetime.now()
    audit(s, user, "operator", "script_status", call_type=sc.call_type, version=sc.version, status=status)
    return sc


def versions(s: Session, call_type: str) -> list[m.Script]:
    return list(s.scalars(select(m.Script).where(m.Script.call_type == call_type)
                          .order_by(m.Script.version.desc())))


def live_script(s: Session, bot: str) -> Optional[m.Script]:
    """The script a bot's calls use today: newest approved, else newest."""
    types = [k for k, _, bots in SCRIPT_TYPES if bot in bots]
    if not types:
        return None
    rows = list(s.scalars(select(m.Script).where(m.Script.call_type.in_(types))
                          .order_by(m.Script.version.desc())))
    return next((r for r in rows if r.status == "approved"), rows[0] if rows else None)
