from datetime import date

from app.domain.cards.service import register_card_purchase
from tests.factories import auth, make_account, make_bill, make_card, make_user


async def _bill(session, user, **kw):
    """Parcela de financiamento em aberto, no formato que a API devolve."""
    bill = await make_bill(session, user, amount_cents=12_000, due_on=date(2026, 11, 20), **kw)
    return {"id": str(bill.id)}


async def test_loan_installment_payment_over_http(client, session):
    a = await make_user(session, "a@x.com")
    h, sp = auth(a), str(a.default_space_id)
    acc = await make_account(session, a.default_space_id, initial=50_000)
    bill = await _bill(session, a)
    no_acc = await client.post(f"/bills/{bill['id']}/payments", json={}, headers=h)
    assert no_acc.status_code == 422  # conta de origem obrigatória (corpo)
    r = await client.post(
        f"/bills/{bill['id']}/payments",
        json={"account_id": str(acc.id), "amount_cents": 5_000, "paid_on": "2026-11-18"},
        headers=h,
    )  # fmt: skip
    assert r.status_code == 201
    tx = r.json()
    assert (tx["type"], tx["amount_cents"], tx["bill_id"]) == ("expense", 5_000, bill["id"])
    listed = (await client.get(f"/spaces/{sp}/bills?status=partial", headers=h)).json()
    assert [b["id"] for b in listed] == [bill["id"]]
    assert isinstance(listed[0]["amount_cents"], int)
    bal = (await client.get(f"/accounts/{acc.id}", headers=h)).json()["balance_cents"]
    assert bal == 45_000


async def test_manual_bill_routes_are_gone(client, session):
    a = await make_user(session, "a@x.com")
    h, sp = auth(a), str(a.default_space_id)
    body = {"description": "x", "amount_cents": 1, "due_on": "2026-11-20"}
    assert (await client.post(f"/spaces/{sp}/bills", json=body, headers=h)).status_code == 405
    bill = await _bill(session, a)
    assert (await client.patch(f"/bills/{bill['id']}", json={}, headers=h)).status_code == 404
    assert (await client.delete(f"/bills/{bill['id']}", headers=h)).status_code == 404


async def test_invoice_payment_over_http(client, session):
    a = await make_user(session, "a@x.com")
    h = auth(a)
    acc = await make_account(session, a.default_space_id, initial=100_000)
    card = await make_card(session, a, a.default_space_id)
    (buy,) = await register_card_purchase(
        session, actor_id=a.id, space_id=a.default_space_id, card_id=card.id,
        amount_cents=30_000, occurred_on=date(2026, 11, 5),
    )  # fmt: skip
    url = f"/invoices/{buy.invoice_id}/payments"
    r = await client.post(
        url, json={"account_id": str(acc.id), "amount_cents": 10_000, "paid_on": "2026-11-18"},
        headers=h,
    )  # fmt: skip
    assert r.status_code == 201 and r.json()["type"] == "transfer"
    inv = (await client.get(f"/invoices/{buy.invoice_id}", headers=h)).json()
    got = (inv["total_cents"], inv["paid_cents"], inv["remaining_cents"])
    assert got == (30_000, 10_000, 20_000)
    assert inv["status"] == "partial"
    body = {"account_id": str(acc.id), "amount_cents": 20_001}
    over = await client.post(url, json=body, headers=h)
    assert over.status_code == 422 and over.json() == {"detail": "invalid_payment_amount"}
    missing = await client.post(url, json={"amount_cents": 100}, headers=h)
    assert missing.status_code == 422
    manual_bill = await client.post(
        f"/bills/{inv['id']}/payments", json={"account_id": str(acc.id)}, headers=h
    )  # id de fatura não é conta
    assert manual_bill.status_code == 404


async def test_bills_routes_404_for_non_member_and_403_for_foreign_account(client, session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    ha, hb = auth(a), auth(b)
    sp_a = str(a.default_space_id)
    bill = await _bill(session, a)
    mine = await make_account(session, b.default_space_id)
    theirs = await make_account(session, a.default_space_id)
    assert (await client.get(f"/spaces/{sp_a}/bills", headers=hb)).status_code == 404
    pay = await client.post(
        f"/bills/{bill['id']}/payments", json={"account_id": str(mine.id)}, headers=hb
    )
    assert pay.status_code == 404
    pay = await client.post(
        f"/bills/{bill['id']}/payments", json={"account_id": str(theirs.id)}, headers=hb
    )
    assert pay.status_code == 404  # b nem enxerga a conta a pagar: 404 vem antes do 403
    card = await make_card(session, a, a.default_space_id)
    (buy,) = await register_card_purchase(
        session, actor_id=a.id, space_id=a.default_space_id, card_id=card.id, amount_cents=100,
        occurred_on=date(2026, 11, 5),
    )  # fmt: skip
    pay = await client.post(
        f"/invoices/{buy.invoice_id}/payments",
        json={"account_id": str(mine.id), "amount_cents": 1}, headers=hb,
    )  # fmt: skip
    assert pay.status_code == 404
    # a tenta pagar com a conta do b: 403
    pay = await client.post(
        f"/bills/{bill['id']}/payments", json={"account_id": str(mine.id)}, headers=ha
    )
    assert pay.status_code == 403
