import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ApiError, saathi, type SaathiNotification, type SaathiReply } from '../lib/api'
import { when } from '../lib/format'
import { getSession, isStaff } from '../lib/session'

type Turn = { who: 'me' | 'saathi'; text: string; reply?: SaathiReply }

function useCaseId(): string | null {
  const m = useLocation().pathname.match(/^\/applications\/([0-9a-f-]{36})/)
  return m ? m[1] : null
}

/** Saathi chat (docs/17): answers from the user's own application, English or Hindi; staff get case briefs. */
export function SaathiChat() {
  const [open, setOpen] = useState(false)
  const [lang, setLang] = useState<'en' | 'hi'>('en')
  const [turns, setTurns] = useState<Turn[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const caseId = useCaseId()
  const staff = isStaff(getSession())
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => { end.current?.scrollIntoView({ block: 'end' }) }, [turns, open])
  useEffect(() => { setTurns([]) }, [caseId])

  const send = async (q: string) => {
    const question = q.trim()
    if (!question || busy) return
    setTurns((t) => [...t, { who: 'me', text: question }])
    setText('')
    setBusy(true)
    try {
      const r = await saathi.ask(question, caseId, lang)
      setTurns((t) => [...t, { who: 'saathi', text: r.text, reply: r }])
    } catch (e) {
      setTurns((t) => [...t, { who: 'saathi', text: e instanceof ApiError ? e.message : 'Sorry, something went wrong. Please try again.' }])
    } finally {
      setBusy(false)
    }
  }
  const starters = staff
    ? (caseId ? ['Summarise this case', 'What are the next actions?'] : ['Open a case and ask me for a brief'])
    : lang === 'hi' ? ['मेरे आवेदन की स्थिति?', 'आगे क्या करना है?', 'कौन से दस्तावेज़ बाकी हैं?', '40 लाख 20 साल की EMI'] : ['What is my status?', 'What should I do next?', 'Which documents are pending?', 'EMI for 40 lakh over 20 years']
  const last = [...turns].reverse().find((t) => t.reply)?.reply

  return (
    <div className="fixed bottom-5 right-5 z-40 print:hidden">
      {open && (
        <section className="mb-3 flex h-[32rem] w-[22rem] flex-col overflow-hidden rounded-2xl border border-brand-200 bg-white shadow-xl" aria-label="Saathi chat">
          <header className="flex items-center justify-between bg-brand-700 px-4 py-2.5 text-white">
            <div><p className="font-semibold">Saathi</p><p className="text-xs opacity-80">{staff ? 'Case assistant' : lang === 'hi' ? 'आपका लोन साथी' : 'Your loan companion'}</p></div>
            <div className="flex items-center gap-2 text-xs">
              {!staff && (
                <div className="flex overflow-hidden rounded-full border border-white/40" role="group" aria-label="Language">
                  {(['en', 'hi'] as const).map((l) => (
                    <button key={l} onClick={() => setLang(l)} className={`px-2 py-0.5 ${lang === l ? 'bg-white text-brand-700' : ''}`}>{l === 'en' ? 'EN' : 'हिं'}</button>
                  ))}
                </div>
              )}
              <button onClick={() => setOpen(false)} aria-label="Close" className="text-lg leading-none">×</button>
            </div>
          </header>
          <div className="flex-1 space-y-3 overflow-y-auto p-3 text-sm">
            {turns.length === 0 && (
              <p className="text-slate-600">{staff ? 'Ask me about the open case: a brief, or what is blocking it.' : lang === 'hi' ? 'नमस्ते! अपने लोन के बारे में कुछ भी पूछिए।' : 'Hello! Ask me anything about your loan application.'}</p>
            )}
            {turns.map((t, i) => (
              <div key={i} className={t.who === 'me' ? 'flex justify-end' : ''}>
                <div className={`max-w-[85%] rounded-2xl px-3 py-2 ${t.who === 'me' ? 'bg-brand-700 text-white' : 'bg-slate-100 text-slate-900'}`}>
                  <p className="whitespace-pre-line">{t.text}</p>
                  {t.reply?.cards.map((c, k) => (
                    <div key={k} className="mt-2 rounded-lg bg-white p-2 text-xs">
                      <p className="font-semibold text-slate-700">{c.title}</p>
                      {c.rows.map((r, j) => <p key={j} className="flex justify-between gap-2"><span className="text-slate-600">{r.label}</span><span className="text-right font-medium">{r.value}</span></p>)}
                    </div>
                  ))}
                  {t.reply && t.reply.actions.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-2">{t.reply.actions.map((a) => <Link key={a.href + a.label} to={a.href} className="rounded-full bg-white px-2.5 py-0.5 text-xs font-semibold text-brand-700">{a.label} →</Link>)}</div>
                  )}
                  {t.reply?.source === 'LLM' && <p className="mt-1 text-[10px] text-slate-500">Answered with AI from your application details.</p>}
                </div>
              </div>
            ))}
            {busy && <p className="text-xs text-slate-500">{lang === 'hi' ? 'साथी लिख रहा है…' : 'Saathi is typing…'}</p>}
            <div ref={end} />
          </div>
          <div className="border-t border-slate-100 p-2">
            <div className="mb-2 flex flex-wrap gap-1.5">
              {(last?.suggestions ?? starters).slice(0, 4).map((s) => (
                <button key={s} onClick={() => send(s)} className="rounded-full border border-brand-200 px-2.5 py-0.5 text-xs text-brand-700 hover:bg-brand-50">{s}</button>
              ))}
            </div>
            <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); send(text) }}>
              <label className="sr-only" htmlFor="saathi-q">Message</label>
              <input id="saathi-q" value={text} onChange={(e) => setText(e.target.value)} maxLength={500} placeholder={lang === 'hi' ? 'अपना सवाल लिखें…' : 'Type your question…'}
                className="flex-1 rounded-full border border-slate-300 px-3 py-1.5 text-sm" />
              <button type="submit" disabled={busy || !text.trim()} className="rounded-full bg-brand-700 px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-50">{lang === 'hi' ? 'भेजें' : 'Send'}</button>
            </form>
          </div>
        </section>
      )}
      <button onClick={() => setOpen(!open)} className="ml-auto flex items-center gap-2 rounded-full bg-brand-700 px-4 py-3 font-semibold text-white shadow-lg" aria-expanded={open}>
        <span aria-hidden>💬</span> Saathi
      </button>
    </div>
  )
}

