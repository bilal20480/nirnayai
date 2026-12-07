# Feature 2 — Document Upload, OCR and Extraction: Research and Design

Status: **built and tested** (see §12 for what changed during the build).
Builds on Feature 1: every submitted case already has a **document checklist** tailored to the applicant
profile (`applications.checklist`). Feature 2 fills that checklist with real, verified data.

---

## 1. What this feature does

| # | Capability |
|---|---|
| 2.1 | Upload a file against a checklist item (PDF, JPG, PNG; phone photos included), with a progress bar and retry. |
| 2.2 | Safe intake: type sniffing plus strict parsing, size, page and pixel limits, no active PDF content. Images are re-encoded, which also strips EXIF/GPS. |
| 2.3 | Encrypted, content-addressed storage. The same file is stored once. Retention follows the PMLA 5-year rule. |
| 2.4 | Quality gate: too blurry, too dark, too small or cut off → instant "please retake" message before any OCR. |
| 2.5 | **Text-layer first**: digital PDFs (e-statements, Form 16, ITR) are read directly and never OCR'd. OCR runs only on scans and photos. |
| 2.6 | OCR with **RapidOCR** (PaddleOCR PP-OCR models on ONNX Runtime, CPU). |
| 2.7 | Checks the file really is the document claimed (a PAN card uploaded as a "salary slip" is flagged). |
| 2.8 | Field extraction per document type, each field with a confidence score and its location (page + box) for review. |
| 2.9 | **Aadhaar masking**: the first 8 digits are blacked out in the stored image. Only the last 4 are kept. |
| 2.10 | Bank statements: password-protected PDFs supported (the password is never stored). Transactions are parsed and the **running balance is reconciled**. |
| 2.11 | Authenticity signals: PDF producer/editor, edit history, ModDate after the statement period, digital signature validity (Form 16, e-statements). |
| 2.12 | Duplicate detection: exact (SHA-256) and near-duplicate (perceptual hash) across **all** applications, which catches a recycled document. |
| 2.13 | Cross-check against the application: PAN, name, DOB, employer, declared income → list of mismatches. |
| 2.14 | Review screen: the borrower confirms or corrects low-confidence fields. Every correction is logged. |
| 2.15 | Checklist status per item: `PENDING → UPLOADED → PROCESSING → VERIFIED / NEEDS_REVIEW / REJECTED`, plus events for later features. |

**Out of scope (later features)**
- Live PAN/Aadhaar verification against government sources, CKYC, DigiLocker pull (Feature 3).
- Account Aggregator bank data (Feature 4).
- Income computation from parsed statements (Feature 5).
- Legal and technical property opinion (Feature 6).
- Graph-level fraud linking (Feature 8).

Feature 2 produces the clean, structured inputs those features need.

---

## 2. Rules that shape the design

| Rule | Design response |
|---|---|
| **Aadhaar masking before storage.** Aadhaar (Authentication and Offline Verification) Regulations 2021, reg. 14(1)(mb): the first 8 digits must be redacted before storing copies. The RBI KYC Directions 2025 carry the same duty, and OCR pipelines must store masked values. | The worker finds the 12-digit number (Verhoeff-checked), **paints over the first 8 digits** on every page image, and stores only the masked rendition. The original bytes are never written to permanent storage. They are processed in a temp file that is deleted in a `finally` block. The QR code on an Aadhaar is masked too (it carries personal data). |
| **KYC record retention (PMLA s.12; KYC Directions 2025 Ch. VII).** Identity records are kept 5 years after the relationship ends; transaction records 5 years from the transaction. DPDP s.8(7) defers to these laws but expects deletion once they expire. | Every stored file has `retention_class` and `retain_until` (set when the case closes or the loan ends). A purge job deletes files and blobs whose time has passed. Documents of withdrawn or expired applications that never became loans get a shorter, configurable period. |
| **DigiLocker *issued* documents are "equivalent e-documents"** (RBI KYC amendment, Jan 2020). Self-uploaded documents do not have that status. | Data model field `source`: `UPLOAD` (Feature 2) or `DIGILOCKER` (Feature 3). Only DigiLocker-issued documents can skip manual review. |
| **DPDP purpose limitation.** | Documents are used only under the consents recorded in Feature 1 (credit assessment, KYC). The DigiLocker pull needs the `DIGILOCKER` consent (Feature 3). |
| **Data localisation (RBI).** | Blobs live in local encrypted storage now, and in S3 ap-south-1 (Mumbai) in production. |

