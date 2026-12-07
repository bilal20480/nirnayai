import { useCallback, useState } from 'react'
import { AddressFields, cleanAddress } from '../../components/AddressFields'
import { Banner, Button, Card, Checkbox, Grid, NumberInput, SaveIndicator, Select, Tabs, TextInput } from '../../components/ui'
import { api, ApiError } from '../../lib/api'
import { useConfig } from '../../lib/config'
import type { Address, Applicant } from '../../lib/types'
import { useAutosave } from '../../lib/useAutosave'
import * as V from '../../lib/validate'
import type { StepProps } from '../Wizard'

export function applicantTitle(a: Applicant, i: number) {
  return a.full_name || (a.role === 'PRIMARY' ? 'Primary applicant' : `Co-applicant ${i}`)
}

export default function ApplicantsStep({ app, onApp, focusApplicant }: StepProps) {
  const cfg = useConfig()
  const [active, setActive] = useState(app.applicants[focusApplicant ?? 0]?.id ?? app.applicants[0].id)
  const [relationship, setRelationship] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const current = app.applicants.find((a) => a.id === active) ?? app.applicants[0]
  const canAdd = app.applicants.length - 1 < cfg.max_co_applicants

  const add = async () => {
    if (!relationship) return
    setBusy(true)
    setError(null)
    try {
      const updated = await api.addApplicant(app.id, relationship)
      onApp(updated)
      setActive(updated.applicants[updated.applicants.length - 1].id)
      setRelationship(null)
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not add the co-applicant.')
    } finally {
      setBusy(false)
    }
  }
  const remove = async (a: Applicant) => {
    if (!confirm(`Remove ${a.full_name || 'this co-applicant'} from the application?`)) return
    try {
      onApp(await api.removeApplicant(app.id, a.id))
      setActive(app.applicants[0].id)
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not remove the co-applicant.')
    }
  }

  return (
    <div className="space-y-6">
      <Card title="Applicants" subtitle="Adding an earning family member as co-applicant can increase the loan you are eligible for. Co-owners of the property must be co-applicants.">
        <Tabs active={current.id} onChange={setActive}
          tabs={app.applicants.map((a, i) => ({ key: a.id, label: applicantTitle(a, i) }))} />
        {canAdd && (
          <div className="flex flex-wrap items-end gap-3 rounded-xl bg-brand-50 p-4">
            <div className="min-w-56 flex-1">
              <Select label="Add a co-applicant" value={relationship} onChange={setRelationship} options={cfg.enums.relationship} placeholder="Relationship to you…" />
            </div>
            <Button variant="secondary" onClick={add} disabled={!relationship} busy={busy}>Add co-applicant</Button>
          </div>
        )}
        {error && <div className="mt-3"><Banner>{error}</Banner></div>}
      </Card>
      <PersonalForm key={current.id} appId={app.id} applicant={current} onApp={onApp}
        onRemove={current.role === 'PRIMARY' ? undefined : () => remove(current)} />
    </div>
  )
}

type Personal = {
  first_name: string | null; middle_name: string | null; last_name: string | null; father_or_spouse_name: string | null
  date_of_birth: string | null; gender: string | null; marital_status: string | null; dependents: number | null
  education: string | null; pan: string; aadhaar: string; mobile: string; email: string | null
  current_address: Address | null; permanent_same_as_current: boolean | null; permanent_address: Address | null
  years_at_current_address: number | null; residence_type: string | null; relationship_to_primary: string | null
}

// Identifiers are cleared from the screen once saved; the masked value is shown instead.
const SENSITIVE = ['pan', 'aadhaar', 'mobile']

const optional = (v: string | null, check: (s: string) => string | null) => (v ? check(v) : null)

