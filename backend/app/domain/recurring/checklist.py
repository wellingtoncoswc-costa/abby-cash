from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.audit import audit
from app.domain.errors import DomainError
from app.domain.loans.models import Loan
from app.domain.loans.service import list_installments
from app.domain.recurring.models import RecurringCheck, RecurringItem
from app.domain.recurring.service import occurrences, visible_item
from app.domain.spaces.access import require_member
from app.domain.transactions.models import Transaction
from app.domain.transactions.service import create_transaction, delete_transaction


@dataclass(frozen=True)
class Occ:
    """Uma data de um item ainda sem marcação."""

    item_id: UUID
    space_id: UUID
    type: str
    description: str
    due_on: date
    amount_cents: int
    responsible_user_id: UUID | None


async def _checks(
    session: AsyncSession, item_ids: list[UUID], start: date, end: date
) -> dict[tuple[UUID, date], RecurringCheck]:
    rows = await session.scalars(
        select(RecurringCheck).where(
            RecurringCheck.item_id.in_(item_ids), RecurringCheck.due_on.between(start, end)
        )
    )
    return {(c.item_id, c.due_on): c for c in rows}


async def checklist(
    session: AsyncSession, *, viewer_id: UUID, space_id: UUID, month: date, today: date
) -> dict[str, Any]:
    """Checklist do mês, separado em a pagar (`expense`) e a receber (`income`), com totais."""
    await require_member(session, viewer_id, space_id)
    start = month.replace(day=1)
    end = start.replace(day=monthrange(start.year, start.month)[1])
    items = list(
        await session.scalars(
            select(RecurringItem).where(
                RecurringItem.space_id == space_id, RecurringItem.active.is_(True)
            )
        )
    )
    checks = await _checks(session, [i.id for i in items], start, end)
    out: dict[str, Any] = {
        t: {
            "items": [],
            "totals": {"expected_cents": 0, "paid_cents": 0, "remaining_cents": 0,
                       "count": 0, "paid_count": 0},
        }
        for t in ("expense", "income")
    }  # fmt: skip
    for i in items:
        sec = out[i.type]
        for d in occurrences(i, start, end):
            c = checks.get((i.id, d))
            tot = sec["totals"]
            tot["expected_cents"] += i.amount_cents
            tot["count"] += 1
            if c is not None:
                tot["paid_cents"] += c.paid_amount_cents
                tot["paid_count"] += 1
            else:
                tot["remaining_cents"] += i.amount_cents
            sec["items"].append({
                "item_id": i.id, "description": i.description, "category_id": i.category_id,
                "due_on": d, "amount_cents": i.amount_cents,
                "paid_amount_cents": c.paid_amount_cents if c else None,
                "paid_on": c.paid_on if c else None,
                "status": "paid" if c else "overdue" if d < today else "pending",
                "kind": "item", "bill_id": None, "loan_kind": None,
            })  # fmt: skip
    await _add_loan_installments(session, out["expense"], space_id, start, end, today)
    for sec in out.values():
        sec["items"].sort(key=lambda r: (r["due_on"], r["description"].lower()))
    return {"month": start, **out}


async def _add_loan_installments(
    session: AsyncSession,
    sec: dict[str, Any],
    space_id: UUID,
    start: date,
    end: date,
    today: date,
) -> None:
    """Parcelas de financiamento/consórcio do mês entram sozinhas (inclusive as ainda não
    geradas). Pagam pelo fluxo de sempre (conta de origem + lançamento); aqui só aparecem."""
    loans = await session.scalars(
        select(Loan).where(Loan.space_id == space_id, Loan.canceled_at.is_(None))
    )
    due = [
        (loan, inst)
        for loan in loans
        for inst in await list_installments(session, loan)
        if start <= inst.due_on <= end
    ]
    bill_ids = [i.bill_id for _, i in due if i.bill_id is not None]
    paid: dict[UUID, tuple[int, date]] = {}
    if bill_ids:
        rows = await session.execute(
            select(
                Transaction.bill_id, func.sum(Transaction.amount_cents),
                func.max(Transaction.occurred_on),
            )
            .where(Transaction.bill_id.in_(bill_ids))
            .group_by(Transaction.bill_id)
        )  # fmt: skip
        paid = {bid: (int(total), on) for bid, total, on in rows.all() if bid is not None}
    tot = sec["totals"]
    for loan, inst in due:
        got, on = paid.get(inst.bill_id, (0, None)) if inst.bill_id else (0, None)
        if inst.state == "paid_history":
            got = inst.amount_cents  # baixa histórica: paga antes do cadastro, sem lançamento
        done = inst.state != "open"
        tot["expected_cents"] += inst.amount_cents
        tot["count"] += 1
        tot["paid_cents"] += got
        tot["remaining_cents"] += max(0, inst.amount_cents - got)
        tot["paid_count"] += done
        sec["items"].append({
            "item_id": None,
            "description": f"{loan.name} ({inst.number}/{loan.installments_total})",
            "category_id": loan.category_id, "due_on": inst.due_on,
            "amount_cents": inst.amount_cents, "paid_amount_cents": got or None, "paid_on": on,
            "status": "paid" if done else "overdue" if inst.due_on < today else "pending",
            "kind": "loan", "bill_id": inst.bill_id, "loan_kind": loan.kind,
        })  # fmt: skip
    sec["items"].sort(key=lambda r: (r["due_on"], r["description"].lower()))


