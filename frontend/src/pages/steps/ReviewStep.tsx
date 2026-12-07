import { useEffect, useRef, useState } from 'react'
import { PrecheckCard } from '../../components/PrecheckCard'
import { Banner, Button, Card, Checkbox, KeyValue } from '../../components/ui'
import { api, ApiError } from '../../lib/api'
import { useConfig, useLabels } from '../../lib/config'
import { inr, months } from '../../lib/format'
import type { FieldError, Precheck } from '../../lib/types'
import { STEPS, stepForField, type StepProps } from '../Wizard'
import { applicantTitle } from './ApplicantsStep'

export default function ReviewStep({ app, onApp, goTo }: StepProps) {
  const cfg = useConfig()
  const L = useLabels()
  const [precheck, setPrecheck] = useState<Precheck | null>(null)
  const [declared, setDeclared] = useState(false)
  const [busy, setBusy] = useState(false)
  const [problems, setProblems] = useState<FieldError[]>([])
  const [error, setError] = useState<string | null>(null)
  const [consentBusy, setConsentBusy] = useState<string | null>(null)
  // One idempotency key per submit attempt; reused if the same attempt is retried after a network error.
  const attemptKey = useRef<string | null>(null)

  useEffect(() => {
    if (!app.loan.amount || !app.loan.tenure_months) return
    api.precheck(app.id).then(setPrecheck).catch(() => setPrecheck(null))
  }, [app.id, app.version, app.loan.amount, app.loan.tenure_months])

  const toggleConsent = async (applicantId: string, purpose: string, granted: boolean) => {
    setConsentBusy(`${applicantId}:${purpose}`)
    try {
      onApp(await api.consent(app.id, { applicant_id: applicantId, purpose, granted, notice_version: cfg.consents.notice_version }))
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not record consent.')
    } finally {
      setConsentBusy(null)
    }
  }

  const submit = async () => {
    setBusy(true)
    setError(null)
    setProblems([])
    attemptKey.current ??= crypto.randomUUID()
    try {
      const done = await api.submit(app.id, attemptKey.current)
      attemptKey.current = null
      localStorage.removeItem(`nirnay.step.${app.id}`)
      onApp(done)
      window.scrollTo({ top: 0 })
    } catch (e) {
      if (e instanceof ApiError && e.status !== 0) attemptKey.current = null // a definite answer: next click is a new attempt
      if (e instanceof ApiError && e.errors.length) setProblems(e.errors)
      setError(e instanceof ApiError ? e.message : 'Could not submit.')
    } finally {
      setBusy(false)
    }
  }

  const prop = app.property
  return (
    <div className="space-y-6">
      <Card title="Check your details">
        <div className="space-y-6">
          <section>
            <div className="mb-2 flex items-center justify-between"><h3 className="font-semibold text-brand-900">Loan</h3><button className="text-sm font-semibold text-brand-700" onClick={() => goTo(0)}>Edit</button></div>
            <KeyValue items={[
              ['Product', L.product(app.loan.product)], ['Purpose', L.purpose(app.loan.purpose)],
              ['Amount', inr(app.loan.amount)], ['Tenure', months(app.loan.tenure_months)],
            ]} />
          </section>
          {app.applicants.map((a, i) => (
            <section key={a.id} className="border-t border-brand-100 pt-4">
              <div className="mb-2 flex items-center justify-between">
                <h3 className="font-semibold text-brand-900">{applicantTitle(a, i)} <span className="text-sm font-normal text-slate-500">({a.role === 'PRIMARY' ? 'primary' : L.e('relationship', a.relationship_to_primary)})</span></h3>
                <button className="text-sm font-semibold text-brand-700" onClick={() => goTo(1, i)}>Edit</button>
              </div>
              <KeyValue items={[
                ['PAN', a.personal.pan_masked], ['Mobile', a.personal.mobile_masked], ['Date of birth', a.personal.date_of_birth as string],
                ['Work', L.e('employment_type', a.employment.employment_type)],
                ['Take-home income', inr(a.financials.net_monthly_income as string)], ['Existing loans', String(a.financials.obligations?.length ?? 0)],
              ]} />
            </section>
          ))}
          <section className="border-t border-brand-100 pt-4">
            <div className="mb-2 flex items-center justify-between"><h3 className="font-semibold text-brand-900">Property</h3><button className="text-sm font-semibold text-brand-700" onClick={() => goTo(3)}>Edit</button></div>
            {prop.identified ? (
              <KeyValue items={[
                ['Type', L.e('property_type', prop.property_type)], ['Value', inr(prop.value as string)],
                ['Address', prop.address ? `${prop.address.line1}, ${prop.address.city} ${prop.address.pincode}` : '—'],
              ]} />
            ) : <p className="text-sm text-slate-600">Not chosen yet.</p>}
          </section>
        </div>
      </Card>

      {precheck && <PrecheckCard result={precheck} />}

      <Card title="Your consent" subtitle="We ask separately for each use of your data. Every applicant gives their own consent.">
        <div className="space-y-6">
          {app.applicants.map((a, i) => (
            <section key={a.id}>
              <h3 className="mb-3 font-semibold text-brand-900">{applicantTitle(a, i)}</h3>
              <div className="space-y-3">
                {cfg.consents.purposes.map((p) => (
                  <Checkbox key={p.value} disabled={consentBusy === `${a.id}:${p.value}`}
                    checked={!!a.consents[p.value]?.granted}
                    onChange={(v) => toggleConsent(a.id, p.value, v)}
                    label={<>{p.label} {p.required ? <span className="text-xs font-normal text-red-700">(required)</span> : <span className="text-xs font-normal text-slate-500">(optional)</span>}</>}
                    description={p.notice} />
                ))}
              </div>
            </section>
          ))}
          <p className="text-xs text-slate-500">{cfg.consents.rights} Notice version {cfg.consents.notice_version}.</p>
        </div>
      </Card>

      <Card title="Submit">
        <div className="space-y-4">
          <Checkbox checked={declared} onChange={setDeclared}
            label="I confirm the details above are true and complete."
            description="Giving false information can lead to rejection of the application or recall of the loan." />
          {error && <Banner>{error}</Banner>}
          {problems.length > 0 && (
            <ul className="space-y-1 rounded-xl border border-red-200 bg-red-50 p-4 text-sm">
              {problems.map((p) => {
                const step = stepForField(p.field)
                const idx = Number(p.field.match(/^applicants\/(\d+)/)?.[1] ?? NaN)
                return (
                  <li key={p.field + p.message} className="flex justify-between gap-3">
                    <span className="text-red-800">{p.message}</span>
                    {step !== 4 && <button className="shrink-0 font-semibold text-brand-700" onClick={() => goTo(step, Number.isNaN(idx) ? undefined : idx)}>Fix in {STEPS[step]}</button>}
                  </li>
                )
              })}
            </ul>
          )}
          <Button onClick={submit} disabled={!declared} busy={busy}>Submit application</Button>
        </div>
      </Card>
    </div>
  )
}
