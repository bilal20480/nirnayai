// Run: npm test   (Node ≥ 22.6 runs TypeScript directly)
import assert from 'node:assert/strict'
import { test } from 'node:test'
import * as P from '../src/lib/voice/parse.ts'

const v = <T,>(r: P.Parsed<T>) => r?.value ?? null

test('money: Indian units, words, digits, Hindi, fractions', () => {
  const cases: [string, number][] = [
    ['45 lakh', 45_00_000], ['forty five lakh', 45_00_000], ['₹45,00,000', 45_00_000], ['1.2 crore', 1_20_00_000],
    ['1 lakh 80 thousand', 1_80_000], ['two crore fifty lakh', 2_50_00_000], ['पैंतालीस लाख', 45_00_000],
    ['चालीस लाख पचास हज़ार', 40_50_000], ['साढ़े चार लाख', 4_50_000], ['डेढ़ करोड़', 1_50_00_000], ['४५ लाख', 45_00_000],
    ['I want a loan of 50 lakh rupees', 50_00_000], ['one point two crore', 1_20_00_000], ['52000', 52_000],
    ['fifty two thousand', 52_000], ['1,50,000', 1_50_000], ['pachas lakh', 50_00_000], ['45L', 45_00_000],
    ['three hundred thousand', 3_00_000], ['a lakh and a half', 1_50_000],
  ]
  for (const [t, want] of cases) assert.equal(v(P.money(t)), want, t)
  assert.equal(v(P.money('forty five', { bareUnit: 1e5 })), 45_00_000)
  assert.equal(P.money('45')?.complete, false) // might still be followed by "lakh": keep listening
  assert.equal(P.money('45 lakh')?.complete, true)
  assert.equal(P.money('I do not know'), null)
  assert.equal(P.money('99 crore', { max: 10_00_00_000 }), null)
})

test('duration: years, months, mixed, Hindi, bare', () => {
  const cases: [string, number][] = [
    ['20 years', 240], ['240 months', 240], ['4 years 6 months', 54], ['बीस साल', 240], ['डेढ़ साल', 18],
    ['15 saal', 180], ['six months', 6], ['twenty five years', 300], ['20', 240], ['20, I mean 25 years', 300],
  ]
  for (const [t, want] of cases) assert.equal(v(P.duration(t)), want, t)
  assert.equal(v(P.duration('48', { bare: 'months' })), 48)
  assert.equal(P.duration('600 months', { maxMonths: 480 }), null)
})

test('dates of birth in every common spoken form', () => {
  const cases: [string, string][] = [
    ['15 May 1990', '1990-05-15'], ['15/05/1990', '1990-05-15'], ['15-5-1990', '1990-05-15'], ['15th of May 1990', '1990-05-15'],
    ['fifteen may nineteen ninety', '1990-05-15'], ['May 15th, 1990', '1990-05-15'], ['twenty fifth december 1985', '1985-12-25'],
    ['15 मई 1990', '1990-05-15'], ['3 march two thousand five', '2005-03-03'], ['1 jan nineteen ninety nine', '1999-01-01'],
    ['my date of birth is 2 oct 1988', '1988-10-02'], ['१५ मई १९९०', '1990-05-15'], ['7 july nineteen oh five', '1905-07-07'],
  ]
  for (const [t, want] of cases) assert.equal(v(P.date(t)), want, t)
  assert.equal(P.date('30 february 1990'), null)
  assert.equal(P.date('15 may'), null) // no year: ask again
})

test('PAN from letters, words, phonetics and look-alikes', () => {
  const cases = [
    'ABCPS1234K', 'a b c p s 1 2 3 4 k', 'A B C P S one two three four K', 'my pan is abcps 1234 k',
    'A for apple B for ball C for cat P for parrot S for sun 1 2 3 4 K for kite', 'ABCPS12 34K', 'abcps one two three four kay',
  ]
  for (const t of cases) assert.equal(v(P.pan(t)), 'ABCPS1234K', t)
  assert.equal(v(P.pan('ABCPS I2E4 K')), null) // E is not a digit look-alike: refuse rather than guess
  assert.equal(v(P.pan('ABCPSI234K')), 'ABCPS1234K') // I in a digit position is a 1
  assert.equal(P.pan('AAACI1234B'), null) // company PAN, not a person
})

test('mobile, PIN code and spoken digits', () => {
  assert.equal(v(P.mobile('nine eight seven six five four three two one zero')), '9876543210')
  assert.equal(v(P.mobile('98765 43210')), '9876543210')
  assert.equal(v(P.mobile('+91 98765 43210')), '9876543210')
  assert.equal(v(P.mobile('nine eight double seven six five four three two one')), '9877654321')
  assert.equal(v(P.mobile('नौ आठ सात छह पांच चार तीन दो एक शून्य')), '9876543210')
  assert.equal(P.mobile('12345 67890'), null) // must start 6-9
  assert.equal(v(P.pincode('four one one zero zero one')), '411001')
  assert.equal(v(P.pincode('411 001')), '411001')
  assert.equal(P.pincode('011001'), null)
})

