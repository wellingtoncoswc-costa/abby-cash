import { useEffect, useState } from 'react'
import { podeAnimar } from './anim'

/** false no 1º quadro e true no seguinte: dispara as transições de entrada. Sem movimento, já nasce true. */
export function useEntrada() {
  const [on, setOn] = useState(!podeAnimar())
  useEffect(() => {
    const id = requestAnimationFrame(() => setOn(true))
    return () => cancelAnimationFrame(id)
  }, [])
  return on
}

export type TipRow = { cor?: string; rotulo: string; valor: string }

/** Tooltip único do gráfico: o valor lidera, o nome vem depois. `x` = posição horizontal em % da área; `abaixo` o abre sob o gráfico (rosca). */
export function Tip({ x, titulo, linhas, abaixo = false }: { x: number; titulo: string; linhas: TipRow[]; abaixo?: boolean }) {
  return (
    <div
      role="tooltip"
      className={`pointer-events-none absolute z-10 min-w-44 whitespace-nowrap rounded-md border border-border bg-card px-3 py-2 text-sm shadow-lg ${abaixo ? 'top-full mt-1' : 'top-0'}`}
      style={abaixo ? { left: 0 } : { left: `${x}%`, transform: `translateX(${x > 55 ? 'calc(-100% - 8px)' : '8px'})` }}
    >
      <p className="mb-1 font-medium">{titulo}</p>
      {linhas.map((l) => (
        <p key={l.rotulo} className="flex items-center gap-2">
          <span aria-hidden="true" className="inline-block h-0.5 w-3 shrink-0" style={{ background: l.cor ?? 'transparent' }} />
          <strong className="tabular-nums">{l.valor}</strong>
          <span className="text-muted-foreground">{l.rotulo}</span>
        </p>
      ))}
    </div>
  )
}
