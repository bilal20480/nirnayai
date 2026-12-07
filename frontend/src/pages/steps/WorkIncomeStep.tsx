import { useCallback, useState } from 'react'
import { Button, Card, Grid, MoneyInput, NumberInput, SaveIndicator, Select, Tabs, TextInput } from '../../components/ui'
import { api } from '../../lib/api'
import { useConfig } from '../../lib/config'
import type { Applicant, Obligation } from '../../lib/types'
import { useAutosave } from '../../lib/useAutosave'
import * as V from '../../lib/validate'
import type { StepProps } from '../Wizard'
import { applicantTitle } from './ApplicantsStep'

export default function WorkIncomeStep({ app, onApp, focusApplicant }: StepProps) {
  const [active, setActive] = useState(app.applicants[focusApplicant ?? 0]?.id ?? app.applicants[0].id)
  const current = app.applicants.find((a) => a.id === active) ?? app.applicants[0]
  return (
    <div className="space-y-6">
      {app.applicants.length > 1 && (
        <Card>
          <Tabs active={current.id} onChange={setActive} tabs={app.applicants.map((a, i) => ({ key: a.id, label: applicantTitle(a, i) }))} />
          <p className="text-sm text-slate-600">Fill in work and income for each applicant. A co-applicant who does not earn can choose “Not earning”.</p>
        </Card>
      )}
      <EmploymentForm key={`emp-${current.id}`} appId={app.id} applicant={current} onApp={onApp} />
      <FinancialsForm key={`fin-${current.id}`} appId={app.id} applicant={current} onApp={onApp} />
    </div>
  )
}

type Employment = {
  employment_type: string | null; employer_name: string | null; organisation_type: string | null; designation: string | null
  industry: string | null; months_in_current_job: number | null; total_experience_months: number | null; retirement_age: number | null
  business_name: string | null; business_vintage_months: number | null; profession: string | null; gstin: string | null; annual_turnover: string | null
}
const EMP_KEYS: (keyof Employment)[] = ['employment_type', 'employer_name', 'organisation_type', 'designation', 'industry', 'months_in_current_job',
  'total_experience_months', 'retirement_age', 'business_name', 'business_vintage_months', 'profession', 'gstin', 'annual_turnover']

function validateEmployment(d: Employment): Record<string, string> {
  const e: Record<string, string> = {}
  if (d.employer_name && d.employer_name.trim().length < 2) e.employer_name = 'Enter the full employer name.'
  if (d.business_name && d.business_name.trim().length < 2) e.business_name = 'Enter the full business name.'
  if (d.gstin) { const g = V.gstin(d.gstin); if (g) e.gstin = g }
  if (d.annual_turnover) { const m = V.money(d.annual_turnover); if (m) e.annual_turnover = m }
  if (d.retirement_age !== null) { const r = V.intRange(d.retirement_age, 50, 70, 'age'); if (r) e.retirement_age = r }
  if (d.months_in_current_job !== null && d.total_experience_months !== null && d.total_experience_months < d.months_in_current_job)
    e.total_experience_months = 'Total experience cannot be less than time in the current job.'
  return e
}

/** Years + months picker stored as total months */
function Duration({ label, value, onChange, error, required }: { label: string; value: number | null; onChange: (m: number | null) => void; error?: string; required?: boolean }) {
  const y = value === null ? null : Math.floor(value / 12)
  const m = value === null ? null : value % 12
  return (
    <div>
      <p className="mb-1 text-sm font-medium text-slate-800">{label} {required && <span className="text-red-600">*</span>}</p>
      <div className="grid grid-cols-2 gap-2">
        <NumberInput label="Years" min={0} max={60} value={y} onChange={(v) => onChange(v === null && m === null ? null : (v ?? 0) * 12 + (m ?? 0))} />
        <NumberInput label="Months" min={0} max={11} value={m} onChange={(v) => onChange(v === null && y === null ? null : (y ?? 0) * 12 + Math.min(v ?? 0, 11))} />
      </div>
      {error && <p role="alert" className="mt-1 text-sm text-red-700">{error}</p>}
    </div>
  )
}

