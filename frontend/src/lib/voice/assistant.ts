/**
 * The voice application assistant (docs/18 §3): a resumable conversation that
 * 1. asks which loan, 2. reads documents first (PAN, Aadhaar, income proof) and confirms what it read,
 * 3. asks only for what the server still reports missing, 4. takes each required consent with an explicit
 * "I agree", 5. reads a summary and submits only on a spoken or tapped "yes".
 *
 * Framework-free: the page renders `state` and forwards taps/typing/files through `input()`.
 * Every question can be answered by voice, by tapping an option, or by typing.
 */
import { ApiError, api, voice, type Completeness, type Prefill, type PrefillSuggestion } from '../api'
import type { Application, FormConfig } from '../types'
import * as D from './dialogue.ts'
import * as P from './parse.ts'
import type { Lang, Option, Parsed } from './parse.ts'
import { VoiceIO } from './speech.ts'

export type Turn = { who: 'saathi' | 'me'; text: string; meta?: string }
export type Input = { kind: 'text'; text: string } | { kind: 'choice'; value: string } | { kind: 'file'; file: File } | { kind: 'skip' }
export type Phase = 'offer' | 'loan' | 'documents' | 'questions' | 'consents' | 'review' | 'done'

export interface View {
  phase: Phase
  turns: Turn[]
  listening: boolean
  speaking: boolean
  interim: string
  options: Option[]          // tap targets for the current question
  expectFile: string | null  // label of the document we are waiting for
  busy: string | null        // "Reading your PAN card…"
  paused: boolean
  voiceIn: boolean           // false: answers are typed (no recognition / mic blocked / user chose)
  muted: boolean
  audioOut: boolean          // false when the speech engine never starts (no audio device / stalled)
  appId: string | null
  caseNo: string | null
  progress: { done: number; total: number } | null
  preview: PrefillSuggestion[] | null
  latency: { last: number | null; avg: number | null; early: number; turns: number }
  error: string | null
}

class Aborted extends Error {}
const SKIP = Symbol('skip')
type Skip = typeof SKIP

// `\b` does not work after Devanagari (not a \w character), so commands end at whitespace, punctuation or the end
const END = String.raw`(?=$|[\s.,!?।])`
const CMD_REPEAT = new RegExp(String.raw`^(repeat|say again|again|pardon|दोबारा|फिर से|दोहराओ|dobara|phir se)` + END, 'i')
const CMD_SKIP = new RegExp(String.raw`^(skip|later|baad mein|बाद में|छोड़ो|छोड़ दो|छोड़ें|chhodo|next)` + END, 'i')
const CMD_TYPE = new RegExp(String.raw`^(type|keyboard|i will type|टाइप)` + END, 'i')

const LABEL_HI: Record<string, string> = {
  pan: 'पैन', first_name: 'पहला नाम', middle_name: 'मध्य नाम', last_name: 'उपनाम', father_or_spouse_name: 'पिता का नाम', date_of_birth: 'जन्म तिथि',
  gender: 'लिंग', current_address: 'मौजूदा पता', employment_type: 'रोज़गार', employer_name: 'कंपनी', net_monthly_income: 'मासिक इन-हैंड आय',
  gross_monthly_income: 'कुल मासिक आय',
}
const VALUE_HI: Record<string, string> = { Male: 'पुरुष', Female: 'महिला', Transgender: 'ट्रांसजेंडर', Salaried: 'नौकरी (वेतनभोगी)' }

export class Assistant {
  io = new VoiceIO()
  lang: Lang = 'en'
  onDevice = false
  state: View
  private listeners = new Set<(v: View) => void>()
  private waiter: ((i: Input) => void) | null = null
  private resume: (() => void) | null = null
  private aborted = false
  private lastHeardAt: number | null = null
  private latencies: number[] = []
  private early = 0
  private skipped = new Set<string>()
  private rejected = new Map<string, number>()
  private addrHave = new Map<string, Partial<Record<'pincode' | 'state' | 'city' | 'line1', string>>>()
  private comp: Completeness | null = null
  private cfg: FormConfig

