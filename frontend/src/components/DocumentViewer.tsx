import { useEffect, useState } from 'react'
import { ApiError, docs } from '../lib/api'
import { inr } from '../lib/format'
import type { DocDetail, DocField } from '../lib/types'
import { Banner, Button, Spinner } from './ui'

const FIELD_LABEL: Record<string, string> = {
  pan: 'PAN', name: 'Name', father_name: "Father's name", dob: 'Date of birth', yob: 'Year of birth', gender: 'Gender',
  aadhaar_last4: 'Aadhaar', address: 'Address', pincode: 'PIN code', passport_no: 'Passport no.', expiry: 'Valid until',
  epic_no: 'Voter ID no.', dl_no: 'Licence no.', employer: 'Employer', month: 'Month', gross_pay: 'Gross pay',
  total_deductions: 'Total deductions', net_pay: 'Net pay', certificate_no: 'TRACES certificate no.', tan: 'Employer TAN',
  employee_pan: 'Employee PAN', assessment_year: 'Assessment year', gross_salary: 'Gross salary', tds: 'Tax deducted (TDS)',
  acknowledgement_no: 'Acknowledgement no.', form: 'Form', gross_total_income: 'Gross total income', total_income: 'Total income',
  tax_paid: 'Tax paid', bank: 'Bank', account_no: 'Account no.', ifsc: 'IFSC', period_from: 'Statement from', period_to: 'Statement to',
  opening_balance: 'Opening balance', closing_balance: 'Closing balance', lender: 'Lender', loan_account: 'Loan account',
  emi: 'EMI', outstanding: 'Outstanding', gstin: 'GSTIN', period: 'Period', taxable_value: 'Taxable value',
  registration_no: 'Registration no.', document_date: 'Document date', pincodes: 'PIN codes found', largest_amount: 'Largest amount',
}
const MONEY = new Set(['gross_pay', 'total_deductions', 'net_pay', 'gross_salary', 'tds', 'gross_total_income', 'total_income', 'tax_paid',
  'opening_balance', 'closing_balance', 'emi', 'outstanding', 'taxable_value', 'largest_amount'])
const NOT_EDITABLE = new Set(['aadhaar_last4', 'account_no', 'loan_account', 'passport_no', 'epic_no', 'dl_no', 'pincodes', 'largest_amount'])

