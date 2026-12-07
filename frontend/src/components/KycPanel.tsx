import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, kyc } from '../lib/api'
import { useConfig } from '../lib/config'
import type { Application, KycApplicant, KycOverview, StepState } from '../lib/types'
import { Banner, Button, Card } from './ui'

const STATUS: Record<string, [string, string]> = {
  NOT_STARTED: ['Not started', 'bg-slate-100 text-slate-700'], IN_PROGRESS: ['In progress', 'bg-brand-100 text-brand-700'],
  VERIFIED: ['Verified', 'bg-emerald-100 text-emerald-800'], NEEDS_REVIEW: ['Under review', 'bg-amber-100 text-amber-800'],
  FAILED: ['Could not verify', 'bg-red-100 text-red-800'], REJECTED: ['Rejected', 'bg-red-100 text-red-800'],
}
const POSE_TEXT: Record<string, string> = {
  CENTER: 'Look straight at the camera', LEFT: 'Turn your head slowly to your LEFT', RIGHT: 'Turn your head slowly to your RIGHT',
  UP: 'Tilt your head UP a little', DOWN: 'Tilt your head DOWN a little',
}

export function KycPanel({ app, canAct, staff }: { app: Application; canAct: boolean; staff: boolean }) {
  const [data, setData] = useState<KycOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(() => { kyc.overview(app.id).then(setData).catch((e) => setError(e.message)) }, [app.id])
  useEffect(load, [load])
  if (error) return <Banner>{error}</Banner>
  if (!data) return null
  return (
    <Card title="Verify identity" subtitle={canAct ? 'Each applicant confirms their mobile, PAN and identity, then takes a quick live selfie.' : undefined}
      actions={<span className="text-sm font-semibold text-brand-700">{data.verified} of {data.total} verified</span>}>
      <div className="space-y-4">
        {data.applicants.map((a) => <ApplicantKyc key={a.applicant_id} appId={app.id} a={a} canAct={canAct} staff={staff} onChange={load} />)}
      </div>
    </Card>
  )
}