  constructor(cfg: FormConfig, voiceIn: boolean) {
    this.cfg = cfg
    this.state = {
      phase: 'offer', turns: [], listening: false, speaking: false, interim: '', options: [], expectFile: null, busy: null,
      paused: false, voiceIn, muted: false, audioOut: true, appId: null, caseNo: null, progress: null, preview: null,
      latency: { last: null, avg: null, early: 0, turns: 0 }, error: null,
    }
    this.io.onTtsBroken = () => this.set({ audioOut: false })
  }

  // ------------------------------------------------------------------ view plumbing
  subscribe(fn: (v: View) => void): () => void { this.listeners.add(fn); return () => this.listeners.delete(fn) }
  private set(p: Partial<View>) { this.state = { ...this.state, ...p }; for (const f of this.listeners) f(this.state) }
  private t(en: string, hi: string) { return this.lang === 'hi' ? hi : en }
  private ctx(): D.Ctx {
    const prod = this.cfg.products.find((p) => p.value === this.comp?.product)
    return { lang: this.lang, enums: this.cfg.enums, states: this.cfg.states, limits: prod?.limits }
  }

  /** Answer from the UI: typed text, a tapped option, a chosen file, or skip. */
  input(i: Input) {
    const w = this.waiter
    this.waiter = null
    if (w) { this.io.stopListening(); this.io.stopSpeaking(); w(i) }
  }
  pause() { this.io.stopSpeaking(); this.io.stopListening(); this.set({ paused: true, listening: false, speaking: false }) }
  unpause() { this.set({ paused: false }); this.resume?.(); this.resume = null }
  setMuted(m: boolean) { this.io.muted = m; if (m) this.io.stopSpeaking(); this.set({ muted: m }) }
  setVoiceIn(v: boolean) { if (!v) this.io.stopListening(); this.set({ voiceIn: v && VoiceIO.supported() }) }
  dispose() { this.aborted = true; this.io.stopSpeaking(); this.io.stopListening(); this.waiter = null; this.resume?.() }

  private async gate() {
    if (this.aborted) throw new Aborted()
    if (this.state.paused) await new Promise<void>((r) => { this.resume = r })
    if (this.aborted) throw new Aborted()
  }

  // ------------------------------------------------------------------ speaking and listening
  async say(text: string, meta?: string) {
    await this.gate()
    if (this.lastHeardAt !== null) { // response time: user finished speaking → we start answering
      const ms = Math.round(performance.now() - this.lastHeardAt)
      this.latencies.push(ms)
      const avg = Math.round(this.latencies.reduce((a, b) => a + b, 0) / this.latencies.length)
      this.set({ latency: { last: ms, avg, early: this.early, turns: this.latencies.length } })
      this.lastHeardAt = null
    }
    this.set({ turns: [...this.state.turns, { who: 'saathi', text, meta }], speaking: true })
    await this.io.speak(text, this.lang)
    this.set({ speaking: false })
  }

  private me(text: string, meta?: string) { this.set({ turns: [...this.state.turns, { who: 'me', text, meta }] }) }

  /** One raw answer: voice (if on) racing taps/typing/files. */
  private async hear<T>(parse: (t: string) => Parsed<T>, hear: Lang): Promise<{ input?: Input; text?: string; value: T | null; silent?: boolean; error?: string }> {
    await this.gate()
    const ui = new Promise<Input>((r) => { this.waiter = r })
    if (!this.state.voiceIn) { const i = await ui; return { input: i, value: null } }
    this.set({ listening: true, interim: '' })
    const heard = this.io.listen({ lang: hear, parse, onDevice: this.onDevice, onInterim: (t) => this.set({ interim: t }) })
    const r = await Promise.race([ui.then((i) => ({ i })), heard.then((h) => ({ h }))])
    this.set({ listening: false, interim: '' })
    if ('i' in r) return { input: r.i, value: null }
    this.waiter = null
    const h = r.h
    if (h.end === 'cancelled') { await this.gate(); return this.hear(parse, hear) } // paused mid-listen: listen again
    if (h.end === 'error') {
      if (h.error === 'language-not-supported' && this.onDevice) { this.onDevice = false; return this.hear(parse, hear) } // fall back to the cloud engine
      // any other failure: switch to typing for the rest of the conversation (never a retry loop)
      this.set({ voiceIn: false })
      await this.say(h.error === 'network'
        ? this.t('The speech service is not reachable right now, so please type your answers below.', 'स्पीच सेवा अभी उपलब्ध नहीं है, कृपया नीचे टाइप करके जवाब दें।')
        : this.t('I can’t use the microphone, so please type your answers below.', 'माइक्रोफ़ोन उपलब्ध नहीं है, कृपया नीचे टाइप करके जवाब दें।'))
      return this.hear(parse, hear)
    }
    if (h.text) { this.lastHeardAt = performance.now() - (h.speechEndToResultMs ?? 0); if (h.early) this.early++ }
    return { text: h.text, value: h.value, silent: !h.text }
  }

