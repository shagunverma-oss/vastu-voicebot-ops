"""DPD calendar: oldest unpaid EMI date and the one charges call per loan-month

Revision ID: d3f1a9c0e7b2
Revises: c2507cb0b7fa
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "d3f1a9c0e7b2"
down_revision = "c2507cb0b7fa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("loan_month_state") as b:
        b.add_column(sa.Column("oldest_due", sa.Date(), nullable=True))
        b.add_column(sa.Column("charges_called_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("loan_month_state") as b:
        b.drop_column("charges_called_on")
        b.drop_column("oldest_due")
