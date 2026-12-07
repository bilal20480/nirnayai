import { getSession } from './session'
import type { Application, DocDetail, DocumentsProgress, FieldError, FormConfig, HistoryEntry, Precheck, Status, Summary } from './types'

/** RFC 9457 problem details from the backend, with field-level errors. */
export class ApiError extends Error {
  status: number
  code: string
  errors: FieldError[]
  body: Record<string, unknown>
  constructor(status: number, body: Record<string, unknown>) {
    super(String(body.detail ?? body.title ?? `Request failed (${status})`))
    this.status = status
    this.code = String(body.code ?? 'error')
    this.errors = (body.errors as FieldError[]) ?? []
    this.body = body
  }
}

async function request<T>(method: string, path: string, opts: { body?: unknown; headers?: Record<string, string> } = {}): Promise<T> {
  const s = getSession()
  const headers: Record<string, string> = { Accept: 'application/json', ...opts.headers }
  if (s) {
    headers['X-User-Id'] = s.userId
    headers['X-User-Role'] = s.role
  }
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json'
  let res: Response
  try {
    res = await fetch(`/api/v1${path}`, { method, headers, body: opts.body === undefined ? undefined : JSON.stringify(opts.body) })
  } catch {
    throw new ApiError(0, { code: 'network', detail: 'Cannot reach the server. Check your connection and try again.' })
  }
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) throw new ApiError(res.status, data ?? {})
  return data as T
}

// ---- version tracking: every write sends If-Match with the latest version we know --------
const versions = new Map<string, number>()
// Writes to one application are queued so they reach the server in order (no self-conflicts).
const queues = new Map<string, Promise<unknown>>()

function track(app: Application): Application {
  versions.set(app.id, app.version)
  return app
}

function write(appId: string, method: string, path: string, body?: unknown, extra: Record<string, string> = {}): Promise<Application> {
  const run = async () => {
    const v = versions.get(appId)
    const headers: Record<string, string> = { ...extra }
    if (v !== undefined) headers['If-Match'] = `"v${v}"`
    return track(await request<Application>(method, path, { body, headers }))
  }
  const next = (queues.get(appId) ?? Promise.resolve()).then(run, run)
  queues.set(appId, next.catch(() => undefined))
  return next
}

export const api = {
  formConfig: () => request<FormConfig>('GET', '/meta/form-config'),

  list: (q: { status?: Status | ''; cursor?: string | null; limit?: number; case_no?: string; pan?: string }) => {
    const p = new URLSearchParams()
    if (q.status) p.set('status', q.status)
    if (q.cursor) p.set('cursor', q.cursor)
    if (q.case_no) p.set('case_no', q.case_no)
    if (q.pan) p.set('pan', q.pan)
    p.set('limit', String(q.limit ?? 20))
    return request<{ items: Summary[]; next_cursor: string | null }>('GET', `/applications?${p}`)
  },
  counts: () => request<Record<Status, number>>('GET', '/queue/counts'),

  create: async (product: string, purpose: string, channel?: string) =>
    track(await request<Application>('POST', '/applications', { body: channel ? { product, purpose, channel } : { product, purpose } })),
  get: async (id: string) => track(await request<Application>('GET', `/applications/${id}`)),
  history: (id: string) => request<HistoryEntry[]>('GET', `/applications/${id}/history`),
  precheck: (id: string) => request<Precheck>('GET', `/applications/${id}/precheck`),

  patchLoan: (id: string, body: Record<string, unknown>) => write(id, 'PATCH', `/applications/${id}/sections/loan`, body),
  patchProperty: (id: string, body: Record<string, unknown>) => write(id, 'PATCH', `/applications/${id}/sections/property`, body),
  patchApplicant: (id: string, applicantId: string, section: 'personal' | 'employment' | 'financials', body: Record<string, unknown>) =>
    write(id, 'PATCH', `/applications/${id}/applicants/${applicantId}/sections/${section}`, body),
  addApplicant: (id: string, relationship: string) => write(id, 'POST', `/applications/${id}/applicants`, { relationship_to_primary: relationship }),
  removeApplicant: (id: string, applicantId: string) => write(id, 'DELETE', `/applications/${id}/applicants/${applicantId}`),
  consent: (id: string, body: { applicant_id: string; purpose: string; granted: boolean; notice_version: string }) =>
    write(id, 'POST', `/applications/${id}/consents`, body),
  /** idempotencyKey must be reused when retrying the same submit after a network error. */
  submit: (id: string, idempotencyKey: string) =>
    write(id, 'POST', `/applications/${id}/submit`, { declaration_accepted: true }, { 'Idempotency-Key': idempotencyKey }),
  withdraw: (id: string, reason: string) => write(id, 'POST', `/applications/${id}/withdraw`, { reason }),
  handoff: (id: string, note: string) => write(id, 'POST', `/applications/${id}/handoff`, { note: note || null }),
}

// ---- documents (Feature 2) ---------------------------------------------------------------
function identity(): Record<string, string> {
  const s = getSession()
  return s ? { 'X-User-Id': s.userId, 'X-User-Role': s.role } : {}
}

