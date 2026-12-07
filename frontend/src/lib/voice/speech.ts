/**
 * Speech in and out for the voice assistant (docs/18 §1–2).
 *
 * Latency design:
 * - On-device recognition (Chrome/Edge 139+ `processLocally`) when the language pack is present:
 *   no network round trip, and the audio never leaves the device.
 * - Interim results are parsed as they arrive. Once an interim transcript already parses to a
 *   complete answer and has been stable for `settleMs`, we stop the recogniser ourselves instead
 *   of waiting for the browser's end-of-speech timeout (≈1–2 s). This is speculative endpointing.
 * - Up to 3 alternatives per result: the first that parses wins (fixes "for" vs "4" kinds of errors).
 * - Half duplex: we never listen while speaking (no echo of our own voice); listening starts on the
 *   utterance `end` event, not on a timer.
 * - TTS uses a local voice when one exists (starts in < 50 ms) and is split into sentences (Chrome
 *   stops utterances longer than ~15 s).
 */
import type { Lang, Parsed } from './parse.ts'

/* Minimal typings: the Web Speech API is not in TypeScript's DOM lib for every target. */
interface SRAlternative { transcript: string; confidence: number }
interface SRResult { isFinal: boolean; length: number; [i: number]: SRAlternative }
interface SREvent { resultIndex: number; results: { length: number; [i: number]: SRResult } }
interface SRErrorEvent { error: string; message?: string }
interface SR {
  lang: string; continuous: boolean; interimResults: boolean; maxAlternatives: number; processLocally?: boolean
  onresult: ((e: SREvent) => void) | null; onerror: ((e: SRErrorEvent) => void) | null; onend: (() => void) | null
  onspeechend: (() => void) | null; onaudiostart: (() => void) | null
  start(): void; stop(): void; abort(): void
}
type SRCtor = (new () => SR) & {
  available?: (o: { langs: string[]; processLocally: boolean }) => Promise<string>
  install?: (o: { langs: string[]; processLocally: boolean }) => Promise<boolean>
}

const BCP47: Record<Lang, string> = { en: 'en-IN', hi: 'hi-IN' }

function ctor(): SRCtor | null {
  const w = window as unknown as { SpeechRecognition?: SRCtor; webkitSpeechRecognition?: SRCtor }
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null
}

export type OnDevice = 'available' | 'downloadable' | 'downloading' | 'unavailable' | 'unsupported'
export interface Caps { recognition: boolean; synthesis: boolean; onDevice: Record<Lang, OnDevice> }

/** What this browser can do. O(1) feature checks plus one async availability query per language. */
export async function capabilities(): Promise<Caps> {
  const C = ctor()
  const onDevice: Record<Lang, OnDevice> = { en: 'unsupported', hi: 'unsupported' }
  if (C?.available) {
    for (const l of ['en', 'hi'] as Lang[]) {
      try { onDevice[l] = (await C.available({ langs: [BCP47[l]], processLocally: true })) as OnDevice } catch { onDevice[l] = 'unavailable' }
    }
  }
  return { recognition: !!C, synthesis: 'speechSynthesis' in window, onDevice }
}

/** Download the on-device language pack (Chrome asks the user; may take a while on first use). */
export async function installOnDevice(lang: Lang): Promise<boolean> {
  const C = ctor()
  if (!C?.install) return false
  try { return await C.install({ langs: [BCP47[lang]], processLocally: true }) } catch { return false }
}

export type ListenEnd = 'parsed' | 'final' | 'silence' | 'cancelled' | 'error'
export interface Heard<T> {
  text: string            // best transcript
  value: T | null         // parsed value, null if nothing parsed
  end: ListenEnd
  error?: string          // not-allowed, network, audio-capture, language-not-supported…
  speechEndToResultMs: number | null // how long after the user stopped talking we had the answer
  early: boolean          // speculative endpoint fired (we did not wait for the browser timeout)
}

export interface ListenOptions<T> {
  lang: Lang
  parse: (text: string) => Parsed<T>
  onInterim?: (text: string, parsed: T | null) => void
  settleMs?: number       // stability window before an early stop (default 650 ms)
  silenceMs?: number      // give up if nothing is heard (default 8 s)
  onDevice?: boolean
}

export class VoiceIO {
  private cancelListen: (() => void) | null = null
  private voices: SpeechSynthesisVoice[] = []
  private speakToken = 0
  ttsBroken = false
  onTtsBroken: (() => void) | null = null
  muted = false
  rate = 1

  constructor() {
    if ('speechSynthesis' in window) {
      const load = () => { this.voices = window.speechSynthesis.getVoices() }
      load() // pre-warm: Chrome loads voices lazily, so ask early
      window.speechSynthesis.addEventListener?.('voiceschanged', load)
    }
  }

  static supported(): boolean { return !!ctor() }

  /** Best voice for a language: exact locale + local first, then same language, then anything. */
  voiceFor(lang: Lang): SpeechSynthesisVoice | null {
    const want = BCP47[lang].toLowerCase(), base = lang
    const score = (v: SpeechSynthesisVoice) => {
      const l = v.lang.toLowerCase().replace('_', '-')
      return (l === want ? 4 : l.startsWith(base) ? 2 : 0) + (v.localService ? 1 : 0) + (/google|natural|neural/i.test(v.name) ? 0.5 : 0)
    }
    let best: SpeechSynthesisVoice | null = null, s = 0
    for (const v of this.voices) { const x = score(v); if (x > s) { s = x; best = v } }
    return s >= 2 ? best : null
  }

