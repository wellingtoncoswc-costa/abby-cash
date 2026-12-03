from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.audit import audit
from app.domain.errors import DomainError
from app.domain.recurring.models import RecurringCheck, RecurringItem
from app.domain.recurring.service import occurrences, visible_item
from app.domain.spaces.access import require_member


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
            })  # fmt: skip
    for sec in out.values():
        sec["items"].sort(key=lambda r: (r["due_on"], r["description"].lower()))
    return {"month": start, **out}


async def check_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, due_on: date,
    today: date, paid_amount_cents: int | None = None, paid_on: date | None = None,
) -> RecurringCheck:  # fmt: skip
    """Marca a ocorrência como paga/recebida. Só controle: não cria lançamento. Idempotente."""
    item = await visible_item(session, actor_id, space_id, item_id)  # qualquer membro
    if not occurrences(item, due_on, due_on):
        raise DomainError("invalid_occurrence")
    amount = item.amount_cents if paid_amount_cents is None else paid_amount_cents
    if amount <= 0:
        raise DomainError("invalid_amount")
    values = {"paid_amount_cents": amount, "paid_on": paid_on or today, "checked_by": actor_id}
    await session.execute(
        insert(RecurringCheck)
        .values(item_id=item.id, due_on=due_on, **values)
        .on_conflict_do_update(index_elements=["item_id", "due_on"], set_=values)
    )
    audit(session, actor_id, "recurring.check", "recurring_item", item.id,
          {"space_id": str(space_id), "due_on": due_on.isoformat(),
           "amount_cents": amount})  # fmt: skip
    await session.commit()
    check = await session.get(RecurringCheck, (item.id, due_on), populate_existing=True)
    assert check is not None
    return check


async def uncheck_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, due_on: date
) -> None:
    item = await visible_item(session, actor_id, space_id, item_id)
    await session.execute(
        delete(RecurringCheck).where(
            RecurringCheck.item_id == item.id, RecurringCheck.due_on == due_on
        )
    )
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