  /**
   * Ask until understood (3 tries, then the typed box is highlighted and we keep waiting).
   * Critical values are read back and confirmed. Returns the value, or SKIP.
   */
  async ask<T>(q: { prompt: string; example: string; parse: (t: string) => Parsed<T>; hear?: 'en' | 'lang'; options?: Option[];
    say?: (v: T) => string; confirm?: boolean; skippable?: boolean }): Promise<T | Skip> {
    const hearLang: Lang = q.hear === 'en' ? 'en' : this.lang
    let prompt = q.prompt
    for (let attempt = 0; ; attempt++) {
      this.set({ options: q.options ?? [] })
      await this.say(prompt)
      const r = await this.hear(q.parse, hearLang)
      let value: T | null = r.value
      let tapped = false
      if (r.input) {
        if (r.input.kind === 'skip') { if (q.skippable !== false) { this.me(this.t('Skip', 'छोड़ें')); this.set({ options: [] }); return SKIP } continue }
        if (r.input.kind === 'choice') { const o = q.options?.find((x) => x.value === (r.input as { value: string }).value); this.me(o?.label ?? r.input.value); this.set({ options: [] }); return r.input.value as T }
        if (r.input.kind === 'text') { this.me(r.input.text, this.t('typed', 'टाइप किया')); value = q.parse(r.input.text)?.value ?? null; tapped = true; r.text = r.input.text }
        if (r.input.kind === 'file') continue
      } else if (r.text) this.me(r.text)
      const said = (r.text ?? '').trim()
      if (said && CMD_REPEAT.test(said)) { prompt = q.prompt; continue }
      if (said && CMD_SKIP.test(said) && q.skippable !== false && value === null) { this.set({ options: [] }); return SKIP }
      if (said && CMD_TYPE.test(said)) { this.setVoiceIn(false); prompt = this.t('Sure, type your answer below.', 'ठीक है, नीचे टाइप करें।'); continue }
      if (value === null) {
        prompt = r.silent && !r.text
          ? this.t(`I didn't hear anything. ${q.prompt}`, `मुझे कुछ सुनाई नहीं दिया। ${q.prompt}`)
          : this.t(`Sorry, I didn't catch that. ${q.example}`, `माफ़ कीजिए, समझ नहीं पाया। ${q.example}`)
        if (attempt >= 2) prompt += ' ' + this.t('You can also type it below.', 'आप नीचे टाइप भी कर सकते हैं।')
        continue
      }
      this.set({ options: [] })
      if (q.confirm && q.say && !tapped) {
        const ok = await this.yesNo(this.t(`I heard ${q.say(value)}. Is that right?`, `मैंने सुना: ${q.say(value)}। क्या यह सही है?`))
        if (!ok) { prompt = this.t(`Okay, let's try again. ${q.prompt}`, `ठीक है, फिर से बताइए। ${q.prompt}`); continue }
      }
      return value
    }
  }

  async yesNo(prompt: string): Promise<boolean> {
    const opts = [{ value: 'yes', label: this.t('Yes', 'हाँ') }, { value: 'no', label: this.t('No', 'नहीं') }]
    const v = await this.ask({ prompt, example: this.t('Please say yes or no.', 'कृपया हाँ या नहीं कहें।'), parse: P.yesNo, options: opts, skippable: false })
    return v === 'yes'
  }