export const docs = {
  /** Polling-friendly: pass the last ETag; resolves to null when nothing changed (HTTP 304). */
  progress: async (appId: string, etag?: string | null): Promise<{ body: DocumentsProgress; etag: string | null } | null> => {
    const res = await fetch(`/api/v1/applications/${appId}/documents`, { headers: { ...identity(), ...(etag ? { 'If-None-Match': etag } : {}) } })
    if (res.status === 304) return null
    const body = await res.json()
    if (!res.ok) throw new ApiError(res.status, body)
    return { body, etag: res.headers.get('ETag') }
  },

  /** Raw-body upload with progress (XHR exposes upload progress; fetch does not). */
  upload: (appId: string, o: { code: string; applicantId: string | null; file: File; password?: string; onProgress?: (pct: number) => void }) =>
    new Promise<DocDetail>((resolve, reject) => {
      const q = new URLSearchParams({ checklist_code: o.code, filename: o.file.name })
      if (o.applicantId) q.set('applicant_id', o.applicantId)
      const xhr = new XMLHttpRequest()
      xhr.open('POST', `/api/v1/applications/${appId}/documents?${q}`)
      for (const [k, v] of Object.entries(identity())) xhr.setRequestHeader(k, v)
      xhr.setRequestHeader('Content-Type', 'application/octet-stream')
      if (o.password) xhr.setRequestHeader('X-Pdf-Password', o.password)
      xhr.upload.onprogress = (e) => e.lengthComputable && o.onProgress?.(Math.round((e.loaded / e.total) * 100))
      xhr.onerror = () => reject(new ApiError(0, { code: 'network', detail: 'Upload interrupted. Check your connection and try again.' }))
      xhr.onload = () => {
        let body: Record<string, unknown> = {}
        try { body = JSON.parse(xhr.responseText || '{}') } catch { /* non-JSON error page */ }
        if (xhr.status >= 200 && xhr.status < 300) resolve(body as unknown as DocDetail)
        else reject(new ApiError(xhr.status, body))
      }
      xhr.send(o.file)
    }),

  get: (id: string) => request<DocDetail>('GET', `/documents/${id}`),
  /** Page image as an object URL (auth headers cannot be sent by <img src>). Caller revokes it. */
  pageImage: async (id: string, page: number): Promise<string> => {
    const res = await fetch(`/api/v1/documents/${id}/pages/${page}/image`, { headers: identity() })
    if (!res.ok) throw new ApiError(res.status, await res.json().catch(() => ({})))
    return URL.createObjectURL(await res.blob())
  },
  correct: (id: string, version: number, values: Record<string, string>) =>
    request<DocDetail>('PATCH', `/documents/${id}/fields`, { body: values, headers: { 'If-Match': `"v${version}"` } }),
  remove: (id: string) => request<null>('DELETE', `/documents/${id}`),
  reprocess: (id: string) => request<DocDetail>('POST', `/documents/${id}/reprocess`),
}

// ---- KYC (Feature 3) ---------------------------------------------------------------------
export const kyc = {
  overview: (appId: string) => request<import('./types').KycOverview>('GET', `/applications/${appId}/kyc`),
  call: <T = import('./types').KycApplicant>(aid: string, step: string, body?: unknown) =>
    request<T>('POST', `/applicants/${aid}/kyc/${step}`, { body: body ?? {} }),
  devOtp: (purpose: string, aid: string) => request<{ code: string }>('GET', `/dev/otp/${purpose}/${aid}`),
  liveness: async (aid: string, nonce: string, frames: Blob[]): Promise<import('./types').KycApplicant> => {
    const fd = new FormData()
    fd.append('nonce', nonce)
    frames.forEach((f, i) => fd.append('frames', f, `frame${i}.jpg`))
    const res = await fetch(`/api/v1/applicants/${aid}/kyc/liveness/complete`, { method: 'POST', body: fd, headers: identity() })
    const body = await res.json()
    if (!res.ok) throw new ApiError(res.status, body)
    return body
  },
}

// ---- data connectors (Feature 4) -----------------------------------------------------------
export interface DataApplicant {
  applicant_id: string; name: string | null
  consents: { id: string; source: string; status: string; created_at: string; message: string | null; data_life_until: string | null; redirect_url: string | null }[]
  accounts: { id: string; bank: string | null; masked: string; type: string | null; sources: string[]; summary: Record<string, unknown> | null }[]
  monthly: { account_id: string; month: string; credits: number; debits: number; count: number; min_balance: number | null; salary: number; emi: number; bounces: number }[]
  bureau: { score: number | null; pulled_at: string; bureau: string; features: Record<string, unknown>; tradelines?: { lender: string; type: string; status: string; outstanding: number; emi: number; max_dpd_12m: number; dpd: string[] }[] } | null
  gst: { gstin: string; months: number; turnover_12m: number; growth: number | null; late_filings: number; max_delay_days: number; gstr1_vs_3b_max_gap: number; series: { period: string; turnover: number }[] } | null
  tax: { ay: string; deductor: string; tan: string; amount: number; tds: number }[]
}
export const data = {
  overview: (appId: string) => request<{ application_id: string; applicants: DataApplicant[] }>('GET', `/applications/${appId}/data`),
  aaConsent: (aid: string, months = 12) => request<{ handle: string; redirect_url: string }>('POST', `/applicants/${aid}/aa/consents`, { body: { months } }),
  aaView: (handle: string) => request<{ handle: string; status: string; fiu: string; purpose: string; range: { from: string; to: string }; data_life: { unit: string; value: number }; accounts: { maskedAccNumber: string; accType: string; bank: string; fipId: string }[] }>('GET', `/sim/aa/${handle}`),
  aaDecide: (handle: string, approve: boolean) => request<unknown>('POST', `/sim/aa/${handle}/decision`, { body: { approve } }),
  bureau: (aid: string) => request<{ reused: boolean; score: number | null }>('POST', `/applicants/${aid}/bureau/pull`, { body: {} }),
  otp: (aid: string, kind: 'gst' | 'tax') => request<{ sent_to: string }>('POST', `/applicants/${aid}/${kind}/otp`, { body: {} }),
  verify: (aid: string, kind: 'gst' | 'tax', code: string) => request<{ records: number }>('POST', `/applicants/${aid}/${kind}/verify`, { body: { code } }),
  devCode: (aid: string, kind: 'gst' | 'tax') => request<{ code: string }>('GET', `/dev/otp-data/${kind}/${aid}`),
  revoke: (id: string) => request<{ status: string; deleted: number }>('POST', `/data-consents/${id}/revoke`, { body: {} }),
}

