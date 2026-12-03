from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import case, delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import add_months
from app.domain.accounts.access import use_account
from app.domain.accounts.statement import Statement, build_statement
from app.domain.attachments import delete_unreferenced, remove_files
from app.domain.audit import audit, snap
from app.domain.bills.models import Bill, BillReminderSent
from app.domain.bills.status import invoice_paid, refresh_status
from app.domain.cards.billing import (
    InvoiceDates,
    invoice_dates_for_month,
    invoice_dates_for_purchase,
    split_installments,
)
from app.domain.cards.models import CreditCard, Invoice
from app.domain.errors import DomainError
from app.domain.spaces.access import is_member, require_member, require_owner
from app.domain.transactions.models import Transaction
from app.domain.transactions.rules import check_common

MAX_INSTALLMENTS = 48


async def create_card(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, name: str, closing_day: int,
    due_day: int, limit_cents: int | None = None, payment_account_id: UUID | None = None,
) -> CreditCard:  # fmt: skip
    await require_member(session, actor_id, space_id)
    if not (1 <= closing_day <= 31 and 1 <= due_day <= 31):
        raise DomainError("invalid_day")
    if limit_cents is not None and limit_cents <= 0:
        raise DomainError("amount_must_be_positive")
    if payment_account_id is not None:
        await use_account(session, actor_id, payment_account_id)
    card = CreditCard(
        space_id=space_id, name=name, closing_day=closing_day, due_day=due_day,
        limit_cents=limit_cents, payment_account_id=payment_account_id,
    )  # fmt: skip
    session.add(card)
    await session.flush()
    audit(session, actor_id, "card.create", "card", card.id, {"space_id": str(space_id)})
    await session.commit()
    return card


async def use_card(session: AsyncSession, actor_id: UUID, card_id: UUID) -> CreditCard:
    """Cartão que o autor pode usar: membro do espaço dono do cartão (spec 14.1), senão 403."""
    card = await session.get(CreditCard, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="card_not_found")
    if not await is_member(session, actor_id, card.space_id):
        raise HTTPException(status_code=403, detail="card_forbidden")
    return card


async def visible_card(session: AsyncSession, viewer_id: UUID, card_id: UUID) -> CreditCard:
    card = await session.get(CreditCard, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="not_found")
    await require_member(session, viewer_id, card.space_id)
    return card


async def visible_invoice(
    session: AsyncSession, viewer_id: UUID, invoice_id: UUID
) -> tuple[Invoice, CreditCard]:
    inv = await session.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="not_found")
    card = await visible_card(session, viewer_id, inv.card_id)
    return inv, card


async def invoice_total(session: AsyncSession, invoice_id: UUID) -> int:
    """Compras menos créditos/estornos da fatura (inclui os de espaços privados para quem vê).
    Pode ser negativo (crédito a favor); pagamentos (transferências) não entram."""
    signed = case((Transaction.type == "expense", Transaction.amount_cents),
                  else_=-Transaction.amount_cents)  # fmt: skip
    total = await session.scalar(
        select(func.coalesce(func.sum(signed), 0)).where(
            Transaction.invoice_id == invoice_id, Transaction.type.in_(("expense", "income"))
        )
    )
    return int(total or 0)


async def _settled(session: AsyncSession, invoice_id: UUID) -> bool:
    return bool(
        await session.scalar(
            select(Bill.settled_historical_at).where(Bill.invoice_id == invoice_id)
        )
    )


async def invoice_remaining(session: AsyncSession, invoice_id: UUID) -> int:
    if await _settled(session, invoice_id):  # baixa histórica: nada a pagar
        return 0
    return await invoice_total(session, invoice_id) - await invoice_paid(session, invoice_id)


