import { useCallback, useEffect, useState } from 'react'
import { ApiError, workbench, type CaseWorkbench, type TeamMember, type TimelineEntry, type WorkTask } from '../lib/api'
import { when } from '../lib/format'
import { getSession } from '../lib/session'
import { slaText, STAGE } from '../pages/WorkbenchPage'
import { Banner, Button, Card } from './ui'

/** Staff: who owns the case, SLA, readiness checklist and the next actions (docs/11 §6). */
export function WorkbenchBar({ appId }: { appId: string }) {
  const [w, setW] = useState<CaseWorkbench | null>(null)
  const [team, setTeam] = useState<TeamMember[]>([])
  const [err, setErr] = useState<string | null>(null)
  const me = getSession()?.userId
  const load = useCallback(() => workbench.case(appId).then(setW).catch(() => setW(null)), [appId])
  useEffect(() => {
    load()
    workbench.team().then(setTeam).catch(() => undefined)
    const id = window.setInterval(load, 10000)
    return () => window.clearInterval(id)
  }, [load])
  const assign = async (who: string | null) => {
    setErr(null)
    try { await workbench.assign(appId, who); await load() } catch (e) { setErr(e instanceof ApiError ? e.message : 'Could not change the owner.') }
  }
  if (!w) return null
  const i = w.item
  const [sla, cls] = i ? slaText(i) : ['—', '']
  return (
    <Card title="Workbench" subtitle={i ? `${STAGE[i.stage]} · needs authority level ${i.required_level}` : 'Not in the workbench (decided or not submitted)'}>
      <div className="space-y-3 text-sm">
        {i && (
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <span>Owner: <strong>{i.assignee ?? 'unassigned'}</strong></span>
            <span className={cls}>SLA: {sla} (due {when(i.sla_due_at)})</span>
            {i.boosts.length > 0 && <span className="text-xs text-slate-500">Priority: {i.boosts.map((b) => b.label).join(', ')}</span>}
            <span className="flex gap-2">
              {i.assignee !== me && <Button variant="secondary" onClick={() => assign(me ?? null)}>Claim</Button>}
              {i.assignee === me && <Button variant="ghost" onClick={() => assign(null)}>Release</Button>}
              {w.your_level >= 2 && (
                <select aria-label="Reassign" className="rounded-lg border border-slate-300 px-2 py-1" value="" onChange={(e) => e.target.value && assign(e.target.value)}>
                  <option value="">Reassign to…</option>
                  {team.filter((m) => m.active && m.level >= i.required_level && m.user_id !== i.assignee).map((m) => <option key={m.user_id} value={m.user_id}>{m.name} ({m.open}/{m.capacity})</option>)}
                </select>
              )}
            </span>
          </div>
        )}
        {err && <Banner>{err}</Banner>}
        <div>
          <p className="font-medium text-slate-900">Readiness {w.done}/{w.total}</p>
          <ul className="mt-1 flex flex-wrap gap-2">
            {w.checklist.map((c) => (
              <li key={c.label} className={`rounded-full border px-2 py-0.5 text-xs ${c.done ? 'border-emerald-200 bg-emerald-50 text-emerald-800' : 'border-slate-200 bg-slate-50 text-slate-600'}`}>
                {c.done ? '✓' : '○'} {c.label}
              </li>
            ))}
          </ul>
        </div>
        {w.next_actions.length > 0 && (
          <div>
            <p className="font-medium text-slate-900">Next actions</p>
            <ol className="list-decimal pl-5 text-slate-700">{w.next_actions.map((a, k) => <li key={k}>{a}</li>)}</ol>
          </div>
        )}
      </div>
    </Card>
  )
}