function validatePersonal(d: Personal): Record<string, string> {
  const e: Record<string, string> = {}
  const put = (k: string, msg: string | null) => { if (msg) e[k] = msg }
  for (const k of ['first_name', 'middle_name', 'last_name', 'father_or_spouse_name'] as const) put(k, optional(d[k], V.name))
  put('pan', optional(d.pan, V.pan))
  put('aadhaar', optional(d.aadhaar, V.aadhaar))
  put('mobile', optional(d.mobile, V.mobile))
  put('email', optional(d.email, V.email))
  if (d.date_of_birth && new Date(d.date_of_birth) >= new Date()) e.date_of_birth = 'Date of birth must be in the past.'
  if (d.dependents !== null) put('dependents', V.intRange(d.dependents, 0, 15, 'number'))
  if (d.years_at_current_address !== null) put('years_at_current_address', V.intRange(d.years_at_current_address, 0, 100, 'number of years'))
  const cur = cleanAddress(d.current_address)
  if (cur) for (const [k, v] of Object.entries(V.address(cur as unknown as Record<string, unknown>))) e[`current_address/${k}`] = v
  const perm = cleanAddress(d.permanent_address)
  if (!d.permanent_same_as_current && perm) for (const [k, v] of Object.entries(V.address(perm as unknown as Record<string, unknown>))) e[`permanent_address/${k}`] = v
  return e
}