function EmploymentForm({ appId, applicant, onApp }: { appId: string; applicant: Applicant; onApp: StepProps['onApp'] }) {
  const cfg = useConfig()
  const initial = Object.fromEntries(EMP_KEYS.map((k) => [k, applicant.employment[k] ?? null])) as unknown as Employment
  const save = useCallback(async (changes: Partial<Employment>) => onApp(await api.patchApplicant(appId, applicant.id, 'employment', changes)), [appId, applicant.id, onApp])
  const { draft, set, errors, state, savedAt, failure } = useAutosave<Employment>({ initial, validate: validateEmployment, save })
  const t = draft.employment_type
  const typeOptions = applicant.role === 'PRIMARY' ? cfg.enums.employment_type.filter((o) => o.value !== 'NOT_EARNING') : cfg.enums.employment_type

  return (
    <Card title="Work" actions={<SaveIndicator state={state} savedAt={savedAt} failure={failure} />}>
      <Grid>
        <Select label="Employment type" required value={t} options={typeOptions} onChange={(v) => set('employment_type', v)} error={errors.employment_type} />
        {t === 'SALARIED' && <>
          <TextInput label="Employer name" required value={draft.employer_name} onChange={(v) => set('employer_name', v)} error={errors.employer_name} />
          <Select label="Organisation type" required value={draft.organisation_type} options={cfg.enums.organisation_type} onChange={(v) => set('organisation_type', v)} error={errors.organisation_type} />
          <TextInput label="Designation" value={draft.designation} onChange={(v) => set('designation', v)} />
          <Duration label="Time in current job" required value={draft.months_in_current_job} onChange={(v) => set('months_in_current_job', v)} error={errors.months_in_current_job} />
          <Duration label="Total work experience" required value={draft.total_experience_months} onChange={(v) => set('total_experience_months', v)} error={errors.total_experience_months} />
          <NumberInput label="Retirement age" min={50} max={70} value={draft.retirement_age} onChange={(v) => set('retirement_age', v)} error={errors.retirement_age}
            hint="Leave blank if not sure (we assume 60)." />
        </>}
        {t === 'SELF_EMPLOYED_BUSINESS' && <>
          <TextInput label="Business name" required value={draft.business_name} onChange={(v) => set('business_name', v)} error={errors.business_name} />
          <Select label="Business constitution" required value={draft.organisation_type} options={cfg.enums.organisation_type} onChange={(v) => set('organisation_type', v)} error={errors.organisation_type} />
          <TextInput label="Industry" value={draft.industry} onChange={(v) => set('industry', v)} />
          <Duration label="Business running for" required value={draft.business_vintage_months} onChange={(v) => set('business_vintage_months', v)} error={errors.business_vintage_months} />
          <MoneyInput label="Annual turnover" required value={draft.annual_turnover} onChange={(v) => set('annual_turnover', v)} error={errors.annual_turnover} />
          <TextInput label="GSTIN (if registered)" upper maxLength={15} value={draft.gstin} onChange={(v) => set('gstin', v)} error={errors.gstin} />
        </>}
        {t === 'SELF_EMPLOYED_PROFESSIONAL' && <>
          <Select label="Profession" required value={draft.profession} options={cfg.enums.profession} onChange={(v) => set('profession', v)} error={errors.profession} />
          <TextInput label="Practice / firm name" value={draft.business_name} onChange={(v) => set('business_name', v)} error={errors.business_name} />
          <Duration label="Years in practice" required value={draft.business_vintage_months} onChange={(v) => set('business_vintage_months', v)} error={errors.business_vintage_months} />
          <TextInput label="GSTIN (if registered)" upper maxLength={15} value={draft.gstin} onChange={(v) => set('gstin', v)} error={errors.gstin} />
        </>}
        {t === 'PENSIONER' && <TextInput label="Pension paid by" value={draft.employer_name} onChange={(v) => set('employer_name', v)} error={errors.employer_name} />}
      </Grid>
    </Card>
  )
}

type Financials = {
  gross_monthly_income: string | null; net_monthly_income: string | null; other_monthly_income: string | null
  salary_bank_ifsc: string | null; obligations: Obligation[]
}

function validateFinancials(d: Financials): Record<string, string> {
  const e: Record<string, string> = {}
  for (const k of ['gross_monthly_income', 'net_monthly_income', 'other_monthly_income'] as const) {
    const v = d[k]
    if (v) { const m = V.money(v); if (m) e[k] = m }
  }
  if (d.gross_monthly_income && d.net_monthly_income && Number(d.net_monthly_income) > Number(d.gross_monthly_income))
    e.net_monthly_income = 'Take-home cannot be more than gross income.'
  if (d.salary_bank_ifsc) { const i = V.ifsc(d.salary_bank_ifsc); if (i) e.salary_bank_ifsc = i }
  d.obligations.forEach((o, i) => {
    if (!o.type) e[`obligations/${i}/type`] = 'Choose the loan type.'
    if (!o.lender || o.lender.trim().length < 2) e[`obligations/${i}/lender`] = 'Enter the lender name.'
    if (o.type === 'CREDIT_CARD') {
      if (!o.outstanding || V.money(o.outstanding)) e[`obligations/${i}/outstanding`] = 'Enter the outstanding amount.'
    } else if (!o.emi || V.money(o.emi) || Number(o.emi) <= 0) e[`obligations/${i}/emi`] = 'Enter the monthly EMI.'
    if (o.outstanding && V.money(o.outstanding)) e[`obligations/${i}/outstanding`] = 'Enter an amount in rupees.'
  })
  return e
}

const NEW_LOAN: Obligation = { type: '', lender: '', emi: '', outstanding: '', months_remaining: null }

