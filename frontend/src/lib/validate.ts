// Client-side mirrors of backend/app/intake/validators.py, so mistakes show instantly and
// invalid values are never sent. The server re-validates everything.

const PAN = /^[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z]$/
export function pan(v: string): string | null {
  const s = v.replace(/\s+/g, '').toUpperCase()
  if (!PAN.test(s)) return 'PAN must look like ABCDE1234F (5 letters, 4 digits, 1 letter).'
  if (s[3] !== 'P') return "Enter the applicant's personal PAN (4th letter 'P')."
  return null
}

const D = [
  [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
  [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
  [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
  [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
const P = [
  [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
  [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
  [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
export function verhoeff(digits: string): boolean {
  let c = 0
  const r = digits.split('').reverse()
  for (let i = 0; i < r.length; i++) c = D[c][P[i % 8][Number(r[i])]]
  return c === 0
}
export function aadhaar(v: string): string | null {
  const s = v.replace(/[\s-]+/g, '')
  if (!/^[2-9][0-9]{11}$/.test(s)) return 'Aadhaar must be 12 digits and cannot start with 0 or 1.'
  if (!verhoeff(s)) return 'This Aadhaar number is not valid. Please check for a typing mistake.'
  return null
}

export function mobile(v: string): string | null {
  let s = v.replace(/[\s-]+/g, '')
  if (s.startsWith('+91')) s = s.slice(3)
  else if (s.length === 11 && s.startsWith('0')) s = s.slice(1)
  return /^[6-9][0-9]{9}$/.test(s) ? null : 'Enter a 10-digit mobile number starting with 6, 7, 8 or 9.'
}

export const pincode = (v: string) => (/^[1-9][0-9]{5}$/.test(v.replace(/\s+/g, '')) ? null : 'PIN code must be 6 digits and cannot start with 0.')
export const ifsc = (v: string) => (/^[A-Z]{4}0[A-Z0-9]{6}$/.test(v.trim().toUpperCase()) ? null : 'IFSC must be 11 characters like HDFC0001234.')
export const email = (v: string) => (/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(v.trim()) ? null : 'Enter a valid email address.')
export const name = (v: string) =>
  /^[A-Za-z][A-Za-z .'-]{0,99}$/.test(v.replace(/\s+/g, ' ').trim()) ? null : 'Use letters, spaces, dots, apostrophes or hyphens only.'

const B36 = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'
export function gstin(v: string): string | null {
  const g = v.trim().toUpperCase()
  if (!/^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/.test(g)) return 'GSTIN must be 15 characters like 27ABCDE1234F1Z5.'
  let total = 0
  for (let i = 0; i < 14; i++) {
    const product = B36.indexOf(g[i]) * (i % 2 ? 2 : 1)
    total += Math.floor(product / 36) + (product % 36)
  }
  return B36[(36 - (total % 36)) % 36] === g[14] ? null : 'This GSTIN is not valid. Please check for a typing mistake.'
}

export const money = (v: string) => (/^\d{1,12}(\.\d{1,2})?$/.test(v) ? null : 'Enter an amount in rupees, e.g. 2500000.')

export function intRange(v: unknown, min: number, max: number, what = 'value'): string | null {
  const n = Number(v)
  return Number.isInteger(n) && n >= min && n <= max ? null : `Enter a whole ${what} between ${min} and ${max}.`
}

export function address(a: Record<string, unknown> | null | undefined): Record<string, string> {
  const e: Record<string, string> = {}
  if (!a) return e
  if (!a.line1 || String(a.line1).trim().length < 3) e.line1 = 'Enter the house / flat and street.'
  if (!a.city || String(a.city).trim().length < 2) e.city = 'Enter the city.'
  if (!a.state) e.state = 'Choose the state.'
  const pin = pincode(String(a.pincode ?? ''))
  if (pin) e.pincode = pin
  return e
}
