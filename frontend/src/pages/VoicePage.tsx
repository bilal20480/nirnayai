import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Banner, Button, Card } from '../components/ui'
import { useConfig } from '../lib/config'
import { Assistant, type Phase, type View } from '../lib/voice/assistant'
import type { Lang } from '../lib/voice/parse'
import { capabilities, installOnDevice, VoiceIO, type Caps } from '../lib/voice/speech'

const STEPS: { key: Phase; en: string; hi: string }[] = [
  { key: 'loan', en: 'Loan type', hi: 'लोन का प्रकार' }, { key: 'documents', en: 'Documents', hi: 'दस्तावेज़' },
  { key: 'questions', en: 'Your details', hi: 'आपकी जानकारी' }, { key: 'consents', en: 'Consent', hi: 'सहमति' },
  { key: 'review', en: 'Review & submit', hi: 'जाँच और जमा' },
]

/** Apply by voice (docs/18). First asks whether the user wants voice assistance at all. */
export default function VoicePage() {
  const cfg = useConfig()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const resumeId = params.get('app')
  const [lang, setLang] = useState<Lang>('en')
  const [caps, setCaps] = useState<Caps | null>(null)
  const [installing, setInstalling] = useState(false)
  const [view, setView] = useState<View | null>(null)
  const [bot, setBot] = useState<Assistant | null>(null)

  useEffect(() => { capabilities().then(setCaps) }, [])
  useEffect(() => () => bot?.dispose(), [bot])

  const start = (withVoice: boolean) => {
    const a = new Assistant(cfg, withVoice && VoiceIO.supported())
    a.lang = lang
    a.onDevice = caps?.onDevice[lang] === 'available'
    a.subscribe(setView)
    setBot(a)
    setView(a.state)
    void a.run(resumeId) // must start inside the click: browsers only allow speech after a user gesture
  }

  if (!view || !bot) {
    const od = caps?.onDevice[lang]
    const T = (en: string, hi: string) => (lang === 'hi' ? hi : en)
    return (
      <div className="mx-auto max-w-2xl space-y-4">
        <Card title={T('Would you like voice assistance?', 'क्या आप आवाज़ से मदद चाहेंगे?')}
          subtitle={T('Saathi can fill your loan application with you: it asks one question at a time, reads your documents, and you just speak.',
            'साथी आपके साथ लोन आवेदन भर सकता है: एक-एक सवाल पूछेगा, आपके दस्तावेज़ पढ़ेगा, और आपको बस बोलना है।')}>
          <div className="space-y-4">
            <div className="flex gap-2" role="group" aria-label="Language">
              {(['en', 'hi'] as Lang[]).map((l) => (
                <button key={l} onClick={() => setLang(l)} aria-pressed={lang === l}
                  className={`rounded-full border px-4 py-1.5 text-sm font-semibold ${lang === l ? 'border-brand-700 bg-brand-700 text-white' : 'border-brand-200 text-brand-700'}`}>
                  {l === 'en' ? 'English' : 'हिंदी'}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap gap-3">
              <Button onClick={() => start(true)}>{T('Yes, guide me by voice', 'हाँ, आवाज़ से मदद करें')}</Button>
              <Button variant="secondary" onClick={() => navigate(resumeId ? `/applications/${resumeId}` : '/my')}>{T('No, I’ll fill the form myself', 'नहीं, मैं खुद फ़ॉर्म भरूँगा')}</Button>
            </div>
            {caps && !caps.recognition && (
              <Banner kind="warning">{T('This browser cannot recognise speech (use Chrome or Edge for voice). Saathi will still speak each question and you can type the answers.',
                'यह ब्राउज़र आवाज़ नहीं पहचानता (Chrome या Edge इस्तेमाल करें)। साथी सवाल बोलेगा और आप जवाब टाइप कर सकते हैं।')}</Banner>
            )}
            {caps?.recognition && (
              <div className="rounded-lg bg-slate-50 p-3 text-sm text-slate-700">
                <p className="font-semibold text-slate-900">{T('Privacy', 'गोपनीयता')}</p>
                {od === 'available'
                  ? <p>{T('Your voice is turned into text on this device. No audio leaves your computer and nothing is recorded.', 'आपकी आवाज़ इसी डिवाइस पर टेक्स्ट में बदली जाती है। कोई ऑडियो बाहर नहीं जाता और कुछ रिकॉर्ड नहीं होता।')}</p>
                  : <p>{T('Your browser sends your voice to its speech service (Google for Chrome) to turn it into text. We never record audio; only the text answers are saved to your application.',
                    'आपका ब्राउज़र आवाज़ को टेक्स्ट में बदलने के लिए उसकी स्पीच सेवा (Chrome में Google) को भेजता है। हम ऑडियो रिकॉर्ड नहीं करते; सिर्फ़ जवाब का टेक्स्ट सेव होता है।')}</p>}
                {(od === 'downloadable' || od === 'downloading') && (
                  <button className="mt-2 font-semibold text-brand-700 underline" disabled={installing}
                    onClick={async () => { setInstalling(true); await installOnDevice(lang); setCaps(await capabilities()); setInstalling(false) }}>
                    {installing || od === 'downloading' ? T('Downloading offline speech…', 'ऑफ़लाइन स्पीच डाउनलोड हो रही है…') : T('Download offline speech (faster and private)', 'ऑफ़लाइन स्पीच डाउनलोड करें (तेज़ और निजी)')}
                  </button>
                )}
                <p className="mt-1 text-xs text-slate-500">{T('Documents you upload here are read in memory to fill the form and are not stored. Your Aadhaar number is never sent back to the browser.',
                  'यहाँ अपलोड किए दस्तावेज़ सिर्फ़ फ़ॉर्म भरने के लिए पढ़े जाते हैं, सेव नहीं होते। आपका आधार नंबर ब्राउज़र को वापस नहीं भेजा जाता।')}</p>
              </div>
            )}
          </div>
        </Card>
      </div>
    )
  }
  return <Conversation view={view} bot={bot} lang={lang} />
}

function Conversation({ view, bot, lang }: { view: View; bot: Assistant; lang: Lang }) {
  const T = (en: string, hi: string) => (lang === 'hi' ? hi : en)
  const [typed, setTyped] = useState('')
  const end = useRef<HTMLDivElement>(null)
  const file = useRef<HTMLInputElement>(null)
  useEffect(() => { end.current?.scrollIntoView({ block: 'end', behavior: 'smooth' }) }, [view.turns.length, view.interim, view.busy])
  const step = STEPS.findIndex((s) => s.key === view.phase)
  const send = () => { if (typed.trim()) { bot.input({ kind: 'text', text: typed.trim() }); setTyped('') } }

  return (
    <div className="grid gap-5 lg:grid-cols-[1fr_18rem]">
      <section className="flex h-[70vh] flex-col overflow-hidden rounded-2xl border border-brand-200 bg-white" aria-label="Conversation with Saathi">
        <header className="flex items-center justify-between bg-brand-700 px-4 py-3 text-white">
          <div>
            <p className="font-semibold">Saathi · {T('voice application', 'आवाज़ से आवेदन')}</p>
            <p className="text-xs opacity-80">{view.caseNo ?? T('New application', 'नया आवेदन')}</p>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <button onClick={() => bot.setMuted(!view.muted)} className="rounded-full border border-white/40 px-2.5 py-1" aria-pressed={view.muted}>
              {view.muted ? T('🔇 Muted', '🔇 म्यूट') : T('🔊 Sound on', '🔊 आवाज़ चालू')}
            </button>
            {view.phase !== 'done' && (
              <button onClick={() => (view.paused ? bot.unpause() : bot.pause())} className="rounded-full border border-white/40 px-2.5 py-1">
                {view.paused ? T('▶ Resume', '▶ जारी रखें') : T('⏸ Pause', '⏸ रोकें')}
              </button>
            )}
          </div>
        </header>

        <div className="flex-1 space-y-3 overflow-y-auto p-4 text-sm" aria-live="polite">
          {view.turns.map((t, i) => (
            <div key={i} className={t.who === 'me' ? 'flex justify-end' : ''}>
              <div className={`max-w-[85%] rounded-2xl px-3.5 py-2 ${t.who === 'me' ? 'bg-brand-700 text-white' : 'bg-slate-100 text-slate-900'}`}>
                <p className="whitespace-pre-line">{t.text}</p>
                {t.meta && <p className="mt-0.5 text-[10px] opacity-70">{t.meta}</p>}
              </div>
            </div>
          ))}
          {view.preview && (
            <div className="rounded-xl border border-brand-200 bg-brand-50 p-3">
              <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-brand-700">{T('Read from your document', 'आपके दस्तावेज़ से पढ़ा गया')}</p>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
                {view.preview.map((s) => (
                  <div key={s.section + s.field} className="contents">
                    <dt className="text-slate-600 first-letter:uppercase">{s.label}</dt>
                    <dd className="font-medium text-slate-900">{s.display}{s.approximate && <span className="ml-1 text-xs text-slate-500">{T('(approx.)', '(लगभग)')}</span>}
                      {s.confidence < 0.85 && <span className="ml-1 text-xs text-amber-700">{T('please check', 'कृपया जाँचें')}</span>}</dd>
                  </div>
                ))}
              </dl>
            </div>
          )}
          {view.interim && <div className="flex justify-end"><p className="max-w-[85%] rounded-2xl border border-dashed border-brand-200 px-3 py-2 italic text-slate-500">{view.interim}</p></div>}
          {view.busy && <p className="text-xs text-slate-500" role="status">⏳ {view.busy}</p>}
          {view.error && <Banner>{view.error}</Banner>}
          {!view.audioOut && !view.muted && <Banner kind="warning">{T('Speech output isn’t working in this browser, so Saathi’s questions are shown here as text.', 'इस ब्राउज़र में आवाज़ नहीं चल रही, इसलिए साथी के सवाल यहाँ टेक्स्ट में दिख रहे हैं।')}</Banner>}
          <div ref={end} />
        </div>

        {view.phase !== 'done' ? (
          <div className="space-y-2 border-t border-slate-100 p-3">
            <div className="flex items-center gap-2 text-xs" role="status">
              <span className={`inline-block h-2.5 w-2.5 rounded-full ${view.listening ? 'animate-pulse bg-red-600' : view.speaking ? 'bg-brand-500' : 'bg-slate-300'}`} aria-hidden />
              <span className="text-slate-600">
                {view.paused ? T('Paused', 'रुका हुआ') : view.listening ? T('Listening… speak now', 'सुन रहा हूँ… अब बोलिए') : view.speaking ? T('Saathi is speaking', 'साथी बोल रहा है')
                  : view.voiceIn ? T('Waiting', 'प्रतीक्षा') : T('Type your answer', 'अपना जवाब टाइप करें')}
              </span>
              {view.speaking && <button className="ml-auto text-brand-700 underline" onClick={() => bot.io.stopSpeaking()}>{T('Skip speaking', 'बोलना छोड़ें')}</button>}
            </div>
            {view.options.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {view.options.map((o) => (
                  <button key={o.value} onClick={() => bot.input({ kind: 'choice', value: o.value })}
                    className="rounded-full border border-brand-200 px-3 py-1 text-xs font-medium text-brand-700 hover:bg-brand-50">{o.label}</button>
                ))}
              </div>
            )}
            {view.expectFile && (
              <div className="flex flex-wrap items-center gap-2 rounded-lg bg-brand-50 p-2">
                <input ref={file} type="file" accept="image/jpeg,image/png,image/webp,application/pdf" capture="environment" className="sr-only"
                  onChange={(e) => { const f = e.target.files?.[0]; if (f) bot.input({ kind: 'file', file: f }); e.target.value = '' }} />
                <Button onClick={() => file.current?.click()}>{T(`Upload ${view.expectFile}`, `${view.expectFile} अपलोड करें`)}</Button>
                <Button variant="ghost" onClick={() => bot.input({ kind: 'skip' })}>{T('Skip', 'छोड़ें')}</Button>
              </div>
            )}
            <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); send() }}>
              <label className="sr-only" htmlFor="voice-typed">{T('Type your answer', 'अपना जवाब टाइप करें')}</label>
              <input id="voice-typed" value={typed} onChange={(e) => setTyped(e.target.value)} maxLength={300}
                placeholder={T('Or type your answer…', 'या अपना जवाब टाइप करें…')} className="flex-1 rounded-full border border-slate-300 px-3 py-1.5 text-sm" />
              <button type="submit" disabled={!typed.trim()} className="rounded-full bg-brand-700 px-4 py-1.5 text-sm font-semibold text-white disabled:opacity-50">{T('Send', 'भेजें')}</button>
              <button type="button" onClick={() => bot.input({ kind: 'skip' })} className="rounded-full border border-slate-300 px-3 py-1.5 text-sm text-slate-600">{T('Skip', 'छोड़ें')}</button>
            </form>
          </div>
        ) : (
          <div className="flex flex-wrap gap-3 border-t border-slate-100 p-3">
            {view.appId && <Link to={`/applications/${view.appId}`} className="rounded-lg bg-brand-700 px-4 py-2 text-sm font-semibold text-white">{T('Open my application', 'मेरा आवेदन खोलें')} →</Link>}
            <Link to="/my" className="rounded-lg border border-brand-200 px-4 py-2 text-sm font-semibold text-brand-700">{T('My applications', 'मेरे आवेदन')}</Link>
          </div>
        )}
      </section>

      <aside className="space-y-4">
        <Card title={T('Progress', 'प्रगति')}>
          <ol className="space-y-2 text-sm">
            {STEPS.map((s, i) => (
              <li key={s.key} className="flex items-center gap-2">
                <span className={`flex h-5 w-5 items-center justify-center rounded-full text-[10px] font-bold ${i < step || view.phase === 'done' ? 'bg-brand-700 text-white' : i === step ? 'border-2 border-brand-700 text-brand-700' : 'border border-slate-300 text-slate-400'}`}>
                  {i < step || view.phase === 'done' ? '✓' : i + 1}
                </span>
                <span className={i === step ? 'font-semibold text-slate-900' : 'text-slate-600'}>{lang === 'hi' ? s.hi : s.en}</span>
              </li>
            ))}
          </ol>
          {view.progress && view.progress.total > 0 && (
            <div className="mt-3">
              <div className="h-2 overflow-hidden rounded-full bg-slate-100" role="progressbar" aria-valuemin={0} aria-valuemax={view.progress.total} aria-valuenow={view.progress.done}>
                <div className="h-full bg-brand-500 transition-all" style={{ width: `${Math.round((view.progress.done / view.progress.total) * 100)}%` }} />
              </div>
              <p className="mt-1 text-xs text-slate-600">{T(`${view.progress.done} of ${view.progress.total} details done`, `${view.progress.total} में से ${view.progress.done} जानकारी पूरी`)}</p>
            </div>
          )}
        </Card>
        <Card title={T('How to talk to Saathi', 'साथी से कैसे बात करें')}>
          <ul className="list-disc space-y-1 pl-4 text-xs text-slate-700">
            <li>{T('Speak after the red dot appears.', 'लाल बिंदु दिखने के बाद बोलें।')}</li>
            <li>{T('Say “repeat” to hear the question again, “skip” to answer later.', 'सवाल फिर सुनने के लिए “दोबारा”, बाद में जवाब देने के लिए “छोड़ो” कहें।')}</li>
            <li>{T('Spell your PAN letter by letter; “A for Apple” works too.', 'पैन एक-एक अक्षर बोलें; “A for Apple” भी चलेगा।')}</li>
            <li>{T('Amounts like “45 lakh” or “1.2 crore” are understood.', '“45 लाख” या “1.2 करोड़” जैसी राशि समझी जाती है।')}</li>
          </ul>
        </Card>
        <Card title={T('Response time', 'जवाब का समय')}>
          <p className="text-xs text-slate-600">{T('From the end of your answer to Saathi replying.', 'आपके जवाब के खत्म होने से साथी के बोलने तक।')}</p>
          <p className="mt-1 text-2xl font-semibold text-slate-900">{view.latency.last !== null ? `${view.latency.last} ms` : '—'}</p>
          {view.latency.avg !== null && (
            <p className="text-xs text-slate-600">{T(`Average ${view.latency.avg} ms over ${view.latency.turns} answers · ${view.latency.early} ended early`,
              `औसत ${view.latency.avg} ms, ${view.latency.turns} जवाब · ${view.latency.early} जल्दी पूरे`)}</p>
          )}
          <p className="mt-1 text-xs text-slate-500">{bot.onDevice ? T('Speech recognised on this device', 'आवाज़ इसी डिवाइस पर पहचानी गई') : view.voiceIn ? T('Speech recognised by the browser service', 'आवाज़ ब्राउज़र सेवा से पहचानी गई') : T('Typing mode', 'टाइपिंग मोड')}</p>
        </Card>
      </aside>
    </div>
  )
}
