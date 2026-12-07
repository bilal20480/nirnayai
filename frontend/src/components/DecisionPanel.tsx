import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, decision, type DecisionRecord, type DecisionView } from '../lib/api'
import { inrPaise, months, when } from '../lib/format'
import { Banner, Button, Card, KeyValue } from './ui'

const REC: Record<string, [string, string]> = {
  APPROVE: ['Recommend approval', 'bg-emerald-50 text-emerald-800 border-emerald-200'],
  REFER: ['Referred: needs observations', 'bg-amber-50 text-amber-800 border-amber-200'],
  PENDING_DEVIATIONS: ['Approve the deviations first', 'bg-sky-50 text-sky-800 border-sky-200'],
  INCOMPLETE: ['Not ready: information missing', 'bg-slate-50 text-slate-700 border-slate-200'],
  DECLINE: ['Recommend decline', 'bg-red-50 text-red-800 border-red-200'],
}
const AUTH: Record<string, string> = {
  UNDERWRITER: 'underwriter', CREDIT_MANAGER: 'credit manager', CREDIT_HEAD: 'credit head', CREDIT_COMMITTEE: 'credit committee (two credit heads)',
}

/** Credit decision (docs/10). Staff: recommendation, authority, terms, approve / decline. Borrower: the outcome once decided. */
export function DecisionPanel({ appId, staff, onDecided }: { appId: string; staff: boolean; onDecided?: () => void }) {
  const [v, setV] = useState<DecisionView | null>(null)
  const [note, setNote] = useState('')
  const [refNotes, setRefNotes] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ kind: 'error' | 'success' | 'info'; text: string } | null>(null)

  const load = useCallback(() => decision.get(appId).then(setV).catch(() => setV(null)), [appId])
  useEffect(() => {
    load()
    const id = window.setInterval(load, 10000)
    return () => window.clearInterval(id)
  }, [load])

  const act = async (kind: 'approve' | 'decline') => {
    if (!v?.evaluation_id) return
    setBusy(true)
    setMsg(null)
    try {
      if (kind === 'approve') {
        const r = await decision.approve(appId, v.evaluation_id, note, refNotes)
        setMsg(r.awaiting ? { kind: 'info', text: 'First signature recorded. A second credit head must approve.' } : { kind: 'success', text: 'Application approved.' })
      } else {
        await decision.decline(appId, v.evaluation_id, note)
        setMsg({ kind: 'success', text: 'Application declined. The borrower will see the reasons.' })
      }
      setNote('')
      await load()
      onDecided?.()
    } catch (e) {
      const text = e instanceof ApiError ? (e.errors.length ? e.errors.map((x) => x.message).join(' ') : e.message) : 'The decision could not be saved.'
      setMsg({ kind: 'error', text })
      if (e instanceof ApiError && e.status === 409) await load()
    } finally {
      setBusy(false)
    }
  }

  if (!v) return null
  if (v.decision) return <Decided d={v.decision} staff={staff} appId={appId} />
  if (!staff) {
    if (!['SUBMITTED', 'IN_PROCESSING'].includes(v.status)) return null
    return <Card title="Credit decision"><p className="text-sm text-slate-700">Your application is under review. We will tell you the decision here.</p></Card>
  }
  if (!v.recommendation) return null
  const [label, style] = REC[v.recommendation]
  const t = v.terms!
  const notesMissing = (v.referrals ?? []).some((r) => r.overridable && (refNotes[r.code] ?? '').trim().length < 10)

  return (
    <Card title="Credit decision" subtitle={`${v.policy_version} · based on evaluation ${when(v.evaluated_at)}`}>
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <span className={`rounded-full border px-3 py-1 text-sm font-semibold ${style}`}>{label}</span>
          <span className="text-sm text-slate-700">{v.why}</span>
        </div>
        {v.required_authority && (
          <p className="text-sm text-slate-700">
            Sanctioning authority: <strong>{AUTH[v.required_authority]}</strong> (matrix level {v.levels?.matrix}, deviations {v.levels?.deviations || '—'}, referrals {v.levels?.referrals || '—'}).
            {' '}Your level: {v.your_level}.{v.stp_eligible ? ' Eligible for straight-through approval.' : ''}
          </p>
        )}

        <KeyValue items={[
          ['Amount', <>{inrPaise(t.amount)}{t.counter_offer ? <span className="text-amber-700"> (requested {inrPaise(t.requested)}: counter-offer)</span> : null}</>],
          ['Tenure', months(t.tenure_months)],
          ['Rate', `${t.rate_pa}% p.a. (${t.base_rate_pa}% + ${t.spread_pa}% risk spread)`],
          ['EMI', inrPaise(t.emi)],
        ]} />

        {(v.knockouts ?? []).length > 0 && (
          <section><h3 className="font-semibold text-red-800">Knock-outs</h3>
            <ul className="text-sm text-slate-700">{v.knockouts!.map((k) => <li key={k.code}>{k.title}: {k.message}</li>)}</ul></section>
        )}
        {(v.pending ?? []).length > 0 && (
          <section><h3 className="font-semibold text-slate-800">Missing before a decision</h3>
            <ul className="text-sm text-slate-600">{v.pending!.map((p) => <li key={p.code}>{p.title} · needs {p.missing.join(', ')}</li>)}</ul></section>
        )}
        {(v.referrals ?? []).length > 0 && (
          <section className="space-y-2">
            <h3 className="font-semibold text-amber-800">Referral observations</h3>
            {v.referrals!.map((r) => (
              <div key={r.code} className="text-sm">
                <p className="text-slate-800">{r.title}: {r.message}</p>
                {r.overridable ? (
                  <input className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5" maxLength={500} value={refNotes[r.code] ?? ''}
                    placeholder="What you checked (at least 10 characters)" onChange={(e) => setRefNotes({ ...refNotes, [r.code]: e.target.value })} />
                ) : <p className="text-xs text-red-700">Must be resolved in its own review (fraud control or compliance) before approval.</p>}
              </div>
            ))}
          </section>
        )}
        {(v.conditions ?? []).length > 0 && (
          <section><h3 className="font-semibold text-brand-900">Conditions carried into the sanction</h3>
            <ul className="list-disc pl-5 text-sm text-slate-700">{v.conditions!.map((c) => <li key={c.code}>{c.message ?? c.title}</li>)}</ul></section>
        )}
        {v.first_signature && <Banner kind="info">First signature: {v.first_signature.by} ({v.first_signature.role}), {when(v.first_signature.at)}: “{v.first_signature.note}”</Banner>}

        <section className="space-y-2 rounded-lg border border-slate-200 p-3">
          <textarea className="w-full rounded-lg border border-slate-300 p-2 text-sm" rows={2} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)}
            placeholder="Sanction or decline note (approve: 10+ characters, decline: 20+ characters)" />
          {msg && <Banner kind={msg.kind}>{msg.text}</Banner>}
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => act('approve')} busy={busy} disabled={!v.you_can_approve || note.trim().length < 10 || notesMissing}>
              {v.signatures_needed === 2 ? (v.first_signature ? 'Add second signature and approve' : 'Sign (1 of 2)') : 'Approve'}
            </Button>
            <Button variant="danger" onClick={() => act('decline')} busy={busy} disabled={!v.you_can_decline || note.trim().length < 20}>Decline</Button>
          </div>
          {!v.you_can_approve && v.can_approve && <p className="text-xs text-slate-500">Approval needs {AUTH[v.required_authority ?? '']} authority.</p>}
        </section>
      </div>
    </Card>
  )
}

