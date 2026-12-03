from datetime import date
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.domain.bills.models import Bill
from app.domain.cards.models import Invoice
from app.domain.cards.service import delete_invoice, register_card_purchase
from app.domain.errors import DomainError
from app.domain.payments import pay_invoice
from app.domain.transactions.models import Transaction
from app.domain.transactions.service import account_balance
from tests.factories import make_account, make_card, make_family, make_user


async def _count(session, model) -> int:
    return int(await session.scalar(select(func.count()).select_from(model)))


async def test_delete_invoice_removes_purchases_payments_and_restores_balance(session):
    a = await make_user(session, "a@x.com")
    sp = a.default_space_id
    acc = await make_account(session, sp, initial=100_000)
    card = await make_card(session, a, sp)
    one = await register_card_purchase(
        session, actor_id=a.id, space_id=sp, card_id=card.id, amount_cents=20_000,
        occurred_on=date(2026, 11, 5),
    )  # fmt: skip
    parc = await register_card_purchase(
        session, actor_id=a.id, space_id=sp, card_id=card.id, amount_cents=30_000,
        occurred_on=date(2026, 11, 6), installments=3,
    )  # fmt: skip
    inv_id = one[0].invoice_id
    assert parc[0].invoice_id == inv_id  # a 1ª parcela cai na mesma fatura
    await pay_invoice(
        session, actor_id=a.id, invoice_id=inv_id, account_id=acc.id, paid_on=date(2026, 11, 20),
        amount_cents=10_000,
    )  # fmt: skip
    assert await account_balance(session, acc.id) == 90_000
    await delete_invoice(session, actor_id=a.id, invoice_id=inv_id)
    assert await session.get(Invoice, inv_id) is None
    assert await session.scalar(select(Bill).where(Bill.invoice_id == inv_id)) is None
    assert await account_balance(session, acc.id) == 100_000  # o pagamento saiu junto
    left = list(await session.scalars(select(Transaction)))
    assert sorted(t.amount_cents for t in left) == [10_000, 10_000]  # parcelas 2 e 3 ficam
    assert inv_id not in {t.invoice_id for t in left}


async def test_delete_invoice_rules(session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    fam = await make_family(session, a, b)
    card = await make_card(session, a, fam.id)
    (buy,) = await register_card_purchase(
        session, actor_id=a.id, space_id=fam.id, card_id=card.id, amount_cents=5_000,
        occurred_on=date(2026, 11, 5),
    )  # fmt: skip
    with pytest.raises(HTTPException) as e:  # membro que não é dono
        await delete_invoice(session, actor_id=b.id, invoice_id=buy.invoice_id)
    assert e.value.status_code in (403, 404)
    session.add(
        Transaction(
            space_id=b.default_space_id,
            type="expense",
            amount_cents=700,
            occurred_on=date(2026, 11, 6),
            card_id=card.id,
            invoice_id=buy.invoice_id,
            created_by=b.id,
            origin="web",
        )
    )  # compra privada do b na fatura da família
    await session.commit()
    with pytest.raises(DomainError, match="invoice_has_other_spaces"):
        await delete_invoice(session, actor_id=a.id, invoice_id=buy.invoice_id)
    assert await _count(session, Invoice) == 1 and await _count(session, Transaction) == 2
    with pytest.raises(HTTPException) as e:
        await delete_invoice(session, actor_id=a.id, invoice_id=uuid4())
    assert e.value.status_code == 404
