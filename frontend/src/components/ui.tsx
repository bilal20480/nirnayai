import { useEffect, useId as useReactId, useState, type ReactNode } from 'react'
import { ago, inWords, OUTCOME_LABEL, STATUS_LABEL } from '../lib/format'
import type { Option } from '../lib/types'
import type { SaveState } from '../lib/useAutosave'

const useId = (prefix: string) => `${prefix}${useReactId().replace(/:/g, '')}`

export function Card({ title, subtitle, children, actions }: { title?: string; subtitle?: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="rounded-2xl border border-brand-200 bg-white p-6 shadow-sm">
      {(title || actions) && (
        <header className="mb-5 flex items-start justify-between gap-4">
          <div>
            {title && <h2 className="text-lg font-semibold text-brand-900">{title}</h2>}
            {subtitle && <p className="mt-1 text-sm text-slate-600">{subtitle}</p>}
          </div>
          {actions}
        </header>
      )}
      {children}
    </section>
  )
}

export function Grid({ children, cols = 2 }: { children: ReactNode; cols?: 2 | 3 }) {
  return <div className={`grid gap-x-5 gap-y-4 ${cols === 3 ? 'md:grid-cols-3' : 'md:grid-cols-2'}`}>{children}</div>
}

export function Field(props: { label: string; error?: string; hint?: ReactNode; required?: boolean; children: (id: string, describedBy?: string) => ReactNode; wide?: boolean }) {
  const id = useId('f')
  const msgId = props.error ? `${id}-err` : props.hint ? `${id}-hint` : undefined
  return (
    <div className={props.wide ? 'md:col-span-full' : undefined}>
      <label htmlFor={id} className="mb-1 block text-sm font-medium text-slate-800">
        {props.label} {props.required && <span className="text-red-600" aria-hidden>*</span>}
      </label>
      {props.children(id, msgId)}
      {props.error ? (
        <p id={msgId} role="alert" className="mt-1 text-sm text-red-700">{props.error}</p>
      ) : props.hint ? (
        <p id={msgId} className="mt-1 text-xs text-slate-500">{props.hint}</p>
      ) : null}
    </div>
  )
}

const inputCls = (err?: string) =>
  `w-full rounded-lg border bg-white px-3 py-2 text-[15px] outline-none transition focus:ring-2 focus:ring-brand-500/40 ${
    err ? 'border-red-400' : 'border-slate-300 focus:border-brand-500'
  }`

export function TextInput(p: {
  label: string; value: string | null | undefined; onChange: (v: string) => void; error?: string; hint?: ReactNode
  required?: boolean; placeholder?: string; type?: string; maxLength?: number; inputMode?: 'numeric' | 'email' | 'tel' | 'text'
  upper?: boolean; wide?: boolean; autoComplete?: string
}) {
  return (
    <Field label={p.label} error={p.error} hint={p.hint} required={p.required} wide={p.wide}>
      {(id, d) => (
        <input id={id} aria-describedby={d} aria-invalid={!!p.error} className={inputCls(p.error)} type={p.type ?? 'text'}
          value={p.value ?? ''} placeholder={p.placeholder} maxLength={p.maxLength} inputMode={p.inputMode} autoComplete={p.autoComplete ?? 'off'}
          onChange={(e) => p.onChange(p.upper ? e.target.value.toUpperCase() : e.target.value)} />
      )}
    </Field>
  )
}

export function NumberInput(p: { label: string; value: number | null | undefined; onChange: (v: number | null) => void; error?: string; hint?: ReactNode; required?: boolean; min?: number; max?: number }) {
  return (
    <Field label={p.label} error={p.error} hint={p.hint} required={p.required}>
      {(id, d) => (
        <input id={id} aria-describedby={d} aria-invalid={!!p.error} className={inputCls(p.error)} type="number" inputMode="numeric"
          min={p.min} max={p.max} value={p.value ?? ''}
          onChange={(e) => p.onChange(e.target.value === '' ? null : Math.trunc(Number(e.target.value)))} />
      )}
    </Field>
  )
}

export function MoneyInput(p: { label: string; value: string | null | undefined; onChange: (v: string | null) => void; error?: string; hint?: string; required?: boolean }) {
  const words = inWords(p.value)
  return (
    <Field label={p.label} error={p.error} required={p.required} hint={words ? `₹ ${words}${p.hint ? ` · ${p.hint}` : ''}` : p.hint}>
      {(id, d) => (
        <div className="relative">
          <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-500">₹</span>
          <input id={id} aria-describedby={d} aria-invalid={!!p.error} className={`${inputCls(p.error)} pl-7`} inputMode="decimal"
            value={p.value ?? ''} placeholder="0"
            onChange={(e) => {
              const v = e.target.value.replace(/[,\s₹]/g, '')
              p.onChange(v === '' ? null : v)
            }} />
        </div>
      )}
    </Field>
  )
}

