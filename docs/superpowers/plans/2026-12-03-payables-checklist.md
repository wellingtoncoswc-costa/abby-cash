# Contas a pagar/receber como checklist mensal — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Contas a pagar e a receber viram um checklist por mês com dashboard próprio; marcar como pago não cria lançamento nem mexe em saldo/relatórios.

**Architecture:** Evolui `recurring_items` (sem `account_id`, `rule` opcional, `responsible_user_id`) e troca `recurring_postings` por `recurring_checks`. Os meses do checklist saem de `occurrences()` (sem linhas futuras). `Bill` fica só para fatura e parcelas de empréstimo. Lembretes, resumo semanal, chat e relatório "próximos vencimentos" passam a ler o checklist por `pending_occurrences()`.

**Tech Stack:** FastAPI + SQLAlchemy async + Alembic + ARQ (uv), Vite React TS (vitest), Postgres 16.

Spec: `docs/superpowers/specs/2026-12-03-payables-checklist-design.md`.

**Decisões do plano (refinam o spec):**
- `pay_bill` **permanece** só para parcelas de empréstimo (`Bill.loan_id`), pois elas pagam por `/bills/{id}/payments`. Saem `create_bill`, `update_bill`, `delete_bill` e a geração de recorrentes.
- Projeções **não mudam de cálculo** (o checklist não mexe no saldo, então as ocorrências futuras seguem contando); só deixam de depender de `account_id`.
- Rota de marcar: `PUT/DELETE /spaces/{id}/recurring/{item_id}/checks/{due_on}`; `month` do checklist é `YYYY-MM`.
- Duas migrações para manter cada tarefa verde: **A** (aditiva, Task 1) e **B** (remoções, Task 7).
- Só o dono cadastra (inclusive pelo chat); qualquer membro marca/desmarca.
- Sem UI de pausar nesta versão (pausar = definir término); `active` continua na API.

