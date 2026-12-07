import { useEffect, useState } from 'react'
import { Banner, StatusBadge } from '../components/ui'
import { useLabels } from '../lib/config'
import type { Application } from '../lib/types'
import ApplicantsStep from './steps/ApplicantsStep'
import LoanStep from './steps/LoanStep'
import PropertyStep from './steps/PropertyStep'
import ReviewStep from './steps/ReviewStep'
import WorkIncomeStep from './steps/WorkIncomeStep'

export const STEPS = ['Loan', 'Applicants', 'Work & income', 'Property', 'Review & submit'] as const

/** Which step owns an API error field, e.g. "applicants/0/financials/net_monthly_income" -> 2 */
export function stepForField(field: string): number {
  if (field.startsWith('loan')) return 0
  if (field.startsWith('property')) return 3
  if (/^applicants\/\d+\/(employment|financials)/.test(field) || field === 'applicants') return 2
  if (/^applicants\/\d+\/consents/.test(field)) return 4
  if (field.startsWith('applicants')) return 1
  return 4
}

export interface StepProps {
  app: Application
  onApp: (a: Application) => void
  goTo: (step: number, applicantIndex?: number) => void
  focusApplicant?: number
}

export default function Wizard({ app, onApp, reload }: { app: Application; onApp: (a: Application) => void; reload: () => void }) {
  const L = useLabels()
  const storeKey = `nirnay.step.${app.id}`
  const [step, setStep] = useState(() => Number(localStorage.getItem(storeKey) ?? 0))
  const [focusApplicant, setFocusApplicant] = useState<number | undefined>()
  const [conflict, setConflict] = useState(false)
  useEffect(() => localStorage.setItem(storeKey, String(step)), [step, storeKey])

  const goTo = (s: number, applicantIndex?: number) => {
    setFocusApplicant(applicantIndex)
    setStep(s)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }
  const props: StepProps = { app, onApp, goTo, focusApplicant }

  // A 409 version conflict means the case changed in another tab: reload instead of overwriting.
  useEffect(() => {
    const handler = () => setConflict(true)
    window.addEventListener('nirnay:conflict', handler)
    return () => window.removeEventListener('nirnay:conflict', handler)
  }, [])

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-sm text-slate-500">{app.case_no}</p>
          <h1 className="text-2xl font-bold text-brand-900">{L.product(app.product)} · {L.purpose(app.purpose)}</h1>
        </div>
        <StatusBadge status={app.status} />
      </div>

      <nav aria-label="Application steps">
        <ol className="grid grid-cols-5 gap-2">
          {STEPS.map((label, i) => (
            <li key={label}>
              <button onClick={() => goTo(i)} aria-current={i === step ? 'step' : undefined}
                className={`w-full rounded-lg border px-2 py-2 text-left text-xs font-semibold sm:text-sm ${
                  i === step ? 'border-brand-700 bg-brand-700 text-white' : i < step ? 'border-brand-200 bg-brand-100 text-brand-700' : 'border-brand-200 bg-white text-slate-500'}`}>
                <span className="block text-[11px] font-medium opacity-80">Step {i + 1}</span>
                {label}
              </button>
            </li>
          ))}
        </ol>
      </nav>

      {conflict && (
        <Banner kind="warning">
          This application was changed in another window.{' '}
          <button className="font-semibold underline" onClick={() => { setConflict(false); reload() }}>Reload the latest version</button>
        </Banner>
      )}

      {step === 0 && <LoanStep key={`loan-${app.id}`} {...props} />}
      {step === 1 && <ApplicantsStep {...props} />}
      {step === 2 && <WorkIncomeStep {...props} />}
      {step === 3 && <PropertyStep key={`prop-${app.id}`} {...props} />}
      {step === 4 && <ReviewStep {...props} />}

      <div className="flex justify-between">
        <button className="text-sm font-semibold text-brand-700 disabled:invisible" disabled={step === 0} onClick={() => goTo(step - 1)}>← Back</button>
        {step < STEPS.length - 1 && (
          <button className="rounded-lg bg-brand-700 px-5 py-2 text-sm font-semibold text-white hover:bg-brand-900" onClick={() => goTo(step + 1)}>
            Continue to {STEPS[step + 1]} →
          </button>
        )}
      </div>
    </div>
  )
}
