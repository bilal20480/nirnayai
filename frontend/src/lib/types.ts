// Shapes returned by the NIRNAY intake API (see backend/app/intake/service.py: present()).

export type Status = 'DRAFT' | 'SUBMITTED' | 'IN_PROCESSING' | 'WITHDRAWN' | 'EXPIRED' | 'ON_HOLD' | 'APPROVED' | 'DECLINED' | 'SANCTIONED'
export type Role = 'borrower' | 'underwriter' | 'credit_manager' | 'admin' | 'valuer'

export interface Option { value: string; label: string }

export interface Address {
  line1: string; line2?: string | null; landmark?: string | null; city: string
  district?: string | null; state: string; pincode: string
}

export interface Obligation {
  type: string; lender: string; emi: string; outstanding: string; months_remaining: number | null
}

export interface ConsentState { granted: boolean; notice_version: string; at: string }

export interface Applicant {
  id: string
  role: 'PRIMARY' | 'CO_APPLICANT'
  position: number
  relationship_to_primary: string | null
  full_name: string | null
  personal: Record<string, unknown> & {
    pan_masked: string | null; aadhaar_masked: string | null; mobile_masked: string | null; has_aadhaar: boolean
  }
  employment: Record<string, unknown>
  financials: Record<string, unknown> & { obligations?: Obligation[] }
  consents: Record<string, ConsentState | null>
  warnings: string[]
}

export interface PrecheckReason { code: string; message: string }
export interface Precheck {
  outcome: 'LIKELY_ELIGIBLE' | 'NEEDS_REVIEW' | 'LIKELY_INELIGIBLE'
  reasons: PrecheckReason[]
  indicative_rate_pa: string
  indicative_emi_paise: number
  household_income_paise: number
  existing_obligations_paise: number
  foir: string | null; foir_cap: string | null; ltv: string | null; ltv_cap: string | null
  max_by_income_paise: number; max_by_ltv_paise: number | null; max_eligible_paise: number
  tenure_used_months: number; max_tenure_by_age_months: number | null
  policy_version: string; disclaimer: string
}

export interface ChecklistItem {
  code: string; label: string; why: string; accepts: string[]
  scope: 'APPLICANT' | 'CASE'; applicant_id: string | null; applicant_name: string | null; status: string
}

export interface Summary {
  id: string; case_no: string; status: Status; product: string; purpose: string
  amount: string | null; tenure_months: number | null; primary_name: string | null; channel: string
  precheck_outcome: Precheck['outcome'] | null
  created_at: string; updated_at: string; submitted_at: string | null
}

export interface Application extends Summary {
  version: number
  owner_id: string
  loan: { product: string; purpose: string; amount: string | null; tenure_months: number | null; emi_day: number | null }
  property: Record<string, unknown> & { address?: Address | null }
  applicants: Applicant[]
  precheck: Precheck | null
  checklist: ChecklistItem[] | null
  policy_version: string | null
  allowed_actions: string[]
  closed_at: string | null
}

export interface HistoryEntry {
  from_status: Status | null; to_status: Status; action: string; actor_id: string; actor_role: string
  reason: string | null; at: string
}

export interface FormConfig {
  policy_version: string
  products: {
    value: string; label: string; purposes: Option[]
    limits: { min_amount: number; max_amount: number; min_tenure_months: number; max_tenure_months: number; indicative_rate_pa: string }
  }[]
  enums: Record<string, Option[]>
  states: string[]
  max_co_applicants: number
  age: { primary_min: number; primary_max: number; co_min: number; co_max: number }
  consents: {
    notice_version: string; rights: string
    purposes: { value: string; label: string; notice: string; required: boolean }[]
  }
}

export interface FieldError { field: string; message: string }

// ---- documents (Feature 2) ------------------------------------------------------------
export type DocStatus = 'QUEUED' | 'PROCESSING' | 'VERIFIED' | 'NEEDS_REVIEW' | 'REJECTED' | 'FAILED'
export type ItemStatus = 'PENDING' | 'PROCESSING' | 'VERIFIED' | 'NEEDS_REVIEW' | 'ACTION_NEEDED' | 'INCOMPLETE'

export interface DocFlag { code: string; severity: 'INFO' | 'MEDIUM' | 'HIGH'; message: string; detail?: Record<string, unknown> | null }

export interface DocSummary {
  id: string; checklist_code: string; applicant_id: string | null; status: DocStatus; detected_type: string | null
  original_name: string; media_type: string; size: number; page_count: number; message: string | null
  summary: Record<string, unknown> | null; flags: DocFlag[]; created_at: string; processed_at: string | null
  processing_ms: number | null; version: number
}

export interface DocField {
  name: string; display: string | null; confidence: number; page_no: number | null; bbox: number[] | null
  source: 'TEXT_LAYER' | 'OCR' | 'USER'; corrected_by: string | null; original_display: string | null; needs_review: boolean
}

export interface DocDetail extends DocSummary {
  fields: DocField[]
  pages: { page_no: number; method: string; mean_confidence: number | null }[]
  transactions: { row_no: number; date: string; narration: string; debit: number; credit: number; balance: number; reconciled: boolean }[]
  quality: Record<string, unknown> | null
  pdf_info: Record<string, unknown> | null
  masked_only: boolean
}

export interface ChecklistProgressItem extends ChecklistItem {
  status: ItemStatus; required_count: number; received_count: number; periods: string[]; documents: DocSummary[]
}

export interface DocumentsProgress { application_id: string; items: ChecklistProgressItem[]; verified: number; total: number; complete: boolean }

// ---- KYC (Feature 3) -------------------------------------------------------------------
export type KycStatus = 'NOT_STARTED' | 'IN_PROGRESS' | 'VERIFIED' | 'NEEDS_REVIEW' | 'FAILED' | 'REJECTED'
export type StepState = 'TODO' | 'DONE' | 'FAILED' | 'REVIEW'
export interface KycApplicant {
  applicant_id: string; name: string | null; role: string; status: KycStatus; method: string | null
  steps: { mobile: StepState; pan: StepState; identity: StepState; liveness: StepState; screening: StepState }
  reasons: { code: string; message: string; audience: string }[]
  face_score: number | null; face_verdict: string | null; identity_confidence: number | null
  risk_category: string | null; rekyc_due_on: string | null
  sources: Record<string, Record<string, unknown>>
  screening: { id: string; decision: string; best_score: number; candidates: { ref: string; list: string; name: string; aliases: string[]; score: number; dob: string; nationality: string | null; potential: boolean }[]; list_version: string; reviewed_by: string | null } | null
  mobile_masked: string | null; has_aadhaar: boolean; consents: Record<string, boolean>
  review: { by: string; note: string } | null
  liveness?: { passed: boolean; reasons: string[]; poses: string[] }
}
export interface KycOverview { application_id: string; applicants: KycApplicant[]; verified: number; total: number; complete: boolean }