export type EligSource = { source: string; monthly: number | null; emi_capacity?: number; basis: string }
export type EligApplicant = {
  applicant_id: string; name: string; role: string; employment_type: string | null; assessed_income: number; confidence: string
  programme: string | null; sources: EligSource[]; flags: { code: string; message: string }[]; abb_emi_capacity: number | null
}
export type Eligibility = {
  assessment_id: string; created_at: string; trigger: string; policy_version: string
  outcome: 'ELIGIBLE' | 'PARTIAL' | 'NOT_ELIGIBLE'; requested: number; eligible: number; offer: number; emi_at_offer: number
  rate_pa: string; tenure_months: number; binding_label: string
  // staff-only breakdown
  binding_constraint?: string; constraints?: Record<string, number>; household_income?: number; obligations?: number
  obligation_lines?: { applicant: string; source: string; lender?: string; emi: number; card_notional?: number }[]
  foir_cap?: string; foir_at_offer?: string | null; max_emi?: number; emi_basis?: string; max_tenure_months?: number; ltv_cap?: string | null
  applicants?: EligApplicant[]; flags?: { code: string; message: string; applicant: string }[]; inputs_hash?: string
  property_value?: number | null; property_basis?: string | null
}
export type WhatIf = Pick<Eligibility, 'outcome' | 'eligible' | 'offer' | 'emi_at_offer' | 'tenure_months' | 'binding_label'> & { foir_at_offer: string | null }
export type EligHistory = { id: string; created_at: string; trigger: string; outcome: string; eligible: number; binding: string; inputs_hash: string }

export type PropCheck = { check: string; label: string; result: 'PASS' | 'FLAG' | 'FAIL' | 'PENDING'; message: string; staff_only?: boolean; detail?: Record<string, unknown> }
export type Comparable = {
  id: string; distance_m: number; locality: string; sale_date: string; area_sqft: number; floor: number | null; age_years: number
  price: number; rate: number; adjusted_rate: number; weight: number; adjustments: Record<string, number>
}
export type PropertyFile = {
  stage: 'NOT_STARTED' | 'IN_PROGRESS' | 'DONE'
  visits: { firm: string; status: string; round: number }[]
  checks: PropCheck[]
  accepted_value: number | null
  // staff only
  avm?: {
    id: string; value: number | null; rate_per_sqft: number | null; low: number | null; high: number | null; confidence: string; created_at: string
    subject: { lat: number; lon: number; city: string; segment: string; area_sqft: number; floor: number | null; age_years: number; located_by: string }
    dispersion: number | null; q80: number | null; reason?: string; comparables: Comparable[]
  } | null
  reports?: { id: string; valuer: string; firm: string; independent: boolean; status: string; round: number; value: number | null; rate_per_sqft: number | null
    detail: { area_sqft?: number; construction_stage_pct?: number | null; remarks?: string }; submitted_at: string | null }[]
  collateral?: { status: string; market_value: number; ltv_value: number; realisable: number; distress: number; basis: string
    construction_stage_pct: number | null; updated_at: string } | null
  policy_version?: string
}
export type Assignment = {
  id: string; case_no: string; status: string; round: number; assigned_at: string; value: number | null; submitted_at: string | null
  property: { property_type: string; transaction_type: string; project_name: string | null; builder_name: string | null
    address: { line1: string; city: string; state: string; pincode: string }; built_up_area_sqft: number | null; age_years: number | null
    occupancy: string | null; floor: number | null }
}

export const prop = {
  get: (appId: string) => request<PropertyFile>('GET', `/applications/${appId}/property`),
  run: (appId: string, body: { area_sqft?: number; floor?: number }) => request<PropertyFile>('POST', `/applications/${appId}/property/valuation`, { body }),
  assignments: () => request<Assignment[]>('GET', '/valuer/assignments'),
  report: (id: string, body: { value: string; area_sqft: number; construction_stage_pct: number | null; remarks: string }) =>
    request<{ status: string }>('POST', `/valuations/${id}/report`, { body }),
}

export const elig = {
  get: (appId: string) => request<Eligibility>('GET', `/applications/${appId}/eligibility`),
  whatIf: (appId: string, tenure: number) => request<WhatIf>('GET', `/applications/${appId}/eligibility/what-if?tenure_months=${tenure}`),
  history: (appId: string) => request<EligHistory[]>('GET', `/applications/${appId}/eligibility/history`),
}

