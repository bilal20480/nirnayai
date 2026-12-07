/**
 * What to ask, how to understand the answer and where to save it (docs/18 §3).
 * The server's completeness list (`GET /applications/{id}/completeness`) drives the order, so
 * the assistant only ever asks for what is still missing. Pure module: unit-tested with node.
 */
import * as P from './parse.ts'
import type { Lang, Option, Parsed } from './parse.ts'

export type Section = 'loan' | 'property' | 'personal' | 'employment' | 'financials'
export interface Patch { section: Section; applicant?: number; body: Record<string, unknown> }
export type T2 = Record<Lang, string>

export interface Question {
  field: string              // completeness path, e.g. applicants/0/personal/date_of_birth
  ask: T2
  example: T2                // said after a miss: "For example: 15 May 1990"
  hear: 'en' | 'lang'        // names, PAN, email and addresses are heard in en-IN even in Hindi mode
  parse: (text: string) => Parsed<unknown>
  say?: (v: unknown, lang: Lang) => string // read-back; questions with `say` are confirmed before saving
  options?: Option[]          // shown as tap targets too
  save: (v: unknown) => Patch
  kind?: 'address' | 'yesno'
}

export interface Ctx {
  lang: Lang
  enums: Record<string, Option[]>
  states: string[]
  limits?: { min_amount: number; max_amount: number; min_tenure_months: number; max_tenure_months: number }
}

