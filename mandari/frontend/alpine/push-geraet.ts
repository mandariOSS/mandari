/**
 * Mitteilungen auf diesem Gerät ein- und ausschalten (Einstellungen › Benachrichtigungen, Issue #1987).
 *
 * `data-adresse` am Element nennt `PushGeraetView`, `data-konto` die Kennung des Kontos. Was der Browser kann und was der
 * Server weiß, steht nach `init()` in `lage`; davor zeigt die Seite nichts, was sich gleich wieder ändert.
 */

import { defineComponent } from '../js/alpine/component'
import { showToast } from '../js/alpine/toast'
import {
  ausschalten,
  einschalten,
  erneuert,
  type Geraetestand,
  inhaltZeigen,
  moeglichkeit,
  PushFehler,
  probe,
  stand,
} from '../js/push'

type Lage = 'laedt' | 'ios' | 'nicht_moeglich' | 'gesperrt' | 'aus' | 'an' | 'fehler'

function meldung(fehler: unknown): string {
  return fehler instanceof PushFehler ? fehler.message : 'Das hat nicht geklappt. Bitte Verbindung prüfen.'
}

/** Die laufende Anfrage zu „Titel und Text“. Nicht am Element: Alpine reicht Versprechen nur verpackt weiter. */
let speicherung: Promise<void> = Promise.resolve()

/** Ereignis am Fenster: Die Person hat Push auf dieser Seite ein- oder ausgeschaltet, der Browser hat sie gefragt */
const GEFRAGT = 'mandari:push-gefragt'

export const pushGeraet = defineComponent(() => ({
  lage: 'laedt' as Lage,
  beschaeftigt: false,
  /** Ein- oder Ausschalten läuft */
  schaltet: false,
  /** Kontrollkästchen „Titel und Text“ */
  zeigen: false,
  /** Die Wahl dazu ist unterwegs */
  speichert: false,
  bekannt: { angeboten: false, geraet: null, inhalt_zeigen: false } as Geraetestand,

  async init() {
    const was = moeglichkeit()
    if (was !== 'moeglich') {
      this.lage = was
      return
    }
    // Nach einer neuen Anmeldung richtet sich das Gerät vielleicht gerade still wieder ein
    await erneuert()
    try {
      this.uebernehmen(await stand(this.adresse()))
    } catch {
      this.lage = 'fehler'
    }
  },

  adresse(): string {
    return this.$root.dataset.adresse ?? ''
  },

  konto(): string {
    return this.$root.dataset.konto ?? ''
  },

  uebernehmen(neu: Geraetestand) {
    this.bekannt = neu
    this.zeigen = neu.inhalt_zeigen
    if (!neu.angeboten) this.lage = 'nicht_moeglich'
    else if (Notification.permission === 'denied') this.lage = 'gesperrt'
    else this.lage = neu.geraet && Notification.permission === 'granted' ? 'an' : 'aus'
  },

  async umschalten(an: boolean) {
    if (this.beschaeftigt) return
    this.beschaeftigt = true
    this.schaltet = true
    try {
      // Erst die Wahl zu „Titel und Text“ abwarten: Ihre späte Antwort zeigte ein ausgeschaltetes Gerät sonst wieder als an
      if (this.speichert) await speicherung
      const tun = an ? einschalten : ausschalten
      this.uebernehmen(await tun(this.adresse(), this.konto(), this.bekannt))
      if (an) showToast('Mitteilungen auf diesem Gerät sind eingeschaltet. Eine Probe ist unterwegs.', 'success')
      else showToast('Mitteilungen auf diesem Gerät sind ausgeschaltet.', 'success')
    } catch (fehler) {
      this.uebernehmen(this.bekannt)
      // Hat die Person im Browser abgelehnt, erklärt die Seite selbst, wie es weitergeht
      if (this.lage !== 'gesperrt') showToast(meldung(fehler), 'error')
    } finally {
      window.dispatchEvent(new CustomEvent(GEFRAGT))
      this.schaltet = false
      this.beschaeftigt = false
    }
  },

  /** Immer nur eine Anfrage zur Zeit: Was die Person währenddessen umschaltet, folgt danach; die letzte Wahl gilt. */
  async inhaltUmschalten() {
    if (this.speichert) return
    // Das Gerät wird gerade ein- oder ausgeschaltet: Danach zeigt die Karte wieder den Stand des Servers
    if (this.schaltet) return
    this.speichert = true
    speicherung = this.inhaltSpeichern()
    await speicherung
  },

  async inhaltSpeichern() {
    try {
      let wahl: boolean
      do {
        wahl = this.zeigen
        this.bekannt = await inhaltZeigen(this.adresse(), this.bekannt, wahl)
      } while (this.zeigen !== wahl)
      this.uebernehmen(this.bekannt)
    } catch (fehler) {
      this.zeigen = this.bekannt.inhalt_zeigen
      showToast(meldung(fehler), 'error')
    } finally {
      this.speichert = false
    }
  },

  async probieren() {
    if (this.beschaeftigt) return
    this.beschaeftigt = true
    try {
      await probe(this.adresse(), this.bekannt.geraet)
      showToast('Die Probemitteilung ist unterwegs.', 'success')
    } catch (fehler) {
      showToast(meldung(fehler), 'error')
    } finally {
      this.beschaeftigt = false
    }
  },
}))

const HINWEIS_WEG = 'mandari:push-hinweis'

/** Hinweis unter der Glocke: nur, solange der Browser noch nicht gefragt wurde und die Person ihn nicht weggeklickt hat. */
export const pushHinweis = defineComponent(() => ({
  zeigen: false,

  init() {
    if (moeglichkeit() !== 'moeglich' || Notification.permission !== 'default') return
    try {
      this.zeigen = window.localStorage.getItem(HINWEIS_WEG) === null
    } catch {
      // Speicher gesperrt: Der Hinweis käme nach jedem Wegklicken wieder, also gar nicht zeigen
    }
    window.addEventListener(GEFRAGT, () => {
      if (Notification.permission !== 'default') this.zeigen = false
    })
  },

  ausblenden() {
    this.zeigen = false
    try {
      window.localStorage.setItem(HINWEIS_WEG, '1')
    } catch {
      // Speicher gesperrt: gilt dann nur auf dieser Seite
    }
  },
}))