  /** Speak and resolve when finished (or immediately when muted / unsupported). */
  speak(text: string, lang: Lang): Promise<void> {
    this.stopListening()
    if (this.muted || this.ttsBroken || !('speechSynthesis' in window) || !text.trim()) return Promise.resolve()
    const synth = window.speechSynthesis
    synth.cancel()
    // ₹ and codes read badly on some voices; sentences keep each utterance short
    const spoken = text.replace(/₹\s?/g, lang === 'hi' ? '' : 'rupees ').replace(/(\d),(?=\d)/g, '$1')
    const parts = spoken.split(/(?<=[.!?।])\s+/).filter((p) => p.trim())
    const voice = this.voiceFor(lang)
    const token = ++this.speakToken
    const rate = lang === 'hi' ? this.rate * 0.95 : this.rate
    /* One sentence at a time, each with a watchdog: some engines (no audio device, a stalled Chrome
       queue, a background tab) never fire `end`, and the conversation must never hang on that. */
    const one = (p: string) => new Promise<void>((resolve) => {
      const u = new SpeechSynthesisUtterance(p)
      u.lang = BCP47[lang]
      if (voice) u.voice = voice
      u.rate = rate
      let timer = 0
      const done = () => { window.clearTimeout(timer); resolve() }
      u.onend = done
      u.onerror = done
      // never started within 1.5 s → no working audio output: stop speaking for this session (text stays on screen)
      timer = window.setTimeout(() => { this.ttsBroken = true; this.onTtsBroken?.(); synth.cancel(); done() }, 1500)
      u.onstart = () => {
        window.clearTimeout(timer) // ~14 characters per second at rate 1, plus slack
        timer = window.setTimeout(() => { synth.cancel(); done() }, 2000 + (p.length / (14 * rate)) * 1000)
      }
      synth.speak(u)
    })
    return (async () => {
      for (const p of parts) {
        if (token !== this.speakToken) return // stopped or superseded
        await one(p)
      }
    })()
  }

  stopSpeaking(): void {
    this.speakToken++
    if ('speechSynthesis' in window) window.speechSynthesis.cancel()
  }

  stopListening(): void {
    this.cancelListen?.()
  }

  /** Listen for one answer. Never rejects: problems come back as `end: 'error'`. */
  listen<T>(o: ListenOptions<T>): Promise<Heard<T>> {
    const C = ctor()
    if (!C) return Promise.resolve({ text: '', value: null, end: 'error', error: 'unsupported', speechEndToResultMs: null, early: false })
    this.stopListening()
    const rec = new C()
    rec.lang = BCP47[o.lang]
    rec.continuous = false
    rec.interimResults = true
    rec.maxAlternatives = 3
    if (o.onDevice) { try { rec.processLocally = true } catch { /* older browsers */ } }
    const settle = o.settleMs ?? 650
    const silence = o.silenceMs ?? 8000

    return new Promise((resolve) => {
      let finished = false, best = '', bestValue: T | null = null, early = false
      let lastChange = performance.now(), speechEnd: number | null = null
      let settleTimer = 0, silenceTimer = 0
      const finish = (end: ListenEnd, error?: string) => {
        if (finished) return
        finished = true
        window.clearTimeout(settleTimer); window.clearTimeout(silenceTimer)
        this.cancelListen = null
        try { rec.abort() } catch { /* already stopped */ }
        const now = performance.now()
        resolve({ text: best, value: bestValue, end, error, early,
          speechEndToResultMs: best ? Math.round(now - (speechEnd ?? lastChange)) : null })
      }
      this.cancelListen = () => finish('cancelled')
      silenceTimer = window.setTimeout(() => finish(best ? 'final' : 'silence'), silence)

      rec.onresult = (e) => {
        window.clearTimeout(silenceTimer)
        silenceTimer = window.setTimeout(() => finish(best ? 'final' : 'silence'), silence)
        // assemble the transcript from all results; try each alternative of the newest one
        let prefix = ''
        for (let i = 0; i < e.resultIndex; i++) prefix += e.results[i][0].transcript + ' '
        const r = e.results[e.results.length - 1]
        let chosen = r[0].transcript, value: T | null = null, complete = false
        for (let k = 0; k < r.length; k++) {
          const cand = (prefix + r[k].transcript).trim()
          const p = o.parse(cand)
          if (p) { chosen = r[k].transcript; value = p.value; complete = p.complete; break }
        }
        const textNow = (prefix + chosen).trim()
        if (textNow !== best) lastChange = performance.now()
        best = textNow
        bestValue = value
        o.onInterim?.(best, value)
        if (r.isFinal) { speechEnd = speechEnd ?? performance.now(); finish(value !== null ? 'parsed' : 'final'); return }
        // speculative endpoint: a complete parse that stays the same for `settle` ms
        window.clearTimeout(settleTimer)
        if (value !== null && complete) {
          const snapshot = best
          settleTimer = window.setTimeout(() => {
            if (best === snapshot && !finished) { early = true; speechEnd = lastChange; finish('parsed') }
          }, settle)
        }
      }
      rec.onspeechend = () => { speechEnd = performance.now() }
      rec.onerror = (e) => {
        if (e.error === 'no-speech') finish('silence')
        else if (e.error === 'aborted') finish('cancelled')
        else finish('error', e.error)
      }
      rec.onend = () => finish(best ? (bestValue !== null ? 'parsed' : 'final') : 'silence')
      try { rec.start() } catch (err) { finish('error', String(err)) }
    })
  }
}
