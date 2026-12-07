import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Banner, Button, Card, OutcomeBadge, Spinner, StatusBadge } from '../components/ui'
import { api, ApiError } from '../lib/api'
import { useLabels } from '../lib/config'
import { inr, months, STATUS_LABEL, when } from '../lib/format'
import type { Status, Summary } from '../lib/types'

const FILTERS: (Status | '')[] = ['SUBMITTED', 'IN_PROCESSING', 'ON_HOLD', 'APPROVED', 'SANCTIONED', 'DECLINED', 'DRAFT', 'WITHDRAWN', 'EXPIRED', '']

export default function StaffQueue({ embedded = false }: { embedded?: boolean } = {}) {
  const L = useLabels()
  const [status, setStatus] = useState<Status | ''>('SUBMITTED')
  const [counts, setCounts] = useState<Record<string, number>>({})
  const [items, setItems] = useState<Summary[] | null>(null)
  const [cursor, setCursor] = useState<string | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [search, setSearch] = useState('')
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async (reset: boolean, from: string | null = null) => {
    setError(null)
    const q = search.trim().toUpperCase()
    const isPan = /^[A-Z]{5}\d{4}[A-Z]$/.test(q)
    try {
      const page = await api.list({
        status: q ? '' : status, cursor: from, limit: 25,
        case_no: q && !isPan ? q : undefined, pan: isPan ? q : undefined,
      })
      setItems((prev) => (reset ? page.items : [...(prev ?? []), ...page.items]))
      setCursor(page.next_cursor)
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not load the queue.')
      if (reset) setItems([])
    }
  }, [status, search])

  useEffect(() => {
    load(true)
    api.counts().then(setCounts).catch(() => undefined)
  }, [status]) // eslint-disable-line react-hooks/exhaustive-deps

  const total = Object.values(counts).reduce((a, b) => a + b, 0)
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        {embedded ? <span /> : <h1 className="text-2xl font-bold text-brand-900">Application queue</h1>}
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); setItems(null); load(true) }}>
          <label className="sr-only" htmlFor="q">Search by case number or PAN</label>
          <input id="q" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Case no. or PAN"
            className="w-56 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm" />
          <Button type="submit" variant="secondary">Search</Button>
          {search && <Button variant="ghost" onClick={() => { setSearch(''); setTimeout(() => { setItems(null); load(true) }) }}>Clear</Button>}
        </form>
      </div>

      <div className="flex flex-wrap gap-2" role="tablist" aria-label="Filter by status">
        {FILTERS.map((f) => (
          <button key={f || 'ALL'} role="tab" aria-selected={status === f} onClick={() => { setItems(null); setStatus(f) }}
            className={`rounded-full px-3.5 py-1.5 text-sm font-medium ${status === f ? 'bg-brand-700 text-white' : 'border border-brand-200 bg-white text-brand-700'}`}>
            {f ? STATUS_LABEL[f] : 'All'} <span className="opacity-75">({f ? counts[f] ?? 0 : total})</span>
          </button>
        ))}
      </div>

      {error && <Banner>{error}</Banner>}

      <Card>
        {!items ? <Spinner /> : items.length === 0 ? <p className="text-sm text-slate-600">No applications here.</p> : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-brand-100 text-xs uppercase tracking-wide text-slate-500">
                <tr><th className="py-2 pr-4">Case</th><th className="pr-4">Applicant</th><th className="pr-4">Loan</th><th className="pr-4">Amount</th><th className="pr-4">Pre-check</th><th className="pr-4">Status</th><th>Received</th></tr>
              </thead>
              <tbody className="divide-y divide-brand-50">
                {items.map((a) => (
                  <tr key={a.id} className="hover:bg-brand-50/60">
                    <td className="py-2.5 pr-4"><Link className="font-semibold text-brand-700" to={`/applications/${a.id}`}>{a.case_no}</Link></td>
                    <td className="pr-4">{a.primary_name ?? '—'}</td>
                    <td className="pr-4">{L.product(a.product)}<span className="block text-xs text-slate-500">{L.purpose(a.purpose)}</span></td>
                    <td className="pr-4">{inr(a.amount)}<span className="block text-xs text-slate-500">{months(a.tenure_months)}</span></td>
                    <td className="pr-4"><OutcomeBadge outcome={a.precheck_outcome} /></td>
                    <td className="pr-4"><StatusBadge status={a.status} /></td>
                    <td className="text-slate-600">{when(a.submitted_at ?? a.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {cursor && (
          <div className="mt-4 text-center">
            <Button variant="secondary" busy={loadingMore} onClick={async () => { setLoadingMore(true); await load(false, cursor); setLoadingMore(false) }}>Load more</Button>
          </div>
        )}
      </Card>
    </div>
  )
}
