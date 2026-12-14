"""Campaigns started from the dashboard; test report runs kept out of the ledger

Revision ID: e5a2c7d4b9f1
Revises: d3f1a9c0e7b2
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "e5a2c7d4b9f1"
down_revision = "d3f1a9c0e7b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("report_runs") as b:
        b.add_column(sa.Column("is_test", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "campaign_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bot", sa.String(32), nullable=False),
        sa.Column("call_date", sa.Date(), nullable=False),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("source_file_id", sa.Integer(), sa.ForeignKey("stored_files.id"), nullable=False),
        sa.Column("cohort_file_id", sa.Integer(), sa.ForeignKey("stored_files.id"), nullable=False),
        sa.Column("customers", sa.Integer(), nullable=False),
        sa.Column("app_id", sa.String(64), nullable=False),
        sa.Column("app_version", sa.Integer(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("sarvam_campaign_id", sa.String(64)),
        sa.Column("sarvam_cohort_id", sa.String(64)),
        sa.Column("sarvam_status", sa.String(16)),
        sa.Column("start_at", sa.DateTime()),
        sa.Column("end_at", sa.DateTime()),
        sa.Column("results_at", sa.DateTime()),
        sa.Column("report_run_id", sa.Integer(), sa.ForeignKey("report_runs.id")),
        sa.Column("message", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime()),
    )


def downgrade() -> None:
    op.drop_table("campaign_runs")
    with op.batch_alter_table("report_runs") as b:
        b.drop_column("is_test")
