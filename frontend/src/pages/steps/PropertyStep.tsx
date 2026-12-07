import { useCallback } from 'react'
import { AddressFields, cleanAddress } from '../../components/AddressFields'
import { Card, Grid, MoneyInput, NumberInput, SaveIndicator, Select, TextInput } from '../../components/ui'
import { api } from '../../lib/api'
import { useConfig } from '../../lib/config'
import type { Address } from '../../lib/types'
import { useAutosave } from '../../lib/useAutosave'
import * as V from '../../lib/validate'
import type { StepProps } from '../Wizard'

type Property = {
  identified: boolean | null; transaction_type: string | null; property_type: string | null; value: string | null
  stamp_duty_and_registration: string | null; construction_cost: string | null; address: Address | null
  project_name: string | null; builder_name: string | null; occupancy: string | null; built_up_area_sqft: number | null; age_years: number | null
}
const KEYS: (keyof Property)[] = ['identified', 'transaction_type', 'property_type', 'value', 'stamp_duty_and_registration', 'construction_cost',
  'address', 'project_name', 'builder_name', 'occupancy', 'built_up_area_sqft', 'age_years']

const OPTIONAL_PROPERTY = new Set(['PURCHASE_BUILDER', 'PURCHASE_RESALE'])
const CONSTRUCTION = new Set(['SELF_CONSTRUCTION', 'PLOT_PLUS_CONSTRUCTION', 'EXTENSION', 'RENOVATION'])

function validate(d: Property): Record<string, string> {
  const e: Record<string, string> = {}
  for (const k of ['value', 'stamp_duty_and_registration', 'construction_cost'] as const) {
    const v = d[k]
    if (v) { const m = V.money(v); if (m) e[k] = m }
  }
  const a = cleanAddress(d.address)
  if (a) for (const [k, v] of Object.entries(V.address(a as unknown as Record<string, unknown>))) e[`address/${k}`] = v
  if (d.built_up_area_sqft !== null) { const r = V.intRange(d.built_up_area_sqft, 50, 1_000_000, 'area'); if (r) e.built_up_area_sqft = r }
  return e
}

export default function PropertyStep({ app, onApp }: StepProps) {
  const cfg = useConfig()
  const optional = OPTIONAL_PROPERTY.has(app.purpose)
  const isLap = app.product === 'LAP'
  const initial = Object.fromEntries(KEYS.map((k) => [k, app.property[k] ?? null])) as unknown as Property
  const save = useCallback(async (changes: Partial<Property>) => {
    const body: Record<string, unknown> = { ...changes }
    if ('address' in body) body.address = cleanAddress(changes.address)
    onApp(await api.patchProperty(app.id, body))
  }, [app.id, onApp])
  const { draft, set, errors, state, savedAt, failure } = useAutosave<Property>({ initial, validate, save })
  // Purposes that always need a property: mark it identified with the first edit.
  // LAP: the property is always already owned.
  const identified = optional ? draft.identified : true
  const setAny = <K extends keyof Property>(k: K, v: Property[K]) => {
    if (!optional && draft.identified !== true) set('identified', true)
    if (isLap && !draft.transaction_type && k !== 'transaction_type') set('transaction_type', 'ALREADY_OWNED')
    set(k, v)
  }
  const txOptions = isLap ? cfg.enums.transaction_type.filter((o) => o.value === 'ALREADY_OWNED') : cfg.enums.transaction_type
  const typeOptions = isLap ? cfg.enums.property_type : cfg.enums.property_type.filter((o) => !['COMMERCIAL_SHOP', 'COMMERCIAL_OFFICE', 'INDUSTRIAL'].includes(o.value))

  return (
    <Card title="Property" subtitle={isLap ? 'The property you will mortgage.' : 'The home you are buying, building or improving.'}
      actions={<SaveIndicator state={state} savedAt={savedAt} failure={failure} />}>
      {optional && (
        <fieldset className="mb-6">
          <legend className="mb-2 text-sm font-medium text-slate-800">Have you chosen the property?</legend>
          <div className="flex gap-2">
            {[{ v: true, l: 'Yes, I have' }, { v: false, l: 'Not yet — check what I can get' }].map((o) => (
              <button key={String(o.v)} aria-pressed={draft.identified === o.v} onClick={() => set('identified', o.v)}
                className={`rounded-lg border px-4 py-2 text-sm font-semibold ${draft.identified === o.v ? 'border-brand-700 bg-brand-700 text-white' : 'border-brand-200 text-brand-700'}`}>
                {o.l}
              </button>
            ))}
          </div>
        </fieldset>
      )}
      {identified === false && <p className="text-sm text-slate-600">No problem. You can add the property later; your eligibility will be estimated from income only.</p>}
      {identified && (
        <div className="space-y-6">
          <Grid cols={3}>
            <Select label="How are you acquiring it?" required value={draft.transaction_type} options={txOptions} onChange={(v) => setAny('transaction_type', v)} error={errors.transaction_type} />
            <Select label="Property type" required value={draft.property_type} options={typeOptions} onChange={(v) => setAny('property_type', v)} error={errors.property_type} />
            <Select label="Occupancy" required={isLap} value={draft.occupancy} options={cfg.enums.occupancy} onChange={(v) => setAny('occupancy', v)} error={errors.occupancy} />
            <MoneyInput label={isLap ? 'Current market value' : 'Agreement value / price'} required value={draft.value} onChange={(v) => setAny('value', v)} error={errors.value} />
            {!isLap && (
              <MoneyInput label="Stamp duty and registration" value={draft.stamp_duty_and_registration} onChange={(v) => setAny('stamp_duty_and_registration', v)}
                error={errors.stamp_duty_and_registration} hint="Enter 0 if not known yet" />
            )}
            {CONSTRUCTION.has(app.purpose) && (
              <MoneyInput label="Estimated construction / work cost" required={app.purpose === 'SELF_CONSTRUCTION' || app.purpose === 'PLOT_PLUS_CONSTRUCTION'}
                value={draft.construction_cost} onChange={(v) => setAny('construction_cost', v)} error={errors.construction_cost} />
            )}
            <TextInput label="Project / society name" value={draft.project_name} onChange={(v) => setAny('project_name', v)} />
            {draft.transaction_type === 'BUILDER_PURCHASE' && <TextInput label="Builder" value={draft.builder_name} onChange={(v) => setAny('builder_name', v)} />}
            <NumberInput label="Built-up area (sq ft)" min={50} value={draft.built_up_area_sqft} onChange={(v) => setAny('built_up_area_sqft', v)} error={errors.built_up_area_sqft} />
            {draft.transaction_type !== 'BUILDER_PURCHASE' && <NumberInput label="Age of building (years)" min={0} max={150} value={draft.age_years} onChange={(v) => setAny('age_years', v)} />}
          </Grid>
          <fieldset>
            <legend className="mb-3 text-sm font-semibold uppercase tracking-wide text-brand-700">Property address</legend>
            <AddressFields prefix="address" value={draft.address} onChange={(a) => setAny('address', a)} errors={errors} />
          </fieldset>
        </div>
      )}
    </Card>
  )
}
