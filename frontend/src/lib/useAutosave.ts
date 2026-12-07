import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError } from './api'

export type SaveState = 'idle' | 'saving' | 'saved' | 'error'
type Values = Record<string, unknown>

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null)

/**
 * Debounced section autosave.
 * - Sends only the fields that changed since the last successful save (PATCH semantics),
 *   so request size and server work are proportional to what the user edited.
 * - Never sends a field that fails client validation; that error is shown instead.
 * - Maps server 422 field errors back onto the inputs.
 */
export function useAutosave<T extends Values>(opts: {
  initial: T
  validate: (draft: T) => Record<string, string>
  save: (changes: Partial<T>) => Promise<unknown>
  delay?: number
  /** keys reset to '' after a successful save (write-only secrets such as PAN or Aadhaar) */
  clearAfterSave?: string[]
}) {
  const { initial, validate, save, delay = 800, clearAfterSave } = opts
  const [draft, setDraft] = useState<T>(initial)
  const saved = useRef<T>(initial)
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({})
  const [touched, setTouched] = useState<Set<string>>(new Set())
  const [state, setState] = useState<SaveState>('idle')
  const [savedAt, setSavedAt] = useState<string | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const localErrors = useMemo(() => validate(draft), [draft, validate])
  const draftRef = useRef(draft)
  draftRef.current = draft
  const errorsRef = useRef(localErrors)
  errorsRef.current = localErrors
  const saveRef = useRef(save)
  saveRef.current = save

  const set = useCallback(<K extends keyof T & string>(key: K, value: T[K]) => {
    setDraft((d) => ({ ...d, [key]: value }))
    setTouched((t) => (t.has(key) ? t : new Set(t).add(key)))
    setServerErrors((e) => {
      const next = Object.fromEntries(Object.entries(e).filter(([k]) => k !== key && !k.startsWith(`${key}/`)))
      return Object.keys(next).length === Object.keys(e).length ? e : next
    })
  }, [])

  const flush = useCallback(async () => {
    const d = draftRef.current
    const errs = errorsRef.current
    const blocked = (k: string) => Object.keys(errs).some((e) => e === k || e.startsWith(`${k}/`))
    const changes: Partial<T> = {}
    for (const k of Object.keys(d)) {
      if (!same(d[k], saved.current[k]) && !blocked(k)) (changes as Values)[k] = d[k] === '' ? null : d[k]
    }
    if (Object.keys(changes).length === 0) return
    setState('saving')
    try {
      await saveRef.current(changes)
      saved.current = { ...saved.current, ...changes }
      const cleared = (clearAfterSave ?? []).filter((k) => k in changes)
      if (cleared.length) {
        const blank = Object.fromEntries(cleared.map((k) => [k, '']))
        saved.current = { ...saved.current, ...blank }
        setDraft((d) => ({ ...d, ...Object.fromEntries(cleared.filter((k) => same(d[k], changes[k as keyof T])).map((k) => [k, ''])) }))
      }
      setState('saved')
      setSavedAt(new Date().toISOString())
      setFailure(null)
    } catch (e) {
      setState('error')
      if (e instanceof ApiError && e.code === 'version_conflict') window.dispatchEvent(new Event('nirnay:conflict'))
      if (e instanceof ApiError && e.errors.length) {
        setServerErrors((prev) => ({ ...prev, ...Object.fromEntries(e.errors.map((x) => [x.field || '_', x.message])) }))
        setFailure(e.errors.length === 1 && !e.errors[0].field ? e.errors[0].message : 'Some details need attention.')
      } else {
        setFailure(e instanceof Error ? e.message : 'Could not save.')
      }
    }
  }, [clearAfterSave])

  useEffect(() => {
    const t = setTimeout(flush, delay)
    return () => clearTimeout(t)
  }, [draft, delay, flush])

  // save pending edits when the section unmounts (e.g. user moves to the next step)
  useEffect(() => () => void flush(), [flush])

  const errors = useMemo(() => {
    const shown: Record<string, string> = {}
    for (const [k, v] of Object.entries(localErrors)) {
      const root = k.split('/')[0]
      if (touched.has(root)) shown[k] = v
    }
    return { ...shown, ...serverErrors }
  }, [localErrors, serverErrors, touched])

  const dirty = Object.keys(draft).some((k) => !same(draft[k], saved.current[k]))
  return { draft, set, errors, state, savedAt, failure, flush, dirty }
}
