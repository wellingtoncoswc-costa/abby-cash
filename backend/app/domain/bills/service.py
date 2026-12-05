from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.bills.models import Bill
from app.domain.spaces.access import require_member


async def list_bills(
    session: AsyncSession, *, viewer_id: UUID, space_id: UUID, status: str | None = None,
    start: date | None = None, end: date | None = None,
) -> list[Bill]:  # fmt: skip
    await require_member(session, viewer_id, space_id)
    q = select(Bill).where(Bill.space_id == space_id)
    if status is not None:
        q = q.where(Bill.status == status)
    if start is not None:
        q = q.where(Bill.due_on >= start)
    if end is not None:
        q = q.where(Bill.due_on <= end)
    return list(await session.scalars(q.order_by(Bill.due_on, Bill.created_at)))