function Decided({ d, staff, appId }: { d: DecisionRecord; staff: boolean; appId: string }) {
  const approved = d.outcome === 'APPROVED'
  return (
    <Card title={approved ? 'Loan approved' : 'Application declined'} subtitle={`Decided ${when(d.decided_at)}${staff && d.channel ? ` · ${d.channel === 'STP' ? 'straight-through' : 'manual'} · ${AUTH[d.authority ?? ''] ?? ''}` : ''}`}>
      <div className="space-y-3 text-sm">
        {approved ? (
          <>
            <KeyValue items={[
              ['Approved amount', <>{inrPaise(d.amount)}{d.counter_offer ? <span className="text-amber-700"> (you asked for {inrPaise(d.requested)})</span> : null}</>],
              ['Tenure', months(d.tenure_months)], ['Interest rate', `${d.rate_pa}% p.a.`], ['EMI', inrPaise(d.emi)],
            ]} />
            {(d.conditions ?? []).length > 0 && (
              <div><p className="font-medium text-slate-900">Before disbursal</p><ul className="list-disc pl-5 text-slate-700">{d.conditions!.map((c, i) => <li key={i}>{c}</li>)}</ul></div>
            )}
            {!staff && <p className="text-slate-600">The sanction letter with the full terms follows.</p>}
          </>
        ) : (
          <>
            <p className="text-slate-700">We are unable to offer this loan. The main reasons:</p>
            <ul className="list-disc pl-5 text-slate-800">{(d.reasons ?? []).map((r, i) => <li key={i}>{r}</li>)}</ul>
            {d.bureau_notice && <p className="text-slate-600">{d.bureau_notice.text}</p>}
          </>
        )}
        {staff && (
          <div className="border-t border-slate-100 pt-2 text-xs text-slate-600">
            {(d.decided_by ?? []).map((x, i) => <p key={i}>{x.by} ({x.role}), {when(x.at)}: “{x.note}”</p>)}
            {d.referral_notes && Object.entries(d.referral_notes).map(([k, n]) => <p key={k}>{k}: {n}</p>)}
            <p>System recommendation at the time: {d.recommendation?.toLowerCase()}.</p>
          </div>
        )}
        <Link className="inline-block font-semibold text-brand-700" to={`/applications/${appId}/passport`}>Decision passport: signed record of this decision →</Link>
      </div>
    </Card>
  )
}
