import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Banner, Button, Card, Spinner } from '../components/ui'
import { monitoring, type LoanEws, type MonAlert, type ModelDrift, type MonSummary, type OpsHealth } from '../lib/api'
import { inrPaise, when } from '../lib/format'
import { getSession } from '../lib/session'

export const SEV: Record<string, string> = {
  RED: 'bg-red-100 text-red-800', AMBER: 'bg-amber-100 text-amber-800', GREEN: 'bg-emerald-100 text-emerald-800',
  STABLE: 'bg-emerald-100 text-emerald-800', MONITOR: 'bg-amber-100 text-amber-800', SHIFT: 'bg-red-100 text-red-800', INSUFFICIENT_DATA: 'bg-slate-100 text-slate-600',
}
const OPS_LABEL: Record<string, string> = {
  outbox_lag_seconds: 'Oldest undelivered event (s)', dead_events: 'Dead events', jobs_queued: 'Document jobs queued', jobs_failed_24h: 'Jobs failed (24 h)',
  doc_p90_seconds: 'Document processing p90 (s)', overdue_share_pct: 'Open cases past SLA (%)',
}
const TABS: [string, string][] = [['alerts', 'Alerts'], ['model', 'Model drift'], ['portfolio', 'Portfolio early warnings'], ['ops', 'Operations']]

