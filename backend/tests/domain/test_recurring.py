from datetime import date

import pytest
from fastapi import HTTPException

from app.domain.bills.recurrence import every_n_months, monthly, yearly
from app.domain.errors import DomainError
from app.domain.recurring.service import (
    create_item,
    delete_item,
    list_items,
    occurrences,
    update_item,
)
from tests.factories import category_id, make_family, make_user

D = date(2026, 11, 25)


async def _item(session, user, **kw):
    base = dict(
        actor_id=user.id, space_id=user.default_space_id, type="expense", description="Aluguel",
        amount_cents=100_000, rule=monthly(5), starts_on=date(2026, 11, 1),
    )  # fmt: skip
    return await create_item(session, **{**base, **kw})


async def test_create_validates_owner_period_category_and_responsible(session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    item = await _item(session, a)
    assert item.rule == {"kind": "monthly", "day": 5, "month": None, "n": 1}
    with pytest.raises(DomainError, match="invalid_period"):
        await _item(session, a, ends_on=date(2026, 10, 1))
    income_cat = await category_id(session, a.default_space_id, "Salário", "income")
    with pytest.raises(DomainError):  # categoria de receita em despesa
        await _item(session, a, category_id=income_cat)
    with pytest.raises(DomainError, match="invalid_responsible"):  # b não é membro do espaço de a
        await _item(session, a, responsible_user_id=b.id)
    fam = await make_family(session, a, b)
    with pytest.raises(HTTPException) as e:  # membro que não é dono não cadastra
        await _item(session, b, space_id=fam.id)
    assert e.value.status_code in (403, 404)


async def test_occurrences_monthly_short_month_yearly_and_bounds(session):
    a = await make_user(session, "a@x.com")
    m31 = await _item(session, a, rule=monthly(31), starts_on=date(2026, 1, 1))
    assert occurrences(m31, date(2026, 2, 1), date(2026, 4, 30)) == [
        date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)
    ]  # fmt: skip
    yr = await _item(session, a, rule=yearly(3, 10), starts_on=date(2026, 1, 1))
    assert occurrences(yr, date(2026, 1, 1), date(2028, 12, 31)) == [
        date(2026, 3, 10), date(2027, 3, 10), date(2028, 3, 10)
    ]  # fmt: skip
    ended = await _item(session, a, starts_on=date(2026, 1, 1), ends_on=date(2026, 3, 31))
    assert occurrences(ended, date(2026, 1, 1), date(2026, 12, 31)) == [
        date(2026, 1, 5), date(2026, 2, 5), date(2026, 3, 5)
    ]  # fmt: skip


async def test_every_n_months_keeps_phase_from_starts_on(session):
    a = await make_user(session, "a@x.com")
    bi = await _item(session, a, rule=every_n_months(2, 10), starts_on=date(2026, 1, 1))
    # a janela começa em fevereiro, mas a fase (jan, mar, mai) vem do início do item
    assert occurrences(bi, date(2026, 2, 1), date(2026, 6, 30)) == [
        date(2026, 3, 10), date(2026, 5, 10)
    ]  # fmt: skip


async def test_single_occurrence_without_rule(session):
    a = await make_user(session, "a@x.com")
    one = await _item(session, a, rule=None, starts_on=date(2026, 12, 20))
    assert one.rule is None
    assert occurrences(one, date(2026, 12, 1), date(2026, 12, 31)) == [date(2026, 12, 20)]
    assert occurrences(one, date(2026, 11, 1), date(2026, 11, 30)) == []
    assert occurrences(one, date(2027, 1, 1), date(2027, 3, 31)) == []


async def test_update_pause_and_delete(session):
    a = await make_user(session, "a@x.com")
    item = await _item(session, a, starts_on=date(2026, 10, 1))
    rows = await list_items(session, viewer_id=a.id, space_id=item.space_id, today=D)
    assert rows[0]["next_due_on"] == date(2026, 12, 5)
    upd = await update_item(
        session, actor_id=a.id, space_id=item.space_id, item_id=item.id,
        fields={"amount_cents": 90_000, "active": False},
    )  # fmt: skip
    assert upd.amount_cents == 90_000
    rows = await list_items(session, viewer_id=a.id, space_id=item.space_id, today=D)
    assert rows[0]["next_due_on"] is None
    await delete_item(session, actor_id=a.id, space_id=item.space_id, item_id=item.id)
    assert await list_items(session, viewer_id=a.id, space_id=item.space_id, today=D) == []


async def test_privacy_purge_removes_recurring_items(session):
    from sqlalchemy import func, select

    from app.domain import privacy
    from app.domain.recurring.models import RecurringItem

    a = await make_user(session, "gone@x.com")
    await _item(session, a)
    await privacy.delete_account(session, a)
    await session.commit()
    assert await session.scalar(select(func.count()).select_from(RecurringItem)) == 0