// ---------------------------------------------------------------- Feature 7: credit risk (staff only)
export type RiskLine = {
  key: string; label: string; value: number | string | null; display: string; bin: string; bin_label: string
  points: number; max_points: number; lost: number; missing: boolean; reason: string
}
export type Risk = {
  assessment_id: string; created_at: string; trigger: string; model_version: string; inputs_hash: string
  score: number; pd: number; grade: string; grade_label: string; points_to_next_grade: number | null
  lines: RiskLine[]; reasons: { key: string; message: string; points_lost: number }[]; missing: string[]
  ead: number; el: number; el_bps: number; eligibility_outcome: string; eligibility_id: string; bureau_reports: number
  lgd: {
    ead: number; lgd: string; lgd_fraction: number; lgd_sale: string; floored: boolean; claim: number; distress: number | null
    recovery_pv: number; basis: string; downturn_ltv: string | null
    assumptions: { recovery_costs: string; recovery_years: string; cure_rate: string; cure_loss: string; floor: string; discount_rate: string }
  }
  model: { version: string; gini: number; ks: number }
}
export type RiskHistory = { id: string; created_at: string; trigger: string; grade: string; pd: number; score: number; lgd: string; el: number; inputs_hash: string }
export type RiskModelCard = {
  version: string; kind: string; target: string
  sample: { n: number; train: number; test: number; bad_rate_train: number; bad_rate_test: number; source: string }
  metrics: { auc: number; gini: number; ks: number; brier: number; mean_pd_test: number; observed_test: number; deciles: { n: number; predicted: number; observed: number }[] }
  characteristics: { key: string; label: string; iv: number; beta: number; bins: { key: string; label: string; n: number; bad_rate: number | null; woe: number; points: number }[] }[]
  grades: { grade: string; label: string; pd_from: number; pd_to: number }[]
}

export const risk = {
  get: (appId: string) => request<Risk>('GET', `/applications/${appId}/risk`),
  history: (appId: string) => request<RiskHistory[]>('GET', `/applications/${appId}/risk/history`),
  model: () => request<RiskModelCard>('GET', '/risk/model'),
}

// ---------------------------------------------------------------- Feature 8: fraud graph (staff only)
export type FraudEvidence = { kind: string; display: string; case_no?: string; application_id?: string; detail?: string; people?: number; days?: number; applications?: number }
export type FraudSignal = { code: string; title: string; weight: number; evidence: FraudEvidence[] }
export type FraudNode = { id: string; type: 'application' | 'identifier'; label: string; root?: boolean; status?: string; confirmed?: boolean; kind?: string }
export type Fraud = {
  assessment_id: string; created_at: string; trigger: string; policy_version: string
  score: number; band: 'LOW' | 'MEDIUM' | 'HIGH'; action: string; signals: FraudSignal[]
  graph: { nodes: FraudNode[]; edges: { from: string; to: string }[]; applications: number; identifiers_indexed: number; hubs: { kind: string; display: string; applications: number }[] }
  review_status: 'NONE' | 'OPEN' | 'CLEARED' | 'CONFIRMED' | 'REOPENED'
  review: { decision: string; note: string; reviewer: string; at: string; score_at_review: number | null } | null
}
export type FraudAlert = { application_id: string; case_no: string; name: string | null; score: number; band: string; signals: string[]; review_status: string; at: string }

export const fraud = {
  get: (appId: string) => request<Fraud>('GET', `/applications/${appId}/fraud`),
  review: (appId: string, decision: 'CLEARED' | 'CONFIRMED', note: string) => request<Fraud>('POST', `/applications/${appId}/fraud/review`, { body: { decision, note } }),
  alerts: () => request<FraudAlert[]>('GET', '/fraud/alerts'),
}

// ---------------------------------------------------------------- Feature 9: credit policy rules (staff)
export type RuleItem = {
  code: string; title: string; category: string; outcome: 'KNOCKOUT' | 'DEVIATION' | 'REFER' | 'CONDITION'; authority: string | null
  status: 'FIRED' | 'PASSED' | 'PENDING' | 'NOT_APPLICABLE'; basis: string; facts: Record<string, unknown>; message?: string; missing?: string[]
  approval?: { by: string; role: string; at: string; note: string }; approval_lapsed?: { by: string; at: string; reason: string }
}
export type RulesOutcome = {
  evaluation_id: string; created_at: string; trigger: string; rule_set: string
  result: 'DECLINE' | 'INCOMPLETE' | 'REFER' | 'APPROVE_WITH_DEVIATIONS' | 'APPROVE'
  knockouts: RuleItem[]; refers: RuleItem[]; deviations: RuleItem[]; conditions: RuleItem[]; pending: RuleItem[]
  required_authority: string | null; counts: { rules: number; fired: number; pending: number; passed: number; not_applicable: number }
  trace: RuleItem[]; facts: Record<string, unknown>
}
export type Rule = { code: string; title: string; category: string; outcome: string; authority?: string; when?: string; fires_if: string; message: string; basis?: string }
export type RuleSetSummary = {
  version: string; status: string; digest: string; note: string | null; based_on: string | null; rules_count: number; created_by: string; created_at: string
  submitted_by: string | null; submitted_at: string | null; approved_by: string | null; approved_at: string | null; review_note: string | null; rules?: Rule[]
}
export type Simulation = { against: string; candidate: string; applications: number; before: Record<string, number>; after: Record<string, number>
  changed: { application_id: string; case_no: string; from: string; to: string; newly_fired: string[] }[]; changed_count: number; rule_fires: Record<string, number> }

