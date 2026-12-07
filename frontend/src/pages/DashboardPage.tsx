import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Button, Card, Spinner } from '../components/ui'
import { dashboard, type Dashboard } from '../lib/api'
import { inrPaise } from '../lib/format'

// Categorical slots 1–3 of the validated palette (dataviz skill; CVD ΔE 12.6, contrast WARN → direct labels + table view)
const SERIES = [
  { key: 'submitted', label: 'Submitted', color: '#257de0' },
  { key: 'approved', label: 'Approved', color: '#f47230' },
  { key: 'declined', label: 'Declined', color: '#00b894' },
] as const
const BAR = '#257de0'
const TEXT2 = '#666666'
const GRID = '#e5e7eb'

const crore = (paise: number) => paise >= 1e9 ? `₹${(paise / 1e9).toFixed(2)} Cr` : inrPaise(paise)

/** Management dashboard (docs/16): KPIs vs the previous period, funnel, daily flow, TAT, book. */
export default function DashboardPage() {
  const [days, setDays] = useState(30)
  const [d, setD] = useState<Dashboard | null>(null)
  useEffect(() => { setD(null); dashboard.get(days).then(setD).catch(() => undefined) }, [days])
  if (!d) return <Spinner />
  const k = d.kpis
  const live = d.live
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-brand-900">Dashboard</h1>
          <p className="text-slate-600">{d.period.from} to {d.period.to}, compared with {d.period.previous_from} to {d.period.previous_to}</p>
        </div>
        <div className="flex gap-2" role="group" aria-label="Period">
          {[7, 30, 90].map((n) => <Button key={n} variant={days === n ? 'secondary' : 'ghost'} onClick={() => setDays(n)}>{n} days</Button>)}
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi label="Applications submitted" value={String(k.submitted)} delta={d.deltas.submitted} sub={crore(k.submitted_amount ?? 0) + ' asked'} />
        <Kpi label="Approval rate" value={k.approval_rate_pct == null ? '—' : `${k.approval_rate_pct}%`} delta={d.deltas.approval_rate_pct} unit=" pts"
          sub={`${k.approved} approved · ${k.declined} declined · STP ${k.stp_share_pct ?? 0}%`} />
        <Kpi label="Sanctioned" value={String(k.sanctioned)} delta={d.deltas.sanctioned} sub={crore(k.sanctioned_amount ?? 0)} />
        <Kpi label="Decision time (median)" value={k.tat_p50_hours == null ? '—' : `${k.tat_p50_hours} h`} delta={d.deltas.tat_p50_hours} unit=" h" lowerIsBetter
          sub={`p90 ${k.tat_p90_hours ?? '—'} h · SLA met ${live.workbench.sla_met_pct ?? '—'}%`} />
        <Kpi label="Offer acceptance" value={k.offer_acceptance_pct == null ? '—' : `${k.offer_acceptance_pct}%`} delta={d.deltas.offer_acceptance_pct} unit=" pts"
          sub={`${k.counter_offers} counter-offers · ${k.cooling_off_exits} cooling-off exits`} />
        <Kpi label="Fraud confirmed" value={String(k.fraud_confirmed)} delta={d.deltas.fraud_confirmed} lowerIsBetter sub={`${k.red_alerts} red alerts raised`} />
        <Kpi label="Open cases" value={String(live.workbench.open)} sub={`${live.workbench.ready} ready to decide · ${live.workbench.overdue} overdue`} />
        <Kpi label="Book (approved + sanctioned)" value={crore(live.book.exposure)} sub={`${live.book.loans} loans · expected loss ${crore(live.book.expected_loss)}${live.book.el_bps != null ? ` (${live.book.el_bps} bps)` : ''}`} />
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Funnel" subtitle={d.note}>
          <HBars rows={d.funnel.map((f) => ({ label: f.label, value: f.count, note: f.step_pct == null ? '' : `${f.step_pct}% of previous step` }))} />
        </Card>
        <Card title="Daily flow" subtitle="Applications submitted and decisions taken per day">
          <LineChart data={d.series} />
        </Card>
        <Card title="Decision time" subtitle="Hours from submission to decision, per bucket">
          <HBars rows={k.tat_buckets.map((c, i) => ({ label: i === 0 ? `≤ ${d.tat_edges[0]} h` : i < d.tat_edges.length ? `${d.tat_edges[i - 1]}–${d.tat_edges[i]} h` : `> ${d.tat_edges[d.tat_edges.length - 1]} h`, value: c, note: '' }))
            .filter((r, i, all) => r.value > 0 || all.slice(i).some((x) => x.value > 0) && all.slice(0, i + 1).some((x) => x.value > 0))} empty="No decisions in this period." />
        </Card>
        <Card title="Book by risk grade" subtitle="Approved and sanctioned exposure">
          <HBars rows={Object.entries(live.book.grade_exposure).map(([g, v]) => ({ label: g, value: v, note: '' }))} format={crore} empty="No approved loans yet." />
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="By product">
          {d.products.length === 0 ? <p className="text-sm text-slate-600">No activity in this period.</p> : (
            <table className="w-full text-left text-sm tabular-nums">
              <thead className="text-xs text-slate-500"><tr><th className="py-1">Product</th><th>Submitted</th><th>Approved</th><th>Approved amount</th><th>Sanctioned</th></tr></thead>
              <tbody>{d.products.map((p) => <tr key={p.product} className="border-t border-slate-100"><td className="py-1">{p.product.replace('_', ' ').toLowerCase()}</td>
                <td>{p.submitted ?? 0}</td><td>{p.approved ?? 0}</td><td>{crore(p.approved_amount ?? 0)}</td><td>{p.sanctioned ?? 0}</td></tr>)}</tbody>
            </table>
          )}
        </Card>
        <Card title="Right now">
          <div className="space-y-2 text-sm">
            <p className="text-slate-700">{Object.entries(live.status_counts).filter(([, n]) => n > 0).map(([s, n]) => `${s.replace('_', ' ').toLowerCase()} ${n}`).join(' · ') || 'No applications.'}</p>
            <p className="text-slate-700">Active alerts: <Link className="font-semibold text-brand-700" to="/monitoring">{live.alerts.RED ?? 0} red, {live.alerts.AMBER ?? 0} amber</Link></p>
            <p className="text-slate-700">Workbench: <Link className="font-semibold text-brand-700" to="/queue">{live.workbench.open} open, {live.workbench.overdue} overdue</Link></p>
          </div>
        </Card>
      </div>
    </div>
  )
}

