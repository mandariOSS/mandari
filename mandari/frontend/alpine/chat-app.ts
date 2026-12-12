/**
 * KI-Assistent in Insight (templates/pages/chat.html mit partials/chat_einwilligung.html und chat_nachrichten.html),
 * vorher Inline-Skript mit Werten aus dem Template (Issue #172).
 *
 * Markup: `<div x-data="chatApp" data-adresse="<chat_message>" data-einwilligung="1|0" data-kennung="<Kennung>"
 * data-angemeldet="1|0">`. `data-kennung` ist die Einwilligungskennung des KI-Endpunkts: Hat der Anbieter seit dem
 * Seitenaufruf gewechselt, antwortet der Server mit 409 und die Seite lädt den Dialog neu. Das CSRF-Token kommt aus dem
 * Meta-Tag des Layouts.
 */

import { defineComponent } from '../js/alpine/component'
import { csrfToken } from '../js/csrf'

interface Quelle {
  title: string
  url: string
}

interface Nachricht {
  role: 'user' | 'assistant' | 'error'
  content: string
  sources?: Quelle[]
}

interface Antwort {
  error?: string
  message?: string
  response?: string
  sources?: Quelle[]
  remaining_today?: number
  remaining_week?: number
}

/** Höchste Höhe des Eingabefelds in px, danach rollt es */
const MAX_HOEHE = 140

export const chatApp = defineComponent(() => ({
  adresse: '',
  hasConsent: false,
  consentChecked: false,
  consentKennung: '',
  messages: [] as Nachricht[],
  input: '',
  isLoading: false,
  remainingToday: null as number | null,
  remainingWeek: null as number | null,
  isRegistered: false,
  minInputHeight: 56,

  init() {
    const daten = (this.$el as HTMLElement).dataset
    this.adresse = daten.adresse ?? ''
    this.hasConsent = daten.einwilligung === '1'
    this.consentKennung = daten.kennung ?? ''
    this.isRegistered = daten.angemeldet === '1'
  },

  autoResize(el: HTMLTextAreaElement) {
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, MAX_HOEHE)}px`
  },

  scrollToBottom() {
    this.$nextTick(() => {
      const container = this.$refs.chatMessages as HTMLElement | undefined
      if (container) container.scrollTop = container.scrollHeight
    })
  },

  async senden(nutzlast: Record<string, unknown>): Promise<Response> {
    return fetch(this.adresse, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
      body: JSON.stringify(nutzlast),
    })
  },

  async giveConsent() {
    if (!this.consentChecked) return
    let antwort: Response | null = null
    try {
      antwort = await this.senden({ consent: true, kennung: this.consentKennung })
    } catch {
      // Die Einwilligung prüft der Server ohnehin bei jeder Frage
    }
    if (antwort?.status === 409) {
      // Anbieter seit dem Seitenaufruf gewechselt: Dialog mit dem aktuellen Anbieter neu laden
      window.location.reload()
      return
    }
    this.hasConsent = true
  },

  handleSubmit() {
    const inhalt = this.input.trim()
    if (!inhalt || this.isLoading) return
    this.input = ''
    const feld = this.$refs.chatInput as HTMLTextAreaElement | undefined
    if (feld) feld.style.height = `${this.minInputHeight}px`
    void this.sendMessage(inhalt)
  },

  getChatHistory(): { role: string; content: string }[] {
    return this.messages
      .filter((m) => m.role === 'user' || m.role === 'assistant')
      .map((m) => ({ role: m.role, content: m.content }))
  },

  restAktualisieren(daten: Antwort) {
    if (daten.remaining_today !== undefined) {
      this.remainingToday = daten.remaining_today
      this.remainingWeek = daten.remaining_week ?? null
    }
  },

  async sendMessage(inhalt: string) {
    if (!inhalt.trim() || this.isLoading) return
    // Wie bisher: Der mitgesendete Verlauf enthält die neue Frage schon
    this.messages.push({ role: 'user', content: inhalt })
    this.isLoading = true
    this.scrollToBottom()
    try {
      const antwort = await this.senden({ message: inhalt, history: this.getChatHistory() })
      const daten = (await antwort.json()) as Antwort
      if (daten.error === 'consent_required') {
        this.hasConsent = false
        this.messages.pop()
      } else if (daten.error === 'rate_limited') {
        this.remainingToday = daten.remaining_today ?? null
        this.remainingWeek = daten.remaining_week ?? null
        this.messages.push({ role: 'error', content: daten.message ?? '' })
      } else if (daten.error === 'content_blocked') {
        this.messages.push({ role: 'error', content: daten.message ?? '' })
        this.restAktualisieren(daten)
      } else if (daten.error) {
        this.messages.push({ role: 'error', content: daten.message || daten.error })
      } else {
        this.messages.push({ role: 'assistant', content: daten.response ?? '', sources: daten.sources || [] })
        this.restAktualisieren(daten)
      }
    } catch {
      this.messages.push({ role: 'error', content: 'Verbindungsfehler. Bitte prüfen Sie Ihre Internetverbindung.' })
    } finally {
      this.isLoading = false
      this.scrollToBottom()
    }
  },
}))
