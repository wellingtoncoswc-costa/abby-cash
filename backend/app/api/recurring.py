from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser, Session
from app.api.schemas import Cents
from app.core.dates import local_today
from app.domain.bills.recurrence import Recurrence
from app.domain.recurring import checklist as cl
from app.domain.recurring import service as svc

router = APIRouter(tags=["recurring"])
Day = Annotated[int, Field(strict=True, ge=1, le=31)]


class RuleIn(BaseModel):
    kind: Literal["monthly", "yearly", "every_n_months"]
    day: Day
    month: Annotated[int, Field(strict=True, ge=1, le=12)] | None = None  # só yearly
    n: Annotated[int, Field(strict=True, ge=1, le=120)] = 1  # só every_n_months

    def rule(self) -> Recurrence:
        return Recurrence(self.kind, self.day, month=self.month, n=self.n)


class RecurringIn(BaseModel):
    type: Literal["expense", "income"]
    description: str = Field(min_length=1, max_length=200)
    amount_cents: Cents
    category_id: UUID | None = None
    rule: RuleIn | None = None  # sem regra = ocorrência única em starts_on
    starts_on: date
    ends_on: date | None = None
    responsible_user_id: UUID | None = None


class RecurringPatch(BaseModel):
    description: str | None = Field(default=None, min_length=1, max_length=200)
    amount_cents: Cents | None = None
    category_id: UUID | None = None
    rule: RuleIn | None = None
    ends_on: date | None = None  # null remove o fim
    active: bool | None = None
    responsible_user_id: UUID | None = None


class RecurringOut(BaseModel):
    id: UUID
    space_id: UUID
    type: str
    description: str
    amount_cents: int
    category_id: UUID | None
    rule: dict[str, Any] | None
    starts_on: date
    ends_on: date | None
    active: bool
    responsible_user_id: UUID | None
    next_due_on: date | None


class ChecklistRowOut(BaseModel):
    item_id: UUID | None  # None nas parcelas de financiamento/consórcio (kind="loan")
    description: str
    category_id: UUID | None
    due_on: date
    amount_cents: int
    paid_amount_cents: int | None
    paid_on: date | None
    status: Literal["pending", "paid", "overdue"]
    kind: Literal["item", "loan"]
    bill_id: UUID | None  # parcela já gerada: paga por POST /bills/{id}/payments
    loan_kind: str | None  # financing | consortium


class ChecklistTotalsOut(BaseModel):
    expected_cents: int
    paid_cents: int
    remaining_cents: int
    count: int
    paid_count: int


class ChecklistSectionOut(BaseModel):
    items: list[ChecklistRowOut]
    totals: ChecklistTotalsOut


class ChecklistOut(BaseModel):
    month: date
    expense: ChecklistSectionOut
    income: ChecklistSectionOut


class CheckIn(BaseModel):
    account_id: UUID | None = None  # de onde saiu (despesa) / onde entrou (receita)
    card_id: UUID | None = None  # só despesa: vira compra na fatura do cartão
    paid_amount_cents: Cents | None = None  # padrão: o valor previsto
    paid_on: date | None = None  # padrão: hoje no fuso do usuário


class CheckOut(BaseModel):
    item_id: UUID
    due_on: date
    paid_amount_cents: int
    paid_on: date


def _out(item: Any, next_due_on: date | None) -> dict[str, Any]:
    cols = ("id space_id type description amount_cents category_id rule starts_on "
            "ends_on active responsible_user_id").split()  # fmt: skip
    return {c: getattr(item, c) for c in cols} | {"next_due_on": next_due_on}


@router.post("/spaces/{space_id}/recurring", status_code=201, response_model=RecurringOut)
async def create(
    space_id: UUID, body: RecurringIn, user: CurrentUser, session: Session
) -> dict[str, Any]:
    item = await svc.create_item(
        session, actor_id=user.id, space_id=space_id, type=body.type,
        description=body.description, amount_cents=body.amount_cents,
        category_id=body.category_id, rule=body.rule.rule() if body.rule else None,
        starts_on=body.starts_on, ends_on=body.ends_on,
        responsible_user_id=body.responsible_user_id,
    )  # fmt: skip
    return _out(item, svc.next_due(item, local_today(user.tz)))


@router.get("/spaces/{space_id}/recurring", response_model=list[RecurringOut])
async def list_(space_id: UUID, user: CurrentUser, session: Session) -> list[dict[str, Any]]:
    rows = await svc.list_items(
        session, viewer_id=user.id, space_id=space_id, today=local_today(user.tz)
    )
    return [_out(r["item"], r["next_due_on"]) for r in rows]


@router.patch("/spaces/{space_id}/recurring/{item_id}", response_model=RecurringOut)
async def patch(
    space_id: UUID, item_id: UUID, body: RecurringPatch, user: CurrentUser, session: Session
) -> dict[str, Any]:
    fields = body.model_dump(exclude_unset=True)
    for k in ("description", "amount_cents", "rule", "active"):
        if k in fields and fields[k] is None:
            del fields[k]
    if "rule" in fields:
        fields["rule"] = body.rule.rule()  # type: ignore[union-attr]
    item = await svc.update_item(
        session, actor_id=user.id, space_id=space_id, item_id=item_id, fields=fields
    )
    return _out(item, svc.next_due(item, local_today(user.tz)))


@router.delete("/spaces/{space_id}/recurring/{item_id}", status_code=204)
async def delete(space_id: UUID, item_id: UUID, user: CurrentUser, session: Session) -> None:
    await svc.delete_item(session, actor_id=user.id, space_id=space_id, item_id=item_id)


@router.get("/spaces/{space_id}/recurring/checklist", response_model=ChecklistOut)
async def checklist(
    space_id: UUID, user: CurrentUser, session: Session,
    month: Annotated[str, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")],
) -> dict[str, Any]:  # fmt: skip
    return await cl.checklist(
        session, viewer_id=user.id, space_id=space_id,
        month=date.fromisoformat(f"{month}-01"), today=local_today(user.tz),
    )  # fmt: skip


@router.put("/spaces/{space_id}/recurring/{item_id}/checks/{due_on}", response_model=CheckOut)
async def check(
    space_id: UUID, item_id: UUID, due_on: date, user: CurrentUser, session: Session,
    body: CheckIn | None = None,
) -> dict[str, Any]:  # fmt: skip
    body = body or CheckIn()
    c = await cl.check_item(
        session, actor_id=user.id, space_id=space_id, item_id=item_id, due_on=due_on,
        today=local_today(user.tz), account_id=body.account_id, card_id=body.card_id,
        paid_amount_cents=body.paid_amount_cents, paid_on=body.paid_on,
    )  # fmt: skip
    return {"item_id": c.item_id, "due_on": c.due_on, "paid_amount_cents": c.paid_amount_cents,
            "paid_on": c.paid_on}  # fmt: skip


@router.delete("/spaces/{space_id}/recurring/{item_id}/checks/{due_on}", status_code=204)
async def uncheck(
    space_id: UUID, item_id: UUID, due_on: date, user: CurrentUser, session: Session
) -> None:
    await cl.uncheck_item(
        session, actor_id=user.id, space_id=space_id, item_id=item_id, due_on=due_on
    )