export function DocumentViewer({ docId, staff, canEdit, onClose }: { docId: string; staff: boolean; canEdit: boolean; onClose: () => void }) {
  const [d, setD] = useState<DocDetail | null>(null)
  const [page, setPage] = useState(1)
  const [img, setImg] = useState<string | null>(null)
  const [imgError, setImgError] = useState<string | null>(null)
  const [hover, setHover] = useState<string | null>(null)
  const [edits, setEdits] = useState<Record<string, string>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  useEffect(() => {
    docs.get(docId).then(setD).catch((e) => setMessage(e.message))
  }, [docId])

  useEffect(() => {
    let url: string | null = null
    setImg(null)
    setImgError(null)
    docs.pageImage(docId, page).then((u) => { url = u; setImg(u) }).catch((e) => setImgError(e instanceof ApiError ? e.message : 'No image'))
    return () => { if (url) URL.revokeObjectURL(url) }
  }, [docId, page])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const save = async () => {
    if (!d) return
    setBusy(true)
    setErrors({})
    try {
      setD(await docs.correct(d.id, d.version, edits))
      setEdits({})
      setMessage('Saved. Thank you for confirming.')
    } catch (e) {
      if (e instanceof ApiError && e.errors.length) setErrors(Object.fromEntries(e.errors.map((x) => [x.field, x.message])))
      setMessage(e instanceof ApiError ? e.message : 'Could not save.')
    } finally {
      setBusy(false)
    }
  }

  const fields = d?.fields ?? []
  const boxes = fields.filter((f) => f.bbox && (f.page_no ?? 1) === page)
  const show = (f: DocField) => (f.display && MONEY.has(f.name) ? inr(f.display) : f.display ?? '—')

  return (
    <div className="fixed inset-0 z-50 flex items-stretch justify-center bg-brand-900/50 p-2 sm:p-6" role="dialog" aria-modal="true" aria-label="Document details"
      onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="flex w-full max-w-6xl flex-col overflow-hidden rounded-2xl bg-white shadow-xl">
        <header className="flex items-center justify-between border-b border-brand-100 px-5 py-3">
          <div className="min-w-0">
            <p className="truncate font-semibold text-brand-900">{d?.original_name ?? 'Document'}</p>
            {d && <p className="text-xs text-slate-500">{d.detected_type?.replace(/_/g, ' ').toLowerCase()} · {d.page_count} page(s) · checked in {((d.processing_ms ?? 0) / 1000).toFixed(1)} s</p>}
          </div>
          <button onClick={onClose} className="rounded-lg px-3 py-1 text-sm font-semibold text-brand-700 hover:bg-brand-50" aria-label="Close">Close ✕</button>
        </header>
        {!d ? <Spinner /> : (
          <div className="grid min-h-0 flex-1 overflow-auto md:grid-cols-[1.2fr_1fr]">
            <div className="border-b border-brand-100 bg-slate-50 p-4 md:border-b-0 md:border-r">
              {d.pages.length > 1 && (
                <div className="mb-2 flex gap-1">
                  {d.pages.map((p) => (
                    <button key={p.page_no} onClick={() => setPage(p.page_no)}
                      className={`rounded px-2 py-0.5 text-xs font-semibold ${p.page_no === page ? 'bg-brand-700 text-white' : 'bg-white text-brand-700'}`}>{p.page_no}</button>
                  ))}
                </div>
              )}
              <div className="relative inline-block max-w-full">
                {img ? <img src={img} alt={`Page ${page} of ${d.original_name}`} className="max-h-[70vh] max-w-full rounded border border-brand-100 bg-white" />
                  : imgError ? <p className="p-6 text-sm text-slate-600">{imgError}</p> : <Spinner label="Loading page…" />}
                {img && boxes.map((f) => {
                  const [x0, y0, x1, y1] = f.bbox!
                  return <div key={f.name} className={`pointer-events-none absolute rounded border-2 transition ${hover === f.name ? 'border-brand-500 bg-brand-500/15' : f.needs_review ? 'border-amber-400/80' : 'border-transparent'}`}
                    style={{ left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%` }} />
                })}
              </div>
              {d.masked_only && <p className="mt-2 text-xs text-slate-600">Aadhaar: only a masked copy is stored (first 8 digits and QR code hidden), as UIDAI rules require.</p>}
            </div>

            <div className="space-y-5 p-5">
              {message && <Banner kind={message.startsWith('Saved') ? 'success' : 'error'}>{message}</Banner>}
              {d.flags.filter((f) => f.severity !== 'INFO' || staff).map((f, i) => (
                <div key={i} className={`rounded-lg border px-3 py-2 text-sm ${f.severity === 'HIGH' ? 'border-red-200 bg-red-50 text-red-800' : f.severity === 'MEDIUM' ? 'border-amber-200 bg-amber-50 text-amber-900' : 'border-emerald-200 bg-emerald-50 text-emerald-800'}`}>
                  {f.message}
                </div>
              ))}

              <section>
                <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-brand-700">What we read</h3>
                {fields.length === 0 ? <p className="text-sm text-slate-600">No details to read from this document.</p> : (
                  <dl className="space-y-2">
                    {fields.map((f) => {
                      const editable = canEdit && !NOT_EDITABLE.has(f.name) && (d.status === 'NEEDS_REVIEW' || d.status === 'VERIFIED')
                      return (
                        <div key={f.name} onMouseEnter={() => setHover(f.name)} onMouseLeave={() => setHover(null)}
                          className={`rounded-lg border px-3 py-2 ${f.needs_review ? 'border-amber-300 bg-amber-50/60' : 'border-brand-100'}`}>
                          <dt className="flex justify-between text-xs text-slate-500">
                            <span>{FIELD_LABEL[f.name] ?? f.name}</span>
                            <span>{f.source === 'USER' ? `confirmed by ${f.corrected_by}` : `${Math.round(f.confidence * 100)}% sure`}</span>
                          </dt>
                          {editable && (f.needs_review || f.name in edits) ? (
                            <div>
                              <input className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-sm" aria-label={FIELD_LABEL[f.name] ?? f.name}
                                value={edits[f.name] ?? f.display ?? ''} onChange={(e) => setEdits({ ...edits, [f.name]: e.target.value })} />
                              {errors[f.name] && <p className="text-xs text-red-700">{errors[f.name]}</p>}
                            </div>
                          ) : (
                            <dd className="flex items-center justify-between text-[15px] text-slate-900">
                              <span>{show(f)}</span>
                              {editable && <button className="text-xs font-semibold text-brand-700" onClick={() => setEdits({ ...edits, [f.name]: f.display ?? '' })}>Correct</button>}
                            </dd>
                          )}
                          {f.original_display && f.source === 'USER' && <p className="text-xs text-slate-500">Read as: {f.original_display}</p>}
                        </div>
                      )
                    })}
                  </dl>
                )}
                {canEdit && fields.some((f) => f.needs_review) && Object.keys(edits).length === 0 && (
                  <p className="mt-2 text-xs text-slate-600">Highlighted details were hard to read. Check them against the page and correct if needed.</p>
                )}
                {Object.keys(edits).length > 0 && (
                  <div className="mt-3 flex gap-2">
                    <Button onClick={save} busy={busy}>Save</Button>
                    <Button variant="ghost" onClick={() => { setEdits({}); setErrors({}) }}>Cancel</Button>
                  </div>
                )}
              </section>

              {staff && d.transactions.length > 0 && (
                <section>
                  <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-brand-700">Transactions ({d.transactions.length})</h3>
                  <div className="max-h-72 overflow-auto rounded border border-brand-100">
                    <table className="w-full text-xs">
                      <thead className="sticky top-0 bg-brand-50 text-left"><tr><th className="p-1.5">Date</th><th>Narration</th><th className="text-right">Debit</th><th className="text-right">Credit</th><th className="p-1.5 text-right">Balance</th></tr></thead>
                      <tbody>
                        {d.transactions.map((t) => (
                          <tr key={t.row_no} className={t.reconciled ? '' : 'bg-red-50 text-red-800'}>
                            <td className="p-1.5">{t.date}</td><td className="max-w-40 truncate" title={t.narration}>{t.narration}</td>
                            <td className="text-right">{t.debit ? inr(t.debit) : ''}</td><td className="text-right">{t.credit ? inr(t.credit) : ''}</td>
                            <td className="p-1.5 text-right">{inr(t.balance)}{!t.reconciled && ' ⚠'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
              {staff && d.pdf_info && (
                <section className="text-xs text-slate-600">
                  <h3 className="mb-1 text-sm font-semibold uppercase tracking-wide text-brand-700">File details</h3>
                  <p>Producer: {String(d.pdf_info.producer ?? '—')} · Creator: {String(d.pdf_info.creator ?? '—')}</p>
                  <p>Created: {String(d.pdf_info.created ?? '—')} · Modified: {String(d.pdf_info.modified ?? '—')} · Saves: {String(d.pdf_info.eof_markers ?? 1)}</p>
                </section>
              )}
              {staff && !d.masked_only && (
                <Button variant="secondary" onClick={async () => { try { await docs.reprocess(d.id); onClose() } catch (e) { setMessage(e instanceof Error ? e.message : 'Failed') } }}>Re-run checks</Button>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