// ------------------------------------------------------------------ synonyms (EN / HI / Hinglish)
export const SYN: Record<string, Record<string, string[]>> = {
  product: {
    HOME_LOAN: ['home loan', 'house loan', 'housing loan', 'home', 'house', 'flat', 'buy a house', 'घर', 'होम लोन', 'मकान', 'ghar', 'makaan'],
    LAP: ['loan against property', 'against property', 'lap', 'mortgage', 'property loan', 'प्रॉपर्टी पर लोन', 'संपत्ति', 'property ke against'],
  },
  purpose: {
    PURCHASE_BUILDER: ['builder', 'new flat', 'from a builder', 'new project', 'बिल्डर', 'नया फ्लैट'],
    PURCHASE_RESALE: ['resale', 'second hand', 'ready house', 'old house', 'from an owner', 'रीसेल', 'पुराना'],
    SELF_CONSTRUCTION: ['construct', 'build on my plot', 'construction', 'build a house', 'बनवाना', 'निर्माण'],
    PLOT_PLUS_CONSTRUCTION: ['plot and construction', 'plot plus construction', 'buy a plot and build', 'प्लॉट और निर्माण'],
    EXTENSION: ['extension', 'extend', 'add a floor', 'add a room', 'विस्तार'],
    RENOVATION: ['renovation', 'renovate', 'repair', 'repairs', 'मरम्मत', 'रेनोवेशन'],
    BALANCE_TRANSFER: ['balance transfer', 'transfer my loan', 'shift my loan', 'बैलेंस ट्रांसफर'],
    TOP_UP: ['top up', 'topup', 'top-up', 'additional loan', 'टॉप अप'],
    BUSINESS_EXPANSION: ['business expansion', 'expand my business', 'business', 'व्यापार बढ़ाना'],
    WORKING_CAPITAL: ['working capital', 'वर्किंग कैपिटल'],
    PERSONAL_NEEDS: ['personal', 'wedding', 'education', 'medical', 'शादी', 'पढ़ाई', 'इलाज', 'निजी'],
    LAP_BALANCE_TRANSFER: ['balance transfer', 'transfer my loan', 'बैलेंस ट्रांसफर'],
  },
  gender: {
    MALE: ['male', 'man', 'purush', 'पुरुष', 'mard', 'आदमी', 'लड़का'], FEMALE: ['female', 'woman', 'lady', 'mahila', 'महिला', 'स्त्री', 'औरत'],
    TRANSGENDER: ['transgender', 'ट्रांसजेंडर', 'third gender'],
  },
  marital_status: {
    SINGLE: ['single', 'unmarried', 'not married', 'अविवाहित', 'कुंवारा', 'कुंवारी', 'kunwara'], MARRIED: ['married', 'शादीशुदा', 'विवाहित', 'shaadi shuda'],
    DIVORCED: ['divorced', 'तलाकशुदा', 'talaq'], WIDOWED: ['widow', 'widower', 'widowed', 'विधवा', 'विधुर'],
  },
  residence_type: {
    OWNED: ['owned', 'own house', 'my own', 'apna', 'अपना', 'खुद का'], RENTED: ['rented', 'rent', 'on rent', 'kiraye', 'किराए', 'किराये'],
    FAMILY_OWNED: ['family owned', 'family', 'parents', 'parental', 'परिवार', 'पारिवारिक'],
    EMPLOYER_PROVIDED: ['employer', 'company accommodation', 'company quarter', 'quarters', 'कंपनी', 'सरकारी क्वार्टर'],
  },
  employment_type: {
    SALARIED: ['salaried', 'salary', 'job', 'service', 'naukri', 'नौकरी', 'वेतनभोगी', 'employee'],
    SELF_EMPLOYED_PROFESSIONAL: ['professional', 'doctor', 'lawyer', 'chartered accountant', 'architect', 'प्रोफेशनल', 'डॉक्टर', 'वकील'],
    SELF_EMPLOYED_BUSINESS: ['business', 'businessman', 'shop', 'trader', 'dhandha', 'व्यापार', 'बिज़नेस', 'बिजनेस', 'दुकान'],
    PENSIONER: ['pension', 'pensioner', 'retired', 'पेंशन', 'रिटायर'],
    NOT_EARNING: ['not working', 'not earning', 'housewife', 'homemaker', 'student', 'unemployed', 'गृहिणी', 'बेरोजगार'],
  },
  organisation_type: {
    GOVERNMENT: ['government', 'govt', 'sarkari', 'सरकारी'], PSU: ['psu', 'public sector', 'public sector undertaking'],
    MNC: ['mnc', 'multinational', 'multi national', 'एमएनसी'], PUBLIC_LIMITED: ['public limited', 'listed company'],
    PRIVATE_LIMITED: ['private limited', 'private', 'pvt ltd', 'प्राइवेट'], LLP: ['llp', 'limited liability partnership'],
    PARTNERSHIP: ['partnership', 'partnership firm', 'साझेदारी'], PROPRIETORSHIP: ['proprietorship', 'proprietor', 'sole proprietor', 'मालिक'],
    OTHER: ['other', 'अन्य'],
  },
  profession: {
    DOCTOR: ['doctor', 'डॉक्टर'], CHARTERED_ACCOUNTANT: ['chartered accountant', 'ca', 'सीए'], COMPANY_SECRETARY: ['company secretary', 'cs'],
    ARCHITECT: ['architect', 'आर्किटेक्ट'], ENGINEER: ['engineer', 'इंजीनियर'], LAWYER: ['lawyer', 'advocate', 'वकील'], OTHER: ['other', 'अन्य'],
  },
  relationship: {
    SPOUSE: ['wife', 'husband', 'spouse', 'पत्नी', 'पति'], PARENT: ['father', 'mother', 'parent', 'पिता', 'माता', 'पापा', 'मम्मी'],
    CHILD: ['son', 'daughter', 'child', 'बेटा', 'बेटी'], SIBLING: ['brother', 'sister', 'sibling', 'भाई', 'बहन'],
    BUSINESS_PARTNER: ['business partner', 'partner'], OTHER_RELATIVE: ['relative', 'uncle', 'aunt', 'cousin', 'रिश्तेदार'],
  },
  property_type: {
    APARTMENT: ['apartment', 'flat', 'फ्लैट', 'अपार्टमेंट'], INDEPENDENT_HOUSE: ['independent house', 'house', 'bungalow', 'kothi', 'मकान', 'घर'],
    VILLA: ['villa', 'विला'], PLOT: ['plot', 'land', 'प्लॉट', 'जमीन', 'ज़मीन'], COMMERCIAL_SHOP: ['shop', 'दुकान', 'dukaan'],
    COMMERCIAL_OFFICE: ['office', 'ऑफिस', 'दफ्तर'], INDUSTRIAL: ['industrial', 'factory', 'warehouse', 'godown', 'फैक्ट्री', 'गोदाम'],
  },
  transaction_type: {
    BUILDER_PURCHASE: ['builder', 'from a builder', 'new', 'बिल्डर', 'नया'], RESALE: ['resale', 'second hand', 'from an owner', 'रीसेल', 'पुराना'],
    SELF_CONSTRUCTION: ['build', 'construction', 'construct on my plot', 'बनवाना', 'निर्माण'], PLOT_PURCHASE: ['plot purchase', 'buying a plot', 'प्लॉट खरीद'],
    ALREADY_OWNED: ['already own', 'already owned', 'i own it', 'पहले से', 'मेरा है'],
  },
  occupancy: {
    SELF_OCCUPIED: ['self occupied', 'i live', 'we live', 'myself', 'खुद रहते', 'खुद'], RENTED: ['rented', 'tenant', 'on rent', 'किराए', 'kiraye'],
    VACANT: ['vacant', 'empty', 'khali', 'खाली'], UNDER_CONSTRUCTION: ['under construction', 'being built', 'बन रहा', 'निर्माणाधीन'],
  },
}