**Convenções:** commits em inglês, Conventional Commits, terminando com `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Rodar sempre de `backend/`: `uv run pytest`, `uv run ruff check . && uv run ruff format --check . && uv run mypy app`. Infra de teste: `docker compose -f infra/docker-compose.dev.yml up -d postgres redis`.

---

## Mapa de arquivos

| Arquivo | Ação |
|---|---|
| `backend/app/domain/recurring/models.py` | `RecurringItem` ajustado; + `RecurringCheck`, `RecurringReminderSent`; − `RecurringPosting` (Task 7) |
| `backend/migrations/versions/<A>_payables_checklist_add.py` | novo (Task 1) |
| `backend/migrations/versions/<B>_payables_checklist_drop.py` | novo (Task 7) |
| `backend/app/domain/recurring/service.py` | `occurrences`, `create_item`, `update_item` ajustados; − `post_due`, `projection` |
| `backend/app/domain/recurring/checklist.py` | novo: `checklist`, `check_item`, `uncheck_item`, `pending_occurrences`, `Occ` |
| `backend/app/api/recurring.py` | schemas ajustados; endpoints do checklist; − projection |
| `backend/app/jobs/recurring.py`, `backend/app/worker.py` | removidos/ajustado (Task 2) |
| `backend/app/jobs/bills.py`, `backend/app/jobs/digest.py` | lembretes e resumo leem o checklist (Task 5); − geração (Task 7) |
| `backend/app/domain/reports/service.py` | "próximos 30 dias" + checklist (Task 5) |
| `backend/app/assistant/flows/pay.py`, `extras.py`, `common.py` | chat marca o item; "nova conta" cria item (Task 6) |
| `backend/app/domain/bills/*`, `backend/app/api/bills.py`, `backend/app/domain/payments.py` | remoção do legado manual (Task 7) |
| `web/src/pages/payables.tsx` | novo: checklist + dashboard |
| `web/src/pages/billing.tsx`, `recurring.tsx`, `dashboard.tsx`, `router.tsx`, `api/types.ts`, `api/schema.d.ts` | ajustes/remoções (Task 8) |
| `CLAUDE.md`, spec | docs (Task 9) |

---

### Task 1: Schema aditivo (migração A + modelos)

**Files:**
- Modify: `backend/app/domain/recurring/models.py`
- Create: `backend/migrations/versions/b1c2d3e4f5a6_payables_checklist_add.py`
- Test: `backend/tests/test_migrations.py` (já existe; roda upgrade/downgrade) e `bash backend/scripts/migrate_check.sh`

- [ ] **Step 1: Editar os modelos**

Em `backend/app/domain/recurring/models.py`: trocar o import do topo e as classes. Resultado do arquivo inteiro:

```python
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class RecurringItem(Base):
    """Conta a pagar (`expense`) ou a receber (`income`), avulsa ou recorrente. É só um controle:
    marcar como pago (`RecurringCheck`) nunca cria lançamento."""

    __tablename__ = "recurring_items"
    __table_args__ = (
        CheckConstraint("type IN ('expense', 'income')", name="ck_recurring_items_type"),
        CheckConstraint("amount_cents > 0", name="ck_recurring_items_amount_positive"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    space_id: Mapped[UUID] = mapped_column(ForeignKey("spaces.id"), index=True)
    type: Mapped[str] = mapped_column(String(8))
    description: Mapped[str] = mapped_column(String(200))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    # legado: some na migração B; já não é preenchida
    account_id: Mapped[UUID | None] = mapped_column(ForeignKey("accounts.id"), index=True)
    category_id: Mapped[UUID | None] = mapped_column(ForeignKey("categories.id"))
    rule: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # None = ocorrência única
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    responsible_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RecurringPosting(Base):
    """Legado (lançamento automático); removido na migração B."""

    __tablename__ = "recurring_postings"

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), primary_key=True
    )
    due_on: Mapped[date] = mapped_column(Date, primary_key=True)
    transaction_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL")
    )


class RecurringCheck(Base):
    """Ocorrência marcada como paga/recebida. Linha existe = feito; apagar = desmarcar."""

    __tablename__ = "recurring_checks"
    __table_args__ = (
        CheckConstraint("paid_amount_cents > 0", name="ck_recurring_checks_amount_positive"),
    )

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), primary_key=True
    )
    due_on: Mapped[date] = mapped_column(Date, primary_key=True)
    paid_amount_cents: Mapped[int] = mapped_column(BigInteger)
    paid_on: Mapped[date] = mapped_column(Date)
    checked_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RecurringReminderSent(Base):
    """Idempotência dos lembretes do checklist: um aviso por item, data, usuário e tipo."""

    __tablename__ = "recurring_reminders_sent"

    item_id: Mapped[UUID] = mapped_column(
        ForeignKey("recurring_items.id", ondelete="CASCADE"), primary_key=True
    )
    due_on: Mapped[date] = mapped_column(Date, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # day_before | due | overdue
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
```

- [ ] **Step 2: Descobrir o head atual**

Run: `cd backend && uv run alembic heads`
Expected: uma linha `<rev> (head)`. Anote `<rev>`; ela entra em `down_revision` abaixo.

- [ ] **Step 3: Escrever a migração A**

Criar `backend/migrations/versions/b1c2d3e4f5a6_payables_checklist_add.py` (trocar `<HEAD>` pelo `<rev>` do passo 2):

```python
"""payables checklist: checks, reminders, optional rule/account, responsible

Revision ID: b1c2d3e4f5a6
Revises: <HEAD>
Create Date: 2026-12-03 11:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b1c2d3e4f5a6"
down_revision: str | Sequence[str] | None = "<HEAD>"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("recurring_items", "account_id", existing_type=sa.Uuid(), nullable=True)
    op.alter_column("recurring_items", "rule", existing_type=postgresql.JSONB(), nullable=True)
    op.add_column(
        "recurring_items",
        sa.Column("responsible_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.create_table(
        "recurring_checks",
        sa.Column(
            "item_id", sa.Uuid(), sa.ForeignKey("recurring_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("due_on", sa.Date(), primary_key=True),
        sa.Column("paid_amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("checked_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("paid_amount_cents > 0", name="ck_recurring_checks_amount_positive"),
    )
    op.create_table(
        "recurring_reminders_sent",
        sa.Column(
            "item_id", sa.Uuid(), sa.ForeignKey("recurring_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("due_on", sa.Date(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("recurring_reminders_sent")
    op.drop_table("recurring_checks")
    op.drop_column("recurring_items", "responsible_user_id")
    op.execute("DELETE FROM recurring_items WHERE rule IS NULL OR account_id IS NULL")
    op.alter_column("recurring_items", "rule", existing_type=postgresql.JSONB(), nullable=False)
    op.alter_column("recurring_items", "account_id", existing_type=sa.Uuid(), nullable=False)
```

- [ ] **Step 4: Verificar modelos == migrações**

Run: `cd /home/vipsfibra/abby-cash && docker compose -f infra/docker-compose.dev.yml up -d postgres redis && bash backend/scripts/migrate_check.sh`
Expected: `upgrade head` sem erro e `alembic check` com `No new upgrade operations detected.`

- [ ] **Step 5: Rodar a suíte para garantir que nada quebrou**

Run: `cd backend && uv run pytest -q`
Expected: tudo passa (mudança aditiva).

- [ ] **Step 6: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add backend/app/domain/recurring/models.py backend/migrations/versions/b1c2d3e4f5a6_payables_checklist_add.py
git commit -m "feat(payables): add checks and reminders tables, optional rule and account

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Domínio de itens sem conta (occurrences, create, update) e remoção do lançamento automático

**Files:**
- Modify: `backend/app/domain/recurring/service.py`
- Modify: `backend/app/api/recurring.py`
- Delete: `backend/app/jobs/recurring.py`, `backend/tests/jobs/test_recurring_job.py`
- Modify: `backend/app/worker.py` (remover import e cron do `post_recurring_job`)
- Modify: `backend/tests/domain/test_recurring.py` (reescrita), `backend/tests/api/test_recurring_api.py`, `backend/tests/domain/test_projections.py`

- [ ] **Step 1: Reescrever `tests/domain/test_recurring.py` (falha)**

Substituir o arquivo inteiro:

```python
from datetime import date

import pytest
from fastapi import HTTPException

from app.domain.bills.recurrence import every_n_months, monthly, yearly
from app.domain.errors import DomainError
from app.domain.recurring.service import (
    create_item,
    delete_item,
    list_items,
    occurrences,
    update_item,
)
from tests.factories import category_id, make_family, make_user

D = date(2026, 11, 25)


async def _item(session, user, **kw):
    base = dict(
        actor_id=user.id, space_id=user.default_space_id, type="expense", description="Aluguel",
        amount_cents=100_000, rule=monthly(5), starts_on=date(2026, 11, 1),
    )  # fmt: skip
    return await create_item(session, **{**base, **kw})


async def test_create_validates_owner_period_category_and_responsible(session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    item = await _item(session, a)
    assert item.rule == {"kind": "monthly", "day": 5, "month": None, "n": 1}
    with pytest.raises(DomainError, match="invalid_period"):
        await _item(session, a, ends_on=date(2026, 10, 1))
    income_cat = await category_id(session, a.default_space_id, "Salário", "income")
    with pytest.raises(DomainError):  # categoria de receita em despesa
        await _item(session, a, category_id=income_cat)
    with pytest.raises(DomainError, match="invalid_responsible"):  # b não é membro do espaço de a
        await _item(session, a, responsible_user_id=b.id)
    fam = await make_family(session, a, b)
    with pytest.raises(HTTPException) as e:  # membro que não é dono não cadastra
        await _item(session, b, space_id=fam.id)
    assert e.value.status_code in (403, 404)


async def test_occurrences_monthly_short_month_yearly_and_bounds(session):
    a = await make_user(session, "a@x.com")
    m31 = await _item(session, a, rule=monthly(31), starts_on=date(2026, 1, 1))
    assert occurrences(m31, date(2026, 2, 1), date(2026, 4, 30)) == [
        date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)
    ]  # fmt: skip
    yr = await _item(session, a, rule=yearly(3, 10), starts_on=date(2026, 1, 1))
    assert occurrences(yr, date(2026, 1, 1), date(2028, 12, 31)) == [
        date(2026, 3, 10), date(2027, 3, 10), date(2028, 3, 10)
    ]  # fmt: skip
    ended = await _item(session, a, starts_on=date(2026, 1, 1), ends_on=date(2026, 3, 31))
    assert occurrences(ended, date(2026, 1, 1), date(2026, 12, 31)) == [
        date(2026, 1, 5), date(2026, 2, 5), date(2026, 3, 5)
    ]  # fmt: skip


async def test_every_n_months_keeps_phase_from_starts_on(session):
    a = await make_user(session, "a@x.com")
    bi = await _item(session, a, rule=every_n_months(2, 10), starts_on=date(2026, 1, 1))
    # a janela começa em fevereiro, mas a fase (jan, mar, mai) vem do início do item
    assert occurrences(bi, date(2026, 2, 1), date(2026, 6, 30)) == [
        date(2026, 3, 10), date(2026, 5, 10)
    ]  # fmt: skip


async def test_single_occurrence_without_rule(session):
    a = await make_user(session, "a@x.com")
    one = await _item(session, a, rule=None, starts_on=date(2026, 12, 20))
    assert one.rule is None
    assert occurrences(one, date(2026, 12, 1), date(2026, 12, 31)) == [date(2026, 12, 20)]
    assert occurrences(one, date(2026, 11, 1), date(2026, 11, 30)) == []
    assert occurrences(one, date(2027, 1, 1), date(2027, 3, 31)) == []


async def test_update_pause_and_delete(session):
    a = await make_user(session, "a@x.com")
    item = await _item(session, a, starts_on=date(2026, 10, 1))
    rows = await list_items(session, viewer_id=a.id, space_id=item.space_id, today=D)
    assert rows[0]["next_due_on"] == date(2026, 12, 5)
    upd = await update_item(
        session, actor_id=a.id, space_id=item.space_id, item_id=item.id,
        fields={"amount_cents": 90_000, "active": False},
    )  # fmt: skip
    assert upd.amount_cents == 90_000
    rows = await list_items(session, viewer_id=a.id, space_id=item.space_id, today=D)
    assert rows[0]["next_due_on"] is None
    await delete_item(session, actor_id=a.id, space_id=item.space_id, item_id=item.id)
    assert await list_items(session, viewer_id=a.id, space_id=item.space_id, today=D) == []


async def test_privacy_purge_removes_recurring_items(session):
    from sqlalchemy import func, select

    from app.domain import privacy
    from app.domain.recurring.models import RecurringItem

    a = await make_user(session, "gone@x.com")
    await _item(session, a)
    await privacy.delete_account(session, a)
    await session.commit()
    assert await session.scalar(select(func.count()).select_from(RecurringItem)) == 0
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd backend && uv run pytest tests/domain/test_recurring.py -q`
Expected: FAIL (`create_item() got an unexpected keyword argument` / `account_id` ausente).

- [ ] **Step 3: Reescrever `app/domain/recurring/service.py`**

Substituir o arquivo inteiro (remove `post_due`, `projection`, contas):

```python
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.dates import add_months
from app.domain.audit import audit
from app.domain.bills.recurrence import Recurrence, generate_occurrences
from app.domain.errors import DomainError
from app.domain.recurring.models import RecurringItem
from app.domain.spaces.access import is_member, require_member, require_owner
from app.domain.transactions.rules import check_common


def occurrences(item: RecurringItem, start: date, end: date) -> list[date]:
    """Datas do item em [start, end], respeitando início e fim. Sem regra = só `starts_on`.
    A fase da recorrência (ex.: a cada 2 meses) sempre parte de `starts_on`, não da janela."""
    hi = min(end, item.ends_on) if item.ends_on else end
    if item.rule is None:
        return [item.starts_on] if start <= item.starts_on <= hi else []
    if item.starts_on > hi:
        return []
    months = (hi.year - item.starts_on.year) * 12 + hi.month - item.starts_on.month + 1
    rule = Recurrence.from_json(item.rule)
    return [d for d in generate_occurrences(rule, item.starts_on, months) if start <= d <= hi]


def next_due(item: RecurringItem, today: date) -> date | None:
    """Próxima data (>= hoje) do item ativo; olha 13 meses à frente (cobre o anual)."""
    if not item.active:
        return None
    lo = max(today, item.starts_on)
    nxt = occurrences(item, lo, add_months(lo, 13))
    return nxt[0] if nxt else None


async def visible_item(
    session: AsyncSession, viewer_id: UUID, space_id: UUID, item_id: UUID
) -> RecurringItem:
    item = await session.get(RecurringItem, item_id)
    if item is None or item.space_id != space_id:
        raise HTTPException(status_code=404, detail="not_found")
    await require_member(session, viewer_id, space_id)
    return item


async def _check_responsible(session: AsyncSession, user_id: UUID | None, space_id: UUID) -> None:
    if user_id is not None and not await is_member(session, user_id, space_id):
        raise DomainError("invalid_responsible")


async def create_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, type: str, description: str,
    amount_cents: int, starts_on: date, rule: Recurrence | None = None,
    ends_on: date | None = None, category_id: UUID | None = None,
    responsible_user_id: UUID | None = None,
) -> RecurringItem:  # fmt: skip
    await require_owner(session, actor_id, space_id)
    if ends_on is not None and ends_on < starts_on:
        raise DomainError("invalid_period")
    await _check_responsible(session, responsible_user_id, space_id)
    await check_common(
        session, actor_id=actor_id, space_id=space_id, type=type, amount_cents=amount_cents,
        category_id=category_id, occurred_on=starts_on,
    )  # fmt: skip
    item = RecurringItem(
        space_id=space_id, type=type, description=description, amount_cents=amount_cents,
        category_id=category_id, rule=rule.to_json() if rule else None, starts_on=starts_on,
        ends_on=ends_on, responsible_user_id=responsible_user_id, created_by=actor_id,
    )  # fmt: skip
    session.add(item)
    await session.flush()
    audit(session, actor_id, "recurring.create", "recurring_item", item.id,
          {"space_id": str(space_id), "type": type, "amount_cents": amount_cents})  # fmt: skip
    await session.commit()
    return item


async def update_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, fields: dict[str, Any]
) -> RecurringItem:
    """fields: description, amount_cents, category_id, rule (Recurrence), ends_on, active,
    responsible_user_id. Marcações já feitas ficam como estão."""
    await require_owner(session, actor_id, space_id)
    item = await visible_item(session, actor_id, space_id, item_id)
    if "responsible_user_id" in fields:
        await _check_responsible(session, fields["responsible_user_id"], space_id)
    if "rule" in fields:
        fields = {**fields, "rule": fields["rule"].to_json()}
    for k, v in fields.items():
        setattr(item, k, v)
    if item.ends_on is not None and item.ends_on < item.starts_on:
        await session.rollback()
        raise DomainError("invalid_period")
    await check_common(
        session, actor_id=actor_id, space_id=space_id, type=item.type,
        amount_cents=item.amount_cents, category_id=item.category_id, occurred_on=item.starts_on,
    )  # fmt: skip
    audit(session, actor_id, "recurring.update", "recurring_item", item.id,
          {"space_id": str(space_id), "fields": sorted(fields)})  # fmt: skip
    await session.commit()
    return item


async def delete_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID
) -> None:
    await require_owner(session, actor_id, space_id)
    item = await visible_item(session, actor_id, space_id, item_id)
    audit(session, actor_id, "recurring.delete", "recurring_item", item.id,
          {"space_id": str(space_id)})  # fmt: skip
    await session.delete(item)  # as marcações somem em cascata
    await session.commit()


async def list_items(
    session: AsyncSession, *, viewer_id: UUID, space_id: UUID, today: date
) -> list[dict[str, Any]]:
    await require_member(session, viewer_id, space_id)
    rows = await session.scalars(
        select(RecurringItem)
        .where(RecurringItem.space_id == space_id)
        .order_by(RecurringItem.type.desc(), RecurringItem.description)
    )
    return [{"item": i, "next_due_on": next_due(i, today)} for i in rows]
```

Depois: `cd backend && uv run ruff check --fix app/domain/recurring/service.py && uv run ruff format app/domain/recurring/service.py` (reordena os imports).

- [ ] **Step 4: Remover o job de lançamento automático**

```bash
cd backend
git rm app/jobs/recurring.py tests/jobs/test_recurring_job.py
```

Em `backend/app/worker.py` remover a linha `from app.jobs.recurring import post_recurring_job` (linha 18) e a linha `cron(post_recurring_job, hour=9, minute=20),  # 06:20 em SP` (linha 37).

- [ ] **Step 5: Ajustar a API existente (sem conta, regra opcional, sem projection)**

Em `backend/app/api/recurring.py`:

1. `RecurringIn`: remover o campo `account_id`; trocar `rule: RuleIn` por `rule: RuleIn | None = None`; adicionar `responsible_user_id: UUID | None = None`.
2. `RecurringPatch`: remover `account_id`; adicionar `responsible_user_id: UUID | None = None`.
3. `RecurringOut`: remover `account_id`; `rule: dict[str, Any] | None`; adicionar `responsible_user_id: UUID | None`.
4. Apagar as classes `ProjectionMonthOut`, `UpcomingOut`, `ProjectionOut` e o endpoint `projection`.
5. `_out`: a lista de colunas vira
   `"id space_id type description amount_cents category_id rule starts_on ends_on active responsible_user_id".split()`.
6. `create`: chamar `svc.create_item` sem `account_id` e com `rule=body.rule.rule() if body.rule else None, responsible_user_id=body.responsible_user_id`.
7. `patch`: o loop de campos nulos vira `for k in ("description", "amount_cents", "rule", "active"):` (sem `account_id`).

Em `web/src/api/types.ts` (só depois, na Task 8) sai `RecurringProjection`.

- [ ] **Step 6: Ajustar `test_projections.py` e `test_recurring_api.py`**

`backend/tests/domain/test_projections.py`: em cada chamada `create_item(` (linhas ~29, 33 e 78) remover o argumento `account_id=acc.id,` (a linha 99 é `Transaction`, não mexer).

`backend/tests/api/test_recurring_api.py`: substituir o arquivo inteiro:

```python
from tests.factories import auth, make_family, make_user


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
    assert [i["description"] for i in (await client.get(f"/spaces/{sp}/recurring", headers=h)).json()] == ["Única"]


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
```

- [ ] **Step 7: Rodar lint, tipos e a suíte**

Run: `cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run pytest -q`
Expected: tudo verde. Se `ruff format --check` reclamar, rodar `uv run ruff format .` e repetir. Se algum teste fora dos listados ainda passar `account_id` a `create_item`, corrigir do mesmo jeito.

- [ ] **Step 8: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add -A backend
git commit -m "feat(payables): items without account, optional rule, no auto-posting

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Serviço do checklist (marcar, desmarcar, totais, pendências)

**Files:**
- Create: `backend/app/domain/recurring/checklist.py`
- Test: `backend/tests/domain/test_checklist.py`

- [ ] **Step 1: Escrever os testes (falham)**

Criar `backend/tests/domain/test_checklist.py`:

```python
from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.domain.bills.recurrence import monthly
from app.domain.errors import DomainError
from app.domain.recurring.checklist import (
    check_item,
    checklist,
    pending_occurrences,
    uncheck_item,
)
from app.domain.recurring.service import create_item
from app.domain.transactions.models import Transaction
from tests.factories import make_account, make_family, make_user

D = date(2026, 12, 3)


async def _item(session, user, **kw):
    base = dict(
        actor_id=user.id, space_id=user.default_space_id, type="expense", description="Luz",
        amount_cents=12_000, rule=monthly(10), starts_on=date(2026, 11, 1),
    )  # fmt: skip
    return await create_item(session, **{**base, **kw})


async def _month(session, user, month=date(2026, 12, 1), today=D):
    return await checklist(
        session, viewer_id=user.id, space_id=user.default_space_id, month=month, today=today
    )


async def test_rows_totals_and_status_by_type(session):
    a = await make_user(session, "a@x.com")
    luz = await _item(session, a)
    await _item(session, a, description="Aluguel", amount_cents=100_000, rule=monthly(1))
    await _item(session, a, type="income", description="Salário", amount_cents=500_000, rule=monthly(5))
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=luz.id,
        due_on=date(2026, 12, 10), today=D, paid_amount_cents=11_000,
    )  # fmt: skip
    out = await _month(session, a)
    exp = out["expense"]
    assert [(r["description"], r["status"]) for r in exp["items"]] == [
        ("Aluguel", "overdue"), ("Luz", "paid")
    ]  # fmt: skip
    assert exp["items"][1]["paid_amount_cents"] == 11_000 and exp["items"][1]["paid_on"] == D
    assert exp["totals"] == {
        "expected_cents": 112_000, "paid_cents": 11_000, "remaining_cents": 100_000,
        "count": 2, "paid_count": 1,
    }  # fmt: skip
    inc = out["income"]
    assert [r["status"] for r in inc["items"]] == ["pending"]  # dia 5 > hoje (3)
    assert inc["totals"]["expected_cents"] == 500_000 and inc["totals"]["paid_count"] == 0


async def test_checking_never_creates_transactions_or_moves_money(session):
    a = await make_user(session, "a@x.com")
    await make_account(session, a.default_space_id, initial=50_000)
    luz = await _item(session, a)
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=luz.id,
        due_on=date(2026, 12, 10), today=D,
    )  # fmt: skip
    assert await session.scalar(select(func.count()).select_from(Transaction)) == 0


async def test_bounds_single_occurrence_and_pause(session):
    a = await make_user(session, "a@x.com")
    await _item(session, a, description="Encerrada", ends_on=date(2026, 11, 30))
    await _item(session, a, description="Única", rule=None, starts_on=date(2026, 12, 20))
    paused = await _item(session, a, description="Pausada")
    paused.active = False
    await session.commit()
    names = [r["description"] for r in (await _month(session, a))["expense"]["items"]]
    assert names == ["Única"]
    nov = await _month(session, a, month=date(2026, 11, 1))
    assert [r["description"] for r in nov["expense"]["items"]] == ["Encerrada"]  # só o que vale no mês


async def test_check_is_idempotent_uncheck_and_default_values(session):
    a = await make_user(session, "a@x.com")
    luz = await _item(session, a)
    args = dict(actor_id=a.id, space_id=a.default_space_id, item_id=luz.id, due_on=date(2026, 12, 10), today=D)
    c = await check_item(session, **args)
    assert (c.paid_amount_cents, c.paid_on) == (12_000, D)  # padrão: valor previsto, hoje
    c = await check_item(session, **args, paid_amount_cents=9_000, paid_on=date(2026, 12, 2))
    assert (c.paid_amount_cents, c.paid_on) == (9_000, date(2026, 12, 2))  # atualiza, sem duplicar
    assert (await _month(session, a))["expense"]["totals"]["paid_cents"] == 9_000
    await uncheck_item(session, **{k: v for k, v in args.items() if k != "today"})
    out = (await _month(session, a))["expense"]
    assert out["items"][0]["status"] == "pending" and out["totals"]["paid_count"] == 0


async def test_invalid_occurrence_amount_and_access(session):
    a, b, c = (await make_user(session, f"{n}@x.com") for n in "abc")
    luz = await _item(session, a)
    base = dict(actor_id=a.id, space_id=a.default_space_id, item_id=luz.id, today=D)
    with pytest.raises(DomainError, match="invalid_occurrence"):
        await check_item(session, **base, due_on=date(2026, 12, 11))  # não é dia 10
    with pytest.raises(DomainError, match="invalid_occurrence"):
        await check_item(session, **base, due_on=date(2026, 10, 10))  # antes do início
    with pytest.raises(DomainError, match="invalid_amount"):
        await check_item(session, **base, due_on=date(2026, 12, 10), paid_amount_cents=0)
    with pytest.raises(HTTPException):  # não-membro
        await check_item(
            session, actor_id=c.id, space_id=a.default_space_id, item_id=luz.id,
            due_on=date(2026, 12, 10), today=D,
        )  # fmt: skip
    fam = await make_family(session, a, b)
    shared = await _item(session, a, space_id=fam.id)
    ok = await check_item(  # membro que não é dono pode marcar
        session, actor_id=b.id, space_id=fam.id, item_id=shared.id,
        due_on=date(2026, 12, 10), today=D,
    )  # fmt: skip
    assert ok.checked_by == b.id


async def test_pending_occurrences_skips_checked_and_filters_type(session):
    a = await make_user(session, "a@x.com")
    luz = await _item(session, a)
    await _item(session, a, description="Salário", type="income")
    await check_item(
        session, actor_id=a.id, space_id=a.default_space_id, item_id=luz.id,
        due_on=date(2026, 11, 10), today=D,
    )  # fmt: skip
    got = await pending_occurrences(
        session, [a.default_space_id], date(2026, 11, 1), date(2026, 12, 31)
    )
    assert [(o.description, o.due_on) for o in got] == [("Luz", date(2026, 12, 10))]
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd backend && uv run pytest tests/domain/test_checklist.py -q`
Expected: FAIL (`ModuleNotFoundError: app.domain.recurring.checklist`).

- [ ] **Step 3: Implementar `app/domain/recurring/checklist.py`**

```python
from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.audit import audit
from app.domain.errors import DomainError
from app.domain.recurring.models import RecurringCheck, RecurringItem
from app.domain.recurring.service import occurrences, visible_item
from app.domain.spaces.access import require_member


@dataclass(frozen=True)
class Occ:
    """Uma data de um item ainda sem marcação."""

    item_id: UUID
    space_id: UUID
    type: str
    description: str
    due_on: date
    amount_cents: int
    responsible_user_id: UUID | None


async def _checks(
    session: AsyncSession, item_ids: list[UUID], start: date, end: date
) -> dict[tuple[UUID, date], RecurringCheck]:
    rows = await session.scalars(
        select(RecurringCheck).where(
            RecurringCheck.item_id.in_(item_ids), RecurringCheck.due_on.between(start, end)
        )
    )
    return {(c.item_id, c.due_on): c for c in rows}


async def checklist(
    session: AsyncSession, *, viewer_id: UUID, space_id: UUID, month: date, today: date
) -> dict[str, Any]:
    """Checklist do mês, separado em a pagar (`expense`) e a receber (`income`), com totais."""
    await require_member(session, viewer_id, space_id)
    start = month.replace(day=1)
    end = start.replace(day=monthrange(start.year, start.month)[1])
    items = list(
        await session.scalars(
            select(RecurringItem).where(
                RecurringItem.space_id == space_id, RecurringItem.active.is_(True)
            )
        )
    )
    checks = await _checks(session, [i.id for i in items], start, end)
    out: dict[str, Any] = {
        t: {
            "items": [],
            "totals": {"expected_cents": 0, "paid_cents": 0, "remaining_cents": 0,
                       "count": 0, "paid_count": 0},
        }
        for t in ("expense", "income")
    }  # fmt: skip
    for i in items:
        sec = out[i.type]
        for d in occurrences(i, start, end):
            c = checks.get((i.id, d))
            tot = sec["totals"]
            tot["expected_cents"] += i.amount_cents
            tot["count"] += 1
            if c is not None:
                tot["paid_cents"] += c.paid_amount_cents
                tot["paid_count"] += 1
            else:
                tot["remaining_cents"] += i.amount_cents
            sec["items"].append({
                "item_id": i.id, "description": i.description, "category_id": i.category_id,
                "due_on": d, "amount_cents": i.amount_cents,
                "paid_amount_cents": c.paid_amount_cents if c else None,
                "paid_on": c.paid_on if c else None,
                "status": "paid" if c else "overdue" if d < today else "pending",
            })  # fmt: skip
    for sec in out.values():
        sec["items"].sort(key=lambda r: (r["due_on"], r["description"].lower()))
    return {"month": start, **out}


async def check_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, due_on: date,
    today: date, paid_amount_cents: int | None = None, paid_on: date | None = None,
) -> RecurringCheck:  # fmt: skip
    """Marca a ocorrência como paga/recebida. Só controle: não cria lançamento. Idempotente."""
    item = await visible_item(session, actor_id, space_id, item_id)  # qualquer membro
    if not occurrences(item, due_on, due_on):
        raise DomainError("invalid_occurrence")
    amount = item.amount_cents if paid_amount_cents is None else paid_amount_cents
    if amount <= 0:
        raise DomainError("invalid_amount")
    values = {"paid_amount_cents": amount, "paid_on": paid_on or today, "checked_by": actor_id}
    await session.execute(
        insert(RecurringCheck)
        .values(item_id=item.id, due_on=due_on, **values)
        .on_conflict_do_update(index_elements=["item_id", "due_on"], set_=values)
    )
    audit(session, actor_id, "recurring.check", "recurring_item", item.id,
          {"space_id": str(space_id), "due_on": due_on.isoformat(), "amount_cents": amount})  # fmt: skip
    await session.commit()
    check = await session.get(RecurringCheck, (item.id, due_on), populate_existing=True)
    assert check is not None
    return check


async def uncheck_item(
    session: AsyncSession, *, actor_id: UUID, space_id: UUID, item_id: UUID, due_on: date
) -> None:
    item = await visible_item(session, actor_id, space_id, item_id)
    await session.execute(
        delete(RecurringCheck).where(
            RecurringCheck.item_id == item.id, RecurringCheck.due_on == due_on
        )
    )
    audit(session, actor_id, "recurring.uncheck", "recurring_item", item.id,
          {"space_id": str(space_id), "due_on": due_on.isoformat()})  # fmt: skip
    await session.commit()


async def pending_occurrences(
    session: AsyncSession, space_ids: Iterable[UUID] | Any, start: date, end: date,
    type: str = "expense",
) -> list[Occ]:  # fmt: skip
    """Datas em [start, end] de itens ativos ainda sem marcação, ordenadas por data.
    `space_ids` pode ser uma lista ou um `select` de ids (vai num `IN`)."""
    items = list(
        await session.scalars(
            select(RecurringItem).where(
                RecurringItem.space_id.in_(space_ids),
                RecurringItem.active.is_(True), RecurringItem.type == type,
            )
        )
    )
    done = await _checks(session, [i.id for i in items], start, end)
    out = [
        Occ(i.id, i.space_id, i.type, i.description, d, i.amount_cents, i.responsible_user_id)
        for i in items
        for d in occurrences(i, start, end)
        if (i.id, d) not in done
    ]
    return sorted(out, key=lambda o: (o.due_on, o.description.lower()))
```

- [ ] **Step 4: Rodar os testes**

Run: `cd backend && uv run pytest tests/domain/test_checklist.py -q`
Expected: PASS (6 testes).

- [ ] **Step 5: Lint e tipos**

Run: `cd backend && uv run ruff check --fix . && uv run ruff format . && uv run mypy app`
Expected: sem erros.

- [ ] **Step 6: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add backend/app/domain/recurring/checklist.py backend/tests/domain/test_checklist.py
git commit -m "feat(payables): monthly checklist service (check, uncheck, totals, pending)

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 4: API do checklist

**Files:**
- Modify: `backend/app/api/recurring.py`
- Test: `backend/tests/api/test_recurring_api.py` (acrescentar)

- [ ] **Step 1: Testes (falham)**

Acrescentar ao final de `backend/tests/api/test_recurring_api.py`:

```python
async def test_checklist_and_checks_over_http(client, session):
    a, b = await make_user(session, "a@x.com"), await make_user(session, "b@x.com")
    h, sp = auth(a), str(a.default_space_id)
    body = {"type": "expense", "description": "Luz", "amount_cents": 12_000,
            "rule": {"kind": "monthly", "day": 10}, "starts_on": "2026-11-01"}  # fmt: skip
    iid = (await client.post(f"/spaces/{sp}/recurring", headers=h, json=body)).json()["id"]
    r = await client.get(f"/spaces/{sp}/recurring/checklist?month=2026-12", headers=h)
    assert r.status_code == 200
    row = r.json()["expense"]["items"][0]
    assert (row["due_on"], row["status"] in ("pending", "overdue")) == ("2026-12-10", True)
    assert r.json()["expense"]["totals"]["remaining_cents"] == 12_000
    put = await client.put(f"/spaces/{sp}/recurring/{iid}/checks/2026-12-10", headers=h, json={})
    assert put.status_code == 200 and put.json()["paid_amount_cents"] == 12_000
    r = await client.get(f"/spaces/{sp}/recurring/checklist?month=2026-12", headers=h)
    assert r.json()["expense"]["items"][0]["status"] == "paid"
    assert r.json()["expense"]["totals"] == {
        "expected_cents": 12_000, "paid_cents": 12_000, "remaining_cents": 0,
        "count": 1, "paid_count": 1,
    }  # fmt: skip
    bad = await client.put(f"/spaces/{sp}/recurring/{iid}/checks/2026-12-11", headers=h, json={})
    assert bad.status_code == 422
    zero = await client.put(
        f"/spaces/{sp}/recurring/{iid}/checks/2026-12-10", headers=h, json={"paid_amount_cents": 0}
    )
    assert zero.status_code == 422
    assert (await client.get(f"/spaces/{sp}/recurring/checklist?month=2026-13", headers=h)).status_code == 422
    assert (await client.delete(f"/spaces/{sp}/recurring/{iid}/checks/2026-12-10", headers=h)).status_code == 204
    r = await client.get(f"/spaces/{sp}/recurring/checklist?month=2026-12", headers=h)
    assert r.json()["expense"]["totals"]["paid_count"] == 0
    # estranho não vê nem marca
    other = auth(b)
    assert (await client.get(f"/spaces/{sp}/recurring/checklist?month=2026-12", headers=other)).status_code in (403, 404)
    assert (await client.put(f"/spaces/{sp}/recurring/{iid}/checks/2026-12-10", headers=other, json={})).status_code in (403, 404)
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd backend && uv run pytest tests/api/test_recurring_api.py::test_checklist_and_checks_over_http -q`
Expected: FAIL (404 nas rotas novas).

- [ ] **Step 3: Implementar**

Em `backend/app/api/recurring.py`: ajustar os imports do topo para

```python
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
```

e acrescentar, antes de `_out`:

```python
class ChecklistRowOut(BaseModel):
    item_id: UUID
    description: str
    category_id: UUID | None
    due_on: date
    amount_cents: int
    paid_amount_cents: int | None
    paid_on: date | None
    status: Literal["pending", "paid", "overdue"]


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
    paid_amount_cents: Cents | None = None  # padrão: o valor previsto
    paid_on: date | None = None  # padrão: hoje no fuso do usuário


class CheckOut(BaseModel):
    item_id: UUID
    due_on: date
    paid_amount_cents: int
    paid_on: date
```

e no final do arquivo:

```python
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
    body: CheckIn = CheckIn(),
) -> dict[str, Any]:  # fmt: skip
    c = await cl.check_item(
        session, actor_id=user.id, space_id=space_id, item_id=item_id, due_on=due_on,
        today=local_today(user.tz), paid_amount_cents=body.paid_amount_cents, paid_on=body.paid_on,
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
```

- [ ] **Step 4: Rodar tudo do módulo**

Run: `cd backend && uv run pytest tests/api/test_recurring_api.py tests/domain/test_checklist.py -q && uv run ruff check --fix . && uv run ruff format . && uv run mypy app`
Expected: PASS e sem erros. Se `DomainError` não virar 422 em `invalid_occurrence`/`invalid_amount`, conferir o handler de `DomainError` em `app/main.py` (já usado por `invalid_period`, que é 422).

- [ ] **Step 5: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add backend/app/api/recurring.py backend/tests/api/test_recurring_api.py
git commit -m "feat(payables): checklist and check endpoints

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Lembretes, resumo semanal e "próximos vencimentos" leem o checklist

**Files:**
- Modify: `backend/app/jobs/bills.py`, `backend/app/jobs/digest.py`, `backend/app/domain/reports/service.py`
- Test: `backend/tests/jobs/test_reminders.py` (adaptar), `backend/tests/api/test_reports_api.py` (acrescentar)

- [ ] **Step 1: Testes de lembrete do checklist (falham)**

Acrescentar a `backend/tests/jobs/test_reminders.py` (reaproveitando os helpers `at`, `ana`, fixtures e o fake de `notify_user` que o arquivo já usa — leia o topo do arquivo e use os mesmos nomes; os testes abaixo seguem o padrão dos existentes nas linhas 40-70):

```python
async def test_checklist_item_reminders_once_per_kind_and_paid_is_silent(session, ana, sent):
    from app.domain.bills.recurrence import monthly
    from app.domain.recurring.checklist import check_item
    from app.domain.recurring.models import RecurringReminderSent
    from app.domain.recurring.service import create_item

    luz = await create_item(
        session, actor_id=ana.id, space_id=ana.default_space_id, type="expense",
        description="Luz", amount_cents=12_000, rule=monthly(26), starts_on=date(2026, 11, 1),
    )  # fmt: skip
    pago = await create_item(
        session, actor_id=ana.id, space_id=ana.default_space_id, type="expense",
        description="Água", amount_cents=5_000, rule=monthly(26), starts_on=date(2026, 11, 1),
    )  # fmt: skip
    await check_item(
        session, actor_id=ana.id, space_id=ana.default_space_id, item_id=pago.id,
        due_on=date(2026, 11, 26), today=date(2026, 11, 25),
    )  # fmt: skip
    await create_item(  # receita não gera lembrete
        session, actor_id=ana.id, space_id=ana.default_space_id, type="income",
        description="Salário", amount_cents=900_000, rule=monthly(26), starts_on=date(2026, 11, 1),
    )  # fmt: skip
    await send_bill_reminders({}, now=at(25, 13))  # véspera, depois das 09:00
    await send_bill_reminders({}, now=at(25, 14))  # mesmo ciclo: sem repetir
    texts = [m for m in sent if "Luz" in m]
    assert len(texts) == 1 and "Amanhã vence" in texts[0] and "R$ 120,00" in texts[0]
    assert not any("Água" in m or "Salário" in m for m in sent)
    rows = list(await session.scalars(select(RecurringReminderSent)))
    assert [(r.item_id, r.kind) for r in rows] == [(luz.id, "day_before")]
```

Nota ao executor: `sent` e `ana` devem ser as fixtures/helpers que o arquivo já define para capturar `notify_user` (veja as linhas 1-40 e os testes das linhas 40-70, que usam `at(25, 13)`); se o nome diferir, use o do arquivo. O conteúdo do teste não muda.

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd backend && uv run pytest tests/jobs/test_reminders.py -q -k checklist_item`
Expected: FAIL (nenhuma mensagem de "Luz").

- [ ] **Step 3: Implementar em `app/jobs/bills.py`**

1. Imports: acrescentar
```python
from app.domain.recurring.checklist import pending_occurrences
from app.domain.recurring.models import RecurringReminderSent
```
2. `_remember` ganha `item_keys`:
```python
async def _remember(
    user_id: UUID, channel: str, bill_ids: list[UUID], item_keys: list[str], now: datetime
) -> None:
    """Contexto do "paguei" (24 h); não pisa em pergunta pendente ainda viva."""
    values = {
        "kind": "reminder",
        "data": {"last_reminded_bill_ids": [str(i) for i in bill_ids],
                 "last_reminded_items": item_keys},
        "expires_at": now + REMINDER_TTL,
    }  # fmt: skip
```
(o restante da função fica igual).
3. Em `_remind_user`, dentro do primeiro `async with SessionLocal() as s:` e depois do loop `for b in bills:`, acrescentar:
```python
        items_todo = [
            (o, _OFFSET[(o.due_on - today).days])
            for o in await pending_occurrences(
                s, mine, today - timedelta(days=1), today + timedelta(days=1)
            )
            if o.responsible_user_id in (user_id, None)
        ]
```
4. Depois do loop de `todo`/`sent` existente e antes do `for channel, ids in sent.items():` final, substituir esse trecho final por:
```python
    sent_items: dict[str, list[str]] = {}
    for o, kind in items_todo:
        async with SessionLocal() as s:  # insere primeiro: execuções concorrentes não duplicam
            claimed = await s.scalar(
                insert(RecurringReminderSent)
                .values(item_id=o.item_id, due_on=o.due_on, user_id=user_id, kind=kind)
                .on_conflict_do_nothing()
                .returning(RecurringReminderSent.kind)
            )
            await s.commit()
            if claimed is None:
                continue
            channel = await notify_user(
                user_id, _TEXT[kind].format(d=o.description, v=format_brl(o.amount_cents))
            )
            if channel is None:  # não entregou: libera para o próximo ciclo
                await s.execute(
                    delete(RecurringReminderSent).where(
                        RecurringReminderSent.item_id == o.item_id,
                        RecurringReminderSent.due_on == o.due_on,
                        RecurringReminderSent.user_id == user_id,
                        RecurringReminderSent.kind == kind,
                    )
                )
                await s.commit()
                continue
        sent_items.setdefault(channel, []).append(f"{o.item_id}:{o.due_on}")
    for channel in sent.keys() | sent_items.keys():
        await _remember(user_id, channel, sent.get(channel, []), sent_items.get(channel, []), now)
```

- [ ] **Step 4: Resumo semanal**

Em `backend/app/jobs/digest.py`: importar `from app.domain.recurring.checklist import pending_occurrences` e, depois do bloco `if bills:` existente (que passa a mostrar só fatura/parcela), acrescentar antes do `return`:

```python
    occs = await pending_occurrences(session, spaces, today, today + timedelta(days=7))
    if occs:
        if not bills:
            lines.append("Contas dos próximos 7 dias:")
        lines += [
            f"• {o.description} {format_brl(o.amount_cents)} — {o.due_on:%d/%m}" for o in occs
        ]
```

(`spaces` é a mesma coleção usada acima em `Bill.space_id.in_(spaces)`; funciona em `IN`.)

Teste: acrescentar a `tests/jobs/test_m5_notices.py` (ou ao arquivo que já testa `build_digest`; `grep -n build_digest tests -r`) um teste que cria um item `monthly` com vencimento em 3 dias, chama `build_digest(session, user.id, today)` e afirma que a linha `• Luz R$ 120,00 — dd/mm` aparece, e que após `check_item` ela some.

- [ ] **Step 5: "Próximos 30 dias" nos relatórios**

Em `backend/app/domain/reports/service.py`, importar `from app.domain.recurring.checklist import pending_occurrences` e, logo depois da montagem de `upcoming` (após o list comprehension), acrescentar:

```python
    upcoming += [
        {"kind": "bill", "id": o.item_id, "description": o.description, "due_on": o.due_on,
         "amount_cents": o.amount_cents}
        for o in await pending_occurrences(session, [sid], today, today + timedelta(days=30))
    ]  # fmt: skip
    upcoming.sort(key=lambda u: (u["due_on"], u["description"]))
```

Teste em `tests/api/test_reports_api.py`: criar um item mensal com vencimento nos próximos dias via `create_item`, chamar o endpoint de relatório que devolve `upcoming` (veja o teste existente que lê `upcoming`) e afirmar que o item aparece com `kind == "bill"`; depois `check_item` e afirmar que some.

- [ ] **Step 6: Rodar tudo**

Run: `cd backend && uv run pytest tests/jobs tests/api/test_reports_api.py -q && uv run ruff check --fix . && uv run ruff format . && uv run mypy app`
Expected: PASS. Testes antigos de lembrete que criam conta manual com `create_bill` seguem passando até a Task 7.

- [ ] **Step 7: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add -A backend
git commit -m "feat(payables): reminders, weekly digest and upcoming list read the checklist

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Chat — "nova conta" cria item e "paguei X" marca o item

**Files:**
- Modify: `backend/app/assistant/flows/extras.py`, `backend/app/assistant/flows/pay.py`
- Test: `backend/tests/assistant/test_pay_checklist.py` (novo)

- [ ] **Step 1: Ler os testes de chat existentes**

Leia `backend/tests/assistant/test_pay_m5.py` e `backend/tests/assistant/conftest.py` para reaproveitar o harness (helper que envia uma mensagem e devolve a resposta, fake parser com `pagar_conta`/`nova_conta_a_pagar`). O teste novo abaixo usa os mesmos nomes; ajuste só os nomes do harness se diferirem.

- [ ] **Step 2: Testes (falham)**

Criar `backend/tests/assistant/test_pay_checklist.py` seguindo o padrão do `test_pay_m5.py` (mesmo import do harness e do fake parser). Casos:

```python
async def test_nova_conta_creates_checklist_item_without_bill(...):
    # parser devolve intent nova_conta_a_pagar, amount 12000, occurred_on 2026-12-10, description "Luz"
    reply = await say("conta de luz 120 vence dia 10")
    assert reply.startswith("📌 Anotei: Luz · R$ 120,00 · vence 10/12")
    # um RecurringItem expense, rule None, starts_on 2026-12-10; nenhum Bill


async def test_paguei_marks_named_item_without_transaction(...):
    # item Luz (único, vence hoje+1); parser: pagar_conta, sem valor
    reply = await say("paguei a luz")
    assert reply == "✅ Luz · R$ 120,00 · marcada como paga\nSem lançamento: saldo e relatórios não mudam."
    # RecurringCheck existe; count(Transaction) == 0


async def test_paguei_with_amount_records_that_amount(...):
    # parser com amount_cents=11000 → "✅ Luz · R$ 110,00 · marcada como paga..."


async def test_paguei_after_reminder_marks_the_reminded_item(...):
    # grava ConversationState(kind="reminder", data={"last_reminded_bill_ids": [], "last_reminded_items": [f"{item.id}:{due}"]})
    # "paguei" (sem citar nome) marca esse item


async def test_paguei_unknown_falls_through_to_old_flow(...):
    # sem item que combine e sem Bill: "Não encontrei contas em aberto."
```

Cada teste monta o item com `create_item(...)` (como no Task 3) e checa `RecurringCheck`/`Transaction` por `select(func.count())`.

- [ ] **Step 3: Rodar e ver falhar**

Run: `cd backend && uv run pytest tests/assistant/test_pay_checklist.py -q`
Expected: FAIL.

- [ ] **Step 4: `nova_conta` cria o item**

Em `backend/app/assistant/flows/extras.py` substituir o corpo de `nova_conta` a partir de `bill = await create_bill(`:

```python
    item = await create_item(
        t.session, actor_id=t.user_id, space_id=space_id, type="expense",
        description=(p.description or p.merchant or "Conta")[:200], amount_cents=p.amount_cents,
        starts_on=p.occurred_on, category_id=category_id,
    )  # fmt: skip
    return (
        f"📌 Anotei: {item.description} · {format_brl(item.amount_cents)} · "
        f"vence {item.starts_on:%d/%m}\nQuando pagar, é só mandar 'paguei'."
    )
```

Trocar o import `from app.domain.bills.service import create_bill` por `from app.domain.recurring.service import create_item`.

- [ ] **Step 5: `take_reminded` devolve o contexto inteiro**

Em `backend/app/assistant/flows/pay.py` trocar `take_reminded` por:

```python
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
```

- [ ] **Step 6: Fluxo que marca o item**

No mesmo `pay.py`, acrescentar imports `from datetime import timedelta`, `from app.core.dates import add_months`, `from app.domain.recurring.checklist import check_item, pending_occurrences`, e a função:

```python
async def pay_item(t: Turn, p: ParsedIntent, text: str, data: dict[str, list[str]]) -> str | None:
    """Conta do checklist citada no texto (ou a única lembrada): só marca como paga, sem
    lançamento. None = não achou, segue para faturas/parcelas. Com várias do mesmo nome, a mais
    antiga. # ponytail: janela de 60 dias para trás até o fim do mês"""
    if "fatura" in fold(text):
        return None
    mine = list(
        await t.session.scalars(select(SpaceMember.space_id).where(SpaceMember.user_id == t.user_id))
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
    chk = await check_item(
        t.session, actor_id=t.user_id, space_id=o.space_id, item_id=o.item_id, due_on=o.due_on,
        today=t.today, paid_amount_cents=p.amount_cents,
    )  # fmt: skip
    return (
        f"✅ {o.description} · {format_brl(chk.paid_amount_cents)} · marcada como paga\n"
        "Sem lançamento: saldo e relatórios não mudam."
    )
```

E em `start`, no início (depois do `if p.amount_cents ... return ZERO`), substituir as linhas

```python
    items = await pending(t)
    reminded = await take_reminded(t) if items else set()
```
por
```python
    data = await take_reminded(t)
    if (done := await pay_item(t, p, text, data)) is not None:
        return done
    items = await pending(t)
    reminded = {UUID(i) for i in data.get("last_reminded_bill_ids", [])} if items else set()
```

- [ ] **Step 7: Rodar**

Run: `cd backend && uv run pytest tests/assistant -q && uv run ruff check --fix . && uv run ruff format . && uv run mypy app`
Expected: PASS. Testes antigos de chat que usam `create_bill` (`test_pay_m5.py`, `test_conversation.py`, `test_ask_account_category.py`, `test_review_fixes.py`) seguem passando até a Task 7; se `test_conversation`/`test_ask_account_category` quebrarem por causa do `nova_conta` agora criar item, ajustar a asserção para `RecurringItem` (veja Task 7, passo de limpeza).

- [ ] **Step 8: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add -A backend
git commit -m "feat(payables): chat creates checklist items and marks them paid

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Remover o legado de contas manuais e a conta de origem (migração B)

**Files:**
- Modify: `backend/app/domain/bills/service.py`, `models.py`, `backend/app/api/bills.py`, `backend/app/domain/payments.py`, `backend/app/jobs/bills.py`, `backend/app/domain/privacy.py`, `backend/app/domain/accounts/service.py`, `backend/app/domain/spaces/service.py`, `backend/app/domain/recurring/models.py`
- Create: `backend/migrations/versions/c2d3e4f5a6b7_payables_checklist_drop.py`
- Modify (testes): ver passo 6

- [ ] **Step 1: Teste do guard de `pay_bill` (falha)**

Acrescentar a `backend/tests/domain/test_loans.py` (que já cria empréstimos e paga parcelas; use o helper de lá) ou a `test_bills.py`:

```python
async def test_pay_bill_only_for_loan_installments(session):
    from app.domain.bills.models import Bill
    from app.domain.payments import pay_bill

    a = await make_user(session, "a@x.com")
    acc = await make_account(session, a.default_space_id, initial=100_000)
    b = Bill(space_id=a.default_space_id, kind="manual", description="x", amount_cents=100,
             due_on=date(2026, 12, 1))  # manual sem empréstimo: caminho legado, agora fechado
    session.add(b)
    await session.commit()
    with pytest.raises(DomainError, match="use_checklist"):
        await pay_bill(session, actor_id=a.id, bill_id=b.id, account_id=acc.id,
                       paid_on=date(2026, 12, 1))  # fmt: skip
```

Run: `cd backend && uv run pytest tests/domain/test_loans.py -q -k only_for_loan` → FAIL.

- [ ] **Step 2: Guard em `pay_bill`**

Em `backend/app/domain/payments.py`, logo depois de `if bill.kind != "manual": raise DomainError("use_pay_invoice")`, acrescentar:

```python
    if bill.loan_id is None:  # conta a pagar comum é só checklist (sem lançamento)
        raise DomainError("use_checklist")
```
e ajustar a docstring: `"""Quita (ou paga parte de) uma parcela de financiamento/consórcio: despesa na conta de origem, que é obrigatória."""`.

- [ ] **Step 3: Remover criação/edição/exclusão de conta manual**

- `backend/app/domain/bills/service.py`: deixar só `list_bills` (apagar `create_bill`, `_open_bill`, `update_bill`, `delete_bill` e os imports que sobrarem sem uso: `Any`, `HTTPException`, `insert`, `audit`, `BillRecurrenceSkip`, `Recurrence`, `DomainError`, `is_member`, `check_common`).
- `backend/app/api/bills.py`: manter apenas `PayBillIn`, `PayInvoiceIn`, `list_`, `pay`, `pay_inv`; apagar `RecurrenceIn`, `BillIn`, `create`, `BillPatch`, `patch`, `delete` e imports sem uso.
- `backend/app/domain/bills/models.py`: apagar a classe `BillRecurrenceSkip`.
- `backend/app/jobs/bills.py`: apagar `_generate` e os imports que sobrarem (`add_months`, `Recurrence`, `generate_occurrences`, `BillRecurrenceSkip`, `date` se não usado); `daily_bills_job` fica:

```python
async def daily_bills_job(ctx: dict[str, Any] | None = None, today: date | None = None) -> None:
    """Atualiza os espelhos das faturas abertas."""
    today = today or local_today(get_settings().DEFAULT_TZ)
    async with SessionLocal() as s:
        invoices = list(await s.scalars(select(Invoice.id).where(Invoice.closing_on >= today)))
    for iid in invoices:
        await isolated("invoice", lambda iid=iid: _refresh(iid))  # type: ignore[misc]
```

- [ ] **Step 4: Remover `account_id`, `RecurringPosting` e referências**

- `backend/app/domain/recurring/models.py`: apagar a classe `RecurringPosting` e a coluna `account_id` (e o comentário "legado").
- `backend/app/domain/accounts/service.py`: apagar a linha `| exists().where(RecurringItem.account_id == acc.id)` e o import de `RecurringItem`.
- `backend/app/domain/privacy.py`: no import trocar `RecurringPosting` por `RecurringCheck, RecurringReminderSent` e as linhas 169-171 por:
```python
    items = select(RecurringItem.id).where(RecurringItem.space_id == space_id)
    await session.execute(delete(RecurringCheck).where(RecurringCheck.item_id.in_(items)))
    await session.execute(
        delete(RecurringReminderSent).where(RecurringReminderSent.item_id.in_(items))
    )
    await session.execute(delete(RecurringItem).where(RecurringItem.space_id == space_id))
```
  e, junto de `update(Bill).where(Bill.responsible_user_id == uid)...` (linha ~230), acrescentar o mesmo para `RecurringItem.responsible_user_id` (se a FK `ON DELETE SET NULL` já cobre a exclusão do usuário, este passo é só para consistência; confira o contexto da linha).
- `backend/app/domain/spaces/service.py` (linha ~135): ao lado de `update(Bill)...responsible_user_id`, acrescentar um `update(RecurringItem)` equivalente (`RecurringItem.space_id == space_id, RecurringItem.responsible_user_id == user_id` → `None`), pois quem sai do espaço não pode seguir como responsável.

- [ ] **Step 5: Migração B**

Descobrir o head: `cd backend && uv run alembic heads` (deve ser `b1c2d3e4f5a6`). Criar `backend/migrations/versions/c2d3e4f5a6b7_payables_checklist_drop.py`:

```python
"""payables checklist: drop auto-posting, account and recurrence skips

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c2d3e4f5a6b7"
down_revision: str | Sequence[str] | None = "b1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("recurring_postings")
    op.drop_table("bill_recurrence_skips")
    op.drop_index("ix_recurring_items_account_id", table_name="recurring_items")
    op.drop_column("recurring_items", "account_id")


def downgrade() -> None:
    # ponytail: irreversível de fato (conta de origem e histórico de lançamentos automáticos
    # foram descartados); recria só a estrutura, vazia
    op.add_column(
        "recurring_items", sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.id"))
    )
    op.create_index("ix_recurring_items_account_id", "recurring_items", ["account_id"])
    op.create_table(
        "bill_recurrence_skips",
        sa.Column("space_id", sa.Uuid(), sa.ForeignKey("spaces.id"), primary_key=True),
        sa.Column("recurrence_id", sa.Uuid(), primary_key=True),
        sa.Column("due_on", sa.Date(), primary_key=True),
    )
    op.create_table(
        "recurring_postings",
        sa.Column(
            "item_id", sa.Uuid(), sa.ForeignKey("recurring_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("due_on", sa.Date(), primary_key=True),
        sa.Column(
            "transaction_id", sa.Uuid(), sa.ForeignKey("transactions.id", ondelete="SET NULL")
        ),
    )
```

Conferir com `git show` na migração original de `bill_recurrence_skips` (`grep -rn bill_recurrence_skips backend/migrations/versions`) se as colunas/índices batem; ajustar o `downgrade` se houver diferença.

Run: `bash backend/scripts/migrate_check.sh` → `No new upgrade operations detected.`

- [ ] **Step 6: Limpar os testes legados**

Run: `cd backend && uv run pytest -q 2>&1 | tail -40` e `grep -rln "create_bill\|update_bill\|delete_bill\|BillRecurrenceSkip\|/bills\b\|post_due" tests`.

Regras (aplicar arquivo a arquivo; rodar `uv run pytest <arquivo> -q` a cada um):

| Situação do teste | Ação |
|---|---|
| Testa criação/edição/exclusão/recorrência de conta manual (`tests/api/test_bills_api.py`, partes de `tests/domain/test_bills.py`, `_generate`/recorrência em `tests/jobs/test_reminders.py` linhas ~113-130) | Apagar o teste |
| Testa pagamento de **fatura** ou **parcela de empréstimo** | Manter (não usa `create_bill`) |
| Usa `create_bill` só para ter "uma conta em aberto" (budgets, audit, transaction_edit, privacy, spaces, reports, projections, m7_gaps, m5_notices) | Trocar por `create_item(... rule=None, starts_on=<vencimento>)` (ou por uma parcela de empréstimo se o foco for pagamento) e ajustar a asserção para `RecurringItem`/checklist |
| Lembretes de conta manual (`tests/jobs/test_reminders.py` demais testes) | Reescrever com `create_item` como no teste do Task 5, mantendo as asserções de horário/fuso/responsável (usar `responsible_user_id`) |
| Chat que usa `pay_bill` manual (`test_pay_m5.py`, `test_conversation.py`, `test_ask_account_category.py`, `test_review_fixes.py`) | Parte de fatura/parcela: manter; parte de conta comum: já coberta por `test_pay_checklist.py`, apagar o duplicado |

Critério de saída: nenhum `create_bill`/`update_bill`/`delete_bill`/`post_due` restante (`grep` vazio) e a suíte inteira verde.

- [ ] **Step 7: Verificação completa**

Run:
```bash
cd /home/vipsfibra/abby-cash && bash backend/scripts/migrate_check.sh
cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run pytest -q
```
Expected: tudo verde.

- [ ] **Step 8: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add -A backend
git commit -m "refactor(payables): drop manual bills, auto-posting and recurring account

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Web — checklist, dashboard e cadastro

**Files:**
- Create: `web/src/pages/payables.tsx`
- Modify: `web/src/pages/billing.tsx`, `web/src/pages/dashboard.tsx`, `web/src/router.tsx`, `web/src/api/types.ts`, `web/src/api/schema.d.ts` (gerado), `web/src/pages/pages.test.tsx`
- Delete: `web/src/pages/recurring.tsx`

- [ ] **Step 1: Regenerar o schema da API**

```bash
cd /home/vipsfibra/abby-cash/backend && uv run python -c "import json; from app.main import app; print(json.dumps(app.openapi()))" > /tmp/openapi.json
cd ../web && npm run gen:api
```
Expected: `src/api/schema.d.ts` agora tem `ChecklistOut`, `ChecklistRowOut`, `CheckIn`, `CheckOut` e `RecurringIn` sem `account_id`.

Em `web/src/api/types.ts`: trocar `export type RecurringProjection = S['ProjectionOut']` por

```ts
export type Checklist = S['ChecklistOut']
export type ChecklistRow = S['ChecklistRowOut']
export type ChecklistSection = S['ChecklistSectionOut']
```

- [ ] **Step 2: Testes (falham)**

Em `web/src/pages/pages.test.tsx`: no objeto `routes` acrescentar (junto de `[`${SP}/bills`]`):

```ts
  [`/spaces/${SP}/recurring/checklist`]: () => J({
    month: '2026-12-01',
    expense: {
      items: [
        { item_id: 'r1', description: 'Aluguel', category_id: null, due_on: '2026-12-05', amount_cents: 150000, paid_amount_cents: null, paid_on: null, status: 'pending' },
        { item_id: 'r2', description: 'Luz', category_id: null, due_on: '2026-12-10', amount_cents: 12000, paid_amount_cents: 11000, paid_on: '2026-12-02', status: 'paid' },
      ],
      totals: { expected_cents: 162000, paid_cents: 11000, remaining_cents: 150000, count: 2, paid_count: 1 },
    },
    income: {
      items: [{ item_id: 'r3', description: 'Salário', category_id: null, due_on: '2026-12-05', amount_cents: 500000, paid_amount_cents: null, paid_on: null, status: 'pending' }],
      totals: { expected_cents: 500000, paid_cents: 0, remaining_cents: 500000, count: 1, paid_count: 0 },
    },
  }),
  [`/spaces/${SP}/recurring/r1/checks/2026-12-05`]: () => J({ item_id: 'r1', due_on: '2026-12-05', paid_amount_cents: 150000, paid_on: '2026-12-03' }),
  [`/spaces/${SP}/recurring/r2/checks/2026-12-10`]: () => new Response(null, { status: 204 }),
  [`/spaces/${SP}/recurring`]: () => J({ id: 'r9' }, 201),
```

Substituir os quatro testes que começam com `test('contas a pagar:` (linhas ~458-520) por estes quatro (usar o mesmo `go`, `userEvent`, `screen`, `calls` do arquivo):

```tsx
test('contas a pagar: checklist do mês com dashboard de previsto, pago e falta', async () => {
  const user = userEvent.setup()
  go('/contas')
  expect(await screen.findByText('Aluguel')).toBeInTheDocument()
  expect(screen.getByText('Luz')).toBeInTheDocument()
  const dash = screen.getByRole('region', { name: 'Resumo do mês' })
  expect(within(dash).getByText('R$ 1.620,00')).toBeInTheDocument() // previsto
  expect(within(dash).getByText('R$ 110,00')).toBeInTheDocument() // pago
  expect(within(dash).getByText('R$ 1.500,00')).toBeInTheDocument() // falta pagar
  expect(within(dash).getByText('1 de 2 pagos')).toBeInTheDocument()
  await user.click(screen.getByRole('tab', { name: 'A receber' }))
  expect(await screen.findByText('Salário')).toBeInTheDocument()
  expect(screen.queryByText('Aluguel')).not.toBeInTheDocument()
})

test('contas a pagar: marcar como paga chama a API sem conta de origem', async () => {
  const user = userEvent.setup()
  go('/contas')
  await user.click(await screen.findByRole('checkbox', { name: /Aluguel/ }))
  await user.click(await screen.findByRole('button', { name: 'Marcar como pago' }))
  await waitFor(() => expect(calls.some(([u, i]) => u === `/spaces/${SP}/recurring/r1/checks/2026-12-05` && i.method === 'PUT')).toBe(true))
  const put = calls.find(([u]) => u.endsWith('/r1/checks/2026-12-05'))!
  expect(String(put[1].body)).not.toContain('account_id')
  expect(screen.queryByText(/Sai de|Entra em|Pagar com a conta/)).not.toBeInTheDocument()
})

test('contas a pagar: desmarcar uma conta paga chama DELETE', async () => {
  const user = userEvent.setup()
  go('/contas')
  await user.click(await screen.findByRole('checkbox', { name: /Luz/ }))
  await waitFor(() => expect(calls.some(([u, i]) => u === `/spaces/${SP}/recurring/r2/checks/2026-12-10` && i.method === 'DELETE')).toBe(true))
})

test('contas a pagar: cadastro com início e término opcional, sem conta', async () => {
  const user = userEvent.setup()
  go('/contas')
  await user.click(await screen.findByRole('button', { name: /Nova conta/ }))
  await user.type(screen.getByLabelText('Descrição'), 'Internet')
  await user.type(screen.getByLabelText('Valor (R$)'), '99,90')
  await user.selectOptions(screen.getByLabelText('Repetição'), 'monthly')
  expect(screen.getByLabelText('Início')).toBeInTheDocument()
  expect(screen.getByLabelText('Término (opcional)')).toBeInTheDocument()
  expect(screen.queryByLabelText(/Sai de|Entra em/)).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Salvar' }))
  await waitFor(() => expect(calls.some(([u, i]) => u === `/spaces/${SP}/recurring` && i.method === 'POST')).toBe(true))
  const body = JSON.parse(String(calls.find(([u, i]) => u === `/spaces/${SP}/recurring` && i.method === 'POST')![1].body))
  expect(body).toMatchObject({ type: 'expense', description: 'Internet', amount_cents: 9990, ends_on: null })
  expect(body.account_id).toBeUndefined()
})
```

No teste do dashboard (o que hoje confere "Aluguel" em "Próximas contas"), manter a asserção: ela passará a ser atendida pelo checklist (Step 6).

Run: `cd web && npm test -- pages.test`
Expected: FAIL (página antiga).

- [ ] **Step 3: Criar `web/src/pages/payables.tsx`**

```tsx
import { useState } from 'react'
import { api } from '../api/client'
import type { Checklist, ChecklistRow, ChecklistSection } from '../api/types'
import { formatBRL, parseBRL } from '../lib/money'
import { useSpace } from '../space'
import { Btn, Card, EditBox, Err, Field, Modal, PlusButton, br, centsText, today, useCategories, useGet, useIsOwner, useSend } from '../ui'

type Kind = 'expense' | 'income'
const WORDS: Record<Kind, { tab: string; paid: string; left: string; empty: string; add: string }> = {
  expense: { tab: 'A pagar', paid: 'Já pago', left: 'Falta pagar', empty: 'Nenhuma conta neste mês.', add: 'Nova conta' },
  income: { tab: 'A receber', paid: 'Já recebido', left: 'Falta receber', empty: 'Nenhum recebimento neste mês.', add: 'Nova receita' },
}

const shift = (m: string, d: number) => {
  const [y, mo] = m.split('-').map(Number)
  const dt = new Date(y, mo - 1 + d, 1)
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`
}
const monthLabel = (m: string) => new Date(`${m}-01T12:00:00`).toLocaleDateString('pt-BR', { month: 'long', year: 'numeric' })
const REPEAT: Record<string, string> = { none: 'Única (não repete)', monthly: 'Mensal', yearly: 'Anual', every_n_months: 'A cada N meses' }

/** Dashboard do mês: previsto × pago × falta, com barra de progresso. */
function Summary({ sec, kind }: { sec: ChecklistSection; kind: Kind }) {
  const t = sec.totals
  const pct = t.expected_cents ? Math.min(100, Math.round((t.paid_cents * 100) / t.expected_cents)) : 0
  const w = WORDS[kind]
  return (
    <section aria-label="Resumo do mês" className="mb-4 rounded-lg border border-border p-4">
      <div className="grid grid-cols-3 gap-2 text-center">
        <div><p className="text-sm text-muted-foreground">Previsto</p><p className="text-lg font-semibold tabular-nums">{formatBRL(t.expected_cents)}</p></div>
        <div><p className="text-sm text-muted-foreground">{w.paid}</p><p className="text-lg font-semibold tabular-nums" style={{ color: 'var(--chart-1)' }}>{formatBRL(t.paid_cents)}</p></div>
        <div><p className="text-sm text-muted-foreground">{w.left}</p><p className="text-lg font-semibold tabular-nums">{formatBRL(t.remaining_cents)}</p></div>
      </div>
      <div className="mt-3 h-3 rounded bg-muted" role="img" aria-label={`${pct}% concluído`}>
        <div className="h-3 rounded" style={{ width: `${pct}%`, background: 'var(--chart-1)' }} />
      </div>
      <p className="mt-1 text-sm text-muted-foreground">{t.paid_count} de {t.count} pagos</p>
    </section>
  )
}

