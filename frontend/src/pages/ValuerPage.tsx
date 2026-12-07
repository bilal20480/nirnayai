import { useCallback, useEffect, useState } from 'react'
import { Banner, Button, Card, MoneyInput } from '../components/ui'
import { ApiError, prop, type Assignment } from '../lib/api'
import { inrPaise, when } from '../lib/format'

/** Empanelled valuer: own assignments only, with what a site visit needs and nothing about the borrower's finances. */
export default function ValuerPage() {
  const [items, setItems] = useState<Assignment[] | null>(null)
  const load = useCallback(() => prop.assignments().then(setItems).catch(() => setItems([])), [])
  useEffect(() => { load() }, [load])

  if (!items) return <p className="text-slate-500">Loading…</p>
  const open = items.filter((i) => i.status === 'ASSIGNED')
  const done = items.filter((i) => i.status !== 'ASSIGNED')
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-brand-900">Valuation assignments</h1>
        <p className="text-slate-600">Visit the property, measure it and file your independent opinion of fair market value.</p>
      </div>
      {open.length === 0 && <Banner kind="info">No open assignments.</Banner>}
      {open.map((a) => <AssignmentCard key={a.id} a={a} onDone={load} />)}
      {done.length > 0 && (
        <Card title="Submitted">
          <ul className="space-y-1 text-sm">
            {done.map((a) => <li key={a.id}>{a.case_no} · {a.property.project_name ?? a.property.address.line1} · {inrPaise(a.value)} · {when(a.submitted_at)}</li>)}
          </ul>
        </Card>
      )}
    </div>
  )
}

function AssignmentCard({ a, onDone }: { a: Assignment; onDone: () => void }) {
  const p = a.property
  const [value, setValue] = useState<string | null>(null)
  const [area, setArea] = useState(p.built_up_area_sqft ? String(p.built_up_area_sqft) : '')
  const [stage, setStage] = useState('')
  const [remarks, setRemarks] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const valid = !!value && Number(value) > 0 && Number(area) >= 50

  const send = async () => {
    setBusy(true)
    setError(null)
    try {
      await prop.report(a.id, { value: value!, area_sqft: Number(area), construction_stage_pct: stage === '' ? null : Number(stage), remarks })
      onDone()
    } catch (e) {
      setError(e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'Report could not be submitted.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title={`${a.case_no}${a.round > 1 ? ' · third opinion' : ''}`} subtitle={`Assigned ${when(a.assigned_at)}`}>
      <div className="space-y-4">
        <div className="text-sm text-slate-700">
          <p className="font-medium text-slate-900">{p.project_name ? `${p.project_name} by ${p.builder_name ?? '—'}` : p.address.line1}</p>
          <p>{p.address.line1}, {p.address.city}, {p.address.state} {p.address.pincode}</p>
          <p>{p.property_type.replace(/_/g, ' ').toLowerCase()} · {p.transaction_type.replace(/_/g, ' ').toLowerCase()} · {p.occupancy?.replace(/_/g, ' ').toLowerCase() ?? '—'}
            {p.built_up_area_sqft ? ` · declared ${p.built_up_area_sqft} sq ft` : ''}</p>
        </div>
        <div className="grid gap-4 sm:grid-cols-3">
          <MoneyInput label="Fair market value" value={value} onChange={setValue} required />
          <label className="text-sm">
            <span className="block font-medium text-slate-800">Area measured (sq ft) <span className="text-red-700">*</span></span>
            <input className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" inputMode="numeric" value={area} onChange={(e) => setArea(e.target.value.replace(/\D/g, ''))} />
          </label>
          <label className="text-sm">
            <span className="block font-medium text-slate-800">Construction stage (%)</span>
            <input className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" inputMode="numeric" value={stage}
              onChange={(e) => setStage(e.target.value.replace(/\D/g, '').slice(0, 3))} placeholder="if under construction" />
          </label>
        </div>
        <label className="block text-sm">
          <span className="block font-medium text-slate-800">Remarks</span>
          <textarea className="mt-1 w-full rounded-lg border border-slate-300 p-2" rows={2} maxLength={1000} value={remarks} onChange={(e) => setRemarks(e.target.value)} />
        </label>
        {error && <Banner>{error}</Banner>}
        <Button onClick={send} busy={busy} disabled={!valid}>Submit report</Button>
      </div>
    </Card>
  )
}