/** Notification bell for the header: unread count, latest items, mark read on open. */
export function NotificationBell() {
  const [data, setData] = useState<{ unread: number; items: SaathiNotification[] } | null>(null)
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const load = useCallback(() => saathi.notifications().then(setData).catch(() => undefined), [])
  useEffect(() => {
    load()
    const id = window.setInterval(load, 15000)
    return () => window.clearInterval(id)
  }, [load])
  if (!data) return null
  const toggle = async () => {
    setOpen(!open)
    if (!open && data.unread) setData(await saathi.read())
  }
  return (
    <div className="relative">
      <button onClick={toggle} className="relative font-medium text-slate-600 hover:text-brand-700" aria-label={`Notifications, ${data.unread} unread`}>
        🔔{data.unread > 0 && <span className="absolute -right-2 -top-2 rounded-full bg-red-600 px-1.5 text-[10px] font-bold text-white">{data.unread}</span>}
      </button>
      {open && (
        <div className="absolute right-0 z-50 mt-2 w-80 rounded-xl border border-slate-200 bg-white p-2 text-sm shadow-xl">
          {data.items.length === 0 ? <p className="p-2 text-slate-600">No notifications yet.</p> : (
            <ul className="max-h-96 divide-y divide-slate-100 overflow-y-auto">
              {data.items.map((n) => (
                <li key={n.id}>
                  <button className="w-full p-2 text-left hover:bg-slate-50" onClick={() => { setOpen(false); if (n.link) navigate(n.link) }}>
                    <p className="font-medium text-slate-900">{n.title}</p>
                    <p className="text-xs text-slate-600">{n.body}</p>
                    <p className="text-[10px] text-slate-400">{when(n.created_at)}</p>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}