function Pill({ v }: { v: string }) {
  return <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${SEV[v] ?? 'bg-slate-100 text-slate-700'}`}>{v.replace('_', ' ').toLowerCase()}</span>
}

/** Monitoring (docs/15): alerts, scorecard population stability, loan early warnings, operational health. */
export default function MonitoringPage() {
  const [tab, setTab] = useState('alerts')
  const [summary, setSummary] = useState<MonSummary | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const admin = getSession()?.role === 'admin'
  const loadSummary = useCallback(() => monitoring.summary().then(setSummary).catch(() => undefined), [])
  useEffect(() => { loadSummary() }, [loadSummary])
  const run = async () => { const r = await monitoring.run(); setMsg(`Cycle ran in ${r.duration_ms} ms: ${r.counts.raised} raised, ${r.counts.resolved} resolved.`); loadSummary(); setTab((t) => t) }
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-brand-900">Monitoring</h1>
          <p className="text-slate-600">{summary?.last_run ? `Last cycle ${when(summary.last_run.at)} (${summary.last_run.trigger}, ${summary.last_run.duration_ms} ms)` : 'No cycle has run yet'}
            {' · '}active alerts: {summary?.active_alerts.RED ?? 0} red, {summary?.active_alerts.AMBER ?? 0} amber</p>
        </div>
        {admin && <Button variant="secondary" onClick={run}>Run a cycle now</Button>}
      </div>
      {msg && <Banner kind="info">{msg}</Banner>}
      <div className="flex flex-wrap gap-2" role="tablist">
        {TABS.map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            className={`rounded-full px-3.5 py-1.5 text-sm font-medium ${tab === k ? 'bg-brand-700 text-white' : 'border border-brand-200 bg-white text-brand-700'}`}>{l}</button>
        ))}
      </div>
      {tab === 'alerts' && <Alerts key={summary?.last_run?.at} onChange={loadSummary} />}
      {tab === 'model' && <Model />}
      {tab === 'portfolio' && <Portfolio />}
      {tab === 'ops' && <Ops />}
    </div>
  )
}

function Alerts({ onChange }: { onChange: () => void }) {
  const [status, setStatus] = useState('ACTIVE')
  const [items, setItems] = useState<MonAlert[] | null>(null)
  const [notes, setNotes] = useState<Record<string, string>>({})
  const load = useCallback(() => monitoring.alerts(status).then((r) => setItems(r.alerts)).catch(() => setItems([])), [status])
  useEffect(() => { load() }, [load])
  const act = async (fn: () => Promise<unknown>) => { await fn(); load(); onChange() }
  return (
    <Card>
      <div className="mb-3 flex gap-2 text-sm">
        {['ACTIVE', 'RESOLVED'].map((s) => <Button key={s} variant={status === s ? 'secondary' : 'ghost'} onClick={() => setStatus(s)}>{s === 'ACTIVE' ? 'Active' : 'Resolved'}</Button>)}
      </div>
      {!items ? <Spinner /> : items.length === 0 ? <p className="text-sm text-slate-600">No alerts.</p> : (
        <ul className="divide-y divide-slate-100 text-sm">
          {items.map((a) => (
            <li key={a.id} className="space-y-1 py-2">
              <p className="flex flex-wrap items-center gap-2"><Pill v={a.severity} /><span className="text-xs font-semibold uppercase text-slate-500">{a.scope}</span>
                <span className="font-medium text-slate-900">{a.title}</span>
                {a.application_id ? <Link className="font-semibold text-brand-700" to={`/applications/${a.application_id}`}>{a.subject}</Link> : <span className="text-slate-500">{a.subject}</span>}
                <span className="text-xs text-slate-500">{a.status.toLowerCase()} · seen {a.occurrences}× · last {when(a.last_seen)}</span></p>
              <p className="break-all text-xs text-slate-600">{Object.entries(a.detail).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`).join(' · ')}</p>
              {a.note && <p className="text-xs text-slate-600">Note ({a.acknowledged_by ?? a.resolved_by}): {a.note}</p>}
              {a.status !== 'RESOLVED' && (
                <div className="flex flex-wrap gap-2">
                  <input className="min-w-56 flex-1 rounded-lg border border-slate-300 px-2 py-1 text-xs" placeholder="Note" value={notes[a.id] ?? ''} onChange={(e) => setNotes({ ...notes, [a.id]: e.target.value })} />
                  {a.status === 'OPEN' && <Button variant="ghost" onClick={() => act(() => monitoring.ack(a.id, notes[a.id] ?? ''))}>Acknowledge</Button>}
                  <Button variant="ghost" disabled={(notes[a.id] ?? '').trim().length < 5} onClick={() => act(() => monitoring.resolve(a.id, notes[a.id] ?? ''))}>Resolve</Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

function Bars({ rows }: { rows: { label: string; expected: number; actual: number }[] }) {
  const max = Math.max(0.01, ...rows.flatMap((r) => [r.expected, r.actual]))
  return (
    <div className="space-y-1">
      {rows.map((r) => (
        <div key={r.label} className="flex items-center gap-2 text-xs">
          <span className="w-28 shrink-0 truncate text-slate-600">{r.label}</span>
          <div className="flex-1 space-y-0.5">
            <div className="h-1.5 rounded bg-slate-300" style={{ width: `${(100 * r.expected) / max}%` }} />
            <div className="h-1.5 rounded bg-brand-500" style={{ width: `${(100 * r.actual) / max}%` }} />
          </div>
          <span className="w-24 shrink-0 tabular-nums text-slate-600">{(100 * r.expected).toFixed(1)}% → {(100 * r.actual).toFixed(1)}%</span>
        </div>
      ))}
    </div>
  )
}

function Model() {
  const [m, setM] = useState<ModelDrift | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  useEffect(() => { monitoring.model().then(setM).catch(() => undefined) }, [])
  if (!m) return <Spinner />
  const labels = ['< ' + m.cuts[0], ...m.cuts.slice(0, -1).map((c, i) => `${c}–${m.cuts[i + 1]}`), `≥ ${m.cuts[m.cuts.length - 1]}`]
  return (
    <div className="space-y-4">
      <Card title="Score population stability" subtitle={`${m.model_version} · last ${m.window_days} days · ${m.sample} applications scored`}>
        <div className="space-y-3 text-sm">
          <p className="flex items-center gap-2">PSI {m.score_psi ?? '—'} <Pill v={m.score_band} />
            <span className="text-xs text-slate-500">stable below {m.thresholds.monitor}, shift above {m.thresholds.shift}{m.sample < m.min_sample ? ` · needs at least ${m.min_sample} applications` : ''}</span></p>
          <Bars rows={m.score_bins.map((b, i) => ({ label: labels[i], expected: b.expected, actual: b.actual }))} />
          <p className="text-xs text-slate-500">Grey: training population. Blue: applications scored in the window. {m.note}</p>
        </div>
      </Card>
      <Card title="Characteristic stability (CSI)" subtitle="Largest shift first">
        <ul className="divide-y divide-slate-100 text-sm">
          {m.characteristics.map((c) => (
            <li key={c.key} className="py-1.5">
              <button className="flex w-full items-center gap-2 text-left" onClick={() => setOpen(open === c.key ? null : c.key)}>
                <span className="flex-1 text-slate-900">{c.label}</span><span className="tabular-nums text-slate-600">{c.csi ?? '—'}</span><Pill v={c.band} />
              </button>
              {open === c.key && <div className="mt-2"><Bars rows={c.bins} /></div>}
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Decisions by week">
        <table className="w-full text-left text-sm tabular-nums">
          <thead className="text-xs text-slate-500"><tr><th className="py-1">Week of</th><th>Decisions</th><th>Approved</th><th>Approval rate</th><th>Straight-through</th></tr></thead>
          <tbody>{m.weeks.map((w) => <tr key={w.week} className="border-t border-slate-100"><td className="py-1">{w.week}</td><td>{w.decisions}</td><td>{w.approved}</td><td>{w.approval_rate_pct ?? '—'}{w.approval_rate_pct != null ? '%' : ''}</td><td>{w.stp}</td></tr>)}</tbody>
        </table>
        <p className="mt-2 text-xs text-slate-500">Grades in the window: {Object.entries(m.grades).map(([g, n]) => `${g} ${n}`).join(' · ') || '—'}</p>
      </Card>
    </div>
  )
}

function Portfolio() {
  const [p, setP] = useState<{ loans: LoanEws[]; counts: Record<string, number> } | null>(null)
  useEffect(() => { monitoring.portfolio().then(setP).catch(() => undefined) }, [])
  if (!p) return <Spinner />
  return (
    <Card title="Approved and sanctioned loans" subtitle={`${p.counts.RED} red · ${p.counts.AMBER} amber · ${p.counts.GREEN} green — compared with the data each decision used`}>
      {p.loans.length === 0 ? <p className="text-sm text-slate-600">No loans to monitor yet.</p> : (
        <ul className="divide-y divide-slate-100 text-sm">
          {p.loans.map((l) => (
            <li key={l.application_id} className="flex flex-wrap items-center gap-3 py-2">
              <Pill v={l.ews} /><Link className="font-semibold text-brand-700" to={`/applications/${l.application_id}`}>{l.case_no}</Link>
              <span>{l.borrower}</span><span className="tabular-nums text-slate-600">{inrPaise(l.amount)}</span><span className="text-xs text-slate-500">{l.status.toLowerCase()}</span>
              <span className="text-xs text-slate-700">{l.signals.map((s) => s.title).join('; ') || 'No warning signs'}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

function Ops() {
  const [o, setO] = useState<OpsHealth | null>(null)
  useEffect(() => { monitoring.ops().then(setO).catch(() => undefined) }, [])
  if (!o) return <Spinner />
  return (
    <Card title="Operational health">
      <ul className="grid gap-3 sm:grid-cols-3">
        {Object.entries(o.status).map(([k, s]) => (
          <li key={k} className="rounded-lg border border-slate-200 p-3 text-sm">
            <p className="text-xs text-slate-500">{OPS_LABEL[k] ?? k}</p>
            <p className="flex items-center gap-2 text-lg font-semibold tabular-nums">{o.metrics[k]} <Pill v={s} /></p>
            <p className="text-xs text-slate-400">amber &gt; {o.thresholds[k].amber} · red &gt; {o.thresholds[k].red}</p>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs text-slate-500">{o.metrics.outbox_pending} events pending · {o.metrics.documents_24h} documents processed in 24 h · {o.metrics.open_cases} open cases, {o.metrics.overdue_cases} overdue</p>
    </Card>
  )
}
