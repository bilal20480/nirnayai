import { useCallback, useEffect, useState } from 'react'
import { elig, type EligHistory, type Eligibility, type WhatIf } from '../lib/api'
import { inrPaise, months, when } from '../lib/format'
import { Banner, Button, Card, KeyValue } from './ui'

const OUTCOME: Record<string, [string, string]> = {
  ELIGIBLE: ['Eligible for the full amount', 'bg-emerald-50 text-emerald-800 border-emerald-200'],
  PARTIAL: ['Eligible for a lower amount', 'bg-amber-50 text-amber-800 border-amber-200'],
  NOT_ELIGIBLE: ['Not eligible on current information', 'bg-red-50 text-red-800 border-red-200'],
}
const SOURCE: Record<string, string> = {
  BANK_SALARY_CREDITS: 'Bank salary credits', SALARY_SLIPS: 'Salary slips', AIS_26AS: 'AIS / Form 26AS', DECLARED: 'Declared',
  ITR: 'Income-tax returns', GST_SURROGATE: 'GST turnover', BANKING_ABB: 'Average bank balance',
}
const CONSTRAINT: Record<string, string> = {
  INCOME: 'Repayment capacity (FOIR)', LTV: 'Property value (LTV)', INCOME_MULTIPLE: 'Income multiple', PRODUCT_MAX: 'Product maximum',
}
const CONF: Record<string, string> = { HIGH: 'text-emerald-700', MEDIUM: 'text-amber-700', LOW: 'text-red-700', NONE: 'text-slate-500' }
const TRIGGER: Record<string, string> = {
  on_demand: 'first assessment', 'data.aa_fetched': 'bank statement received', 'data.bureau_pulled': 'credit report pulled',
  'data.gst_fetched': 'GST returns received', 'data.tax_fetched': 'tax records received', 'document.processed': 'document checked',
  'document.corrected': 'document corrected', 'data.consent_revoked': 'consent withdrawn',
  'property.valued': 'property valued', 'policy.changed': 'eligibility policy updated', 'inputs.changed': 'application details changed',
}

