"""Database tables (PLAN.md section 2). Portable types only, so the same models
run on Postgres (Docker) and SQLite (tests, local dev without Docker).

Phase 1 writes: bots, nudges, client_files, loans, loan_month_state,
ptp_ledger, uploads, upload_rows, dnc_list, header_mappings, audit_log.
The rest are created now and filled from Phase 2 on.
"""
from __future__ import annotations

import datetime as dt
from typing import Optional

from sqlalchemy import (JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text,
                        UniqueConstraint, func)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _now():
    return mapped_column(DateTime, server_default=func.now(), nullable=False)


class Bot(Base):
    __tablename__ = "bots"
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    stage_label: Mapped[str] = mapped_column(String(64))
    agent_id: Mapped[str] = mapped_column(String(64), unique=True)
    agent_name: Mapped[str] = mapped_column(String(128))
    committed_version: Mapped[Optional[str]] = mapped_column(String(64))
    cohort_config: Mapped[str] = mapped_column(String(64))
    required_columns: Mapped[list] = mapped_column(JSON)
    nudge_ids: Mapped[list] = mapped_column(JSON)
    retries: Mapped[Optional[int]] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Nudge(Base):
    __tablename__ = "nudges"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stage: Mapped[str] = mapped_column(String(128))
    script: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/approved/change_needed
    compliance: Mapped[bool] = mapped_column(Boolean, default=False)
    approved_by: Mapped[Optional[str]] = mapped_column(String(64))
    approved_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)
    version: Mapped[int] = mapped_column(Integer, default=1)


class ClientFileRecord(Base):
    __tablename__ = "client_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_type: Mapped[str] = mapped_column(String(32))
    month: Mapped[str] = mapped_column(String(7))            # 2027-01
    cycle: Mapped[Optional[int]] = mapped_column(Integer)
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    row_count: Mapped[int] = mapped_column(Integer)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    header_map: Mapped[dict] = mapped_column(JSON, default=dict)
    received_at: Mapped[dt.datetime] = _now()
    received_by: Mapped[str] = mapped_column(String(64))


class LoanRecord(Base):
    __tablename__ = "loans"
    loan_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(16))
    alt_phones: Mapped[list] = mapped_column(JSON, default=list)
    language: Mapped[Optional[str]] = mapped_column(String(32))
    state: Mapped[Optional[str]] = mapped_column(String(64))
    cycle: Mapped[int] = mapped_column(Integer)
    emi_amount: Mapped[float] = mapped_column(Float)


class LoanMonthStateRecord(Base):
    __tablename__ = "loan_month_state"
    __table_args__ = (UniqueConstraint("loan_no", "month"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    loan_no: Mapped[str] = mapped_column(ForeignKey("loans.loan_no"), index=True)
    month: Mapped[str] = mapped_column(String(7))
    bucket: Mapped[Optional[str]] = mapped_column(String(8))
    overdue_emis: Mapped[Optional[int]] = mapped_column(Integer)
    total_overdue: Mapped[Optional[float]] = mapped_column(Float)
    total_charges: Mapped[Optional[float]] = mapped_column(Float)
    waiver_amount: Mapped[Optional[float]] = mapped_column(Float)
    bounced_on_due: Mapped[Optional[bool]] = mapped_column(Boolean)
    bounced_on_represent: Mapped[Optional[bool]] = mapped_column(Boolean)
    cycle_status: Mapped[Optional[str]] = mapped_column(String(16))
    cycle_status_known_on: Mapped[Optional[dt.date]] = mapped_column(Date)
    paid_on: Mapped[Optional[dt.date]] = mapped_column(Date)
    dnc_on: Mapped[Optional[dt.date]] = mapped_column(Date)
    thanked_on: Mapped[Optional[dt.date]] = mapped_column(Date)
    oldest_due: Mapped[Optional[dt.date]] = mapped_column(Date)          # DPD counts from it
    charges_called_on: Mapped[Optional[dt.date]] = mapped_column(Date)   # the one Risk-X C call
    current_stage: Mapped[Optional[str]] = mapped_column(String(32))


class PtpLedger(Base):
    __tablename__ = "ptp_ledger"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    loan_no: Mapped[str] = mapped_column(ForeignKey("loans.loan_no"), index=True)
    month: Mapped[str] = mapped_column(String(7), index=True)
    call_id: Mapped[str] = mapped_column(String(64), default="")
    call_date: Mapped[dt.date] = mapped_column(Date)
    bot: Mapped[str] = mapped_column(String(32))
    ptp_date: Mapped[dt.date] = mapped_column(Date)
    kept: Mapped[bool] = mapped_column(Boolean, default=False)


class Upload(Base):
    __tablename__ = "uploads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot: Mapped[str] = mapped_column(ForeignKey("bots.key"))
    call_date: Mapped[dt.date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(16), default="draft")   # draft/validated/approved/launched
    row_count: Mapped[int] = mapped_column(Integer)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    filename: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[dt.datetime] = _now()
    created_by: Mapped[str] = mapped_column(String(64))


class UploadRow(Base):
    __tablename__ = "upload_rows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("uploads.id"), index=True)
    loan_no: Mapped[str] = mapped_column(String(32), index=True)
    values: Mapped[dict] = mapped_column(JSON)
    stage_reason: Mapped[Optional[str]] = mapped_column(String(128))


class Campaign(Base):
    __tablename__ = "campaigns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("uploads.id"))
    sarvam_campaign_id: Mapped[Optional[str]] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    approved_by: Mapped[Optional[str]] = mapped_column(String(64))
    approved_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)
    ended_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)


