import { useState } from 'react'
import { Banner, Button, Card } from '../components/ui'
import { ApiError, reports, type ReportOut } from '../lib/api'

const NAMES: [string, string][] = [['decision-mis', 'Decision MIS'], ['sanction-register', 'Sanction register'], ['fraud-register', 'Confirmed-fraud register']]
const iso = (d: Date) => d.toISOString().slice(0, 10)

/** Registers and MIS for inspection (docs/14 §4). */
export default function ReportsPage() {
  const today = new Date()
  const [name, setName] = useState('decision-mis')
  const [from, setFrom] = useState(iso(new Date(today.getTime() - 30 * 86400_000)))
  const [to, setTo] = useState(iso(today))
  const [out, setOut] = useState<ReportOut | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const run = async () => {
    setBusy(true)
    setErr(null)
    try { setOut(await reports.run(name, from, to)) } catch (e) { setErr(e instanceof ApiError ? e.message : 'The report failed.') } finally { setBusy(false) }
  }
  const csv = async () => {
    const b = await reports.csv(name, from, to)
    const a = document.createElement('a')
    a.href = URL.createObjectURL(b)
    a.download = `${name}-${from}-${to}.csv`
    a.click()
    URL.revokeObjectURL(a.href)
  }
  const cols = out?.rows[0] ? Object.keys(out.rows[0]) : []
  const extras = out ? Object.entries(out).filter(([k, v]) => typeof v === 'object' && v && !Array.isArray(v) && !['rows'].includes(k)) : []
  return (
    <div className="space-y-6">
      <div><h1 className="text-2xl font-bold text-brand-900">Reports</h1><p className="text-slate-600">Registers and MIS for inspection and the credit committee.</p></div>
      <Card>
        <div className="flex flex-wrap items-end gap-3 text-sm">
          <label><span className="block font-medium text-slate-800">Report</span>
            <select className="mt-1 rounded-lg border border-slate-300 px-3 py-2" value={name} onChange={(e) => { setName(e.target.value); setOut(null) }}>
              {NAMES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select></label>
          <label><span className="block font-medium text-slate-800">From</span><input type="date" className="mt-1 rounded-lg border border-slate-300 px-3 py-2" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label><span className="block font-medium text-slate-800">To</span><input type="date" className="mt-1 rounded-lg border border-slate-300 px-3 py-2" value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <Button onClick={run} busy={busy}>Run</Button>
          {out && <Button variant="ghost" onClick={csv}>Download CSV</Button>}
        </div>
      </Card>
      {err && <Banner>{err}</Banner>}
      {out && (
        <Card title={`${NAMES.find(([k]) => k === name)?.[1]} · ${out.from} to ${out.to}`} subtitle={`${out.count} record(s)`}>
          {extras.length > 0 && (
            <div className="mb-4 grid gap-3 sm:grid-cols-3">
              {extras.map(([k, v]) => (
                <div key={k} className="rounded-lg border border-slate-200 p-2 text-xs"><p className="font-semibold text-slate-700">{k.replace(/_/g, ' ')}</p>
                  {Object.entries(v as Record<string, unknown>).map(([a, b]) => <p key={a} className="tabular-nums text-slate-600">{a}: {String(b)}</p>)}</div>
              ))}
            </div>
          )}
          {out.rows.length === 0 ? <p className="text-sm text-slate-600">No records in this range.</p> : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="text-slate-500"><tr>{cols.map((c) => <th key={c} className="py-1 pr-3 font-medium">{c.replace(/_/g, ' ')}</th>)}</tr></thead>
                <tbody>{out.rows.map((r, i) => <tr key={i} className="border-t border-slate-100">{cols.map((c) => <td key={c} className="max-w-xs truncate py-1 pr-3 tabular-nums">{r[c] == null ? '—' : String(r[c])}</td>)}</tr>)}</tbody>
              </table>
            </div>
          )}
        </Card>
      )}
    </div>
  )
}