---

## 3. Documents and what we extract

| Document (checklist code) | Usual source | Key fields | Built-in validity checks |
|---|---|---|---|
| PAN card (`PAN_CARD`) | Photo / scan | PAN, name, father's name, DOB | PAN regex with entity type `P`; PAN equals application PAN (blind-index compare); name fuzzy match; DOB equal |
| Aadhaar, masked (`ADDRESS_PROOF`) | Photo / e-Aadhaar PDF | Last 4 digits, name, DOB/YOB, gender, address, PIN | Verhoeff on the full number before masking; last 4 equal the vault's last 4; PIN matches the address |
| Passport / Voter ID / DL (`ADDRESS_PROOF`) | Photo | Number, name, DOB, address, expiry | Format regex per type; expiry date in the future |
| Salary slip ×3 (`SALARY_SLIPS_3M`) | PDF / photo | Employer, month, gross, deductions, net, PAN | Gross − deductions = net (±₹1); month sequence covers the last 3 months; employer matches the application |
| Form 16 (`FORM_16_2Y`) | Digital PDF | TRACES certificate no., employer TAN, employee PAN, AY, gross salary, TDS | Digital signature valid; PAN equal; certificate no. captured for TRACES verification later |
| ITR + computation (`ITR_3Y`) | Digital PDF | AY, PAN, gross total income, tax paid, acknowledgement no. | PAN equal; 3 consecutive AYs |
| Bank statement (`BANK_STATEMENT_6M` / `12M`) | e-statement PDF (often password-protected) / scan | Bank, account no. (masked), IFSC, period, opening/closing balance, **transactions** | **Running-balance reconciliation on every row**; period covers 6 or 12 months; producer is a known bank system; IFSC matches the application |
| GST returns, business proof, financials | PDF | GSTIN, period, turnover | GSTIN check character; embedded PAN equal |
| Property papers (allotment letter, agreement, title deed, EC, approved plan, tax receipt…) | PDF / scan | Doc type, date, parties' names, property address, value / registration no. where printed | Address PIN equals application PIN; buyer name in the parties list. Deep legal review is Feature 6. |

---

## 4. Pipeline and efficiency choices

n = number of stored documents, b = file size in bytes, p = pages, w×h = pixels.

```
 browser ──upload──► API (stream, hash, sniff, limits) ──► temp file ──► job row (same txn as document row)
                                                                    │
                       OCR worker process (1 per machine, ORT 4 threads) ◄── claims jobs (lease)
                                                                    │
   sanitize/re-encode → quality gate → text layer? ─yes─► text ─┐
                                            └─no──► OCR ─────────┤
                     classify (Aho-Corasick) → extract (anchors + validators) → mask Aadhaar
                     → authenticity signals → perceptual hash / duplicates → cross-check
                     → encrypt + store rendition → result rows → checklist status → outbox event
```

### 4.1 Upload: streaming, one pass, constant memory
- The request body is streamed to a temp file in 64 KB chunks. **SHA-256 is computed in the same pass**: O(b) time and **O(1) memory**, whatever the file size. Nothing is loaded fully into RAM.
- A hard cap is enforced *while streaming* (default 15 MB per file), so an oversized upload is cut off at 15 MB, not after it has all arrived.
- The client also sends the SHA-256 (computed with Web Crypto). If a file with that hash is already stored for this applicant, the upload short-circuits: **no bytes sent twice** (O(log n) index lookup).

