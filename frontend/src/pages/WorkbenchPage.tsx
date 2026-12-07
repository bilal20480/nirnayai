import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Banner, Button, Card, Spinner } from '../components/ui'
import { workbench, type TeamMember, type WorkbenchSummary, type WorkItemView } from '../lib/api'
import { inrPaise } from '../lib/format'
import { getSession } from '../lib/session'
import StaffQueue from './StaffQueue'

const VIEWS: [string, string][] = [['mine', 'My work'], ['ready', 'Ready to decide'], ['overdue', 'Overdue'], ['unassigned', 'Unassigned'], ['waiting', 'Waiting on borrower'], ['team', 'Whole team']]
export const STAGE: Record<string, string> = {
  NEW: 'New', WAITING_FOR_DATA: 'Waiting for data', DEVIATIONS: 'Deviations', REFERRED: 'Referred', READY_TO_DECIDE: 'Ready to decide',
  AWAITING_SIGNATURE: 'Second signature', ON_HOLD: 'On hold',
}
const STAGE_STYLE: Record<string, string> = {
  READY_TO_DECIDE: 'bg-emerald-100 text-emerald-800', AWAITING_SIGNATURE: 'bg-sky-100 text-sky-800', REFERRED: 'bg-amber-100 text-amber-800',
  DEVIATIONS: 'bg-sky-50 text-sky-800', WAITING_FOR_DATA: 'bg-slate-100 text-slate-700', NEW: 'bg-slate-100 text-slate-700', ON_HOLD: 'bg-red-100 text-red-800',
}

export function slaText(i: WorkItemView): [string, string] {
  if (i.sla_paused) return ['paused (borrower)', 'text-slate-500']
  if (i.overdue) return [`overdue ${Math.abs(i.hours_left).toFixed(0)} h`, 'text-red-700 font-semibold']
  if (i.hours_left < 24) return [`${i.hours_left.toFixed(0)} h left`, 'text-amber-700 font-semibold']
  return [`${(i.hours_left / 24).toFixed(1)} days left`, 'text-slate-700']
}

/** Underwriter workbench (docs/11): queues ordered by virtual deadline, team load, and the full application list. */
export default function WorkbenchPage() {
  const [view, setView] = useState('mine')
  const [items, setItems] = useState<WorkItemView[] | null>(null)
  const [cursor, setCursor] = useState<string | null>(null)
  const [summary, setSummary] = useState<WorkbenchSummary | null>(null)
  const [team, setTeam] = useState<TeamMember[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const admin = getSession()?.role === 'admin'

  const load = useCallback(async (v: string, from: string | null = null) => {
    setError(null)
    try {
      const page = await workbench.queue(v, from)
      setItems((prev) => (from ? [...(prev ?? []), ...page.items] : page.items))
      setCursor(page.next_cursor)
    } catch {
      setError('Could not load the work queue.')
      setItems([])
    }
  }, [])
  const refresh = useCallback(() => {
    workbench.summary().then(setSummary).catch(() => undefined)
    workbench.team().then(setTeam).catch(() => undefined)
  }, [])
  useEffect(() => { if (view !== 'all') { setItems(null); load(view) } refresh() }, [view, load, refresh])

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-brand-900">Workbench</h1>
          <p className="text-slate-600">Ordered by what needs doing first: SLA due date brought forward for ready, referred or high-fraud cases.</p>
        </div>
        {summary && <p className="text-sm text-slate-600">SLA met on {summary.sla_met} of {summary.closed} decided cases · {summary.counts.my_overdue} of mine overdue</p>}
      </div>

      <div className="flex flex-wrap gap-2" role="tablist" aria-label="Work views">
        {[...VIEWS, ['all', 'All applications'] as [string, string]].map(([k, label]) => (
          <button key={k} role="tab" aria-selected={view === k} onClick={() => setView(k)}
            className={`rounded-full px-3.5 py-1.5 text-sm font-medium ${view === k ? 'bg-brand-700 text-white' : 'border border-brand-200 bg-white text-brand-700'}`}>
            {label}{k !== 'all' && summary ? <span className="opacity-75"> ({summary.counts[k] ?? 0})</span> : null}
          </button>
        ))}
      </div>
      {error && <Banner>{error}</Banner>}

      {view === 'all' ? <StaffQueue embedded /> : (
        <Card>
          {!items ? <Spinner /> : items.length === 0 ? <p className="text-sm text-slate-600">Nothing here.</p> : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-brand-100 text-xs uppercase tracking-wide text-slate-500">
                  <tr><th className="py-2 pr-3">Case</th><th className="pr-3">Borrower</th><th className="pr-3">Amount</th><th className="pr-3">Stage</th>
                    <th className="pr-3">Risk / fraud</th><th className="pr-3">Owner</th><th className="pr-3">SLA</th><th>Why here</th></tr>
                </thead>
                <tbody className="divide-y divide-brand-50">
                  {items.map((i) => {
                    const [sla, cls] = slaText(i)
                    return (
                      <tr key={i.application_id} className="hover:bg-brand-50/60">
                        <td className="py-2.5 pr-3"><Link className="font-semibold text-brand-700" to={`/applications/${i.application_id}`}>{i.case_no}</Link></td>
                        <td className="pr-3">{i.borrower_name ?? '—'}</td>
                        <td className="pr-3 tabular-nums">{inrPaise(i.amount)}</td>
                        <td className="pr-3"><span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${STAGE_STYLE[i.stage]}`}>{STAGE[i.stage]}</span>
                          {i.waiting_on_borrower && <span className="ml-1 text-xs text-slate-500">· query open</span>}</td>
                        <td className="pr-3">{i.risk_grade ?? '—'} · {i.fraud_band ? i.fraud_band.toLowerCase() : '—'}</td>
                        <td className="pr-3">{i.assignee ?? <span className="text-slate-400">unassigned</span>}<span className="block text-xs text-slate-500">needs level {i.required_level}</span></td>
                        <td className={`pr-3 ${cls}`}>{sla}</td>
                        <td className="text-xs text-slate-600">{i.boosts.length ? i.boosts.map((b) => `${b.label} ${b.hours > 0 ? '+' : ''}${b.hours} h`).join(', ') : 'SLA date'}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              {cursor && <Button variant="ghost" onClick={() => load(view, cursor)}>Load more</Button>}
            </div>
          )}
        </Card>
      )}

      {team && (
        <Card title="Team" subtitle="Open cases per person. New work goes to the lowest competent authority with the most spare capacity.">
          <ul className="divide-y divide-slate-100 text-sm">
            {team.map((m) => (
              <li key={m.user_id} className="flex flex-wrap items-center gap-3 py-2">
                <span className="w-40 font-medium text-slate-900">{m.name}<span className="block text-xs font-normal text-slate-500">{m.user_id} · level {m.level}</span></span>
                <div className="h-2 w-48 rounded bg-slate-100"><div className="h-2 rounded bg-brand-500" style={{ width: `${m.capacity ? Math.min(100, (100 * m.open) / m.capacity) : 100}%` }} /></div>
                <span className="tabular-nums text-slate-700">{m.open} / {m.capacity}</span>
                {!m.active && <span className="text-xs text-red-700">inactive</span>}
                {admin && <Button variant="ghost" onClick={() => workbench.updateMember(m.user_id, { active: !m.active }).then(refresh)}>{m.active ? 'Mark away' : 'Mark back'}</Button>}
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  )
}
