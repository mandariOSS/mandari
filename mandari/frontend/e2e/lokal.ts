/**
 * Was die Ende-zu-Ende-Verschlüsselung auf diesem Gerät festhält (Issue #1697), ohne die Bibliothek zu laden:
 * Gerätekennung, Zufallswert für den Speicher der Bibliothek (IndexedDB), Stand der Abfragen, „gemeinsam genutztes
 * Gerät“ und die zuletzt gesehene Gruppe. Je Identität (Mitgliedschaft) ein Eintrag in `localStorage`.
 *
 * Ein Gerät, das gerade eingerichtet wird, hat einen eigenen Platz („im Aufbau“, Issue #1943): Der Eintrag des
 * eingerichteten Geräts gehört ihm erst, wenn Einrichtung oder Wiederherstellung durch sind. Bricht der Versuch ab
 * (falsches Passwort, Tab geschlossen), bleibt das bisherige Gerät, wie es war.
 *
 * Beim Abmelden auf einem gemeinsam genutzten Gerät entfernt `abmeldenVorbereiten` das Gerät auf dem Server und löscht
 * seine Schlüssel (ADR, Bedrohung A6).
 */

import { befehl } from './schnittstelle'

const PRAEFIX = 'mandari-e2e:v1:'
/** Gerät im Aufbau. Beginnt bewusst anders als `PRAEFIX`: Wer die eingerichteten Geräte aufzählt, sieht es nicht. */
const PRAEFIX_AUFBAU = 'mandari-e2e-aufbau:v1:'

export interface LokaleDaten {
  geraet: string
  /** Zufallswert, mit dem die Bibliothek ihren Speicher verschlüsselt (verschleiert nur, schützt nicht vor A6) */
  speicher: string
  /** Stand der Schlüsseländerungen (``device_lists``) */
  stand: number
  gemeinsam: boolean
  /** Kurzname der Organisation (für das Entfernen beim Abmelden) */
  org: string
  /** Wer beim letzten Senden mitlesen konnte */
  mitglieder: string[]
  /**
   * Schlüssel der zusätzlichen Hülle um die Schlüsselsicherung (`huelle.ts`, Base64). Fehlt auf Geräten, die vor der
   * Hülle eingerichtet wurden, bis die Person einmal die Passphrase eingibt.
   */
  huelle?: string
}

export function speicherName(kennung: string, geraet: string): string {
  return `mandari-e2e-${kennung}-${geraet}`
}

function lesen(schluessel: string): LokaleDaten | null {
  try {
    const roh = window.localStorage.getItem(schluessel)
    return roh ? (JSON.parse(roh) as LokaleDaten) : null
  } catch {
    return null
  }
}

/** Nur löschen, wenn der Eintrag noch dieses Gerät nennt: Ein anderer Tab kann es inzwischen ersetzt haben. */
function loeschen(schluessel: string, geraet?: string): void {
  try {
    if (geraet && lesen(schluessel)?.geraet !== geraet) return
    window.localStorage.removeItem(schluessel)
  } catch {
    // nichts zu tun
  }
}

export function lokalLesen(kennung: string): LokaleDaten | null {
  return lesen(PRAEFIX + kennung)
}

/**
 * Schreibt den ganzen Eintrag. Jeder Tab hält seinen Stand vom Laden der Seite: Den Schlüssel der Hülle, den ein
 * anderer Tab desselben Geräts inzwischen abgelegt hat („Absichern“), überschreibt ein älterer Stand deshalb nie.
 */
export function lokalSchreiben(kennung: string, daten: LokaleDaten): void {
  try {
    if (!daten.huelle) {
      const vorhanden = lokalLesen(kennung)
      if (vorhanden?.huelle && vorhanden.geraet === daten.geraet) daten.huelle = vorhanden.huelle
    }
    window.localStorage.setItem(PRAEFIX + kennung, JSON.stringify(daten))
  } catch {
    // Ohne Speicher (privates Fenster): das Gerät gilt beim nächsten Laden als nicht eingerichtet
  }
}

/** Eintrag des eingerichteten Geräts löschen; mit `geraet` nur, wenn er noch dieses Gerät nennt. */
export function lokalLoeschen(kennung: string, geraet?: string): void {
  loeschen(PRAEFIX + kennung, geraet)
}