  /** Wait for a document (or skip). Voice "skip"/"no" also works. */
  private async waitFile(label: string): Promise<File | null> {
    this.set({ expectFile: label })
    try {
      for (;;) {
        const r = await this.hear((t) => P.yesNo(t), this.lang)
        if (r.input?.kind === 'file') return r.input.file
        if (r.input?.kind === 'skip') return null
        const t = r.text ?? (r.input?.kind === 'text' ? r.input.text : '')
        if (t && (CMD_SKIP.test(t) || P.yesNo(t)?.value === 'no')) { this.me(t); return null }
        if (t) this.me(t)
        // still waiting: no prompt spam while the user looks for the card
      }
    } finally { this.set({ expectFile: null }) }
  }

  // ------------------------------------------------------------------ the flow
  async run(resumeId: string | null) {
    try {
      if (resumeId) await this.resumeApp(resumeId)
      else await this.chooseLoan()
      if (!this.comp?.editable) return
      await this.documents()
      await this.questions()
      await this.consents()
      await this.review()
    } catch (e) {
      if (e instanceof Aborted) return
      const msg = e instanceof ApiError ? e.message : this.t('Something went wrong.', 'कुछ गड़बड़ हो गई।')
      this.set({ error: msg })
      try { await this.say(msg + ' ' + this.t('Your answers so far are saved. You can continue in the form.', 'अब तक के जवाब सहेजे गए हैं। आप फ़ॉर्म में जारी रख सकते हैं।')) } catch { /* aborted */ }
      this.set({ phase: 'done' })
    }
  }

  private async refresh(): Promise<Completeness> {
    this.comp = await voice.completeness(this.state.appId!)
    const askable = this.comp.missing.length
    const total = Math.max(this.state.progress?.total ?? 0, askable)
    this.set({ progress: { done: total - askable, total }, caseNo: this.comp.case_no })
    return this.comp
  }

  private async resumeApp(id: string) {
    this.set({ appId: id, phase: 'loan' })
    await api.get(id) // tracks the version for writes
    const c = await this.refresh()
    if (!c.editable) {
      await this.say(this.t(`Application ${c.case_no} is already ${c.status.toLowerCase().replace('_', ' ')}. Open it to see its progress.`,
        `आवेदन ${c.case_no} पहले ही जमा हो चुका है। प्रगति देखने के लिए उसे खोलें।`))
      this.set({ phase: 'done' })
      return
    }
    await this.say(this.t(`Welcome back. Let's continue application ${c.case_no}.`, `फिर से स्वागत है। आवेदन ${c.case_no} जारी रखते हैं।`))
  }

  private async chooseLoan() {
    this.set({ phase: 'loan' })
    await this.say(this.t('Namaste! I am Saathi. I will fill your loan application with you. You can answer by speaking, tapping, or typing. Say “repeat” any time.',
      'नमस्ते! मैं साथी हूँ। मैं आपके साथ लोन आवेदन भरूँगा। आप बोलकर, टैप करके या टाइप करके जवाब दे सकते हैं। कभी भी “दोबारा” कहें।'))
    const products = this.cfg.products.map((p) => ({ value: p.value, label: p.label }))
    let product = await this.ask({
      prompt: this.t('Which loan do you want: a home loan, or a loan against property?', 'आपको कौन सा लोन चाहिए: होम लोन या प्रॉपर्टी पर लोन?'),
      example: this.t('Say “home loan” or “loan against property”.', '“होम लोन” या “प्रॉपर्टी पर लोन” कहें।'),
      parse: (t) => P.choice(t, products, D.SYN.product), options: products, skippable: false,
    }) as string
    const pc = this.cfg.products.find((p) => p.value === product)!
    product = pc.value
    const purposes = pc.purposes
    const purpose = await this.ask({
      prompt: this.t(`${pc.label}. What is it for? ${purposes.map((p) => p.label).join(', ')}?`, `${pc.label}। यह किस लिए है? ${purposes.map((p) => p.label).join(', ')}?`),
      example: this.t('You can also tap one of the options.', 'आप किसी विकल्प पर टैप भी कर सकते हैं।'),
      parse: (t) => P.choice(t, purposes, D.SYN.purpose), options: purposes, skippable: false,
    }) as string
    this.set({ busy: this.t('Creating your application…', 'आवेदन बनाया जा रहा है…') })
    const app: Application = await api.create(product, purpose, 'SAATHI')
    this.set({ busy: null, appId: app.id })
    window.history.replaceState(null, '', `/voice?app=${app.id}`) // a reload resumes here
    const c = await this.refresh()
    await this.say(this.t(`Done. Your application number is ${c.case_no}. It is saved as you go.`, `हो गया। आपका आवेदन नंबर ${c.case_no} है। सब कुछ साथ-साथ सेव होता है।`))
  }