export function EligibilityCard({ appId, staff, tenure }: { appId: string; staff: boolean; tenure: number | null }) {
  const [e, setE] = useState<Eligibility | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [t, setT] = useState<number>(tenure ?? 240)
  const [w, setW] = useState<WhatIf | null>(null)
  const [hist, setHist] = useState<EligHistory[] | null>(null)

  const load = useCallback(
    () => elig.get(appId).then((r) => { setE(r); setError(null) }).catch(() => setError('Eligibility could not be calculated right now.')),
    [appId],
  )
  useEffect(() => {
    load()
    const id = window.setInterval(load, 8000) // picks up new statements, bureau data and documents without a reload
    return () => window.clearInterval(id)
  }, [load])

  // what-if: debounced so dragging the slider sends one request; nothing is stored
  const base = e?.tenure_months
  useEffect(() => {
    if (base === undefined || t === base) return
    const id = window.setTimeout(() => elig.whatIf(appId, t).then(setW).catch(() => setW(null)), 200)
    return () => window.clearTimeout(id)
  }, [t, base, appId])

  if (error) return <Card title="Assessed eligibility"><Banner>{error}</Banner></Card>
  if (!e) return <Card title="Assessed eligibility"><p className="text-sm text-slate-500">Calculating…</p></Card>
  const [label, style] = OUTCOME[e.outcome]
  const what = w && t !== e.tenure_months ? w : null
  const shown = what ?? e
  const maxT = Math.max(60, e.max_tenure_months ?? 360)

  return (
    <Card title="Assessed eligibility" subtitle={`From verified information · updated ${when(e.created_at)} (${TRIGGER[e.trigger] ?? e.trigger})`}>
      <div className="space-y-5">
        <div className="flex flex-wrap items-center gap-3">
          <span className={`rounded-full border px-3 py-1 text-sm font-semibold ${style}`}>{label}</span>
          {e.outcome !== 'ELIGIBLE' && e.eligible > 0 && <span className="text-sm text-slate-600">Limited by {e.binding_label}.</span>}
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          <Stat label="You asked for" value={inrPaise(e.requested)} />
          <Stat label={what ? `Eligible at ${months(t)}` : 'Maximum eligible loan'} value={inrPaise(shown.eligible)} strong />
          <Stat label={`EMI at ${e.rate_pa}% p.a.`} value={inrPaise(shown.emi_at_offer)} sub={`for ${inrPaise(shown.offer)} over ${months(shown.tenure_months)}`} />
        </div>

        <div>
          <label htmlFor="whatif-tenure" className="block text-sm font-medium text-slate-800">Try a different tenure: <strong>{months(t)}</strong></label>
          <input id="whatif-tenure" type="range" min={60} max={maxT} step={12} value={Math.min(t, maxT)}
            onChange={(ev) => setT(Number(ev.target.value))} className="mt-2 w-full accent-brand-700" />
          {what && (
            <p className="mt-1 text-sm text-slate-600" role="status">
              At {months(t)}: up to {inrPaise(what.eligible)}, limited by {what.binding_label}; EMI {inrPaise(what.emi_at_offer)}. This is only a preview — the application is not changed.
            </p>
          )}
        </div>

        {!staff && <p className="text-xs text-slate-500">This updates automatically as your bank statements, credit report and documents are checked. Final approval follows underwriting.</p>}

        {staff && e.applicants && (
          <div className="space-y-4 border-t border-brand-100 pt-4">
            <h3 className="font-semibold text-brand-900">Income by applicant</h3>
            {e.applicants.map((a) => (
              <section key={a.applicant_id} className="rounded-lg border border-slate-200 p-3">
                <p className="text-sm font-semibold text-slate-900">
                  {a.name} <span className="font-normal text-slate-500">· {a.role === 'PRIMARY' ? 'primary' : 'co-applicant'} · {a.programme ?? '—'}</span>
                </p>
                <p className="text-sm">
                  Assessed income <strong>{inrPaise(a.assessed_income)}</strong>/month · confidence <span className={`font-semibold ${CONF[a.confidence]}`}>{a.confidence}</span>
                </p>
                {a.sources.length > 0 && (
                  <table className="mt-2 w-full text-left text-xs">
                    <thead className="text-slate-500">
                      <tr><th className="py-1 pr-2 font-medium">Source</th><th className="pr-2 font-medium">Monthly</th><th className="font-medium">How it was worked out</th></tr>
                    </thead>
                    <tbody>
                      {a.sources.map((s, i) => (
                        <tr key={i} className="border-t border-slate-100 align-top">
                          <td className="py-1 pr-2">{SOURCE[s.source] ?? s.source}</td>
                          <td className="pr-2 tabular-nums">{s.monthly !== null ? inrPaise(s.monthly) : `EMI ≤ ${inrPaise(s.emi_capacity)}`}</td>
                          <td className="text-slate-600">{s.basis}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </section>
            ))}
            <KeyValue items={[
              ['Household income', `${inrPaise(e.household_income)}/month`],
              ['Existing obligations', `${inrPaise(e.obligations)}/month`],
              ['FOIR limit', `${e.foir_cap}% (${e.emi_basis})`],
              ['Maximum EMI', inrPaise(e.max_emi)],
              ['FOIR at offer', e.foir_at_offer ? `${e.foir_at_offer}%` : '—'],
              ['Maximum tenure', months(e.max_tenure_months)],
              ['Property value used', `${inrPaise(e.property_value)} (${e.property_basis ?? 'declared'})`],
            ]} />
            {e.obligation_lines && e.obligation_lines.length > 0 && (
              <ul className="text-xs text-slate-600">
                {e.obligation_lines.map((o, i) => (
                  <li key={i}>
                    {o.applicant}: {o.source === 'BUREAU' ? `credit bureau EMIs ${inrPaise(o.emi)} + cards ${inrPaise(o.card_notional)}` : `declared loan (${o.lender ?? 'lender not given'}) ${inrPaise(o.emi)}`}
                  </li>
                ))}
              </ul>
            )}
            <div>
              <h4 className="text-sm font-semibold text-slate-800">Limits</h4>
              <ul className="mt-1 space-y-1 text-sm">
                {Object.entries(e.constraints ?? {}).sort((a, b) => a[1] - b[1]).map(([k, v]) => (
                  <li key={k} className={k === e.binding_constraint ? 'font-semibold text-brand-900' : 'text-slate-600'}>
                    {CONSTRAINT[k] ?? k}{k === 'LTV' && e.ltv_cap ? ` (${Number(e.ltv_cap).toFixed(0)}%)` : ''}: {inrPaise(v)}{k === e.binding_constraint ? ' ← binding' : ''}
                  </li>
                ))}
              </ul>
            </div>
            {e.flags && e.flags.length > 0 && (
              <div className="space-y-1">{e.flags.map((f, i) => <p key={i} className="text-sm text-amber-800">⚠ {f.applicant}: {f.message}</p>)}</div>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="ghost" onClick={() => elig.history(appId).then(setHist)}>Show assessment history</Button>
              <span className="text-xs text-slate-500">Policy {e.policy_version} · inputs {e.inputs_hash?.slice(0, 12)}</span>
            </div>
            {hist && (
              <ol className="space-y-1 text-xs text-slate-600">
                {hist.map((h) => (
                  <li key={h.id}>
                    {when(h.created_at)} — {TRIGGER[h.trigger] ?? h.trigger}: {OUTCOME[h.outcome]?.[0]}, {inrPaise(h.eligible)} ({CONSTRAINT[h.binding] ?? h.binding}) · {h.inputs_hash}
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}
      </div>
    </Card>
  )
}

function Stat({ label, value, sub, strong }: { label: string; value: string; sub?: string; strong?: boolean }) {
  return (
    <div className="rounded-lg border border-brand-100 bg-brand-50/40 p-3">
      <p className="text-xs text-slate-600">{label}</p>
      <p className={`tabular-nums ${strong ? 'text-xl font-bold text-brand-900' : 'text-lg font-semibold text-slate-900'}`}>{value}</p>
      {sub && <p className="text-xs text-slate-500">{sub}</p>}
    </div>
  )
}
