"""Engine/session setup and the few repository helpers Phase 1 needs."""
from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app import config
from app.db import models as m

ROOT = Path(__file__).resolve().parent.parent.parent


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    (ROOT / "out").mkdir(exist_ok=True)
    return f"sqlite:///{(ROOT / 'out' / 'dev.db').as_posix()}"


def make_engine(url: str | None = None):
    return create_engine(url or database_url(), future=True)


_engine = None
_Session = None


def get_sessionmaker():
    global _engine, _Session
    if _Session is None:
        _engine = make_engine()
        _Session = sessionmaker(_engine, expire_on_commit=False)
    return _Session


@contextmanager
def session_scope():
    s = get_sessionmaker()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def sync_registry(s: Session) -> None:
    """Load bots.yaml and nudges.yaml into the tables. Config is the source of
    truth for bots; nudge approval status in the DB is never overwritten."""
    for key, b in config.bots()["bots"].items():
        row = s.get(m.Bot, key) or m.Bot(key=key)
        row.stage_label = b["stage_label"]
        row.agent_id = b["agent_id"]
        row.agent_name = b["agent_name"]
        row.committed_version = b["committed_version"]
        row.cohort_config = b["cohort_config"]
        row.required_columns = config.required_sources(key)
        row.nudge_ids = b["nudge_ids"]
        row.retries = b["retries"]
        row.active = b["active"]
        s.add(row)
    for n in config.nudges():
        if s.get(m.Nudge, n["id"]) is None:
            s.add(m.Nudge(id=n["id"], stage=n["stage"], script=n["script"], status=n["status"],
                          compliance=bool(n.get("compliance"))))


def audit(s: Session, user: str, role: str, action: str, **detail) -> None:
    s.add(m.AuditLog(user=user, role=role, action=action, detail=detail))


def header_fingerprint(headers) -> str:
    return hashlib.sha256("|".join(sorted(str(h).strip().lower() for h in headers)).encode()).hexdigest()


def saved_mapping(s: Session, target: str, headers) -> dict | None:
    row = s.scalar(select(m.HeaderMapping).where(m.HeaderMapping.target == target,
                                                 m.HeaderMapping.fingerprint == header_fingerprint(headers)))
    return dict(row.mapping) if row else None


def save_mapping(s: Session, target: str, headers, mapping: dict, user: str, template_name: str = "") -> None:
    fp = header_fingerprint(headers)
    row = s.scalar(select(m.HeaderMapping).where(m.HeaderMapping.target == target,
                                                 m.HeaderMapping.fingerprint == fp))
    if row is None:
        row = m.HeaderMapping(target=target, fingerprint=fp, saved_by=user,
                              template_name=template_name or f"{target} template")
        s.add(row)
    row.mapping = mapping
    row.saved_by = user
    audit(s, user, "operator", "header_mapping_saved", target=target, fingerprint=fp, mapping=mapping)