class Call(Base):
    __tablename__ = "calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[Optional[int]] = mapped_column(ForeignKey("campaigns.id"))
    sarvam_call_id: Mapped[Optional[str]] = mapped_column(String(64), unique=True)
    loan_no: Mapped[str] = mapped_column(String(32), index=True)
    bot: Mapped[str] = mapped_column(String(32))
    called_at: Mapped[dt.datetime] = mapped_column(DateTime)
    connected: Mapped[bool] = mapped_column(Boolean, default=False)
    disposition: Mapped[Optional[str]] = mapped_column(String(48))
    flags: Mapped[dict] = mapped_column(JSON, default=dict)
    agent_variables: Mapped[dict] = mapped_column(JSON, default=dict)


class LoanOutcome(Base):
    __tablename__ = "loan_outcomes"
    __table_args__ = (UniqueConstraint("loan_no", "call_date", "bot"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    loan_no: Mapped[str] = mapped_column(String(32), index=True)
    call_date: Mapped[dt.date] = mapped_column(Date)
    bot: Mapped[str] = mapped_column(String(32))
    best_disposition: Mapped[str] = mapped_column(String(48))
    call_id: Mapped[Optional[int]] = mapped_column(ForeignKey("calls.id"))
    override_source: Mapped[Optional[str]] = mapped_column(String(32))   # na_overrides


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    bot: Mapped[Optional[str]] = mapped_column(String(32))
    report_date: Mapped[dt.date] = mapped_column(Date)
    filename: Mapped[str] = mapped_column(String(255))
    sent_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)
    sent_by: Mapped[Optional[str]] = mapped_column(String(64))


class DncEntry(Base):
    __tablename__ = "dnc_list"
    loan_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    reason: Mapped[str] = mapped_column(String(64))
    since: Mapped[dt.date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(64))


class Followup(Base):
    __tablename__ = "followups"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))     # field_pickup/waiver_request/callback/dnc
    loan_no: Mapped[str] = mapped_column(String(32), index=True)
    call_id: Mapped[Optional[int]] = mapped_column(ForeignKey("calls.id"))
    created_on: Mapped[dt.date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="open")


class HeaderMapping(Base):
    """Saved header mapping per client template (upload or client-file)."""
    __tablename__ = "header_mappings"
    __table_args__ = (UniqueConstraint("target", "fingerprint"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target: Mapped[str] = mapped_column(String(48))         # bot key or client file type
    fingerprint: Mapped[str] = mapped_column(String(64))    # hash of the source header set
    template_name: Mapped[str] = mapped_column(String(128))
    mapping: Mapped[dict] = mapped_column(JSON)              # canonical -> source header
    saved_by: Mapped[str] = mapped_column(String(64))
    saved_at: Mapped[dt.datetime] = _now()


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[dt.datetime] = _now()
    user: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


# ---- Phase 2 (revised): the simple main screen and the Scripts page ----

class StoredFile(Base):
    """A file someone uploaded or the dashboard made. Bytes live on disk under
    FILES_DIR (out/files locally, a volume in Docker), named by sha256."""
    __tablename__ = "stored_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))             # call_list / results / report / script
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = _now()
    created_by: Mapped[str] = mapped_column(String(64))


class ReportRun(Base):
    """One EOD report as the operator sees it: a call type, one or more call
    days, each with the call list sent and the Sarvam results file."""
    __tablename__ = "report_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="waiting")   # waiting / ready
    report_file_id: Mapped[Optional[int]] = mapped_column(ForeignKey("stored_files.id"))
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    notes: Mapped[list] = mapped_column(JSON, default=list)          # plain-words warnings
    script_id: Mapped[Optional[int]] = mapped_column(ForeignKey("scripts.id"))
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)      # test campaign: never in the ledger
    created_at: Mapped[dt.datetime] = _now()
    created_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)


