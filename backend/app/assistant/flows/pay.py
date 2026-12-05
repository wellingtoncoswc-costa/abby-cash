import difflib
import re
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select

from app.assistant.flows.common import ask, remaining_of
from app.assistant.flows.payment import choose_account, choose_payment
from app.assistant.intents import ParsedIntent
from app.assistant.models import ConversationState
from app.assistant.replies import NO_ACCOUNT, ZERO, options_text
from app.assistant.turn import Draft, Pay, Turn
from app.core.dates import add_months
from app.core.money import format_brl
from app.core.text import fold
from app.domain.bills.models import Bill
from app.domain.payments import pay_bill, pay_invoice
from app.domain.recurring.checklist import check_item, pending_occurrences
from app.domain.recurring.models import RecurringItem
from app.domain.spaces.models import SpaceMember


async def pending(t: Turn) -> list[tuple[Bill, int]]:
    """Contas a pagar (e faturas) em aberto dos espaços do usuário, com o que falta pagar."""
    mine = select(SpaceMember.space_id).where(SpaceMember.user_id == t.user_id)
    bills = await t.session.scalars(
        select(Bill)
        .where(Bill.space_id.in_(mine), Bill.status != "paid")
        .order_by(Bill.due_on)
        .limit(10)
    )
    out = [(b, await remaining_of(t, b)) for b in bills]
    return [(b, rem) for b, rem in out if rem > 0]


_GENERIC = {"paguei", "pago", "quitei", "pagar", "conta", "contas"}


def mentions(text: str, p: ParsedIntent, description: str) -> bool:
    """O texto (ou a dica do modelo) cita a conta? Aproximado, sem acento/caixa."""
    said = set(re.findall(r"\w{3,}", fold(f"{text} {p.description or ''} {p.merchant or ''}")))
    words = set(re.findall(r"\w{3,}", fold(description))) - _GENERIC
    return any(difflib.get_close_matches(w, words, n=1, cutoff=0.8) for w in said - _GENERIC)


async def take_reminded(t: Turn) -> dict[str, list[str]]:
    """Contexto do último round de lembretes (24 h, qualquer canal); consome o contexto."""
    row = await t.session.scalar(
        delete(ConversationState)
        .where(
            ConversationState.user_id == t.user_id, ConversationState.kind == "reminder",
            ConversationState.expires_at > t.now,
        )
        .returning(ConversationState.data)
    )  # fmt: skip
    await t.session.commit()
    return row or {}


async def pay_item(t: Turn, p: ParsedIntent, text: str, data: dict[str, list[str]]) -> str | None:
    """Conta do checklist citada no texto (ou a única lembrada): pergunta a origem e paga.
    None = não achou, segue para faturas/parcelas. Com várias do mesmo nome, a mais antiga.
    # ponytail: janela de 60 dias para trás até o fim do mês"""
    if "fatura" in fold(text):
        return None
    mine = list(
        await t.session.scalars(
            select(SpaceMember.space_id).where(SpaceMember.user_id == t.user_id)
        )
    )
    end = add_months(t.today.replace(day=1), 1) - timedelta(days=1)
    occs = await pending_occurrences(t.session, mine, t.today - timedelta(days=60), end)
    named = [o for o in occs if mentions(text, p, o.description)]
    if not named:
        keys = {tuple(k.split(":")) for k in data.get("last_reminded_items", [])}
        named = [o for o in occs if (str(o.item_id), str(o.due_on)) in keys]
        if len(named) != 1:
            return None
    o = named[0]
    d = Draft(action="pay", p=p, space_id=o.space_id, item_id=o.item_id, due_on=o.due_on)
    return await run_item(t, d)


def _source_options(ctx: Any) -> list[Pay]:
    """Contas e cartões do espaço, para a pergunta "de onde saiu?"."""
    chosen, options = choose_account(ctx, [])
    accounts = [chosen] if chosen is not None else options
    return accounts + [Pay(type="card", id=c.id, label=f"Cartão {c.name}") for c in ctx.cards]


async def run_item(t: Turn, d: Draft) -> str:
    """Paga a conta do checklist: origem = dica (conta ou cartão) -> única opção -> pergunta com
    contas E cartões. Lança despesa na conta ou compra na fatura; o valor dito vence o previsto."""
    assert d.item_id is not None and d.due_on is not None
    ctx = await t.context(d.space_id)  # exige ser membro do espaço da conta
    if d.payment is None:
        if d.p.card_hint or d.p.account_hint:
            chosen, options = choose_payment(ctx, d.p, income=False)
        else:
            options = _source_options(ctx)
            chosen = options[0] if len(options) == 1 else None
        if chosen is None:
            if not options:
                return NO_ACCOUNT
            d.options = options
            return await ask(
                t, d, "payment",
                options_text("De qual conta ou cartão saiu?", [o.label for o in options]),
            )  # fmt: skip
        d.payment = chosen
    by_card = d.payment.type == "card"
    chk = await check_item(
        t.session, actor_id=t.user_id, space_id=d.space_id, item_id=d.item_id, due_on=d.due_on,
        today=t.today, paid_amount_cents=d.p.amount_cents,
        account_id=None if by_card else d.payment.id, card_id=d.payment.id if by_card else None,
    )  # fmt: skip
    item = await t.session.get(RecurringItem, d.item_id)
    name = item.description if item is not None else "Conta"
    value = format_brl(chk.paid_amount_cents)
    return f"✅ {name} · {value} · marcada como paga · {d.payment.label}"