### 4.2 Safe intake (OWASP File Upload Cheat Sheet)
- Allow-list: PDF, JPEG, PNG (HEIC from iPhones is converted in the browser). **Magic bytes and a strict parse**, not the extension or the Content-Type header (OWASP: a signature check alone is easy to bypass).
- Images: Pillow with `MAX_IMAGE_PIXELS` = 40 MP (decompression-bomb guard), `verify()` then a full decode, then **re-encoding** to PNG/JPEG. This drops any trailing payload and strips EXIF (GPS location, device) for privacy.
- PDFs: opened with pdfium. Rejected if they carry `/JavaScript`, `/JS`, `/OpenAction`, `/Launch`, `/EmbeddedFile` or `/RichMedia`, or exceed 50 pages. Encrypted PDFs prompt for the password (bank e-statements); the password is used in memory only.
- Server-generated storage names (never the user's filename); the original name is kept only as display text.

### 4.3 Storage: content-addressed and encrypted
- Blob key = SHA-256 of the **stored rendition** (the sanitized, masked version), so identical content is stored once: O(1) dedupe.
- Each blob is encrypted with **AES-256-GCM** using a per-blob data key, wrapped by the master key (envelope encryption, the same pattern as S3 SSE-KMS). Rotating the master key re-wraps small keys, not gigabytes of files.
- Storage interface: `LocalEncryptedStore` (folder under `data/blobs/ab/cd/<sha>`, 2-level fan-out to keep directories small) now; an S3 implementation later without code changes elsewhere.

### 4.4 Work queue: never OCR inside the web request
- OCR is CPU-heavy (about 1 s per page), so it runs in a **separate worker process**, not the API. The API returns `202 Accepted` immediately, and the UI polls one cheap status endpoint (`ETag`/`304` when nothing changed).
- Jobs table with **lease-based claiming**: `UPDATE … SET leased_until = now + 120 s WHERE id = (SELECT … WHERE status='QUEUED' OR leased_until < now ORDER BY priority, created_at LIMIT 1) RETURNING …`. On PostgreSQL this becomes `FOR UPDATE SKIP LOCKED`. A crashed worker's job is re-claimed when its lease expires. Claiming is O(log n) via a partial index on queued jobs.
- The job row is created **in the same transaction** as the document row (same idea as the Feature 1 outbox), so no upload can be lost between "saved" and "queued".
- Priority: identity documents first (they unblock KYC), then income, then property.

### 4.5 Do less work: text layer first, OCR only when needed
- For each PDF page, the text is extracted with pypdfium2 (about 4 ms per document in published benchmarks). If a page has fewer than 40 meaningful characters, it is rendered and OCR'd; otherwise OCR is skipped. **Most bank statements, Form 16s and ITRs are digital, so they skip OCR completely.**
- Rendering is done only for pages that need OCR, and only at the resolution OCR needs (below).

### 4.6 OCR engine: RapidOCR (measured on this laptop)
Machine: Intel i5-13500H (12 cores / 16 threads), 16 GB RAM, **no GPU**, Python 3.14.

| Option | Verdict |
|---|---|
| **PaddleOCR (paddlepaddle runtime)** | ❌ No Python 3.14 wheel. The PaddlePaddle runtime is also about 1 GB, and paddleocr.dev reports `paddlepaddle 3.3.1` crashing PaddleOCR 3.7/3.8 on CPU. |
| **RapidOCR 3.10 + ONNX Runtime 1.32** | ✅ Installs on 3.14 (wheels checked). Runs the **same PaddleOCR PP-OCR models** (v6 by default) on ONNX Runtime; models are about 31 MB. Published tests: 100% vs 98% label accuracy at half the time of the paddleocr package. |
| Tesseract 5 | Not installed (needs a system binary). Strong on clean printed books, weaker on phone photos. RapidOCR scored 64 vs 44 on handwriting. Can be added behind the same interface if ever needed. |
| docTR / EasyOCR (PyTorch) | Install on 3.14 but pull in PyTorch (~200 MB+) and are slower on CPU. Not worth it. |

**Own benchmark** (synthetic salary slip / PAN card, median of 3 runs, `_bench/bench.py`):

| Setting | Salary slip, 1 page | Key fields read |
|---|---|---|
| ONNX Runtime default threads, 1654 px wide | 2.43 s | 3 / 4 |
| **4 threads, 1240 px wide (≈150 DPI A4)** | **1.09 s** | **4 / 4** |
| 8 threads, 1240 px | 1.39 s | 4 / 4 |
| PAN card photo, default threads | 1.66 s | all, mean confidence 0.997 |
| Blurred (σ 1.2) + skewed 2.5° slip | 2.46 s | 4 / 4, confidence 0.996 |

Takeaways:
- **Thread count must be set explicitly.** The default oversubscribes this hybrid CPU and runs about 2× slower, as the ONNX Runtime docs warn.
- A smaller input (long side about 1240–1600 px) was **faster and as accurate**. Pages are rendered or downscaled to that size, never above it.
- One worker with 4 ORT threads leaves the remaining cores for the API. Throughput is about 50–60 OCR pages per minute; a typical case (about 15 scanned pages) takes about 15 s in the background.
- The OCR session is created **once per worker process** and reused (model load paid once).

### 4.7 Quality gate before OCR (cheap checks first)
Run on a ≤ 1000 px downscaled grey copy, O(w·h) on the small copy:

| Check | Method | Fails when |
|---|---|---|
| Resolution | Pixel size | Long side < 800 px |
| Blur | Variance of the Laplacian | Below a threshold (calibrated on sample photos) |
| Exposure | Histogram | > 40% near-black or near-white |
| Cropping | Text boxes touching 2+ edges | After OCR (flag only) |

A failed gate returns "Retake: the photo is blurry", **without spending about 1 s of OCR**.

### 4.8 Is it the right document? Aho-Corasick keyword matching
- Each type has anchor phrases ("Permanent Account Number", "INCOME TAX DEPARTMENT", "Form No. 16", "Statement of Account", "Opening Balance", "Unique Identification Authority", …).
- All anchors for all types go into **one Aho-Corasick automaton** (`pyahocorasick`, BSD, 3.14 wheel available). One pass over the text finds every anchor of every type: **O(text + matches)**, instead of O(types × text) with separate regexes.
- Score per type = weighted anchors found. If the best type differs from the checklist slot, the document is flagged `WRONG_DOCUMENT_TYPE` (the borrower sees "This looks like a PAN card, not a salary slip").

### 4.9 Field extraction: anchors + layout + validators (no heavy model)
- OCR returns text boxes with coordinates. For a label such as "Net Pay", the value is the nearest box **to the right on the same line, or directly below**. Boxes are sorted by (line, x) once (O(k log k) for k boxes); each lookup is then a short scan.
- Every candidate value passes through the Feature 1 validators (PAN regex, Verhoeff, IFSC, GSTIN check character, Indian money format, dates). **A value that fails validation is discarded, not stored**, which removes most OCR misreads.
- Confidence = OCR score × validator pass × anchor agreement. Fields below 0.85 go to the review screen.
- Why not LayoutLMv3 (named in our deck)? Its licence is **CC BY-NC-SA 4.0, non-commercial only**, and fine-tunes inherit it, so a lender cannot use it. Commercial alternatives (LiLT, Donut, MIT) need labelled training data we don't have and a GPU to be fast. Rules plus validators are faster, explainable and good enough for these fixed-format Indian documents. A model can be added later behind the same `Extractor` interface. **The deck's tech-stack slide should be updated.**

### 4.10 Bank statements: parse rows, reconcile balances (O(rows))
- From the text layer (or OCR boxes), lines are grouped into rows by y-coordinate and columns are mapped by header x-positions (Date, Narration, Ref, Debit, Credit, Balance).
- **Reconciliation:** for every row, `balance[i-1] − debit[i] + credit[i] = balance[i]` (±₹0.01). Editing a single amount breaks every later row, so this is the strongest tamper signal, at O(rows) time and O(1) extra space. Page breaks are handled by carrying the balance forward.
- Output: transactions table (date, narration, amount, direction, balance) for Feature 5 (salary credits, EMI debits, bounces), plus period coverage and opening/closing balance.

### 4.11 Authenticity signals (cheap, metadata only)
| Signal | Source | Weight |
|---|---|---|
| Producer/Creator is a consumer editor (iLovePDF, Smallpdf, Foxit PhantomPDF editor, LibreOffice, Word, Canva…) instead of a bank/payroll system | PDF info dictionary | High |
| `ModDate` later than the statement period end | PDF info | High |
| More than one incremental update (multiple `%%EOF`/xref sections) | Byte scan, O(b) | Medium |
| Digital signature present but invalid or covering only part of the file | **pyHanko** (MIT) | High |
| Valid signature from the expected signer (TRACES/employer DSC on Form 16, bank on e-statement) | pyHanko | Strong *positive* signal |
| Balance reconciliation breaks | §4.10 | High |
| Fonts on amount cells differ from the rest of the page | pdfium font info | Medium |

These raise **flags for the underwriter, not automatic rejection**. One signal alone is not proof (published guides agree: "the pattern is what matters").

### 4.12 Duplicates across applications
- **Exact:** unique index on the SHA-256 of the original upload: O(log n). This catches the same file reused in another person's application.
- **Near-duplicate:** a 64-bit **dHash** of each page image (re-saved, re-compressed or slightly blurred copies stay within a few bits). Measured here: the same PAN card re-saved and blurred = **0 bits** apart; a different document = **26 bits**.
- Searching "any hash within 3 bits" over all documents by scanning is O(n). Instead we use **multi-index hashing**: split the 64 bits into 4 bands of 16 and index each band. By the pigeonhole principle, two hashes within 3 bits must share at least one identical band. A lookup touches 4 index probes plus a few candidates, so it is **O(log n + candidates)** instead of O(n). Threshold: ≤ 6 bits = likely duplicate (flag), calibrated on real samples.
- Same document **in the same application** (e.g. uploaded twice) is normal and simply deduplicated. Same document **in a different applicant's case** is flagged `DOCUMENT_REUSED` for Feature 8.

### 4.13 Cross-check against the application
| Check | Method | Cost |
|---|---|---|
| PAN on document = PAN in application | HMAC both and compare blind indexes (no decryption) | O(1) |
| Name | `rapidfuzz` token-sort ratio on normalised names (handles initials and order, "SHARMA RAHUL" vs "Rahul Sharma"); ≥ 90 match, 75–90 review | O(len²), len ≤ 100 |
| DOB / YOB | Exact (YOB for older Aadhaar) | O(1) |
| Employer | Fuzzy match against `employment.employer_name` | O(len²) |
| Income | Average net pay from slips vs declared net income; > 10% gap → flag | O(slips) |
| Address PIN | Equal to application PIN | O(1) |

---

## 5. Licences (all checked for Python 3.14 wheels on this machine)

| Library | Purpose | Licence | Note |
|---|---|---|---|
| rapidocr 3.10 + onnxruntime 1.32 | OCR | Apache-2.0 / MIT | PP-OCR models Apache-2.0 |
| pypdfium2 5.15 | PDF text, render, metadata | Apache-2.0 / BSD-3 | **Instead of PyMuPDF (AGPL-3.0)**: a closed product would have to open-source itself or buy a licence |
| Pillow 13, numpy 2.5, opencv-headless 5.1 | Images, quality gate | HPND / BSD / Apache-2.0 | |
| pyhanko 0.38 | PDF signature validation | MIT | |
| zxing-cpp 3.2 | QR detection (to mask the Aadhaar QR) | Apache-2.0 | |
| imagehash 4.3 | dHash | BSD-2 | |
| pyahocorasick 2.3 | Multi-keyword matching | BSD-3 | |
| rapidfuzz 3.14 | Name matching | MIT | |
| python-multipart 0.0.34 | Streaming uploads in FastAPI | Apache-2.0 | |
| ~~LayoutLMv3~~ | — | CC BY-NC-SA 4.0 | **Not usable commercially** |

---

## 6. Data model (new tables)

| Table | Purpose | Key indexes |
|---|---|---|
| `documents` | One row per upload: application, applicant, checklist code, declared type, detected type, status, original name, size, page count, `upload_sha256`, `blob_sha256`, source, `retain_until`, timestamps | (application_id, checklist_code); UNIQUE-ish lookup (upload_sha256); (status) |
| `document_pages` | Per page: number, text-layer or OCR, quality metrics, dHash, 4 band columns | (dhash_b0) … (dhash_b3) for multi-index lookup |
| `document_fields` | Extracted field: name, value (sensitive values encrypted or blind-indexed), confidence, page, bbox, `source` (OCR / TEXT / USER), `corrected_by` | (document_id) |
| `document_flags` | Code (`WRONG_DOCUMENT_TYPE`, `BALANCE_MISMATCH`, `EDITED_PDF`, `DOCUMENT_REUSED`, `NAME_MISMATCH`, `LOW_QUALITY`…), severity, detail | (document_id); (code) |
| `bank_transactions` | Parsed statement rows (date, narration, debit/credit paise, balance paise) | (document_id, row_no) |
| `jobs` | Work queue: kind, document_id, status, priority, attempts, leased_until, last_error | Partial (priority, created_at) WHERE status = 'QUEUED' |
| `blobs` | sha256 → wrapped data key, size, ref count | PK(sha256) |

The Feature 1 outbox gets new events: `document.uploaded`, `document.processed`, `document.flagged`, `checklist.completed`.

---

## 7. API

| Method | Path | Purpose |
|---|---|---|
| POST | `/applications/{id}/documents` | Multipart streaming upload (`checklist_code`, `applicant_id`, optional `pdf_password`, client SHA-256). Returns `202` + document id. Idempotent on the content hash. |
| GET | `/applications/{id}/documents` | Documents + checklist progress (supports ETag/304 for cheap polling). |
| GET | `/documents/{doc_id}` | Status, extracted fields (masked), flags, per-page quality. |
| GET | `/documents/{doc_id}/pages/{n}/image` | Decrypted **masked** rendition, streamed, short-lived signed URL, `Cache-Control: private, no-store`. |
| PATCH | `/documents/{doc_id}/fields` | Borrower confirms or corrects fields (`If-Match`); every correction is logged. |
| DELETE | `/documents/{doc_id}` | Remove an upload while the case allows it (soft delete; the blob is kept under retention rules if already relied on). |
| POST | `/documents/{doc_id}/reprocess` | Staff: re-run with a new extractor version. |

---

## 8. Frontend
- A **"Documents" step** on submitted cases, grouped like the checklist (per applicant + property).
- Drag-and-drop or **camera capture on phones** (`<input capture>`), several files per item (3 salary slips), and live upload progress.
- Shows "Checking quality… Reading… Done" from polling, then the extracted fields beside the page image with the source box highlighted. Low-confidence fields are pre-focused for confirmation.
- Plain-language problems: "This photo is blurry — retake in good light", "This looks like a PAN card, not a salary slip", "Enter the PDF password (usually the first 4 letters of your name + date of birth)".
- Staff view: flags per document, reconciliation result for statements, duplicate warnings with the other case number.

---

## 9. Tests (planned)
| Area | Tests |
|---|---|
| Upload safety | Wrong magic bytes, polyglot file, oversize cut-off mid-stream, 41 MP image bomb, PDF with `/JavaScript`, encrypted PDF without / with wrong / with right password |
| Storage | Same file twice → one blob; encrypted bytes contain no plaintext; retention purge |
| Queue | Crash mid-job → lease expiry → re-claimed; exactly one result per job; priority order |
| Quality | Blurred, dark, tiny images rejected before OCR (OCR call counter = 0) |
| OCR + extraction | Generated fixtures for every document type, plus noisy, rotated and phone-photo variants; field-level accuracy report |
| Aadhaar | Stored rendition has no recoverable first 8 digits (OCR of the masked image cannot find them); QR masked |
| Statements | Reconciliation passes on a clean statement; a single edited amount is caught; page-break carry-over |
| Authenticity | PDF re-saved by an editor → flag; valid / invalid signature via pyHanko test certificates |
| Duplicates | Exact reuse across cases flagged; near-duplicate (re-compressed) flagged; multi-index lookup returns the same matches as a brute-force scan |
| Cross-check | PAN mismatch, name order and initials, income gap |
| Performance | 1 lakh document rows: duplicate lookup and queue claim stay O(log n); OCR pages/min reported |

---

## 10. Complexity summary

| Step | Time | Memory |
|---|---|---|
| Upload + SHA-256 | O(b), single pass | O(1) (64 KB buffer) |
| Exact duplicate / dedupe | O(log n) | index |
| Job claim | O(log n) | — |
| Text-layer extraction | O(p) | per page |
| Quality gate | O(w·h) on a ≤ 1 MP thumbnail | O(1 MP) |
| OCR | ≈ 1.1 s/page measured (skipped for digital PDFs) | ~200 MB, one session per worker |
| Type check (Aho-Corasick) | O(text + matches) | automaton, built once |
| Field extraction | O(k log k) for k OCR boxes | O(k) |
| Statement reconciliation | O(rows) | O(1) extra |
| Near-duplicate search | O(log n + candidates) via 4-band multi-index | 4 small indexes |
| Cross-check | O(fields) | O(1) |

---

## 11. Decisions before building
1. **OCR engine: RapidOCR (recommended).** Pure pip install, works on Python 3.14, same Paddle models, measured 1.1 s/page.
2. **Worker:** a separate process started alongside the API (`python -m app.worker`). One more command to run, but it keeps the API fast while OCR runs.
3. **File storage:** local encrypted folder `backend/data/blobs` now; S3 (Mumbai) in production via the same interface.
4. **Deck correction:** replace "LayoutLMv3" and PyMuPDF-style tooling with "RapidOCR (PP-OCR on ONNX Runtime) + rule-based extraction" on the tech-stack slide, because of the licence issue.

---

## Sources
- Aadhaar masking: Extrieve https://www.extrieve.com/blog/kyc-and-compliance/aadhaar-masking-at-capture-offline-verification/ · Befisc https://www.befisc.com/fintechsherlock/aadhaar-masking-rules-india/ · UIDAI Offline Verification Regulations 2021 https://old.uidai.gov.in/images/The_Aadhaar_Authentication_and_Offline_Verifications_Regulations_2021-_Clean_copy-30122025.pdf
- Aadhaar Secure QR / offline e-KYC: https://uidai.gov.in/en/aadhaar-paperless-offline-e-kyc
- Retention: https://consentos.in/learn/kyc-record-retention-period/ · https://www.kychub.com/blog/rbi-kyc-guidelines-compliance-checklist
- DigiLocker e-documents: https://entrackr.com/2020/01/digilocker-e-documents-will-be-accepted-in-kyc-process-rbi/ · https://www.befisc.com/fintechsherlock/digilocker-kyc-verification-india/
- OCR engines: https://github.com/maxgfr/copyable-pdf/pull/6 · https://paddleocr.dev/compare · https://withinnoise.dev/blog/posts/ocr-benchmark/ · https://invoicedataextraction.com/blog/python-ocr-library-comparison-invoices
- ONNX Runtime threading: https://onnxruntime.ai/docs/performance/tune-performance/threading.html
- LayoutLMv3 licence: https://huggingface.co/microsoft/layoutlmv3-base/blame/main/README.md · https://github.com/vxa8502/trustdoc
- PDF libraries: https://github.com/py-pdf/benchmarks · https://github.com/assafelovic/gpt-researcher/pull/2353
- Statement tampering: https://www.terra-insight.com/insights/pdf-tampering-detection-bank-statements-india/ · https://www.fiscus.ai/blogs/bank-statement-fraud-detection-tampering-account-dressing · https://precisa.in/blog/bank-statements-document-tampering-detection/
- Form 16 verification: https://tax2win.in/guide/form-16-authenticity-check · https://www.myutils.me/blog/verify-form-16-form-130-genuine
- Perceptual hashing: https://mixpeek.com/guides/perceptual-image-hashing-near-duplicate-detection · https://dev.to/quantumbreakz/catching-reused-id-photos-with-perceptual-hashing-dhash-in-python-for-kyc-fraud-32op
- Upload security: https://github.com/OWASP/CheatSheetSeries/blob/master/cheatsheets/File_Upload_Cheat_Sheet.md


---

## 12. As built (December 2026)

**Code:** `backend/app/documents/` contains:

| Module | Purpose |
|---|---|
| filecheck | Upload safety, PDF inspection, signatures |
| storage | Envelope-encrypted blob store |
| ocr | Text layer first, RapidOCR |
| quality | Quality gate |
| classify | Aho-Corasick document-type detection |
| extract | 12 document types |
| masking | Aadhaar masking |
| dedupe | Duplicate detection |
| checks | Authenticity and cross-checks |
| pipeline | Runs the steps in order |
| jobs | Lease queue and worker |
| service, router | API |

It also includes `app/container.py`, `app/worker.py` (`python -m app.worker`) and the migration `9c135cb3efe6`.

**Changes from the plan, and why**

| Plan | Built | Why |
|---|---|---|
| Multipart upload, client sends SHA-256 to skip re-uploads | **Raw-body upload**. The server hashes while streaming and stops reading at the size limit. Identical re-uploads are deduplicated on the server (same document returned, one blob). | Simpler, truly streaming, and no client-side hashing step. The whole file is still held in memory once for encryption, capped at 15 MB. |
| Blur threshold ≈ 60 (Laplacian variance) | **0.6**, plus a post-OCR "almost no text found" rule. | Calibration showed RapidOCR still reads every key field down to a sharpness of about 1–3 (Gaussian blur σ 3–4). A higher threshold would reject photos that are actually readable. |
| Flag near-duplicates up to 6 bits apart | **≤ 3 bits** (guaranteed found by the 4-band index) **and** matching page text (rapidfuzz ≥ 90). | 4 × 16-bit bands only guarantee recall up to 3 bits. The text check stops two different cards with the same template from being flagged. |
| Fraud flags shown to everyone | Borrowers see "Our team will review this document". **Underwriters see the reason.** | Telling an applicant which tamper check fired helps them improve a forgery. |
| Original kept for every document | **Aadhaar documents keep only masked page images.** They cannot be re-read; staff get a clear message asking for a new upload. | UIDAI masking rule (fail closed). |

**Measured**

| What | Result |
|---|---|
| OCR (4 ORT threads) | Aadhaar photo checked end to end in 0.9 s. PAN card fields at 0.97–1.0 confidence. |
| Digital PDFs | **0 OCR calls** (test asserts it). An 18-row statement parses and reconciles in milliseconds. |
| 1 lakh stored pages | Near-duplicate lookup 4.0 ms. Job claim with 1 lakh finished jobs 5.5 ms. |

**Tests:** 34 unit + 21 end-to-end (real RapidOCR) + 1 load test. The full suite is 159 passing. They cover:
- Upload safety: polyglot, decompression bomb, JavaScript in PDF, page limit, password-protected PDF.
- Encryption and blob tamper detection.
- Extraction for every digital document type; statement reconciliation and tamper detection.
- Editor producer, re-saves, modified-after-period, valid and broken digital signatures (pyHanko).
- Multi-index search equals brute force.
- Aadhaar never stored unmasked: OCR of the stored image and a dump of both databases.
- PAN, name and DOB mismatch; income mismatch; reuse across applications (exact and re-compressed).
- Borrower corrections with version check; delete releases blobs.
- ETag polling; crashed-worker lease recovery; retry then fail; retention purge after withdrawal.

**Verified in the browser:**
1. Upload through the checklist screen.
2. Live status ("Reading…" → "✓ Verified").
3. Salary-slip months "3 of 3 (2026-08, 2026-09, 2026-10)".
4. Password prompt for a locked statement, then a successful unlock.
5. Neutral message on the tampered statement.
6. Viewer showing the masked Aadhaar with extracted fields.