class ReportDay(Base):
    __tablename__ = "report_days"
    __table_args__ = (UniqueConstraint("run_id", "call_date"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("report_runs.id"), index=True)
    call_date: Mapped[dt.date] = mapped_column(Date)
    call_list_file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"))
    results_file_id: Mapped[Optional[int]] = mapped_column(ForeignKey("stored_files.id"))
    loans: Mapped[int] = mapped_column(Integer, default=0)
    calls: Mapped[int] = mapped_column(Integer, default=0)


class Script(Base):
    """A call script document, versioned per call type."""
    __tablename__ = "scripts"
    __table_args__ = (UniqueConstraint("call_type", "version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    call_type: Mapped[str] = mapped_column(String(32), index=True)
    version: Mapped[int] = mapped_column(Integer)
    file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"))
    status: Mapped[str] = mapped_column(String(16), default="draft")    # draft / sent / approved
    note: Mapped[str] = mapped_column(Text, default="")
    uploaded_by: Mapped[str] = mapped_column(String(64))
    uploaded_at: Mapped[dt.datetime] = _now()
    status_by: Mapped[Optional[str]] = mapped_column(String(64))
    status_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)


class CampaignRun(Base):
    """A Sarvam campaign started from the dashboard, and where it stands."""
    __tablename__ = "campaign_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot: Mapped[str] = mapped_column(String(32))
    call_date: Mapped[dt.date] = mapped_column(Date)
    mode: Mapped[str] = mapped_column(String(8))                        # test / live
    source_file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"))   # the raw list from Vastu
    cohort_file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"))   # exactly what was sent
    customers: Mapped[int] = mapped_column(Integer)
    app_id: Mapped[str] = mapped_column(String(64))
    app_version: Mapped[int] = mapped_column(Integer)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    name: Mapped[str] = mapped_column(String(64))
    # starting / scheduled / calling / finishing / report_ready / failed
    status: Mapped[str] = mapped_column(String(16), default="starting")
    sarvam_campaign_id: Mapped[Optional[str]] = mapped_column(String(64))
    sarvam_cohort_id: Mapped[Optional[str]] = mapped_column(String(64))
    sarvam_status: Mapped[Optional[str]] = mapped_column(String(16))
    start_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)   # IST, naive
    end_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)
    results_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)  # when to fetch results
    report_run_id: Mapped[Optional[int]] = mapped_column(ForeignKey("report_runs.id"))
    message: Mapped[Optional[str]] = mapped_column(Text)               # plain words for the screen
    created_at: Mapped[dt.datetime] = _now()
    created_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)


class PlatformCampaign(Base):
    """A campaign as the calling platform lists it (any campaign, not only ours)."""
    __tablename__ = "platform_campaigns"
    campaign_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    app_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(24))                     # scheduled / running / ended / ...
    start_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime)   # IST, naive
    seen_at: Mapped[dt.datetime] = mapped_column(DateTime)


class CallAttempt(Base):
    """One dialled call attempt, copied from the platform for the Analytics screen."""
    __tablename__ = "call_attempts"
    attempt_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    app_id: Mapped[str] = mapped_column(String(64), index=True)
    campaign_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    started_at: Mapped[dt.datetime] = mapped_column(DateTime, index=True)   # IST, naive
    status: Mapped[str] = mapped_column(String(16))                     # connected / no_answer / busy / failed
    disposition: Mapped[str] = mapped_column(String(48), default="")
    duration: Mapped[float] = mapped_column(Float, default=0)
    loan_no: Mapped[str] = mapped_column(String(64), default="")


class AnalyticsSync(Base):
    """How far each agent's call attempts have been copied."""
    __tablename__ = "analytics_sync"
    app_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    synced_until: Mapped[dt.datetime] = mapped_column(DateTime)         # IST, naive