function PersonalForm({ appId, applicant, onApp, onRemove }: { appId: string; applicant: Applicant; onApp: StepProps['onApp']; onRemove?: () => void }) {
  const cfg = useConfig()
  const p = applicant.personal as Record<string, unknown>
  const isPrimary = applicant.role === 'PRIMARY'
  const initial: Personal = {
    first_name: (p.first_name as string) ?? null, middle_name: (p.middle_name as string) ?? null, last_name: (p.last_name as string) ?? null,
    father_or_spouse_name: (p.father_or_spouse_name as string) ?? null, date_of_birth: (p.date_of_birth as string) ?? null,
    gender: (p.gender as string) ?? null, marital_status: (p.marital_status as string) ?? null, dependents: (p.dependents as number) ?? null,
    education: (p.education as string) ?? null, pan: '', aadhaar: '', mobile: '', email: (p.email as string) ?? null,
    current_address: (p.current_address as Address) ?? null, permanent_same_as_current: (p.permanent_same_as_current as boolean) ?? true,
    permanent_address: (p.permanent_address as Address) ?? null, years_at_current_address: (p.years_at_current_address as number) ?? null,
    residence_type: (p.residence_type as string) ?? null, relationship_to_primary: applicant.relationship_to_primary,
  }
  const save = useCallback(async (changes: Partial<Personal>) => {
    const body: Record<string, unknown> = { ...changes }
    if ('current_address' in body) body.current_address = cleanAddress(changes.current_address)
    if ('permanent_address' in body) body.permanent_address = cleanAddress(changes.permanent_address)
    if (isPrimary) delete body.relationship_to_primary
    if (Object.keys(body).length) onApp(await api.patchApplicant(appId, applicant.id, 'personal', body))
  }, [appId, applicant.id, isPrimary, onApp])
  const { draft, set, errors, state, savedAt, failure } = useAutosave<Personal>({ initial, validate: validatePersonal, save, clearAfterSave: SENSITIVE })

  return (
    <Card title={isPrimary ? 'About you' : `About ${applicant.full_name || 'the co-applicant'}`}
      subtitle="As shown on the PAN card." actions={<SaveIndicator state={state} savedAt={savedAt} failure={failure} />}>
      {applicant.warnings.map((w) => <div key={w} className="mb-4"><Banner kind="warning">{w}</Banner></div>)}
      <div className="space-y-8">
        <Grid cols={3}>
          <TextInput label="First name" required value={draft.first_name} onChange={(v) => set('first_name', v)} error={errors.first_name} autoComplete="given-name" />
          <TextInput label="Middle name" value={draft.middle_name} onChange={(v) => set('middle_name', v)} error={errors.middle_name} />
          <TextInput label="Last name (surname)" required value={draft.last_name} onChange={(v) => set('last_name', v)} error={errors.last_name} autoComplete="family-name" />
          <TextInput label="Father's / spouse's name" value={draft.father_or_spouse_name} onChange={(v) => set('father_or_spouse_name', v)} error={errors.father_or_spouse_name} />
          <TextInput label="Date of birth" type="date" required value={draft.date_of_birth} onChange={(v) => set('date_of_birth', v || null)} error={errors.date_of_birth}
            hint={`Must be ${isPrimary ? `${cfg.age.primary_min}–${cfg.age.primary_max}` : `at least ${cfg.age.co_min}`} years old.`} />
          <Select label="Gender" required value={draft.gender} options={cfg.enums.gender} onChange={(v) => set('gender', v)} error={errors.gender} />
          <Select label="Marital status" required value={draft.marital_status} options={cfg.enums.marital_status} onChange={(v) => set('marital_status', v)} error={errors.marital_status} />
          <NumberInput label="Dependents" min={0} max={15} value={draft.dependents} onChange={(v) => set('dependents', v)} error={errors.dependents} />
          <Select label="Education" value={draft.education} options={cfg.enums.education} onChange={(v) => set('education', v)} />
          {!isPrimary && (
            <Select label="Relationship to primary applicant" required value={draft.relationship_to_primary} options={cfg.enums.relationship}
              onChange={(v) => set('relationship_to_primary', v)} error={errors.relationship_to_primary} />
          )}
        </Grid>

        <fieldset>
          <legend className="mb-3 text-sm font-semibold uppercase tracking-wide text-brand-700">Identity and contact</legend>
          <Grid cols={3}>
            <TextInput label="PAN" required upper maxLength={10} value={draft.pan} onChange={(v) => set('pan', v)} error={errors.pan}
              placeholder={applicant.personal.pan_masked ?? 'ABCDE1234F'}
              hint={applicant.personal.pan_masked ? `Saved: ${applicant.personal.pan_masked}. Type again only to change it.` : 'Stored encrypted.'} />
            <TextInput label="Aadhaar (optional)" maxLength={14} inputMode="numeric" value={draft.aadhaar} onChange={(v) => set('aadhaar', v)} error={errors.aadhaar}
              placeholder={applicant.personal.aadhaar_masked ?? '1234 5678 9012'}
              hint={applicant.personal.aadhaar_masked ? `Saved: ${applicant.personal.aadhaar_masked}` : 'Kept in a separate secure vault; we only ever show the last 4 digits.'} />
            <TextInput label="Mobile" required inputMode="tel" maxLength={14} value={draft.mobile} onChange={(v) => set('mobile', v)} error={errors.mobile}
              placeholder={applicant.personal.mobile_masked ?? '98765 43210'} hint={applicant.personal.mobile_masked ? `Saved: ${applicant.personal.mobile_masked}` : undefined} />
            <TextInput label="Email" required={isPrimary} type="email" inputMode="email" value={draft.email} onChange={(v) => set('email', v)} error={errors.email} autoComplete="email" />
          </Grid>
        </fieldset>

        <fieldset>
          <legend className="mb-3 text-sm font-semibold uppercase tracking-wide text-brand-700">Current address</legend>
          <AddressFields prefix="current_address" value={draft.current_address} onChange={(a) => set('current_address', a)} errors={errors} />
          <div className="mt-4">
            <Grid cols={3}>
              <Select label="This home is" required value={draft.residence_type} options={cfg.enums.residence_type} onChange={(v) => set('residence_type', v)} error={errors.residence_type} />
              <NumberInput label="Years at this address" min={0} max={100} value={draft.years_at_current_address} onChange={(v) => set('years_at_current_address', v)} error={errors.years_at_current_address} />
            </Grid>
          </div>
          <div className="mt-4">
            <Checkbox label="Permanent address is the same as current address" checked={!!draft.permanent_same_as_current} onChange={(v) => set('permanent_same_as_current', v)} />
          </div>
        </fieldset>

        {!draft.permanent_same_as_current && (
          <fieldset>
            <legend className="mb-3 text-sm font-semibold uppercase tracking-wide text-brand-700">Permanent address</legend>
            <AddressFields prefix="permanent_address" value={draft.permanent_address} onChange={(a) => set('permanent_address', a)} errors={errors} />
          </fieldset>
        )}
        {onRemove && <div className="border-t border-brand-100 pt-4"><Button variant="danger" onClick={onRemove}>Remove this co-applicant</Button></div>}
      </div>
    </Card>
  )
}
