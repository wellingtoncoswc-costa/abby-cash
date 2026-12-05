import { useState } from 'react'
import { api } from '../api/client'
import type { Card as CardT, Checklist, ChecklistRow, ChecklistSection } from '../api/types'
import { formatBRL, parseBRL } from '../lib/money'
import { useSpace } from '../space'
import { PayForm } from './billing'
import { Btn, Card, EditBox, Err, Field, Modal, PlusButton, br, centsText, today, useAllAccounts, useCategories, useGet, useIsOwner, useSend } from '../ui'

type Kind = 'expense' | 'income'
const WORDS: Record<Kind, { tab: string; paid: string; left: string; empty: string; add: string }> = {
  expense: { tab: 'A pagar', paid: 'Já pago', left: 'Falta pagar', empty: 'Nenhuma conta neste mês.', add: 'Nova conta' },
  income: { tab: 'A receber', paid: 'Já recebido', left: 'Falta receber', empty: 'Nenhum recebimento neste mês.', add: 'Nova receita' },
}
const REPEAT: Record<string, string> = { none: 'Única (não repete)', monthly: 'Mensal', yearly: 'Anual', every_n_months: 'A cada N meses' }

const shift = (m: string, d: number) => {
  const [y, mo] = m.split('-').map(Number)
  const dt = new Date(y, mo - 1 + d, 1)
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`
}
const monthLabel = (m: string) => new Date(`${m}-01T12:00:00`).toLocaleDateString('pt-BR', { month: 'long', year: 'numeric' })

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

const LOAN_KIND: Record<string, string> = { financing: 'Financiamento', consortium: 'Consórcio' }

/** Parcela de financiamento/consórcio: entra sozinha; paga com conta de origem (gera lançamento). */
function LoanRow({ r }: { r: ChecklistRow }) {
  const [open, setOpen] = useState(false)
  const paid = r.status === 'paid'
  return (
    <li className="py-2">
      <div className="flex items-center gap-3">
        <span className="w-5 text-center" aria-hidden>{paid ? '✓' : ''}</span>
        <span className={`flex-1 ${paid ? 'text-muted-foreground' : ''}`}>
          {r.description} <span className="rounded bg-muted px-1 text-xs">{LOAN_KIND[r.loan_kind ?? ''] ?? 'Parcela'}</span><br />
          <small className={r.status === 'overdue' ? 'text-destructive' : ''}>
            {r.status === 'overdue' ? 'Atrasada · ' : ''}vence {br(r.due_on)}{paid && r.paid_on ? ` · paga em ${br(r.paid_on)}` : ''}{!paid && !r.bill_id ? ' · ainda não liberada' : ''}
          </small>
        </span>
        <span className="tabular-nums">{formatBRL(paid && r.paid_amount_cents != null ? r.paid_amount_cents : r.amount_cents)}</span>
      </div>
      {!paid && r.bill_id && (open
        ? <PayForm path={`/bills/${r.bill_id}/payments`} defaultCents={r.amount_cents} />
        : <button type="button" className="mt-1 ml-8 underline" onClick={() => setOpen(true)}>Pagar</button>)}
    </li>
  )
}

function Row({ r, kind, spaceId, owner }: { r: ChecklistRow; kind: Kind; spaceId: string; owner: boolean }) {
  return r.kind === 'loan' ? <LoanRow r={r} /> : <ItemRow r={r} kind={kind} spaceId={spaceId} owner={owner} />
}

/** De onde saiu (despesa: conta ou cartão) / onde entrou (receita: só conta). Valor "a:<id>" ou "c:<id>". */
function SourceSelect({ kind, value, onChange }: { kind: Kind; value: string; onChange: (v: string) => void }) {
  const accounts = useAllAccounts()
  const cards = useGet<CardT[]>('/cards')
  return (
    <Field label={kind === 'income' ? 'Recebeu em' : 'Pagar com'}>
      <select required value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Selecione…</option>
        <optgroup label="Contas">{accounts.data.map((a) => <option key={a.id} value={`a:${a.id}`}>{accounts.label(a)}</option>)}</optgroup>
        {kind === 'expense' && (cards.data ?? []).length > 0 && <optgroup label="Cartões">{(cards.data ?? []).map((c) => <option key={c.id} value={`c:${c.id}`}>{c.name}</option>)}</optgroup>}
      </select>
    </Field>
  )
}

function ItemRow({ r, kind, spaceId, owner }: { r: ChecklistRow; kind: Kind; spaceId: string; owner: boolean }) {
  const [open, setOpen] = useState(false)
  const [amt, setAmt] = useState(centsText(r.amount_cents))
  const [on, setOn] = useState(today())
  const [src, setSrc] = useState('')
  const base = `/spaces/${spaceId}/recurring/${r.item_id}`
  const cents = parseBRL(amt)
  const mark = useSend(() => api('PUT', `${base}/checks/${r.due_on}`, { [src.startsWith('c:') ? 'card_id' : 'account_id']: src.slice(2), paid_amount_cents: cents ?? undefined, paid_on: on }), () => setOpen(false))
  const unmark = useSend(() => api('DELETE', `${base}/checks/${r.due_on}`))
  const paid = r.status === 'paid'
  return (
    <li className="py-2">
      <div className="flex items-center gap-3">
        <input type="checkbox" className="size-5" aria-label={`${r.description} ${br(r.due_on)}`} checked={paid} disabled={mark.isPending || unmark.isPending}
          onChange={() => { if (!paid) setOpen(!open); else if (confirm(`Desmarcar ${r.description}? O lançamento do pagamento será apagado e o saldo volta ao que era.`)) unmark.mutate() }} />
        <span className={`flex-1 ${paid ? 'text-muted-foreground line-through' : ''}`}>
          {r.description}<br />
          <small className={r.status === 'overdue' ? 'text-destructive' : ''}>
            {r.status === 'overdue' ? 'Atrasada · ' : ''}vence {br(r.due_on)}{paid && r.paid_on ? ` · ${kind === 'income' ? 'recebida' : 'paga'} em ${br(r.paid_on)}` : ''}
          </small>
        </span>
        <span className="tabular-nums">{formatBRL(paid && r.paid_amount_cents != null ? r.paid_amount_cents : r.amount_cents)}</span>
      </div>
      {open && !paid && (
        <form className="mt-2 rounded-md bg-muted p-2" onSubmit={(e) => { e.preventDefault(); if (cents && src) mark.mutate() }}>
          <SourceSelect kind={kind} value={src} onChange={setSrc} />
          <div className="grid grid-cols-2 gap-2">
            <Field label="Valor (R$)"><input inputMode="decimal" value={amt} onChange={(e) => setAmt(e.target.value)} /></Field>
            <Field label="Data"><input type="date" value={on} onChange={(e) => setOn(e.target.value)} /></Field>
          </div>
          <Err e={mark.error} />
          <Btn type="submit" disabled={mark.isPending || !cents || !src}>Marcar como pago</Btn>
        </form>
      )}
      <Err e={unmark.error} />
      <EditBox what="conta" canEdit={owner}
        fields={[{ k: 'description', label: `Descrição de ${r.description}`, v: r.description }, { k: 'amount', label: `Valor (R$) de ${r.description}`, v: centsText(r.amount_cents) }, { k: 'ends_on', label: `Término de ${r.description}`, v: '', type: 'date' }]}
        save={(v) => { const c = parseBRL(v.amount); return c ? api('PATCH', base, { description: v.description, amount_cents: c, ...(v.ends_on ? { ends_on: v.ends_on } : {}) }) : Promise.reject(new Error('invalid_amount')) }}
        remove={() => api('DELETE', base)} />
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
      <p className="mb-2 text-sm text-muted-foreground">Ao marcar como pago você escolhe de onde saiu o dinheiro (conta ou cartão) e o lançamento é criado.</p>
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
          <ul className="divide-y divide-border">{sec.items.map((r) => <Row key={`${r.kind}-${r.item_id ?? r.bill_id ?? r.description}-${r.due_on}`} r={r} kind={kind} spaceId={spaceId} owner={owner} />)}</ul>
        )}
        <Err e={data.error} />
      </Card>
    </>
  )
}
