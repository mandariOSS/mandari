/**
 * Oberfläche der Ende-zu-Ende-Verschlüsselung (Issue #1697):
 *
 * - `e2eKommentar`: ein verschlüsselter Kommentar im Verlauf einer Aufgabe. Entschlüsselt im Browser und zeigt den
 *   Text nur als Text (`x-text`, nie als HTML). Prüft, dass er an diese Stelle gehört und vom genannten Mitglied stammt.
 * - `e2eKommentarFormular`: das Eingabefeld im Panel, wenn die Organisation verschlüsselt. Verschlüsselt vor dem
 *   Senden; der Server erhält nur Chiffrat (Panel-Aktion `add_encrypted_comment`).
 * - `e2eEinrichtung`: die Seite „Ende-zu-Ende-Verschlüsselung“ (einrichten, wiederherstellen, Geräte, Bestätigung
 *   per Sicherheitsnummer oder Emoji-Vergleich). Solange sie offen und sichtbar ist, fragt sie in kurzem Takt nach
 *   Anfragen zum Emoji-Vergleich und führt einen laufenden Vergleich weiter (`../e2e/vergleich`).
 *
 * Die Bibliothek (WebAssembly) lädt erst, wenn eine dieser Komponenten sie braucht (`import()` von `../e2e/maschine`).
 */

import { defineComponent } from '../js/alpine/component'
import { geerbteKoepfe } from '../js/hx-koepfe'

type Maschinenmodul = typeof import('../e2e/maschine')
type Ort = import('../e2e/maschine').Ort
type Vergleich = import('../e2e/vergleich').Vergleich
type Zeichen = import('../e2e/vergleich').Zeichen

/** Takt der Seite in Millisekunden; ohne laufenden Vergleich fragt sie nur jeden vierten Takt nach Anfragen */
const TAKT = 1500
const RUHETAKTE = 4

/**
 * Der laufende Emoji-Vergleich der Seite. Außerhalb von Alpine: Die Objekte der Bibliothek (WebAssembly) dürfen nicht
 * in einen reaktiven Proxy. Schritte laufen nacheinander (Takt und Knöpfe greifen auf denselben Vergleich zu).
 */
let laufend: Vergleich | null = null
let vergleichKette: Promise<unknown> = Promise.resolve()
function nacheinander<T>(ablauf: () => Promise<T>): Promise<T> {
  const ergebnis = vergleichKette.then(ablauf, ablauf)
  vergleichKette = ergebnis.catch(() => undefined)
  return ergebnis
}

let modul: Promise<Maschinenmodul> | null = null
function maschinenmodul(): Promise<Maschinenmodul> {
  if (!modul) modul = import('../e2e/maschine')
  return modul
}

function meldungAus(fehler: unknown): string {
  if (fehler instanceof Error && fehler.message) return fehler.message
  return 'Das hat nicht geklappt. Bitte später erneut versuchen.'
}

/** Codes des Schutzstatus der Bibliothek (`ShieldStateCode`) */
const NICHT_GESICHERT = 0
const GERAET_UNBEKANNT = 1
const GERAET_UNSIGNIERT = 2
const BESTAETIGUNG_VERLETZT = 4
const FALSCHER_ABSENDER = 5