function Kpi({ label, value, sub, delta, unit = '', lowerIsBetter = false }: { label: string; value: string; sub?: string; delta?: number | null; unit?: string; lowerIsBetter?: boolean }) {
  const good = delta == null || delta === 0 ? null : (delta > 0) !== lowerIsBetter
  return (
    <div className="rounded-xl border border-brand-200 bg-white p-4 shadow-sm">
      <p className="text-xs text-slate-600">{label}</p>
      <p className="mt-1 text-2xl font-bold tabular-nums text-slate-900">{value}</p>
      {delta != null && (
        <p className={`text-xs font-medium ${good == null ? 'text-slate-500' : good ? 'text-emerald-700' : 'text-red-700'}`}>
          {delta > 0 ? '▲' : delta < 0 ? '▼' : '■'} {delta > 0 ? '+' : ''}{delta}{unit} vs previous period
        </p>
      )}
      {sub && <p className="mt-0.5 text-xs text-slate-500">{sub}</p>}
    </div>
  )
}

/** Single-hue horizontal bars, value labels, hover tooltip. Rows are categories (no colour encoding). */
function HBars({ rows, format = (n: number) => n.toLocaleString('en-IN'), empty = 'No data.' }: { rows: { label: string; value: number; note: string }[]; format?: (n: number) => string; empty?: string }) {
  const [hover, setHover] = useState<number | null>(null)
  const max = Math.max(1, ...rows.map((r) => r.value))
  if (rows.length === 0 || rows.every((r) => r.value === 0)) return <p className="text-sm text-slate-600">{empty}</p>
  return (
    <ul className="space-y-1.5">
      {rows.map((r, i) => (
        <li key={r.label} className="flex items-center gap-2 text-xs" onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
          <span className="w-28 shrink-0 text-slate-700">{r.label}</span>
          <div className="relative h-5 flex-1">
            <div className="absolute inset-y-0 left-0 rounded-r" style={{ width: `${Math.max(r.value ? 1 : 0, (100 * r.value) / max)}%`, background: BAR, opacity: hover === null || hover === i ? 1 : 0.55 }} />
          </div>
          <span className="w-32 shrink-0 tabular-nums text-slate-900">{format(r.value)}{r.note && <span className="block text-[10px] text-slate-500">{r.note}</span>}</span>
        </li>
      ))}
    </ul>
  )
}