async def invoice_summary(session: AsyncSession, invoice: Invoice) -> dict[str, Any]:
    total = await invoice_total(session, invoice.id)
    paid = await invoice_paid(session, invoice.id)
    bill = await session.scalar(select(Bill).where(Bill.invoice_id == invoice.id))
    settled = bill is not None and bill.settled_historical_at is not None
    return {
        "total_cents": total, "paid_cents": paid, "remaining_cents": 0 if settled else total - paid,
        "status": bill.status if bill else "open",
    }  # fmt: skip


async def get_or_create_invoice(
    session: AsyncSession, card: CreditCard, dates: InvoiceDates
) -> Invoice:
    # corrida (mesma fatura em compras simultâneas): INSERT ... ON CONFLICT DO NOTHING e relê;
    # a perdedora espera o commit da vencedora, então vê a fatura e a conta espelho dela
    await session.execute(
        pg_insert(Invoice)
        .values(card_id=card.id, closing_on=dates.closing, due_on=dates.due)
        .on_conflict_do_nothing(constraint="uq_invoices_card_closing")
    )
    inv = await session.scalar(
        select(Invoice)
        .where(Invoice.card_id == card.id, Invoice.closing_on == dates.closing)
        .execution_options(populate_existing=True)
    )
    assert inv is not None
    await session.execute(
        pg_insert(Bill)
        .values(
            space_id=card.space_id, kind="invoice", amount_cents=0, due_on=dates.due,
            description=f"Fatura {card.name} {dates.closing:%m/%Y}", invoice_id=inv.id,
        )
        .on_conflict_do_nothing(index_elements=[Bill.invoice_id])
    )  # fmt: skip
    return inv


