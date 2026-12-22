/**
 * Ende-zu-Ende verschlüsselte Kommentare in Oberflächen, die ihre Kommentare selbst aus JSON zeichnen (Issue #1697):
 * Dokumenteditor (Randspalte, Inline-Marken, Antworten) und später der Thread der Sitzungsvorbereitung.
 *
 * - `kommentarVerschluesseln`: Text verschlüsseln, mit Rückfrage, wenn seit dem letzten Senden jemand neu mitliest.
 * - `kommentareEntschluesseln`: Einträge mit `e2e` (Ereignis, Stelle, Autor) im Browser entschlüsseln und `content`
 *   füllen; was sich nicht lesen lässt, bekommt einen Hinweis statt des Texts.
 * - `bezugFuer`: genaue Stelle innerhalb des Dokuments bzw. TOPs (Antwort auf, Marke, markierter Text, Vorschlag,
 *   Position der Fraktion). Sie wird mitverschlüsselt; beim Lesen vergleicht der Browser sie mit dem, was die
 *   Oberfläche zeigt. So fällt auf, wenn der Server eine Antwort umhängt oder eine Notiz einem anderen Vorschlag gibt.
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
  /** Nach einer Neuveröffentlichung im RIS umgehängt: Stelle beim Verschlüsseln laut Server (Diskussion am TOP) */
  umgehaengt?: { von: string } | null
}

export interface E2EEintrag {
  id?: string
  content: string
  e2e?: E2EAngaben | null
  e2e_hinweis?: string
  /** Umgehängter Beitrag: woher er stammt, aus dem Klartext (leer an der ursprünglichen Stelle) */
  e2e_herkunft?: string
  replies?: E2EEintrag[]
  mark_id?: string | null
  selected_text?: string
  /** Änderungsvorschlag: Ersatztext (leer = streichen), null = gewöhnlicher Kommentar */
  vorschlag?: string | null
  /** Notiz zum Vorschlag: bei verschlüsselten Einträgen der entschlüsselte Text */
  notiz?: string
}

export interface Bezugsangaben {
  antwortAuf?: string | null
  stelle?: string | null
  markiert?: string | null
  vorschlag?: string | null
  entscheidung?: boolean
}

