import assert from 'node:assert/strict'
import { test } from 'node:test'
import * as D from '../src/lib/voice/dialogue.ts'

const enums = {
  gender: [{ value: 'MALE', label: 'Male' }, { value: 'FEMALE', label: 'Female' }, { value: 'TRANSGENDER', label: 'Transgender' }],
  marital_status: [{ value: 'SINGLE', label: 'Single' }, { value: 'MARRIED', label: 'Married' }, { value: 'DIVORCED', label: 'Divorced' }, { value: 'WIDOWED', label: 'Widowed' }],
  residence_type: [{ value: 'OWNED', label: 'Owned' }, { value: 'RENTED', label: 'Rented' }, { value: 'FAMILY_OWNED', label: 'Family Owned' }, { value: 'EMPLOYER_PROVIDED', label: 'Employer Provided' }],
  employment_type: [{ value: 'SALARIED', label: 'Salaried' }, { value: 'SELF_EMPLOYED_PROFESSIONAL', label: 'Self-employed professional' },
    { value: 'SELF_EMPLOYED_BUSINESS', label: 'Self-employed business' }, { value: 'PENSIONER', label: 'Pensioner' }, { value: 'NOT_EARNING', label: 'Not earning' }],
  organisation_type: ['GOVERNMENT', 'PSU', 'MNC', 'PUBLIC_LIMITED', 'PRIVATE_LIMITED', 'LLP', 'PARTNERSHIP', 'PROPRIETORSHIP', 'OTHER'].map((v) => ({ value: v, label: v.replace('_', ' ').toLowerCase() })),
  property_type: ['APARTMENT', 'INDEPENDENT_HOUSE', 'VILLA', 'PLOT', 'COMMERCIAL_SHOP', 'COMMERCIAL_OFFICE', 'INDUSTRIAL'].map((v) => ({ value: v, label: v.replace('_', ' ').toLowerCase() })),
}
const ctx: D.Ctx = { lang: 'en', enums, states: ['Maharashtra', 'Karnataka', 'Delhi', 'Uttar Pradesh', 'West Bengal'],
  limits: { min_amount: 100000, max_amount: 100000000, min_tenure_months: 12, max_tenure_months: 360 } }
const q = (f: string) => { const x = D.questionFor(f, ctx); assert.ok(x, f); return x! }
const hear = (f: string, t: string) => q(f).parse(t)?.value ?? null

test('every field the server can report has a question (except consents)', () => {
  const fields = ['loan/amount', 'loan/tenure_months', 'property/identified', 'property/transaction_type', 'property/property_type', 'property/value',
    'property/address', 'property/occupancy', 'property/construction_cost', 'property/stamp_duty_and_registration',
    ...['first_name', 'last_name', 'date_of_birth', 'gender', 'marital_status', 'current_address', 'residence_type', 'pan', 'mobile', 'email', 'permanent_address', 'relationship_to_primary']
      .map((k) => `applicants/0/personal/${k}`),
    ...['employment_type', 'employer_name', 'organisation_type', 'months_in_current_job', 'total_experience_months', 'business_name', 'business_vintage_months', 'annual_turnover', 'profession']
      .map((k) => `applicants/0/employment/${k}`),
    'applicants/0/financials/net_monthly_income', 'applicants/0/financials/gross_monthly_income']
  for (const f of fields) { const x = D.questionFor(f, ctx); assert.ok(x, f); assert.ok(x.ask.en && x.ask.hi, f) }
  assert.equal(D.questionFor('applicants/0/consents/BUREAU_PULL', ctx), null)
})

