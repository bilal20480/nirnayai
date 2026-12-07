import { useCallback } from 'react'
import { Card, Grid, MoneyInput, SaveIndicator, Select } from '../../components/ui'
import { api } from '../../lib/api'
import { useConfig } from '../../lib/config'
import { inr } from '../../lib/format'
import { useAutosave } from '../../lib/useAutosave'
import * as V from '../../lib/validate'
import type { StepProps } from '../Wizard'

type Loan = { product: string; purpose: string; amount: string | null; tenure_months: number | null; emi_day: number | null }

/** Client-side EMI preview: P·r·(1+r)^n / ((1+r)^n − 1) */
function emi(amount: number, ratePa: number, n: number) {
  const r = ratePa / 1200
  if (!amount || !n) return 0
  const g = Math.pow(1 + r, n)
  return (amount * r * g) / (g - 1)
}

export default function LoanStep({ app, onApp }: StepProps) {
  const cfg = useConfig()
  const validate = useCallback((d: Loan) => {
    const e: Record<string, string> = {}
    const lim = cfg.products.find((p) => p.value === d.product)!.limits
    if (d.amount) {
      const m = V.money(d.amount)
      if (m) e.amount = m
      else if (Number(d.amount) < lim.min_amount || Number(d.amount) > lim.max_amount)
        e.amount = `Enter between ${inr(lim.min_amount)} and ${inr(lim.max_amount)}.`
    }
    if (d.tenure_months !== null && (d.tenure_months < lim.min_tenure_months || d.tenure_months > lim.max_tenure_months))
      e.tenure_months = `Choose ${lim.min_tenure_months / 12}–${lim.max_tenure_months / 12} years.`
    return e
  }, [cfg])

  const { draft, set, errors, state, savedAt, failure } = useAutosave<Loan>({
    initial: { ...app.loan },
    validate,
    save: async (changes) => onApp(await api.patchLoan(app.id, changes)),
  })
  const product = cfg.products.find((p) => p.value === draft.product)!
  const years = Array.from({ length: product.limits.max_tenure_months / 12 }, (_, i) => i + 1)
  const preview = emi(Number(draft.amount), Number(product.limits.indicative_rate_pa), draft.tenure_months ?? 0)

  return (
    <Card title="Loan details" subtitle="How much do you need, and for how long?" actions={<SaveIndicator state={state} savedAt={savedAt} failure={failure} />}>
      <Grid>
        <Select label="Loan type" required value={draft.product} options={cfg.products.map((p) => ({ value: p.value, label: p.label }))}
          onChange={(v) => {
            if (!v) return
            set('product', v)
            set('purpose', cfg.products.find((p) => p.value === v)!.purposes[0].value)
          }} />
        <Select label="Purpose" required value={draft.purpose} options={product.purposes} onChange={(v) => v && set('purpose', v)} error={errors.purpose} />
        <MoneyInput label="Loan amount" required value={draft.amount} onChange={(v) => set('amount', v)} error={errors.amount}
          hint={`${inr(product.limits.min_amount)} to ${inr(product.limits.max_amount)}`} />
        <Select label="Repay over" required value={draft.tenure_months ? String(draft.tenure_months) : null}
          options={years.map((y) => ({ value: String(y * 12), label: `${y} year${y > 1 ? 's' : ''}` }))}
          onChange={(v) => set('tenure_months', v ? Number(v) : null)} error={errors.tenure_months} />
        <Select label="Preferred EMI date" value={draft.emi_day ? String(draft.emi_day) : null}
          options={Array.from({ length: 28 }, (_, i) => ({ value: String(i + 1), label: `${i + 1} of every month` }))}
          onChange={(v) => set('emi_day', v ? Number(v) : null)} hint="Choose a date soon after your salary or main income arrives." />
      </Grid>
      {preview > 0 && !errors.amount && (
        <div className="mt-6 rounded-xl bg-brand-50 p-4">
          <p className="text-sm text-slate-600">Estimated EMI at {product.limits.indicative_rate_pa}% a year</p>
          <p className="text-2xl font-bold text-brand-700">{inr(Math.round(preview))}<span className="text-base font-medium text-slate-600"> / month</span></p>
          <p className="mt-1 text-xs text-slate-500">Indicative only. The final rate depends on your profile and is shown in the Key Facts Statement before you sign.</p>
        </div>
      )}
    </Card>
  )
}