/** Three-series line chart: 2px lines, recessive grid, one y-axis, legend + direct end labels, crosshair tooltip, table view. */
function LineChart({ data }: { data: Dashboard['series'] }) {
  const [hover, setHover] = useState<number | null>(null)
  const [table, setTable] = useState(false)
  const ref = useRef<SVGSVGElement>(null)
  const W = 560, H = 220, L = 32, R = 72, T = 12, B = 24
  const max = useMemo(() => Math.max(1, ...data.flatMap((d) => SERIES.map((s) => d[s.key]))), [data])
  const yMax = Math.ceil(max / 4) * 4 || 4
  const x = (i: number) => L + (data.length <= 1 ? 0 : (i * (W - L - R)) / (data.length - 1))
  const y = (v: number) => T + (H - T - B) * (1 - v / yMax)
  const ticks = [0, yMax / 4, yMax / 2, (3 * yMax) / 4, yMax]
  const onMove = (e: React.MouseEvent) => {
    const r = ref.current!.getBoundingClientRect()
    const px = ((e.clientX - r.left) / r.width) * W
    setHover(Math.max(0, Math.min(data.length - 1, Math.round(((px - L) / (W - L - R)) * (data.length - 1)))))
  }
  const last = data.length - 1
  // direct end labels, nudged apart so they never overlap (sort by y, enforce 12px spacing)
  const endLabels = SERIES.map((s) => ({ key: s.key, text: `${s.label} ${data[last]?.[s.key] ?? 0}`, y: y(data[last]?.[s.key] ?? 0) }))
    .sort((a, b) => a.y - b.y)
  for (let i = 1; i < endLabels.length; i++) endLabels[i].y = Math.max(endLabels[i].y, endLabels[i - 1].y + 12)
  const overflow = endLabels.length ? endLabels[endLabels.length - 1].y - (H - B) : 0
  if (overflow > 0) endLabels.forEach((l) => { l.y -= overflow })
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-4 text-xs text-slate-700" aria-label="Legend">
        {SERIES.map((s) => <span key={s.key} className="flex items-center gap-1.5"><span className="inline-block h-0.5 w-4 rounded" style={{ background: s.color }} />{s.label}</span>)}
        <button className="ml-auto font-medium text-brand-700" onClick={() => setTable(!table)}>{table ? 'Show chart' : 'Show table'}</button>
      </div>
      {table ? (
        <div className="max-h-56 overflow-auto">
          <table className="w-full text-right text-xs tabular-nums"><thead className="sticky top-0 bg-white text-slate-500"><tr><th className="text-left">Day</th>{SERIES.map((s) => <th key={s.key}>{s.label}</th>)}<th>Sanctioned</th></tr></thead>
            <tbody>{data.map((d) => <tr key={d.day} className="border-t border-slate-100"><td className="text-left">{d.day}</td>{SERIES.map((s) => <td key={s.key}>{d[s.key]}</td>)}<td>{d.sanctioned}</td></tr>)}</tbody></table>
        </div>
      ) : (
        <div className="relative">
          <svg ref={ref} viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Daily applications and decisions" onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
            {ticks.map((t) => (
              <g key={t}><line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke={GRID} strokeWidth={1} />
                <text x={L - 6} y={y(t) + 3} textAnchor="end" fontSize={10} fill={TEXT2}>{Number.isInteger(t) ? t : t.toFixed(1)}</text></g>
            ))}
            {[0, Math.floor(last / 2), last].filter((v, i, a) => a.indexOf(v) === i).map((i) => (
              <text key={i} x={x(i)} y={H - 6} textAnchor={i === 0 ? 'start' : i === last ? 'end' : 'middle'} fontSize={10} fill={TEXT2}>{data[i]?.day.slice(5)}</text>
            ))}
            {SERIES.map((s) => (
              <polyline key={s.key} fill="none" stroke={s.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round"
                points={data.map((d, i) => `${x(i)},${y(d[s.key])}`).join(' ')} />
            ))}
            {endLabels.map((l) => <text key={l.key} x={W - R + 6} y={l.y + 3} fontSize={10} fill="#191919">{l.text}</text>)}
            {hover !== null && (
              <g>
                <line x1={x(hover)} x2={x(hover)} y1={T} y2={H - B} stroke="#9ca3af" strokeWidth={1} />
                {SERIES.map((s) => <circle key={s.key} cx={x(hover)} cy={y(data[hover][s.key])} r={4} fill={s.color} stroke="#ffffff" strokeWidth={2} />)}
              </g>
            )}
          </svg>
          {hover !== null && (
            <div className="pointer-events-none absolute top-0 rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs shadow"
              style={x(hover) / W > 0.55 ? { right: `${100 - (100 * x(hover)) / W + 2}%` } : { left: `${(100 * x(hover)) / W + 2}%` }}>
              <p className="font-semibold text-slate-900">{data[hover].day}</p>
              {SERIES.map((s) => <p key={s.key} className="text-slate-700"><span className="mr-1 inline-block h-2 w-2 rounded-full" style={{ background: s.color }} />{s.label}: {data[hover][s.key]}</p>)}
              <p className="text-slate-700">Sanctioned: {data[hover].sanctioned}</p>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
