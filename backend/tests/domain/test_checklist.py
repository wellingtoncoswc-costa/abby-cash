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


async def _loan(session, user, **kw):
    from app.domain.loans.service import create_loan

    base = dict(
        actor_id=user.id, space_id=user.default_space_id, kind="financing", name="Carro",
        installment_cents=80_000, installments_total=12, first_due_on=date(2026, 12, 10),
    )  # fmt: skip
    return await create_loan(session, **{**base, **kw})


async def test_loan_installments_appear_in_the_month_automatically(session):
    from app.domain.payments import pay_bill

    a = await make_user(session, "a@x.com")
    acc = await make_account(session, a.default_space_id, initial=500_000)
    await _item(session, a)  # Luz (item comum) segue convivendo com a parcela
    loan = await _loan(session, a)
    out = await _month(session, a)  # dezembro: 1ª parcela, já gerada
    rows = {r["description"]: r for r in out["expense"]["items"]}
    p = rows["Carro (1/12)"]
    assert (p["kind"], p["item_id"], p["loan_kind"]) == ("loan", None, "financing")
    assert (p["due_on"], p["amount_cents"], p["status"]) == (date(2026, 12, 10), 80_000, "pending")
    assert p["bill_id"] is not None and rows["Luz"]["kind"] == "item"
    assert out["expense"]["totals"]["expected_cents"] == 92_000  # 12.000 + 80.000
    # mês futuro além das parcelas já geradas: aparece calculada, sem bill_id
    jul = (await _month(session, a, month=date(2027, 7, 1)))["expense"]["items"]
    assert [(r["description"], r["bill_id"]) for r in jul if r["kind"] == "loan"] == [
        ("Carro (8/12)", None)
    ]  # fmt: skip
    # paga a 1ª pelo fluxo de sempre: gera lançamento e a linha vira paga
    await pay_bill(
        session, actor_id=a.id, bill_id=p["bill_id"], account_id=acc.id, paid_on=date(2026, 12, 3)
    )  # fmt: skip
    out = await _month(session, a)
    paid = next(r for r in out["expense"]["items"] if r["kind"] == "loan")
    assert (paid["status"], paid["paid_amount_cents"]) == ("paid", 80_000)
    assert out["expense"]["totals"]["paid_cents"] == 80_000
    assert out["expense"]["totals"]["paid_count"] == 1 and out["expense"]["totals"]["count"] == 2
    assert out["income"]["items"] == []  # parcela é só despesa
    assert loan.id is not None


async def test_loan_installments_skip_canceled_and_other_spaces(session):
    from app.domain.loans.service import cancel_loan

    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    mine = await _loan(session, a, name="Cancelado")
    await _loan(session, b, name="Do outro")
    await cancel_loan(session, actor_id=a.id, loan_id=mine.id)
    assert [r for r in (await _month(session, a))["expense"]["items"] if r["kind"] == "loan"] == []
