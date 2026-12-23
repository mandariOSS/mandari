/**
 * Tests für Push-Mitteilungen in diesem Browser (`frontend/js/push.ts`, Issue #1987): einschalten, ausschalten und nach
 * einer neuen Anmeldung still erneuern. Den ganzen Weg im Browser prüft `tests_e2e/test_push_geraet.py`.
 *
 * Ausführen mit: npm run test:meldungen
 * (baut push.ts via esbuild nach CJS; Browser und Server werden nachgebildet)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { webcrypto } from 'node:crypto'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const outFile = join(here, 'build', 'push.cjs')

execSync(`npx esbuild frontend/js/push.ts --bundle --format=cjs --platform=node --outfile="${outFile}"`, {
  cwd: projectRoot,
  stdio: 'inherit',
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
const browser = { abo: null, naechste: 1, erlaubnis: 'granted', antwort: 'granted' }

function neuesAbo(schluessel) {
  const endpoint = `https://push.example/${browser.naechste++}`
  return {
    endpoint,
    options: { applicationServerKey: schluessel.buffer.slice(0) },
    toJSON: () => ({ endpoint, keys: { p256dh: 'P', auth: 'A' } }),
    unsubscribe: async () => {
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
}
globalThis.document = { querySelector: () => null, cookie: '' }

// --- Server ----------------------------------------------------------------------------------
const server = { anmeldung: 's1', geraet: null, anfragen: [], fehler: null }
globalThis.fetch = async (adresse, wahl = {}) => {
  assert.equal(adresse, ADRESSE)
  const antwort = (status, inhalt) => ({ ok: status < 400, status, json: async () => inhalt })
  if (wahl.method !== 'POST') {
    return antwort(200, {
      angeboten: true,
      schluessel: SCHLUESSEL,
      anmeldung: server.anmeldung,
      geraet: server.geraet,
      inhalt_zeigen: false,
    })
  }
  const daten = JSON.parse(wahl.body)
  server.anfragen.push(daten)
  if (server.fehler) return antwort(422, { meldung: server.fehler })
  if (daten.aktion === 'einrichten') server.geraet = daten.endpoint
  if (daten.aktion === 'entfernen') server.geraet = null
  return antwort(200, { geraet: server.geraet, inhalt_zeigen: Boolean(daten.inhalt_zeigen) })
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

console.log('push: ok')
