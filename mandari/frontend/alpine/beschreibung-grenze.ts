/**
 * Zähler unter dem Feld der TOP-Beschreibung (templates/work/faction/partials/_beschreibung_grenze.html, Template-Tag
 * `beschreibung_grenze`). Vorher Inline-Objekt mit Methode; der CSP-Build von Alpine kennt keine Methoden in
 * Inline-`x-data` (Issue #172).
 *
 * Markup: `<p x-data="beschreibungGrenze" data-feld="<id des Textfelds>">`. Gezählt werden Zeichen wie beim Server
 * (Zeilenumbruch einfach, Ränder ohne Leerraum). Mit `x-effect="n = zaehle(modell)"` folgt der Zähler auch
 * Zuweisungen ohne Eingabe.
 */

import { defineComponent } from '../js/alpine/component'

/** Zeichen einer Beschreibung wie beim Server: `\r\n` zählt einfach, Leerraum am Rand nicht. */
export function zeichenZahl(text: unknown): number {
  return [
    ...String(text || '')
      .replace(/\r\n/g, '\n')
      .trim(),
  ].length
}

export const beschreibungGrenze = defineComponent(() => ({
  n: 0,

  init() {
    const feld = document.getElementById((this.$el as HTMLElement).dataset.feld ?? '') as HTMLTextAreaElement | null
    if (!feld) return
    this.n = zeichenZahl(feld.value)
    feld.addEventListener('input', () => {
      this.n = zeichenZahl(feld.value)
    })
  },

  zaehle(text: unknown): number {
    return zeichenZahl(text)
  },

  /** Zu den Anhängen springen (Panel des TOP) */
  zuAnker(id: string) {
    document.getElementById(id)?.scrollIntoView({ block: 'start' })
  },
}))