function Row({ r, kind, spaceId, owner }: { r: ChecklistRow; kind: Kind; spaceId: string; owner: boolean }) {
  const [open, setOpen] = useState(false)
  const [amt, setAmt] = useState(centsText(r.amount_cents))
  const [on, setOn] = useState(today())
  const base = `/spaces/${spaceId}/recurring/${r.item_id}`
  const cents = parseBRL(amt)
  const mark = useSend(() => api('PUT', `${base}/checks/${r.due_on}`, { paid_amount_cents: cents ?? undefined, paid_on: on }), () => setOpen(false))
  const unmark = useSend(() => api('DELETE', `${base}/checks/${r.due_on}`))
  const paid = r.status === 'paid'
  return (
    <li className="py-2">
      <div className="flex items-center gap-3">
        <input type="checkbox" className="size-5" aria-label={`${r.description} ${br(r.due_on)}`} checked={paid} disabled={mark.isPending || unmark.isPending}
          onChange={() => (paid ? unmark.mutate() : setOpen(!open))} />
        <span className={`flex-1 ${paid ? 'text-muted-foreground line-through' : ''}`}>
          {r.description}<br />
          <small className={r.status === 'overdue' ? 'text-destructive' : ''}>
            {r.status === 'overdue' ? 'Atrasada · ' : ''}vence {br(r.due_on)}{paid && r.paid_on ? ` · ${kind === 'income' ? 'recebida' : 'paga'} em ${br(r.paid_on)}` : ''}
          </small>
        </span>
        <span className="tabular-nums">{formatBRL(paid && r.paid_amount_cents != null ? r.paid_amount_cents : r.amount_cents)}</span>
      </div>
      {open && !paid && (
        <form className="mt-2 rounded-md bg-muted p-2" onSubmit={(e) => { e.preventDefault(); if (cents) mark.mutate() }}>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Valor (R$)"><input inputMode="decimal" value={amt} onChange={(e) => setAmt(e.target.value)} /></Field>
            <Field label="Data"><input type="date" value={on} onChange={(e) => setOn(e.target.value)} /></Field>
          </div>
          <Err e={mark.error} />
          <Btn type="submit" disabled={mark.isPending || !cents}>Marcar como pago</Btn>
        </form>
      )}
      <Err e={unmark.error} />
      {owner && (
        <EditBox what="conta" fields={[{ k: 'description', label: `Descrição de ${r.description}`, v: r.description }, { k: 'amount', label: `Valor (R$) de ${r.description}`, v: centsText(r.amount_cents) }, { k: 'ends_on', label: `Término de ${r.description}`, v: '', type: 'date' }]}
          save={(v) => { const c = parseBRL(v.amount); return c ? api('PATCH', base, { description: v.description, amount_cents: c, ...(v.ends_on ? { ends_on: v.ends_on } : {}) }) : Promise.reject(new Error('invalid_amount')) }}
          remove={() => api('DELETE', base)} />
      )}
    </li>
  )
}

