/** ₹ with Indian digit grouping: 2500000 -> ₹25,00,000 */
export function inr(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const n = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(n)) return '—'
  return '₹' + n.toLocaleString('en-IN', { maximumFractionDigits: 2 })
}
/** Rounded to whole rupees: precheck figures are estimates, paise would be false precision. */
export const inrPaise = (paise: number | null | undefined) => (paise === null || paise === undefined ? '—' : inr(Math.round(paise / 100)))

/** 2500000 -> "25 lakh", 12000000 -> "1.2 crore" (helper text under amount inputs) */
export function inWords(value: string | null | undefined): string {
  const n = Number(value)
  if (!value || !Number.isFinite(n) || n <= 0) return ''
  if (n >= 1e7) return `${+(n / 1e7).toFixed(2)} crore`
  if (n >= 1e5) return `${+(n / 1e5).toFixed(2)} lakh`
  if (n >= 1e3) return `${+(n / 1e3).toFixed(1)} thousand`
  return ''
}

export function months(n: number | null | undefined): string {
  if (!n) return '—'
  const y = Math.floor(n / 12)
  const m = n % 12
  return [y ? `${y} yr` : '', m ? `${m} mo` : ''].filter(Boolean).join(' ')
}

export function when(iso: string | null | undefined): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' })
}

export function ago(iso: string): string {
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 5) return 'just now'
  if (s < 60) return `${s}s ago`
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  return when(iso)
}

export const STATUS_LABEL: Record<string, string> = {
  DRAFT: 'Draft', SUBMITTED: 'Submitted', IN_PROCESSING: 'In processing', WITHDRAWN: 'Withdrawn', EXPIRED: 'Expired', ON_HOLD: 'On hold', APPROVED: 'Approved', DECLINED: 'Declined', SANCTIONED: 'Sanctioned',
}
export const OUTCOME_LABEL: Record<string, string> = {
  LIKELY_ELIGIBLE: 'Likely eligible', NEEDS_REVIEW: 'Needs review', LIKELY_INELIGIBLE: 'Unlikely as entered',
}
