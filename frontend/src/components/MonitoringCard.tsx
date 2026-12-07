import { useCallback, useEffect, useState } from 'react'
import { monitoring, type LoanEws } from '../lib/api'
import { when } from '../lib/format'
import { SEV } from '../pages/MonitoringPage'
import { Button, Card } from './ui'

/** Staff: early-warning signals for an approved / sanctioned loan (docs/15 §3). */
export function MonitoringCard({ appId }: { appId: string }) {
  const [r, setR] = useState<LoanEws | null>(null)
  const load = useCallback(() => monitoring.loan(appId).then(setR).catch(() => setR(null)), [appId])
  useEffect(() => { load() }, [load])
  if (!r || !r.monitored) return null
  return (
    <Card title="Early warnings" subtitle={`Compared with the data the decision used${r.bureau_checked_at ? ` · bureau checked ${when(r.bureau_checked_at)}` : ''}`}>
      <div className="space-y-3 text-sm">
        <p><span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${SEV[r.ews]}`}>{r.ews.toLowerCase()}</span> {r.signals.length === 0 && <span className="text-slate-600">No warning signs since the decision.</span>}</p>
        {r.signals.length > 0 && (
          <ul className="space-y-1">{r.signals.map((s) => (
            <li key={s.code}><span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${SEV[s.severity]}`}>{s.severity.toLowerCase()}</span> <span className="font-medium">{s.title}</span>
              <span className="text-xs text-slate-500"> · {Object.entries(s.detail).map(([k, v]) => `${k.replace(/_/g, ' ')} ${Array.isArray(v) ? v.join(', ') : String(v)}`).join(' · ')}</span></li>
          ))}</ul>
        )}
        {(r.alerts ?? []).length > 0 && <p className="text-xs text-slate-500">Alerts on this case: {(r.alerts ?? []).map((a) => `${a.code.toLowerCase()} (${a.status.toLowerCase()})`).join(', ')}</p>}
        <div className="flex flex-wrap gap-2 border-t border-slate-100 pt-2">
          <span className="text-xs text-slate-400">Development only:</span>
          <Button variant="ghost" onClick={() => monitoring.simulate(appId, 'SCORE_DROP').then(setR).then(load)}>Simulate a worse bureau refresh</Button>
          <Button variant="ghost" onClick={() => monitoring.simulate(appId, 'LOAN_STACKING').then(setR).then(load)}>Simulate loan stacking</Button>
        </div>
      </div>
    </Card>
  )
}
