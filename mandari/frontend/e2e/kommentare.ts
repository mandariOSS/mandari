/**
 * Ende-zu-Ende verschlüsselte Kommentare in Oberflächen, die ihre Kommentare selbst aus JSON zeichnen (Issue #1697):
 * Dokumenteditor (Randspalte, Inline-Marken, Antworten) und später der Thread der Sitzungsvorbereitung.
 *
 * - `kommentarVerschluesseln`: Text verschlüsseln, mit Rückfrage, wenn seit dem letzten Senden jemand neu mitliest.
 * - `kommentareEntschluesseln`: Einträge mit `e2e` (Ereignis, Stelle, Autor) im Browser entschlüsseln und `content`
 *   füllen; was sich nicht lesen lässt, bekommt einen Hinweis statt des Texts.
 *
 * Die Bibliothek lädt erst beim ersten Aufruf (`import()`).
 */

import { confirmAction } from '../js/alpine/confirm-dialog'
import type { Ort } from './maschine'

export interface E2EAngaben {
  ereignis: Record<string, unknown>
  art: Ort['art']
  ort: string
  kommentar: string
  autor: string
}

export interface E2EEintrag {
  content: string
  e2e?: E2EAngaben | null
  e2e_hinweis?: string
  replies?: E2EEintrag[]
}

/** Codes des Schutzstatus der Bibliothek (`ShieldStateCode`) */
const NICHT_GESICHERT = 0
const FALSCHER_ABSENDER = 5

/** Text verschlüsseln; liefert Kennung des Kommentars und Chiffrat. ``null``: abgebrochen (neue Mitleser). */
export async function kommentarVerschluesseln(
  org: string,
  ort: Ort,
  text: string,
): Promise<{ kommentar: string; chiffrat: string } | null> {
  const { E2EMaschine } = await import('./maschine')
  const maschine = await E2EMaschine.fuer(org)
  if (!maschine) {
    throw new Error(
      'Auf diesem Gerät ist die Ende-zu-Ende-Verschlüsselung noch nicht eingerichtet (Seite „Ende-zu-Ende-Verschlüsselung“).',
    )
  }
  const kommentar = crypto.randomUUID()
  const bestaetigt: string[] = []
  for (let versuch = 0; versuch < 3; versuch++) {
    try {
      return { kommentar, chiffrat: await maschine.verschluesseln(text, ort, kommentar, bestaetigt) }
    } catch (fehler) {
      const hinweis = fehler as { art?: string; message?: string; mitglieder?: { kennung: string }[] }
      if (hinweis.art !== 'neue-mitleser') throw fehler
      const weiter = await confirmAction({
        title: 'Neu in der Gruppe',
        message: `${hinweis.message} Sie lesen künftige verschlüsselte Kommentare mit.`,
        confirmText: 'Trotzdem senden',
      })
      if (!weiter) return null
      bestaetigt.push(...(hinweis.mitglieder || []).map((m) => m.kennung))
    }
  }
  return null
}

/**
 * Einträge (und ihre Antworten) mit `e2e` entschlüsseln; der Text landet in `content`, nur als Text anzuzeigen.
 *
 * `erwartet` nennt die Stelle, an der die Oberfläche den Eintrag gerade zeigt (das geöffnete Dokument, der gewählte
 * TOP), nicht die Angabe des Servers zum Eintrag: Nur so fällt auf, wenn der Server ein Chiffrat an eine andere
 * Stelle setzt.
 */
export async function kommentareEntschluesseln(
  org: string,
  eintraege: E2EEintrag[],
  erwartet: (eintrag: E2EEintrag) => Ort,
): Promise<void> {
  const alle: E2EEintrag[] = []
  for (const eintrag of eintraege) {
    if (eintrag.e2e) alle.push(eintrag)
    for (const antwort of eintrag.replies || []) if (antwort.e2e) alle.push(antwort)
  }
  if (alle.length === 0) return
  const { E2EMaschine } = await import('./maschine')
  let maschine: Awaited<ReturnType<typeof E2EMaschine.fuer>> = null
  try {
    maschine = await E2EMaschine.fuer(org)
  } catch {
    maschine = null
  }
  for (const eintrag of alle) {
    const angaben = eintrag.e2e as E2EAngaben
    if (!maschine) {
      eintrag.e2e_hinweis = 'Verschlüsselt. Richten Sie dieses Gerät ein, um den Kommentar zu lesen.'
      eintrag.content = eintrag.e2e_hinweis
      continue
    }
    try {
      const ergebnis = await maschine.entschluesseln(angaben.ereignis, erwartet(eintrag), angaben.kommentar)
      if (ergebnis.code === FALSCHER_ABSENDER || (angaben.autor && ergebnis.absender !== angaben.autor)) {
        eintrag.e2e_hinweis = 'Der Absender lässt sich nicht bestätigen. Der Kommentar wird nicht angezeigt.'
        eintrag.content = eintrag.e2e_hinweis
        continue
      }
      eintrag.content = ergebnis.text
      if (ergebnis.code === NICHT_GESICHERT)
        eintrag.e2e_hinweis = 'Aus der Schlüsselsicherung, Echtheit nicht gesichert'
    } catch (fehler) {
      eintrag.e2e_hinweis = fehler instanceof Error ? fehler.message : 'Nicht lesbar.'
      eintrag.content = eintrag.e2e_hinweis
    }
  }
}
