import { useCallback, useEffect, useState } from 'react'
import { api, ApiError, data, type DataApplicant } from '../lib/api'
import { useConfig } from '../lib/config'
import { inr, when } from '../lib/format'
import type { Application } from '../lib/types'
import { Banner, Button, Card } from './ui'

const CONSENT_LABEL: Record<string, string> = { AA: 'Bank statements (Account Aggregator)', BUREAU: 'Credit report', GST: 'GST returns', ITR: 'Tax credit statement (AIS)' }

export function DataPanel({ app, canAct, staff }: { app: Application; canAct: boolean; staff: boolean }) {
  const [d, setD] = useState<DataApplicant[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(() => { data.overview(app.id).then((r) => setD(r.applicants)).catch((e) => setError(e.message)) }, [app.id])
  useEffect(load, [load])
  // the AA fetch runs in the background worker: refresh while a consent is approved but not yet fetched
  const pending = d?.some((a) => a.consents.some((c) => c.status === 'ACTIVE'))
  useEffect(() => {
    if (!pending) return
    const t = setInterval(load, 1500)
    return () => clearInterval(t)
  }, [pending, load])
  if (error) return <Banner>{error}</Banner>
  if (!d) return null
  return (
    <Card title="Financial data" subtitle={canAct ? 'Share data straight from the source with your consent — faster and more accurate than uploading statements.' : undefined}>
      <div className="space-y-5">{d.map((a) => <ApplicantData key={a.applicant_id} appId={app.id} a={a} canAct={canAct} staff={staff} onChange={load} />)}</div>
    </Card>
  )
}

function ApplicantData({ appId, a, canAct, staff, onChange }: { appId: string; a: DataApplicant; canAct: boolean; staff: boolean; onChange: () => void }) {
  const cfg = useConfig()
  const [msg, setMsg] = useState<{ kind: 'error' | 'success' | 'info'; text: string } | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [otp, setOtp] = useState<{ kind: 'gst' | 'tax'; code: string } | null>(null)

  const run = async (k: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(k)
    setMsg(null)
    try {
      await fn()
      if (ok) setMsg({ kind: 'success', text: ok })
      onChange()
    } catch (e) {
      const consent = e instanceof ApiError ? (e.body.consent as string | undefined) : undefined
      if (consent) {
        try {
          await api.consent(appId, { applicant_id: a.applicant_id, purpose: consent, granted: true, notice_version: cfg.consents.notice_version })
          await fn()
          onChange()
          if (ok) setMsg({ kind: 'success', text: ok })
          return
        } catch (e2) {
          setMsg({ kind: 'error', text: e2 instanceof ApiError ? e2.message : 'Failed.' })
        }
      } else setMsg({ kind: 'error', text: e instanceof ApiError ? e.message : 'Something went wrong.' })
    } finally {
      setBusy(null)
    }
  }
  const notice = (p: string) => cfg.consents.purposes.find((x) => x.value === p)?.notice
  const byMonth = new Map<string, { credits: number; debits: number; salary: number; emi: number; bounces: number }>()
  for (const m of a.monthly) {
    const x = byMonth.get(m.month) ?? { credits: 0, debits: 0, salary: 0, emi: 0, bounces: 0 }
    byMonth.set(m.month, { credits: x.credits + m.credits, debits: x.debits + m.debits, salary: x.salary + m.salary, emi: x.emi + m.emi, bounces: x.bounces + m.bounces })
  }

  return (
    <section className="rounded-xl border border-brand-100 p-4">
      <h3 className="mb-3 font-semibold text-brand-900">{a.name}</h3>
      {msg && <div className="mb-3"><Banner kind={msg.kind}>{msg.text}</Banner></div>}
      {canAct && (
        <div className="grid gap-3 md:grid-cols-3">
          <div className="rounded-lg border border-brand-100 p-3">
            <p className="text-sm font-semibold text-slate-900">Bank statements</p>
            <p className="mb-2 text-xs text-slate-600">{notice('ACCOUNT_AGGREGATOR')}</p>
            <Button variant="secondary" busy={busy === 'aa'} onClick={() => run('aa', async () => {
              const r = await data.aaConsent(a.applicant_id, 12)
              window.open(r.redirect_url, '_blank', 'noopener')
            }, 'Approve the request in the Account Aggregator window, then come back here.')}>Connect bank via AA</Button>
          </div>
          <div className="rounded-lg border border-brand-100 p-3">
            <p className="text-sm font-semibold text-slate-900">Tax credits (AIS / 26AS)</p>
            <p className="mb-2 text-xs text-slate-600">{notice('INCOME_TAX_RECORDS')}</p>
            <Button variant="secondary" busy={busy === 'tax'} onClick={() => run('tax', async () => { await data.otp(a.applicant_id, 'tax'); setOtp({ kind: 'tax', code: '' }) })}>Fetch tax records</Button>
          </div>
          <div className="rounded-lg border border-brand-100 p-3">
            <p className="text-sm font-semibold text-slate-900">GST returns (business)</p>
            <p className="mb-2 text-xs text-slate-600">{notice('GST_RETURNS')}</p>
            <Button variant="secondary" busy={busy === 'gst'} onClick={() => run('gst', async () => { await data.otp(a.applicant_id, 'gst'); setOtp({ kind: 'gst', code: '' }) })}>Fetch GST returns</Button>
          </div>
        </div>
      )}
      {otp && (
        <form className="mt-3 flex flex-wrap items-end gap-2 rounded-lg bg-brand-50 p-3" onSubmit={(e) => { e.preventDefault(); run('v', async () => { await data.verify(a.applicant_id, otp.kind, otp.code); setOtp(null) }, 'Records received.') }}>
          <label className="text-sm"><span className="mb-1 block font-medium">Code from the {otp.kind === 'gst' ? 'GST portal' : 'income tax portal'}</span>
            <input className="w-36 rounded-lg border border-slate-300 px-3 py-2 tracking-widest" inputMode="numeric" maxLength={6} value={otp.code}
              onChange={(e) => setOtp({ ...otp, code: e.target.value.replace(/\D/g, '') })} aria-label="One-time code" /></label>
          <Button type="submit" disabled={otp.code.length !== 6} busy={busy === 'v'}>Verify</Button>
          {import.meta.env.DEV && <button type="button" className="text-xs text-slate-500 underline" onClick={async () => setOtp({ ...otp, code: (await data.devCode(a.applicant_id, otp.kind)).code })}>Show test code (dev only)</button>}
        </form>
      )}

      {a.consents.length > 0 && (
        <ul className="mt-4 space-y-1 text-sm">
          {a.consents.map((c) => (
            <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 rounded bg-brand-50/60 px-3 py-1.5">
              <span>{CONSENT_LABEL[c.source] ?? c.source} · <b>{c.status.toLowerCase()}</b>{c.message ? ` — ${c.message}` : ''}</span>
              <span className="flex gap-2 text-xs">
                {c.redirect_url && <a className="font-semibold text-brand-700 underline" href={c.redirect_url} target="_blank" rel="noopener">Open AA</a>}
                {canAct && ['FETCHED', 'ACTIVE'].includes(c.status) && <button className="text-red-700 underline" onClick={() => run('r' + c.id, () => data.revoke(c.id), 'Consent withdrawn and the data deleted.')}>Withdraw</button>}
              </span>
            </li>
          ))}
        </ul>
      )}

      {staff && (
        <div className="mt-4 space-y-4 border-t border-brand-100 pt-3 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-semibold text-brand-700">Underwriter view</p>
            <Button variant="secondary" busy={busy === 'b'} onClick={() => run('b', async () => {
              const r = await data.bureau(a.applicant_id)
              setMsg({ kind: 'info', text: r.reused ? 'Showing the report pulled in the last 30 days (no new enquiry).' : `Credit report received. Score ${r.score ?? 'n/a'}.` })
            })}>Pull credit report</Button>
          </div>
          {a.accounts.length > 0 && (
            <div>
              <p className="mb-1 text-xs text-slate-600">{a.accounts.map((x) => `${x.bank ?? 'Bank'} ${x.masked} (${x.sources.join(' + ')})`).join(' · ')}</p>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-brand-50 text-left"><tr><th className="p-1.5">Month</th><th className="text-right">Credits</th><th className="text-right">Salary</th><th className="text-right">Debits</th><th className="text-right">EMIs</th><th className="p-1.5 text-right">Bounces</th></tr></thead>
                  <tbody>{[...byMonth.entries()].slice(-12).map(([m, x]) => (
                    <tr key={m} className="border-t border-brand-50"><td className="p-1.5">{m}</td><td className="text-right">{inr(x.credits / 100)}</td><td className="text-right">{inr(x.salary / 100)}</td>
                      <td className="text-right">{inr(x.debits / 100)}</td><td className="text-right">{inr(x.emi / 100)}</td><td className={`p-1.5 text-right ${x.bounces ? 'font-bold text-red-700' : ''}`}>{x.bounces}</td></tr>
                  ))}</tbody>
                </table>
              </div>
            </div>
          )}
          {a.bureau && (
            <div>
              <p className="font-medium">Credit score {a.bureau.score ?? '—'} <span className="text-xs font-normal text-slate-500">({a.bureau.bureau}, {when(a.bureau.pulled_at)})</span></p>
              <p className="text-xs text-slate-600">Max DPD 12m: {String(a.bureau.features.max_dpd_12m)} · 24m: {String(a.bureau.features.max_dpd_24m)} · Live loans: {String(a.bureau.features.live_accounts)} · EMIs {inr(Number(a.bureau.features.total_emi))} · Enquiries 6m: {String(a.bureau.features.enquiries_6m)} · Card use: {a.bureau.features.card_utilisation != null ? `${Math.round(Number(a.bureau.features.card_utilisation) * 100)}%` : '—'} · Written off: {String(a.bureau.features.written_off)}</p>
              <ul className="mt-1 text-xs">{a.bureau.tradelines?.map((t, i) => (
                <li key={i}>{t.lender} — {t.type.replace(/_/g, ' ').toLowerCase()} · {t.status.toLowerCase()} · outstanding {inr(t.outstanding)} · DPD (newest first) <span className="font-mono">{t.dpd.join(' ')}</span></li>
              ))}</ul>
            </div>
          )}
          {a.gst && (
            <p className="text-xs text-slate-700">GST {a.gst.gstin}: 12-month turnover {inr(a.gst.turnover_12m)}{a.gst.growth != null ? ` (${(a.gst.growth * 100).toFixed(1)}% vs previous year)` : ''} · late filings {a.gst.late_filings} (max {a.gst.max_delay_days} days) · GSTR-1 vs 3B gap up to {(a.gst.gstr1_vs_3b_max_gap * 100).toFixed(1)}%</p>
          )}
          {a.tax.length > 0 && (
            <p className="text-xs text-slate-700">Tax credits: {a.tax.map((t) => `AY ${t.ay}: ${t.deductor} paid ${inr(t.amount)}, TDS ${inr(t.tds)}`).join(' · ')}</p>
          )}
        </div>
      )}
    </section>
  )
}