async def check_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, due_on: date,
    today: date, account_id: UUID | None = None, card_id: UUID | None = None,
    paid_amount_cents: int | None = None, paid_on: date | None = None,
) -> RecurringCheck:  # fmt: skip
    """Paga/recebe a ocorrência e lança: despesa na conta, compra no cartão (entra na fatura) ou
    receita na conta. A origem é obrigatória (conta OU cartão; receita só conta). Pagar de novo
    substitui o lançamento anterior."""
    item = await visible_item(session, actor_id, space_id, item_id)  # qualquer membro
    if not occurrences(item, due_on, due_on):
        raise DomainError("invalid_occurrence")
    amount = item.amount_cents if paid_amount_cents is None else paid_amount_cents
    if amount <= 0:
        raise DomainError("invalid_amount")
    if account_id is None and card_id is None:
        raise DomainError("source_account_required")
    if (account_id is not None and card_id is not None) or (
        card_id is not None and item.type == "income"
    ):
        raise DomainError("invalid_payment_source")
    on = paid_on or today
    tx = await create_transaction(
        session, actor_id=actor_id, space_id=item.space_id, type=item.type, amount_cents=amount,
        occurred_on=on, description=item.description, category_id=item.category_id,
        account_id=account_id, card_id=card_id,
    )  # fmt: skip
    old = await session.get(RecurringCheck, (item.id, due_on))
    if old is not None:  # pagou de novo: o lançamento antigo sai (e leva a marcação junto)
        if old.transaction_id is not None:
            await delete_transaction(session, actor_id=actor_id, tx_id=old.transaction_id)
        else:
            await session.delete(old)
            await session.flush()
    session.add(
        RecurringCheck(
            item_id=item.id,
            due_on=due_on,
            paid_amount_cents=amount,
            paid_on=on,
            checked_by=actor_id,
            transaction_id=tx.id,
        )
    )
    audit(session, actor_id, "recurring.check", "recurring_item", item.id,
          {"space_id": str(space_id), "due_on": due_on.isoformat(), "amount_cents": amount,
           "transaction_id": str(tx.id)})  # fmt: skip
    await session.commit()
    check = await session.get(RecurringCheck, (item.id, due_on), populate_existing=True)
    assert check is not None
    return check


async def uncheck_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, due_on: date
) -> None:
    """Desmarca e apaga o lançamento do pagamento (o saldo/a fatura voltam ao que eram)."""
    item = await visible_item(session, actor_id, space_id, item_id)
    check = await session.get(RecurringCheck, (item.id, due_on))
    if check is None:
        return
    if check.transaction_id is not None:
        await delete_transaction(session, actor_id=actor_id, tx_id=check.transaction_id)
    else:
        await session.delete(check)
    audit(session, actor_id, "recurring.uncheck", "recurring_item", item.id,
          {"space_id": str(space_id), "due_on": due_on.isoformat()})  # fmt: skip
    await session.commit()


async def pending_occurrences(
    session: AsyncSession, space_ids: Any, start: date, end: date, type: str = "expense"
) -> list[Occ]:
    """Datas em [start, end] de itens ativos ainda sem marcação, ordenadas por data.
    `space_ids` pode ser uma lista ou um `select` de ids (vai num `IN`)."""
    items = list(
        await session.scalars(
            select(RecurringItem).where(
                RecurringItem.space_id.in_(space_ids),
                RecurringItem.active.is_(True),
                RecurringItem.type == type,
            )
        )
    )
    done = await _checks(session, [i.id for i in items], start, end)
    out = [
        Occ(i.id, i.space_id, i.type, i.description, d, i.amount_cents, i.responsible_user_id)
        for i in items
        for d in occurrences(i, start, end)
        if (i.id, d) not in done
    ]
    return sorted(out, key=lambda o: (o.due_on, o.description.lower()))