const STATE_HI: Record<string, string[]> = {
  'Maharashtra': ['महाराष्ट्र'], 'Uttar Pradesh': ['उत्तर प्रदेश', 'up', 'u p'], 'Delhi': ['दिल्ली', 'new delhi', 'नई दिल्ली'],
  'Karnataka': ['कर्नाटक'], 'Gujarat': ['गुजरात'], 'Rajasthan': ['राजस्थान'], 'Madhya Pradesh': ['मध्य प्रदेश', 'mp', 'm p'],
  'Bihar': ['बिहार'], 'West Bengal': ['पश्चिम बंगाल', 'bengal', 'wb'], 'Tamil Nadu': ['तमिलनाडु', 'tamilnadu', 'tn'],
  'Telangana': ['तेलंगाना'], 'Andhra Pradesh': ['आंध्र प्रदेश', 'ap'], 'Kerala': ['केरल'], 'Punjab': ['पंजाब'], 'Haryana': ['हरियाणा'],
  'Odisha': ['ओडिशा', 'orissa'], 'Jharkhand': ['झारखंड'], 'Chhattisgarh': ['छत्तीसगढ़'], 'Assam': ['असम'], 'Uttarakhand': ['उत्तराखंड'],
  'Himachal Pradesh': ['हिमाचल प्रदेश', 'himachal'], 'Goa': ['गोवा'], 'Jammu and Kashmir': ['जम्मू और कश्मीर', 'jammu kashmir', 'j&k', 'kashmir'],
  'Chandigarh': ['चंडीगढ़'], 'Puducherry': ['पुडुचेरी', 'pondicherry'],
}

