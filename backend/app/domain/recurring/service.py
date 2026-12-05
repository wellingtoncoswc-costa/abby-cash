from datetime import date
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import add_months
from app.domain.audit import audit
from app.domain.bills.recurrence import Recurrence, generate_occurrences
from app.domain.errors import DomainError
from app.domain.recurring.models import RecurringItem
from app.domain.spaces.access import is_member, require_member, require_owner
from app.domain.transactions.rules import check_common


def occurrences(item: RecurringItem, start: date, end: date) -> list[date]:
    """Datas do item em [start, end], respeitando início e fim. Sem regra = só `starts_on`.
    A fase da recorrência (ex.: a cada 2 meses) sempre parte de `starts_on`, não da janela."""
    hi = min(end, item.ends_on) if item.ends_on else end
    if item.rule is None:
        return [item.starts_on] if start <= item.starts_on <= hi else []
    if item.starts_on > hi:
        return []
    months = (hi.year - item.starts_on.year) * 12 + hi.month - item.starts_on.month + 1
    rule = Recurrence.from_json(item.rule)
    return [d for d in generate_occurrences(rule, item.starts_on, months) if start <= d <= hi]


def next_due(item: RecurringItem, today: date) -> date | None:
    """Próxima data (>= hoje) do item ativo; olha 13 meses à frente (cobre o anual)."""
    if not item.active:
        return None
    lo = max(today, item.starts_on)
    nxt = occurrences(item, lo, add_months(lo, 13))
    return nxt[0] if nxt else None


async def visible_item(
    session: AsyncSession, viewer_id: UUID, space_id: UUID, item_id: UUID
) -> RecurringItem:
    item = await session.get(RecurringItem, item_id)
    if item is None or item.space_id != space_id:
        raise HTTPException(status_code=404, detail="not_found")
    await require_member(session, viewer_id, space_id)
    return item


async def _check_responsible(session: AsyncSession, user_id: UUID | None, space_id: UUID) -> None:
    if user_id is not None and not await is_member(session, user_id, space_id):
        raise DomainError("invalid_responsible")


async def create_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, type: str, description: str,
    amount_cents: int, starts_on: date, rule: Recurrence | None = None,
    ends_on: date | None = None, category_id: UUID | None = None,
    responsible_user_id: UUID | None = None,
) -> RecurringItem:  # fmt: skip
    await require_owner(session, actor_id, space_id)
    if ends_on is not None and ends_on < starts_on:
        raise DomainError("invalid_period")
    await _check_responsible(session, responsible_user_id, space_id)
    await check_common(
        session, actor_id=actor_id, space_id=space_id, type=type, amount_cents=amount_cents,
        category_id=category_id, occurred_on=starts_on,
    )  # fmt: skip
    item = RecurringItem(
        space_id=space_id, type=type, description=description, amount_cents=amount_cents,
        category_id=category_id, rule=rule.to_json() if rule else None, starts_on=starts_on,
        ends_on=ends_on, responsible_user_id=responsible_user_id, created_by=actor_id,
    )  # fmt: skip
    session.add(item)
    await session.flush()
    audit(session, actor_id, "recurring.create", "recurring_item", item.id,
          {"space_id": str(space_id), "type": type, "amount_cents": amount_cents})  # fmt: skip
    await session.commit()
    return item


async def update_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, fields: dict[str, Any]
) -> RecurringItem:
    """fields: description, amount_cents, category_id, rule (Recurrence), ends_on, active,
    responsible_user_id. Marcações já feitas ficam como estão."""
    await require_owner(session, actor_id, space_id)
    item = await visible_item(session, actor_id, space_id, item_id)
    if "responsible_user_id" in fields:
        await _check_responsible(session, fields["responsible_user_id"], space_id)
    if "rule" in fields:
        fields = {**fields, "rule": fields["rule"].to_json()}
    for k, v in fields.items():
        setattr(item, k, v)
    if item.ends_on is not None and item.ends_on < item.starts_on:
        await session.rollback()
        raise DomainError("invalid_period")
    await check_common(
        session, actor_id=actor_id, space_id=space_id, type=item.type,
        amount_cents=item.amount_cents, category_id=item.category_id, occurred_on=item.starts_on,
    )  # fmt: skip
    audit(session, actor_id, "recurring.update", "recurring_item", item.id,
          {"space_id": str(space_id), "fields": sorted(fields)})  # fmt: skip
    await session.commit()
    return item


async def delete_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID
) -> None:
    await require_owner(session, actor_id, space_id)
    item = await visible_item(session, actor_id, space_id, item_id)
    audit(session, actor_id, "recurring.delete", "recurring_item", item.id,
          {"space_id": str(space_id)})  # fmt: skip
    await session.delete(item)  # as marcações somem em cascata
    await session.commit()


async def list_items(
    session: AsyncSession, *, viewer_id: UUID, space_id: UUID, today: date
) -> list[dict[str, Any]]:
    await require_member(session, viewer_id, space_id)
    rows = await session.scalars(
        select(RecurringItem)
        .where(RecurringItem.space_id == space_id)
        .order_by(RecurringItem.type.desc(), RecurringItem.description)
    )
    return [{"item": i, "next_due_on": next_due(i, today)} for i in rows]