test('answers become PATCH bodies the server accepts', () => {
  assert.deepEqual(q('loan/amount').save(hear('loan/amount', 'forty five lakh')), { section: 'loan', body: { amount: '4500000' } })
  assert.deepEqual(q('loan/tenure_months').save(hear('loan/tenure_months', '20')), { section: 'loan', body: { tenure_months: 240 } })
  assert.equal(hear('loan/tenure_months', '45 years'), null) // above the product maximum
  assert.equal(hear('loan/amount', '20 crore'), null) // above ₹10 crore
  assert.deepEqual(q('applicants/0/personal/date_of_birth').save(hear('applicants/0/personal/date_of_birth', '15 may 1990')),
    { section: 'personal', applicant: 0, body: { date_of_birth: '1990-05-15' } })
  assert.equal(hear('applicants/0/personal/marital_status', 'I am not married'), 'SINGLE')
  assert.equal(hear('applicants/0/personal/marital_status', 'शादीशुदा'), 'MARRIED')
  assert.equal(hear('applicants/0/personal/residence_type', 'we live on rent'), 'RENTED')
  assert.equal(hear('applicants/0/employment/employment_type', 'I have a job'), 'SALARIED')
  assert.equal(hear('applicants/0/employment/employment_type', 'मेरा अपना बिजनेस है'), 'SELF_EMPLOYED_BUSINESS')
  assert.equal(hear('applicants/0/employment/organisation_type', 'it is a multinational'), 'MNC')
  assert.equal(hear('applicants/0/financials/net_monthly_income', 'one lakh twenty thousand'), 120000)
  assert.equal(hear('applicants/0/financials/net_monthly_income', '85'), 85000) // bare small number = thousands
  assert.equal(hear('property/property_type', 'a flat'), 'APARTMENT')
  assert.deepEqual(q('applicants/0/personal/permanent_address').save('yes'), { section: 'personal', applicant: 0, body: { permanent_same_as_current: true } })
  assert.equal(q('applicants/0/personal/pan').say!('ABCPS1234K', 'en'), 'A B C P S 1 2 3 4 K')
  assert.equal(q('applicants/1/personal/first_name').ask.en.includes("co-applicant 1's"), true)
})

test('addresses: PIN first, state inferred from the PIN, then city and street', () => {
  assert.equal(D.stateFromPin('411001'), 'Maharashtra')
  assert.equal(D.stateFromPin('560001'), 'Karnataka')
  assert.equal(D.stateFromPin('110001'), 'Delhi')
  assert.equal(D.stateFromPin('403001'), 'Goa')
  assert.equal(D.stateFromPin('790001'), null) // north-east circle spans several states: ask
  const parts = D.addressParts(ctx)
  assert.deepEqual(parts.map((p) => p.part), ['pincode', 'state', 'city', 'line1'])
  assert.deepEqual(D.addressParts(ctx, { pincode: '411001', state: 'Maharashtra' }).map((p) => p.part), ['city', 'line1'])
  const state = parts[1]
  assert.equal(state.parse('उत्तर प्रदेश')?.value, 'Uttar Pradesh')
  assert.equal(state.parse('west bengal')?.value, 'West Bengal')
  assert.equal(parts[2].parse('pune')?.value, 'Pune')
  assert.deepEqual(q('property/address').save({ line1: 'x' }), { section: 'property', body: { address: { line1: 'x' } } })
})

test('conversation order: loan, applicant identity → contact → address → work → income, then property; consents split out', () => {
  const missing = ['property/value', 'applicants/0/financials/net_monthly_income', 'applicants/0/personal/pan', 'loan/tenure_months',
    'applicants/1/personal/first_name', 'applicants/0/personal/first_name', 'loan/amount', 'applicants/0/consents/BUREAU_PULL', 'applicants/0/employment/employment_type']
  assert.deepEqual(D.order(missing.filter((f) => !f.includes('/consents/'))), ['loan/amount', 'loan/tenure_months', 'applicants/0/personal/first_name',
    'applicants/0/personal/pan', 'applicants/0/employment/employment_type', 'applicants/0/financials/net_monthly_income',
    'applicants/1/personal/first_name', 'property/value'])
  assert.deepEqual(D.consentsNeeded(missing), [[0, 'BUREAU_PULL']])
})