export const rules = {
  get: (appId: string) => request<RulesOutcome>('GET', `/applications/${appId}/rules`),
  approveDeviation: (appId: string, code: string, note: string) => request<RulesOutcome>('POST', `/applications/${appId}/rules/deviations/${code}/approve`, { body: { note } }),
  facts: () => request<{ name: string; type: string; description: string }[]>('GET', '/rules/facts'),
  sets: () => request<RuleSetSummary[]>('GET', '/rules/sets'),
  set: (v: string) => request<RuleSetSummary>('GET', `/rules/sets/${v}`),
  validate: (r: Rule[]) => request<{ valid: boolean; errors: { code: string | null; field: string; message: string }[]; facts_used: string[] }>('POST', '/rules/validate', { body: { rules: r } }),
  create: (r: Rule[], note: string, based_on: string | null) => request<RuleSetSummary>('POST', '/rules/sets', { body: { rules: r, note, based_on } }),
  submit: (v: string) => request<RuleSetSummary>('POST', `/rules/sets/${v}/submit`),
  approve: (v: string, note: string) => request<RuleSetSummary>('POST', `/rules/sets/${v}/approve`, { body: { note } }),
  reject: (v: string, note: string) => request<RuleSetSummary>('POST', `/rules/sets/${v}/reject`, { body: { note } }),
  simulate: (v: string) => request<Simulation>('POST', `/rules/sets/${v}/simulate`),
}

// ---------------------------------------------------------------- Feature 10: credit decision
export type DecisionTerms = { amount: number; requested: number; counter_offer: boolean; tenure_months: number; rate_pa: string; base_rate_pa: string; spread_pa: string; emi: number }
export type DecisionRecord = {
  outcome: 'APPROVED' | 'DECLINED'; decided_at: string
  amount?: number; requested?: number; tenure_months?: number; rate_pa?: string; emi?: number; counter_offer?: boolean; conditions?: string[]
  reasons?: string[]; bureau_notice?: { bureaus: string[]; text: string } | null
  id?: string; channel?: string; recommendation?: string; authority?: string; authority_level?: number
  decided_by?: { by: string; role: string; at: string; note: string }[]; referral_notes?: Record<string, string>
  staff_reasons?: { code: string; message?: string; title?: string }[]
}
export type DecisionView = {
  status: string; decision: DecisionRecord | null; policy_version?: string
  evaluation_id?: string; evaluated_at?: string; rules_result?: string; recommendation?: 'APPROVE' | 'DECLINE' | 'REFER' | 'INCOMPLETE' | 'PENDING_DEVIATIONS'
  why?: string; terms?: DecisionTerms; can_approve?: boolean; stp_eligible?: boolean; required_level?: number; required_authority?: string | null
  levels?: { matrix: number; deviations: number; referrals: number }; signatures_needed?: number
  referrals?: { code: string; title: string; message?: string; category: string; overridable: boolean }[]
  knockouts?: { code: string; title: string; message?: string; category: string }[]
  pending?: { code: string; title: string; missing: string[] }[]; conditions?: { code: string; title: string; message?: string }[]
  your_level?: number; you_can_approve?: boolean; you_can_decline?: boolean
  first_signature?: { by: string; role: string; at: string; note: string } | null
}

export const decision = {
  get: (appId: string) => request<DecisionView>('GET', `/applications/${appId}/decision`),
  approve: (appId: string, evaluation_id: string, note: string, referral_notes: Record<string, string>) =>
    request<{ status: string; decision?: DecisionRecord; awaiting?: string }>('POST', `/applications/${appId}/decision/approve`, { body: { evaluation_id, note, referral_notes } }),
  decline: (appId: string, evaluation_id: string, note: string) =>
    request<{ status: string; decision: DecisionRecord }>('POST', `/applications/${appId}/decision/decline`, { body: { evaluation_id, note } }),
}

// ---------------------------------------------------------------- Feature 11: underwriter workbench
export type WorkItemView = {
  application_id: string; case_no: string; borrower_name: string | null; product: string; amount: number; status: string; stage: string
  waiting_on_borrower: boolean; rules_result: string | null; recommendation: string | null; risk_grade: string | null; fraud_band: string | null
  required_level: number; assignee: string | null; assigned_at: string | null; sla_due_at: string; sla_paused: boolean; overdue: boolean
  hours_left: number; effective_due: string; boosts: { code: string; hours: number; label: string }[]; open: boolean; sla_met: boolean | null
}
export type WorkbenchSummary = { counts: Record<string, number>; my_stages: Record<string, number>; closed: number; sla_met: number; policy_version: string }
export type TeamMember = { user_id: string; name: string; role: string; level: number; capacity: number; active: boolean; open: number }
export type CaseWorkbench = {
  application_id: string; case_no: string; status: string; item: WorkItemView | null; checklist: { label: string; done: boolean }[]
  done: number; total: number; next_actions: string[]; open_tasks: number; your_level: number
}
export type WorkTask = {
  id: string; kind: 'QUERY' | 'TASK'; title: string; detail: string | null; status: string; created_at: string; due_at: string | null
  response: string | null; responded_at: string | null; closed_at: string | null; assignee?: string | null; created_by?: string; closed_by?: string | null; close_note?: string | null
}
export type TimelineEntry = { at: string; kind: string; actor: string; text: string }

