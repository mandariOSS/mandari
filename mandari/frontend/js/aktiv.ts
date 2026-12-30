/**
 * Leerlauf-Grenze für Verwaltungsrollen auf der offenen Seite (Issue #1885, Server: `apps/accounts/leerlauf.py`).
 *
 * Der Server meldet Konten mit Verwaltungsrechten nach einiger Zeit ohne Eingabe ab. Er sieht Seitenaufrufe, aber nicht,
 * dass jemand auf einer Seite tippt oder liest. Das meldet dieses Modul: Klicken, Tippen und Blättern höchstens alle
 * fünf Minuten. Abfragen anderer Skripte im Hintergrund zählen beim Server nicht.
 *
 * Zwei Minuten vor dem Ende fragt es nach („Noch da?“). Vorher holt es den Stand vom Server, denn vielleicht arbeitet
 * die Person in einem anderen Tab. Ist die Anmeldung beendet, verdeckt der Dialog die Seite. Nach einer neuen Anmeldung
 * in einem anderen Tab geht es hier ohne Neuladen weiter, damit keine Eingabe verloren geht.
 */

import { csrfTokenAktuell } from './csrf'

/** Höchstens so oft melden, dass jemand arbeitet */
export const MELDEN_MS = 5 * 60 * 1000
/** So lange vor dem Ende nachfragen */
export const WARNUNG_S = 120
/** Ohne Verbindung in diesem Abstand erneut nachsehen */
const ERNEUT_MS = 30 * 1000
/** Längste Wartezeit, die `setTimeout` kann (32 Bit) */
const TIMER_HOECHSTENS_MS = 2 ** 31 - 1
const BEDIENUNG = ['pointerdown', 'keydown', 'wheel', 'touchmove'] as const

type Stand = { konto: string; rest: number | null }

export function installAktiv(): void {
  const dialog = document.querySelector<HTMLDialogElement>('dialog[data-leerlauf]')
  if (dialog) ueberwachen(dialog)
}

function ueberwachen(dialog: HTMLDialogElement): void {
  const url = dialog.dataset.url || ''
  const konto = dialog.dataset.konto || ''
  let zuletztGemeldet = Date.now()
  let nachmelden: number | null = null
  let termin: number | null = null
  let abgemeldet = false

  function zeigen(teil: 'warnung' | 'ende'): void {
    for (const element of dialog.querySelectorAll<HTMLElement>('[data-leerlauf-teil]')) {
      element.hidden = element.dataset.leerlaufTeil !== teil
    }
    dialog.toggleAttribute('data-abgemeldet', teil === 'ende')
    if (!dialog.open) dialog.showModal()
  }

  function planen(ms: number): void {
    if (termin !== null) window.clearTimeout(termin)
    termin = window.setTimeout(() => void nachsehen(), Math.min(Math.max(ms, 0), TIMER_HOECHSTENS_MS))
  }

  /** `null`: abgemeldet; `undefined`: keine Antwort */
  async function anfragen(method: 'GET' | 'POST'): Promise<Stand | null | undefined> {
    try {
      const antwort = await fetch(url, {
        method,
        headers: method === 'POST' ? { 'X-CSRFToken': csrfTokenAktuell() } : {},
      })
      if (antwort.status === 401) return null
      return antwort.ok ? ((await antwort.json()) as Stand) : undefined
    } catch {
      return undefined
    }
  }

  function auswerten(stand: Stand | null | undefined): void {
    if (stand === undefined) {
      planen(ERNEUT_MS)
      return
    }
    if (stand === null) {
      abgemeldet = true
      zeigen('ende')
      return
    }
    // Inzwischen ein anderes Konto: Diese Seite gehört ihm nicht
    if (stand.konto !== konto) {
      window.location.reload()
      return
    }
    // Immer: Die Person kann sich in einem anderen Tab ab- und wieder angemeldet haben, ohne dass diese Seite es sah
    tokenErneuern()
    abgemeldet = false
    // Die Grenze gilt für das Konto nicht mehr
    if (stand.rest === null) {
      dialog.close()
      return
    }
    if (stand.rest > WARNUNG_S) {
      if (dialog.open) dialog.close()
      planen((stand.rest - WARNUNG_S) * 1000)
      return
    }
    zeigen('warnung')
    planen(stand.rest * 1000 + 500)
  }

  /** Stand holen, ohne die Zeit zu verlängern */
  async function nachsehen(): Promise<void> {
    auswerten(await anfragen('GET'))
  }

  async function melden(): Promise<void> {
    if (nachmelden !== null) window.clearTimeout(nachmelden)
    nachmelden = null
    zuletztGemeldet = Date.now()
    auswerten(await anfragen('POST'))
  }

  function bedient(): void {
    if (abgemeldet || nachmelden !== null) return
    const wartezeit = dialog.open ? 0 : zuletztGemeldet + MELDEN_MS - Date.now()
    if (wartezeit <= 0) void melden()
    else nachmelden = window.setTimeout(() => void melden(), wartezeit)
  }

  for (const ereignis of BEDIENUNG) document.addEventListener(ereignis, bedient, { capture: true, passive: true })
  dialog.querySelector('[data-leerlauf-bleiben]')?.addEventListener('click', () => void melden())
  // Escape in der Nachfrage zählt als Eingabe, nach dem Abmelden bleibt der Dialog stehen
  dialog.addEventListener('cancel', (event) => event.preventDefault())
  // Zurück aus dem Tab mit der Anmeldung
  window.addEventListener('focus', () => {
    if (abgemeldet) void nachsehen()
  })
  planen((Number(dialog.dataset.rest) * 60 - WARNUNG_S) * 1000)
}

/** Eine neue Anmeldung wechselt das CSRF-Token: Formulare der offenen Seite bekommen das neue */
function tokenErneuern(): void {
  const token = csrfTokenAktuell()
  for (const feld of document.querySelectorAll<HTMLInputElement>('input[name="csrfmiddlewaretoken"]'))
    feld.value = token
  const meta = document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]')
  if (meta) meta.content = token
}