/** Queries to the borrower and internal tasks. Borrowers see and answer their queries only. */
export function TasksPanel({ appId, staff, canRaise }: { appId: string; staff: boolean; canRaise: boolean }) {
  const [tasks, setTasks] = useState<WorkTask[] | null>(null)
  const [kind, setKind] = useState<'QUERY' | 'TASK'>('QUERY')
  const [title, setTitle] = useState('')
  const [detail, setDetail] = useState('')
  const [replies, setReplies] = useState<Record<string, string>>({})
  const [err, setErr] = useState<string | null>(null)
  const load = useCallback(() => workbench.tasks(appId).then(setTasks).catch(() => setTasks([])), [appId])
  useEffect(() => { load() }, [load])
  const run = async (fn: () => Promise<unknown>) => {
    setErr(null)
    try { await fn(); await load() } catch (e) { setErr(e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'That did not work.') }
  }
  if (!tasks) return null
  if (!staff && tasks.length === 0) return null
  const open = tasks.filter((t) => t.status === 'OPEN' || t.status === 'RESPONDED')
  return (
    <Card title={staff ? 'Queries and tasks' : 'Questions from our team'} subtitle={staff ? 'A query to the borrower pauses the SLA clock until they reply.' : 'Please reply so we can continue with your application.'}>
      <div className="space-y-3 text-sm">
        {tasks.length === 0 && <p className="text-slate-600">None yet.</p>}
        <ul className="divide-y divide-slate-100">
          {tasks.map((t) => (
            <li key={t.id} className="space-y-1 py-2">
              <p><span className="text-xs font-semibold uppercase text-slate-500">{t.kind === 'QUERY' ? 'query' : 'task'} · {t.status.toLowerCase()}</span> <span className="font-medium text-slate-900">{t.title}</span>
                {t.due_at && t.status === 'OPEN' && <span className="text-xs text-slate-500"> · reply by {when(t.due_at)}</span>}</p>
              {t.detail && <p className="text-slate-600">{t.detail}</p>}
              {t.response && <p className="rounded bg-slate-50 p-2 text-slate-800">Reply: {t.response} <span className="text-xs text-slate-500">({when(t.responded_at)})</span></p>}
              {!staff && t.status === 'OPEN' && (
                <div className="flex gap-2">
                  <input className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5" value={replies[t.id] ?? ''} maxLength={4000} placeholder="Your reply"
                    onChange={(e) => setReplies({ ...replies, [t.id]: e.target.value })} />
                  <Button onClick={() => run(() => workbench.respond(t.id, replies[t.id] ?? ''))} disabled={(replies[t.id] ?? '').trim().length < 2}>Send reply</Button>
                </div>
              )}
              {staff && (t.status === 'OPEN' || t.status === 'RESPONDED') && (
                <div className="flex gap-2">
                  <Button variant="ghost" onClick={() => run(() => workbench.close(t.id, 'Resolved'))}>Mark done</Button>
                  <Button variant="ghost" onClick={() => run(() => workbench.close(t.id, 'Cancelled', true))}>Cancel</Button>
                </div>
              )}
              {staff && t.close_note && <p className="text-xs text-slate-500">Closed by {t.closed_by}: {t.close_note}</p>}
            </li>
          ))}
        </ul>
        {staff && canRaise && (
          <div className="space-y-2 rounded-lg border border-slate-200 p-3">
            <div className="flex flex-wrap gap-2">
              <select aria-label="Kind" className="rounded-lg border border-slate-300 px-2 py-1.5" value={kind} onChange={(e) => setKind(e.target.value as 'QUERY' | 'TASK')}>
                <option value="QUERY">Query to the borrower</option><option value="TASK">Internal task</option>
              </select>
              <input className="min-w-64 flex-1 rounded-lg border border-slate-300 px-3 py-1.5" value={title} maxLength={200} placeholder="Title" onChange={(e) => setTitle(e.target.value)} />
            </div>
            <textarea className="w-full rounded-lg border border-slate-300 p-2" rows={2} value={detail} maxLength={4000} placeholder="Details (optional)" onChange={(e) => setDetail(e.target.value)} />
            <Button disabled={title.trim().length < 5} onClick={() => run(async () => { await workbench.createTask(appId, { kind, title, detail }); setTitle(''); setDetail('') })}>
              {kind === 'QUERY' ? 'Send query' : 'Add task'}
            </Button>
          </div>
        )}
        {err && <Banner>{err}</Banner>}
        {staff && <p className="text-xs text-slate-500">{open.length} open</p>}
      </div>
    </Card>
  )
}

/** Staff: internal notes and everything that happened on the case, in time order. */
export function TimelinePanel({ appId }: { appId: string }) {
  const [items, setItems] = useState<TimelineEntry[] | null>(null)
  const [note, setNote] = useState('')
  const [all, setAll] = useState(false)
  const load = useCallback(() => workbench.timeline(appId).then(setItems).catch(() => setItems([])), [appId])
  useEffect(() => { load() }, [load])
  if (!items) return null
  const shown = all ? items.slice().reverse() : items.slice(-12).reverse()
  return (
    <Card title="Notes and timeline" subtitle="Status changes, assignments, queries, reviews, approvals and notes, newest first.">
      <div className="space-y-3 text-sm">
        <div className="flex gap-2">
          <input className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5" value={note} maxLength={4000} placeholder="Add an internal note" onChange={(e) => setNote(e.target.value)} />
          <Button disabled={note.trim().length < 3} onClick={async () => { await workbench.addNote(appId, note); setNote(''); load() }}>Add note</Button>
        </div>
        <ul className="space-y-1">
          {shown.map((e, k) => (
            <li key={k} className="flex gap-3"><span className="w-36 shrink-0 text-xs text-slate-500">{when(e.at)}</span>
              <span className="w-24 shrink-0 text-xs font-semibold uppercase text-slate-500">{e.kind.replace('_', ' ').toLowerCase()}</span>
              <span className="text-slate-800">{e.text} <span className="text-xs text-slate-500">— {e.actor}</span></span></li>
          ))}
        </ul>
        {items.length > 12 && <Button variant="ghost" onClick={() => setAll(!all)}>{all ? 'Show recent' : `Show all ${items.length}`}</Button>}
      </div>
    </Card>
  )
}
