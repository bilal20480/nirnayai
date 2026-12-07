import { useCallback, useEffect, useState } from 'react'
import { ApiError, offers, type OfferPath, type OfferView } from '../lib/api'
import { inrPaise, months, when } from '../lib/format'
import { Banner, Button, Card, Checkbox, MoneyInput } from './ui'

function pathText(p: OfferPath): string {
  if (p.code === 'LONGER_TENURE') return `${p.title}: EMI ${inrPaise(p.emi)}`
  if (p.code === 'ADD_CO_APPLICANT' || p.code === 'MORE_INCOME') return `${p.title}: about ${inrPaise(p.extra_monthly_income)} more a month`
  if (p.code === 'CLOSE_LOANS') return `${p.title}: EMIs of ${inrPaise(p.emi_to_free)} a month`
  if (p.code === 'OWN_CONTRIBUTION') return `${p.title}: ${inrPaise(p.extra_contribution)} more`
  return p.title
}

/** Offer options after approval (docs/13): EMI, total cost and APR for each choice; accept, decline, or ask to be reconsidered. */
export function OfferPanel({ appId, staff, onChange }: { appId: string; staff: boolean; onChange?: () => void }) {
  const [o, setO] = useState<OfferView | null>(null)
  const [pick, setPick] = useState<string | null>(null)
  const [agree, setAgree] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ kind: 'error' | 'success' | 'info'; text: string } | null>(null)
  const [cAmount, setCAmount] = useState<string | null>(null)
  const [cTenure, setCTenure] = useState('')
  const [declineOpen, setDeclineOpen] = useState(false)
  const [reason, setReason] = useState('')

  const load = useCallback(() => offers.get(appId).then((x) => { setO(x); setPick((p) => p ?? x.options[0]?.id ?? null) }).catch(() => setO(null)), [appId])
  useEffect(() => { load() }, [load])

  const run = async (fn: () => Promise<OfferView>, ok: string) => {
    setBusy(true)
    setMsg(null)
    try { setO(await fn()); setMsg({ kind: 'success', text: ok }); onChange?.() } catch (e) {
      setMsg({ kind: 'error', text: e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'That did not work.' })
    } finally { setBusy(false) }
  }

  if (!o) return null
  const chosen = o.options.find((x) => x.id === pick)
  const accepted = o.acceptance ? o.options.find((x) => x.id === o.acceptance!.option_id) : null
  return (
    <Card title={o.counter_offer ? 'Our offer to you' : 'Choose your loan terms'}
      subtitle={o.status === 'OPEN' ? `Valid until ${when(o.valid_until)} · all figures include the processing fee in the APR` : `Offer ${o.status.toLowerCase()}`}>
      <div className="space-y-4 text-sm">
        {o.counter_offer && (
          <Banner kind="info">
            We can lend <strong>{inrPaise(o.sanctioned)}</strong>; you asked for {inrPaise(o.requested)}. The amount is limited by {o.binding_reason ?? 'our assessment'}.
          </Banner>
        )}
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead className="text-xs text-slate-500">
              <tr><th className="py-1 pr-2" /><th className="pr-3 font-medium">Option</th><th className="pr-3 font-medium">Amount</th><th className="pr-3 font-medium">Tenure</th>
                <th className="pr-3 font-medium">EMI</th><th className="pr-3 font-medium">Total interest</th><th className="pr-3 font-medium">Fees</th><th className="pr-3 font-medium">APR</th><th className="font-medium">Total payable</th></tr>
            </thead>
            <tbody>
              {o.options.map((x) => (
                <tr key={x.id} className={`border-t border-slate-100 tabular-nums ${pick === x.id ? 'bg-brand-50/60' : ''} ${o.acceptance?.option_id === x.id ? 'bg-emerald-50' : ''}`}>
                  <td className="py-1.5 pr-2">{o.can_accept && <input type="radio" name="offer" aria-label={x.label} checked={pick === x.id} onChange={() => setPick(x.id)} />}</td>
                  <td className="pr-3"><span className="font-medium text-slate-900">{x.label}</span>{x.note && <span className="block text-xs text-slate-500">{x.note}</span>}</td>
                  <td className="pr-3">{inrPaise(x.amount)}</td><td className="pr-3">{months(x.tenure_months)}</td>
                  <td className="pr-3 font-semibold">{inrPaise(x.emi)}</td><td className="pr-3">{inrPaise(x.total_interest)}</td>
                  <td className="pr-3">{inrPaise(x.processing_fee + x.gst_on_fee)}</td><td className="pr-3">{x.apr}%<span className="block text-xs text-slate-500">rate {x.rate_pa}%</span></td>
                  <td>{inrPaise(x.total_payable)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {o.acceptance && accepted && (
          <Banner kind="success">Accepted {when(o.acceptance.accepted_at)}: {inrPaise(accepted.amount)} over {months(accepted.tenure_months)}, EMI {inrPaise(accepted.emi)}, APR {accepted.apr}%. The sanction letter and Key Facts Statement follow.</Banner>
        )}

        {o.can_accept && chosen && (
          <section className="space-y-2 rounded-lg border border-slate-200 p-3">
            <p className="text-slate-800">You get {inrPaise(chosen.net_disbursal)} after the processing fee of {inrPaise(chosen.processing_fee)} + GST {inrPaise(chosen.gst_on_fee)}.</p>
            <Checkbox label={o.declaration.text} checked={agree} onChange={setAgree} />
            <div className="flex flex-wrap gap-2">
              <Button busy={busy} disabled={!agree} onClick={() => run(() => offers.accept(appId, chosen.id), 'Offer accepted.')}>Accept {chosen.label.toLowerCase()}</Button>
              <Button variant="ghost" onClick={() => setDeclineOpen(!declineOpen)}>Decline the offer</Button>
            </div>
            {declineOpen && (
              <div className="flex flex-wrap gap-2">
                <input className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5" maxLength={200} value={reason} placeholder="Reason (optional)" onChange={(e) => setReason(e.target.value)} />
                <Button variant="danger" busy={busy} onClick={() => run(() => offers.decline(appId, reason), 'Offer declined. Your application is closed.')}>Confirm decline</Button>
              </div>
            )}
          </section>
        )}

        {o.paths && o.paths.paths.length > 0 && (
          <section>
            <h3 className="font-semibold text-brand-900">To get the full {inrPaise(o.paths.requested)}</h3>
            <ul className="mt-1 space-y-1">
              {o.paths.paths.map((p) => {
                const asked = o.review_requests.find((r) => r.path === p.code)
                return (
                  <li key={p.code} className="flex flex-wrap items-center gap-2">
                    <span className="text-slate-800">{pathText(p)}</span>
                    {asked ? <span className="text-xs text-emerald-700">asked {when(asked.at)}{asked.note ? ` · “${asked.note}”` : ''}</span>
                      : o.can_accept && <Button variant="ghost" onClick={() => run(() => offers.review(appId, p.code, ''), 'We will review this and contact you.')}>Ask us to reconsider</Button>}
                  </li>
                )
              })}
            </ul>
            <p className="mt-1 text-xs text-slate-500">These need a fresh credit review; your current offer stays open meanwhile.</p>
          </section>
        )}

        {staff && o.status === 'OPEN' && (
          <section className="flex flex-wrap items-end gap-2 rounded-lg border border-brand-100 bg-brand-50/40 p-3">
            <div className="w-48"><MoneyInput label="Custom amount" value={cAmount} onChange={setCAmount} hint={`up to ${inrPaise(o.sanctioned)}`} /></div>
            <label className="text-sm"><span className="block font-medium text-slate-800">Tenure (months)</span>
              <input className="mt-1 w-28 rounded-lg border border-slate-300 px-3 py-2" inputMode="numeric" value={cTenure} placeholder={`≤ ${o.max_tenure_months}`}
                onChange={(e) => setCTenure(e.target.value.replace(/\D/g, ''))} /></label>
            <Button variant="secondary" busy={busy} disabled={!cAmount || !cTenure} onClick={() => run(() => offers.addOption(appId, cAmount!, Number(cTenure)), 'Option added.')}>Add option</Button>
          </section>
        )}
        {msg && <Banner kind={msg.kind}>{msg.text}</Banner>}
      </div>
    </Card>
  )
}
