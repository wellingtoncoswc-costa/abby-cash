from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.api.schemas import BillOut, Cents, TransactionOut
from app.core.dates import local_today
from app.core.serialize import row
from app.domain.bills.service import list_bills
from app.domain.payments import pay_bill, pay_invoice

router = APIRouter(tags=["bills"])


class PayBillIn(BaseModel):
    account_id: UUID  # obrigatório: todo pagamento tem conta de origem (pode ser a carteira)
    amount_cents: Cents | None = None  # padrão: o que falta
    paid_on: date | None = None


class PayInvoiceIn(BaseModel):
    account_id: UUID
    amount_cents: Cents
    paid_on: date | None = None


@router.get("/spaces/{space_id}/bills", response_model=list[BillOut])
async def list_(
    space_id: UUID, user: CurrentUser, session: Session, status: str | None = None,
    start: date | None = None, end: date | None = None,
) -> list[dict[str, Any]]:  # fmt: skip
    bills = await list_bills(
        session, viewer_id=user.id, space_id=space_id, status=status, start=start, end=end
    )
    return [row(b) for b in bills]


@router.post("/bills/{bill_id}/payments", status_code=201, response_model=TransactionOut)
async def pay(
    bill_id: UUID, body: PayBillIn, user: CurrentUser, session: Session
) -> dict[str, Any]:
    tx = await pay_bill(
        session, actor_id=user.id, bill_id=bill_id, account_id=body.account_id,
        paid_on=body.paid_on or local_today(user.tz), amount_cents=body.amount_cents,
    )  # fmt: skip
    return row(tx)


@router.post("/invoices/{invoice_id}/payments", status_code=201, response_model=TransactionOut)
async def pay_inv(
    invoice_id: UUID, body: PayInvoiceIn, user: CurrentUser, session: Session
) -> dict[str, Any]:
    tx = await pay_invoice(
        session, actor_id=user.id, invoice_id=invoice_id, account_id=body.account_id,
        paid_on=body.paid_on or local_today(user.tz), amount_cents=body.amount_cents,
    )  # fmt: skip
    return row(tx)
