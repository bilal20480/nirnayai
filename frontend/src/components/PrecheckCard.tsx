import { inrPaise, months } from '../lib/format'
import type { Precheck } from '../lib/types'
import { Card, OutcomeBadge } from './ui'

function Meter({ label, value, cap }: { label: string; value: string | null; cap: string | null }) {
  if (value === null || cap === null) return null
  const v = Number(value)
  const c = Number(cap)
  const over = v > c
  return (
    <div>
      <div className="flex justify-between text-sm">
        <span className="font-medium text-slate-700">{label}</span>
        <span className={over ? 'font-semibold text-red-700' : 'text-slate-700'}>{v.toFixed(1)}% <span className="text-slate-500">/ limit {c.toFixed(0)}%</span></span>
      </div>
      <div className="relative mt-1.5 h-2.5 rounded-full bg-brand-100" aria-hidden>
        <div className={`h-2.5 rounded-full ${over ? 'bg-red-500' : 'bg-brand-500'}`} style={{ width: `${Math.min(100, v)}%` }} />
        <div className="absolute top-[-3px] h-4 w-0.5 bg-brand-900" style={{ left: `${Math.min(100, c)}%` }} />
      </div>
    </div>
  )
}

export function PrecheckCard({ result, title = 'Indicative eligibility' }: { result: Precheck; title?: string }) {
  return (
    <Card title={title} actions={<OutcomeBadge outcome={result.outcome} />}>
      <div className="grid gap-6 md:grid-cols-[1fr_1.2fr]">
        <div className="space-y-3">
          <div className="rounded-xl bg-brand-50 p-4">
            <p className="text-sm text-slate-600">Indicative maximum loan</p>
            <p className="text-2xl font-bold text-brand-700">{inrPaise(result.max_eligible_paise)}</p>
            <p className="mt-1 text-xs text-slate-500">
              EMI {inrPaise(result.indicative_emi_paise)} for {months(result.tenure_used_months)} at {result.indicative_rate_pa}%
            </p>
          </div>
          <Meter label="EMIs as share of income (FOIR)" value={result.foir} cap={result.foir_cap} />
          <Meter label="Loan as share of property value (LTV)" value={result.ltv} cap={result.ltv_cap} />
        </div>
        <ul className="space-y-2">
          {result.reasons.map((r) => (
            <li key={r.code} className="flex gap-2 text-sm">
              <span aria-hidden className={r.code === 'WITHIN_LIMITS' ? 'text-emerald-600' : 'text-amber-600'}>{r.code === 'WITHIN_LIMITS' ? '✓' : '!'}</span>
              <span className="text-slate-700">{r.message}</span>
            </li>
          ))}
        </ul>
      </div>
      <p className="mt-4 text-xs text-slate-500">{result.disclaimer} Policy {result.policy_version}.</p>
    </Card>
  )
}