/** State from the first digits of a PIN code (postal circles). Only unambiguous prefixes; always confirmed aloud. O(1). */
export function stateFromPin(pin: string): string | null {
  const p3 = +pin.slice(0, 3), p2 = +pin.slice(0, 2)
  if (p3 === 403) return 'Goa'
  if (p3 === 160) return 'Chandigarh'
  const table: [number, number, string][] = [
    [11, 11, 'Delhi'], [12, 13, 'Haryana'], [14, 15, 'Punjab'], [17, 17, 'Himachal Pradesh'], [18, 19, 'Jammu and Kashmir'],
    [20, 23, 'Uttar Pradesh'], [27, 28, 'Uttar Pradesh'], [30, 34, 'Rajasthan'], [36, 39, 'Gujarat'], [40, 44, 'Maharashtra'],
    [45, 48, 'Madhya Pradesh'], [49, 49, 'Chhattisgarh'], [50, 50, 'Telangana'], [51, 53, 'Andhra Pradesh'], [56, 59, 'Karnataka'],
    [60, 64, 'Tamil Nadu'], [67, 69, 'Kerala'], [70, 74, 'West Bengal'], [75, 77, 'Odisha'], [78, 78, 'Assam'], [80, 82, 'Bihar'],
    [84, 85, 'Bihar'], [83, 83, 'Jharkhand'],
  ]
  for (const [a, b, s] of table) if (p2 >= a && p2 <= b) return s
  return null
}

// ------------------------------------------------------------------ helpers
const rupeeStr = (n: unknown) => String(n)
const money = (bareUnit: number, min = 0, max = 1e11) => (t: string) => P.money(t, { bareUnit, min, max })
const sayMoney = (v: unknown, l: Lang) => P.sayMoney(v as number, l)
const sayMonths = (v: unknown, l: Lang) => P.sayMonths(v as number, l)
const pick = (enums: Record<string, Option[]>, key: string, syn = key) => {
  const opts = enums[key] ?? []
  return { options: opts, parse: (t: string) => P.choice(t, opts, SYN[syn] ?? {}) }
}
const labelOf = (opts: Option[]) => (v: unknown) => opts.find((o) => o.value === v)?.label ?? String(v)

