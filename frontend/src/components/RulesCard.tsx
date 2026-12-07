import { useCallback, useEffect, useState } from 'react'
import { ApiError, rules, type RuleItem, type RulesOutcome } from '../lib/api'
import { getSession } from '../lib/session'
import { when } from '../lib/format'
import { Banner, Button, Card } from './ui'

export const RESULT: Record<string, [string, string]> = {
  DECLINE: ['Policy decline', 'bg-red-50 text-red-800 border-red-200'],
  INCOMPLETE: ['Incomplete: data still needed', 'bg-slate-50 text-slate-700 border-slate-200'],
  REFER: ['Refer: needs a closer look', 'bg-amber-50 text-amber-800 border-amber-200'],
  APPROVE_WITH_DEVIATIONS: ['Within policy after deviation approval', 'bg-sky-50 text-sky-800 border-sky-200'],
  APPROVE: ['Within policy', 'bg-emerald-50 text-emerald-800 border-emerald-200'],
}
const AUTH: Record<string, string> = { UNDERWRITER: 'underwriter', CREDIT_MANAGER: 'credit manager', CREDIT_HEAD: 'credit head' }
const LEVEL: Record<string, number> = { UNDERWRITER: 1, CREDIT_MANAGER: 2, CREDIT_HEAD: 3 }
const ROLE_LEVEL: Record<string, number> = { underwriter: 1, credit_manager: 2, admin: 3 }
const STATUS_STYLE: Record<string, string> = {
  FIRED: 'text-red-700', PASSED: 'text-emerald-700', PENDING: 'text-slate-500', NOT_APPLICABLE: 'text-slate-400',
}

/** Staff only: outcome of the active credit policy with every rule's result and the deviations to approve (docs/09). */
export function RulesCard({ appId }: { appId: string }) {
  const [r, setR] = useState<RulesOutcome | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [trace, setTrace] = useState(false)

  const load = useCallback(() => rules.get(appId).then((x) => { setR(x); setError(null) }).catch(() => setError('Policy rules could not be evaluated.')), [appId])
  useEffect(() => {
    load()
    const id = window.setInterval(load, 10000)
    return () => window.clearInterval(id)
  }, [load])

  if (error) return <Card title="Credit policy"><Banner>{error}</Banner></Card>
  if (!r) return null
  const [label, style] = RESULT[r.result]

  return (
    <Card title="Credit policy" subtitle={`${r.rule_set} · ${r.counts.rules} rules · evaluated ${when(r.created_at)}`}>
      <div className="space-y-5">
        <div className="flex flex-wrap items-center gap-3">
          <span className={`rounded-full border px-3 py-1 text-sm font-semibold ${style}`}>{label}</span>
          {r.required_authority && <span className="text-sm text-slate-700">Needs {AUTH[r.required_authority]} approval</span>}
          <span className="ml-auto text-xs text-slate-500">{r.counts.fired} fired · {r.counts.passed} passed · {r.counts.pending} waiting for data · {r.counts.not_applicable} not applicable</span>
        </div>

        <Section title="Knock-outs" items={r.knockouts} tone="text-red-800" />
        <Section title="Referrals" items={r.refers} tone="text-amber-800" />
        {r.deviations.length > 0 && (
          <section>
            <h3 className="font-semibold text-brand-900">Deviations</h3>
            <ul className="mt-1 divide-y divide-slate-100">
              {r.deviations.map((d) => <Deviation key={d.code} appId={appId} d={d} onDone={setR} />)}
            </ul>
          </section>
        )}
        <Section title="Conditions before disbursal" items={r.conditions} tone="text-sky-800" />
        {r.pending.length > 0 && (
          <section>
            <h3 className="font-semibold text-brand-900">Waiting for data</h3>
            <ul className="mt-1 space-y-0.5 text-sm text-slate-600">
              {r.pending.map((p) => <li key={p.code}><span className="text-slate-900">{p.title}</span> · needs {(p.missing ?? []).join(', ')}</li>)}
            </ul>
          </section>
        )}

        <Button variant="ghost" onClick={() => setTrace(!trace)}>{trace ? 'Hide' : 'Show'} every rule</Button>
        {trace && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500"><tr><th className="py-1 pr-2 font-medium">Rule</th><th className="pr-2 font-medium">Outcome if fired</th><th className="pr-2 font-medium">Result</th><th className="pr-2 font-medium">Facts used</th><th className="font-medium">Basis</th></tr></thead>
              <tbody>
                {r.trace.map((t) => (
                  <tr key={t.code} className="border-t border-slate-100 align-top">
                    <td className="py-1 pr-2"><span className="font-mono text-[11px] text-slate-500">{t.code}</span><br />{t.title}</td>
                    <td className="pr-2">{t.outcome.toLowerCase()}{t.authority ? ` (${AUTH[t.authority]})` : ''}</td>
                    <td className={`pr-2 font-semibold ${STATUS_STYLE[t.status]}`}>{t.status.replace('_', ' ').toLowerCase()}</td>
                    <td className="pr-2 font-mono text-[11px] text-slate-600">{Object.entries(t.facts).map(([k, v]) => `${k}=${v === null ? '?' : String(v)}`).join(' ')}</td>
                    <td className="text-slate-500">{t.basis}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Card>
  )
}

function Section({ title, items, tone }: { title: string; items: RuleItem[]; tone: string }) {
  if (items.length === 0) return null
  return (
    <section>
      <h3 className="font-semibold text-brand-900">{title}</h3>
      <ul className="mt-1 space-y-1 text-sm">
        {items.map((x) => (
          <li key={x.code}><span className={`font-medium ${tone}`}>{x.title}</span> · <span className="text-slate-700">{x.message}</span> <span className="text-xs text-slate-400">{x.basis}</span></li>
        ))}
      </ul>
    </section>
  )
}

function Deviation({ appId, d, onDone }: { appId: string; d: RuleItem; onDone: (r: RulesOutcome) => void }) {
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const role = getSession()?.role ?? 'borrower'
  const canApprove = (ROLE_LEVEL[role] ?? 0) >= LEVEL[d.authority ?? 'CREDIT_HEAD']
  const approve = async () => {
    setBusy(true)
    setErr(null)
    try {
      onDone(await rules.approveDeviation(appId, d.code, note))
    } catch (e) {
      setErr(e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'Approval failed.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <li className="space-y-1 py-2 text-sm">
      <p><span className="font-medium text-sky-900">{d.title}</span> · {d.message} <span className="text-xs text-slate-500">needs {AUTH[d.authority ?? '']}</span></p>
      {d.approval ? (
        <p className="text-emerald-800">Approved by {d.approval.by} ({d.approval.role}), {when(d.approval.at)}: “{d.approval.note}”</p>
      ) : (
        <>
          {d.approval_lapsed && <p className="text-amber-800">An earlier approval by {d.approval_lapsed.by} lapsed: {d.approval_lapsed.reason}.</p>}
          {canApprove ? (
            <div className="flex flex-wrap items-start gap-2">
              <input className="min-w-64 flex-1 rounded-lg border border-slate-300 px-3 py-1.5" value={note} maxLength={1000}
                placeholder="Why this deviation is acceptable (at least 10 characters)" onChange={(e) => setNote(e.target.value)} />
              <Button variant="secondary" onClick={approve} busy={busy} disabled={note.trim().length < 10}>Approve deviation</Button>
            </div>
          ) : (
            <p className="text-xs text-slate-500">Your role cannot approve this deviation; refer it to the {AUTH[d.authority ?? '']}.</p>
          )}
          {err && <Banner>{err}</Banner>}
        </>
      )}
    </li>
  )
}