export const workbench = {
  queue: (view: string, cursor?: string | null) => request<{ view: string; items: WorkItemView[]; next_cursor: string | null }>('GET', `/workbench/queue?view=${view}&limit=25${cursor ? `&cursor=${cursor}` : ''}`),
  summary: () => request<WorkbenchSummary>('GET', '/workbench/summary'),
  team: () => request<TeamMember[]>('GET', '/workbench/team'),
  updateMember: (uid: string, body: { active?: boolean; capacity?: number }) => request<unknown>('PATCH', `/workbench/team/${uid}`, { body }),
  case: (appId: string) => request<CaseWorkbench>('GET', `/applications/${appId}/workbench`),
  assign: (appId: string, assignee: string | null) => request<WorkItemView>('POST', `/applications/${appId}/assign`, { body: { assignee } }),
  tasks: (appId: string) => request<WorkTask[]>('GET', `/applications/${appId}/tasks`),
  createTask: (appId: string, body: { kind: 'QUERY' | 'TASK'; title: string; detail?: string; due_days?: number }) => request<WorkTask>('POST', `/applications/${appId}/tasks`, { body }),
  respond: (taskId: string, text: string) => request<WorkTask>('POST', `/tasks/${taskId}/respond`, { body: { text } }),
  close: (taskId: string, note: string, cancel = false) => request<WorkTask>('POST', `/tasks/${taskId}/close`, { body: { note, cancel } }),
  addNote: (appId: string, text: string) => request<unknown>('POST', `/applications/${appId}/notes`, { body: { text } }),
  timeline: (appId: string) => request<TimelineEntry[]>('GET', `/applications/${appId}/timeline`),
}

// ---------------------------------------------------------------- Feature 12: decision passport
export type PassportSection = { index: number; name: string; audience: 'PUBLIC' | 'STAFF'; data: Record<string, unknown>; leaf_hash: string; proof: string[] }
export type Passport = {
  format: string; passport_id: string; case_no: string; seq: number; signed_at: string; root: string; prev_chain_hash: string; chain_hash: string
  signature: string; key_id: string; public_key: string; leaf_count: number; disclosed: 'PUBLIC' | 'ALL'; sections: PassportSection[]
}
export type PassportCheck = { check: string; ok: boolean; detail: string }
export type ReplayResult = { engine: string; status: 'MATCH' | 'MISMATCH' | 'ENGINE_CHANGED' | 'NOT_AVAILABLE'; compared: string[]; differences: Record<string, { stored: unknown; replayed: unknown }> }
export type PassportVerification = { valid: boolean; checks: PassportCheck[]; replay?: ReplayResult[]; replay_ok?: boolean }

export const passport = {
  get: (appId: string) => request<Passport>('GET', `/applications/${appId}/passport`),
  verifyStored: (appId: string) => request<PassportVerification>('GET', `/applications/${appId}/passport/verify`),
  verifyDocument: (doc: Passport) => request<PassportVerification>('POST', '/passport/verify', { body: doc }),
  ledger: () => request<{ count: number; head_seq: number; head_chain_hash: string; key_id: string; verified?: boolean; broken_at_seq?: number | null }>('GET', '/passport/ledger?verify=true'),
}

// ---------------------------------------------------------------- Feature 13: offer options and counter-offers
export type OfferOption = {
  id: string; code: string; label: string; note: string; amount: number; tenure_months: number; rate_pa: string; emi: number; total_interest: number
  processing_fee: number; gst_on_fee: number; net_disbursal: number; total_payable: number; apr: string; affordable: boolean; within_sanction: boolean
}
export type OfferPath = { code: string; title: string; tenure_months?: number; emi?: number; extra_monthly_income?: number; emi_to_free?: number; extra_contribution?: number }
export type OfferView = {
  status: 'OPEN' | 'ACCEPTED' | 'DECLINED' | 'EXPIRED'; counter_offer: boolean; requested: number; sanctioned: number; binding_reason: string | null
  options: OfferOption[]; paths: { requested: number; binding: string[]; paths: OfferPath[]; possible: boolean } | null
  review_requests: { path: string; title: string; note: string | null; by: string; at: string }[]; valid_until: string; policy_version: string; max_tenure_months: number
  declaration: { version: string; text: string }
  acceptance: { option_id: string; terms: Record<string, number | string>; terms_sha256: string; accepted_by: string; accepted_at: string } | null
  can_accept: boolean
}
export const offers = {
  get: (appId: string) => request<OfferView>('GET', `/applications/${appId}/offer`),
  accept: (appId: string, option_id: string) => request<OfferView>('POST', `/applications/${appId}/offer/accept`, { body: { option_id, declaration_accepted: true } }),
  decline: (appId: string, reason: string) => request<OfferView>('POST', `/applications/${appId}/offer/decline`, { body: { reason } }),
  review: (appId: string, path: string, note: string) => request<OfferView>('POST', `/applications/${appId}/offer/review`, { body: { path, note } }),
  addOption: (appId: string, amount: string, tenure_months: number) => request<OfferView>('POST', `/applications/${appId}/offer/options`, { body: { amount, tenure_months } }),
}

