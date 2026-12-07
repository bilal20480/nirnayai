import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Banner, Button, Card, OutcomeBadge, Spinner, StatusBadge } from '../components/ui'
import { api, ApiError } from '../lib/api'
import { useConfig, useLabels } from '../lib/config'
import { ago, inr, months } from '../lib/format'
import type { Summary } from '../lib/types'

export default function MyApplications() {
  const cfg = useConfig()
  const L = useLabels()
  const navigate = useNavigate()
  const [items, setItems] = useState<Summary[] | null>(null)
  const [product, setProduct] = useState(cfg.products[0].value)
  const [purpose, setPurpose] = useState(cfg.products[0].purposes[0].value)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.list({ limit: 50 }).then((r) => setItems(r.items)).catch((e) => setError(e.message))
  }, [])

  const start = async () => {
    setBusy(true)
    setError(null)
    try {
      const app = await api.create(product, purpose)
      navigate(`/applications/${app.id}`)
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not start the application.')
      setBusy(false)
    }
  }

  const productCfg = cfg.products.find((p) => p.value === product)!
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-brand-200 bg-brand-50 px-5 py-4">
        <div>
          <p className="font-semibold text-brand-900">🎙️ Apply by voice · आवाज़ से आवेदन</p>
          <p className="text-sm text-slate-700">Saathi asks one question at a time in English or Hindi and reads your PAN, Aadhaar and salary slip for you.</p>
        </div>
        <Link to="/voice" className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-semibold text-white">Start with Saathi</Link>
      </div>
      <Card title="Start a new application" subtitle="Takes about 10 minutes. Your progress is saved automatically, so you can stop and continue later.">
        <div className="grid gap-4 md:grid-cols-[1fr_1fr_auto] md:items-end">
          <fieldset>
            <legend className="mb-1 text-sm font-medium text-slate-800">Loan type</legend>
            <div className="flex gap-2">
              {cfg.products.map((p) => (
                <button key={p.value} onClick={() => { setProduct(p.value); setPurpose(p.purposes[0].value) }}
                  aria-pressed={product === p.value}
                  className={`flex-1 rounded-lg border px-3 py-2 text-sm font-semibold ${product === p.value ? 'border-brand-700 bg-brand-700 text-white' : 'border-brand-200 bg-white text-brand-700'}`}>
                  {p.label}
                </button>
              ))}
            </div>
          </fieldset>
          <label className="block">
            <span className="mb-1 block text-sm font-medium text-slate-800">What is the loan for?</span>
            <select className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2" value={purpose} onChange={(e) => setPurpose(e.target.value)}>
              {productCfg.purposes.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
            </select>
          </label>
          <Button onClick={start} busy={busy}>Start application</Button>
        </div>
      </Card>

      {error && <Banner>{error}</Banner>}

      <Card title="My applications">
        {!items ? <Spinner /> : items.length === 0 ? (
          <p className="text-sm text-slate-600">No applications yet.</p>
        ) : (
          <ul className="divide-y divide-brand-100">
            {items.map((a) => (
              <li key={a.id}>
                <Link to={`/applications/${a.id}`} className="flex flex-wrap items-center justify-between gap-3 py-3 hover:bg-brand-50/60">
                  <div>
                    <p className="font-semibold text-brand-900">{a.case_no} · {L.product(a.product)}</p>
                    <p className="text-sm text-slate-600">{L.purpose(a.purpose)} · {inr(a.amount)} · {months(a.tenure_months)}</p>
                  </div>
                  <div className="flex items-center gap-3">
                    <OutcomeBadge outcome={a.precheck_outcome} />
                    <StatusBadge status={a.status} />
                    <span className="text-xs text-slate-500">updated {ago(a.updated_at)}</span>
                  </div>
                </Link>
                {a.status === 'DRAFT' && (
                  <Link to={`/voice?app=${a.id}`} className="-mt-1 mb-2 inline-block text-xs font-semibold text-brand-700 hover:underline">🎙️ Continue by voice</Link>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}
