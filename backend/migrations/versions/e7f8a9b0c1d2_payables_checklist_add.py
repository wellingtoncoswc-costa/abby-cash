"""payables checklist: checks, reminders, optional rule/account, responsible

Revision ID: e7f8a9b0c1d2
Revises: a9b0c1d2e3f4
Create Date: 2026-12-03 11:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e7f8a9b0c1d2"
down_revision: str | Sequence[str] | None = "a9b0c1d2e3f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("recurring_items", "account_id", existing_type=sa.Uuid(), nullable=True)
    op.alter_column("recurring_items", "rule", existing_type=postgresql.JSONB(), nullable=True)
    op.add_column(
        "recurring_items",
        sa.Column("responsible_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.create_table(
        "recurring_checks",
        sa.Column(
            "item_id",
            sa.Uuid(),
            sa.ForeignKey("recurring_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("due_on", sa.Date(), primary_key=True),
        sa.Column("paid_amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("checked_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("paid_amount_cents > 0", name="ck_recurring_checks_amount_positive"),
    )
    op.create_table(
        "recurring_reminders_sent",
        sa.Column(
            "item_id",
            sa.Uuid(),
            sa.ForeignKey("recurring_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("due_on", sa.Date(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("recurring_reminders_sent")
    op.drop_table("recurring_checks")
    op.drop_column("recurring_items", "responsible_user_id")
    op.execute("DELETE FROM recurring_items WHERE rule IS NULL OR account_id IS NULL")
    op.alter_column("recurring_items", "rule", existing_type=postgresql.JSONB(), nullable=False)
    op.alter_column("recurring_items", "account_id", existing_type=sa.Uuid(), nullable=False)
