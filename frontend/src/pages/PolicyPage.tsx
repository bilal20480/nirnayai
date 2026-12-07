import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Banner, Button, Card } from '../components/ui'
import { ApiError, rules, type Rule, type RuleSetSummary, type Simulation } from '../lib/api'
import { when } from '../lib/format'
import { getSession } from '../lib/session'

const STATUS: Record<string, string> = {
  ACTIVE: 'bg-emerald-50 text-emerald-800 border-emerald-200', DRAFT: 'bg-slate-50 text-slate-700 border-slate-200',
  PENDING_APPROVAL: 'bg-amber-50 text-amber-800 border-amber-200', RETIRED: 'bg-slate-50 text-slate-500 border-slate-200', REJECTED: 'bg-red-50 text-red-800 border-red-200',
}
const OUTCOME_STYLE: Record<string, string> = { KNOCKOUT: 'text-red-700', DEVIATION: 'text-sky-700', REFER: 'text-amber-700', CONDITION: 'text-slate-700' }

/** Credit policy administration: versions, rules, back-test, maker-checker approval (docs/09). */
export default function PolicyPage() {
  const admin = getSession()?.role === 'admin'
  const [sets, setSets] = useState<RuleSetSummary[] | null>(null)
  const [open, setOpen] = useState<RuleSetSummary | null>(null)
  const [sim, setSim] = useState<Simulation | null>(null)
  const [draft, setDraft] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [msg, setMsg] = useState<{ kind: 'error' | 'success'; text: string } | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => rules.sets().then(setSets).catch(() => setSets([])), [])
  useEffect(() => { load() }, [load])
  const view = async (v: string, keepSim = false) => { if (!keepSim) setSim(null); setOpen(await rules.set(v)) }

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true)
    setMsg(null)
    try {
      const next = await fn()  // a version string opens that version (e.g. a new draft)
      setMsg({ kind: 'success', text: ok })
      await load()
      if (typeof next === 'string') await view(next)
      else if (open) await view(open.version, true)
    } catch (e) {
      const err = e instanceof ApiError ? (e.errors.length ? e.errors.map((x) => `${x.field ?? ''}: ${x.message}`).join('; ') : e.message) : 'Request failed.'
      setMsg({ kind: 'error', text: err })
    } finally {
      setBusy(false)
    }
  }

  const saveDraft = () => act(async () => {
    let parsed: Rule[]
    try { parsed = JSON.parse(draft ?? '[]') } catch { throw new ApiError(422, { detail: 'The rules are not valid JSON.' }) }
    const check = await rules.validate(parsed)
    if (!check.valid) throw new ApiError(422, { detail: 'Fix the errors first.', errors: check.errors.map((e) => ({ field: `${e.code}.${e.field}`, message: e.message })) })
    const created = await rules.create(parsed, note, open?.version ?? null)
    setDraft(null)
    setNote('')
    return created.version
  }, 'Draft saved. Back-test it, then submit it for approval.')

  if (!sets) return <p className="text-slate-500">Loading…</p>
  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-brand-900">Credit policy rules</h1>
          <p className="text-slate-600">Versioned rule sets. A change is saved as a draft, back-tested on live applications, and activated by a second administrator.</p>
        </div>
        <Link to="/queue" className="text-sm font-semibold text-brand-700">← Queue</Link>
      </div>
      {msg && <Banner kind={msg.kind}>{msg.text}</Banner>}

      <Card title="Versions">
        <ul className="divide-y divide-slate-100 text-sm">
          {sets.map((s) => (
            <li key={s.version} className="flex flex-wrap items-center gap-3 py-2">
              <button className="font-mono font-semibold text-brand-700" onClick={() => view(s.version)}>{s.version}</button>
              <span className={`rounded-full border px-2 py-0.5 text-xs font-semibold ${STATUS[s.status]}`}>{s.status.replace('_', ' ').toLowerCase()}</span>
              <span className="text-slate-600">{s.rules_count} rules · by {s.created_by}{s.approved_by ? ` · approved by ${s.approved_by} ${when(s.approved_at)}` : ''}</span>
              {s.note && <span className="text-slate-500">“{s.note}”</span>}
            </li>
          ))}
        </ul>
      </Card>

      {open && (
        <Card title={open.version} subtitle={`${open.status.replace('_', ' ').toLowerCase()} · digest ${open.digest}${open.based_on ? ` · based on ${open.based_on}` : ''}`}>
          <div className="space-y-4">
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" busy={busy} onClick={() => act(async () => setSim(await rules.simulate(open.version)), 'Back-test finished.')}>Back-test against the active set</Button>
              {admin && open.status === 'DRAFT' && <Button busy={busy} onClick={() => act(() => rules.submit(open.version), 'Submitted for approval.')}>Submit for approval</Button>}
              {admin && open.status === 'PENDING_APPROVAL' && (
                <>
                  <Button busy={busy} onClick={() => act(() => rules.approve(open.version, note), 'Activated. The previous version is retired.')}>Approve and activate</Button>
                  <Button variant="danger" busy={busy} onClick={() => act(() => rules.reject(open.version, note), 'Rejected.')}>Reject</Button>
                </>
              )}
              {admin && <Button variant="ghost" onClick={() => setDraft(JSON.stringify(open.rules, null, 2))}>New draft from this version</Button>}
            </div>
            {admin && (open.status === 'PENDING_APPROVAL' || draft !== null) && (
              <input className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)}
                placeholder={draft !== null ? 'What changes and why' : 'Review note (needed to reject)'} />
            )}

            {sim && (
              <section className="rounded-lg border border-slate-200 p-3 text-sm">
                <h3 className="font-semibold text-brand-900">Back-test on {sim.applications} applications</h3>
                <p className="text-slate-700">Active {sim.against}: {Object.entries(sim.before).map(([k, v]) => `${k.toLowerCase()} ${v}`).join(', ') || '—'}</p>
                <p className="text-slate-700">This version: {Object.entries(sim.after).map(([k, v]) => `${k.toLowerCase()} ${v}`).join(', ') || '—'}</p>
                <p className="mt-1 font-medium text-slate-900">{sim.changed_count} application(s) would change outcome</p>
                <ul className="text-slate-600">
                  {sim.changed.slice(0, 20).map((c) => <li key={c.application_id}><Link className="text-brand-700" to={`/applications/${c.application_id}`}>{c.case_no}</Link>: {c.from.toLowerCase()} → {c.to.toLowerCase()}{c.newly_fired.length ? ` (${c.newly_fired.join(', ')})` : ''}</li>)}
                </ul>
              </section>
            )}

            {draft !== null ? (
              <section className="space-y-2">
                <h3 className="font-semibold text-brand-900">Edit rules (JSON)</h3>
                <p className="text-xs text-slate-500">Each rule: code, title, category, outcome (KNOCKOUT, DEVIATION, REFER, CONDITION), authority for deviations, optional when, fires_if, message with {'{fact}'} placeholders, basis. Expressions are checked before saving.</p>
                <textarea className="h-96 w-full rounded-lg border border-slate-300 p-2 font-mono text-xs" value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck={false} />
                <div className="flex gap-2"><Button busy={busy} onClick={saveDraft}>Check and save draft</Button><Button variant="ghost" onClick={() => setDraft(null)}>Cancel</Button></div>
              </section>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="text-slate-500"><tr><th className="py-1 pr-2 font-medium">Rule</th><th className="pr-2 font-medium">Outcome</th><th className="pr-2 font-medium">Applies when / fires if</th><th className="font-medium">Basis</th></tr></thead>
                  <tbody>
                    {(open.rules ?? []).map((r) => (
                      <tr key={r.code} className="border-t border-slate-100 align-top">
                        <td className="py-1 pr-2"><span className="font-mono text-[11px] text-slate-500">{r.code}</span><br />{r.title}</td>
                        <td className={`pr-2 font-semibold ${OUTCOME_STYLE[r.outcome]}`}>{r.outcome.toLowerCase()}{r.authority ? ` · ${r.authority.replace('_', ' ').toLowerCase()}` : ''}</td>
                        <td className="pr-2 font-mono text-[11px] text-slate-700">{r.when ? <><span className="text-slate-400">when</span> {r.when}<br /></> : null}{r.fires_if}</td>
                        <td className="text-slate-500">{r.basis}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </Card>
      )}
    </div>
  )
}
