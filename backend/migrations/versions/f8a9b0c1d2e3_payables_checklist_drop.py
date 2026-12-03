"""payables checklist: drop auto-posting, account and recurrence skips

Revision ID: f8a9b0c1d2e3
Revises: e7f8a9b0c1d2
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f8a9b0c1d2e3"
down_revision: str | Sequence[str] | None = "e7f8a9b0c1d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("recurring_postings")
    op.drop_table("bill_recurrence_skips")
    op.drop_index("ix_recurring_items_account_id", table_name="recurring_items")
    op.drop_column("recurring_items", "account_id")


def downgrade() -> None:
    # ponytail: irreversível de fato (conta de origem e histórico de lançamentos automáticos
    # foram descartados); recria só a estrutura, vazia
    op.add_column(
        "recurring_items", sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.id"))
    )
    op.create_index("ix_recurring_items_account_id", "recurring_items", ["account_id"])
    op.create_table(
        "bill_recurrence_skips",
        sa.Column("space_id", sa.UUID(), nullable=False),
        sa.Column("recurrence_id", sa.UUID(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["space_id"], ["spaces.id"]),
        sa.PrimaryKeyConstraint("space_id", "recurrence_id", "due_on"),
    )
    op.create_table(
        "recurring_postings",
        sa.Column(
            "item_id",
            sa.Uuid(),
            sa.ForeignKey("recurring_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("due_on", sa.Date(), primary_key=True),
        sa.Column(
            "transaction_id", sa.Uuid(), sa.ForeignKey("transactions.id", ondelete="SET NULL")
        ),
    )
