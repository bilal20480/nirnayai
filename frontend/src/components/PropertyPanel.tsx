import { useCallback, useEffect, useState } from 'react'
import { ApiError, prop, type PropCheck, type PropertyFile } from '../lib/api'
import { inrPaise, when } from '../lib/format'
import { Banner, Button, Card, KeyValue } from './ui'

const RESULT: Record<string, string> = {
  PASS: 'bg-emerald-50 text-emerald-800 border-emerald-200', FLAG: 'bg-amber-50 text-amber-800 border-amber-200',
  FAIL: 'bg-red-50 text-red-800 border-red-200', PENDING: 'bg-slate-50 text-slate-700 border-slate-200',
}
const RESULT_LABEL: Record<string, string> = { PASS: 'OK', FLAG: 'Check', FAIL: 'Failed', PENDING: 'Pending' }
const VISIT: Record<string, string> = { ASSIGNED: 'visit scheduled', SUBMITTED: 'report received', CANCELLED: 'cancelled' }
const STAGE: Record<string, string> = {
  NOT_STARTED: 'Property valuation will start once an officer reviews your application.',
  IN_PROGRESS: 'Your property is being valued. A valuer will call you to arrange a site visit.',
  DONE: 'Valuation complete.',
}
const COLLATERAL: Record<string, string> = { PROVISIONAL: 'Provisional (AVM)', FINAL: 'Final', REVIEW: 'Needs review' }

function CheckRow({ c }: { c: PropCheck }) {
  return (
    <li className="flex items-start gap-3 py-2">
      <span className={`mt-0.5 shrink-0 rounded-full border px-2 py-0.5 text-xs font-semibold ${RESULT[c.result]}`}>{RESULT_LABEL[c.result]}</span>
      <div className="text-sm">
        <p className="font-medium text-slate-900">{c.label}{c.staff_only && <span className="ml-2 text-xs font-normal text-slate-500">(staff only)</span>}</p>
        <p className="text-slate-600">{c.message}</p>
      </div>
    </li>
  )
}

