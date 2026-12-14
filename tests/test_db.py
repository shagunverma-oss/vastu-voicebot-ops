"""Database layer on SQLite (Postgres was checked by running the migration)."""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import models as m
from app.db.session import make_engine, save_mapping, saved_mapping, sync_registry


@pytest.fixture
def s():
    eng = make_engine("sqlite://")
    m.Base.metadata.create_all(eng)
    with Session(eng) as session:
        yield session


def test_sync_registry(s):
    sync_registry(s)
    s.commit()
    assert s.scalar(select(m.Bot).where(m.Bot.key == "predue")).retries == 0
    assert len(s.scalars(select(m.Nudge)).all()) == 20


def test_sync_keeps_nudge_approvals(s):
    sync_registry(s)
    s.get(m.Nudge, 1).status = "approved"
    s.commit()
    sync_registry(s)
    s.commit()
    assert s.get(m.Nudge, 1).status == "approved"


def test_header_mapping_round_trip_and_audit(s):
    headers = ["Loanappno", "Mobile Number"]
    assert saved_mapping(s, "predue", headers) is None
    save_mapping(s, "predue", headers, {"Customer contact no.": "Mobile Number"}, user="ops")
    s.commit()
    assert saved_mapping(s, "predue", list(reversed(headers))) == {"Customer contact no.": "Mobile Number"}
    log = s.scalars(select(m.AuditLog)).all()
    assert [a.action for a in log] == ["header_mapping_saved"]
