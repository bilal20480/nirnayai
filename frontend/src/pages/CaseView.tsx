import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { DataPanel } from '../components/DataPanel'
import { DocumentsPanel } from '../components/DocumentsPanel'
import { EligibilityCard } from '../components/EligibilityCard'
import { PropertyPanel } from '../components/PropertyPanel'
import { RiskCard } from '../components/RiskCard'
import { FraudPanel } from '../components/FraudPanel'
import { RulesCard } from '../components/RulesCard'
import { DecisionPanel } from '../components/DecisionPanel'
import { OfferPanel } from '../components/OfferPanel'
import { SanctionPanel } from '../components/SanctionPanel'
import { MonitoringCard } from '../components/MonitoringCard'
import { TasksPanel, TimelinePanel, WorkbenchBar } from '../components/WorkbenchPanels'
import { KycPanel } from '../components/KycPanel'
import { PrecheckCard } from '../components/PrecheckCard'
import { Banner, Button, Card, KeyValue, StatusBadge } from '../components/ui'
import { api, ApiError } from '../lib/api'
import { useLabels } from '../lib/config'
import { inr, months, STATUS_LABEL, when } from '../lib/format'
import { getSession, isStaff } from '../lib/session'
import type { Application, HistoryEntry } from '../lib/types'
import { applicantTitle } from './steps/ApplicantsStep'