function Step({ n, title, state, children }: { n: number; title: string; state: StepState; children?: React.ReactNode }) {
  const icon = state === 'DONE' ? '✓' : state === 'FAILED' ? '✕' : state === 'REVIEW' ? '!' : String(n)
  const color = state === 'DONE' ? 'bg-emerald-600 text-white' : state === 'FAILED' ? 'bg-red-600 text-white' : state === 'REVIEW' ? 'bg-amber-500 text-white' : 'bg-brand-100 text-brand-700'
  return (
    <li className="flex gap-3">
      <span className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-bold ${color}`} aria-hidden>{icon}</span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold text-slate-900">{title} <span className="sr-only">({state.toLowerCase()})</span></p>
        {children}
      </div>
    </li>
  )
}

function ApplicantKyc({ appId, a, canAct, staff, onChange }: { appId: string; a: KycApplicant; canAct: boolean; staff: boolean; onChange: () => void }) {
  const cfg = useConfig()
  const [busy, setBusy] = useState<string | null>(null)
  const [msg, setMsg] = useState<{ kind: 'error' | 'info' | 'success'; text: string } | null>(null)
  const [otpFor, setOtpFor] = useState<'mobile' | 'aadhaar' | 'ckyc' | null>(null)
  const [code, setCode] = useState('')
  const [aadhaar, setAadhaar] = useState('')
  const [camera, setCamera] = useState(false)
  const [note, setNote] = useState('')
  const [label, style] = STATUS[a.status] ?? [a.status, '']
  const act = canAct && a.status !== 'VERIFIED' && a.status !== 'REJECTED'

  const run = async (key: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(key)
    setMsg(null)
    try {
      await fn()
      if (ok) setMsg({ kind: 'success', text: ok })
      onChange()
    } catch (e) {
      setMsg({ kind: 'error', text: e instanceof ApiError ? e.message : 'Something went wrong. Please try again.' })
    } finally {
      setBusy(null)
    }
  }
  const sendOtp = (purpose: 'mobile' | 'aadhaar' | 'ckyc') => run(purpose, async () => {
    const r = purpose === 'mobile' ? await kyc.call<{ sent_to: string }>(a.applicant_id, 'mobile/otp')
      : purpose === 'aadhaar' ? await kyc.call<{ sent_to: string }>(a.applicant_id, 'aadhaar/otp', aadhaar ? { aadhaar } : {})
        : await kyc.call<{ found: boolean; sent_to?: string; ckyc_masked?: string }>(a.applicant_id, 'ckyc/search')
    if ('found' in r && !r.found) throw new ApiError(404, { detail: 'No CKYC record was found for this PAN. Try Aadhaar or DigiLocker.' })
    setOtpFor(purpose)
    setCode('')
    setMsg({ kind: 'info', text: `We sent a 6-digit code to ${r.sent_to}.` })
  })
  const verifyOtp = () => otpFor && run('verify', async () => {
    await kyc.call(a.applicant_id, otpFor === 'mobile' ? 'mobile/verify' : otpFor === 'aadhaar' ? 'aadhaar/verify' : 'ckyc/verify', { code })
    setOtpFor(null)
  }, 'Verified.')
  const devCode = async () => otpFor && setCode((await kyc.devOtp(otpFor, a.applicant_id)).code)
  const giveDigilockerConsent = () => run('consent', () => api.consent(appId, {
    applicant_id: a.applicant_id, purpose: 'DIGILOCKER', granted: true, notice_version: cfg.consents.notice_version,
  }))

  return (
    <section className="rounded-xl border border-brand-100 p-4">
      <header className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-brand-900">{a.name ?? 'Applicant'} <span className="text-sm font-normal text-slate-500">({a.role === 'PRIMARY' ? 'primary' : 'co-applicant'})</span></h3>
        <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${style}`}>{label}</span>
      </header>
      {a.reasons.length > 0 && (
        <ul className="mb-3 space-y-1">{a.reasons.map((r, i) => <li key={i} className="text-sm text-amber-900">• {r.message}</li>)}</ul>
      )}
      {msg && <div className="mb-3"><Banner kind={msg.kind}>{msg.text}</Banner></div>}

      <ol className="space-y-4">
        <Step n={1} title={`Mobile number ${a.mobile_masked ?? ''}`} state={a.steps.mobile}>
          {act && a.steps.mobile !== 'DONE' && otpFor !== 'mobile' && <div className="mt-1"><Button variant="secondary" busy={busy === 'mobile'} onClick={() => sendOtp('mobile')}>Send code</Button></div>}
        </Step>
        <Step n={2} title="PAN check" state={a.steps.pan}>
          {act && a.steps.pan !== 'DONE' && <div className="mt-1"><Button variant="secondary" busy={busy === 'pan'} onClick={() => run('pan', () => kyc.call(a.applicant_id, 'pan'))}>Check PAN</Button></div>}
        </Step>
        <Step n={3} title={`Identity and address${a.method ? ` — via ${a.method.replace('_', ' ').toLowerCase()}` : ''}`} state={a.steps.identity}>
          {act && a.steps.identity !== 'DONE' && !otpFor && (
            <div className="mt-2 grid gap-2 sm:grid-cols-3">
              <div className="rounded-lg border border-brand-100 p-2">
                <p className="text-xs font-semibold text-slate-700">Aadhaar OTP</p>
                {!a.has_aadhaar && <input className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-sm" placeholder="Aadhaar number" inputMode="numeric"
                  value={aadhaar} onChange={(e) => setAadhaar(e.target.value)} aria-label="Aadhaar number" maxLength={14} />}
                <div className="mt-1"><Button variant="secondary" busy={busy === 'aadhaar'} onClick={() => sendOtp('aadhaar')}>Use Aadhaar</Button></div>
              </div>
              <div className="rounded-lg border border-brand-100 p-2">
                <p className="text-xs font-semibold text-slate-700">DigiLocker</p>
                {a.consents.DIGILOCKER
                  ? <div className="mt-1"><Button variant="secondary" busy={busy === 'dl'} onClick={() => run('dl', () => kyc.call(a.applicant_id, 'digilocker'))}>Fetch from DigiLocker</Button></div>
                  : <><p className="text-xs text-slate-600">Needs your consent to fetch issued PAN and Aadhaar.</p><div className="mt-1"><Button variant="ghost" busy={busy === 'consent'} onClick={giveDigilockerConsent}>I agree, continue</Button></div></>}
              </div>
              <div className="rounded-lg border border-brand-100 p-2">
                <p className="text-xs font-semibold text-slate-700">Central KYC (CKYC)</p>
                <p className="text-xs text-slate-600">Uses your existing KYC record.</p>
                <div className="mt-1"><Button variant="secondary" busy={busy === 'ckyc'} onClick={() => sendOtp('ckyc')}>Use CKYC</Button></div>
              </div>
            </div>
          )}
        </Step>
        <Step n={4} title="Live selfie" state={a.steps.liveness}>
          {act && a.steps.liveness !== 'DONE' && !camera && <div className="mt-1"><Button variant="secondary" onClick={() => setCamera(true)}>Start selfie check</Button></div>}
          {camera && <SelfieCheck aid={a.applicant_id} onDone={(text, ok) => { setCamera(false); setMsg({ kind: ok ? 'success' : 'error', text }); onChange() }} />}
        </Step>
        <Step n={5} title="Watchlist screening" state={a.steps.screening} />
      </ol>

      {otpFor && (
        <form className="mt-4 flex flex-wrap items-end gap-2 rounded-lg bg-brand-50 p-3" onSubmit={(e) => { e.preventDefault(); verifyOtp() }}>
          <label className="text-sm">
            <span className="mb-1 block font-medium text-slate-800">Enter the 6-digit code</span>
            <input className="w-36 rounded-lg border border-slate-300 px-3 py-2 tracking-widest" inputMode="numeric" autoComplete="one-time-code"
              maxLength={6} value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} aria-label="One-time code" />
          </label>
          <Button type="submit" disabled={code.length !== 6} busy={busy === 'verify'}>Verify</Button>
          <Button variant="ghost" onClick={() => setOtpFor(null)}>Cancel</Button>
          {import.meta.env.DEV && <button type="button" className="text-xs text-slate-500 underline" onClick={devCode}>Show test code (dev only)</button>}
        </form>
      )}

      {staff && <StaffKyc a={a} note={note} setNote={setNote} run={run} busy={busy} />}
    </section>
  )
}