async def sync_invoice_bill(session: AsyncSession, invoice: Invoice) -> None:
    """Mantém a conta espelho = total da fatura (chamar após gravar/alterar compras)."""
    bill = await session.scalar(
        select(Bill)
        .where(Bill.invoice_id == invoice.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )  # trava antes de somar: compras simultâneas não sobrescrevem o total com valor velho
    assert bill is not None
    bill.amount_cents = max(0, await invoice_total(session, invoice.id))  # crédito: nada a pagar
    bill.due_on = invoice.due_on
    await refresh_status(session, bill)


async def _locked_invoice_bill(
    session: AsyncSession, actor_id: UUID, invoice_id: UUID
) -> tuple[Invoice, Bill]:
    inv, _ = await visible_invoice(session, actor_id, invoice_id)  # 404 se não for membro
    bill = await session.scalar(
        select(Bill)
        .where(Bill.invoice_id == inv.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert bill is not None
    return inv, bill


async def settle_invoice(session: AsyncSession, *, actor_id: UUID, invoice_id: UUID) -> Invoice:
    """Baixa histórica: a fatura já estava paga antes do cadastro; sem lançamento. Idempotente."""
    inv, bill = await _locked_invoice_bill(session, actor_id, invoice_id)
    if bill.settled_historical_at is None:
        if await invoice_paid(session, inv.id) > 0:
            raise HTTPException(status_code=409, detail="invoice_paid_real")
        bill.settled_historical_at = datetime.now(UTC)
        bill.status = "paid"
        audit(session, actor_id, "invoice.settle", "invoice", inv.id, {})
        await session.commit()
    return inv


async def unsettle_invoice(session: AsyncSession, *, actor_id: UUID, invoice_id: UUID) -> Invoice:
    """Desfaz a baixa histórica (volta a aberta). Idempotente."""
    inv, bill = await _locked_invoice_bill(session, actor_id, invoice_id)
    if bill.settled_historical_at is not None:
        bill.settled_historical_at = None
        await refresh_status(session, bill)
        audit(session, actor_id, "invoice.unsettle", "invoice", inv.id, {})
        await session.commit()
    return inv


async def register_card_purchase(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, card_id: UUID, amount_cents: int,
    occurred_on: date, installments: int = 1, description: str = "", merchant: str | None = None,
    category_id: UUID | None = None, origin: str = "web", source_message_id: str | None = None,
    attachment_id: UUID | None = None,
) -> list[Transaction]:  # fmt: skip
    """`occurred_on` é o dia local do usuário. Cada parcela vai para a sua fatura."""
    await check_common(
        session, actor_id=actor_id, space_id=space_id, type="expense", amount_cents=amount_cents,
        category_id=category_id, occurred_on=occurred_on,
    )  # fmt: skip
    if not 1 <= installments <= MAX_INSTALLMENTS:
        raise DomainError("invalid_installments")
    card = await use_card(session, actor_id, card_id)
    parts = split_installments(amount_cents, installments)
    first = invoice_dates_for_purchase(card.closing_day, card.due_day, occurred_on)
    group = uuid4() if installments > 1 else None
    txs: list[Transaction] = []
    invoices: dict[UUID, Invoice] = {}
    for i, part in enumerate(parts):
        month = add_months(first.closing.replace(day=1), i)
        dates = invoice_dates_for_month(card.closing_day, card.due_day, month.year, month.month)
        inv = await get_or_create_invoice(session, card, dates)
        invoices[inv.id] = inv
        tx = Transaction(
            space_id=space_id, type="expense", amount_cents=part, occurred_on=occurred_on,
            description=description, merchant=merchant, category_id=category_id,
            card_id=card.id, invoice_id=inv.id, installment_group_id=group,
            installment_number=i + 1 if group else None,
            installment_total=installments if group else None,
            created_by=actor_id, origin=origin, source_message_id=source_message_id,
            attachment_id=attachment_id,
        )  # fmt: skip
        session.add(tx)
        txs.append(tx)
    await session.flush()
    for inv in invoices.values():
        await sync_invoice_bill(session, inv)
    audit(
        session,
        actor_id,
        "card.purchase",
        "card",
        card.id,
        {"space_id": str(space_id), "amount_cents": amount_cents, "installments": installments},
    )
    await session.commit()
    return txs


async def register_card_credit(
    session: AsyncSession, *, actor_id: UUID, card_id: UUID, amount_cents: int,
    occurred_on: date, description: str = "",
) -> Transaction:  # fmt: skip
    """Estorno/crédito no cartão: abate a fatura do dia (pode deixá-la negativa)."""
    card = await use_card(session, actor_id, card_id)
    await check_common(
        session, actor_id=actor_id, space_id=card.space_id, type="income",
        amount_cents=amount_cents, category_id=None, occurred_on=occurred_on,
    )  # fmt: skip
    dates = invoice_dates_for_purchase(card.closing_day, card.due_day, occurred_on)
    inv = await get_or_create_invoice(session, card, dates)
    tx = Transaction(
        space_id=card.space_id, type="income", amount_cents=amount_cents, occurred_on=occurred_on,
        description=description or "Crédito no cartão", card_id=card.id, invoice_id=inv.id,
        created_by=actor_id, origin="web",
    )  # fmt: skip
    session.add(tx)
    await session.flush()
    await sync_invoice_bill(session, inv)
    audit(session, actor_id, "card.credit", "card", card.id,
          {"space_id": str(card.space_id), "amount_cents": amount_cents})  # fmt: skip
    await session.commit()
    return tx


async def register_invoice_total(
    session: AsyncSession, *, actor_id: UUID, card_id: UUID, year: int, month: int,
    total_cents: int,
) -> Invoice:  # fmt: skip
    """Fatura pelo total: uma compra "Fatura MM/AAAA" no dia do fechamento (compra no dia do
    fechamento cai na fatura que fecha). `month` = mês de FECHAMENTO."""
    card = await use_card(session, actor_id, card_id)
    dates = invoice_dates_for_month(card.closing_day, card.due_day, year, month)
    txs = await register_card_purchase(
        session, actor_id=actor_id, space_id=card.space_id, card_id=card.id,
        amount_cents=total_cents, occurred_on=dates.closing,
        description=f"Fatura {month:02d}/{year}",
    )  # fmt: skip
    inv = await session.get(Invoice, txs[0].invoice_id)
    assert inv is not None
    return inv


async def delete_invoice(session: AsyncSession, *, actor_id: UUID, invoice_id: UUID) -> None:
    """Só o dono do espaço do cartão. Apaga a fatura e os lançamentos dela (compras, créditos e
    pagamentos: o saldo das contas volta ao que era). Outras parcelas de compras parceladas ficam.
    Recusa se houver lançamento de outro espaço (compra privada de um membro, pagamento por conta
    pessoal): apagar mexeria em dado dele."""
    inv, card = await visible_invoice(session, actor_id, invoice_id)
    await require_owner(session, actor_id, card.space_id)
    bill = await session.scalar(select(Bill).where(Bill.invoice_id == inv.id).with_for_update())
    txs = list(await session.scalars(select(Transaction).where(Transaction.invoice_id == inv.id)))
    if any(t.space_id != card.space_id for t in txs):
        raise DomainError("invoice_has_other_spaces")
    attachment_ids = {t.attachment_id for t in txs if t.attachment_id is not None}
    for t in txs:
        await session.delete(t)
    await session.flush()  # lançamentos primeiro: apontam para a fatura e a conta espelho
    if bill is not None:
        await session.execute(delete(BillReminderSent).where(BillReminderSent.bill_id == bill.id))
        await session.delete(bill)
    await session.delete(inv)
    await session.flush()
    audit(session, actor_id, "invoice.delete", "invoice", inv.id,
          {"space_id": str(card.space_id), "transactions": len(txs)})  # fmt: skip
    paths = await delete_unreferenced(session, attachment_ids)
    await session.commit()
    remove_files(paths)


async def invoice_statement(session: AsyncSession, viewer_id: UUID, invoice_id: UUID) -> Statement:
    """Compras da fatura; as de espaços de que o visualizador não é membro viram agregado."""
    inv, _ = await visible_invoice(session, viewer_id, invoice_id)
    txs = await session.scalars(
        select(Transaction)
        .where(Transaction.invoice_id == inv.id, Transaction.type.in_(("expense", "income")))
        .order_by(Transaction.occurred_on, Transaction.created_at)
    )  # crédito/estorno entra com sinal negativo
    rows = [(t, t.amount_cents if t.type == "expense" else -t.amount_cents) for t in txs]
    return await build_statement(session, viewer_id, rows)


async def update_card(
    session: AsyncSession, *, actor_id: UUID, card_id: UUID, fields: dict[str, Any]
) -> CreditCard:
    """fields: só as chaves enviadas. Mudar fechamento/vencimento não move compras já lançadas."""
    card = await visible_card(session, actor_id, card_id)
    await require_owner(session, actor_id, card.space_id)
    before = snap(card, fields)
    for k in ("closing_day", "due_day"):
        if k in fields and not 1 <= fields[k] <= 31:
            raise DomainError("invalid_day")
    if fields.get("limit_cents") is not None and fields["limit_cents"] <= 0:
        raise DomainError("amount_must_be_positive")
    if fields.get("payment_account_id") is not None:
        await use_account(session, actor_id, fields["payment_account_id"])
    for k, v in fields.items():
        setattr(card, k, v)
    audit(session, actor_id, "card.update", "card", card.id,
          {"space_id": str(card.space_id), "before": before,
           "after": snap(card, fields)})  # fmt: skip
    await session.commit()
    return card


async def delete_card(session: AsyncSession, *, actor_id: UUID, card_id: UUID) -> None:
    """Só o dono do espaço; recusa cartão com faturas/compras (sem arquivar)."""
    card = await visible_card(session, actor_id, card_id)
    await require_owner(session, actor_id, card.space_id)
    used = await session.scalar(
        select(
            exists().where(Invoice.card_id == card.id)
            | exists().where(Transaction.card_id == card.id)
        )
    )
    if used:
        raise DomainError("card_in_use")
    audit(session, actor_id, "card.delete", "card", card.id, {"space_id": str(card.space_id)})
    await session.delete(card)
    await session.commit()