// ---------------------------------------------------------------- Feature 14: sanction letter, KFS, e-sign, reports
export type ScheduleRow = { no: number; due: string; opening: number; emi: number; interest: number; principal: number; closing: number }
export type Kfs = {
  part_a: {
    loan_amount: number; disbursal: { no: number; stage_pct: number; amount: number; condition: string }[]; tenure_months: number; instalment_type: string
    instalments: number; emi: number; first_due_date: string
    interest: { type: string; benchmark: string; benchmark_rate: string; spread: string; effective_rate: string; reset: string }
    fees_to_lender: { item: string; amount: number; timing: string }[]; third_party_charges: { item: string; amount: number | null; timing: string }[]
    net_disbursed: number; total_interest: number; total_payable: number; apr: string; contingent_charges: { item: string; amount: number; note: string }[]
  }
  part_b: { recovery_agents: string; grievance: string; nodal_officer: string; transfer: string; cooling_off: string; lender: { name: string; address: string; cin: string } }
  annex_c_schedule: ScheduleRow[]
}
export type SanctionLetter = { case_no: string; issued_on: string; valid_until: string; borrowers: { name: string }[]; property: string; amount: number
  tenure_months: number; rate_pa: string; emi: number; security: string; conditions_precedent: string[]; mitc: string[]; authority: string }
export type SanctionView = {
  status: 'ISSUED' | 'SIGNED' | 'EXITED' | 'EXPIRED'; application_status: string; document: { kfs: Kfs; letter: SanctionLetter }; pdf_sha256: string
  terms_sha256: string; issued_at: string; valid_until: string; signed_at: string | null
  signature: { method: string; signer: string; mobile: string; pdf_sha256: string; at: string } | null
  cooling_off_until: string | null; can_sign: boolean; can_exit: boolean
}
async function blob(path: string): Promise<Blob> {
  const s = getSession()
  const res = await fetch(`/api/v1${path}`, { headers: s ? { 'X-User-Id': s.userId, 'X-User-Role': s.role } : {} })
  if (!res.ok) throw new ApiError(res.status, { detail: 'Download failed.' })
  return res.blob()
}
export const sanction = {
  get: (appId: string) => request<SanctionView>('GET', `/applications/${appId}/sanction`),
  pdf: (appId: string) => blob(`/applications/${appId}/sanction/pdf`),
  sendCode: (appId: string) => request<{ sent_to: string; expires_in: number }>('POST', `/applications/${appId}/sanction/code`),
  devCode: (appId: string) => request<{ code: string }>('GET', `/dev/sanction-otp/${appId}`),
  sign: (appId: string, code: string) => request<SanctionView>('POST', `/applications/${appId}/sanction/sign`, { body: { code, consent: true } }),
  exit: (appId: string, reason: string) => request<SanctionView>('POST', `/applications/${appId}/sanction/exit`, { body: { reason } }),
}
export type ReportOut = { report: string; from: string; to: string; rows: Record<string, unknown>[]; count: number } & Record<string, unknown>
export const reports = {
  run: (name: string, from: string, to: string) => request<ReportOut>('GET', `/reports/${name}?date_from=${from}&date_to=${to}`),
  csv: (name: string, from: string, to: string) => blob(`/reports/${name}?date_from=${from}&date_to=${to}&format=csv`),
}

// ---------------------------------------------------------------- Feature 15: monitoring
export type MonAlert = { id: string; scope: 'MODEL' | 'OPS' | 'LOAN'; code: string; subject: string; application_id: string | null; severity: 'AMBER' | 'RED'
  title: string; detail: Record<string, unknown>; status: string; occurrences: number; first_seen: string; last_seen: string; acknowledged_by: string | null
  note: string | null; resolved_by: string | null; resolved_at: string | null }
export type LoanEws = { application_id: string; case_no: string; borrower: string | null; status: string; ews: 'GREEN' | 'AMBER' | 'RED'; amount: number | null
  signals: { code: string; severity: string; title: string; detail: Record<string, unknown> }[]; bureau_checked_at: string | null; reference: string
  monitored?: boolean; alerts?: MonAlert[] }
export type ModelDrift = { model_version: string; window_days: number; sample: number; min_sample: number; score_psi: number | null; score_band: string
  score_bins: { bin: number; expected: number; actual: number }[]; cuts: number[]
  characteristics: { key: string; label: string; csi: number | null; band: string; bins: { key: string; label: string; expected: number; actual: number }[] }[]
  grades: Record<string, number>; weeks: { week: string; decisions: number; approved: number; stp: number; approval_rate_pct: number | null }[]
  thresholds: { monitor: number; shift: number }; note: string }
export type OpsHealth = { metrics: Record<string, number>; status: Record<string, string>; thresholds: Record<string, { amber: number; red: number }> }
export type MonSummary = { last_run: { at: string; trigger: string; duration_ms: number; counts: Record<string, number>; summary: Record<string, unknown> } | null
  active_alerts: Record<string, number>; policy_version: string }