export function PropertyPanel({ appId, staff, canRun }: { appId: string; staff: boolean; canRun: boolean }) {
  const [f, setF] = useState<PropertyFile | null>(null)
  const [area, setArea] = useState('')
  const [floor, setFloor] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showComps, setShowComps] = useState(false)

  const load = useCallback(() => prop.get(appId).then(setF).catch(() => setF(null)), [appId])
  useEffect(() => {
    load()
    const id = window.setInterval(load, 10000) // valuer reports arrive while the page is open
    return () => window.clearInterval(id)
  }, [load])

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      setF(await prop.run(appId, { ...(area ? { area_sqft: Number(area) } : {}), ...(floor ? { floor: Number(floor) } : {}) }))
    } catch (e) {
      setError(e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'Valuation could not be started.')
    } finally {
      setBusy(false)
    }
  }

  if (!f) return null

  if (!staff) {
    return (
      <Card title="Property valuation" subtitle={STAGE[f.stage]}>
        <div className="space-y-3">
          {f.visits.length > 0 && (
            <ul className="text-sm text-slate-700">
              {f.visits.map((v, i) => <li key={i}>{v.firm}: {VISIT[v.status] ?? v.status}</li>)}
            </ul>
          )}
          {f.checks.length > 0 && <ul className="divide-y divide-slate-100">{f.checks.map((c) => <CheckRow key={c.check} c={c} />)}</ul>}
          {f.accepted_value !== null && <p className="text-sm">Property value accepted for your loan: <strong>{inrPaise(f.accepted_value)}</strong></p>}
        </div>
      </Card>
    )
  }

  const a = f.avm
  const col = f.collateral
  return (
    <Card title="Property valuation" subtitle={`AVM from registered sales, circle rate, RERA and title checks, independent valuers · ${f.policy_version}`}>
      <div className="space-y-5">
        {canRun && (
          <div className="flex flex-wrap items-end gap-3 rounded-lg border border-brand-100 bg-brand-50/40 p-3">
            <label className="text-sm">
              <span className="block font-medium text-slate-800">Built-up area (sq ft)</span>
              <input className="mt-1 w-36 rounded-lg border border-slate-300 px-3 py-2" inputMode="numeric" value={area}
                onChange={(e) => setArea(e.target.value.replace(/\D/g, ''))} placeholder={a?.subject.area_sqft ? String(a.subject.area_sqft) : 'from site visit'} />
            </label>
            <label className="text-sm">
              <span className="block font-medium text-slate-800">Floor</span>
              <input className="mt-1 w-24 rounded-lg border border-slate-300 px-3 py-2" inputMode="numeric" value={floor}
                onChange={(e) => setFloor(e.target.value.replace(/\D/g, ''))} placeholder={a?.subject.floor != null ? String(a.subject.floor) : 'auto'} />
            </label>
            <Button onClick={run} busy={busy}>{f.stage === 'NOT_STARTED' ? 'Start valuation' : 'Re-run AVM and checks'}</Button>
            <p className="w-full text-xs text-slate-500">Area and floor are only needed if they are missing from the application; the floor is read from the unit number when possible.</p>
          </div>
        )}
        {error && <Banner>{error}</Banner>}

        {a && (
          <section>
            <h3 className="font-semibold text-brand-900">Automated valuation (AVM)</h3>
            {a.value === null ? (
              <p className="text-sm text-amber-800">No estimate: {a.reason}.</p>
            ) : (
              <>
                <div className="mt-2 grid gap-3 sm:grid-cols-3">
                  <Stat label="Market value estimate" value={inrPaise(a.value)} sub={`${inrPaise(a.rate_per_sqft)}/sq ft × ${a.subject.area_sqft} sq ft`} strong />
                  <Stat label="Likely range (80%)" value={`${inrPaise(a.low)} – ${inrPaise(a.high)}`} sub={`calibrated error ±${((a.q80 ?? 0) * 100).toFixed(1)}%`} />
                  <Stat label="Confidence" value={a.confidence} sub={`${a.comparables.length} comparable sales · spread ${((a.dispersion ?? 0) * 100).toFixed(1)}%`} />
                </div>
                <p className="mt-2 text-xs text-slate-500">
                  Located by {a.subject.located_by} · {a.subject.segment.toLowerCase()} · floor {a.subject.floor ?? '—'} · age {a.subject.age_years} yr · {when(a.created_at)}
                </p>
                <Button variant="ghost" onClick={() => setShowComps(!showComps)}>{showComps ? 'Hide' : 'Show'} comparable sales</Button>
                {showComps && (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="text-slate-500">
                        <tr>
                          <th className="py-1 pr-2 font-medium">Distance</th><th className="pr-2 font-medium">Locality</th><th className="pr-2 font-medium">Sold</th>
                          <th className="pr-2 font-medium">Area</th><th className="pr-2 font-medium">Floor / age</th><th className="pr-2 font-medium">₹/sq ft</th>
                          <th className="pr-2 font-medium">Adjusted</th><th className="pr-2 font-medium">Time · size · age · floor</th><th className="font-medium">Weight</th>
                        </tr>
                      </thead>
                      <tbody>
                        {a.comparables.map((c) => (
                          <tr key={c.id} className="border-t border-slate-100 tabular-nums">
                            <td className="py-1 pr-2">{c.distance_m} m</td><td className="pr-2">{c.locality}</td><td className="pr-2">{c.sale_date}</td>
                            <td className="pr-2">{c.area_sqft}</td><td className="pr-2">{c.floor ?? '—'} / {c.age_years} yr</td>
                            <td className="pr-2">{inrPaise(c.rate)}</td><td className="pr-2 font-semibold">{inrPaise(c.adjusted_rate)}</td>
                            <td className="pr-2 text-slate-600">{['time', 'size', 'age', 'floor'].map((k) => c.adjustments[k].toFixed(3)).join(' · ')}</td>
                            <td>{c.weight.toFixed(3)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </section>
        )}

        {f.checks.length > 0 && (
          <section>
            <h3 className="font-semibold text-brand-900">Technical and legal checks</h3>
            <ul className="divide-y divide-slate-100">{f.checks.map((c) => <CheckRow key={c.check} c={c} />)}</ul>
          </section>
        )}

        {f.reports && f.reports.length > 0 && (
          <section>
            <h3 className="font-semibold text-brand-900">Valuer reports</h3>
            <ul className="mt-1 space-y-1 text-sm">
              {f.reports.map((r) => (
                <li key={r.id}>
                  <strong>{r.valuer}</strong> ({r.firm}{r.independent ? ', independent' : ', in-house'}){r.round > 1 ? ' · third opinion' : ''}:{' '}
                  {r.status === 'SUBMITTED'
                    ? <>{inrPaise(r.value)} for {r.detail.area_sqft} sq ft{r.detail.construction_stage_pct != null ? ` · ${r.detail.construction_stage_pct}% built` : ''}{r.detail.remarks ? ` · “${r.detail.remarks}”` : ''}</>
                    : <span className="text-slate-500">awaiting report</span>}
                </li>
              ))}
            </ul>
          </section>
        )}

        {col && (
          <section>
            <h3 className="font-semibold text-brand-900">Collateral value <span className="ml-2 text-sm font-normal text-slate-600">{COLLATERAL[col.status] ?? col.status}</span></h3>
            <KeyValue items={[
              ['Market value', inrPaise(col.market_value)],
              ['Value used for LTV', inrPaise(col.ltv_value)],
              ['Realisable value', inrPaise(col.realisable)],
              ['Distress value', inrPaise(col.distress)],
              ['Construction stage', col.construction_stage_pct != null ? `${col.construction_stage_pct}%` : '—'],
              ['Updated', when(col.updated_at)],
            ]} />
            <p className="mt-1 text-xs text-slate-500">Basis: {col.basis}. Eligibility is recalculated automatically when this changes.</p>
          </section>
        )}
      </div>
    </Card>
  )
}

function Stat({ label, value, sub, strong }: { label: string; value: string; sub?: string; strong?: boolean }) {
  return (
    <div className="rounded-lg border border-brand-100 bg-brand-50/40 p-3">
      <p className="text-xs text-slate-600">{label}</p>
      <p className={`tabular-nums ${strong ? 'text-xl font-bold text-brand-900' : 'text-base font-semibold text-slate-900'}`}>{value}</p>
      {sub && <p className="text-xs text-slate-500">{sub}</p>}
    </div>
  )
}
