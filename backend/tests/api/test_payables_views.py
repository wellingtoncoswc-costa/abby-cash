from datetime import timedelta

from app.core.dates import local_today
from app.domain.bills.recurrence import monthly
from app.domain.recurring.checklist import check_item
from app.domain.recurring.service import create_item
from app.jobs.digest import build_digest
from tests.factories import auth, make_account, make_user


async def _luz(session, a, days):
    due = local_today(a.tz) + timedelta(days=days)
    item = await create_item(
        session, actor_id=a.id, space_id=a.default_space_id, type="expense", description="Luz",
        amount_cents=12_000, rule=monthly(due.day), starts_on=due,
    )  # fmt: skip
    return item, due


async def test_upcoming_report_lists_unchecked_items_only(client, session):
    a = await make_user(session, "a@x.com")
    item, due = await _luz(session, a, 5)
    acc = await make_account(session, a.default_space_id)
    today = local_today(a.tz)
    url = (
        f"/spaces/{a.default_space_id}/reports/overview?start={today:%Y-%m}-01&end={today:%Y-%m}-28"
    )

    async def luz_rows():
        ups = (await client.get(url, headers=auth(a))).json()["upcoming"]
        return [u for u in ups if u["description"] == "Luz" and u["due_on"] == str(due)]

    up = await luz_rows()
    assert [(u["kind"], u["amount_cents"]) for u in up] == [("bill", 12_000)]
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=item.id, due_on=due,
        today=today, account_id=acc.id,
    )  # fmt: skip
    assert await luz_rows() == []


async def test_weekly_digest_lists_unchecked_items(session):
    a = await make_user(session, "a@x.com")
    item, due = await _luz(session, a, 3)
    acc = await make_account(session, a.default_space_id)
    today = local_today(a.tz)
    line = f"• Luz R$ 120,00 — {due:%d/%m}"
    assert line in await build_digest(session, a.id, today)
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=item.id, due_on=due,
        today=today, account_id=acc.id,
    )  # fmt: skip
    assert line not in await build_digest(session, a.id, today)
