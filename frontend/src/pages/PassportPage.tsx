import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Banner, Button, Card, Spinner } from '../components/ui'
import { ApiError, passport, type Passport, type PassportSection, type PassportVerification } from '../lib/api'
import { inrPaise, when } from '../lib/format'
import { getSession, isStaff } from '../lib/session'

const TITLE: Record<string, string> = {
  'public.application': 'Application', 'public.decision': 'Decision', 'public.basis': 'What was checked',
  'staff.kyc': 'KYC', 'staff.documents': 'Documents', 'staff.eligibility': 'Income and eligibility', 'staff.property': 'Property and collateral',
  'staff.bureau': 'Credit bureau', 'staff.risk': 'Credit risk', 'staff.fraud': 'Fraud checks', 'staff.rules': 'Credit policy rules',
  'staff.decision': 'Decision record (internal)', 'staff.timeline': 'Timeline',
}
const MONEY = /(amount|emi|value|income|obligations|eligible|offer|requested|realisable|distress|ead|el$|claim|recovery_pv)/i
const REPLAY: Record<string, string> = { MATCH: 'text-emerald-700', MISMATCH: 'text-red-700', ENGINE_CHANGED: 'text-amber-700', NOT_AVAILABLE: 'text-slate-500' }

function show(k: string, v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'number' && MONEY.test(k) && Number.isInteger(v) && v > 1000) return inrPaise(v)
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  if (typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(v)) return when(v)
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

function Value({ k, v }: { k: string; v: unknown }) {
  if (Array.isArray(v)) {
    if (v.length === 0) return <span className="text-slate-400">none</span>
    if (v.every((x) => typeof x !== 'object' || x === null)) return <span>{v.map((x) => show(k, x)).join(' · ')}</span>
    return (
      <ul className="space-y-1">
        {v.slice(0, 60).map((x, i) => (
          <li key={i} className="rounded bg-slate-50 px-2 py-1 text-xs">{Object.entries(x as Record<string, unknown>).map(([a, b]) => `${a.replace(/_/g, ' ')}: ${show(a, b)}`).join(' · ')}</li>
        ))}
        {v.length > 60 && <li className="text-xs text-slate-500">… {v.length - 60} more</li>}
      </ul>
    )
  }
  if (v && typeof v === 'object') {
    return <span className="text-xs">{Object.entries(v as Record<string, unknown>).map(([a, b]) => `${a.replace(/_/g, ' ')}: ${show(a, b)}`).join(' · ')}</span>
  }
  return <span>{show(k, v)}</span>
}

function Section({ s, open }: { s: PassportSection; open: boolean }) {
  const [o, setO] = useState(open)
  return (
    <section className="break-inside-avoid rounded-lg border border-slate-200 p-3">
      <button className="flex w-full items-center justify-between text-left" onClick={() => setO(!o)}>
        <span className="font-semibold text-brand-900">{TITLE[s.name] ?? s.name} <span className="ml-2 text-xs font-normal text-slate-500">{s.audience === 'PUBLIC' ? 'disclosed to the borrower' : 'internal'}</span></span>
        <span className="font-mono text-[10px] text-slate-400">leaf {s.index} · {s.leaf_hash.slice(0, 12)}…</span>
      </button>
      {o && (
        <dl className="mt-2 grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[12rem_minmax(0,1fr)]">
          {Object.entries(s.data).map(([k, v]) => (
            <div key={k} className="contents"><dt className="text-slate-500">{k.replace(/_/g, ' ')}</dt><dd className="min-w-0 text-slate-900 [overflow-wrap:anywhere]"><Value k={k} v={v} /></dd></div>
          ))}
        </dl>
      )}
    </section>
  )
}

/** Decision passport (docs/12): signed, hash-chained record; borrowers get the disclosed part with proofs. */
export default function PassportPage() {
  const { id } = useParams()
  const staff = isStaff(getSession())
  const [doc, setDoc] = useState<Passport | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [ver, setVer] = useState<PassportVerification | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    passport.get(id!).then(setDoc).catch((e) => setError(e instanceof ApiError ? e.message : 'The passport could not be loaded.'))
  }, [id])

  const verify = async () => {
    if (!doc) return
    setBusy(true)
    try { setVer(staff ? await passport.verifyStored(id!) : await passport.verifyDocument(doc)) } finally { setBusy(false) }
  }
  const download = () => {
    if (!doc) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `${doc.case_no}-decision-passport.json`
    a.click()
    URL.revokeObjectURL(url)
  }

  if (error) return <Banner>{error}</Banner>
  if (!doc) return <Spinner />
  const outcome = doc.sections.find((x) => x.name === 'public.decision')?.data.outcome as string | undefined
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3 print:hidden">
        <Link to={`/applications/${id}`} className="text-sm font-semibold text-brand-700">← Back to the application</Link>
        <div className="flex gap-2">
          <Button variant="secondary" onClick={verify} busy={busy}>{staff ? 'Verify and replay' : 'Verify this copy'}</Button>
          <Button variant="ghost" onClick={download}>Download JSON</Button>
          <Button variant="ghost" onClick={() => window.print()}>Print</Button>
        </div>
      </div>
      <Card title={`Decision passport · ${doc.case_no}`} subtitle={`${outcome?.toLowerCase() ?? ''} · issued ${when(doc.signed_at)} · ledger #${doc.seq} · ${doc.disclosed === 'ALL' ? 'full internal copy' : 'borrower copy'}`}>
        <div className="space-y-1 font-mono text-[11px] text-slate-600 [overflow-wrap:anywhere]">
          <p>Merkle root {doc.root} over {doc.leaf_count} sections</p>
          <p>Ed25519 signature by key {doc.key_id}: {doc.signature.slice(0, 44)}…</p>
          <p>Ledger: previous {doc.prev_chain_hash.slice(0, 16)}… → this {doc.chain_hash.slice(0, 16)}…</p>
        </div>
        {!staff && <p className="mt-2 text-sm text-slate-600">This copy contains the parts of the record that concern you. Each part carries a proof, so anyone can check it against the lender's signature without seeing the internal sections.</p>}
      </Card>

      {ver && (
        <Card title={ver.valid ? 'Verified' : 'Verification failed'} subtitle={ver.valid ? 'Nothing in this passport has been changed since it was signed.' : 'Some part of this passport does not match its signature.'}>
          <ul className="space-y-0.5 text-sm">
            {ver.checks.map((c, i) => <li key={i} className={c.ok ? 'text-emerald-800' : 'text-red-700'}>{c.ok ? '✓' : '✗'} {c.check}: {c.detail}</li>)}
          </ul>
          {ver.replay && (
            <div className="mt-3">
              <p className="font-medium text-slate-900">Replay: each engine re-run on the stored inputs</p>
              <ul className="text-sm">
                {ver.replay.map((r) => (
                  <li key={r.engine}><span className={`font-semibold ${REPLAY[r.status]}`}>{r.status.replace('_', ' ').toLowerCase()}</span> · {r.engine}
                    {r.compared.length > 0 && <span className="text-slate-500"> (compared {r.compared.join(', ')})</span>}
                    {Object.keys(r.differences).length > 0 && <span className="text-red-700 [overflow-wrap:anywhere]"> {JSON.stringify(r.differences)}</span>}</li>
                ))}
              </ul>
            </div>
          )}
        </Card>
      )}

      <div className="space-y-3">
        {doc.sections.map((s) => <Section key={s.index} s={s} open={s.audience === 'PUBLIC' || s.name === 'staff.decision'} />)}
      </div>
    </div>
  )
}