export const e2eKommentar = defineComponent(() => ({
  zustand: 'laden' as 'laden' | 'ok' | 'fehler',
  text: '',
  hinweis: '',
  vermerk: '',

  async init(): Promise<void> {
    const daten = this.$el.dataset
    try {
      const ereignis = JSON.parse(daten.ereignis || '{}') as Record<string, unknown>
      const { E2EMaschine } = await maschinenmodul()
      const maschine = await E2EMaschine.fuer(daten.org || '')
      if (!maschine) {
        this.zustand = 'fehler'
        this.hinweis = 'Verschlüsselt. Richten Sie dieses Gerät ein, um den Kommentar zu lesen.'
        return
      }
      const { bezugFuer } = await import('../e2e/kommentare')
      const ort = {
        art: (daten.art || 'aufgabe') as Ort['art'],
        ort: daten.ort || '',
        // Genaue Stelle, wie die Liste den Kommentar zeigt (unter welchem Kommentar, welche Marke, welcher Text)
        bezug: await bezugFuer({
          antwortAuf: daten.antwortAuf,
          stelle: daten.stelle,
          markiert: daten.markiert,
          vorschlag: daten.vorschlag,
        }),
      }
      const ergebnis = await maschine.entschluesseln(ereignis, ort, daten.kommentar || '')
      // Absender, den die Bibliothek bestätigt, gegen das angezeigte Mitglied (aus der Aufgabe, nicht aus dem Chiffrat)
      if (ergebnis.code === FALSCHER_ABSENDER || (daten.autor && ergebnis.absender !== daten.autor)) {
        this.zustand = 'fehler'
        this.hinweis = 'Der Absender lässt sich nicht bestätigen. Der Kommentar wird nicht angezeigt.'
        return
      }
      this.text = ergebnis.text
      if (!daten.autor) this.vermerk = 'Von einem ehemaligen Mitglied, Absender nicht geprüft'
      if (ergebnis.code === NICHT_GESICHERT) this.vermerk = 'Aus der Schlüsselsicherung, Echtheit nicht gesichert'
      else if (ergebnis.code === BESTAETIGUNG_VERLETZT) this.vermerk = 'Bestätigte Identität des Absenders geändert'
      else if (ergebnis.code === GERAET_UNBEKANNT || ergebnis.code === GERAET_UNSIGNIERT)
        this.vermerk = 'Gerät des Absenders unbekannt oder entfernt'
      this.zustand = 'ok'
    } catch (fehler) {
      this.zustand = 'fehler'
      this.hinweis = meldungAus(fehler)
    }
  },
}))

export const e2eKommentarFormular = defineComponent(() => ({
  text: '',
  sendet: false,
  fehler: '',
  einrichten: false,
  /** Neu in der Gruppe seit dem letzten Senden; erst nach Bestätigung bekommen sie Schlüssel */
  neue: [] as { kennung: string; name: string }[],
  bestaetigt: [] as string[],

  neueBestaetigen(): void {
    this.bestaetigt = [...this.bestaetigt, ...this.neue.map((m) => m.kennung)]
    this.neue = []
    void this.senden()
  },

  async senden(): Promise<void> {
    // Das Formular selbst, auch wenn der Aufruf von einem Knopf darin kommt („Trotzdem senden“)
    const daten = (this.$root as HTMLElement).dataset
    const text = this.text.trim()
    if (!text || this.sendet) return
    this.sendet = true
    this.fehler = ''
    try {
      const { E2EMaschine } = await maschinenmodul()
      const maschine = await E2EMaschine.fuer(daten.org || '')
      if (!maschine) {
        this.einrichten = true
        this.fehler = 'Auf diesem Gerät ist die Ende-zu-Ende-Verschlüsselung noch nicht eingerichtet.'
        return
      }
      const kommentar = crypto.randomUUID()
      const ort = { art: 'aufgabe' as const, ort: daten.aufgabe || '' }
      const chiffrat = await maschine.verschluesseln(text, ort, kommentar, this.bestaetigt)
      await window.htmx.ajax('post', daten.url || '', {
        target: '#panel-activity',
        swap: 'innerHTML',
        // Im neuen Aufgaben-Board kommt der Verlauf in der neuen Fassung (hx-headers des Boards, Issue #951)
        headers: geerbteKoepfe(this.$root as HTMLElement),
        values: { action: 'add_encrypted_comment', comment: kommentar, ciphertext: chiffrat },
      })
      // Gespeichert ist er erst, wenn er im Verlauf steht; sonst bleibt der Text im Feld
      if (!document.querySelector(`[data-kommentar="${kommentar}"]`)) {
        this.fehler = 'Der Kommentar wurde nicht gespeichert. Bitte erneut senden.'
        return
      }
      this.text = ''
      this.bestaetigt = []
      // Der Kommentar ist gespeichert: Scheitert der Hinweis, darf das nicht wie ein Fehler beim Senden aussehen
      void import('../e2e/kommentare')
        .then(({ sicherungHinweisen }) => sicherungHinweisen(daten.org || '', maschine))
        .catch(() => undefined)
    } catch (fehler) {
      const art = (fehler as { art?: string }).art
      if (art === 'neue-mitleser')
        this.neue = (fehler as { mitglieder: { kennung: string; name: string }[] }).mitglieder
      this.fehler = meldungAus(fehler)
    } finally {
      this.sendet = false
    }
  },
}))