// ------------------------------------------------------------------ the catalogue
/** The question for one missing field, or null if the voice flow doesn't ask it (consents are a phase of their own). */
export function questionFor(field: string, c: Ctx): Question | null {
  const L = c.limits
  if (field === 'loan/amount') return {
    field, hear: 'lang',
    ask: { en: 'How much loan do you need?', hi: 'आपको कितना लोन चाहिए?' },
    example: { en: 'For example: 45 lakh.', hi: 'जैसे: 45 लाख।' },
    parse: money(1e5, L?.min_amount ?? 0, L?.max_amount ?? 1e11), say: sayMoney,
    save: (v) => ({ section: 'loan', body: { amount: rupeeStr(v) } }),
  }
  if (field === 'loan/tenure_months') return {
    field, hear: 'lang',
    ask: { en: 'Over how many years would you like to repay?', hi: 'आप कितने साल में लोन चुकाना चाहेंगे?' },
    example: { en: 'For example: 20 years.', hi: 'जैसे: 20 साल।' },
    parse: (t) => { const r = P.duration(t, { bare: 'years', maxMonths: L?.max_tenure_months ?? 480 }); return r && r.value >= (L?.min_tenure_months ?? 12) ? r : null },
    say: sayMonths, save: (v) => ({ section: 'loan', body: { tenure_months: v } }),
  }
  if (field === 'property/identified') return {
    field, hear: 'lang', kind: 'yesno',
    ask: { en: 'Have you already chosen the property?', hi: 'क्या आपने प्रॉपर्टी चुन ली है?' },
    example: { en: 'Please say yes or no.', hi: 'कृपया हाँ या नहीं कहें।' },
    parse: P.yesNo, save: (v) => ({ section: 'property', body: { identified: v === 'yes' } }),
  }
  const propEnum = field.match(/^property\/(transaction_type|property_type|occupancy)$/)
  if (propEnum) {
    const key = propEnum[1], { options, parse } = pick(c.enums, key)
    const ask: Record<string, T2> = {
      transaction_type: { en: 'How are you getting the property? From a builder, resale, building on your own plot, buying a plot, or do you already own it?', hi: 'प्रॉपर्टी कैसे ले रहे हैं? बिल्डर से, रीसेल, अपने प्लॉट पर निर्माण, प्लॉट खरीद, या पहले से आपकी है?' },
      property_type: { en: 'What type of property is it? Flat, independent house, villa, plot, shop, office or industrial?', hi: 'प्रॉपर्टी किस तरह की है? फ्लैट, मकान, विला, प्लॉट, दुकान, ऑफिस या फैक्ट्री?' },
      occupancy: { en: 'Who uses the property now? You, tenants, is it vacant, or under construction?', hi: 'अभी प्रॉपर्टी में कौन रहता है? आप, किरायेदार, खाली है, या बन रही है?' },
    }
    return { field, hear: 'lang', ask: ask[key], example: { en: 'You can also tap an option.', hi: 'आप विकल्प पर टैप भी कर सकते हैं।' }, options, parse,
      save: (v) => ({ section: 'property', body: { [key]: v } }) }
  }
  if (field === 'property/value') return {
    field, hear: 'lang', ask: { en: 'What is the property worth, or its agreement value?', hi: 'प्रॉपर्टी की कीमत या एग्रीमेंट वैल्यू कितनी है?' },
    example: { en: 'For example: 80 lakh.', hi: 'जैसे: 80 लाख।' }, parse: money(1e5, 1), say: sayMoney,
    save: (v) => ({ section: 'property', body: { value: rupeeStr(v) } }),
  }
  if (field === 'property/stamp_duty_and_registration') return {
    field, hear: 'lang', ask: { en: 'How much are stamp duty and registration? Say zero if you don’t know yet.', hi: 'स्टांप ड्यूटी और रजिस्ट्रेशन कितना है? पता न हो तो शून्य कहें।' },
    example: { en: 'For example: 5 lakh 60 thousand.', hi: 'जैसे: 5 लाख 60 हज़ार।' }, parse: money(1e5), say: sayMoney,
    save: (v) => ({ section: 'property', body: { stamp_duty_and_registration: rupeeStr(v) } }),
  }
  if (field === 'property/construction_cost') return {
    field, hear: 'lang', ask: { en: 'What is the estimated construction cost?', hi: 'निर्माण की अनुमानित लागत कितनी है?' },
    example: { en: 'For example: 30 lakh.', hi: 'जैसे: 30 लाख।' }, parse: money(1e5, 1), say: sayMoney,
    save: (v) => ({ section: 'property', body: { construction_cost: rupeeStr(v) } }),
  }
  if (field === 'property/address') return addressQuestion(field, { section: 'property' }, {
    en: 'Now the property address.', hi: 'अब प्रॉपर्टी का पता।' })

  const m = field.match(/^applicants\/(\d+)\/(personal|employment|financials)\/(\w+)$/)
  if (!m) return null
  const i = +m[1], sec = m[2] as Section, key = m[3]
  const who = i === 0 ? { en: 'your', hi: 'आपका' } : { en: `co-applicant ${i}'s`, hi: `सह-आवेदक ${i} का` }
  const save = (body: Record<string, unknown>): Patch => ({ section: sec, applicant: i, body })

  if (sec === 'personal') {
    if (key === 'first_name' || key === 'last_name') return {
      field, hear: 'en',
      ask: key === 'first_name' ? { en: `What is ${who.en} first name, as on the PAN card?`, hi: `${who.hi} पहला नाम क्या है, जैसा पैन कार्ड पर है?` }
        : { en: `And ${who.en} last name, or surname?`, hi: `और ${who.hi} उपनाम, यानी सरनेम?` },
      example: { en: 'Just the name, for example: Sharma.', hi: 'सिर्फ नाम, जैसे: Sharma.' },
      parse: P.name, say: (v) => String(v), save: (v) => save({ [key]: v }),
    }
    if (key === 'date_of_birth') return {
      field, hear: 'lang', ask: { en: `What is ${who.en} date of birth?`, hi: `${who.hi} जन्म तारीख क्या है?` },
      example: { en: 'For example: 15 May 1990.', hi: 'जैसे: 15 मई 1990।' }, parse: P.date, say: (v, l) => P.sayDate(String(v), l),
      save: (v) => save({ date_of_birth: v }),
    }
    if (key === 'pan') return {
      field, hear: 'en', ask: { en: `Please say ${who.en} PAN, letter by letter.`, hi: `${who.hi} पैन नंबर एक-एक अक्षर बोलें।` },
      example: { en: 'For example: A B C P S 1 2 3 4 K. You can also say A for Apple.', hi: 'जैसे: A B C P S 1 2 3 4 K.' },
      parse: P.pan, say: (v) => P.spell(String(v)), save: (v) => save({ pan: v }),
    }
    if (key === 'mobile') return {
      field, hear: 'lang', ask: { en: `What is ${who.en} mobile number?`, hi: `${who.hi} मोबाइल नंबर क्या है?` },
      example: { en: 'Ten digits, for example: 98765 43210.', hi: 'दस अंक, जैसे: 98765 43210।' },
      parse: P.mobile, say: (v) => P.spell(String(v)), save: (v) => save({ mobile: v }),
    }
    if (key === 'email') return {
      field, hear: 'en', ask: { en: 'What is your email address?', hi: 'आपका ईमेल पता क्या है?' },
      example: { en: 'For example: rahul dot sharma at gmail dot com.', hi: 'जैसे: rahul dot sharma at gmail dot com.' },
      parse: P.email, say: (v) => String(v).replace('@', ' at ').replace(/\./g, ' dot '), save: (v) => save({ email: v }),
    }
    if (key === 'current_address') return addressQuestion(field, { section: 'personal', applicant: i, key: 'current_address' },
      { en: `Now ${who.en} current address.`, hi: `अब ${who.hi} मौजूदा पता।` })
    if (key === 'permanent_address') return {
      field, hear: 'lang', kind: 'yesno',
      ask: { en: 'Is your permanent address the same as your current address?', hi: 'क्या आपका स्थायी पता मौजूदा पते जैसा ही है?' },
      example: { en: 'Please say yes or no.', hi: 'कृपया हाँ या नहीं कहें।' },
      parse: P.yesNo, save: (v) => save(v === 'yes' ? { permanent_same_as_current: true } : { permanent_same_as_current: false }),
    }
    const en = ({ gender: 'gender', marital_status: 'marital_status', residence_type: 'residence_type', relationship_to_primary: 'relationship' } as Record<string, string>)[key]
    if (en) {
      const { options, parse } = pick(c.enums, en)
      const ask: Record<string, T2> = {
        gender: { en: 'What is your gender? Male, female or transgender?', hi: 'आपका लिंग क्या है? पुरुष, महिला या ट्रांसजेंडर?' },
        marital_status: { en: 'Are you single, married, divorced or widowed?', hi: 'आप अविवाहित, विवाहित, तलाकशुदा या विधवा/विधुर हैं?' },
        residence_type: { en: 'Is your current home owned, rented, family owned, or provided by your employer?', hi: 'आपका मौजूदा घर अपना है, किराए का, परिवार का, या कंपनी का दिया हुआ?' },
        relationship_to_primary: { en: 'How is the co-applicant related to you?', hi: 'सह-आवेदक आपके क्या लगते हैं?' },
      }
      return { field, hear: 'lang', ask: ask[key], example: { en: 'You can also tap an option.', hi: 'आप विकल्प पर टैप भी कर सकते हैं।' }, options, parse,
        say: (v) => labelOf(options)(v), save: (v) => save({ [key]: v }) }
    }
    return null
  }

  if (sec === 'employment') {
    if (key === 'employment_type' || key === 'organisation_type' || key === 'profession') {
      const { options, parse } = pick(c.enums, key)
      const ask: Record<string, T2> = {
        employment_type: { en: 'Do you work in a job, run a business, or are you a self-employed professional like a doctor or CA?', hi: 'आप नौकरी करते हैं, व्यापार करते हैं, या डॉक्टर/सीए जैसे प्रोफेशनल हैं?' },
        organisation_type: { en: 'What kind of organisation is it? Government, PSU, MNC, private limited, public limited, partnership, or proprietorship?', hi: 'संस्था किस तरह की है? सरकारी, पीएसयू, एमएनसी, प्राइवेट लिमिटेड, पब्लिक लिमिटेड, साझेदारी या प्रोपराइटरशिप?' },
        profession: { en: 'What is your profession?', hi: 'आपका पेशा क्या है?' },
      }
      return { field, hear: 'lang', ask: ask[key], example: { en: 'You can also tap an option.', hi: 'आप विकल्प पर टैप भी कर सकते हैं।' }, options, parse,
        say: (v) => labelOf(options)(v), save: (v) => save({ [key]: v }) }
    }
    if (key === 'employer_name' || key === 'business_name') return {
      field, hear: 'en',
      ask: key === 'employer_name' ? { en: 'Which company do you work for?', hi: 'आप किस कंपनी में काम करते हैं?' } : { en: 'What is the name of your business?', hi: 'आपके व्यापार का नाम क्या है?' },
      example: { en: 'Just the name, for example: Infosys.', hi: 'सिर्फ नाम, जैसे: Infosys.' },
      parse: (t) => P.text(t, 100), say: (v) => String(v), save: (v) => save({ [key]: v }),
    }
    if (key === 'months_in_current_job' || key === 'total_experience_months' || key === 'business_vintage_months') {
      const ask: Record<string, T2> = {
        months_in_current_job: { en: 'How long have you been in this job?', hi: 'आप इस नौकरी में कितने समय से हैं?' },
        total_experience_months: { en: 'How many years of work experience do you have in total?', hi: 'आपका कुल कार्य अनुभव कितने साल का है?' },
        business_vintage_months: { en: 'How long has the business or practice been running?', hi: 'आपका व्यापार या प्रैक्टिस कितने समय से चल रहा है?' },
      }
      return { field, hear: 'lang', ask: ask[key], example: { en: 'For example: 4 years 6 months.', hi: 'जैसे: 4 साल 6 महीने।' },
        parse: (t) => P.duration(t, { bare: 'years', maxMonths: 1200 }), say: sayMonths, save: (v) => save({ [key]: v }) }
    }
    if (key === 'annual_turnover') return {
      field, hear: 'lang', ask: { en: 'What is the yearly turnover of the business?', hi: 'व्यापार का सालाना टर्नओवर कितना है?' },
      example: { en: 'For example: 1.5 crore.', hi: 'जैसे: डेढ़ करोड़।' }, parse: money(1e5, 1), say: sayMoney, save: (v) => save({ annual_turnover: rupeeStr(v) }),
    }
    return null
  }

  // financials
  if (key === 'net_monthly_income' || key === 'gross_monthly_income') return {
    field, hear: 'lang',
    ask: key === 'net_monthly_income' ? { en: 'How much do you take home every month, after deductions?', hi: 'हर महीने कटौती के बाद आपके हाथ में कितनी सैलरी आती है?' }
      : { en: 'And your gross monthly income, before deductions?', hi: 'और कटौती से पहले कुल मासिक आय कितनी है?' },
    example: { en: 'For example: 1 lakh 20 thousand.', hi: 'जैसे: 1 लाख 20 हज़ार।' },
    parse: money(1e3, 1), say: sayMoney, save: (v) => save({ [key]: rupeeStr(v) }),
  }
  return null
}

