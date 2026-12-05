"""payables checklist: payment creates a transaction

Revision ID: a0b1c2d3e4f5
Revises: f8a9b0c1d2e3
Create Date: 2026-12-03 17:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a0b1c2d3e4f5"
down_revision: str | Sequence[str] | None = "f8a9b0c1d2e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "recurring_checks",
        sa.Column(
            "transaction_id", sa.Uuid(), sa.ForeignKey("transactions.id", ondelete="SET NULL")
        ),
    )
    op.create_index("ix_recurring_checks_transaction_id", "recurring_checks", ["transaction_id"])


def downgrade() -> None:
    op.drop_index("ix_recurring_checks_transaction_id", table_name="recurring_checks")
    op.drop_column("recurring_checks", "transaction_id")
