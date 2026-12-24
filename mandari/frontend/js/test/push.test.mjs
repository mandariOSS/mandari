/**
 * Tests für Push-Mitteilungen in diesem Browser (Issue #1987): einschalten, ausschalten und nach einer neuen Anmeldung
 * still erneuern (`frontend/js/push.ts`), die Karte in den Einstellungen (`frontend/alpine/push-geraet.ts`) und der Klick
 * auf eine Mitteilung (`templates/pwa/sw.js`). Den ganzen Weg im Browser prüft `tests_e2e/test_push_geraet.py`.
 *
 * Ausführen mit: npm run test:meldungen
 * (baut die Module via esbuild nach CJS; Browser und Server werden nachgebildet)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { webcrypto } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const outFile = join(here, 'build', 'push.cjs')

execSync(`npx esbuild --bundle --format=cjs --platform=node --outfile="${outFile}"`, {
  cwd: projectRoot,
  // Beide Module in einer Datei, damit die Karte denselben Stand sieht
  input: "export * from './frontend/js/push'; export { pushGeraet, pushHinweis } from './frontend/alpine/push-geraet'",
  stdio: ['pipe', 'inherit', 'inherit'],
})

const ADRESSE = '/work/org/notifications/geraet/'
const KONTO = 'konto-1'
const SCHLUESSEL = Buffer.from(new Uint8Array(65).fill(4)).toString('base64url')

// --- Browser ---------------------------------------------------------------------------------
const ablage = new Map()
const speicher = {
  getItem: (name) => ablage.get(name) ?? null,
  setItem: (name, wert) => ablage.set(name, wert),
  removeItem: (name) => ablage.delete(name),
}
const browser = { abo: null, naechste: 1, erlaubnis: 'granted', antwort: 'granted', abbestellen: true }

function neuesAbo(schluessel) {
  const endpoint = `https://push.example/${browser.naechste++}`
  return {
    endpoint,
    options: { applicationServerKey: schluessel.buffer.slice(0) },
    toJSON: () => ({ endpoint, keys: { p256dh: 'P', auth: 'A' } }),
    unsubscribe: async () => {
      if (!browser.abbestellen) throw new Error('Pushdienst antwortet nicht')
      browser.abo = null
      return true
    },
  }
}

const pushManager = {
  getSubscription: async () => browser.abo,
  subscribe: async ({ userVisibleOnly, applicationServerKey }) => {
    assert.equal(userVisibleOnly, true)
    browser.abo ??= neuesAbo(applicationServerKey)
    return browser.abo
  },
}

const Notification = {
  get permission() {
    return browser.erlaubnis
  },
  requestPermission: async () => {
    browser.erlaubnis = browser.antwort
    return browser.antwort
  },
}

Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: { userAgent: 'Test', maxTouchPoints: 0, serviceWorker: { ready: Promise.resolve({ pushManager }) } },
})
Object.defineProperty(globalThis, 'crypto', { configurable: true, value: webcrypto })
globalThis.Notification = Notification
globalThis.window = {
  localStorage: speicher,
  sessionStorage: speicher,
  setTimeout: (fn, ms) => setTimeout(fn, ms).unref(),
  matchMedia: () => ({ matches: false }),
  PushManager: class {},
  Notification,
  addEventListener: (name, fn) => lauscher.set(name, fn),
  dispatchEvent: (ereignis) => {
    if (ereignis.type === 'show-toast') meldungen.push(ereignis.detail.type)
    else lauscher.get(ereignis.type)?.()
  },
}
const lauscher = new Map()
globalThis.document = { querySelector: () => null, cookie: '', body: { dataset: {} } }
const meldungen = []

// --- Server ----------------------------------------------------------------------------------
const server = { anmeldung: 's1', geraet: null, inhalt: false, anfragen: [], fehler: null, erreichbar: true, abrufe: 0 }
globalThis.fetch = async (adresse, wahl = {}) => {
  assert.equal(adresse, ADRESSE)
  const antwort = (status, inhalt) => ({ ok: status < 400, status, json: async () => inhalt })
  if (wahl.method !== 'POST') {
    server.abrufe++
    if (!server.erreichbar) throw new TypeError('Failed to fetch')
    return antwort(200, {
      angeboten: true,
      schluessel: SCHLUESSEL,
      anmeldung: server.anmeldung,
      geraet: server.geraet,
      inhalt_zeigen: server.inhalt,
    })
  }
  const daten = JSON.parse(wahl.body)
  server.anfragen.push(daten)
  await new Promise((fertig) => setImmediate(fertig))
  if (server.fehler) return antwort(422, { meldung: server.fehler })
  if (daten.aktion === 'einrichten') server.geraet = daten.endpoint
  if (daten.aktion === 'entfernen') server.geraet = null
  if (daten.aktion === 'aendern') server.inhalt = daten.inhalt_zeigen
  return antwort(200, { geraet: server.geraet, inhalt_zeigen: server.inhalt })
}

const push = createRequire(import.meta.url)(outFile)
const aktionen = () => server.anfragen.splice(0).map((anfrage) => anfrage.aktion)

assert.deepEqual([...push.ausBase64url('-_8')], [251, 255], 'Base64url ohne Füllzeichen')
assert.equal(push.moeglichkeit(), 'moeglich')

// Nie eingeschaltet: Erneuern fragt den Server nicht einmal
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), [])
assert.equal(browser.abo, null)

// Einschalten legt das Abonnement an, nennt es dem Server und schickt eine Probe
let stand = await push.einschalten(ADRESSE, KONTO, await push.stand(ADRESSE))
assert.deepEqual(aktionen(), ['einrichten', 'probe'])
assert.equal(stand.geraet, 'https://push.example/1')

// Alles beim Alten: nichts zu tun
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), [])

// Neue Anmeldung: Der Server kennt das Gerät nicht mehr, das Konto hatte es hier eingeschaltet
server.anmeldung = 's2'
server.geraet = null
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), ['einrichten'], 'ohne Probe')

// Ein anderes Konto im selben Browser bekommt nichts, was es nicht eingeschaltet hat
await push.erneuern(ADRESSE, 'konto-2')
assert.deepEqual(aktionen(), [])

// Schaltet es sie selbst ein, bekommt der Browser eine neue Adresse: Was zur bisherigen unterwegs ist, erscheint nicht mehr
const vorige = browser.abo.endpoint
await push.einschalten(ADRESSE, 'konto-2', await push.stand(ADRESSE))
assert.deepEqual(aktionen(), ['einrichten', 'probe'])
assert.notEqual(browser.abo.endpoint, vorige)
// Und umgekehrt, wenn sich das erste Konto wieder anmeldet
const andere = browser.abo.endpoint
server.geraet = null
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), ['einrichten'])
assert.notEqual(browser.abo.endpoint, andere)

// Der Browser vergibt eine neue Adresse
browser.abo = neuesAbo(new Uint8Array(65).fill(4))
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), ['einrichten'])

// An anderer Stelle entfernt: Es bleibt dabei, auch nach der nächsten Anmeldung
server.geraet = null
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), [])
assert.equal(browser.abo, null, 'auch der Browser gibt das Abonnement zurück')
server.anmeldung = 's3'
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), [])

// Abonnement mit dem Schlüssel einer früheren Installation: neu anlegen
browser.abo = neuesAbo(new Uint8Array(65).fill(9))
const fremd = browser.abo.endpoint
stand = await push.einschalten(ADRESSE, KONTO, await push.stand(ADRESSE))
assert.notEqual(stand.geraet, fremd)
aktionen()

// Ausschalten: Server und Browser vergessen das Gerät
stand = await push.ausschalten(ADRESSE, KONTO, stand)
assert.deepEqual(aktionen(), ['entfernen'])
assert.equal(stand.geraet, null)
assert.equal(browser.abo, null)
await push.erneuern(ADRESSE, KONTO)
assert.deepEqual(aktionen(), [])

// Ablehnung im Browser und Fehler des Servers kommen als Satz an
server.fehler = 'Den Pushdienst dieses Browsers unterstützt mandari nicht.'
await assert.rejects(push.einschalten(ADRESSE, KONTO, stand), (e) => e.message === server.fehler)
server.fehler = null
browser.antwort = 'denied'
await assert.rejects(push.einschalten(ADRESSE, KONTO, stand), /Ohne Erlaubnis/)
aktionen()
browser.antwort = 'granted'
browser.erlaubnis = 'granted'

// Der Browser gibt das Abonnement gerade nicht zurück: Ausgeschaltet ist trotzdem, der Server schickt nichts mehr
stand = await push.einschalten(ADRESSE, KONTO, await push.stand(ADRESSE))
browser.abbestellen = false
stand = await push.ausschalten(ADRESSE, KONTO, stand)
assert.equal(stand.geraet, null)
browser.abbestellen = true
aktionen()

// --- Einmal je Tab und Anmeldung prüfen ----------------------------------------------------------
await push.einschalten(ADRESSE, KONTO, await push.stand(ADRESSE))
aktionen()
const seiteOeffnen = async (anmeldung) => {
  document.body.dataset = { orgSlug: 'org', konto: KONTO, anmeldung }
  server.abrufe = 0
  push.installPushErneuern()
  await push.erneuert()
  return server.abrufe
}
server.erreichbar = false
assert.equal(await seiteOeffnen('a1'), 1)
server.erreichbar = true
assert.equal(await seiteOeffnen('a1'), 1, 'die erste Prüfung scheiterte, die nächste Seite holt sie nach')
assert.equal(await seiteOeffnen('a1'), 0, 'danach nicht mehr')
// Der Browser wechselt die Adresse, während der Tab offen bleibt: Das fällt auf der nächsten Seite auf
browser.abo = neuesAbo(new Uint8Array(65).fill(4))
assert.equal(await seiteOeffnen('a1'), 1)
assert.deepEqual(aktionen(), ['einrichten'])
assert.equal(server.geraet, browser.abo.endpoint)
assert.equal(await seiteOeffnen('a1'), 0)
// Abgemeldet und im selben Tab wieder angemeldet
server.anmeldung = 's4'
server.geraet = null
assert.equal(await seiteOeffnen('a2'), 1)
assert.deepEqual(aktionen(), ['einrichten'])

// --- Karte in den Einstellungen --------------------------------------------------------------------
const karte = Object.assign(push.pushGeraet(), { $root: { dataset: { adresse: ADRESSE, konto: KONTO } } })
server.anmeldung = 's5'
server.geraet = null
document.body.dataset.anmeldung = 'a3'
push.installPushErneuern()
await karte.init()
assert.equal(karte.lage, 'an', 'wartet, bis sich das Gerät still wieder eingerichtet hat')
aktionen()

// Schnell umgeschaltet: eine Anfrage zur Zeit, die letzte Wahl gilt
karte.zeigen = true
const erste = karte.inhaltUmschalten()
karte.zeigen = false
await karte.inhaltUmschalten()
karte.zeigen = true
karte.zeigen = false
await erste
assert.deepEqual(
  server.anfragen.splice(0).map((anfrage) => anfrage.inhalt_zeigen),
  [true, false],
)
assert.deepEqual([karte.zeigen, server.inhalt, meldungen], [false, false, []])
server.fehler = 'Das ging nicht.'
karte.zeigen = true
await karte.inhaltUmschalten()
assert.deepEqual([karte.zeigen, meldungen.splice(0)], [false, ['error']], 'zurück auf den Stand des Servers')
server.fehler = null
karte.zeigen = true
await karte.inhaltUmschalten()
assert.equal(server.inhalt, true, 'nach einem Fehler geht es weiter')

// Ausgeschaltet, während die Wahl noch unterwegs ist: Ihre Antwort schaltet die Anzeige nicht wieder ein
aktionen()
karte.zeigen = false
const wahl = karte.inhaltUmschalten()
const aus = karte.umschalten(false)
karte.zeigen = true
await Promise.all([wahl, aus, karte.inhaltUmschalten()])
assert.deepEqual([karte.lage, karte.bekannt.geraet, server.geraet], ['aus', null, null])
assert.equal(aktionen().at(-1), 'entfernen')
assert.deepEqual([karte.beschaeftigt, karte.schaltet, karte.speichert], [false, false, false])

// --- Hinweis unter der Glocke ------------------------------------------------------------------------
browser.erlaubnis = 'default'
const hinweis = push.pushHinweis()
hinweis.init()
assert.equal(hinweis.zeigen, true)
await karte.umschalten(true)
assert.deepEqual([karte.lage, hinweis.zeigen], ['an', false], 'eingeschaltet: Der Hinweis geht ohne Neuladen')

// --- Klick auf eine Mitteilung (Service Worker) ------------------------------------------------------
const ORT = 'https://mandari.example'
const LAUSCHER = {}
const offene = []
const neue = []
vm.runInNewContext(readFileSync(join(projectRoot, 'templates', 'pwa', 'sw.js'), 'utf8'), {
  URL,
  self: {
    addEventListener: (name, fn) => {
      LAUSCHER[name] = fn
    },
    location: { origin: ORT },
    navigator: { userAgent: 'Chrome' },
    clients: { matchAll: async () => offene, openWindow: async (adresse) => neue.push(adresse) },
  },
})
const klick = async (ziel) => {
  let fertig
  LAUSCHER.notificationclick({
    notification: { close() {}, data: { ziel } },
    waitUntil: (versprechen) => {
      fertig = versprechen
    },
  })
  await fertig
}
const nachVorn = []
const fenster = (pfad) => ({ url: ORT + pfad, postMessage() {}, focus: async () => nachVorn.push(pfad) })
offene.push(fenster('/work/org/tasks/1/'), fenster('/work/org/tasks/1/?ansicht=liste&benachrichtigung=alt#kommentare'))
await klick('/work/org/tasks/1/?ansicht=liste&benachrichtigung=neu#kommentare')
await klick('/work/org/tasks/1/?benachrichtigung=neu')
assert.deepEqual(nachVorn, ['/work/org/tasks/1/?ansicht=liste&benachrichtigung=alt#kommentare', '/work/org/tasks/1/'])
assert.deepEqual(neue, [])
await klick('/work/org/tasks/1/?benachrichtigung=neu#verlauf')
assert.deepEqual(neue, [`${ORT}/work/org/tasks/1/?benachrichtigung=neu#verlauf`], 'andere Stelle: neues Fenster')

console.log('push: ok')
