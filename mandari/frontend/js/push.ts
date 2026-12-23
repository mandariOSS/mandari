/**
 * Push-Mitteilungen in diesem Browser (Issue #1987): Abonnement anlegen, beenden und nach einer neuen Anmeldung erneuern.
 *
 * Das Abonnement gehört dem Browser, der Server merkt es sich je Anmeldung (`apps/work/notifications/push.py`). Meldet
 * sich die Person ab und wieder an, stellt `erneuern()` es still wieder her: Ein Merker je Konto hält fest, dass sie
 * Mitteilungen hier eingeschaltet hat. Anzeigen übernimmt der Service Worker (`templates/pwa/sw.js`).
 */

import { iosSafariImBrowser } from '../alpine/ios-hinweis'
import { csrfTokenAktuell } from './csrf'

export type Moeglichkeit = 'moeglich' | 'ios' | 'nicht_moeglich'

/** Antwort von `PushGeraetView` */
export interface Geraetestand {
  angeboten: boolean
  schluessel?: string
  /** Kennung der laufenden Anmeldung */
  anmeldung?: string
  /** Kennung des Geräts oder `null`, wenn es keine Mitteilungen bekommt */
  geraet: string | null
  inhalt_zeigen: boolean
}

interface Merker {
  /** Anmeldung, unter der das Gerät zuletzt eingerichtet wurde */
  anmeldung: string
  /** Prüfsumme der Adresse des Abonnements */
  ziel: string
}

/** Fehler mit einem Satz für die Oberfläche */
export class PushFehler extends Error {}

const SERVER_FEHLER = 'Das hat nicht geklappt. Bitte gleich noch einmal versuchen.'

/** Kann dieser Browser Push-Mitteilungen? Auf iPhone und iPad nur die App auf dem Home-Bildschirm. */
export function moeglichkeit(): Moeglichkeit {
  if ('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window) return 'moeglich'
  const eigenstaendig = window.matchMedia('(display-mode: standalone)').matches
  return iosSafariImBrowser(navigator.userAgent, navigator.maxTouchPoints, eigenstaendig) ? 'ios' : 'nicht_moeglich'
}

function merkerName(konto: string): string {
  return `mandari:push:${konto}`
}

function merkerLesen(konto: string): Merker | null {
  try {
    const wert = JSON.parse(window.localStorage.getItem(merkerName(konto)) ?? 'null') as Partial<Merker> | null
    return wert && typeof wert.anmeldung === 'string' && typeof wert.ziel === 'string' ? (wert as Merker) : null
  } catch {
    return null
  }
}

function merkerSchreiben(konto: string, merker: Merker | null): void {
  try {
    if (merker) window.localStorage.setItem(merkerName(konto), JSON.stringify(merker))
    else window.localStorage.removeItem(merkerName(konto))
  } catch {
    // Speicher gesperrt: Nach der nächsten Anmeldung muss die Person die Mitteilungen neu einschalten
  }
}

async function pruefsumme(text: string): Promise<string> {
  const summe = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)))
  return Array.from(summe.slice(0, 12), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

/** Base64url (öffentlicher Schlüssel der Installation) als Bytes */
export function ausBase64url(wert: string): Uint8Array<ArrayBuffer> {
  const roh = atob(
    wert
      .replace(/-/g, '+')
      .replace(/_/g, '/')
      .padEnd(Math.ceil(wert.length / 4) * 4, '='),
  )
  return Uint8Array.from(roh, (zeichen) => zeichen.charCodeAt(0))
}

function gleich(a: ArrayBuffer | null | undefined, b: Uint8Array): boolean {
  if (!a || a.byteLength !== b.byteLength) return false
  return new Uint8Array(a).every((byte, i) => byte === b[i])
}

export async function stand(adresse: string): Promise<Geraetestand> {
  const antwort = await fetch(adresse, { headers: { Accept: 'application/json' } })
  if (!antwort.ok) throw new PushFehler(SERVER_FEHLER)
  return (await antwort.json()) as Geraetestand
}

async function senden(adresse: string, daten: Record<string, unknown>): Promise<Geraetestand> {
  const antwort = await fetch(adresse, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrfTokenAktuell() },
    body: JSON.stringify(daten),
  })
  const inhalt = (await antwort.json().catch(() => ({}))) as Geraetestand & { meldung?: string }
  if (!antwort.ok) throw new PushFehler(inhalt.meldung || SERVER_FEHLER)
  return { ...inhalt, angeboten: true }
}

/** Abonnements dieses Browsers; ohne laufenden Service Worker ein Fehler statt endlosem Warten */
async function abonnements(): Promise<PushManager> {
  const frist = new Promise<never>((_, ablehnen) => {
    window.setTimeout(
      () => ablehnen(new PushFehler('Der Browser ist noch nicht so weit. Bitte Seite neu laden.')),
      8000,
    )
  })
  return (await Promise.race([navigator.serviceWorker.ready, frist])).pushManager
}

/** Hat dieses Konto das Abonnement hier eingerichtet? */
async function eigeneAdresse(konto: string, abo: PushSubscription): Promise<boolean> {
  return merkerLesen(konto)?.ziel === (await pruefsumme(abo.endpoint))
}

