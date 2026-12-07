import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, docs } from '../lib/api'
import type { Application, ChecklistProgressItem, DocSummary, DocumentsProgress } from '../lib/types'
import { DocumentViewer } from './DocumentViewer'
import { Banner, Button, Card } from './ui'

const ITEM_STYLE: Record<string, [string, string]> = {
  PENDING: ['To upload', 'bg-slate-100 text-slate-700'],
  PROCESSING: ['Checking…', 'bg-brand-100 text-brand-700'],
  VERIFIED: ['Verified', 'bg-emerald-100 text-emerald-800'],
  NEEDS_REVIEW: ['Please review', 'bg-amber-100 text-amber-800'],
  ACTION_NEEDED: ['Upload again', 'bg-red-100 text-red-800'],
  INCOMPLETE: ['More needed', 'bg-amber-100 text-amber-800'],
}
const DOC_STYLE: Record<string, [string, string]> = {
  QUEUED: ['Waiting', 'text-slate-600'], PROCESSING: ['Reading…', 'text-brand-700'], VERIFIED: ['✓ Verified', 'text-emerald-700'],
  NEEDS_REVIEW: ['! Review', 'text-amber-700'], REJECTED: ['✕ Not accepted', 'text-red-700'], FAILED: ['✕ Failed', 'text-red-700'],
}
const MAX_MB = 15

export function DocumentsPanel({ app, canUpload, staff }: { app: Application; canUpload: boolean; staff: boolean }) {
  const [progress, setProgress] = useState<DocumentsProgress | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const etag = useRef<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      const r = await docs.progress(app.id, etag.current)
      if (r) {
        etag.current = r.etag
        setProgress(r.body)
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load documents.')
    }
  }, [app.id])

  // Poll while anything is being checked: one cheap request that usually returns 304.
  const busy = progress?.items.some((i) => i.documents.some((d) => d.status === 'QUEUED' || d.status === 'PROCESSING'))
  useEffect(() => {
    refresh()
  }, [refresh])
  useEffect(() => {
    if (!busy) return
    const t = setInterval(refresh, 1500)
    return () => clearInterval(t)
  }, [busy, refresh])

  if (error) return <Banner>{error}</Banner>
  if (!progress) return null
  const groups = new Map<string, ChecklistProgressItem[]>()
  for (const item of progress.items) {
    const k = item.applicant_name ?? 'Property and loan'
    groups.set(k, [...(groups.get(k) ?? []), item])
  }
  const pct = progress.total ? Math.round((progress.verified / progress.total) * 100) : 0

  return (
    <Card title="Documents" subtitle={canUpload ? 'Upload each document below. We read and check them automatically in a few seconds.' : undefined}
      actions={<span className="text-sm font-semibold text-brand-700">{progress.verified} of {progress.total} verified</span>}>
      <div className="mb-5 h-2 rounded-full bg-brand-100" aria-hidden><div className="h-2 rounded-full bg-emerald-500 transition-all" style={{ width: `${pct}%` }} /></div>
      <div className="space-y-6">
        {[...groups.entries()].map(([who, items]) => (
          <section key={who}>
            <h3 className="mb-2 font-semibold text-brand-900">{who}</h3>
            <ul className="space-y-2">
              {items.map((item) => (
                <ChecklistRow key={item.code + (item.applicant_id ?? '')} app={app} item={item} canUpload={canUpload}
                  onChanged={refresh} onOpen={setOpen} />
              ))}
            </ul>
          </section>
        ))}
      </div>
      {open && <DocumentViewer docId={open} staff={staff} canEdit={canUpload} onClose={() => { setOpen(null); refresh() }} />}
    </Card>
  )
}

