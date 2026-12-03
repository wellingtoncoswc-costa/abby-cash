from datetime import UTC, date, datetime

from sqlalchemy import func, select

from app.assistant.models import ConversationState
from app.domain.accounts.models import Account
from app.domain.bills.models import Bill
from app.domain.bills.recurrence import monthly
from app.domain.recurring.models import RecurringCheck, RecurringItem
from app.domain.recurring.service import create_item
from app.domain.transactions.models import Transaction
from tests.assistant.fakes import intent
from tests.factories import make_account, make_card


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


async def test_paguei_asks_account_or_card_then_launches_the_expense(ana, session, parser):
    sp = ana.user.default_space_id
    await make_account(session, sp, name="Nubank", initial=50_000)
    await make_card(session, ana.user, sp, name="Visa")
    item = await luz(session, ana)
    parser.add(intent("pagar_conta", description="luz"))
    reply = await ana.say("paguei a luz")
    assert reply.startswith("De qual conta ou cartão saiu?")
    assert "Nubank" in reply and "Cartão Visa" in reply and "Carteira" in reply
    assert await count(session, Transaction) == 0  # nada grava antes de escolher
    done = await ana.say("nubank")
    assert done == "✅ Luz · R$ 120,00 · marcada como paga · Conta Nubank"
    tx = await session.scalar(select(Transaction))
    nubank = await session.scalar(select(Account).where(Account.name == "Nubank"))
    assert (tx.type, tx.amount_cents, tx.account_id) == ("expense", 12_000, nubank.id)
    check = await session.scalar(select(RecurringCheck))
    assert (check.item_id, check.due_on, check.transaction_id) == (
        item.id, date(2026, 11, 26), tx.id
    )  # fmt: skip


async def test_paguei_with_card_hint_buys_on_the_card(ana, session, parser):
    sp = ana.user.default_space_id
    await make_account(session, sp, name="Nubank")
    card = await make_card(session, ana.user, sp, name="Visa")
    await luz(session, ana)
    parser.add(intent("pagar_conta", description="luz", card_hint="visa"))
    reply = await ana.say("paguei a luz no visa")
    assert reply == "✅ Luz · R$ 120,00 · marcada como paga · Cartão Visa"
    tx = await session.scalar(select(Transaction))
    assert (tx.card_id, tx.account_id, tx.invoice_id is not None) == (card.id, None, True)


async def test_paguei_with_a_single_account_uses_it_and_the_typed_amount(ana, session, parser):
    await luz(session, ana)  # só a Carteira e nenhum cartão: não há o que perguntar
    parser.add(intent("pagar_conta", description="luz", amount_cents=11_000))
    reply = await ana.say("paguei a luz 110")
    assert reply == "✅ Luz · R$ 110,00 · marcada como paga · Carteira"
    assert (await session.scalar(select(Transaction))).amount_cents == 11_000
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