export const monitoring = {
  summary: () => request<MonSummary>('GET', '/monitoring/summary'),
  alerts: (status = 'ACTIVE', scope?: string) => request<{ alerts: MonAlert[]; active: Record<string, number> }>('GET', `/monitoring/alerts?status=${status}${scope ? `&scope=${scope}` : ''}`),
  ack: (id: string, note: string) => request<MonAlert>('POST', `/monitoring/alerts/${id}/ack`, { body: { note } }),
  resolve: (id: string, note: string) => request<MonAlert>('POST', `/monitoring/alerts/${id}/resolve`, { body: { note } }),
  model: (days = 90) => request<ModelDrift>('GET', `/monitoring/model?window_days=${days}`),
  ops: () => request<OpsHealth>('GET', '/monitoring/ops'),
  portfolio: () => request<{ loans: LoanEws[]; counts: Record<string, number> }>('GET', '/monitoring/portfolio'),
  loan: (appId: string) => request<LoanEws>('GET', `/applications/${appId}/monitoring`),
  run: () => request<{ duration_ms: number; counts: Record<string, number> }>('POST', '/monitoring/run'),
  simulate: (appId: string, kind: 'SCORE_DROP' | 'LOAN_STACKING') => request<LoanEws>('POST', `/dev/monitoring/simulate/${appId}`, { body: { kind } }),
}

// ---------------------------------------------------------------- Feature 16: dashboard
export type DashKpis = Record<string, number | null> & { tat_buckets: number[] }
export type Dashboard = {
  period: { days: number; from: string; to: string; previous_from: string; previous_to: string }
  kpis: DashKpis; previous: DashKpis; deltas: Record<string, number | null>
  funnel: { stage: string; label: string; count: number; step_pct: number | null }[]
  series: { day: string; submitted: number; approved: number; declined: number; sanctioned: number }[]
  products: ({ product: string } & Record<string, number>)[]
  live: { status_counts: Record<string, number>; workbench: { open: number; overdue: number; ready: number; sla_met_pct: number | null }
    alerts: Record<string, number>; book: { loans: number; sanctioned: number; exposure: number; expected_loss: number; el_bps: number | null; grade_exposure: Record<string, number> } }
  tat_edges: number[]; note: string
}
export const dashboard = { get: (days: number) => request<Dashboard>('GET', `/dashboard?days=${days}`) }

// ---------------------------------------------------------------- Feature 17: Saathi
export type SaathiReply = {
  intent: string; lang: 'en' | 'hi'; text: string; cards: { title: string; rows: { label: string; value: string }[] }[]
  actions: { label: string; href: string }[]; suggestions: string[]; source: 'ENGINE' | 'LLM' | 'FALLBACK'; application_id: string | null; case_no: string | null
}
export type SaathiNotification = { id: string; kind: string; title: string; body: string; link: string | null; created_at: string; read: boolean }
export const saathi = {
  ask: (text: string, application_id?: string | null, lang?: 'en' | 'hi') => request<SaathiReply>('POST', '/saathi/ask', { body: { text, application_id: application_id ?? null, lang } }),
  history: (application_id?: string | null) => request<{ question: string; answer: string; intent: string; lang: string; at: string }[]>('GET', `/saathi/history${application_id ? `?application_id=${application_id}` : ''}`),
  notifications: () => request<{ unread: number; items: SaathiNotification[] }>('GET', '/saathi/notifications'),
  read: (ids?: string[]) => request<{ unread: number; items: SaathiNotification[] }>('POST', '/saathi/notifications/read', { body: { ids: ids ?? null } }),
}

// ---- voice assistant (Feature 18) ---------------------------------------------------------
export type Completeness = {
  id: string; case_no: string; status: Status; version: number; product: string; purpose: string; editable: boolean; complete: boolean
  missing: FieldError[]; applicants: { id: string; index: number; role: 'PRIMARY' | 'CO_APPLICANT'; name: string | null }[]
}
export type PrefillSuggestion = {
  section: 'personal' | 'employment' | 'financials' | 'property'; field: string; value: unknown; display: string
  confidence: number; label: string; source: string; approximate: boolean
}
export type Prefill = {
  doc_type: string; detected: string; label: string; expected: string | null; matches_expected: boolean; applicant_id: string
  suggestions: PrefillSuggestion[]; aadhaar: { masked: string; last4: string; token: string } | null; unread: string[]; review_below: number; ms: number
}

export const voice = {
  completeness: (id: string) => request<Completeness>('GET', `/applications/${id}/completeness`),
  /** Reads the file in memory on the server and suggests form values; nothing is stored. */
  prefill: async (appId: string, file: Blob, o: { applicantId?: string; expect?: string } = {}): Promise<Prefill> => {
    const q = new URLSearchParams()
    if (o.applicantId) q.set('applicant_id', o.applicantId)
    if (o.expect) q.set('expect', o.expect)
    let res: Response
    try {
      res = await fetch(`/api/v1/applications/${appId}/prefill/document?${q}`, {
        method: 'POST', body: file, headers: { ...identity(), 'Content-Type': 'application/octet-stream' },
      })
    } catch {
      throw new ApiError(0, { code: 'network', detail: 'Cannot reach the server. Check your connection and try again.' })
    }
    const body = await res.json().catch(() => ({}))
    if (!res.ok) throw new ApiError(res.status, body)
    return body as Prefill
  },
  /** Saves the Aadhaar read from the card: the browser only ever holds the encrypted token. */
  applyAadhaar: (appId: string, applicantId: string, token: string) =>
    write(appId, 'POST', `/applications/${appId}/prefill/aadhaar`, { applicant_id: applicantId, token }),
}
