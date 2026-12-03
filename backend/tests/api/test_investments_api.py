from datetime import date

from app.domain.investments import service as svc
from app.domain.investments.quotes import Quote
from tests.factories import auth, make_account, make_user


async def test_investment_flow_over_http(client, session, monkeypatch):
    async def fake(ticker, days, transport=None):
        return [Quote(date(2026, 1, 15), 3850)]

    monkeypatch.setattr(svc, "fetch_quotes", fake)
    a = await make_user(session, "a@x.com")
    h, sp = auth(a), str(a.default_space_id)
    acc = await make_account(session, a.default_space_id, initial=100_000)
    r = await client.post(
        f"/spaces/{sp}/investments", headers=h,
        json={"kind": "stock", "name": "Petrobras", "ticker": "petr4"},
    )  # fmt: skip
    assert r.status_code == 201 and r.json()["ticker"] == "PETR4"
    inv = r.json()
    b = await client.post(
        f"/investments/{inv['id']}/buys", headers=h,
        json={"account_id": str(acc.id), "quantity": "10", "occurred_on": "2026-01-15"},
    )  # fmt: skip
    assert b.status_code == 201 and b.json()["amount_cents"] == 38_500
    assert (await client.get(f"/accounts/{acc.id}", headers=h)).json()["balance_cents"] == 61_500
    d = (await client.get(f"/spaces/{sp}/investments/dashboard", headers=h)).json()
    assert d["contributed_cents"] == 38_500 and d["assets"][0]["ticker"] == "PETR4"
    over = await client.post(
        f"/investments/{inv['id']}/redeems", headers=h,
        json={"account_id": str(acc.id), "quantity": "11", "occurred_on": "2026-01-15"},
    )  # fmt: skip
    assert over.status_code == 422 and over.json() == {"detail": "insufficient_position"}
    gone = await client.delete(f"/investments/{inv['id']}", headers=h)  # com aportes: apaga tudo
    assert gone.status_code == 204
    assert (await client.get(f"/accounts/{acc.id}", headers=h)).json()["balance_cents"] == 100_000
    d = (await client.get(f"/spaces/{sp}/investments/dashboard", headers=h)).json()
    assert d["assets"] == [] and d["contributed_cents"] == 0
    txs = (await client.get(f"/spaces/{sp}/transactions", headers=h)).json()
    assert [t for t in txs if "Petrobras" in (t["description"] or "")] == []