/** Gerät im Aufbau: läuft gerade durch Einrichtung oder Wiederherstellung, oder ein Versuch brach ab. */
export function aufbauLesen(kennung: string): LokaleDaten | null {
  return lesen(PRAEFIX_AUFBAU + kennung)
}

export function aufbauSchreiben(kennung: string, daten: LokaleDaten): void {
  try {
    window.localStorage.setItem(PRAEFIX_AUFBAU + kennung, JSON.stringify(daten))
  } catch {
    // Ohne Speicher (privates Fenster): das Gerät besteht nur, solange die Seite offen ist
  }
}

export function aufbauLoeschen(kennung: string, geraet: string): void {
  loeschen(PRAEFIX_AUFBAU + kennung, geraet)
}

/** Alle Datenbanken der Bibliothek zu diesem Speicher löschen. */
export async function speicherLoeschen(name: string): Promise<void> {
  const namen = new Set([`${name}::matrix-sdk-crypto`, `${name}::matrix-sdk-crypto-meta`, name])
  try {
    for (const db of (await indexedDB.databases?.()) || []) {
      if (db.name?.startsWith(name)) namen.add(db.name)
    }
  } catch {
    // databases() fehlt in älteren Browsern: die bekannten Namen genügen
  }
  await Promise.all(
    [...namen].map(
      (n) =>
        new Promise<void>((fertig) => {
          const anfrage = indexedDB.deleteDatabase(n)
          anfrage.onsuccess = () => fertig()
          anfrage.onerror = () => fertig()
          anfrage.onblocked = () => fertig()
        }),
    ),
  )
}

/** Gemeinsam genutzte Geräte dieses Browsers: Kennung, Eintrag und ob das Gerät noch im Aufbau ist. */
function gemeinsameGeraete(): [string, LokaleDaten, boolean][] {
  const treffer: [string, LokaleDaten, boolean][] = []
  try {
    for (let i = 0; i < window.localStorage.length; i++) {
      const schluessel = window.localStorage.key(i)
      const praefix = [PRAEFIX, PRAEFIX_AUFBAU].find((p) => schluessel?.startsWith(p))
      if (!schluessel || !praefix) continue
      const daten = lesen(schluessel)
      if (daten?.gemeinsam) treffer.push([schluessel.slice(praefix.length), daten, praefix === PRAEFIX_AUFBAU])
    }
  } catch {
    // ohne Speicher keine Geräte
  }
  return treffer
}

/** Gemeinsam genutzte Geräte beim Abmelden entfernen und ihre Schlüssel löschen. */
export async function abmeldenVorbereiten(): Promise<void> {
  for (const [kennung, daten, aufbau] of gemeinsameGeraete()) {
    await befehl(daten.org, 'work.e2e_device.delete', { device_id: daten.geraet }).catch(() => undefined)
    await speicherLoeschen(speicherName(kennung, daten.geraet))
    if (aufbau) aufbauLoeschen(kennung, daten.geraet)
    else lokalLoeschen(kennung, daten.geraet)
  }
}

/** Klicks auf „Abmelden“ (Link oder Formular) abfangen, solange ein gemeinsam genutztes Gerät eingerichtet ist. */
export function abmeldenBeobachten(): void {
  const istAbmelden = (ziel: string | null) =>
    !!ziel && /\/accounts\/logout\/?$/.test(new URL(ziel, location.href).pathname)
  document.addEventListener(
    'click',
    (ereignis) => {
      const link = (ereignis.target as Element | null)?.closest?.('a[href]') as HTMLAnchorElement | null
      if (!link || !istAbmelden(link.getAttribute('href')) || gemeinsameGeraete().length === 0) return
      ereignis.preventDefault()
      void abmeldenVorbereiten().finally(() => {
        window.location.href = link.href
      })
    },
    true,
  )
  document.addEventListener(
    'submit',
    (ereignis) => {
      const formular = ereignis.target as HTMLFormElement | null
      if (!formular || !istAbmelden(formular.getAttribute('action')) || gemeinsameGeraete().length === 0) return
      if (formular.dataset.e2eAbgemeldet === '1') return
      ereignis.preventDefault()
      void abmeldenVorbereiten().finally(() => {
        formular.dataset.e2eAbgemeldet = '1'
        formular.requestSubmit()
      })
    },
    true,
  )
}
