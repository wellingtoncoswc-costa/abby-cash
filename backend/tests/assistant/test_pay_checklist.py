from datetime import UTC, date, datetime

from sqlalchemy import func, select

from app.assistant.models import ConversationState
from app.domain.bills.models import Bill
from app.domain.bills.recurrence import monthly
from app.domain.recurring.models import RecurringCheck, RecurringItem
from app.domain.recurring.service import create_item
from app.domain.transactions.models import Transaction
from tests.assistant.fakes import intent


async def luz(session, ana, day: int = 26, cents: int = 12_000, **kw) -> RecurringItem:
    return await create_item(
        session, actor_id=ana.user.id, space_id=ana.user.default_space_id, type="expense",
        description=kw.pop("description", "Luz"), amount_cents=cents, rule=monthly(day),
        starts_on=date(2026, 11, 1), **kw,
    )  # fmt: skip


async def count(session, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


async def test_nova_conta_creates_checklist_item_without_bill(ana, session, parser):
    parser.add(
        intent(
            "nova_conta_a_pagar",
            description="Luz",
            amount_cents=12_000,
            occurred_on=date(2026, 12, 10),
        )  # fmt: skip
    )
    reply = await ana.say("conta de luz 120 vence dia 10")
    assert reply.startswith("📌 Anotei: Luz · R$ 120,00 · vence 10/12")
    item = await session.scalar(select(RecurringItem))
    assert (item.type, item.rule, item.starts_on) == ("expense", None, date(2026, 12, 10))
    assert await count(session, Bill) == 0


async def test_paguei_marks_named_item_without_transaction(ana, session, parser):
    item = await luz(session, ana)
    parser.add(intent("pagar_conta", description="luz"))
    reply = await ana.say("paguei a luz")
    assert reply == (
        "✅ Luz · R$ 120,00 · marcada como paga\nSem lançamento: saldo e relatórios não mudam."
    )
    check = await session.scalar(select(RecurringCheck))
    assert (check.item_id, check.due_on, check.paid_amount_cents) == (
        item.id, date(2026, 11, 26), 12_000
    )  # fmt: skip
    assert await count(session, Transaction) == 0


async def test_paguei_with_amount_records_that_amount(ana, session, parser):
    await luz(session, ana)
    parser.add(intent("pagar_conta", description="luz", amount_cents=11_000))
    assert (await ana.say("paguei a luz 110")).startswith("✅ Luz · R$ 110,00 · marcada")
    assert (await session.scalar(select(RecurringCheck))).paid_amount_cents == 11_000


async def test_paguei_after_reminder_marks_the_reminded_item(ana, session, parser):
    item = await luz(session, ana)
    await luz(session, ana, day=27, description="Internet")
    session.add(ConversationState(
        user_id=ana.user.id, channel="telegram", kind="reminder",
        data={"last_reminded_bill_ids": [], "last_reminded_items": [f"{item.id}:2026-11-26"]},
        expires_at=datetime(2099, 1, 1, tzinfo=UTC),
    ))  # fmt: skip
    await session.commit()
    reply = await ana.say("paguei")  # sem citar a conta: vale a lembrada
    assert reply.startswith("✅ Luz · R$ 120,00 · marcada como paga")
    assert [c.due_on for c in await session.scalars(select(RecurringCheck))] == [date(2026, 11, 26)]


async def test_paguei_unknown_falls_through_to_old_flow(ana, session):
    assert await ana.say("paguei") == "Não encontrei contas em aberto."
