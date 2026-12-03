from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.domain.bills.recurrence import monthly
from app.domain.errors import DomainError
from app.domain.recurring.checklist import (
    check_item,
    checklist,
    pending_occurrences,
    uncheck_item,
)
from app.domain.recurring.service import create_item
from app.domain.transactions.models import Transaction
from tests.factories import make_account, make_family, make_user

D = date(2026, 12, 3)


async def _item(session, user, **kw):
    base = dict(
        actor_id=user.id, space_id=user.default_space_id, type="expense", description="Luz",
        amount_cents=12_000, rule=monthly(10), starts_on=date(2026, 11, 1),
    )  # fmt: skip
    return await create_item(session, **{**base, **kw})


async def _month(session, user, month=date(2026, 12, 1), today=D):
    return await checklist(
        session, viewer_id=user.id, space_id=user.default_space_id, month=month, today=today
    )


async def test_rows_totals_and_status_by_type(session):
    a = await make_user(session, "a@x.com")
    luz = await _item(session, a)
    await _item(session, a, description="Aluguel", amount_cents=100_000, rule=monthly(1))
    await _item(
        session, a, type="income", description="Salário", amount_cents=500_000, rule=monthly(5)
    )
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=luz.id,
        due_on=date(2026, 12, 10), today=D, paid_amount_cents=11_000,
    )  # fmt: skip
    out = await _month(session, a)
    exp = out["expense"]
    assert [(r["description"], r["status"]) for r in exp["items"]] == [
        ("Aluguel", "overdue"), ("Luz", "paid")
    ]  # fmt: skip
    assert exp["items"][1]["paid_amount_cents"] == 11_000 and exp["items"][1]["paid_on"] == D
    assert exp["totals"] == {
        "expected_cents": 112_000, "paid_cents": 11_000, "remaining_cents": 100_000,
        "count": 2, "paid_count": 1,
    }  # fmt: skip
    inc = out["income"]
    assert [r["status"] for r in inc["items"]] == ["pending"]  # dia 5 > hoje (3)
    assert inc["totals"]["expected_cents"] == 500_000 and inc["totals"]["paid_count"] == 0


async def test_checking_never_creates_transactions_or_moves_money(session):
    a = await make_user(session, "a@x.com")
    await make_account(session, a.default_space_id, initial=50_000)
    luz = await _item(session, a)
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=luz.id,
        due_on=date(2026, 12, 10), today=D,
    )  # fmt: skip
    assert await session.scalar(select(func.count()).select_from(Transaction)) == 0


async def test_bounds_single_occurrence_and_pause(session):
    a = await make_user(session, "a@x.com")
    await _item(session, a, description="Encerrada", ends_on=date(2026, 11, 30))
    await _item(session, a, description="Única", rule=None, starts_on=date(2026, 12, 20))
    paused = await _item(session, a, description="Pausada")
    paused.active = False
    await session.commit()
    names = [r["description"] for r in (await _month(session, a))["expense"]["items"]]
    assert names == ["Única"]
    nov = await _month(session, a, month=date(2026, 11, 1))
    assert [r["description"] for r in nov["expense"]["items"]] == ["Encerrada"]


async def test_check_is_idempotent_uncheck_and_default_values(session):
    a = await make_user(session, "a@x.com")
    luz = await _item(session, a)
    args = dict(
        actor_id=a.id, space_id=a.default_space_id, item_id=luz.id, due_on=date(2026, 12, 10)
    )
    c = await check_item(session, **args, today=D)
    assert (c.paid_amount_cents, c.paid_on) == (12_000, D)  # padrão: valor previsto, hoje
    c = await check_item(
        session, **args, today=D, paid_amount_cents=9_000, paid_on=date(2026, 12, 2)
    )
    assert (c.paid_amount_cents, c.paid_on) == (9_000, date(2026, 12, 2))  # atualiza, sem duplicar
    assert (await _month(session, a))["expense"]["totals"]["paid_cents"] == 9_000
    await uncheck_item(session, **args)
    out = (await _month(session, a))["expense"]
    assert out["items"][0]["status"] == "pending" and out["totals"]["paid_count"] == 0


async def test_invalid_occurrence_amount_and_access(session):
    a = await make_user(session, "a@x.com")
    b = await make_user(session, "b@x.com")
    c = await make_user(session, "c@x.com")
    luz = await _item(session, a)
    base = dict(actor_id=a.id, space_id=a.default_space_id, item_id=luz.id, today=D)
    with pytest.raises(DomainError, match="invalid_occurrence"):
        await check_item(session, **base, due_on=date(2026, 12, 11))  # não é dia 10
    with pytest.raises(DomainError, match="invalid_occurrence"):
        await check_item(session, **base, due_on=date(2026, 10, 10))  # antes do início
    with pytest.raises(DomainError, match="invalid_amount"):
        await check_item(session, **base, due_on=date(2026, 12, 10), paid_amount_cents=0)
    with pytest.raises(HTTPException):  # não-membro
        await check_item(
            session, actor_id=c.id, space_id=a.default_space_id, item_id=luz.id,
            due_on=date(2026, 12, 10), today=D,
        )  # fmt: skip
    fam = await make_family(session, a, b)
    shared = await _item(session, a, space_id=fam.id)
    ok = await check_item(  # membro que não é dono pode marcar
        session, actor_id=b.id, space_id=fam.id, item_id=shared.id,
        due_on=date(2026, 12, 10), today=D,
    )  # fmt: skip
    assert ok.checked_by == b.id


async def test_pending_occurrences_skips_checked_and_filters_type(session):
    a = await make_user(session, "a@x.com")
    luz = await _item(session, a)
    await _item(session, a, description="Salário", type="income")
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=luz.id,
        due_on=date(2026, 11, 10), today=D,
    )  # fmt: skip
    got = await pending_occurrences(
        session, [a.default_space_id], date(2026, 11, 1), date(2026, 12, 31)
    )
    assert [(o.description, o.due_on) for o in got] == [("Luz", date(2026, 12, 10))]