async def _go(t: Turn, p: ParsedIntent, bill: Bill, rem: int) -> str:
    """Paga direto; se o valor dito difere do valor da conta manual, confirma antes."""
    d = Draft(action="pay", p=p, space_id=bill.space_id, bill_id=bill.id)
    if p.amount_cents is not None and bill.invoice_id is None and p.amount_cents != rem:
        question = f"Pagar {bill.description} {format_brl(p.amount_cents)}? Responda sim ou não"
        return await ask(t, d, "confirm", question)
    return await run(t, d)


async def start(t: Turn, p: ParsedIntent, text: str = "") -> str:
    """ponytail: 0 -> aviso; 1 -> quita se o texto cita a conta, senão pergunta; várias -> lista.
    Lembretes recentes são candidatas, mas uma conta citada no texto sempre vence."""
    if p.amount_cents is not None and p.amount_cents <= 0:
        return ZERO
    data = await take_reminded(t)
    if (done := await pay_item(t, p, text, data)) is not None:
        return done
    items = await pending(t)
    reminded = {UUID(i) for i in data.get("last_reminded_bill_ids", [])} if items else set()
    named = [i for i in items if mentions(text, p, i[0].description)]
    if reminded and not named:
        items = [i for i in items if i[0].id in reminded] or items
        if len(items) == 1:
            return await _go(t, p, *items[0])
    elif named and reminded:
        items = named
    if (
        len(named) > 1
        and (loan := named[0][0].loan_id)
        and all(b.loan_id == loan for b, _ in named)
    ):
        items = named[:1]  # parcelas do mesmo financiamento: quita a mais antiga em aberto
    if len(items) > 1 and "fatura" in fold(text):
        items = [i for i in items if i[0].invoice_id] or items
    if not items:
        return "Não encontrei contas em aberto."
    if len(items) == 1:
        bill, rem = items[0]
        if mentions(text, p, bill.description):
            return await _go(t, p, bill, rem)
        d = Draft(action="pay", p=p, space_id=bill.space_id, bill_id=bill.id)
        question = f"Pagar {bill.description} {format_brl(rem)}? Responda sim ou não"
        return await ask(t, d, "confirm", question)
    options = [
        Pay(
            type="bill", id=b.id,
            label=f"{b.description} · vence {b.due_on:%d/%m} · {format_brl(rem)}",
        )
        for b, rem in items
    ]  # fmt: skip
    d = Draft(action="pay", p=p, space_id=items[0][0].space_id, options=options)
    return await ask(
        t, d, "pick_bill", options_text("Qual conta você pagou?", [o.label for o in options])
    )


async def run(t: Turn, d: Draft) -> str:
    """Quita a conta escolhida: origem = dica -> padrão -> pergunta; valor = o que falta."""
    if d.item_id is not None:
        return await run_item(t, d)
    bill = await t.session.get(Bill, d.bill_id)
    if bill is None:
        return "Não encontrei essa conta."
    description, due_invoice, space_id = bill.description, bill.invoice_id, bill.space_id
    ctx = await t.context(space_id)  # exige ser membro do espaço da conta
    if d.payment is None:
        hints = [d.p.account_hint] if d.p.account_hint else []
        chosen, options = choose_account(ctx, hints)
        if chosen is None:
            if not options:
                return NO_ACCOUNT
            d.options = options
            return await ask(
                t, d, "payment", options_text("De qual conta saiu?", [o.label for o in options])
            )
        d.payment = chosen
    if due_invoice is not None:
        amount = d.p.amount_cents or await remaining_of(t, bill)
        tx = await pay_invoice(
            t.session, actor_id=t.user_id, invoice_id=due_invoice, account_id=d.payment.id,
            paid_on=t.today, amount_cents=amount, origin=t.channel,
            source_message_id=t.message_id,
        )  # fmt: skip
    else:
        tx = await pay_bill(
            t.session, actor_id=t.user_id, bill_id=bill.id, account_id=d.payment.id,
            paid_on=t.today, amount_cents=d.p.amount_cents,
            origin=t.channel, source_message_id=t.message_id,
        )  # fmt: skip
    left = await remaining_of(t, bill)
    tail = f"\nFalta {format_brl(left)}." if left > 0 else ""
    return (
        f"✅ Paguei {format_brl(tx.amount_cents)} · {description} · hoje · {d.payment.label}{tail}"
    )