function ChecklistRow({ app, item, canUpload, onChanged, onOpen }: {
  app: Application; item: ChecklistProgressItem; canUpload: boolean; onChanged: () => void; onOpen: (id: string) => void
}) {
  const input = useRef<HTMLInputElement>(null)
  const [uploads, setUploads] = useState<{ name: string; pct: number }[]>([])
  const [error, setError] = useState<string | null>(null)
  const [needPassword, setNeedPassword] = useState<{ file: File; message: string } | null>(null)
  const [password, setPassword] = useState('')
  const [label, style] = ITEM_STYLE[item.status] ?? [item.status, '']
  const many = item.required_count > 1

  const send = async (file: File, pw?: string) => {
    if (file.size > MAX_MB * 1024 * 1024) {
      setError(`${file.name} is larger than ${MAX_MB} MB.`)
      return
    }
    setUploads((u) => [...u, { name: file.name, pct: 0 }])
    try {
      await docs.upload(app.id, {
        code: item.code, applicantId: item.applicant_id, file, password: pw,
        onProgress: (pct) => setUploads((u) => u.map((x) => (x.name === file.name ? { ...x, pct } : x))),
      })
      setNeedPassword(null)
      setPassword('')
    } catch (e) {
      if (e instanceof ApiError && (e.body.reason === 'password_required' || e.body.reason === 'wrong_password')) {
        setNeedPassword({ file, message: e.message })
      } else {
        setError(e instanceof ApiError ? e.message : 'Upload failed.')
      }
    } finally {
      setUploads((u) => u.filter((x) => x.name !== file.name))
      onChanged()
    }
  }

  const onFiles = async (files: FileList | null) => {
    setError(null)
    for (const f of Array.from(files ?? [])) await send(f)
    if (input.current) input.current.value = ''
  }

  return (
    <li className="rounded-xl border border-brand-100 p-3"
      onDragOver={(e) => canUpload && e.preventDefault()} onDrop={(e) => { if (canUpload) { e.preventDefault(); onFiles(e.dataTransfer.files) } }}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-slate-900">{item.label}
            {many && <span className="ml-2 text-xs font-normal text-slate-500">{item.received_count} of {item.required_count}{item.periods.length ? ` (${item.periods.join(', ')})` : ''}</span>}
          </p>
          <p className="text-xs text-slate-600">{item.why}{item.accepts.length > 0 && ` Any one of: ${item.accepts.join(', ')}.`}</p>
        </div>
        <div className="flex items-center gap-2">
          <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${style}`}>{label}</span>
          {canUpload && (
            <>
              <input ref={input} type="file" className="hidden" accept="application/pdf,image/jpeg,image/png" multiple={many}
                onChange={(e) => onFiles(e.target.files)} aria-label={`Upload ${item.label}`} />
              <Button variant="secondary" onClick={() => input.current?.click()}>{item.documents.length ? 'Add file' : 'Upload'}</Button>
            </>
          )}
        </div>
      </div>

      {uploads.map((u) => (
        <div key={u.name} className="mt-2">
          <p className="text-xs text-slate-600">Uploading {u.name}… {u.pct}%</p>
          <div className="h-1.5 rounded-full bg-brand-100"><div className="h-1.5 rounded-full bg-brand-500" style={{ width: `${u.pct}%` }} /></div>
        </div>
      ))}
      {error && <p role="alert" className="mt-2 text-sm text-red-700">{error}</p>}
      {needPassword && (
        <form className="mt-3 flex flex-wrap items-end gap-2 rounded-lg bg-amber-50 p-3" onSubmit={(e) => { e.preventDefault(); send(needPassword.file, password) }}>
          <label className="flex-1 text-sm">
            <span className="mb-1 block text-amber-900">{needPassword.message}</span>
            <input type="password" autoComplete="off" className="w-full rounded-lg border border-amber-300 px-3 py-2" value={password}
              onChange={(e) => setPassword(e.target.value)} placeholder="PDF password" />
          </label>
          <Button type="submit" disabled={!password}>Unlock and upload</Button>
          <Button variant="ghost" onClick={() => setNeedPassword(null)}>Cancel</Button>
        </form>
      )}

      {item.documents.length > 0 && (
        <ul className="mt-2 space-y-1">
          {item.documents.map((d) => <DocLine key={d.id} d={d} onOpen={onOpen} />)}
        </ul>
      )}
    </li>
  )
}

function DocLine({ d, onOpen }: { d: DocSummary; onOpen: (id: string) => void }) {
  const [label, color] = DOC_STYLE[d.status] ?? [d.status, '']
  const done = d.status !== 'QUEUED' && d.status !== 'PROCESSING'
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-brand-50/60 px-3 py-2 text-sm">
      <span className="min-w-0 flex-1 truncate text-slate-800" title={d.original_name}>{d.original_name}</span>
      <span className={`font-semibold ${color}`}>
        {!done && <span className="mr-1 inline-block h-3 w-3 animate-spin rounded-full border-2 border-current border-r-transparent align-[-2px]" aria-hidden />}
        {label}
      </span>
      {d.message && done && <span className="w-full text-xs text-slate-600">{d.message}</span>}
      {done && d.status !== 'FAILED' && <button className="text-xs font-semibold text-brand-700 underline" onClick={() => onOpen(d.id)}>View details</button>}
    </li>
  )
}
