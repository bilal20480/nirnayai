import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, fraud, type Fraud, type FraudNode } from '../lib/api'
import { when } from '../lib/format'
import { Banner, Button, Card } from './ui'

const BAND: Record<string, string> = {
  LOW: 'bg-emerald-50 text-emerald-800 border-emerald-200', MEDIUM: 'bg-amber-50 text-amber-800 border-amber-200', HIGH: 'bg-red-50 text-red-800 border-red-200',
}
const REVIEW: Record<string, string> = {
  NONE: 'No review needed', OPEN: 'Awaiting review', CLEARED: 'Cleared by reviewer', CONFIRMED: 'Confirmed as fraud', REOPENED: 'Reopened: new signals since the last review',
}
const KIND_COLOUR: Record<string, string> = {
  PAN: '#7c3aed', AADHAAR: '#7c3aed', MOBILE: '#2563eb', EMAIL: '#0891b2', DEVICE: '#64748b', BANK: '#b45309',
  PROPERTY: '#dc2626', DOCUMENT: '#db2777', ADDRESS: '#65a30d',
}

/** Staff only: identifier links to other applications, rings, EWS signals and the FCU decision (docs/08). */
export function FraudPanel({ appId }: { appId: string }) {
  const [f, setF] = useState<Fraud | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)

  const load = useCallback(() => fraud.get(appId).then((x) => { setF(x); setError(null) }).catch(() => setError('Fraud checks could not run right now.')), [appId])
  useEffect(() => {
    load()
    const id = window.setInterval(load, 10000) // new applications that link to this one show up without a reload
    return () => window.clearInterval(id)
  }, [load])

  const decide = async (decision: 'CLEARED' | 'CONFIRMED') => {
    setBusy(true)
    setFormError(null)
    try {
      setF(await fraud.review(appId, decision, note))
      setNote('')
    } catch (e) {
      setFormError(e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'The decision could not be saved.')
    } finally {
      setBusy(false)
    }
  }

  if (error) return <Card title="Fraud checks"><Banner>{error}</Banner></Card>
  if (!f) return null
  const needsReview = f.band !== 'LOW' && f.review_status !== 'CLEARED' && f.review_status !== 'CONFIRMED'

  return (
    <Card title="Fraud checks" subtitle={`Links to other applications through shared identifiers · ${f.policy_version} · updated ${when(f.created_at)}`}>
      <div className="space-y-5">
        <div className="flex flex-wrap items-center gap-3">
          <span className={`rounded-full border px-3 py-1 text-sm font-semibold ${BAND[f.band]}`}>{f.band} · {f.score}/100</span>
          <span className="text-sm text-slate-700">{f.action}</span>
          <span className="ml-auto text-sm text-slate-600">{REVIEW[f.review_status]}</span>
        </div>

        {f.signals.length === 0 ? (
          <p className="text-sm text-slate-600">No links to other people's applications. {f.graph.identifiers_indexed} identifiers checked (PAN, Aadhaar, mobile, email, device, bank account, property, documents, address).</p>
        ) : (
          <section>
            <h3 className="font-semibold text-brand-900">Early warning signals</h3>
            <ul className="mt-1 divide-y divide-slate-100">
              {f.signals.map((s) => (
                <li key={s.code} className="py-2 text-sm">
                  <p className="font-medium text-slate-900">{s.title} <span className="text-xs font-normal text-slate-500">weight {s.weight}</span></p>
                  <ul className="mt-0.5 space-y-0.5 text-slate-600">
                    {s.evidence.map((e, i) => (
                      <li key={i}>
                        {e.display}
                        {e.case_no && e.application_id && <> · <Link className="font-medium text-brand-700" to={`/applications/${e.application_id}`}>{e.case_no}</Link></>}
                        {e.people ? ` · ${e.people} people in ${e.days} days` : ''}
                        {e.detail ? ` · ${e.detail}` : ''}
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </ul>
          </section>
        )}

        {f.graph.applications > 1 && <Graph nodes={f.graph.nodes} edges={f.graph.edges} />}
        {f.graph.hubs.length > 0 && (
          <p className="text-xs text-slate-500">Shared by too many applications to be meaningful, so not followed: {f.graph.hubs.map((h) => `${h.display} (${h.applications})`).join(', ')}.</p>
        )}

        {f.review && (
          <p className="text-sm text-slate-700">
            Last decision: <strong>{f.review.decision.toLowerCase()}</strong> by {f.review.reviewer}, {when(f.review.at)}{f.review.score_at_review != null ? ` (score then ${f.review.score_at_review})` : ''}: “{f.review.note}”
          </p>
        )}

        {f.band !== 'LOW' && f.review_status !== 'CONFIRMED' && (
          <section className="space-y-2 rounded-lg border border-slate-200 p-3">
            <h3 className="font-semibold text-brand-900">{needsReview ? 'Review decision' : 'Change the decision'}</h3>
            <p className="text-xs text-slate-500">Fraud is never declared automatically. Record what you verified; confirming fraud flags every linked application.</p>
            <textarea className="w-full rounded-lg border border-slate-300 p-2 text-sm" rows={2} maxLength={1000} value={note}
              placeholder="What was checked and the outcome (at least 10 characters)" onChange={(e) => setNote(e.target.value)} />
            {formError && <Banner>{formError}</Banner>}
            <div className="flex gap-2">
              <Button variant="secondary" onClick={() => decide('CLEARED')} busy={busy} disabled={note.trim().length < 10}>Clear: not fraud</Button>
              <Button variant="danger" onClick={() => decide('CONFIRMED')} busy={busy} disabled={note.trim().length < 10}>Confirm fraud</Button>
            </div>
          </section>
        )}
      </div>
    </Card>
  )
}

/** Radial layout: this application in the centre, shared identifiers around it, linked applications outside. */
function Graph({ nodes, edges }: { nodes: FraudNode[]; edges: { from: string; to: string }[] }) {
  const W = 640, H = 380, cx = W / 2, cy = H / 2
  const root = nodes.find((n) => n.root)
  const ids = nodes.filter((n) => n.type === 'identifier')
  const apps = nodes.filter((n) => n.type === 'application' && !n.root)
  const pos: Record<string, [number, number]> = {}
  if (root) pos[root.id] = [cx, cy]
  ids.forEach((n, i) => { const a = (2 * Math.PI * i) / Math.max(1, ids.length) - Math.PI / 2; pos[n.id] = [cx + 120 * Math.cos(a), cy + 95 * Math.sin(a)] })
  apps.forEach((n, i) => { const a = (2 * Math.PI * i) / Math.max(1, apps.length) - Math.PI / 2 + 0.3; pos[n.id] = [cx + 270 * Math.cos(a), cy + 160 * Math.sin(a)] })
  return (
    <section>
      <h3 className="font-semibold text-brand-900">Linked applications</h3>
      <svg viewBox={`0 0 ${W} ${H}`} className="mt-1 w-full max-w-3xl rounded-lg border border-slate-100 bg-slate-50/50" role="img" aria-label="Graph of linked applications">
        {edges.map((e, i) => pos[e.from] && pos[e.to] && (
          <line key={i} x1={pos[e.from][0]} y1={pos[e.from][1]} x2={pos[e.to][0]} y2={pos[e.to][1]} stroke="#cbd5e1" strokeWidth={1.5} />
        ))}
        {ids.map((n) => (
          <g key={n.id} transform={`translate(${pos[n.id][0]},${pos[n.id][1]})`}>
            <circle r={7} fill={KIND_COLOUR[n.kind ?? ''] ?? '#475569'} />
            <text y={-11} textAnchor="middle" fontSize={10} fill="#334155">{n.label}</text>
          </g>
        ))}
        {[root, ...apps].filter(Boolean).map((n) => n && (
          <g key={n.id} transform={`translate(${pos[n.id][0]},${pos[n.id][1]})`}>
            <rect x={-58} y={-13} width={116} height={26} rx={6} fill={n.root ? '#1e3a8a' : n.confirmed ? '#b91c1c' : '#ffffff'} stroke={n.root ? '#1e3a8a' : '#94a3b8'} />
            <text y={4} textAnchor="middle" fontSize={11} fontWeight={600} fill={n.root || n.confirmed ? '#ffffff' : '#0f172a'}>{n.label}</text>
          </g>
        ))}
      </svg>
      <p className="text-xs text-slate-500">Centre: this application. Dots: identifiers it shares. Outer boxes: other applications{apps.some((a) => a.confirmed) ? '; red = confirmed fraud' : ''}.</p>
    </section>
  )
}