export function Select(p: { label: string; value: string | null | undefined; options: Option[] | string[]; onChange: (v: string | null) => void; error?: string; hint?: string; required?: boolean; placeholder?: string; wide?: boolean }) {
  const opts: Option[] = p.options.map((o) => (typeof o === 'string' ? { value: o, label: o } : o))
  return (
    <Field label={p.label} error={p.error} hint={p.hint} required={p.required} wide={p.wide}>
      {(id, d) => (
        <select id={id} aria-describedby={d} aria-invalid={!!p.error} className={inputCls(p.error)} value={p.value ?? ''}
          onChange={(e) => p.onChange(e.target.value || null)}>
          <option value="">{p.placeholder ?? 'Select…'}</option>
          {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      )}
    </Field>
  )
}

export function Checkbox(p: { label: ReactNode; checked: boolean; onChange: (v: boolean) => void; description?: ReactNode; disabled?: boolean }) {
  const id = useId('c')
  return (
    <div className="flex gap-3">
      <input id={id} type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-brand-700" checked={p.checked} disabled={p.disabled}
        onChange={(e) => p.onChange(e.target.checked)} />
      <label htmlFor={id} className="text-sm">
        <span className="font-medium text-slate-800">{p.label}</span>
        {p.description && <span className="mt-0.5 block text-slate-600">{p.description}</span>}
      </label>
    </div>
  )
}

export function Button(p: { children: ReactNode; onClick?: () => void; variant?: 'primary' | 'secondary' | 'ghost' | 'danger'; disabled?: boolean; type?: 'button' | 'submit'; busy?: boolean }) {
  const styles = {
    primary: 'bg-brand-700 text-white hover:bg-brand-900 disabled:bg-slate-300',
    secondary: 'border border-brand-200 bg-white text-brand-700 hover:bg-brand-50 disabled:text-slate-400',
    ghost: 'text-brand-700 hover:bg-brand-50 disabled:text-slate-400',
    danger: 'border border-red-200 bg-white text-red-700 hover:bg-red-50',
  }[p.variant ?? 'primary']
  return (
    <button type={p.type ?? 'button'} onClick={p.onClick} disabled={p.disabled || p.busy}
      className={`inline-flex items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold transition disabled:cursor-not-allowed ${styles}`}>
      {p.busy && <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-r-transparent" aria-hidden />}
      {p.children}
    </button>
  )
}

const STATUS_STYLE: Record<string, string> = {
  DRAFT: 'bg-slate-100 text-slate-700', SUBMITTED: 'bg-brand-100 text-brand-700', IN_PROCESSING: 'bg-amber-100 text-amber-800',
  WITHDRAWN: 'bg-slate-200 text-slate-600', EXPIRED: 'bg-slate-200 text-slate-600', ON_HOLD: 'bg-red-100 text-red-800',
  APPROVED: 'bg-emerald-100 text-emerald-800', DECLINED: 'bg-red-100 text-red-800', SANCTIONED: 'bg-emerald-200 text-emerald-900',
}
export function StatusBadge({ status }: { status: string }) {
  return <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${STATUS_STYLE[status] ?? ''}`}>{STATUS_LABEL[status] ?? status}</span>
}

const OUTCOME_STYLE: Record<string, string> = {
  LIKELY_ELIGIBLE: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  NEEDS_REVIEW: 'bg-amber-50 text-amber-800 border-amber-200',
  LIKELY_INELIGIBLE: 'bg-red-50 text-red-800 border-red-200',
}
export function OutcomeBadge({ outcome }: { outcome: string | null }) {
  if (!outcome) return <span className="text-slate-400">—</span>
  return <span className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold ${OUTCOME_STYLE[outcome]}`}>{OUTCOME_LABEL[outcome]}</span>
}

export function SaveIndicator({ state, savedAt, failure }: { state: SaveState; savedAt: string | null; failure: string | null }) {
  const [, tick] = useState(0)
  useEffect(() => {
    const t = setInterval(() => tick((x) => x + 1), 5000)
    return () => clearInterval(t)
  }, [])
  const text = state === 'saving' ? 'Saving…' : state === 'error' ? failure ?? 'Not saved' : savedAt ? `Saved ${ago(savedAt)}` : 'Changes save automatically'
  const color = state === 'error' ? 'text-red-700' : 'text-slate-500'
  return <p aria-live="polite" className={`text-xs ${color}`}>{text}</p>
}

export function Banner({ kind = 'error', children }: { kind?: 'error' | 'info' | 'success' | 'warning'; children: ReactNode }) {
  const s = {
    error: 'border-red-200 bg-red-50 text-red-800', info: 'border-brand-200 bg-brand-50 text-brand-900',
    success: 'border-emerald-200 bg-emerald-50 text-emerald-800', warning: 'border-amber-200 bg-amber-50 text-amber-900',
  }[kind]
  return <div role={kind === 'error' ? 'alert' : 'status'} className={`rounded-xl border px-4 py-3 text-sm ${s}`}>{children}</div>
}

export function Tabs({ tabs, active, onChange }: { tabs: { key: string; label: ReactNode }[]; active: string; onChange: (k: string) => void }) {
  return (
    <div role="tablist" className="mb-5 flex flex-wrap gap-2 border-b border-brand-100 pb-3">
      {tabs.map((t) => (
        <button key={t.key} role="tab" aria-selected={active === t.key} onClick={() => onChange(t.key)}
          className={`rounded-full px-3.5 py-1.5 text-sm font-medium transition ${active === t.key ? 'bg-brand-700 text-white' : 'bg-brand-50 text-brand-700 hover:bg-brand-100'}`}>
          {t.label}
        </button>
      ))}
    </div>
  )
}

export function Spinner({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="flex items-center gap-3 p-8 text-slate-500" role="status">
      <span className="h-5 w-5 animate-spin rounded-full border-2 border-brand-500 border-r-transparent" aria-hidden />
      {label}
    </div>
  )
}

export function KeyValue({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
      {items.map(([k, v]) => (
        <div key={k}>
          <dt className="text-xs uppercase tracking-wide text-slate-500">{k}</dt>
          <dd className="mt-0.5 text-[15px] text-slate-900">{v ?? '—'}</dd>
        </div>
      ))}
    </dl>
  )
}
