import type { Role } from './types'

// Development identity (mirrors backend app/core/auth.py). Replaced by real login later.
export interface Session { userId: string; role: Role }

const KEY = 'nirnay.session'

export function getSession(): Session | null {
  try {
    const raw = localStorage.getItem(KEY)
    return raw ? (JSON.parse(raw) as Session) : null
  } catch {
    return null
  }
}

export function setSession(s: Session | null): void {
  if (s) localStorage.setItem(KEY, JSON.stringify(s))
  else localStorage.removeItem(KEY)
}

export const isStaff = (s: Session | null) => !!s && (s.role === 'underwriter' || s.role === 'credit_manager' || s.role === 'admin')
export const isValuer = (s: Session | null) => !!s && s.role === 'valuer'
export const homeFor = (s: Session | null) => (!s ? '/login' : isStaff(s) ? '/queue' : isValuer(s) ? '/valuer' : '/my')