/** Cadastro: início obrigatório, término opcional; nunca pede conta (é só controle). */
function NewEntry({ kind, onDone }: { kind: Kind; onDone: () => void }) {
  const { spaceId } = useSpace()
  const cats = useCategories()
  const members = useGet<{ user_id: string; name: string }[]>(`/spaces/${spaceId}/members`)
  const [f, setF] = useState({ description: '', amount: '', repeat: 'none', n: '2', category_id: '', responsible: '', start: today(), end: '' })
  const set = (k: keyof typeof f, v: string) => setF({ ...f, [k]: v })
  const cents = parseBRL(f.amount)
  const rule = f.repeat === 'none' ? null : { kind: f.repeat, day: Number(f.start.slice(8, 10)), ...(f.repeat === 'yearly' ? { month: Number(f.start.slice(5, 7)) } : {}), ...(f.repeat === 'every_n_months' ? { n: Number(f.n) } : {}) }
  const send = useSend(() => api('POST', `/spaces/${spaceId}/recurring`, {
    type: kind, description: f.description, amount_cents: cents!, category_id: f.category_id || null,
    responsible_user_id: f.responsible || null, rule, starts_on: f.start, ends_on: f.repeat === 'none' ? null : f.end || null,
  }), onDone)
  return (
    <form onSubmit={(e) => { e.preventDefault(); if (cents) send.mutate() }}>
      <Field label="Descrição"><input required maxLength={200} value={f.description} onChange={(e) => set('description', e.target.value)} /></Field>
      <Field label="Valor (R$)"><input inputMode="decimal" required value={f.amount} onChange={(e) => set('amount', e.target.value)} /></Field>
      <Field label="Repetição"><select value={f.repeat} onChange={(e) => set('repeat', e.target.value)}>{Object.entries(REPEAT).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
      {f.repeat === 'every_n_months' && <Field label="A cada quantos meses"><input type="number" min={1} max={120} required value={f.n} onChange={(e) => set('n', e.target.value)} /></Field>}
      <div className="grid grid-cols-2 gap-2">
        <Field label={f.repeat === 'none' ? 'Vencimento' : 'Início'}><input type="date" required value={f.start} onChange={(e) => set('start', e.target.value)} /></Field>
        {f.repeat !== 'none' && <Field label="Término (opcional)"><input type="date" value={f.end} onChange={(e) => set('end', e.target.value)} /></Field>}
      </div>
      <Field label="Categoria"><select value={f.category_id} onChange={(e) => set('category_id', e.target.value)}><option value="">Sem categoria</option>{cats.data.filter((c) => c.kind === kind).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></Field>
      {kind === 'expense' && (members.data ?? []).length > 1 && (
        <Field label="Responsável (opcional)"><select value={f.responsible} onChange={(e) => set('responsible', e.target.value)}><option value="">Todos</option>{(members.data ?? []).map((m) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}</select></Field>
      )}
      <p className="mb-2 text-sm text-muted-foreground">Só um controle: marcar como pago não mexe em saldo nem em relatórios.</p>
      <Err e={send.error} />
      <Btn type="submit" disabled={send.isPending || !cents}>Salvar</Btn>
    </form>
  )
}

export function Payables() {
  const { spaceId } = useSpace()
  const owner = useIsOwner()
  const [kind, setKind] = useState<Kind>('expense')
  const [month, setMonth] = useState(today().slice(0, 7))
  const [adding, setAdding] = useState(false)
  const data = useGet<Checklist>(`/spaces/${spaceId}/recurring/checklist?month=${month}`)
  const sec = data.data?.[kind]
  const w = WORDS[kind]
  return (
    <>
      <h1 className="mb-3 text-xl font-bold">Contas a pagar e a receber</h1>
      <div role="tablist" className="mb-3 flex gap-2">
        {(['expense', 'income'] as Kind[]).map((k) => (
          <button key={k} type="button" role="tab" aria-selected={kind === k} className={`rounded-md px-3 py-1 ${kind === k ? 'bg-primary text-primary-foreground' : 'bg-muted'}`} onClick={() => setKind(k)}>{WORDS[k].tab}</button>
        ))}
      </div>
      <div className="mb-3 flex items-center justify-between">
        <Btn type="button" aria-label="Mês anterior" onClick={() => setMonth(shift(month, -1))}>‹</Btn>
        <h2 className="text-lg font-semibold capitalize">{monthLabel(month)}</h2>
        <Btn type="button" aria-label="Próximo mês" onClick={() => setMonth(shift(month, 1))}>›</Btn>
      </div>
      {owner && <div className="mb-4"><PlusButton label={w.add} caption={w.add} onClick={() => setAdding(true)} /></div>}
      {adding && <Modal title={w.add} onClose={() => setAdding(false)}><NewEntry kind={kind} onDone={() => setAdding(false)} /></Modal>}
      {sec && <Summary sec={sec} kind={kind} />}
      <Card>
        {!sec ? <p>Carregando…</p> : sec.items.length === 0 ? <p>{w.empty}</p> : (
          <ul className="divide-y divide-border">{sec.items.map((r) => <Row key={`${r.item_id}${r.due_on}`} r={r} kind={kind} spaceId={spaceId} owner={owner} />)}</ul>
        )}
        <Err e={data.error} />
      </Card>
    </>
  )
}
```

- [ ] **Step 4: Ajustar `billing.tsx`, `router.tsx` e apagar `recurring.tsx`**

- `web/src/pages/billing.tsx`: apagar `REPEAT`, `NewEntry`, a função `Billing` inteira, o import de `RecurringSection` e `Bill` do import de tipos. `PayForm` continua (usado por `InvoiceView`). Remover do import de `../ui` o que ficar sem uso (`CategorySelect` continua usado em `PurchaseForm`; verificar com `npm run lint`).
- `git rm web/src/pages/recurring.tsx`.
- `web/src/router.tsx`: trocar `import { Billing, Cards } from './pages/billing'` por `import { Cards } from './pages/billing'`, acrescentar `import { Payables } from './pages/payables'` e trocar `page('/contas', Billing)` por `page('/contas', Payables)`.

- [ ] **Step 5: Rodar os testes da página**

Run: `cd web && npm test -- pages.test`
Expected: os 4 novos passam. Se o teste do dashboard ainda lê `/bills`, siga o Step 6.

- [ ] **Step 6: Dashboard: "Próximas contas" lê o checklist**

Em `web/src/pages/dashboard.tsx`:
- linha 5: tirar `Bill` do import de tipos e acrescentar `Checklist`.
- linha 25: trocar por
```tsx
  const checklist = useGet<Checklist>(`/spaces/${spaceId}/recurring/checklist?month=${month}`)
  const bills = checklist.data ? { data: checklist.data.expense.items.filter((r) => r.status !== 'paid') } : { data: undefined }
```
- no JSX de "Próximas contas": o `b.id` vira `` `${b.item_id}${b.due_on}` `` (key), e o resto (`b.description`, `b.due_on`, `b.amount_cents`) permanece, pois `ChecklistRow` tem os mesmos campos.

(`month` aqui já é a string `YYYY-MM` usada em `budgets/${month}`; confirme olhando a linha onde `month` é declarada e, se for outro formato, converta com `.slice(0, 7)`.)

- [ ] **Step 7: Lint, tipos, testes e build**

Run: `cd web && npm run lint && npm run typecheck && npm test && npm run build`
Expected: tudo verde. Se `projections.tsx` ou outro arquivo usar `RecurringProjection`/`RecurringItem`, remover o uso (`grep -rn "RecurringProjection\|RecurringItem" src`).

- [ ] **Step 8: Verificar no navegador**

Run: `cd /home/vipsfibra/abby-cash` e subir o dev (backend + `cd web && npm run dev`), logar, cadastrar uma conta mensal com início e sem fim e uma receita, marcar/desmarcar, trocar de mês e conferir que o saldo da conta bancária e o relatório não mudam. Registrar o que foi verificado e o que não foi.

- [ ] **Step 9: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add -A web
git commit -m "feat(web): monthly payables checklist with dashboard and receivables tab

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 9: Documentação e verificação final

**Files:**
- Modify: `CLAUDE.md`, `docs/superpowers/specs/2026-12-03-payables-checklist-design.md`

- [ ] **Step 1: Corrigir o spec**

No spec, substituir as linhas:
- `**Projeções**: ocorrência com check no mês conta como paga; fatura e empréstimo inalterados.` por `**Projeções**: sem mudança de cálculo (o checklist não altera saldo, então as ocorrências futuras seguem contando); só deixam de depender de `account_id`.`
- `**Remoções**: \`pay_bill\` manual, ...` por `**Remoções**: criação/edição/exclusão de conta manual (\`create_bill\`, \`update_bill\`, \`delete_bill\`), job \`recurring.post_due\`, \`recurring_postings\`, \`bill_recurrence_skips\`, \`recurring_items.account_id\`. \`pay_bill\` permanece só para parcelas de empréstimo (\`Bill.loan_id\`).`
- `` `PUT /checks/{item}/{due_on}` `` por `` `PUT /spaces/{id}/recurring/{item}/checks/{due_on}` `` (e o `DELETE` correspondente).

- [ ] **Step 2: Atualizar `CLAUDE.md`**

- Na linha `- Pagamentos (conta a pagar e fatura) **sempre têm conta de origem** (...) e geram lançamento.` trocar por: `- Pagamentos de **fatura** e de **parcela de financiamento/consórcio** sempre têm conta de origem (`checking`/`savings`/`wallet`) e geram lançamento. **Contas a pagar/receber** são só um checklist mensal (`recurring_items` + `recurring_checks`): marcar como pago nunca cria lançamento nem altera saldo/relatórios.`
- Na seção "Domínio financeiro (M2)", trocar `- Pagamento (conta ou fatura) exige conta de origem e gera lançamento; ...` por `- Pagamento de fatura ou parcela de empréstimo exige conta de origem e gera lançamento; ...` (manter o restante da frase).
- Acrescentar na seção M2: `- Contas a pagar/receber: `GET /spaces/{id}/recurring/checklist?month=YYYY-MM`, `PUT|DELETE /spaces/{id}/recurring/{item}/checks/{due_on}`; início obrigatório, término opcional, sem regra = ocorrência única; lembretes (09:00), resumo semanal, chat ("paguei X") e "próximos 30 dias" leem `pending_occurrences()`.`

- [ ] **Step 3: Verificação final completa**

Run:
```bash
cd /home/vipsfibra/abby-cash && bash backend/scripts/migrate_check.sh
cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run pytest -q
cd ../web && npm run lint && npm run typecheck && npm test && npm run build
```
Expected: tudo verde; reporte a contagem de testes.

- [ ] **Step 4: Commit**

```bash
cd /home/vipsfibra/abby-cash
git add CLAUDE.md docs
git commit -m "docs: payables checklist rules and spec corrections

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 5: Deploy (só com autorização explícita)**

Seguir `infra/deploy.md` e a memória `reference-prod-deploy`: backup, trocar `ABBY_TAG`, `build api web`, `up -d api worker web` (as migrações A e B rodam no start da API; o banco de prod está sem contas, sem dados a migrar). Só executar quando o usuário disser "pode rodar o deploy".

---

## Auto-revisão (spec × tarefas)

| Requisito do spec | Tarefa |
|---|---|
| Marcar como pago não cria lançamento (saldo/relatórios intactos) | 3 (`test_checking_never_creates_transactions…`), 7 |
| Modelo: sem `account_id`, `rule` opcional, `responsible_user_id`, `recurring_checks`, `recurring_reminders_sent` | 1, 7 |
| Início obrigatório, término opcional; ocorrência única | 2, 8 |
| `GET checklist` com status e totais separados por tipo | 3, 4 |
| `PUT/DELETE checks`, ocorrência inválida 422, qualquer membro marca | 3, 4 |
| Web: abas, mês, dashboard, checklist, modal sem conta | 8 |
| Lembretes (D-1, dia, atraso) e resumo leem o checklist; receita sem lembrete | 5 |
| Chat marca como pago sem lançamento; "nova conta" cria item | 6 |
| Próximos 30 dias nos relatórios | 5 |
| Remoções (manual, job, postings, skips) e `pay_bill` só para empréstimo | 2, 7 |
| Privacidade, exclusão de conta, saída de membro | 7 |
| CLAUDE.md e spec ajustados | 9 |
| Projeções sem mudança de cálculo | 2 (`test_projections` continua verde), 9 |
