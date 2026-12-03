from datetime import UTC, date, datetime

import pytest
from sqlalchemy import func, select

from app.assistant.models import ConversationState
from app.channels import registry
from app.domain.bills.models import Bill, BillReminderSent
from app.domain.bills.recurrence import monthly
from app.jobs.bills import send_bill_reminders
from tests.assistant.fakes import FakeAdapter
from tests.factories import make_account, make_bill, make_family, make_link, make_user


@pytest.fixture
def tg(monkeypatch) -> FakeAdapter:
    fake = FakeAdapter()
    monkeypatch.setitem(registry._adapters, "telegram", fake)
    return fake


@pytest.fixture
async def ana(session, tg):
    u = await make_user(session, "ana@x.com")
    await make_link(session, u, "111")
    return u


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)  # BRT = UTC-3


async def bill(session, u, due: date, **kw) -> Bill:
    return await make_bill(session, u, amount_cents=15_000, due_on=due, **kw)


async def test_reminder_sent_once_day_before_and_due_day(session, ana, tg):
    await bill(session, ana, date(2026, 11, 26))
    for _ in range(3):  # 25/11 10:00 BRT, três ciclos
        await send_bill_reminders({}, now=at(25, 13))
    assert [t for _, t in tg.sent] == ["🔔 Amanhã vence: Luz · R$ 150,00."]
    await send_bill_reminders({}, now=at(26, 12, 15))
    await send_bill_reminders({}, now=at(26, 12, 30))
    assert [t for _, t in tg.sent][1] == "🔔 Hoje vence: Luz · R$ 150,00."
    assert len(tg.sent) == 2
    st = await session.scalar(select(ConversationState).where(ConversationState.kind == "reminder"))
    assert st is not None and st.data["last_reminded_bill_ids"]


async def test_reminder_respects_user_timezone(session, ana, tg):
    ana.tz = "Asia/Tokyo"  # UTC+9: 09:00 local = 00:00 UTC
    await session.commit()
    await bill(session, ana, date(2026, 11, 26))
    await send_bill_reminders({}, now=at(24, 23, 30))  # 08:30 em Tóquio, ainda não
    assert tg.sent == []
    await send_bill_reminders({}, now=at(25, 0, 15))  # 09:15 em Tóquio, véspera do vencimento
    assert len(tg.sent) == 1


async def test_overdue_notice_next_day(session, ana, tg):
    await bill(session, ana, date(2026, 11, 24))
    await send_bill_reminders({}, now=at(25, 13))
    assert tg.sent[0][1].startswith("⚠️ Venceu ontem: Luz")
    await send_bill_reminders({}, now=at(26, 13))  # D+2: sem novo aviso
    assert len(tg.sent) == 1


async def test_paid_skipped_and_all_members_when_no_responsible(session, tg):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    await make_link(session, a, "1")
    await make_link(session, b, "2")
    fam = await make_family(session, a, b)
    due = date(2026, 11, 26)
    paid = await make_bill(
        session, a, space_id=fam.id, description="Paga", amount_cents=100, due_on=due
    )
    paid.status = "paid"
    await make_bill(session, a, space_id=fam.id, description="Net", amount_cents=100, due_on=due)
    await make_bill(
        session,
        a,
        space_id=fam.id,
        description="Só do A",
        amount_cents=100,
        due_on=due,
        responsible_user_id=a.id,
    )
    await session.commit()
    await send_bill_reminders({}, now=at(25, 13))
    got = sorted((e, t.split(": ")[1][:6]) for e, t in tg.sent)
    assert got == [("1", "Net · "), ("1", "Só do "), ("2", "Net · ")]


async def test_one_failing_user_does_not_block_others(session, tg, monkeypatch):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    await make_link(session, a, "1")
    await make_link(session, b, "2")
    for u in (a, b):
        await bill(session, u, date(2026, 11, 26))
    real = tg.send_text

    async def flaky(ext, text):
        if ext == "1":
            raise RuntimeError("boom")
        await real(ext, text)

    monkeypatch.setattr(tg, "send_text", flaky)
    await send_bill_reminders({}, now=at(25, 13))
    assert [e for e, _ in tg.sent] == ["2"]
    assert (
        await session.scalar(select(func.count()).select_from(BillReminderSent)) == 1
    )  # falha libera


async def test_checklist_item_reminders_once_per_kind_and_paid_is_silent(session, ana, tg):
    from app.domain.recurring.checklist import check_item
    from app.domain.recurring.models import RecurringReminderSent
    from app.domain.recurring.service import create_item

    def new(description, cents, type="expense"):
        return create_item(
            session, actor_id=ana.id, space_id=ana.default_space_id, type=type,
            description=description, amount_cents=cents, rule=monthly(26),
            starts_on=date(2026, 11, 1),
        )  # fmt: skip

    luz = await new("Conta de luz", 12_000)
    pago = await new("Água", 5_000)
    await new("Salário", 900_000, "income")  # receita não gera lembrete
    acc = await make_account(session, ana.default_space_id)
    await check_item(
        session, actor_id=ana.id, space_id=ana.default_space_id, item_id=pago.id,
        due_on=date(2026, 11, 26), today=date(2026, 11, 25), account_id=acc.id,
    )  # fmt: skip
    await send_bill_reminders({}, now=at(25, 13))  # véspera, depois das 09:00
    await send_bill_reminders({}, now=at(25, 14))  # outro ciclo: sem repetir
    assert [t for _, t in tg.sent] == ["🔔 Amanhã vence: Conta de luz · R$ 120,00."]
    rows = list(await session.scalars(select(RecurringReminderSent)))
    assert [(r.item_id, r.kind) for r in rows] == [(luz.id, "day_before")]
    st = await session.scalar(select(ConversationState))
    assert st is not None and st.data["last_reminded_items"] == [f"{luz.id}:2026-11-26"]