/** Abonnement beim Pushdienst des Browsers holen oder anlegen und dem Server nennen. */
async function anmelden(adresse: string, konto: string, bekannt: Geraetestand): Promise<Geraetestand> {
  const schluessel = ausBase64url(bekannt.schluessel ?? '')
  const pushManager = await abonnements()
  let abo = await pushManager.getSubscription()
  if (abo && !(gleich(abo.options.applicationServerKey, schluessel) && (await eigeneAdresse(konto, abo)))) {
    // Mit dem Schlüssel einer früheren Installation angelegt: Der Pushdienst nähme unsere Mitteilungen nicht an. Oder
    // von einem anderen Konto in diesem Browser: Was dorthin noch unterwegs ist, soll hier nicht erscheinen.
    await abo.unsubscribe().catch(() => undefined)
    abo = null
  }
  try {
    abo ??= await pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: schluessel })
  } catch {
    throw new PushFehler('Der Browser hat die Anmeldung beim Pushdienst abgelehnt. Bitte später noch einmal versuchen.')
  }
  const { endpoint, keys } = abo.toJSON()
  const neu = await senden(adresse, { aktion: 'einrichten', endpoint, p256dh: keys?.p256dh, auth: keys?.auth })
  merkerSchreiben(konto, { anmeldung: bekannt.anmeldung ?? '', ziel: await pruefsumme(abo.endpoint) })
  return { ...bekannt, ...neu }
}

/**
 * Mitteilungen auf diesem Gerät einschalten. Muss direkt aus einem Klick kommen: Safari fragt sonst nicht um Erlaubnis,
 * deshalb steht `bekannt` schon vorher bereit. Danach kommt eine Probemitteilung.
 */
export async function einschalten(adresse: string, konto: string, bekannt: Geraetestand): Promise<Geraetestand> {
  if ((await Notification.requestPermission()) !== 'granted') {
    throw new PushFehler('Ohne Erlaubnis im Browser kann mandari hier keine Mitteilungen zeigen.')
  }
  const neu = await anmelden(adresse, konto, bekannt)
  await probe(adresse, neu.geraet).catch(() => undefined)
  return neu
}

export async function ausschalten(adresse: string, konto: string, bekannt: Geraetestand): Promise<Geraetestand> {
  const neu = await senden(adresse, { aktion: 'entfernen', geraet: bekannt.geraet })
  merkerSchreiben(konto, null)
  // Der Server schickt nichts mehr. Gibt der Browser das Abonnement gerade nicht zurück, bleibt es ungenutzt liegen.
  await abbestellen().catch(() => undefined)
  return { ...bekannt, ...neu }
}

async function abbestellen(): Promise<void> {
  const pushManager = await abonnements()
  await (await pushManager.getSubscription())?.unsubscribe()
}

export async function inhaltZeigen(adresse: string, bekannt: Geraetestand, zeigen: boolean): Promise<Geraetestand> {
  const neu = await senden(adresse, { aktion: 'aendern', geraet: bekannt.geraet, inhalt_zeigen: zeigen })
  return { ...bekannt, ...neu }
}

export async function probe(adresse: string, geraet: string | null): Promise<void> {
  await senden(adresse, { aktion: 'probe', geraet })
}

/**
 * Nach einer neuen Anmeldung oder einer neuen Adresse des Browsers das Gerät still wieder einrichten. Nur, wenn dieses
 * Konto hier schon Mitteilungen eingeschaltet hatte und der Browser sie noch erlaubt. Hat die Person das Gerät an
 * anderer Stelle entfernt, bleibt es dabei.
 */
export async function erneuern(adresse: string, konto: string): Promise<void> {
  const merker = merkerLesen(konto)
  if (!merker || moeglichkeit() !== 'moeglich' || Notification.permission !== 'granted') return
  const bekannt = await stand(adresse)
  if (!bekannt.angeboten) return
  const abo = await (await abonnements()).getSubscription()
  const unveraendert = abo !== null && (await eigeneAdresse(konto, abo))
  if (bekannt.geraet && unveraendert) return
  if (!bekannt.geraet && unveraendert && bekannt.anmeldung === merker.anmeldung) {
    merkerSchreiben(konto, null)
    await abbestellen()
    return
  }
  await anmelden(adresse, konto, bekannt)
}

const ERNEUERT = 'mandari:push-geprueft'

let pruefung: Promise<void> = Promise.resolve()

/** Ist die stille Prüfung dieser Seite fertig? Die Einstellungen zeigen erst danach, ob das Gerät eingerichtet ist. */
export function erneuert(): Promise<void> {
  return pruefung
}

/** Weicht das Abonnement des Browsers von dem ab, das dieses Konto hier eingerichtet hat? Fragt nur den Browser. */
async function adresseGewechselt(konto: string): Promise<boolean> {
  if (!merkerLesen(konto) || moeglichkeit() !== 'moeglich' || Notification.permission !== 'granted') return false
  const abo = await (await abonnements()).getSubscription()
  return abo === null || !(await eigeneAdresse(konto, abo))
}

/**
 * Einmal je Tab und Anmeldung beim Server prüfen, ob das Gerät noch eingerichtet ist (Work-Seiten, `data-org-slug`,
 * `data-konto` und `data-anmeldung` am `body`). Gelang die Prüfung nicht, etwa ohne Netz, holt die nächste Seite sie nach.
 * Danach fragt jede Seite nur noch den Browser: Er darf die Adresse des Abonnements jederzeit wechseln.
 */
export function installPushErneuern(): void {
  const { orgSlug, konto, anmeldung } = document.body.dataset
  if (!orgSlug || !konto) return
  const merkmal = `${konto}:${anmeldung ?? ''}`
  let geprueft = false
  try {
    geprueft = window.sessionStorage.getItem(ERNEUERT) === merkmal
  } catch {
    return
  }
  const pruefen = async () => {
    if (geprueft && !(await adresseGewechselt(konto))) return
    await erneuern(`/work/${orgSlug}/notifications/geraet/`, konto)
    window.sessionStorage.setItem(ERNEUERT, merkmal)
  }
  // Ohne Meldung: Die Person hat gerade nichts getan, die Einstellungen zeigen den Stand
  pruefung = pruefen().catch(() => undefined)
}