/** Leerraum zusammenfassen: Server und Browser speichern markierten Text und Vorschläge leicht verschieden. */
function normal(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

async function pruefsumme(text: string): Promise<string> {
  const wert = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(normal(text)))
  return Array.from(new Uint8Array(wert), (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Genaue Stelle für den Klartext; nur gesetzte Angaben, lange Texte als SHA-256. */
export async function bezugFuer(angaben: Bezugsangaben): Promise<Record<string, string>> {
  const bezug: Record<string, string> = {}
  if (angaben.antwortAuf) bezug.antwort_auf = angaben.antwortAuf
  if (angaben.stelle) bezug.stelle = angaben.stelle
  if (angaben.markiert && normal(angaben.markiert)) bezug.markiert = await pruefsumme(angaben.markiert)
  if (angaben.vorschlag !== null && angaben.vorschlag !== undefined)
    bezug.vorschlag = await pruefsumme(angaben.vorschlag)
  if (angaben.entscheidung) bezug.entscheidung = '1'
  return bezug
}

/**
 * Satz zur Herkunft eines umgehängten Beitrags. Die Bezeichnung stammt aus dem Klartext, also vom Gerät der Person, die
 * ihn geschrieben hat; so sieht jede Leserin, wozu der Beitrag ursprünglich geschrieben wurde. Den Grund des Umhängens
 * nennt nur der Server, deshalb „laut mandari“.
 */
export function herkunftText(herkunft: { titel: string }): string {
  return `Geschrieben zu „${herkunft.titel}“. Laut mandari nach einer Neuveröffentlichung im RIS hierher umgehängt.`
}

/** Codes des Schutzstatus der Bibliothek (`ShieldStateCode`) */
const NICHT_GESICHERT = 0
const FALSCHER_ABSENDER = 5

/** Je Tab und Identität gemerkt (`sessionStorage`): Der Hinweis auf die Schlüsselsicherung stand schon da */
const HINWEIS_SICHERUNG = 'mandari-e2e:hinweis-sicherung:'
const hingewiesen = new Set<string>()

/**
 * Nach dem Verschlüsseln eines Kommentars: Sichert dieses Gerät neue Schlüssel gerade nicht (`sichertNicht`), sagt das
 * eine Meldung mit der Seite „Ende-zu-Ende-Verschlüsselung“ als Ziel, einmal je Tab (Issue #1943). Bis dahin stand
 * es nur auf jener Seite, nicht dort, wo die Person schreibt.
 */
export function sicherungHinweisen(
  org: string,
  maschine: { sichertNicht: boolean; status: { kennung: string } },
): void {
  if (!maschine.sichertNicht) return
  const marke = HINWEIS_SICHERUNG + maschine.status.kennung
  if (hingewiesen.has(marke)) return
  hingewiesen.add(marke)
  try {
    if (window.sessionStorage.getItem(marke)) return
    window.sessionStorage.setItem(marke, '1')
  } catch {
    // Ohne Speicher gilt die Merkliste dieser Seite
  }
  window.dispatchEvent(
    new CustomEvent('show-toast', {
      detail: {
        type: 'warning',
        titel: 'Schlüsselsicherung',
        message:
          'Dieses Gerät sichert neue Schlüssel zurzeit nicht. Geben Sie auf der Seite „Ende-zu-Ende-Verschlüsselung“ einmal Ihre Wiederherstellungs-Passphrase ein.',
        link: `/work/${encodeURIComponent(org)}/e2e/`,
        dauer: 20000,
      },
    }),
  )
}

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
      const chiffrat = await maschine.verschluesseln(text, ort, kommentar, bestaetigt)
      sicherungHinweisen(org, maschine)
      return { kommentar, chiffrat }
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
 * TOP, bei Antworten der Kommentar darüber), nicht die Angabe des Servers zum Eintrag: Nur so fällt auf, wenn der
 * Server ein Chiffrat an eine andere Stelle setzt. Bei Vorschlägen landet der Text auch in `notiz`. Nennt `erwartet`
 * eine frühere Stelle (`frueher`, nach dem Umhängen), steht die Herkunft in `e2e_herkunft`.
 */
export async function kommentareEntschluesseln(
  org: string,
  eintraege: E2EEintrag[],
  erwartet: (eintrag: E2EEintrag, eltern: E2EEintrag | null) => Ort | Promise<Ort>,
): Promise<void> {
  const alle: [E2EEintrag, E2EEintrag | null][] = []
  for (const eintrag of eintraege) {
    if (eintrag.e2e) alle.push([eintrag, null])
    for (const antwort of eintrag.replies || []) if (antwort.e2e) alle.push([antwort, eintrag])
  }
  if (alle.length === 0) return
  const { E2EMaschine } = await import('./maschine')
  let maschine: Awaited<ReturnType<typeof E2EMaschine.fuer>> = null
  try {
    maschine = await E2EMaschine.fuer(org)
  } catch {
    maschine = null
  }
  const zeigen = (eintrag: E2EEintrag, text: string, hinweis = '', herkunft = ''): void => {
    eintrag.content = text
    eintrag.e2e_hinweis = hinweis
    eintrag.e2e_herkunft = herkunft
    if (eintrag.vorschlag !== null && eintrag.vorschlag !== undefined) eintrag.notiz = text
  }
  for (const [eintrag, eltern] of alle) {
    const angaben = eintrag.e2e as E2EAngaben
    if (!maschine) {
      const hinweis = 'Verschlüsselt. Richten Sie dieses Gerät ein, um den Kommentar zu lesen.'
      zeigen(eintrag, hinweis, hinweis)
      continue
    }
    try {
      const ergebnis = await maschine.entschluesseln(
        angaben.ereignis,
        await erwartet(eintrag, eltern),
        angaben.kommentar,
      )
      if (ergebnis.code === FALSCHER_ABSENDER || (angaben.autor && ergebnis.absender !== angaben.autor)) {
        const hinweis = 'Der Absender lässt sich nicht bestätigen. Der Kommentar wird nicht angezeigt.'
        zeigen(eintrag, hinweis, hinweis)
        continue
      }
      // Ohne angezeigtes Mitglied (ehemaliges Mitglied) gibt es nichts zu vergleichen: kennzeichnen
      let vermerk = angaben.autor ? '' : 'Von einem ehemaligen Mitglied, Absender nicht geprüft'
      if (ergebnis.code === NICHT_GESICHERT) vermerk = 'Aus der Schlüsselsicherung, Echtheit nicht gesichert'
      zeigen(eintrag, ergebnis.text, vermerk, ergebnis.herkunft ? herkunftText(ergebnis.herkunft) : '')
    } catch (fehler) {
      const hinweis = fehler instanceof Error ? fehler.message : 'Nicht lesbar.'
      zeigen(eintrag, hinweis, hinweis)
    }
  }
}
