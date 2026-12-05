from tests.factories import auth, make_account, make_family, make_user


async def test_recurring_flow_over_http(client, session):
    a = await make_user(session, "a@x.com")
    h, sp = auth(a), str(a.default_space_id)
    body = {
        "type": "income", "description": "Salário", "amount_cents": 500_000,
        "rule": {"kind": "monthly", "day": 5}, "starts_on": "2099-01-01",
    }  # fmt: skip
    r = await client.post(f"/spaces/{sp}/recurring", headers=h, json=body)
    assert r.status_code == 201 and r.json()["next_due_on"] == "2099-01-05"
    assert "account_id" not in r.json()
    iid = r.json()["id"]
    one = {k: v for k, v in body.items() if k != "rule"} | {"description": "Única"}
    r2 = await client.post(f"/spaces/{sp}/recurring", headers=h, json=one)
    assert r2.status_code == 201 and r2.json()["rule"] is None
    assert r2.json()["next_due_on"] == "2099-01-01"
    p = await client.patch(
        f"/spaces/{sp}/recurring/{iid}", headers=h, json={"amount_cents": 600_000, "active": False}
    )
    assert p.status_code == 200 and p.json()["amount_cents"] == 600_000
    assert p.json()["active"] is False and p.json()["next_due_on"] is None
    assert (await client.delete(f"/spaces/{sp}/recurring/{iid}", headers=h)).status_code == 204
    left = (await client.get(f"/spaces/{sp}/recurring", headers=h)).json()
    assert [i["description"] for i in left] == ["Única"]


async def test_recurring_validation_and_access(client, session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    h, sp = auth(a), str(a.default_space_id)
    base = {"type": "expense", "description": "x", "amount_cents": 100,
            "rule": {"kind": "monthly", "day": 5}, "starts_on": "2026-11-01"}  # fmt: skip
    for bad in (
        {"amount_cents": 0},
        {"rule": {"kind": "monthly", "day": 40}},
        {"type": "transfer"},
        {"ends_on": "2026-10-01"},
    ):
        r = await client.post(f"/spaces/{sp}/recurring", headers=h, json={**base, **bad})
        assert r.status_code in (400, 422), bad
    fam = await make_family(session, a, b)
    ok = await client.post(f"/spaces/{fam.id}/recurring", headers=auth(a), json=base)
    assert ok.status_code == 201
    denied = await client.post(f"/spaces/{fam.id}/recurring", headers=auth(b), json=base)
    assert denied.status_code in (403, 404)  # só o dono cadastra
    assert (await client.get(f"/spaces/{fam.id}/recurring", headers=auth(b))).status_code == 200


async def test_checklist_and_checks_over_http(client, session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    h, sp = auth(a), str(a.default_space_id)
    body = {"type": "expense", "description": "Luz", "amount_cents": 12_000,
            "rule": {"kind": "monthly", "day": 10}, "starts_on": "2026-11-01"}  # fmt: skip
    iid = (await client.post(f"/spaces/{sp}/recurring", headers=h, json=body)).json()["id"]
    acc = await make_account(session, a.default_space_id, initial=100_000)
    src = {"account_id": str(acc.id)}
    url = f"/spaces/{sp}/recurring/checklist?month=2026-12"
    r = await client.get(url, headers=h)
    assert r.status_code == 200
    row = r.json()["expense"]["items"][0]
    assert row["due_on"] == "2026-12-10" and row["status"] in ("pending", "overdue")
    assert r.json()["expense"]["totals"]["remaining_cents"] == 12_000
    assert (row["kind"], row["bill_id"], row["loan_kind"]) == ("item", None, None)
    chk = f"/spaces/{sp}/recurring/{iid}/checks/2026-12-10"
    nosrc = await client.put(chk, headers=h, json={})  # sem origem: não paga
    assert nosrc.status_code == 422 and nosrc.json() == {"detail": "source_account_required"}
    put = await client.put(chk, headers=h, json=src)
    assert put.status_code == 200 and put.json()["paid_amount_cents"] == 12_000
    bal = (await client.get(f"/accounts/{acc.id}", headers=h)).json()["balance_cents"]
    assert bal == 88_000  # pagar lança a despesa na conta escolhida
    r = await client.get(url, headers=h)
    assert r.json()["expense"]["items"][0]["status"] == "paid"
    assert r.json()["expense"]["totals"] == {
        "expected_cents": 12_000, "paid_cents": 12_000, "remaining_cents": 0,
        "count": 1, "paid_count": 1,
    }  # fmt: skip
    bad = await client.put(f"/spaces/{sp}/recurring/{iid}/checks/2026-12-11", headers=h, json=src)
    assert bad.status_code == 422
    zero = await client.put(chk, headers=h, json=src | {"paid_amount_cents": 0})
    assert zero.status_code == 422
    month13 = await client.get(f"/spaces/{sp}/recurring/checklist?month=2026-13", headers=h)
    assert month13.status_code == 422
    assert (await client.delete(chk, headers=h)).status_code == 204
    r = await client.get(url, headers=h)
    assert r.json()["expense"]["totals"]["paid_count"] == 0
    bal = (await client.get(f"/accounts/{acc.id}", headers=h)).json()["balance_cents"]
    assert bal == 100_000  # desmarcar apaga o lançamento e devolve o saldo
    other = auth(b)  # estranho não vê nem marca
    assert (await client.get(url, headers=other)).status_code in (403, 404)
    assert (await client.put(chk, headers=other, json=src)).status_code in (403, 404)


async def test_checklist_lists_loan_installments_over_http(client, session):
    a = await make_user(session, "a@x.com")
    h, sp = auth(a), str(a.default_space_id)
    loan = await client.post(
        f"/spaces/{sp}/loans", headers=h,
        json={"kind": "consortium", "name": "Moto", "installment_cents": 50_000,
              "installments_total": 10, "first_due_on": "2026-12-15"},
    )  # fmt: skip
    assert loan.status_code == 201
    r = await client.get(f"/spaces/{sp}/recurring/checklist?month=2026-12", headers=h)
    (parcela,) = r.json()["expense"]["items"]
    assert (parcela["kind"], parcela["description"], parcela["loan_kind"]) == (
        "loan", "Moto (1/10)", "consortium"
    )  # fmt: skip
    assert parcela["item_id"] is None and parcela["bill_id"] is not None
    assert parcela["amount_cents"] == 50_000 and isinstance(parcela["amount_cents"], int)
    assert r.json()["expense"]["totals"]["expected_cents"] == 50_000