async def test_validation_and_access(client, session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    sp = str(a.default_space_id)
    bad = await client.post(
        f"/spaces/{sp}/investments", headers=auth(a), json={"kind": "cdb", "name": "x"}
    )
    assert bad.status_code == 422 and bad.json() == {"detail": "invalid_investment"}
    r = await client.get(f"/spaces/{sp}/investments/dashboard", headers=auth(b))
    assert r.status_code in (403, 404)


async def test_asset_panel_over_http(client, session, monkeypatch):
    async def fake(ticker, days, transport=None):
        return [Quote(date(2026, 1, 15), 3850)]

    monkeypatch.setattr(svc, "fetch_quotes", fake)
    a = await make_user(session, "pa@x.com")
    h, sp = auth(a), str(a.default_space_id)
    acc = await make_account(session, a.default_space_id, initial=100_000)
    inv = (
        await client.post(
            f"/spaces/{sp}/investments",
            headers=h,
            json={"kind": "stock", "name": "P", "ticker": "PETR4"},
        )
    ).json()
    await client.post(
        f"/investments/{inv['id']}/buys",
        headers=h,
        json={"account_id": str(acc.id), "quantity": "2", "occurred_on": "2026-01-15"},
    )
    p = await client.get(f"/investments/{inv['id']}/panel", headers=h)
    assert p.status_code == 200 and p.json()["movements"][0]["amount_cents"] == 7_700
    other = await make_user(session, "pb@x.com")
    assert (
        await client.get(f"/investments/{inv['id']}/panel", headers=auth(other))
    ).status_code in (403, 404)


async def test_edit_and_delete_investment(client, session, monkeypatch):
    async def fake(ticker, days, transport=None):
        return [Quote(date(2026, 1, 15), 3850)]

    monkeypatch.setattr(svc, "fetch_quotes", fake)
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    h, sp = auth(a), str(a.default_space_id)
    cdb = (await client.post(
        f"/spaces/{sp}/investments", headers=h,
        json={"kind": "cdb", "name": "CDB X", "rate_type": "cdi_pct", "rate_bp": 11_000},
    )).json()  # fmt: skip
    url = f"/investments/{cdb['id']}"
    dash = (await client.get(f"/spaces/{sp}/investments/dashboard", headers=h)).json()
    asset = dash["assets"][0]  # a tela de edição pré-preenche com isto
    assert (asset["rate_type"], asset["rate_bp"], asset["maturity_on"]) == ("cdi_pct", 11_000, None)
    r = await client.patch(
        url, headers=h, json={"name": "CDB Y", "rate_bp": 11_500, "maturity_on": "2027-01-01"}
    )
    assert r.status_code == 200
    assert (r.json()["name"], r.json()["rate_bp"], r.json()["maturity_on"]) == (
        "CDB Y", 11_500, "2027-01-01"
    )  # fmt: skip
    r = await client.patch(url, headers=h, json={"maturity_on": None})  # limpa o vencimento
    assert r.status_code == 200 and r.json()["maturity_on"] is None
    assert r.json()["name"] == "CDB Y" and r.json()["rate_bp"] == 11_500
    stock = (await client.post(
        f"/spaces/{sp}/investments", headers=h,
        json={"kind": "stock", "name": "Petrobras", "ticker": "PETR4"},
    )).json()  # fmt: skip
    ok = await client.patch(f"/investments/{stock['id']}", headers=h, json={"name": "Petro"})
    assert ok.status_code == 200 and ok.json()["name"] == "Petro"
    bad = await client.patch(f"/investments/{stock['id']}", headers=h, json={"rate_bp": 100})
    assert bad.status_code == 422 and bad.json() == {"detail": "invalid_investment"}
    assert (await client.patch(url, headers=auth(b), json={"name": "x"})).status_code in (403, 404)
    assert (await client.delete(url, headers=auth(b))).status_code in (403, 404)
    assert (await client.delete(url, headers=h)).status_code == 204  # sem aportes: pode excluir
    assert (await client.patch(url, headers=h, json={"name": "x"})).status_code == 404


async def test_delete_investment_with_buy_and_redeem_restores_balance(client, session):
    from sqlalchemy import func, select

    from app.domain.investments.models import InvestmentMovement
    from app.domain.transactions.models import Transaction

    a = await make_user(session, "a@x.com")
    h, sp = auth(a), str(a.default_space_id)
    acc = await make_account(session, a.default_space_id, initial=100_000)
    cdb = (await client.post(
        f"/spaces/{sp}/investments", headers=h,
        json={"kind": "cdb", "name": "CDB X", "rate_type": "cdi_pct", "rate_bp": 11_000},
    )).json()  # fmt: skip
    mv = {"account_id": str(acc.id), "occurred_on": "2026-01-15"}
    buy = await client.post(
        f"/investments/{cdb['id']}/buys", headers=h, json=mv | {"amount_cents": 30_000}
    )
    red = await client.post(
        f"/investments/{cdb['id']}/redeems", headers=h, json=mv | {"amount_cents": 5_000}
    )
    assert buy.status_code == 201 and red.status_code == 201
    bal = (await client.get(f"/accounts/{acc.id}", headers=h)).json()["balance_cents"]
    assert bal == 100_000 - 30_000 + 5_000
    assert (await client.delete(f"/investments/{cdb['id']}", headers=h)).status_code == 204
    bal = (await client.get(f"/accounts/{acc.id}", headers=h)).json()["balance_cents"]
    assert bal == 100_000  # aporte e resgate saíram do extrato
    for model in (Transaction, InvestmentMovement):
        assert await session.scalar(select(func.count()).select_from(model)) == 0