interface MitgliedZeile {
  kennung: string
  name: string
  eingerichtet: boolean
  ich: boolean
  neu: boolean
  nummer: string
  bestaetigt: boolean
  geaendert: boolean
  verletzt: boolean
}

export const e2eEinrichtung = defineComponent(() => ({
  laden: true,
  arbeitet: false,
  aktiv: false,
  eingerichtet: false,
  tresor: false,
  /** Eine frühere Einrichtung brach vor dem Tresor ab (Identität oder Sicherung liegen schon vor, Issue #1943) */
  unvollstaendig: false,
  /** Der letzte Schritt der Einrichtung blieb ohne Antwort: „Erneut versuchen“ setzt genau dort fort */
  abschlussOffen: false,
  kennung: '',
  geraet: '',
  geraete: [] as { device_id: string; bezeichnung: string; angelegt_am: string }[],
  mitglieder: [] as MitgliedZeile[],
  nummer: '',
  passphrase: '',
  passphraseAnzeige: '',
  /** Passwort des Kontos, nur zum Ersetzen bestehender Schlüssel („Passphrase verloren“, abgebrochene Einrichtung) */
  passwort: '',
  /** Frühere Sicherung nach einem Neueinrichten: gilt bis (ISO-Zeit) oder leer */
  vorherige: '',
  /** Dasselbe als Datum für die Anzeige (der CSP-Build von Alpine wertet `new Date(…)` nicht aus) */
  vorherigeBis: '',
  vorherPassphrase: '',
  /** Dieses Gerät kennt den Schlüssel der zusätzlichen Hülle um die Schlüsselsicherung noch nicht (#1940) */
  absichern: false,
  /** Ein anderes Gerät hat die Sicherung schon umgestellt: Dieses sichert bis zur Eingabe nichts mehr */
  sicherungUmgestellt: false,
  absichernPassphrase: '',
  aufbewahrt: false,
  eingabe: '',
  gemeinsam: false,
  meldung: '',
  fehler: '',
  /** Emoji-Vergleich für die Anzeige: mit wem, welcher Schritt, welche Symbole */
  vergleich: null as { name: string; schritt: string; symbole: Zeichen[] } | null,
  takt: 0,
  takte: 0,
  imTakt: false,

  /** Datum der Einrichtung eines Geräts („03.12.2026“); im Template ohne `new Date` (CSP-Build von Alpine, #172) */
  datum(iso: string): string {
    return new Date(iso).toLocaleDateString('de-DE')
  },

  org: '',

  async init(): Promise<void> {
    this.org = this.$el.dataset.org || ''
    await this.neuLaden()
    this.takt = window.setInterval(() => void this.horchen(), TAKT)
  },

  destroy(): void {
    window.clearInterval(this.takt)
    laufend = null
  },

  /** Takt: laufenden Vergleich weiterführen, sonst gelegentlich nach eingegangenen Anfragen sehen. */
  async horchen(): Promise<void> {
    if (this.imTakt || this.laden || !this.eingerichtet || this.passphrase || document.hidden) return
    this.takte += 1
    if (!laufend && this.takte % RUHETAKTE !== 0) return
    this.imTakt = true
    try {
      await nacheinander(async () => {
        if (!laufend) {
          const { E2EMaschine } = await maschinenmodul()
          const maschine = await E2EMaschine.fuer(this.org)
          if (!maschine) return
          await maschine.synchronisieren()
          const { Vergleich } = await import('../e2e/vergleich')
          const andere = this.mitglieder.filter((m) => m.eingerichtet && !m.ich).map((m) => m.kennung)
          laufend = Vergleich.eingegangen(maschine, andere)[0] || null
        }
        await this.vergleichWeiter()
      })
    } catch (fehler) {
      // Ohne laufenden Vergleich fragt die Seite nur still nach (etwa während eine Aktion die Maschine neu lädt)
      if (laufend) this.fehler = meldungAus(fehler)
      else console.warn('Ende-zu-Ende-Verschlüsselung: Abfrage gescheitert', fehler)
    } finally {
      this.imTakt = false
    }
  },

  /** Den laufenden Vergleich einen Schritt weiterführen und die Anzeige nachziehen. */
  async vergleichWeiter(): Promise<void> {
    const vergleich = laufend
    if (!vergleich) return
    const schritt = await vergleich.weiter()
    const name = this.mitglieder.find((m) => m.kennung === vergleich.kennung)?.name || 'Das Mitglied'
    if (schritt === 'fertig' || schritt === 'abgebrochen') {
      laufend = null
      this.vergleich = null
      if (schritt === 'abgebrochen') {
        this.fehler = vergleich.grund
        return
      }
      await this.neuLaden()
      this.meldung = `Emojis stimmen überein: ${name} ist bestätigt.`
      return
    }
    this.vergleich = { name, schritt, symbole: vergleich.symbole.map((z) => ({ ...z })) }
  },

  async vergleichStarten(kennung: string): Promise<void> {
    await this.arbeiten(
      () =>
        nacheinander(async () => {
          const { E2EMaschine } = await maschinenmodul()
          const maschine = await E2EMaschine.fuer(this.org)
          if (!maschine) throw new Error('Auf diesem Gerät ist die Ende-zu-Ende-Verschlüsselung nicht eingerichtet.')
          const { Vergleich } = await import('../e2e/vergleich')
          if (laufend) await laufend.abbrechen()
          laufend = await Vergleich.anfragen(maschine, kennung)
          await this.vergleichWeiter()
        }),
      true,
    )
  },

  async vergleichAnnehmen(): Promise<void> {
    await this.arbeiten(
      () =>
        nacheinander(async () => {
          await laufend?.annehmen()
          await this.vergleichWeiter()
        }),
      true,
    )
  },

  async vergleichBestaetigen(): Promise<void> {
    await this.arbeiten(
      () =>
        nacheinander(async () => {
          await laufend?.bestaetigen()
          await this.vergleichWeiter()
        }),
      true,
    )
  },

  /** Ablehnen, abbrechen oder „Stimmen nicht überein“ (`abweichend`): Die andere Seite erfährt es. */
  async vergleichAbbrechen(abweichend = false): Promise<void> {
    await this.arbeiten(
      () =>
        nacheinander(async () => {
          const vergleich = laufend
          laufend = null
          this.vergleich = null
          await vergleich?.abbrechen(abweichend)
          if (abweichend) this.fehler = 'Die Symbole stimmten nicht überein. Niemand wurde bestätigt.'
        }),
      true,
    )
  },

  /** Stand der Seite neu laden; `false`, wenn der Schlüsseldienst ihn gerade nicht nennt. */
  async neuLaden(): Promise<boolean> {
    this.laden = true
    this.fehler = ''
    let genannt = false
    try {
      const { E2EMaschine } = await maschinenmodul()
      const status = await E2EMaschine.status(this.org)
      genannt = true
      this.aktiv = status.aktiv
      this.tresor = status.tresor
      this.unvollstaendig = status.tresor ? !!status.tresor_veraltet : !!status.identitaet || !!status.sicherung
      this.vorherige = status.vorherige || ''
      this.vorherigeBis = this.vorherige ? new Date(this.vorherige).toLocaleDateString('de-DE') : ''
      this.kennung = status.kennung
      this.geraete = status.geraete
      const maschine = await E2EMaschine.fuer(this.org, true)
      this.eingerichtet = !!maschine
      this.geraet = maschine?.geraet || ''
      this.absichern = !!maschine && !maschine.abgesichert && !!status.sicherung
      this.sicherungUmgestellt = !!status.sicherung_huelle
      if (maschine) {
        this.nummer = await maschine.eigeneSicherheitsnummer()
        const gruppe = await maschine.gruppeLaden()
        const neu = new Set(maschine.neueMitleser(gruppe).map((m) => m.kennung))
        const zeilen: MitgliedZeile[] = []
        for (const mitglied of gruppe) {
          const ich = mitglied.kennung === status.kennung
          const stand = mitglied.eingerichtet && !ich ? await maschine.identitaet(mitglied.kennung) : null
          zeilen.push({
            ...mitglied,
            ich,
            neu: neu.has(mitglied.kennung),
            nummer: ich ? this.nummer : stand?.nummer || '',
            bestaetigt: stand?.bestaetigt || false,
            geaendert: stand?.geaendert || false,
            verletzt: stand?.verletzt || false,
          })
        }
        this.mitglieder = zeilen
      }
    } catch (fehler) {
      this.fehler = meldungAus(fehler)
    } finally {
      this.laden = false
    }
    return genannt
  },

  async einrichtenStarten(): Promise<void> {
    // Enter im Passwortfeld kommt auch, während die Einrichtung schon läuft
    if (this.arbeitet) return
    // Bestehende Schlüssel (auch die einer abgebrochenen Einrichtung) ersetzt der Schlüsseldienst nur mit dem Passwort
    const mitPasswort = this.tresor || this.unvollstaendig
    // Ein offener Abschluss speichert nur noch den Tresor: keine neue Identität, also keine Rückfrage
    if (!this.abschlussOffen) {
      if (
        this.tresor &&
        !window.confirm(
          'Sie legen eine neue Identität an. Kommentare, die vorher verschlüsselt wurden, sind danach auf neuen Geräten nicht mehr lesbar. Fortfahren?',
        )
      )
        return
      if (mitPasswort && !this.passwort) {
        this.fehler = this.tresor
          ? 'Bitte bestätigen Sie das Neueinrichten mit dem Passwort Ihres Kontos.'
          : 'Bitte bestätigen Sie mit dem Passwort Ihres Kontos.'
        return
      }
    }
    await this.arbeiten(async () => {
      const { E2EMaschine } = await maschinenmodul()
      const { passphraseAnzeigen } = await import('../e2e/tresor')
      try {
        this.passphrase = await E2EMaschine.einrichten(this.org, this.gemeinsam, mitPasswort ? this.passwort : '')
      } catch (fehler) {
        this.abschlussOffen = E2EMaschine.abschlussOffen(this.org)
        // Sonst kann der Versuch einen halben Stand hinterlassen haben: Die Seite fragt dann beim nächsten nach dem
        // Passwort. Nennt der Schlüsseldienst den Stand gerade nicht, gilt er vorsorglich als halb.
        if (!this.abschlussOffen && !(await this.neuLaden())) this.unvollstaendig = true
        throw fehler
      }
      this.abschlussOffen = false
      this.passwort = ''
      this.passphraseAnzeige = passphraseAnzeigen(this.passphrase)
      this.aufbewahrt = false
    })
  },

  async passphraseKopieren(): Promise<void> {
    try {
      await navigator.clipboard.writeText(this.passphraseAnzeige)
      this.meldung = 'Passphrase kopiert.'
    } catch {
      this.meldung = 'Kopieren ist hier nicht möglich. Bitte abschreiben.'
    }
  },

  async fertig(): Promise<void> {
    this.passphrase = ''
    this.passphraseAnzeige = ''
    await this.neuLaden()
  },

  async wiederherstellen(): Promise<void> {
    await this.arbeiten(async () => {
      const { passphraseLesen } = await import('../e2e/tresor')
      const passphrase = passphraseLesen(this.eingabe)
      if (!passphrase) throw new Error('Die Passphrase hat 32 Zeichen (Buchstaben und Ziffern).')
      const { E2EMaschine } = await maschinenmodul()
      await E2EMaschine.wiederherstellen(this.org, passphrase, this.gemeinsam)
      this.eingabe = ''
      this.meldung = 'Dieses Gerät ist eingerichtet. Frühere Kommentare sind wieder lesbar.'
      await this.neuLaden()
    })
  },

  async vorherigeEinlesen(): Promise<void> {
    await this.arbeiten(async () => {
      const { passphraseLesen } = await import('../e2e/tresor')
      const passphrase = passphraseLesen(this.vorherPassphrase)
      if (!passphrase) throw new Error('Die Passphrase hat 32 Zeichen (Buchstaben und Ziffern).')
      const { E2EMaschine } = await maschinenmodul()
      const maschine = await E2EMaschine.fuer(this.org)
      if (!maschine) throw new Error('Auf diesem Gerät ist die Ende-zu-Ende-Verschlüsselung nicht eingerichtet.')
      const anzahl = await maschine.vorherigeEinlesen(passphrase)
      this.vorherPassphrase = ''
      this.meldung = `${anzahl} frühere Schlüssel eingelesen. Frühere Kommentare sind auf diesem Gerät wieder lesbar.`
    })
  },

  /** Schon eingerichtetes Gerät: Schlüssel der zusätzlichen Hülle ableiten und die Sicherung umstellen. */
  async sicherungAbsichern(): Promise<void> {
    await this.arbeiten(async () => {
      const { passphraseLesen } = await import('../e2e/tresor')
      const passphrase = passphraseLesen(this.absichernPassphrase)
      if (!passphrase) throw new Error('Die Passphrase hat 32 Zeichen (Buchstaben und Ziffern).')
      const { E2EMaschine } = await maschinenmodul()
      const maschine = await E2EMaschine.fuer(this.org)
      if (!maschine) throw new Error('Auf diesem Gerät ist die Ende-zu-Ende-Verschlüsselung nicht eingerichtet.')
      await maschine.sicherungAbsichern(passphrase)
      this.absichernPassphrase = ''
      this.meldung = 'Schlüsselsicherung zusätzlich abgesichert.'
      await this.neuLaden()
    })
  },

  async vorherigeVerwerfen(): Promise<void> {
    if (!window.confirm('Frühere Schlüsselsicherung endgültig löschen?')) return
    await this.arbeiten(async () => {
      const { befehl } = await import('../e2e/schnittstelle')
      await befehl(this.org, 'work.e2e_backup.discard_previous', {})
      this.meldung = 'Frühere Schlüsselsicherung gelöscht.'
      await this.neuLaden()
    })
  },

  async bestaetigen(kennung: string): Promise<void> {
    await this.mitMaschine((m) => m.bestaetigen(kennung), 'Bestätigt.')
  },

  async quittieren(kennung: string): Promise<void> {
    await this.mitMaschine((m) => m.quittieren(kennung), 'Zur Kenntnis genommen.')
  },

  async zurueckziehen(kennung: string): Promise<void> {
    await this.mitMaschine((m) => m.zurueckziehen(kennung), 'Bestätigung zurückgezogen.')
  },

  async entfernen(deviceId: string): Promise<void> {
    const eigenes = deviceId === this.geraet
    const frage = eigenes
      ? 'Dieses Gerät entfernen? Seine Schlüssel werden gelöscht; lesen können Sie danach nur nach einer Wiederherstellung.'
      : 'Dieses Gerät entfernen? Es erhält danach keine Schlüssel mehr.'
    if (!window.confirm(frage)) return
    await this.arbeiten(async () => {
      const { E2EMaschine } = await maschinenmodul()
      const maschine = await E2EMaschine.fuer(this.org)
      if (maschine) await maschine.geraetEntfernen(deviceId)
      else {
        const { befehl } = await import('../e2e/schnittstelle')
        await befehl(this.org, 'work.e2e_device.delete', { device_id: deviceId })
      }
      this.meldung = 'Gerät entfernt.'
      await this.neuLaden()
    })
  },

  async mitMaschine(
    ablauf: (m: NonNullable<Awaited<ReturnType<Maschinenmodul['E2EMaschine']['fuer']>>>) => Promise<void>,
    erfolg: string,
  ): Promise<void> {
    await this.arbeiten(async () => {
      const { E2EMaschine } = await maschinenmodul()
      const maschine = await E2EMaschine.fuer(this.org)
      if (!maschine) throw new Error('Auf diesem Gerät ist die Ende-zu-Ende-Verschlüsselung nicht eingerichtet.')
      await ablauf(maschine)
      this.meldung = erfolg
      await this.neuLaden()
    })
  },

  /**
   * Eine Aktion der Seite ausführen. Während eines Emoji-Vergleichs nur dessen eigene Schritte (`imVergleich`): Jede
   * andere Aktion lädt die Maschine neu, und die neue holte die Nachrichten des Vergleichs ab.
   */
  async arbeiten(ablauf: () => Promise<void>, imVergleich = false): Promise<void> {
    if (laufend && !imVergleich) {
      if (this.vergleich?.schritt !== 'anfrage') {
        this.fehler = 'Bitte beenden Sie zuerst den Emoji-Vergleich.'
        return
      }
      // Eine eingegangene, noch nicht angenommene Anfrage: ablehnen (die andere Seite erfährt es) und weitermachen
      const anfrage = laufend
      laufend = null
      this.vergleich = null
      await nacheinander(() => anfrage.abbrechen()).catch(() => undefined)
    }
    // Nie zwei Aktionen der Seite zugleich (Enter oder Doppelklick, während die erste läuft); die Schritte eines
    // Emoji-Vergleichs laufen in ihrer eigenen Reihe
    if (this.arbeitet && !imVergleich) return
    this.arbeitet = true
    this.fehler = ''
    this.meldung = ''
    try {
      await ablauf()
    } catch (fehler) {
      this.fehler = meldungAus(fehler)
    } finally {
      this.arbeitet = false
    }
  },
}))