export default function CaseView({ app, onApp }: { app: Application; onApp: (a: Application) => void }) {
  const L = useLabels()
  const staff = isStaff(getSession())
  const [history, setHistory] = useState<HistoryEntry[]>([])
  const [action, setAction] = useState<'withdraw' | 'handoff' | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.history(app.id).then(setHistory).catch(() => setHistory([]))
  }, [app.id, app.version])

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      onApp(action === 'withdraw' ? await api.withdraw(app.id, text) : await api.handoff(app.id, text))
      setAction(null)
      setText('')
    } catch (e) {
      setError(e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : 'Action failed.')
    } finally {
      setBusy(false)
    }
  }

  const session = getSession()
  const canUpload = (app.status === 'SUBMITTED' || app.status === 'IN_PROCESSING') && (staff || app.owner_id === session?.userId)

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <Link to={staff ? '/queue' : '/my'} className="text-sm font-semibold text-brand-700">← {staff ? 'Back to queue' : 'My applications'}</Link>
          <h1 className="mt-1 text-2xl font-bold text-brand-900">{app.case_no}</h1>
          <p className="text-slate-600">{L.product(app.product)} · {L.purpose(app.purpose)} · {inr(app.amount)} · {months(app.tenure_months)}</p>
        </div>
        <div className="flex items-center gap-3">
          <StatusBadge status={app.status} />
          {app.allowed_actions.includes('handoff') && <Button onClick={() => setAction('handoff')}>Start processing</Button>}
          {app.allowed_actions.includes('withdraw') && <Button variant="danger" onClick={() => setAction('withdraw')}>Withdraw</Button>}
        </div>
      </div>

      {app.status === 'SUBMITTED' && !staff && (
        <Banner kind="success">Application submitted on {when(app.submitted_at)}. Next, upload the documents below — each one is read and checked automatically within seconds.</Banner>
      )}

      {!staff && <DecisionPanel appId={app.id} staff={false} />}

      {!staff && ['APPROVED', 'SANCTIONED', 'WITHDRAWN'].includes(app.status) && <SanctionPanel key={`s${app.version}`} appId={app.id} staff={false} onChange={() => { api.get(app.id).then(onApp).catch(() => undefined) }} />}

      {!staff && ['APPROVED', 'SANCTIONED', 'EXPIRED', 'WITHDRAWN'].includes(app.status) && <OfferPanel key={`o${app.version}`} appId={app.id} staff={false} onChange={() => { api.get(app.id).then(onApp).catch(() => undefined) }} />}

      {staff && app.status !== 'DRAFT' && <WorkbenchBar key={app.version} appId={app.id} />}

      {staff && ['APPROVED', 'SANCTIONED'].includes(app.status) && <MonitoringCard appId={app.id} />}

      {app.status !== 'DRAFT' && <TasksPanel appId={app.id} staff={staff} canRaise={['SUBMITTED', 'IN_PROCESSING', 'ON_HOLD'].includes(app.status)} />}

      {action && (
        <Card title={action === 'withdraw' ? 'Withdraw this application' : 'Move to processing'}>
          <div className="space-y-3">
            <label className="block text-sm font-medium text-slate-800" htmlFor="action-text">{action === 'withdraw' ? 'Reason (required)' : 'Note (optional)'}</label>
            <textarea id="action-text" className="w-full rounded-lg border border-slate-300 p-3" rows={3} value={text} onChange={(e) => setText(e.target.value)} maxLength={500} />
            {error && <Banner>{error}</Banner>}
            <div className="flex gap-2">
              <Button variant={action === 'withdraw' ? 'danger' : 'primary'} onClick={run} busy={busy}
                disabled={action === 'withdraw' && text.trim().length < 3}>{action === 'withdraw' ? 'Withdraw application' : 'Start processing'}</Button>
              <Button variant="ghost" onClick={() => setAction(null)}>Cancel</Button>
            </div>
          </div>
        </Card>
      )}

      {app.checklist && <KycPanel app={app} canAct={canUpload} staff={staff} />}

      {app.checklist && <DataPanel app={app} canAct={canUpload} staff={staff} />}

      {app.checklist && <DocumentsPanel app={app} canUpload={canUpload} staff={staff} />}

      {app.checklist && <PropertyPanel appId={app.id} staff={staff} canRun={staff && ['SUBMITTED', 'IN_PROCESSING', 'ON_HOLD'].includes(app.status)} />}

      {app.checklist && <EligibilityCard appId={app.id} staff={staff} tenure={app.tenure_months} />}

      {app.checklist && staff && <RiskCard appId={app.id} />}

      {app.checklist && staff && <FraudPanel appId={app.id} />}

      {app.checklist && staff && <RulesCard appId={app.id} />}

      {app.checklist && staff && <DecisionPanel appId={app.id} staff onDecided={() => { api.get(app.id).then(onApp).catch(() => undefined) }} />}

      {staff && ['APPROVED', 'SANCTIONED', 'EXPIRED', 'WITHDRAWN'].includes(app.status) && <OfferPanel appId={app.id} staff />}

      {staff && ['APPROVED', 'SANCTIONED', 'WITHDRAWN'].includes(app.status) && <SanctionPanel appId={app.id} staff />}

      {staff && app.status !== 'DRAFT' && <TimelinePanel key={`t${app.version}`} appId={app.id} />}

      {app.precheck && <PrecheckCard result={app.precheck} title="Indicative eligibility at submission" />}

      <Card title="Applicants">
        <div className="space-y-5">
          {app.applicants.map((a, i) => (
            <section key={a.id} className={i ? 'border-t border-brand-100 pt-4' : ''}>
              <h3 className="mb-2 font-semibold text-brand-900">{applicantTitle(a, i)} <span className="text-sm font-normal text-slate-500">({a.role === 'PRIMARY' ? 'primary' : L.e('relationship', a.relationship_to_primary)})</span></h3>
              <KeyValue items={[
                ['PAN', a.personal.pan_masked], ['Aadhaar', a.personal.aadhaar_masked ?? 'Not given'], ['Mobile', a.personal.mobile_masked],
                ['Work', L.e('employment_type', a.employment.employment_type)],
                ['Employer / business', (a.employment.employer_name ?? a.employment.business_name ?? '—') as string],
                ['Take-home income', inr(a.financials.net_monthly_income as string)],
              ]} />
              {a.warnings.map((w) => <p key={w} className="mt-2 text-sm text-amber-800">⚠ {w}</p>)}
            </section>
          ))}
        </div>
      </Card>

      <Card title="Timeline">
        <ol className="relative space-y-4 border-l-2 border-brand-200 pl-5">
          {history.map((h, i) => (
            <li key={i}>
              <span className="absolute -left-[7px] mt-1.5 h-3 w-3 rounded-full bg-brand-700" aria-hidden />
              <p className="text-sm font-semibold text-slate-900">{STATUS_LABEL[h.to_status]} <span className="font-normal text-slate-500">· {when(h.at)}</span></p>
              <p className="text-xs text-slate-600">{h.action} by {h.actor_id} ({h.actor_role}){h.reason ? ` — ${h.reason}` : ''}</p>
            </li>
          ))}
        </ol>
      </Card>
    </div>
  )
}