// ------------------------------------------------------------------ addresses (four short questions)
export interface AddressTarget { section: 'personal' | 'property'; applicant?: number; key?: string }
export interface AddressPart { part: 'pincode' | 'state' | 'city' | 'line1'; ask: T2; example: T2; hear: 'en' | 'lang'; parse: (t: string) => Parsed<string>; options?: Option[] }

function addressQuestion(field: string, target: AddressTarget, intro: T2): Question {
  return {
    field, hear: 'en', kind: 'address', ask: intro, example: intro, parse: () => null,
    save: (v) => target.section === 'property'
      ? { section: 'property', body: { address: v } }
      : { section: 'personal', applicant: target.applicant, body: { [target.key ?? 'current_address']: v } },
  }
}

/** The parts of an address still to ask, in the order that is fastest to say: PIN → state (inferred) → city → line. */
export function addressParts(c: Ctx, have: Partial<Record<AddressPart['part'], string>> = {}): AddressPart[] {
  const states = c.states.map((s) => ({ value: s, label: s }))
  const all: AddressPart[] = [
    { part: 'pincode', hear: 'lang', ask: { en: 'What is the PIN code?', hi: 'पिन कोड क्या है?' }, example: { en: 'Six digits, for example: 4 1 1 0 0 1.', hi: 'छह अंक, जैसे: 4 1 1 0 0 1।' }, parse: P.pincode },
    { part: 'state', hear: 'lang', ask: { en: 'Which state is it in?', hi: 'यह किस राज्य में है?' }, example: { en: 'For example: Maharashtra.', hi: 'जैसे: महाराष्ट्र।' }, options: states,
      parse: (t) => P.choice(t, states, STATE_HI) },
    { part: 'city', hear: 'en', ask: { en: 'Which city or town?', hi: 'कौन सा शहर या कस्बा?' }, example: { en: 'For example: Pune.', hi: 'जैसे: Pune.' },
      parse: (t) => { const r = P.name(t); return r ? { value: r.value, complete: true } : null } },
    { part: 'line1', hear: 'en', ask: { en: 'And the house or flat number, building and street?', hi: 'और मकान या फ्लैट नंबर, बिल्डिंग और गली?' },
      example: { en: 'For example: Flat 402, Sunrise Towers, MG Road.', hi: 'जैसे: Flat 402, Sunrise Towers, MG Road.' }, parse: (t) => P.text(t, 200) },
  ]
  return all.filter((p) => !have[p.part])
}

