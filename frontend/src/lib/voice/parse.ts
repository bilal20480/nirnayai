/**
 * Spoken-answer parsers (docs/18 §5). Pure functions, no DOM: unit-tested with `node --test`.
 * Every parser is O(n) in the transcript length and returns `null` when it cannot be sure, so the
 * assistant asks again instead of guessing. `complete` tells the speech layer that the answer
 * already makes sense, so it can stop listening early (speculative endpointing).
 */

export type Lang = 'en' | 'hi'
export type Parsed<T> = { value: T; complete: boolean } | null
export interface Option { value: string; label: string }

// ------------------------------------------------------------------ normalisation
const DEV_DIGITS = '०१२३४५६७८९'

/** Lower-case, Devanagari digits → ASCII, punctuation → space (keeps . @ / - inside tokens). O(n). */
export function norm(text: string): string {
  let out = ''
  for (const ch of text.toLowerCase()) {
    const d = DEV_DIGITS.indexOf(ch)
    out += d >= 0 ? String(d) : ch
  }
  return out
    .replace(/[₹]/g, ' ₹ ')
    .replace(/[,;:!?"“”()[\]{}]/g, (m) => (m === ',' ? ',' : ' '))
    .replace(/(\d),(?=\d)/g, '$1') // 45,00,000 → 4500000
    .replace(/,/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

// ------------------------------------------------------------------ number words
const EN_UNITS: Record<string, number> = {
  zero: 0, oh: 0, nil: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10,
  eleven: 11, twelve: 12, thirteen: 13, fourteen: 14, fifteen: 15, sixteen: 16, seventeen: 17, eighteen: 18, nineteen: 19,
  twenty: 20, thirty: 30, forty: 40, fourty: 40, fifty: 50, sixty: 60, seventy: 70, eighty: 80, ninety: 90,
  a: 1, an: 1,
}
const EN_ORD: Record<string, number> = {
  first: 1, second: 2, third: 3, fourth: 4, fifth: 5, sixth: 6, seventh: 7, eighth: 8, ninth: 9, tenth: 10, eleventh: 11,
  twelfth: 12, thirteenth: 13, fourteenth: 14, fifteenth: 15, sixteenth: 16, seventeenth: 17, eighteenth: 18, nineteenth: 19,
  twentieth: 20, thirtieth: 30,
}
// Hindi 0–99 are irregular words, so they are a table (Devanagari + common romanised spellings).
const HI_LIST = 'शून्य एक दो तीन चार पांच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उन्यासी अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे इक्यानवे बानवे तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे'.split(' ')
const HI_UNITS: Record<string, number> = Object.fromEntries(HI_LIST.map((w, i) => [w, i]))
Object.assign(HI_UNITS, {
  'पाँच': 5, 'पांच': 5, 'छः': 6, 'छे': 6, 'छै': 6, 'ज़ीरो': 0, 'जीरो': 0, 'पैंतीस': 35, 'अड़तीस': 38,
  ek: 1, teen: 3, chaar: 4, paanch: 5, panch: 5, chhe: 6, chah: 6, saat: 7, aath: 8, nau: 9, das: 10,
  gyarah: 11, barah: 12, terah: 13, chaudah: 14, pandrah: 15, solah: 16, satrah: 17, atharah: 18, unnis: 19,
  bees: 20, pachchis: 25, pachees: 25, tees: 30, paintees: 35, chalis: 40, chaalis: 40, paintalis: 45, pachas: 50, pachaas: 50,
  saath: 60, sattar: 70, assi: 80, nabbe: 90,
})
const MULT: Record<string, number> = {
  hundred: 100, sau: 100, 'सौ': 100,
  thousand: 1e3, k: 1e3, hazar: 1e3, hazaar: 1e3, hajar: 1e3, 'हज़ार': 1e3, 'हजार': 1e3,
  lakh: 1e5, lakhs: 1e5, lac: 1e5, lacs: 1e5, lakh_: 1e5, 'लाख': 1e5, l: 1e5,
  million: 1e6, crore: 1e7, crores: 1e7, cr: 1e7, karod: 1e7, karor: 1e7, 'करोड़': 1e7, 'करोड': 1e7,
}
const FRACTION_PREFIX: Record<string, number> = { 'साढ़े': 0.5, 'साढे': 0.5, sadhe: 0.5, saadhe: 0.5, 'सवा': 0.25, sava: 0.25, sawa: 0.25, 'पौने': -0.25, paune: -0.25 }
const FRACTION_WORD: Record<string, number> = { 'डेढ़': 1.5, 'डेढ': 1.5, dedh: 1.5, 'ढाई': 2.5, dhai: 2.5, half: 0.5 }

function unitOf(t: string): number | undefined {
  return EN_UNITS[t] ?? HI_UNITS[t]
}

/**
 * Indian-system number from words and digits mixed:
 * "45 lakh", "forty five lakh", "1.2 crore", "1 lakh 80 thousand", "पैंतालीस लाख", "साढ़े चार लाख",
 * "two crore fifty lakh", "one point two crore". Returns the value and how many tokens matched.
 */
export function numberFrom(tokens: string[], start = 0): { value: number; end: number; hasMult: boolean } | null {
  let total = 0, current = 0, seen = false, hasMult = false, pendingFrac = 0, lastMult = 0
  let decimals = '', inDecimal = false
  let i = start
  for (; i < tokens.length; i++) {
    const t = tokens[i]
    if (/^\d+(\.\d+)?$/.test(t)) {
      if (inDecimal) { decimals += t; continue }
      current += parseFloat(t) + (pendingFrac && current === 0 ? pendingFrac : 0)
      pendingFrac = 0; seen = true; continue
    }
    if (t === 'point' || t === 'दशमलव') { if (!seen) break; inDecimal = true; continue }
    if (inDecimal) {
      const d = unitOf(t)
      if (d !== undefined && d < 10) { decimals += String(d); continue }
      inDecimal = false
      if (decimals) { current += parseFloat('0.' + decimals); decimals = '' }
    }
    if (t in FRACTION_PREFIX) { pendingFrac = FRACTION_PREFIX[t]; continue }
    if (t in FRACTION_WORD) {
      if (t === 'half') { // "45 and a half lakh", "a lakh and a half"
        if (!seen) break
        if (current === 0 && lastMult) total += 0.5 * lastMult
        else current += 0.5
        continue
      }
      current += FRACTION_WORD[t]; seen = true; continue
    }
    if (t === 'and' && seen) continue
    const u = unitOf(t)
    if (u !== undefined && !(t === 'a' || t === 'an') ) {
      current += u + (pendingFrac && current === 0 ? pendingFrac : 0)
      pendingFrac = 0; seen = true; continue
    }
    if ((t === 'a' || t === 'an') && i + 1 < tokens.length && (tokens[i + 1] in MULT)) { current += 1; seen = true; continue }
    if ((t === 'a' || t === 'an') && seen && tokens[i + 1] === 'half') continue
    const m = MULT[t]
    if (m !== undefined && (seen || m >= 1e3)) {
      if (m === 100) current = (current || 1) * 100
      else { total += (current || 1) * m; current = 0; hasMult = true; lastMult = m }
      seen = true; continue
    }
    break
  }
  if (inDecimal && decimals) current += parseFloat('0.' + decimals)
  if (!seen) return null
  return { value: total + current, end: i, hasMult }
}

function tokens(text: string): string[] {
  return norm(text).replace(/(\d)(st|nd|rd|th)\b/g, '$1').replace(/(\d)([a-z]|\p{Script=Devanagari})/gu, '$1 $2').replace(/([a-z])(\d)/g, '$1 $2').split(' ').filter(Boolean)
}

/** First number anywhere in the text. */
export function number(text: string): Parsed<number> {
  const t = tokens(text)
  for (let i = 0; i < t.length; i++) {
    const n = numberFrom(t, i)
    if (n) return { value: n.value, complete: true }
  }
  return null
}

// ------------------------------------------------------------------ money
/**
 * Rupees. `bareUnit` interprets a lone small number ("forty five") as lakh for loan/property
 * amounts, where nobody means ₹45; the assistant always reads the amount back.
 */
export function money(text: string, o: { bareUnit?: number; min?: number; max?: number } = {}): Parsed<number> {
  const t = tokens(text.replace(/rupees?|rs\.?|inr|रुपये|रुपए|रूपए|रुपया/gi, ' '))
  for (let i = 0; i < t.length; i++) {
    const n = numberFrom(t, i)
    if (!n) continue
    let v = n.value
    if (!n.hasMult && o.bareUnit && v > 0 && v < 1000) v *= o.bareUnit
    v = Math.round(v)
    if ((o.min !== undefined && v < o.min) || (o.max !== undefined && v > o.max)) return null
    return { value: v, complete: n.hasMult || v >= 1000 }
  }
  return null
}

// ------------------------------------------------------------------ durations
const YEAR_W = /^(years?|yrs?|saal|sal|varsh|baras|साल|वर्ष|वर्षों|बरस)$/
const MONTH_W = /^(months?|mahine|mahina|mahino|महीने|महीना|महीनों|माह|मास)$/

/** "20 years", "240 months", "4 years 6 months", "बीस साल", "डेढ़ साल". Bare numbers use `bare`. */
export function duration(text: string, o: { bare?: 'years' | 'months' | 'auto'; maxMonths?: number } = {}): Parsed<number> {
  const t = tokens(text)
  let months = 0, found = false, unitSeen = false
  for (let i = 0; i < t.length; i++) {
    const n = numberFrom(t, i)
    if (!n) continue
    const unit = t[n.end]
    const isY = !!unit && YEAR_W.test(unit), isM = !!unit && MONTH_W.test(unit)
    if (isY || isM) {
      if (found && !unitSeen) months = 0 // a bare number said first is superseded
      months += Math.round(isY ? n.value * 12 : n.value); unitSeen = found = true; i = n.end; continue
    }
    if (!found) {
      const bare = o.bare ?? 'auto'
      const asYears = bare === 'years' || (bare === 'auto' && n.value <= 40)
      months = Math.round(asYears ? n.value * 12 : n.value)
      found = true
      i = n.end - 1
    }
  }
  if (!found || months <= 0 || (o.maxMonths && months > o.maxMonths)) return null
  return { value: months, complete: unitSeen }
}

// ------------------------------------------------------------------ dates
const MONTHS: Record<string, number> = {
  jan: 1, january: 1, feb: 2, february: 2, mar: 3, march: 3, apr: 4, april: 4, may: 5, jun: 6, june: 6, jul: 7, july: 7,
  aug: 8, august: 8, sep: 9, sept: 9, september: 9, oct: 10, october: 10, nov: 11, november: 11, dec: 12, december: 12,
  'जनवरी': 1, 'फ़रवरी': 2, 'फरवरी': 2, 'मार्च': 3, 'अप्रैल': 4, 'अप्रेल': 4, 'मई': 5, 'जून': 6, 'जुलाई': 7, 'अगस्त': 8,
  'सितंबर': 9, 'सितम्बर': 9, 'अक्टूबर': 10, 'अक्तूबर': 10, 'नवंबर': 11, 'नवम्बर': 11, 'दिसंबर': 12, 'दिसम्बर': 12,
}

function validDate(y: number, m: number, d: number): string | null {
  if (!(y >= 1900 && y <= 2100 && m >= 1 && m <= 12 && d >= 1 && d <= 31)) return null
  const dt = new Date(Date.UTC(y, m - 1, d))
  if (dt.getUTCMonth() !== m - 1) return null // 30 February etc.
  return `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`
}

/** Year from tokens: "1990", "nineteen ninety", "nineteen ninety five", "two thousand five", "उन्नीस सौ नब्बे". */
function yearFrom(t: string[], i: number): number | null {
  if (i >= t.length) return null
  if (/^\d{4}$/.test(t[i])) return +t[i]
  if (/^\d{2}$/.test(t[i]) && /^\d{2}$/.test(t[i + 1] ?? '')) return +(t[i] + t[i + 1])
  const whole = numberFrom(t, i)
  if (whole && whole.value >= 1900 && whole.value <= 2100) return whole.value
  // "nineteen ninety (five)": a 2-digit century word, then the rest
  const c = unitOf(t[i])
  if (c !== undefined && (c === 19 || c === 20)) {
    const rest = t.slice(i + 1)
    if (rest[0] === 'oh' || rest[0] === 'o') { const d = unitOf(rest[1] ?? ''); return d !== undefined && d < 10 ? c * 100 + d : null }
    const r = numberFrom(rest, 0)
    if (r && r.value < 100) return c * 100 + r.value
  }
  return null
}

function dayFrom(tok: string | undefined): number | null {
  if (!tok) return null
  const m = tok.match(/^(\d{1,2})(st|nd|rd|th)?$/)
  if (m) return +m[1]
  return EN_ORD[tok] ?? unitOf(tok) ?? null
}

/** Date of birth → ISO "YYYY-MM-DD". */
export function date(text: string): Parsed<string> {
  const n = norm(text)
  const num = n.match(/\b(\d{1,2})\s*[/.\-\s]\s*(\d{1,2})\s*[/.\-\s]\s*(\d{4})\b/)
  if (num) {
    const v = validDate(+num[3], +num[2], +num[1])
    return v ? { value: v, complete: true } : null
  }
  const iso = n.match(/\b(\d{4})-(\d{2})-(\d{2})\b/)
  if (iso) { const v = validDate(+iso[1], +iso[2], +iso[3]); return v ? { value: v, complete: true } : null }
  const t = tokens(text).filter((x) => x !== 'of' && x !== 'the' && x !== 'तारीख' && x !== 'को')
  // compound day words: "twenty first", "twenty five"
  for (let i = 0; i < t.length; i++) {
    const month = MONTHS[t[i]]
    if (!month) continue
    // day before the month ("15 may", "twenty fifth may") or after it ("may 15th")
    let day: number | null = null
    let yearAt = i + 1
    const b1 = dayFrom(t[i - 1]), b2 = unitOf(t[i - 2] ?? '')
    if (b1 !== null) day = b2 !== undefined && b2 >= 20 && b2 % 10 === 0 && b1 < 10 ? b2 + b1 : b1
    else {
      const a1 = dayFrom(t[i + 1])
      if (a1 !== null && !/^\d{4}$/.test(t[i + 1])) {
        day = a1; yearAt = i + 2
        const a2 = dayFrom(t[i + 2])
        if (a1 >= 20 && a1 % 10 === 0 && a2 !== null && a2 < 10) { day = a1 + a2; yearAt = i + 3 }
      }
    }
    const year = yearFrom(t, yearAt)
    if (day === null || year === null) return null
    const v = validDate(year, month, day)
    return v ? { value: v, complete: true } : null
  }
  return null
}

// ------------------------------------------------------------------ digits, PAN, email
const DIGIT_WORD: Record<string, string> = {
  zero: '0', oh: '0', o: '0', nil: '0', one: '1', two: '2', to: '2', too: '2', three: '3', four: '4', for: '4', five: '5',
  six: '6', seven: '7', eight: '8', nine: '9',
  'शून्य': '0', 'ज़ीरो': '0', 'जीरो': '0', 'एक': '1', 'दो': '2', 'तीन': '3', 'चार': '4', 'पांच': '5', 'पाँच': '5', 'छह': '6',
  'छः': '6', 'सात': '7', 'आठ': '8', 'नौ': '9', shunya: '0', ek: '1', teen: '3', chaar: '4', paanch: '5', chhe: '6',
  saat: '7', aath: '8', nau: '9',
}
const REPEAT: Record<string, number> = { double: 2, triple: 3, 'डबल': 2, 'ट्रिपल': 3 }

/** Spoken digits → digit string: "nine eight double seven 6 5…", "98765 43210". Non-digit words are ignored. */
export function digits(text: string): string {
  const t = tokens(text)
  let out = '', rep = 1
  for (const w of t) {
    if (w in REPEAT) { rep = REPEAT[w]; continue }
    const d = /^\d+$/.test(w) ? w : DIGIT_WORD[w]
    if (d !== undefined) { out += d.length === 1 ? d.repeat(rep) : d; rep = 1 }
  }
  return out
}

export function mobile(text: string): Parsed<string> {
  let d = digits(text)
  if (d.length === 12 && d.startsWith('91')) d = d.slice(2)
  if (d.length === 11 && d.startsWith('0')) d = d.slice(1)
  if (d.length > 10) return null
  return /^[6-9]\d{9}$/.test(d) ? { value: d, complete: true } : null
}

export function pincode(text: string): Parsed<string> {
  const d = digits(text)
  return /^[1-9]\d{5}$/.test(d) ? { value: d, complete: true } : null
}

const LETTER_NAME: Record<string, string> = {
  ay: 'a', bee: 'b', be: 'b', see: 'c', sea: 'c', cee: 'c', dee: 'd', ee: 'e', ef: 'f', eff: 'f', gee: 'g', ji: 'g', aitch: 'h', eich: 'h',
  eye: 'i', jay: 'j', jey: 'j', kay: 'k', el: 'l', ell: 'l', em: 'm', en: 'n', pee: 'p', pea: 'p', queue: 'q', cue: 'q',
  are: 'r', ar: 'r', es: 's', ess: 's', tee: 't', tea: 't', you: 'u', vee: 'v', double_u: 'w', ex: 'x', why: 'y', zed: 'z', zee: 'z',
}
const TO_DIGIT: Record<string, string> = { O: '0', D: '0', Q: '0', I: '1', L: '1', Z: '2', S: '5', B: '8', G: '6', T: '7' }
const TO_LETTER: Record<string, string> = { '0': 'O', '1': 'I', '2': 'Z', '5': 'S', '8': 'B', '6': 'G', '7': 'T' }

const PAN_FILLER = new Set(['my', 'pan', 'is', 'number', 'card', 'the', 'it', 'its', "it's", 'no', 'id', 'mera', 'hai', 'and', 'then'])

/** PAN from speech: "ABCPS1234K", "a b c p s 1 2 3 4 k", "A for Apple B for Ball …", "double", digit words.
 * Positions 1–5 and 10 must be letters, 6–9 digits; letter/digit look-alikes are fixed by position.
 * Scans every 10-character window, so filler words around the PAN don't matter. O(n). */
export function pan(text: string): Parsed<string> {
  const words = norm(text).replace(/double u\b/g, 'w').replace(/\b([a-z]) for [a-z]+/g, '$1').split(' ')
  let s = '', rep = 1
  for (const w of words) {
    if (!w || PAN_FILLER.has(w)) continue
    if (w in REPEAT) { rep = REPEAT[w]; continue }
    const piece = DIGIT_WORD[w] ?? LETTER_NAME[w] ?? (/^[a-z0-9]+$/.test(w) ? w : undefined)
    if (piece === undefined) continue
    s += piece.length === 1 ? piece.repeat(rep) : piece
    rep = 1
  }
  s = s.toUpperCase()
  for (let i = 0; i + 10 <= s.length; i++) {
    const c = s.slice(i, i + 10).split('')
    for (let k = 0; k < 10; k++) {
      const wantDigit = k >= 5 && k <= 8
      if (wantDigit && !/\d/.test(c[k])) c[k] = TO_DIGIT[c[k]] ?? c[k]
      if (!wantDigit && /\d/.test(c[k])) c[k] = TO_LETTER[c[k]] ?? c[k]
    }
    const v = c.join('')
    if (/^[A-Z]{3}P[A-Z]\d{4}[A-Z]$/.test(v)) return { value: v, complete: true }
  }
  return null
}

/** "rahul dot sharma at gmail dot com", "rahul underscore 90 at the rate yahoo dot co dot in". */
export function email(text: string): Parsed<string> {
  let s = norm(text)
    .replace(/\b(my )?(email|e-mail|mail)( id| address)?( is)?\b/g, ' ')
    .replace(/\b(at the rate( of)?|at sign)\b|ऐट द रेट|एट द रेट/g, ' @ ')
    .replace(/\b(dot|period)\b|डॉट|डोट/g, ' . ')
    .replace(/\bunderscore\b|अंडरस्कोर/g, ' _ ')
    .replace(/\b(dash|hyphen|minus)\b/g, ' - ')
  if (!s.includes('@')) {
    const i = s.lastIndexOf(' at ')
    if (i >= 0) s = s.slice(0, i) + ' @ ' + s.slice(i + 4)
  }
  s = s.replace(/\s+/g, '')
  return /^[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$/.test(s) ? { value: s, complete: /\.(com|in|org|net|co\.in|edu|gov\.in)$/.test(s) } : null
}

// ------------------------------------------------------------------ yes / no / agree
const YES = new Set(['yes', 'yeah', 'yep', 'yup', 'ya', 'correct', 'right', 'sure', 'ok', 'okay', 'absolutely', 'affirmative', 'confirm',
  'confirmed', 'proceed', 'continue', 'haan', 'han', 'haa', 'ha', 'ji', 'sahi', 'theek', 'thik', 'bilkul', 'hanji', 'हाँ', 'हां', 'हा',
  'जी', 'सही', 'ठीक', 'बिल्कुल', 'बिलकुल', 'हाँजी', 'हांजी', 'chalo', 'चलो', 'want', 'please', 'submit', 'agree'])
const NO = new Set(['no', 'nope', 'nah', 'wrong', 'incorrect', 'cancel', 'stop', 'nahi', 'nahin', 'na', 'galat', 'mat', 'नहीं', 'नही',
  'ना', 'गलत', 'ग़लत', 'मत', 'change', 'बदलो', 'badlo', 'skip', "don't", 'dont', 'not'])

/** 'yes' | 'no' | null. A negation anywhere wins ("not right", "सही नहीं"). */
export function yesNo(text: string): Parsed<'yes' | 'no'> {
  const t = tokens(text)
  if (t.some((w) => NO.has(w))) return { value: 'no', complete: true }
  if (t.some((w) => YES.has(w))) return { value: 'yes', complete: true }
  return null
}

/** Consent answer: "I agree", "मैं सहमत हूँ", "haan main sahmat hoon", or a plain yes/no. Anything else is asked again. */
export function agree(text: string): Parsed<boolean> {
  const n = norm(text)
  if (/\b(disagree|don'?t agree|do not agree|not agree)\b|असहमत|सहमत नहीं|sahmat nahi/.test(n)) return { value: false, complete: true }
  if (/\b(i )?agree\b|\bi consent\b|सहमत|sahmat|मंजूर|manjoor|manzoor/.test(n)) return { value: true, complete: true }
  // a plain yes / no to the direct question "Do you agree?" is a clear answer either way
  const yn = yesNo(text)?.value
  if (yn) return { value: yn === 'yes', complete: true }
  return null
}

// ------------------------------------------------------------------ choices
const ORDINAL: Record<string, number> = {
  first: 1, second: 2, third: 3, fourth: 4, fifth: 5, sixth: 6, seventh: 7, eighth: 8,
  'पहला': 1, 'पहली': 1, 'पहले': 1, 'दूसरा': 2, 'दूसरी': 2, 'दूसरे': 2, 'तीसरा': 3, 'तीसरी': 3, 'चौथा': 4, 'चौथी': 4, 'पांचवां': 5, 'पाँचवाँ': 5,
}
const CARDINAL: Record<string, number> = { '1': 1, '2': 2, '3': 3, '4': 4, '5': 5, '6': 6, '7': 7, '8': 8, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8 }

/** Levenshtein similarity 0..1, O(a·b) on short words only. */
export function similarity(a: string, b: string): number {
  if (a === b) return 1
  if (!a.length || !b.length) return 0
  let prev = Array.from({ length: b.length + 1 }, (_, i) => i)
  for (let i = 1; i <= a.length; i++) {
    const cur = [i]
    for (let j = 1; j <= b.length; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1))
    prev = cur
  }
  return 1 - prev[b.length] / Math.max(a.length, b.length)
}

const STOP = new Set(['the', 'a', 'an', 'i', 'am', 'is', 'my', 'it', 'its', 'of', 'and', 'or', 'in', 'to', 'for', 'want', 'would', 'like',
  'loan', 'please', 'मैं', 'है', 'हूँ', 'हूं', 'का', 'की', 'के', 'में', 'मेरा', 'मेरी', 'hai', 'hoon', 'mera', 'meri', 'mujhe', 'मुझे', 'चाहिए', 'chahiye'])

/**
 * Pick one option from what was said. Each option may carry extra synonyms (EN/HI).
 * Score = phrase containment (1) or the share of the option's words heard (fuzzy ≥ 0.8 per word).
 * The best must beat the runner-up, so an ambiguous answer is asked again. O(options · words).
 */
export function choice(text: string, options: Option[], synonyms: Record<string, string[]> = {}): Parsed<string> {
  const n = ' ' + norm(text).replace(/-/g, ' ') + ' '
  const heard = tokens(text.replace(/-/g, ' ')).filter((w) => !STOP.has(w))
  let best = { v: '', s: 0 }, second = 0
  for (const o of options) {
    const phrases = [o.label, o.value.replace(/_/g, ' '), ...(synonyms[o.value] ?? [])].map((p) => norm(p).replace(/-/g, ' '))
    let score = 0
    for (const p of phrases) {
      if (!p) continue
      if (n.includes(' ' + p + ' ')) { score = Math.max(score, 1 + p.length / 100); continue } // longer exact phrase wins ties
      const words = p.split(' ').filter((w) => !STOP.has(w) && w.length > 1)
      if (!words.length) continue
      let hit = 0
      for (const w of words) if (heard.some((h) => h === w || (w.length >= 4 && h.length >= 3 && similarity(h, w) >= 0.8))) hit++
      score = Math.max(score, (hit / words.length) * 0.9)
    }
    if (score > best.s) { second = best.s; best = { v: o.value, s: score } } else if (score > second) second = score
  }
  // an exact phrase beats a shorter exact phrase ("not married" over "married"); otherwise a clear margin is required
  if ((best.s >= 1 && best.s > second) || (best.s >= 0.6 && best.s - second >= 0.15)) return { value: best.v, complete: best.s >= 0.9 }
  if (best.s >= 0.6) return null // two options fit equally: ask again
  // "the second one", "option 2", "दूसरा" — only when no option was named
  const all = tokens(text)
  if (all.length <= 4) {
    const numbered = all.includes('option') || all.includes('number') || all.includes('नंबर') || all.length === 1
    for (const w of all) {
      const k = ORDINAL[w] ?? (numbered ? CARDINAL[w] : undefined)
      if (k && k <= options.length) return { value: options[k - 1].value, complete: true }
    }
  }
  return null
}

// ------------------------------------------------------------------ names and free text
// Devanagari → Latin for names, so a Hindi recogniser's "राहुल शर्मा" still matches the PAN card.
const V_IND: Record<string, string> = { 'अ': 'a', 'आ': 'aa', 'इ': 'i', 'ई': 'ee', 'उ': 'u', 'ऊ': 'oo', 'ऋ': 'ri', 'ए': 'e', 'ऐ': 'ai', 'ओ': 'o', 'औ': 'au' }
const MATRA: Record<string, string> = { 'ा': 'a', 'ि': 'i', 'ी': 'i', 'ु': 'u', 'ू': 'oo', 'ृ': 'ri', 'े': 'e', 'ै': 'ai', 'ो': 'o', 'ौ': 'au', 'ॉ': 'o' }
const CONS: Record<string, string> = {
  'क': 'k', 'ख': 'kh', 'ग': 'g', 'घ': 'gh', 'ङ': 'n', 'च': 'ch', 'छ': 'chh', 'ज': 'j', 'झ': 'jh', 'ञ': 'n', 'ट': 't', 'ठ': 'th',
  'ड': 'd', 'ढ': 'dh', 'ण': 'n', 'त': 't', 'थ': 'th', 'द': 'd', 'ध': 'dh', 'न': 'n', 'प': 'p', 'फ': 'ph', 'ब': 'b', 'भ': 'bh',
  'म': 'm', 'य': 'y', 'र': 'r', 'ल': 'l', 'व': 'v', 'श': 'sh', 'ष': 'sh', 'स': 's', 'ह': 'h', 'ळ': 'l',
  'क़': 'q', 'ख़': 'kh', 'ग़': 'gh', 'ज़': 'z', 'ड़': 'r', 'ढ़': 'rh', 'फ़': 'f', 'य़': 'y',
}

/** Simple transliteration with word-final schwa deletion ("राहुल" → "Rahul", "शर्मा" → "Sharma"). O(n). */
export function translit(word: string): string {
  const ch = [...word.normalize('NFC')]
  let out = ''
  for (let i = 0; i < ch.length; i++) {
    let c = ch[i]
    if (ch[i + 1] === '़') { c = c + '़'; i++ }
    if (V_IND[c]) { out += V_IND[c]; continue }
    if (c === 'ं' || c === 'ँ') { out += 'n'; continue }
    if (c === 'ः') { out += 'h'; continue }
    const k = CONS[c]
    if (k === undefined) { if (/[a-z]/i.test(c)) out += c; continue }
    out += k
    const next = ch[i + 1]
    if (next === '्') { i++; continue } // virama: no vowel
    if (next && MATRA[next] !== undefined) { out += MATRA[next]; i++; continue }
    const last = i === ch.length - 1
    if (!last) out += 'a' // inherent vowel, dropped at word end (schwa deletion)
  }
  return out.charAt(0).toUpperCase() + out.slice(1)
}

const NAME_PREFIX = /^(my (full |first |last )?name is|name is|i am|i'm|it is|it's|this is|मेरा नाम|मेरे पिता का नाम|पिता का नाम|नाम|mera naam|naam)\s+/i
const NAME_SUFFIX = /\s+(hai|he|है|हैं|hoon|hun|हूँ|हूं)$/i

/** A person's name in the form's alphabet (letters, space, . ' -), title-cased. */
export function name(text: string): Parsed<string> {
  let s = text.trim().replace(NAME_PREFIX, '').replace(NAME_SUFFIX, '').trim()
  if (/[\u0900-\u097F]/.test(s)) s = s.split(/\s+/).map(translit).join(' ')
  s = s.replace(/[^A-Za-z .'-]/g, '').replace(/\s+/g, ' ').trim()
  if (s.length < 1 || s.length > 100 || !/^[A-Za-z]/.test(s)) return null
  // all-lower or all-caps words are title-cased; single letters are initials; mixed case ("McDonald") is kept
  s = s.split(' ').map((w) => (w.length === 1 ? w.toUpperCase()
    : w === w.toLowerCase() || w === w.toUpperCase() ? w[0].toUpperCase() + w.slice(1).toLowerCase() : w)).join(' ')
  return { value: s, complete: s.includes(' ') || s.length >= 3 }
}

/** Free text (employer, address line): trimmed, Devanagari transliterated. */
export function text(raw: string, max = 200): Parsed<string> {
  let s = raw.trim().replace(/^(it is|it's|my \w+ is|मेरा \S+ है)\s+/i, '')
  if (/[\u0900-\u097F]/.test(s)) s = s.split(/\s+/).map((w) => (/[\u0900-\u097F]/.test(w) ? translit(w) : w)).join(' ')
  s = s.replace(/\s+/g, ' ').trim().slice(0, max)
  return s.length >= 2 ? { value: s, complete: s.length >= 3 } : null
}

// ------------------------------------------------------------------ speaking values back
const MONTH_NAME_EN = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
const MONTH_NAME_HI = ['जनवरी', 'फ़रवरी', 'मार्च', 'अप्रैल', 'मई', 'जून', 'जुलाई', 'अगस्त', 'सितंबर', 'अक्टूबर', 'नवंबर', 'दिसंबर']

export function sayDate(iso: string, lang: Lang): string {
  const [y, m, d] = iso.split('-').map(Number)
  return `${d} ${(lang === 'hi' ? MONTH_NAME_HI : MONTH_NAME_EN)[m - 1]} ${y}`
}

/** "₹45 lakh", "₹1.2 crore", "₹52,000" — how people say amounts in India. */
export function sayMoney(rupees: number, lang: Lang): string {
  const crore = lang === 'hi' ? 'करोड़' : 'crore', lakh = lang === 'hi' ? 'लाख' : 'lakh'
  const trim = (x: number) => String(Math.round(x * 100) / 100)
  if (rupees >= 1e7) return `₹${trim(rupees / 1e7)} ${crore}`
  if (rupees >= 1e5) return `₹${trim(rupees / 1e5)} ${lakh}`
  return '₹' + rupees.toLocaleString('en-IN')
}

export function sayMonths(months: number, lang: Lang): string {
  const y = Math.floor(months / 12), m = months % 12
  if (lang === 'hi') return [y ? `${y} साल` : '', m ? `${m} महीने` : ''].filter(Boolean).join(' ')
  return [y ? `${y} year${y > 1 ? 's' : ''}` : '', m ? `${m} month${m > 1 ? 's' : ''}` : ''].filter(Boolean).join(' ')
}

/** Spell a code character by character so speech engines don't read it as a word: "A B C P S 1 2 3 4 K". */
export function spell(code: string): string {
  return code.split('').join(' ')
}
