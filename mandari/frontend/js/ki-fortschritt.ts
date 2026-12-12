// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Schritte einer KI-Recherche in Work, während sie läuft (Issue #1823).
 *
 * Eine Antwort dauert bis zu anderthalb Minuten. Statt stumm zu warten, zeigt die Seite, was die Recherche gerade tut
 * („Vorgänge gesucht: „Radweg““, „Vorgang gelesen: …“). Elemente mit `data-fortschritt` (Adresse der Schritte) und
 * `data-fortschritt-ziel` (Selektor des Bereichs), Formulare wie Knöpfe, schicken mit jeder Anfrage eine neue
 * Laufkennung im Feld `lauf` mit. Solange die Anfrage läuft, fragt die Seite die Schritte dieser Kennung ab und hängt neue Zeilen als
 * Text an (Bereich mit `aria-live`: Screenreader hören jeden neuen Schritt einmal; KERN: bei langen Ladezeiten
 * regelmäßig Statusmeldungen). Mit dem Ende der Anfrage endet die Abfrage, der Bereich wird geleert.
 *
 * Kein Inline-JavaScript (#172): alles über die data-Attribute. Formulare mit `data-nach-senden-leeren` leeren nach
 * einer erfolgreichen Anfrage ihr Textfeld (Rückfrage), aber nur, wenn darin noch die gesendete Frage steht: Was die
 * Person währenddessen schon weitergeschrieben hat, bleibt. Wird das Formular während der Anfrage entfernt (eine neue
 * Recherche ersetzt den Bereich der Rückfrage), endet die Abfrage der Schritte mit ihm.
 */

const ABSTAND_MS = 1200
const TITEL = 'Die KI recherchiert in den Ratsdaten …'

interface Lauf {
  zeitgeber: number
  gezeigt: number
  bereich: HTMLElement
}

type Parameter = FormData | Record<string, unknown>

const laeufe = new WeakMap<HTMLElement, Lauf>()
const kennungen = new WeakMap<HTMLElement, string>()
/** Gesendeter Text je Formular: Nach der Antwort wird das Feld nur geleert, wenn es noch diesen Text enthält */
const gesendet = new WeakMap<HTMLElement, string>()

function textfeld(form: HTMLElement): HTMLInputElement | HTMLTextAreaElement | null {
  return form.querySelector<HTMLInputElement | HTMLTextAreaElement>(
    'input[type="text"], input[type="search"], textarea',
  )
}

/** Neue Laufkennung; ohne `crypto.randomUUID` (alte Browser, unsichere Herkunft) aus Zeit und Zufall. */
export function laufkennung(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
}

/** Bereich für die Schritte vorbereiten: Kasten mit Titel und leerer Liste. */
export function bereitstellen(bereich: HTMLElement): HTMLOListElement {
  bereich.replaceChildren()
  const kasten = document.createElement('div')
  kasten.className = 'wf-ki-laeuft'
  const titel = document.createElement('p')
  titel.className = 'wf-ki-laeuft-titel'
  titel.textContent = TITEL
  const liste = document.createElement('ol')
  liste.className = 'wf-ki-laeuft-schritte'
  kasten.append(titel, liste)
  bereich.append(kasten)
  return liste
}

/** Nur die neuen Schritte anhängen (als Text); gibt die Zahl der gezeigten Schritte zurück. */
export function anhaengen(liste: HTMLOListElement, schritte: unknown, gezeigt: number): number {
  if (!Array.isArray(schritte)) return gezeigt
  for (const schritt of schritte.slice(gezeigt)) {
    const zeile = document.createElement('li')
    zeile.textContent = String(schritt)
    liste.append(zeile)
  }
  return Math.max(gezeigt, schritte.length)
}

function quelleMitFortschritt(event: Event): HTMLElement | null {
  const elt = (event as CustomEvent<{ elt?: Element }>).detail?.elt ?? event.target
  return elt instanceof HTMLElement && elt.dataset.fortschritt ? elt : null
}

/** Laufkennung in die Werte der Anfrage schreiben (HTMX reicht FormData oder ein Objekt dafür weiter). */
export function kennungSetzen(parameter: Parameter | undefined, kennung: string): void {
  if (!parameter) return
  if (parameter instanceof FormData) parameter.set('lauf', kennung)
  else parameter.lauf = kennung
}

function abfragen(form: HTMLElement, lauf: Lauf, kennung: string): void {
  const adresse = `${form.dataset.fortschritt}?lauf=${encodeURIComponent(kennung)}`
  fetch(adresse, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then((antwort) => (antwort.ok ? antwort.json() : null))
    .then((daten: { schritte?: unknown } | null) => {
      if (!daten || laeufe.get(form) !== lauf) return
      const liste = lauf.bereich.querySelector<HTMLOListElement>('ol')
      if (liste) lauf.gezeigt = anhaengen(liste, daten.schritte, lauf.gezeigt)
    })
    .catch(() => {
      // Ohne Schritte bleibt der Hinweis „recherchiert“ stehen; die Antwort kommt trotzdem
    })
}

function beenden(form: HTMLElement): void {
  const lauf = laeufe.get(form)
  if (!lauf) return
  window.clearInterval(lauf.zeitgeber)
  lauf.bereich.replaceChildren()
  laeufe.delete(form)
}

export function installKiFortschritt(): void {
  // Nach dem Sammeln der Werte, vor dem Senden: jede Anfrage bekommt ihre eigene Laufkennung
  document.body.addEventListener('htmx:configRequest', (event) => {
    const quelle = quelleMitFortschritt(event)
    if (!quelle) return
    const kennung = laufkennung()
    kennungen.set(quelle, kennung)
    kennungSetzen((event as CustomEvent<{ parameters?: Parameter }>).detail?.parameters, kennung)
    const feld = textfeld(quelle)
    if (feld) gesendet.set(quelle, feld.value)
  })

  document.body.addEventListener('htmx:beforeRequest', (event) => {
    const form = quelleMitFortschritt(event)
    if (!form) return
    const selektor = form.dataset.fortschrittZiel
    const bereich = selektor ? document.querySelector<HTMLElement>(selektor) : null
    const kennung = kennungen.get(form) ?? ''
    if (!bereich) return
    beenden(form)
    bereitstellen(bereich)
    const lauf: Lauf = { zeitgeber: 0, gezeigt: 0, bereich }
    if (kennung) lauf.zeitgeber = window.setInterval(() => abfragen(form, lauf, kennung), ABSTAND_MS)
    laeufe.set(form, lauf)
  })

  document.body.addEventListener('htmx:afterRequest', (event) => {
    const form = quelleMitFortschritt(event)
    if (!form) return
    beenden(form)
    const erfolgreich = (event as CustomEvent<{ successful?: boolean }>).detail?.successful === true
    if (erfolgreich && form.hasAttribute('data-nach-senden-leeren')) {
      const feld = textfeld(form)
      if (feld && feld.value === gesendet.get(form)) feld.value = ''
    }
    gesendet.delete(form)
  })

  // Entfernt eine neue Recherche das Formular, während seine Anfrage läuft, erreicht dessen afterRequest den Listener
  // nicht mehr mit dem Formular als Quelle: die Abfrage der Schritte hier beenden
  document.body.addEventListener('htmx:beforeCleanupElement', (event) => {
    const elt = (event as CustomEvent<{ elt?: Element }>).detail?.elt ?? event.target
    if (elt instanceof HTMLElement && laeufe.has(elt)) beenden(elt)
  })
}
