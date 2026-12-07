import type { Address } from '../lib/types'
import { useConfig } from '../lib/config'
import { Grid, Select, TextInput } from './ui'

const EMPTY: Address = { line1: '', line2: '', landmark: '', city: '', district: '', state: '', pincode: '' }

/** Edits one address object. Errors are keyed "<prefix>/<field>" (same as the API). */
export function AddressFields(p: { prefix: string; value: Address | null | undefined; onChange: (a: Address) => void; errors: Record<string, string> }) {
  const cfg = useConfig()
  const a = { ...EMPTY, ...(p.value ?? {}) }
  const set = (k: keyof Address, v: string | null) => p.onChange({ ...a, [k]: v ?? '' })
  const err = (k: string) => p.errors[`${p.prefix}/${k}`]
  return (
    <Grid>
      <TextInput wide label="House / flat, building, street" required value={a.line1} onChange={(v) => set('line1', v)} error={err('line1')} maxLength={200} />
      <TextInput label="Area / locality" value={a.line2} onChange={(v) => set('line2', v)} maxLength={200} />
      <TextInput label="Landmark" value={a.landmark} onChange={(v) => set('landmark', v)} maxLength={100} />
      <TextInput label="City / town" required value={a.city} onChange={(v) => set('city', v)} error={err('city')} maxLength={80} />
      <TextInput label="District" value={a.district} onChange={(v) => set('district', v)} maxLength={80} />
      <Select label="State / UT" required value={a.state} options={cfg.states} onChange={(v) => set('state', v)} error={err('state')} />
      <TextInput label="PIN code" required value={a.pincode} onChange={(v) => set('pincode', v.replace(/\D/g, ''))} error={err('pincode')} maxLength={6} inputMode="numeric" />
    </Grid>
  )
}

/** Address errors are only meaningful once the user has started filling it in. */
export function cleanAddress(a: Address | null | undefined): Address | null {
  if (!a) return null
  const out = Object.fromEntries(Object.entries(a).map(([k, v]) => [k, typeof v === 'string' ? v.trim() || null : v])) as unknown as Address
  return out.line1 || out.city || out.state || out.pincode ? out : null
}