  // ------------------------------------------------------------------ documents first
  private async documents() {
    this.set({ phase: 'documents' })
    const miss = () => new Set(this.comp!.missing.map((m) => m.field))
    const m0 = miss()
    const plan: { code: string; label: string; hi: string; useful: boolean }[] = [
      { code: 'PAN_CARD', label: 'PAN card', hi: 'पैन कार्ड', useful: ['pan', 'first_name', 'date_of_birth'].some((k) => m0.has(`applicants/0/personal/${k}`)) },
      { code: 'AADHAAR', label: 'Aadhaar card', hi: 'आधार कार्ड', useful: ['gender', 'current_address'].some((k) => m0.has(`applicants/0/personal/${k}`)) },
      { code: 'SALARY_SLIP', label: 'latest salary slip', hi: 'ताज़ा सैलरी स्लिप', useful: m0.has('applicants/0/financials/net_monthly_income') || m0.has('applicants/0/employment/employment_type') },
    ]
    if (!plan.some((p) => p.useful)) return
    const go = await this.yesNo(this.t('The fastest way is to upload your documents and I will read the details from them. Shall we do that?',
      'सबसे तेज़ तरीका है दस्तावेज़ अपलोड करना, मैं उनसे जानकारी पढ़ लूँगा। क्या ऐसा करें?'))
    if (!go) { await this.say(this.t('No problem, I will ask you instead.', 'कोई बात नहीं, मैं आपसे पूछ लूँगा।')); return }
    for (const d of plan) {
      if (!d.useful) continue
      const name = this.t(d.label, d.hi)
      await this.say(this.t(`Please upload a clear photo or PDF of your ${name}. Say “skip” if you don’t have it.`,
        `कृपया अपने ${name} की साफ़ फोटो या PDF अपलोड करें। न हो तो “छोड़ो” कहें।`))
      for (let tries = 0; tries < 3; tries++) {
        const file = await this.waitFile(name)
        if (!file) break
        this.me(`📎 ${file.name}`)
        const ok = await this.readDocument(file, d.code, name)
        if (ok !== 'retry') break
      }
      await this.refresh()
    }
  }