function FinancialsForm({ appId, applicant, onApp }: { appId: string; applicant: Applicant; onApp: StepProps['onApp'] }) {
  const cfg = useConfig()
  const f = applicant.financials
  const earning = applicant.employment.employment_type && applicant.employment.employment_type !== 'NOT_EARNING'
  const initial: Financials = {
    gross_monthly_income: (f.gross_monthly_income as string) ?? null, net_monthly_income: (f.net_monthly_income as string) ?? null,
    other_monthly_income: (f.other_monthly_income as string) ?? null, salary_bank_ifsc: (f.salary_bank_ifsc as string) ?? null,
    obligations: (f.obligations ?? []).map((o) => ({ ...o, emi: o.emi ?? '', outstanding: o.outstanding ?? '' })),
  }
  const save = useCallback(async (changes: Partial<Financials>) => {
    const body: Record<string, unknown> = { ...changes }
    if (changes.obligations) body.obligations = changes.obligations.map((o) => ({ ...o, emi: o.emi || '0', outstanding: o.outstanding || '0' }))
    onApp(await api.patchApplicant(appId, applicant.id, 'financials', body))
  }, [appId, applicant.id, onApp])
  const { draft, set, errors, state, savedAt, failure } = useAutosave<Financials>({ initial, validate: validateFinancials, save })
  const setLoan = (i: number, patch: Partial<Obligation>) => set('obligations', draft.obligations.map((o, j) => (j === i ? { ...o, ...patch } : o)))

  return (
    <Card title="Income and existing loans" subtitle="Monthly amounts. These are checked later against your bank statements and tax returns."
      actions={<SaveIndicator state={state} savedAt={savedAt} failure={failure} />}>
      {earning ? (
        <Grid>
          <MoneyInput label="Gross monthly income" required value={draft.gross_monthly_income} onChange={(v) => set('gross_monthly_income', v)} error={errors.gross_monthly_income}
            hint="Before tax and deductions (for business: average monthly profit before tax)" />
          <MoneyInput label="Take-home monthly income" required value={draft.net_monthly_income} onChange={(v) => set('net_monthly_income', v)} error={errors.net_monthly_income} />
          <MoneyInput label="Other monthly income" value={draft.other_monthly_income} onChange={(v) => set('other_monthly_income', v)} error={errors.other_monthly_income}
            hint="Rent, interest etc. Counted at 50%." />
          {applicant.employment.employment_type === 'SALARIED' && (
            <TextInput label="Salary account IFSC" upper maxLength={11} value={draft.salary_bank_ifsc} onChange={(v) => set('salary_bank_ifsc', v)} error={errors.salary_bank_ifsc} />
          )}
        </Grid>
      ) : (
        <p className="text-sm text-slate-600">{applicant.employment.employment_type === 'NOT_EARNING' ? 'No income needed for a non-earning co-applicant.' : 'Choose an employment type above first.'}</p>
      )}

      <div className="mt-8">
        <h3 className="text-sm font-semibold uppercase tracking-wide text-brand-700">Existing loans and credit cards</h3>
        <p className="mb-3 text-sm text-slate-600">Include every running EMI. Loans ending within 6 months are not counted against you.</p>
        <div className="space-y-3">
          {draft.obligations.map((o, i) => (
            <div key={i} className="grid gap-3 rounded-xl border border-brand-100 p-3 md:grid-cols-[1.1fr_1.2fr_1fr_1fr_0.8fr_auto] md:items-start">
              <Select label="Type" value={o.type} options={cfg.enums.obligation_type} onChange={(v) => setLoan(i, { type: v ?? '' })} error={errors[`obligations/${i}/type`]} />
              <TextInput label="Lender" value={o.lender} onChange={(v) => setLoan(i, { lender: v })} error={errors[`obligations/${i}/lender`]} />
              {o.type !== 'CREDIT_CARD' && <MoneyInput label="EMI" value={o.emi} onChange={(v) => setLoan(i, { emi: v ?? '' })} error={errors[`obligations/${i}/emi`]} />}
              <MoneyInput label="Outstanding" value={o.outstanding} onChange={(v) => setLoan(i, { outstanding: v ?? '' })} error={errors[`obligations/${i}/outstanding`]} />
              {o.type !== 'CREDIT_CARD' && <NumberInput label="Months left" min={0} max={480} value={o.months_remaining} onChange={(v) => setLoan(i, { months_remaining: v })} />}
              <div className="md:pt-6">
                <Button variant="ghost" onClick={() => set('obligations', draft.obligations.filter((_, j) => j !== i))}>Remove</Button>
              </div>
            </div>
          ))}
        </div>
        {draft.obligations.length < 20 && (
          <div className="mt-3"><Button variant="secondary" onClick={() => set('obligations', [...draft.obligations, { ...NEW_LOAN }])}>+ Add a loan or card</Button></div>
        )}
      </div>
    </Card>
  )
}
