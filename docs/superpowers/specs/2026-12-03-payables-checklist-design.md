# Contas a pagar/receber como checklist mensal

> **Revisão (2026-12-03, tarde):** a decisão "marcar como pago não cria lançamento" foi **revertida** a pedido do dono. Agora pagar exige a origem (`account_id` ou `card_id`; receita só conta), cria o lançamento (`recurring_checks.transaction_id`) e desmarcar/apagar o lançamento reabre a conta. O chat pergunta "De qual conta ou cartão saiu?". Fatura e parcelas de financiamento seguem como antes. As seções abaixo que dizem "sem lançamento" valem só para o desenho original.

## Objetivo
Contas a pagar e a receber viram um controle paralelo, em formato de checklist por mês, com dashboard próprio. Marcar como pago **não cria lançamento**: saldo, extrato, tetos, cartões e relatórios de gastos não são tocados.

## Decisões
- Marcar como pago só registra data e valor pago (sem conta de origem, sem transação).
- Faturas de cartão e parcelas de empréstimo continuam em `bills` e pagam como hoje (transferência / fluxo de empréstimo).
- Lembretes (1 dia antes, no dia, atraso) e resumo semanal passam a ler o checklist; "paguei X" no chat só marca o item.
- Banco de prod está vazio de dados financeiros: sem migração de dados.

## Modelo (evolui `recurring_items`)
- `recurring_items`: mantém `type` (`expense` = a pagar, `income` = a receber), `description`, `amount_cents` (>0), `category_id`, `rule`, `starts_on`, `ends_on` (opcional), `active`, `responsible_user_id` (opcional, para lembrete), `created_by`. **Remove `account_id`.** Sem `rule` = ocorrência única em `starts_on`.
- `recurring_checks` (substitui `recurring_postings`): PK `(item_id, due_on)` (FK `ON DELETE CASCADE`), `paid_amount_cents` (>0, BIGINT), `paid_on` (date, fuso do usuário), `checked_by`, `created_at`. Linha existe = pago naquele mês; apagar = desmarcar.
- `bill_reminders_sent` ganha chave de idempotência por `(item_id, due_on, user_id, kind)` para o checklist (tabela própria `recurring_reminders_sent`; `bill_reminders_sent` segue para faturas/empréstimos).
- Ocorrências do mês calculadas por `occurrences(item, start, end)` (já existe), sem gerar linhas futuras.
- `Bill` fica só `invoice`/`loan`; remove criação/pagamento de `kind="manual"`, `BillRecurrenceSkip` e a geração de recorrentes em `jobs/bills.py`.

## API (sob `/spaces/{id}/recurring`)
- `POST`, `GET`, `PATCH /{item}`, `DELETE /{item}`: iguais, sem `account_id`. Só o dono cria/edita/exclui; qualquer membro vê.
- `GET /checklist?month=YYYY-MM`: por tipo, lista de ocorrências `{item_id, description, category_id, due_on, amount_cents, paid_amount_cents, paid_on, status}` (`pending|paid|overdue`) e totais `{expected_cents, paid_cents, remaining_cents, items, items_paid}` separados para `expense` e `income`. Inclui só itens ativos dentro de `starts_on`..`ends_on`.
- `PUT /spaces/{id}/recurring/{item}/checks/{due_on}`: marca (`paid_amount_cents` e `paid_on` opcionais; padrão = valor previsto, hoje no fuso do usuário). Idempotente. `DELETE` desmarca. `due_on` precisa ser ocorrência válida do item (senão 422). Qualquer membro marca/desmarca.
- Valores sempre `int` em centavos (`amount_cents`).

## Web (reescreve "Contas a pagar")
- Abas **A pagar** / **A receber**; seletor de mês.
- Dashboard do mês: barras previsto × pago × falta e indicador "X de Y pagos".
- Checklist: caixa de marcar, vencimento, valor, destaque de atraso; marcar abre popover com valor e data pré-preenchidos.
- "+" abre modal de cadastro: início, fim (opcional), repetição, valor, categoria, responsável; sem campo de conta.
- Projeções permanece página própria.

## Impacto
- **Lembretes/resumo** (`jobs/bills.py`, `jobs/digest.py`): ocorrências de `expense` sem check, 09:00 no fuso do usuário. A receber não gera lembrete.
- **Chat** (`assistant/flows/pay.py`): casa com o item pendente do mês, marca como pago, sem pedir conta nem lançar. Resposta: `✅ Luz · R$ 120,00 · marcada como paga` (indica que não houve lançamento).
- **Projeções**: sem mudança de cálculo (o checklist não altera saldo, então as ocorrências futuras seguem contando); só deixam de depender de `account_id`.
- **Relatórios** (`reports/service.py`): "próximos 30 dias" lê checklist + faturas. Nenhuma agregação de gasto lê o checklist.
- **Remoções**: criação/edição/exclusão de conta manual (`create_bill`, `update_bill`, `delete_bill`), job `recurring.post_due`, `recurring_postings`, `bill_recurrence_skips`, `recurring_items.account_id`. `pay_bill` permanece só para parcelas de financiamento/consórcio (`Bill.loan_id`). Excluir conta deixa de checar `RecurringItem` (`accounts/service.py`).
- **Privacidade**: limpeza de espaço apaga checks e itens.
- **CLAUDE.md**: regra "pagamentos sempre têm conta de origem" passa a valer só para fatura e empréstimo; documentar o checklist.

## Testes
Ocorrências por mês (início, fim, única, pausado); marcar/desmarcar não cria `Transaction` e não altera saldo/relatórios; `due_on` inválido; totais separados por tipo; lembretes a partir do checklist (uma vez por kind); fluxo do chat; migração (`migrate_check.sh`); web: troca de aba/mês, marcar e dashboard.

## Fora de escopo
Valor estimado variável por mês (cada ocorrência usa `amount_cents`; só o pago pode diferir), lembrete de recebimento, vínculo opcional a conta/lançamento, histórico de edições por mês.
