import { useCallback, useEffect, useState } from 'react'
import { risk, type Risk, type RiskHistory, type RiskModelCard } from '../lib/api'
import { inrPaise, when } from '../lib/format'
import { Banner, Button, Card, KeyValue } from './ui'

const GRADE_STYLE: Record<string, string> = {
  A1: 'bg-emerald-600', A2: 'bg-emerald-500', B1: 'bg-lime-600', B2: 'bg-lime-500',
  C1: 'bg-amber-500', C2: 'bg-orange-500', D: 'bg-red-600', E: 'bg-red-800',
}
const TRIGGER: Record<string, string> = {
  on_demand: 'first assessment', 'data.aa_fetched': 'bank statement received', 'data.bureau_pulled': 'credit report pulled',
  'data.gst_fetched': 'GST returns received', 'data.tax_fetched': 'tax records received', 'document.processed': 'document checked',
  'document.corrected': 'document corrected', 'data.consent_revoked': 'consent withdrawn', 'property.valued': 'property valued',
  'model.changed': 'risk model updated', 'inputs.changed': 'application details changed',
}
const pct = (x: number, d = 2) => `${(x * 100).toFixed(d)}%`

/** Staff only: PD scorecard, LGD, expected loss, reason codes and the model card (docs/07). */
export function RiskCard({ appId }: { appId: string }) {
  const [r, setR] = useState<Risk | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [showCard, setShowCard] = useState(false)
  const [card, setCard] = useState<RiskModelCard | null>(null)
  const [hist, setHist] = useState<RiskHistory[] | null>(null)

  const load = useCallback(() => risk.get(appId).then((x) => { setR(x); setError(null) }).catch(() => setError('Risk could not be assessed right now.')), [appId])
  useEffect(() => {
    load()
    const id = window.setInterval(load, 8000) // re-scores itself when bureau, bank or valuation data arrive
    return () => window.clearInterval(id)
  }, [load])

  if (error) return <Card title="Credit risk"><Banner>{error}</Banner></Card>
  if (!r) return null
  const maxTotal = r.lines.reduce((s, l) => s + l.max_points, 0)
  const l = r.lgd

  return (
    <Card title="Credit risk" subtitle={`Scorecard PD, collateral LGD and expected loss · ${r.model.version} · updated ${when(r.created_at)} (${TRIGGER[r.trigger] ?? r.trigger})`}>
      <div className="space-y-5">
        <div className="flex flex-wrap items-center gap-4">
          <div className={`flex h-16 w-16 flex-col items-center justify-center rounded-xl text-white ${GRADE_STYLE[r.grade] ?? 'bg-slate-600'}`}>
            <span className="text-2xl font-bold leading-none">{r.grade}</span>
            <span className="text-[10px] uppercase tracking-wide">grade</span>
          </div>
          <div className="grid flex-1 gap-3 sm:grid-cols-4">
            <Stat label="Risk score" value={String(r.score)} sub={`${r.grade_label} risk${r.points_to_next_grade ? ` · ${r.points_to_next_grade} pts to next grade` : ''}`} />
            <Stat label="Probability of default" value={pct(r.pd)} sub="90+ days past due within 12 months" />
            <Stat label="Loss given default" value={`${l.lgd}%`} sub={l.floored ? 'at the 10% floor' : `sale loss ${l.lgd_sale}% before cures`} />
            <Stat label="Expected loss" value={inrPaise(r.el)} sub={`${r.el_bps} bps of ${inrPaise(r.ead)} exposure`} />
          </div>
        </div>

        {r.missing.length > 0 && (
          <Banner kind="info">Not yet available: {r.lines.filter((x) => x.missing).map((x) => x.label.toLowerCase()).join(', ')}. These are scored with their own “missing” points and the score updates when the data arrives.</Banner>
        )}

        {r.reasons.length > 0 && (
          <section>
            <h3 className="font-semibold text-brand-900">Main reasons the risk is not lower</h3>
            <ol className="mt-1 list-decimal space-y-0.5 pl-5 text-sm text-slate-700">
              {r.reasons.map((x) => <li key={x.key}>{x.message} <span className="text-xs text-slate-500">(−{x.points_lost} pts)</span></li>)}
            </ol>
          </section>
        )}

        <section>
          <h3 className="font-semibold text-brand-900">Scorecard <span className="text-sm font-normal text-slate-600">{r.score} of {maxTotal} possible points</span></h3>
          <div className="mt-1 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-slate-500">
                <tr><th className="py-1 pr-3 font-medium">Characteristic</th><th className="pr-3 font-medium">Value</th><th className="pr-3 font-medium">Band</th><th className="pr-3 font-medium">Points</th><th className="w-40 font-medium" /></tr>
              </thead>
              <tbody>
                {r.lines.map((x) => (
                  <tr key={x.key} className="border-t border-slate-100">
                    <td className="py-1 pr-3 text-slate-900">{x.label}</td>
                    <td className="pr-3 tabular-nums text-slate-700">{x.display}</td>
                    <td className="pr-3 text-slate-600">{x.bin_label}</td>
                    <td className="pr-3 tabular-nums font-semibold">{x.points}<span className="font-normal text-slate-500"> / {x.max_points}</span></td>
                    <td>
                      <div className="h-2 w-40 rounded bg-slate-100">
                        <div className={`h-2 rounded ${x.lost === 0 ? 'bg-emerald-500' : x.lost > 30 ? 'bg-red-500' : 'bg-amber-500'}`} style={{ width: `${Math.max(4, (x.points / x.max_points) * 100)}%` }} />
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section>
          <h3 className="font-semibold text-brand-900">Loss given default</h3>
          <KeyValue items={[
            ['Exposure at default', inrPaise(r.ead)],
            ['Claim at default (with 6 months interest)', inrPaise(l.claim)],
            ['Collateral distress value', inrPaise(l.distress)],
            ['Downturn LTV', l.downturn_ltv ? `${l.downturn_ltv}%` : '—'],
            ['Recovery, present value', inrPaise(l.recovery_pv)],
            ['LGD', `${l.lgd}%`],
          ]} />
          <p className="mt-1 text-xs text-slate-500">
            Basis: {l.basis}. Recovery costs {l.assumptions.recovery_costs}%, {l.assumptions.recovery_years} years to recover, discounted at {l.assumptions.discount_rate}%;
            {' '}{l.assumptions.cure_rate}% of defaults cure ({l.assumptions.cure_loss}% loss); floor {l.assumptions.floor}%.
          </p>
        </section>

        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" onClick={() => { setShowCard(!showCard); if (!card) risk.model().then(setCard).catch(() => undefined) }}>
            {showCard ? 'Hide' : 'Show'} model card
          </Button>
          <Button variant="ghost" onClick={() => (hist ? setHist(null) : risk.history(appId).then(setHist).catch(() => setHist([])))}>
            {hist ? 'Hide' : 'Show'} risk history
          </Button>
        </div>

        {hist && (
          <ul className="space-y-1 text-sm text-slate-700">
            {hist.map((h) => (
              <li key={h.id} className="tabular-nums">{when(h.created_at)} · {TRIGGER[h.trigger] ?? h.trigger} · grade <strong>{h.grade}</strong> · score {h.score} · PD {pct(h.pd)} · LGD {h.lgd}% · EL {inrPaise(h.el)}</li>
            ))}
          </ul>
        )}

        {showCard && card && <ModelCard card={card} />}
        <p className="text-xs text-slate-500">Hold-out Gini {r.model.gini.toFixed(2)}, KS {r.model.ks.toFixed(2)}. Staff only — the borrower never sees the score; decision letters carry the reasons.</p>
      </div>
    </Card>
  )
}

function ModelCard({ card }: { card: RiskModelCard }) {
  const m = card.metrics
  return (
    <section className="space-y-3 rounded-lg border border-slate-200 p-3">
      <div>
        <h3 className="font-semibold text-brand-900">Model card · {card.version}</h3>
        <p className="text-xs text-slate-600">{card.kind}; target: {card.target}. Trained on {card.sample.train.toLocaleString('en-IN')} loans, validated on {card.sample.test.toLocaleString('en-IN')} held out ({card.sample.source}).</p>
      </div>
      <div className="grid gap-3 sm:grid-cols-4">
        <Stat label="Gini" value={m.gini.toFixed(3)} sub={`AUC ${m.auc.toFixed(3)}`} />
        <Stat label="KS" value={m.ks.toFixed(3)} />
        <Stat label="Mean PD vs observed" value={`${pct(m.mean_pd_test)} / ${pct(m.observed_test)}`} sub="hold-out" />
        <Stat label="Brier score" value={m.brier.toFixed(4)} />
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <div>
          <p className="text-xs font-medium text-slate-600">Calibration by decile (predicted vs observed default rate)</p>
          <table className="mt-1 w-full text-xs tabular-nums">
            <tbody>
              {m.deciles.map((d, i) => (
                <tr key={i} className="border-t border-slate-100"><td className="py-0.5 pr-2 text-slate-500">D{i + 1}</td><td className="pr-2">{pct(d.predicted)}</td><td>{pct(d.observed)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
        <div>
          <p className="text-xs font-medium text-slate-600">Master scale</p>
          <table className="mt-1 w-full text-xs tabular-nums">
            <tbody>
              {card.grades.map((g) => (
                <tr key={g.grade} className="border-t border-slate-100"><td className="py-0.5 pr-2 font-semibold">{g.grade}</td><td className="pr-2">{g.label}</td><td>{pct(g.pd_from)} – {pct(g.pd_to)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div>
        <p className="text-xs font-medium text-slate-600">Characteristics (information value, points by band)</p>
        <ul className="mt-1 space-y-1 text-xs text-slate-700">
          {card.characteristics.map((c) => (
            <li key={c.key}><strong>{c.label}</strong> · IV {c.iv.toFixed(2)} · {c.bins.map((b) => `${b.label} ${b.points}`).join(' · ')}</li>
          ))}
        </ul>
      </div>
    </section>
  )
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-lg border border-brand-100 bg-brand-50/40 p-3">
      <p className="text-xs text-slate-600">{label}</p>
      <p className="text-base font-semibold tabular-nums text-slate-900">{value}</p>
      {sub && <p className="text-xs text-slate-500">{sub}</p>}
    </div>
  )
}