function StaffKyc({ a, note, setNote, run, busy }: { a: KycApplicant; note: string; setNote: (v: string) => void; run: (k: string, fn: () => Promise<unknown>, ok?: string) => void; busy: string | null }) {
  const rows = Object.entries(a.sources).filter(([k]) => !['SELFIE', 'SCREEN_CLEARED_REFS'].includes(k))
  return (
    <div className="mt-4 space-y-3 border-t border-brand-100 pt-3 text-sm">
      <p className="font-semibold text-brand-700">Underwriter view</p>
      <p className="text-slate-700">Face match: {a.face_score ?? '—'} ({a.face_verdict ?? 'not done'}) · Identity confidence: {a.identity_confidence ?? '—'} · Risk: {a.risk_category ?? '—'}{a.rekyc_due_on ? ` · Re-KYC due ${a.rekyc_due_on}` : ''}</p>
      {rows.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-brand-50 text-left"><tr><th className="p-1.5">Source</th><th>Name</th><th>DOB</th><th>Gender</th><th>PIN</th><th>Other</th></tr></thead>
            <tbody>
              {rows.map(([k, v]) => (
                <tr key={k} className="border-t border-brand-50">
                  <td className="p-1.5 font-medium">{k.replace(/_/g, ' ')}</td><td>{String(v.name ?? '—')}</td><td>{String(v.dob ?? '—')}</td>
                  <td>{String(v.gender ?? '—')}</td><td>{String(v.pincode ?? '—')}</td>
                  <td>{k === 'PAN' ? `status ${v.status}, name ${v.name_match ? '✓' : '✕'}, DOB ${v.dob_match ? '✓' : '✕'}, Aadhaar link ${v.aadhaar_link}` : v.last4 ? `Aadhaar …${v.last4}` : v.ckyc_masked ? `CKYC ${v.ckyc_masked}` : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {a.screening && a.screening.candidates.length > 0 && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-2">
          <p className="font-semibold text-amber-900">Screening: {a.screening.decision.replace('_', ' ').toLowerCase()} (list {a.screening.list_version})</p>
          <ul className="text-xs">{a.screening.candidates.map((c) => <li key={c.ref}>{c.list} {c.ref}: {c.name} — score {c.score}, DOB {c.dob.toLowerCase()}{c.nationality ? `, ${c.nationality}` : ''}</li>)}</ul>
        </div>
      )}
      {(a.status === 'NEEDS_REVIEW' || a.screening?.decision === 'POTENTIAL') && (
        <div className="space-y-2">
          <textarea className="w-full rounded border border-slate-300 p-2" rows={2} placeholder="Reason for your decision (required)" value={note} onChange={(e) => setNote(e.target.value)} aria-label="Review note" />
          <div className="flex flex-wrap gap-2">
            {a.screening?.decision === 'POTENTIAL' ? (
              <>
                <Button variant="secondary" disabled={note.length < 10} busy={busy === 'fp'} onClick={() => run('fp', () => kyc.call(a.applicant_id, 'screening-decision', { decision: 'FALSE_POSITIVE', note }), 'Marked as a false positive.')}>Not the same person</Button>
                <Button variant="danger" disabled={note.length < 10} busy={busy === 'cm'} onClick={() => run('cm', () => kyc.call(a.applicant_id, 'screening-decision', { decision: 'CONFIRMED', note }), 'Confirmed. The case is on compliance hold.')}>Confirm match (freeze)</Button>
              </>
            ) : (
              <>
                <Button disabled={note.length < 5} busy={busy === 'ap'} onClick={() => run('ap', () => kyc.call(a.applicant_id, 'review', { decision: 'APPROVE', note }), 'KYC approved.')}>Approve KYC</Button>
                <Button variant="danger" disabled={note.length < 5} busy={busy === 'rj'} onClick={() => run('rj', () => kyc.call(a.applicant_id, 'review', { decision: 'REJECT', note }), 'KYC rejected.')}>Reject</Button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

/** Camera capture following the server's random pose sequence; photo upload is the assisted fallback. */
function SelfieCheck({ aid, onDone }: { aid: string; onDone: (text: string, ok: boolean) => void }) {
  const video = useRef<HTMLVideoElement>(null)
  const [challenge, setChallenge] = useState<{ nonce: string; sequence: string[] } | null>(null)
  const [frames, setFrames] = useState<Blob[]>([])
  const [noCamera, setNoCamera] = useState(false)
  const [busy, setBusy] = useState(false)
  const stream = useRef<MediaStream | null>(null)

  useEffect(() => {
    kyc.call<{ nonce: string; sequence: string[] }>(aid, 'liveness/start').then(setChallenge).catch((e) => onDone(e.message, false))
    navigator.mediaDevices?.getUserMedia({ video: { facingMode: 'user', width: 640 } })
      .then((s) => { stream.current = s; if (video.current) video.current.srcObject = s })
      .catch(() => setNoCamera(true))
    return () => stream.current?.getTracks().forEach((t) => t.stop())
  }, [aid, onDone])

  const submit = async (all: Blob[]) => {
    if (!challenge) return
    setBusy(true)
    try {
      const r = await kyc.liveness(aid, challenge.nonce, all)
      const live = r.liveness
      onDone(live?.passed ? 'Live selfie check complete.' : `We could not complete the live check: ${live?.reasons.join(' ')} An officer will review it.`, !!live?.passed)
    } catch (e) {
      onDone(e instanceof ApiError ? e.message : 'Upload failed.', false)
    } finally {
      setBusy(false)
    }
  }
  const capture = () => {
    const v = video.current
    if (!v || !challenge) return
    const c = document.createElement('canvas')
    c.width = v.videoWidth
    c.height = v.videoHeight
    c.getContext('2d')!.drawImage(v, 0, 0)
    c.toBlob((b) => {
      if (!b) return
      const next = [...frames, b]
      setFrames(next)
      if (next.length === challenge.sequence.length) submit(next)
    }, 'image/jpeg', 0.9)
  }
  if (!challenge) return <p className="text-sm text-slate-600">Preparing…</p>
  const step = challenge.sequence[frames.length]
  return (
    <div className="mt-2 rounded-lg bg-brand-50 p-3">
      {!noCamera ? (
        <>
          <video ref={video} autoPlay playsInline muted className="w-full max-w-sm rounded-lg bg-black" aria-label="Camera preview" />
          {step && <p className="mt-2 text-sm font-semibold text-brand-900" aria-live="assertive">Step {frames.length + 1} of {challenge.sequence.length}: {POSE_TEXT[step]}</p>}
          <div className="mt-2 flex gap-2"><Button onClick={capture} busy={busy} disabled={!step}>Capture</Button></div>
        </>
      ) : (
        <div className="space-y-2 text-sm">
          <p>No camera available. Upload {challenge.sequence.length} photos in this order: {challenge.sequence.map((s) => POSE_TEXT[s].toLowerCase()).join('; ')}. An officer may review them.</p>
          <input type="file" accept="image/*" multiple aria-label="Selfie photos" onChange={(e) => {
            const fs = Array.from(e.target.files ?? [])
            if (fs.length === challenge.sequence.length) submit(fs)
          }} />
        </div>
      )}
    </div>
  )
}
