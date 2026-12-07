import { useCallback, useEffect, useState } from 'react'
import { ApiError, sanction, type SanctionView } from '../lib/api'
import { inrPaise, months, when } from '../lib/format'
import { Banner, Button, Card, Checkbox, KeyValue } from './ui'

async function openPdf(appId: string) {
  const b = await sanction.pdf(appId)
  const url = URL.createObjectURL(b)
  window.open(url, '_blank', 'noopener')
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

/** Sanction letter + Key Facts Statement (docs/14): read, sign with a one-time code, exit during cooling-off. */
export function SanctionPanel({ appId, staff, onChange }: { appId: string; staff: boolean; onChange?: () => void }) {
  const [v, setV] = useState<SanctionView | null>(null)
  const [missing, setMissing] = useState(false)
  const [consent, setConsent] = useState(false)
  const [code, setCode] = useState('')
  const [sent, setSent] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ kind: 'error' | 'success' | 'info'; text: string } | null>(null)
  const [schedule, setSchedule] = useState(false)

  const load = useCallback(() => sanction.get(appId).then((x) => { setV(x); setMissing(false) }).catch(() => setMissing(true)), [appId])
  useEffect(() => { load() }, [load])
  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    setBusy(true)
    setMsg(null)
    try { await fn(); if (ok) setMsg({ kind: 'success', text: ok }); await load(); onChange?.() } catch (e) {
      setMsg({ kind: 'error', text: e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'That did not work.' })
    } finally { setBusy(false) }
  }
  if (missing || !v) return null
  const { kfs, letter } = v.document
  const a = kfs.part_a
  return (
    <Card title="Sanction letter and Key Facts Statement" subtitle={`Issued ${when(v.issued_at)} · valid until ${when(v.valid_until)} · ${v.status.toLowerCase()}`}
      actions={<Button variant="ghost" onClick={() => openPdf(appId)}>Open PDF</Button>}>
      <div className="space-y-4 text-sm">
        <section>
          <h3 className="font-semibold text-brand-900">Key Facts Statement</h3>
          <KeyValue items={[
            ['Loan amount', inrPaise(a.loan_amount)], ['Tenure', `${months(a.tenure_months)} · ${a.instalments} EMIs from ${a.first_due_date}`],
            ['EMI', inrPaise(a.emi)], ['Interest', `${a.interest.type}: ${a.interest.benchmark} ${a.interest.benchmark_rate}% ${Number(a.interest.spread) >= 0 ? '+' : '−'} ${Math.abs(Number(a.interest.spread))}% = ${a.interest.effective_rate}% p.a.`],
            ['Fees to the lender', a.fees_to_lender.map((f) => `${f.item} ${inrPaise(f.amount)}`).join('; ')],
            ['Third-party charges', a.third_party_charges.map((f) => `${f.item}: ${f.amount == null ? 'at actuals' : inrPaise(f.amount)}`).join('; ')],
            ['Net disbursed', inrPaise(a.net_disbursed)], ['Total interest', inrPaise(a.total_interest)], ['Total payable', inrPaise(a.total_payable)],
            ['APR', <strong key="apr">{a.apr}%</strong>],
          ]} />
          <ul className="mt-2 text-xs text-slate-600">{a.contingent_charges.map((c) => <li key={c.item}>{c.item}: {inrPaise(c.amount)} — {c.note}</li>)}</ul>
        </section>
        <section>
          <h3 className="font-semibold text-brand-900">Disbursal plan</h3>
          <ul className="text-slate-700">{a.disbursal.map((t) => <li key={t.no}>Tranche {t.no} · up to {t.stage_pct}% built · {inrPaise(t.amount)} · {t.condition}</li>)}</ul>
        </section>
        <section>
          <h3 className="font-semibold text-brand-900">Sanction letter</h3>
          <p className="text-slate-800">A home loan of {inrPaise(letter.amount)} for {months(letter.tenure_months)} at {letter.rate_pa}% p.a. (floating) against {letter.property}. Security: {letter.security}.</p>
          {letter.conditions_precedent.length > 0 && <><p className="mt-1 font-medium">Conditions before disbursal</p><ul className="list-disc pl-5">{letter.conditions_precedent.map((c, i) => <li key={i}>{c}</li>)}</ul></>}
          <p className="mt-1 font-medium">Most important terms and conditions</p>
          <ol className="list-decimal pl-5 text-slate-700">{letter.mitc.map((m, i) => <li key={i}>{m}</li>)}</ol>
          <p className="mt-1 text-xs text-slate-500">{kfs.part_b.cooling_off} Grievances: {kfs.part_b.grievance}.</p>
        </section>
        <Button variant="ghost" onClick={() => setSchedule(!schedule)}>{schedule ? 'Hide' : 'Show'} repayment schedule ({kfs.annex_c_schedule.length} instalments)</Button>
        {schedule && (
          <div className="max-h-72 overflow-auto">
            <table className="w-full text-right text-xs tabular-nums">
              <thead className="sticky top-0 bg-white text-slate-500"><tr><th className="text-left">No</th><th className="text-left">Due</th><th>Opening</th><th>EMI</th><th>Interest</th><th>Principal</th><th>Closing</th></tr></thead>
              <tbody>{kfs.annex_c_schedule.map((r) => (
                <tr key={r.no} className="border-t border-slate-100"><td className="text-left">{r.no}</td><td className="text-left">{r.due}</td><td>{inrPaise(r.opening)}</td><td>{inrPaise(r.emi)}</td>
                  <td>{inrPaise(r.interest)}</td><td>{inrPaise(r.principal)}</td><td>{inrPaise(r.closing)}</td></tr>))}</tbody>
            </table>
          </div>
        )}
        <p className="break-all font-mono text-[10px] text-slate-400">PDF SHA-256 {v.pdf_sha256}</p>

        {v.signature && (
          <Banner kind="success">Signed {when(v.signature.at)} by {v.signature.signer} with a code sent to {v.signature.mobile}. The signature covers PDF {v.signature.pdf_sha256.slice(0, 16)}….
            {v.cooling_off_until && v.status === 'SIGNED' && <> You may exit without charges until {when(v.cooling_off_until)}.</>}</Banner>
        )}
        {v.status === 'EXITED' && <Banner kind="info">You exited the loan in the cooling-off period. No charges apply.</Banner>}

        {!staff && v.can_sign && (
          <section className="space-y-2 rounded-lg border border-slate-200 p-3">
            <Checkbox label="I have read the Key Facts Statement, the sanction letter and the repayment schedule, and I accept them." checked={consent} onChange={setConsent} />
            <div className="flex flex-wrap items-end gap-2">
              <Button variant="secondary" busy={busy} onClick={() => run(async () => { const r = await sanction.sendCode(appId); setSent(r.sent_to) })}>{sent ? 'Send a new code' : 'Send signing code'}</Button>
              {sent && (
                <>
                  <label className="text-sm"><span className="block font-medium text-slate-800">Code sent to {sent}</span>
                    <input className="mt-1 w-32 rounded-lg border border-slate-300 px-3 py-2 tracking-widest" inputMode="numeric" maxLength={6} value={code}
                      onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} /></label>
                  <Button busy={busy} disabled={!consent || code.length !== 6} onClick={() => run(() => sanction.sign(appId, code), 'Signed. Your loan is sanctioned.')}>Sign</Button>
                  <Button variant="ghost" onClick={() => sanction.devCode(appId).then((r) => setCode(r.code)).catch(() => undefined)}>Fill code (dev)</Button>
                </>
              )}
            </div>
          </section>
        )}
        {!staff && v.can_exit && (
          <Button variant="danger" busy={busy} onClick={() => run(() => sanction.exit(appId, ''), 'You have exited the loan.')}>Exit the loan (cooling-off)</Button>
        )}
        {msg && <Banner kind={msg.kind}>{msg.text}</Banner>}
      </div>
    </Card>
  )
}