  private async readDocument(file: File, code: string, name: string): Promise<'ok' | 'retry' | 'skip'> {
    this.set({ busy: this.t(`Reading your ${name}…`, `आपका ${name} पढ़ रहा हूँ…`) })
    const speaking = this.say(this.t(`Reading your ${name}. This takes a few seconds.`, `आपका ${name} पढ़ रहा हूँ, कुछ सेकंड लगेंगे।`))
    let r: Prefill
    try {
      r = await voice.prefill(this.state.appId!, file, { applicantId: this.comp!.applicants[0].id, expect: code })
    } catch (e) {
      await speaking
      this.set({ busy: null })
      await this.say((e instanceof ApiError ? e.message : this.t('I could not read that file.', 'यह फ़ाइल नहीं पढ़ पाया।')) + ' ' +
        this.t('Please try another photo, or say skip.', 'कृपया दूसरी फोटो दें, या छोड़ो कहें।'))
      return 'retry'
    }
    await speaking
    this.set({ busy: null })
    if (!r.matches_expected) {
      await this.say(this.t(`This looks like a ${r.label}, not a ${name}. Please upload the ${name}, or say skip.`,
        `यह ${r.label} लगता है, ${name} नहीं। कृपया ${name} अपलोड करें, या छोड़ो कहें।`))
      return 'retry'
    }
    // only fields that are still empty on the application, so a document never overwrites an answer.
    // (Not the server's missing list: employer and income only become "missing" once the employment type is set.)
    const a = (await api.get(this.state.appId!)).applicants[0]
    const has = (s: PrefillSuggestion) => {
      if (s.field === 'pan') return !!a.personal.pan_masked
      const et = a.employment.employment_type
      if (s.section === 'employment' && et && et !== 'SALARIED') return true // a salary slip says nothing about a business
      const v = (s.section === 'personal' ? a.personal : s.section === 'employment' ? a.employment : a.financials)[s.field]
      return v !== null && v !== undefined && v !== ''
    }
    const wanted = r.suggestions.filter((s) => s.section !== 'property' && !has(s))
    if (!wanted.length && !r.aadhaar) {
      await this.say(this.t(`I could not read new details from this ${name}. I will ask you instead.`, `इस ${name} से नई जानकारी नहीं मिली। मैं आपसे पूछ लूँगा।`))
      return 'skip'
    }
    if (this.lang === 'hi') for (const s of wanted) { s.label = LABEL_HI[s.field] ?? s.label; s.display = VALUE_HI[s.display] ?? s.display }
    this.set({ preview: wanted })
    const spoken = wanted.map((s) => `${s.label}: ${this.speakable(s)}`)
    if (r.aadhaar) spoken.push(this.t(`Aadhaar ending ${P.spell(r.aadhaar.last4)}`, `आधार जिसके आख़िरी अंक ${P.spell(r.aadhaar.last4)} हैं`))
    const ok = await this.yesNo(this.t(`I read: ${spoken.join('; ')}. Is all of this correct?`, `मैंने पढ़ा: ${spoken.join('; ')}। क्या यह सब सही है?`))
    this.set({ preview: null })
    if (!ok) {
      await this.say(this.t('Okay, I will not use these. I will ask you for them instead.', 'ठीक है, इन्हें इस्तेमाल नहीं करूँगा। मैं आपसे पूछ लूँगा।'))
      return 'skip'
    }
    const applicant = this.comp!.applicants[0].id
    const bySection = new Map<string, Record<string, unknown>>()
    for (const s of wanted) {
      if (s.field === 'current_address') { // partial address: keep the parts, ask the rest
        const a = s.value as Record<string, string>
        const have = this.addrHave.get('applicants/0/personal/current_address') ?? {}
        this.addrHave.set('applicants/0/personal/current_address', { ...have, ...a })
        if (!(a.line1 && a.city && a.state && a.pincode)) continue
      }
      bySection.set(s.section, { ...(bySection.get(s.section) ?? {}), [s.field]: s.value })
    }
    try {
      for (const [section, body] of bySection) await api.patchApplicant(this.state.appId!, applicant, section as 'personal', body)
      if (r.aadhaar) await voice.applyAadhaar(this.state.appId!, applicant, r.aadhaar.token)
      await this.say(this.t('Saved.', 'सेव हो गया।'))
    } catch (e) {
      await this.say((e instanceof ApiError ? (e.errors[0]?.message ?? e.message) : '') + ' ' + this.t('I will ask you for that instead.', 'मैं आपसे पूछ लूँगा।'))
    }
    return 'ok'
  }

  private speakable(s: PrefillSuggestion): string {
    if (s.field === 'pan') return P.spell(String(s.value))
    if (s.field === 'date_of_birth') return P.sayDate(String(s.value), this.lang)
    if (s.section === 'financials') return P.sayMoney(Number(s.value), this.lang) + (s.approximate ? this.t(' (approximately)', ' (लगभग)') : '')
    return s.display
  }

