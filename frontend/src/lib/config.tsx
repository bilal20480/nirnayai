import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { api } from './api'
import type { FormConfig, Option } from './types'

const Ctx = createContext<FormConfig | null>(null)

export function ConfigProvider({ children }: { children: ReactNode }) {
  const [cfg, setCfg] = useState<FormConfig | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api.formConfig().then(setCfg).catch((e) => setError(e.message))
  }, [])
  if (error) return <p className="p-8 text-red-700">Could not load the form: {error}</p>
  if (!cfg) return <p className="p-8 text-slate-500">Loading…</p>
  return <Ctx.Provider value={cfg}>{children}</Ctx.Provider>
}

export function useConfig(): FormConfig {
  const c = useContext(Ctx)
  if (!c) throw new Error('useConfig outside ConfigProvider')
  return c
}

export function labelOf(options: Option[] | undefined, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  return options?.find((o) => o.value === value)?.label ?? String(value)
}

export function useLabels() {
  const cfg = useConfig()
  const product = (v: string) => cfg.products.find((p) => p.value === v)?.label ?? v
  const purpose = (v: string) => {
    for (const p of cfg.products) {
      const hit = p.purposes.find((x) => x.value === v)
      if (hit) return hit.label
    }
    return v
  }
  const e = (name: string, v: unknown) => labelOf(cfg.enums[name], v)
  return { product, purpose, e }
}
