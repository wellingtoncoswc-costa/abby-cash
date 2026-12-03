from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class RecurringItem(Base):
    """Conta a pagar (`expense`) ou a receber (`income`), avulsa ou recorrente. É só um controle:
    marcar como pago (`RecurringCheck`) nunca cria lançamento."""

    __tablename__ = "recurring_items"
    __table_args__ = (
        CheckConstraint("type IN ('expense', 'income')", name="ck_recurring_items_type"),
        CheckConstraint("amount_cents > 0", name="ck_recurring_items_amount_positive"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    space_id: Mapped[UUID] = mapped_column(ForeignKey("spaces.id"), index=True)
    type: Mapped[str] = mapped_column(String(8))
    description: Mapped[str] = mapped_column(String(200))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    # legado: some na migração B; já não é preenchida
    account_id: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"), index=True)
    category_id: Mapped[UUID | None] = mapped_column(ForeignKey("categories.id"))
    rule: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # None = ocorrência única
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    responsible_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RecurringPosting(Base):
    """Legado (lançamento automático); removido na migração B."""

    __tablename__ = "recurring_postings"

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), primary_key=True
    )
    due_on: Mapped[date] = mapped_column(Date, primary_key=True)
    transaction_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL")
    )


class RecurringCheck(Base):
    """Ocorrência marcada como paga/recebida. Linha existe = feito; apagar = desmarcar."""

    __tablename__ = "recurring_checks"
    __table_args__ = (
        CheckConstraint("paid_amount_cents > 0", name="ck_recurring_checks_amount_positive"),
    )

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), primary_key=True
    )
    due_on: Mapped[date] = mapped_column(Date, primary_key=True)
    paid_amount_cents: Mapped[int] = mapped_column(BigInteger)
    paid_on: Mapped[date] = mapped_column(Date)
    checked_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RecurringReminderSent(Base):
    """Idempotência dos lembretes do checklist: um aviso por item, data, usuário e tipo."""

    __tablename__ = "recurring_reminders_sent"

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), primary_key=True
    )
    due_on: Mapped[date] = mapped_column(Date, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # day_before | due | overdue
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