test('email dictation', () => {
  assert.equal(v(P.email('rahul dot sharma at gmail dot com')), 'rahul.sharma@gmail.com')
  assert.equal(v(P.email('my email is rahul underscore 90 at the rate yahoo dot co dot in')), 'rahul_90@yahoo.co.in')
  assert.equal(v(P.email('Rahul.Sharma@Gmail.com')), 'rahul.sharma@gmail.com')
  assert.equal(P.email('rahul at gmail'), null)
})

test('yes / no / agree in English, Hindi and Hinglish; negation wins', () => {
  for (const t of ['yes', 'yeah that is correct', 'haan', 'हाँ जी', 'sahi hai', 'ठीक है', 'okay go ahead']) assert.equal(v(P.yesNo(t)), 'yes', t)
  for (const t of ['no', 'not right', 'nahi', 'नहीं', 'गलत है', 'that is wrong', 'सही नहीं है']) assert.equal(v(P.yesNo(t)), 'no', t)
  assert.equal(P.yesNo('hmm let me think'), null)
  for (const t of ['I agree', 'agree', 'मैं सहमत हूँ', 'haan main sahmat hoon', 'yes I consent', 'हाँ', 'yes']) assert.equal(v(P.agree(t)), true, t)
  for (const t of ['I do not agree', 'असहमत', 'मैं सहमत नहीं हूँ', 'no']) assert.equal(v(P.agree(t)), false, t)
  assert.equal(P.agree('what does this mean'), null)
})

test('choices: labels, synonyms, fuzzy, ordinals, ambiguity', () => {
  const emp = [{ value: 'SALARIED', label: 'Salaried' }, { value: 'SELF_EMPLOYED_PROFESSIONAL', label: 'Self-employed professional' },
    { value: 'SELF_EMPLOYED_BUSINESS', label: 'Self-employed business' }]
  const syn = { SALARIED: ['job', 'naukri', 'नौकरी', 'service', 'salary'], SELF_EMPLOYED_BUSINESS: ['business', 'व्यापार', 'dhandha', 'shop'],
    SELF_EMPLOYED_PROFESSIONAL: ['doctor', 'lawyer', 'chartered accountant', 'professional'] }
  assert.equal(v(P.choice('I am salaried', emp, syn)), 'SALARIED')
  assert.equal(v(P.choice('मैं नौकरी करता हूँ', emp, syn)), 'SALARIED')
  assert.equal(v(P.choice('I run a business', emp, syn)), 'SELF_EMPLOYED_BUSINESS')
  assert.equal(v(P.choice('I am a doctor', emp, syn)), 'SELF_EMPLOYED_PROFESSIONAL')
  assert.equal(v(P.choice('salaryed', emp, syn)), 'SALARIED') // fuzzy
  assert.equal(v(P.choice('the second one', emp, syn)), 'SELF_EMPLOYED_PROFESSIONAL')
  assert.equal(v(P.choice('दूसरा', emp, syn)), 'SELF_EMPLOYED_PROFESSIONAL')
  assert.equal(P.choice('self employed', emp, syn), null) // ambiguous between the two: ask again
  assert.equal(P.choice('banana', emp, syn), null)
})

test('names: prefixes, casing, initials, Devanagari transliteration', () => {
  assert.equal(v(P.name('my name is rahul sharma')), 'Rahul Sharma')
  assert.equal(v(P.name('RAHUL K SHARMA')), 'Rahul K Sharma')
  assert.equal(v(P.name('मेरा नाम राहुल शर्मा है')), 'Rahul Sharma')
  assert.equal(P.translit('प्रिया'), 'Priya')
  assert.equal(P.translit('सुरेश'), 'Suresh')
  assert.equal(P.name('12345'), null)
})

test('speaking values back', () => {
  assert.equal(P.sayMoney(45_00_000, 'en'), '₹45 lakh')
  assert.equal(P.sayMoney(1_20_00_000, 'hi'), '₹1.2 करोड़')
  assert.equal(P.sayMoney(52_000, 'en'), '₹52,000')
  assert.equal(P.sayMonths(54, 'en'), '4 years 6 months')
  assert.equal(P.sayMonths(240, 'hi'), '20 साल')
  assert.equal(P.sayDate('1990-05-15', 'hi'), '15 मई 1990')
  assert.equal(P.spell('ABC'), 'A B C')
})