  // ------------------------------------------------------------------ the remaining questions
  private async questions() {
    this.set({ phase: 'questions' })
    let first = true
    for (;;) {
      const c = await this.refresh()
      const fields = D.order(c.missing.map((m) => m.field).filter((f) => !f.includes('/consents/') && f !== 'applicants' && !this.skipped.has(f)))
      const field = fields.find((f) => D.questionFor(f, this.ctx()) !== null)
      for (const f of fields) if (D.questionFor(f, this.ctx()) === null) this.skipped.add(f) // nothing to ask by voice: left for the form
      if (!field) return
      if (first) {
        await this.say(this.t(`${fields.length} more detail${fields.length === 1 ? '' : 's'} to go.`, `बस ${fields.length} और जानकारी चाहिए।`))
        first = false
      }
      const q = D.questionFor(field, this.ctx())!
      const serverMsg = c.missing.find((m) => m.field === field)?.message
      const tries = this.rejected.get(field) ?? 0
      if (tries >= 2) { this.skipped.add(field); continue }
      const done = q.kind === 'address' ? await this.askAddress(field, q) : await this.askField(q, tries > 0 ? serverMsg : undefined)
      if (done === 'skip') this.skipped.add(field)
      else if (done === 'rejected') this.rejected.set(field, tries + 1)
    }
  }

  private async askField(q: D.Question, hint?: string): Promise<'ok' | 'skip' | 'rejected'> {
    const v = await this.ask({
      prompt: (hint ? hint + ' ' : '') + q.ask[this.lang], example: q.example[this.lang], parse: q.parse, hear: q.hear, options: q.options,
      say: q.say ? (x) => q.say!(x, this.lang) : undefined, confirm: !!q.say && !q.options,
    })
    if (v === SKIP) return 'skip'
    return this.save(q.save(v))
  }

  private async save(p: D.Patch): Promise<'ok' | 'rejected'> {
    const id = this.state.appId!
    try {
      if (p.section === 'loan') await api.patchLoan(id, p.body)
      else if (p.section === 'property') await api.patchProperty(id, p.body)
      else await api.patchApplicant(id, this.comp!.applicants[p.applicant ?? 0].id, p.section, p.body)
      return 'ok'
    } catch (e) {
      if (!(e instanceof ApiError)) throw e
      if (e.status === 409 && e.code === 'version_conflict') { await api.get(id); return 'rejected' }
      await this.say(e.errors[0]?.message ?? e.message)
      return 'rejected'
    }
  }

  private async askAddress(field: string, q: D.Question): Promise<'ok' | 'skip' | 'rejected'> {
    const have = { ...(this.addrHave.get(field) ?? {}) }
    await this.say(q.ask[this.lang])
    for (const part of D.addressParts(this.ctx(), have)) {
      if (part.part === 'state' && have.pincode) {
        const guess = D.stateFromPin(have.pincode)
        if (guess && this.cfg.states.includes(guess)) {
          if (await this.yesNo(this.t(`That PIN code is in ${guess}, right?`, `यह पिन कोड ${guess} का है, सही?`))) { have.state = guess; continue }
        }
      }
      const v = await this.ask({ prompt: part.ask[this.lang], example: part.example[this.lang], parse: part.parse, hear: part.hear, options: part.options,
        say: part.part === 'pincode' ? (x) => P.spell(String(x)) : (x) => String(x), confirm: part.part === 'pincode' || part.part === 'line1' })
      if (v === SKIP) { this.addrHave.set(field, have); return 'skip' }
      have[part.part] = String(v)
    }
    this.addrHave.set(field, have)
    const r = await this.save(q.save({ line1: have.line1, city: have.city, state: have.state, pincode: have.pincode }))
    if (r === 'rejected') this.addrHave.delete(field)
    return r
  }

