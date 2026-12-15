"""Call attempts and campaigns copied from the calling platform, for the Analytics screen

Revision ID: f7c1d2e3a4b5
Revises: e5a2c7d4b9f1
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = "f7c1d2e3a4b5"
down_revision = "e5a2c7d4b9f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_campaigns",
        sa.Column("campaign_id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("app_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("start_at", sa.DateTime(), nullable=True),
        sa.Column("seen_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_platform_campaigns_app_id", "platform_campaigns", ["app_id"])
    op.create_table(
        "call_attempts",
        sa.Column("attempt_id", sa.String(64), primary_key=True),
        sa.Column("app_id", sa.String(64), nullable=False),
        sa.Column("campaign_id", sa.String(64), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("disposition", sa.String(48), nullable=False),
        sa.Column("duration", sa.Float(), nullable=False),
        sa.Column("loan_no", sa.String(64), nullable=False),
    )
    op.create_index("ix_call_attempts_app_id", "call_attempts", ["app_id"])
    op.create_index("ix_call_attempts_campaign_id", "call_attempts", ["campaign_id"])
    op.create_index("ix_call_attempts_started_at", "call_attempts", ["started_at"])
    op.create_table(
        "analytics_sync",
        sa.Column("app_id", sa.String(64), primary_key=True),
        sa.Column("synced_until", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("analytics_sync")
    op.drop_index("ix_call_attempts_started_at", "call_attempts")
    op.drop_index("ix_call_attempts_campaign_id", "call_attempts")
    op.drop_index("ix_call_attempts_app_id", "call_attempts")
    op.drop_table("call_attempts")
    op.drop_index("ix_platform_campaigns_app_id", "platform_campaigns")
    op.drop_table("platform_campaigns")