// ------------------------------------------------------------------ order
const ORDER = ['loan/amount', 'loan/tenure_months', 'personal/first_name', 'personal/last_name', 'personal/date_of_birth', 'personal/gender',
  'personal/pan', 'personal/mobile', 'personal/email', 'personal/marital_status', 'personal/current_address', 'personal/residence_type',
  'personal/permanent_address', 'personal/relationship_to_primary', 'employment/employment_type', 'employment/employer_name',
  'employment/business_name', 'employment/profession', 'employment/organisation_type', 'employment/months_in_current_job',
  'employment/total_experience_months', 'employment/business_vintage_months', 'employment/annual_turnover',
  'financials/net_monthly_income', 'financials/gross_monthly_income', 'property/identified', 'property/transaction_type',
  'property/property_type', 'property/value', 'property/stamp_duty_and_registration', 'property/construction_cost',
  'property/occupancy', 'property/address']
const RANK = new Map(ORDER.map((k, i) => [k, i]))

/** Natural conversation order: loan, then each applicant (identity → contact → address → work → income), then property. O(m log m). */
export function order(fields: string[]): string[] {
  const key = (f: string) => {
    const m = f.match(/^applicants\/(\d+)\/(.+)$/)
    const applicant = m ? +m[1] : f.startsWith('loan/') ? -1 : 99
    return [applicant, RANK.get(m ? m[2] : f) ?? 500] as const
  }
  return [...fields].sort((a, b) => { const x = key(a), y = key(b); return x[0] - y[0] || x[1] - y[1] })
}

/** Consent fields are a phase of their own: [applicantIndex, purpose]. */
export function consentsNeeded(fields: string[]): [number, string][] {
  const out: [number, string][] = []
  for (const f of fields) { const m = f.match(/^applicants\/(\d+)\/consents\/(\w+)$/); if (m) out.push([+m[1], m[2]]) }
  return out
}