  // ------------------------------------------------------------------ consents, review, submit
  private async consents() {
    this.set({ phase: 'consents' })
    const c = await this.refresh()
    const needed = D.consentsNeeded(c.missing.map((m) => m.field))
    if (!needed.length) return
    await this.say(this.t('Before we submit, I need your consent for a few things. I will read each one.', 'जमा करने से पहले कुछ बातों के लिए आपकी सहमति चाहिए। मैं हर एक पढ़कर सुनाऊँगा।'))
    const notices = this.cfg.consents
    for (const [i, purpose] of needed) {
      const n = notices.purposes.find((p) => p.value === purpose)
      if (!n) continue
      const agreed = await this.ask<boolean | string>({
        prompt: `${n.label}. ${n.notice} ${this.t('Do you agree? Please say “I agree”.', 'क्या आप सहमत हैं? कृपया “मैं सहमत हूँ” कहें।')}`,
        example: this.t('Say “I agree”, or “I do not agree”.', '“मैं सहमत हूँ” या “मैं सहमत नहीं हूँ” कहें।'),
        parse: P.agree, options: [{ value: 'true', label: this.t('I agree', 'मैं सहमत हूँ') }, { value: 'false', label: this.t('I do not agree', 'सहमत नहीं') }],
      })
      const yes = agreed === true || agreed === 'true'
      if (!yes) {
        await this.say(this.t('Understood. This consent is needed to process the loan, so the application cannot be submitted without it. You can give it later.',
          'समझ गया। लोन प्रोसेस करने के लिए यह सहमति ज़रूरी है, इसके बिना आवेदन जमा नहीं होगा। आप बाद में दे सकते हैं।'))
        continue
      }
      await api.consent(this.state.appId!, { applicant_id: c.applicants[i].id, purpose, granted: true, notice_version: notices.notice_version })
    }
  }

  private async review() {
    this.set({ phase: 'review' })
    const c = await this.refresh()
    const id = this.state.appId!
    if (!c.complete) {
      const left = c.missing.map((m) => m.message)
      await this.say(this.t(`Almost there. ${left.length} detail${left.length === 1 ? '' : 's'} still need attention in the form: ${left.slice(0, 3).join(' ')}`,
        `लगभग हो गया। फ़ॉर्म में ${left.length} जानकारी अभी बाकी है: ${left.slice(0, 3).join(' ')}`))
      this.set({ phase: 'done' })
      return
    }
    const app = await api.get(id)
    const pa = app.applicants[0]
    const amount = Number(app.loan.amount ?? 0)
    const summary = this.t(
      `Here is your application: ${app.loan.product === 'LAP' ? 'loan against property' : 'home loan'} of ${P.sayMoney(amount, 'en')} over ${P.sayMonths(app.loan.tenure_months ?? 0, 'en')}, for ${pa.full_name ?? 'you'}.`,
      `आपका आवेदन: ${P.sayMoney(amount, 'hi')} का लोन, ${P.sayMonths(app.loan.tenure_months ?? 0, 'hi')} के लिए, ${pa.full_name ?? 'आपके'} नाम पर।`)
    await this.say(summary)
    const go = await this.yesNo(this.t('Declaration: I confirm that the information I have given is true and complete. Shall I submit the application now?',
      'घोषणा: मैं पुष्टि करता/करती हूँ कि दी गई जानकारी सही और पूरी है। क्या अब आवेदन जमा कर दूँ?'))
    if (!go) {
      await this.say(this.t('Okay. Your application is saved as a draft. You can submit it any time.', 'ठीक है। आवेदन ड्राफ्ट में सेव है, आप कभी भी जमा कर सकते हैं।'))
      this.set({ phase: 'done' })
      return
    }
    this.set({ busy: this.t('Submitting…', 'जमा किया जा रहा है…') })
    const key = `voice-${id}-${app.version}`
    try {
      const done = await api.submit(id, key)
      this.set({ busy: null, phase: 'done', caseNo: done.case_no })
      await this.say(this.t(`Submitted! Your application number is ${done.case_no}. Next, upload the documents listed on the application page. I will notify you of every update.`,
        `जमा हो गया! आपका आवेदन नंबर ${done.case_no} है। अब आवेदन पेज पर बताए गए दस्तावेज़ अपलोड करें। हर अपडेट की सूचना मिलेगी।`))
    } catch (e) {
      this.set({ busy: null, phase: 'done' })
      await this.say(e instanceof ApiError ? e.message : this.t('Submission failed. Please try again from the form.', 'जमा नहीं हो सका। कृपया फ़ॉर्म से फिर कोशिश करें।'))
    }
  }
}
