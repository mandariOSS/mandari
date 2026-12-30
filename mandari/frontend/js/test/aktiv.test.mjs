/**
 * Tests für die Leerlauf-Grenze der offenen Seite (`frontend/js/aktiv.ts`, Issue #1885).
 *
 * - Eingaben melden, höchstens alle fünf Minuten; die letzte Eingabe geht nie verloren.
 * - Zwei Minuten vorher erst den Stand holen, dann nachfragen; Arbeit in einem anderen Tab verschiebt die Nachfrage.
 * - Nach dem Abmelden verdeckt der Dialog die Seite; neue Anmeldung im anderen Tab: weiterarbeiten mit neuem Token,
 *   ein anderes Konto lädt die Seite neu.
 *
 * Ausführen mit: npm run test:meldungen (DOM, Uhr und fetch werden nachgebildet)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { mkdirSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const build = join(here, 'build')
const ziel = join(build, 'aktiv.cjs')
mkdirSync(build, { recursive: true })
execSync(
  `npx esbuild frontend/js/aktiv.ts --bundle --format=cjs --platform=node --log-level=error --outfile="${ziel}"`,
  { cwd: projectRoot, stdio: 'inherit' },
)

// ---- Uhr und Server -------------------------------------------------------------------------------------------------

const MINUTE = 60_000
let jetzt = 1_000_000
let naechsteKennung = 1
let timer = []
globalThis.setTimeout = (fn, ms = 0) => {
  const id = naechsteKennung++
  timer.push({ id, at: jetzt + ms, fn })
  return id
}
globalThis.clearTimeout = (id) => {
  timer = timer.filter((t) => t.id !== id)
}
Date.now = () => jetzt

const ruhe = async () => {
  for (let i = 0; i < 8; i++) await new Promise((fertig) => setImmediate(fertig))
}

async function vorspulen(ms) {
  const ende = jetzt + ms
  for (;;) {
    await ruhe()
    const faellig = timer.filter((t) => t.at <= ende).sort((a, b) => a.at - b.at)[0]
    if (!faellig) break
    jetzt = faellig.at
    timer = timer.filter((t) => t !== faellig)
    faellig.fn()
  }
  jetzt = ende
  await ruhe()
}

/** Server wie `apps/accounts/leerlauf.py`: Grenze in Sekunden, letzte Eingabe, Konto */
let server
let abrufe
globalThis.fetch = async (url, { method, headers }) => {
  abrufe.push({ url, method, headers })
  if (server.offline) throw new TypeError('offline')
  const rest = server.grenze - Math.floor((jetzt - server.zuletzt) / 1000)
  if (server.angemeldet && rest <= 0) server.angemeldet = false
  if (!server.angemeldet) return { status: 401, ok: false }
  if (method === 'POST') server.zuletzt = jetzt
  const antwort = { konto: server.konto, rest: method === 'POST' ? server.grenze : rest }
  return { status: 200, ok: true, json: async () => antwort }
}

// ---- Seite ----------------------------------------------------------------------------------------------------------

let hoerer
let dialog
let felder
let neuGeladen
const melden = (ereignis) => {
  for (const fn of hoerer[ereignis] || []) fn({ preventDefault() {} })
}
const merken = (ereignis, fn) => {
  hoerer[ereignis] ??= []
  hoerer[ereignis].push(fn)
}

globalThis.window = globalThis
globalThis.addEventListener = merken
globalThis.location = {
  reload: () => {
    neuGeladen += 1
  },
}
globalThis.document = {
  cookie: 'csrftoken=neu',
  addEventListener: merken,
  querySelector: (selektor) => (selektor === 'dialog[data-leerlauf]' ? dialog : null),
  querySelectorAll: () => felder,
}

const { installAktiv } = createRequire(import.meta.url)(ziel)

function seite({ minuten = 30 } = {}) {
  timer = []
  hoerer = {}
  abrufe = []
  neuGeladen = 0
  felder = [{ value: 'alt' }]
  server = { grenze: minuten * 60, zuletzt: jetzt, konto: 'k1', angemeldet: true, offline: false }
  const teile = [
    { dataset: { leerlaufTeil: 'warnung' }, hidden: false },
    { dataset: { leerlaufTeil: 'ende' }, hidden: true },
  ]
  dialog = {
    dataset: { url: '/accounts/aktiv/', konto: 'k1', rest: String(minuten) },
    open: false,
    abgemeldet: false,
    teile,
    showModal() {
      this.open = true
    },
    close() {
      this.open = false
    },
    toggleAttribute(_name, an) {
      this.abgemeldet = an
    },
    querySelectorAll: () => teile,
    querySelector: () => ({ addEventListener: (_e, fn) => merken('bleiben', fn) }),
    addEventListener: (ereignis, fn) => merken(ereignis, fn),
  }
  installAktiv()
}

const zeigt = () => dialog.teile.find((teil) => !teil.hidden).dataset.leerlaufTeil
const posts = () => abrufe.filter((abruf) => abruf.method === 'POST').length

let fehler = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`ok – ${name}`)
  } catch (error) {
    fehler += 1
    console.error(`FEHLER – ${name}\n`, error)
  }
}

await test('Seite ohne Dialog (Konto ohne Grenze): nichts zu tun', () => {
  hoerer = {}
  dialog = null
  installAktiv()
  assert.deepEqual(hoerer, {})
})

await test('Eingaben höchstens alle fünf Minuten melden, die letzte nachreichen', async () => {
  seite()
  for (let i = 0; i < 9; i++) {
    melden('keydown')
    await vorspulen(30_000)
  }
  assert.equal(posts(), 0)
  await vorspulen(MINUTE)
  assert.equal(posts(), 1)
  assert.equal(abrufe.at(-1).headers['X-CSRFToken'], 'neu')
  await vorspulen(10 * MINUTE)
  assert.equal(posts(), 1)
  melden('wheel')
  await ruhe()
  assert.equal(posts(), 2)
})

await test('Zwei Minuten vorher nachfragen, „Angemeldet bleiben“ verlängert', async () => {
  seite()
  await vorspulen(27 * MINUTE)
  assert.equal(abrufe.length, 0)
  await vorspulen(MINUTE)
  assert.equal(abrufe[0].method, 'GET')
  assert.equal(dialog.open, true)
  assert.equal(zeigt(), 'warnung')
  melden('bleiben')
  await ruhe()
  assert.equal(dialog.open, false)
  await vorspulen(27 * MINUTE)
  assert.equal(dialog.open, false)
  await vorspulen(MINUTE)
  assert.equal(dialog.open, true)
})

await test('Arbeit in einem anderen Tab verschiebt die Nachfrage', async () => {
  seite()
  await vorspulen(20 * MINUTE)
  server.zuletzt = jetzt
  await vorspulen(8 * MINUTE)
  assert.equal(dialog.open, false)
  await vorspulen(20 * MINUTE)
  assert.equal(dialog.open, true)
})

await test('Arbeit im anderen Tab während der Nachfrage: Der Dialog geht zu', async () => {
  seite()
  await vorspulen(28 * MINUTE)
  server.zuletzt = jetzt
  await vorspulen(3 * MINUTE)
  assert.equal(dialog.open, false)
})

await test('Ohne Antwort abgemeldet: Seite verdeckt, nach neuer Anmeldung weiter mit neuem Token', async () => {
  seite()
  await vorspulen(31 * MINUTE)
  assert.equal(dialog.open, true)
  assert.equal(zeigt(), 'ende')
  assert.equal(dialog.abgemeldet, true)
  // Eingaben verlängern nichts mehr
  melden('keydown')
  await vorspulen(MINUTE)
  assert.equal(posts(), 0)
  server.angemeldet = true
  server.zuletzt = jetzt
  melden('focus')
  await ruhe()
  assert.equal(dialog.open, false)
  assert.equal(felder[0].value, 'neu')
  assert.equal(neuGeladen, 0)
})

await test('Im anderen Tab ab- und wieder angemeldet, hier unbemerkt: trotzdem das neue Token', async () => {
  seite()
  await vorspulen(20 * MINUTE)
  server.zuletzt = jetzt
  assert.equal(felder[0].value, 'alt')
  await vorspulen(8 * MINUTE)
  assert.equal(dialog.open, false)
  assert.equal(felder[0].value, 'neu')
})

await test('Danach ein anderes Konto: Seite neu laden', async () => {
  seite()
  await vorspulen(31 * MINUTE)
  Object.assign(server, { angemeldet: true, zuletzt: jetzt, konto: 'k2' })
  melden('focus')
  await ruhe()
  assert.equal(neuGeladen, 1)
  assert.equal(dialog.open, true)
})

await test('Ohne Verbindung nicht abmelden, sondern erneut nachsehen', async () => {
  seite()
  server.offline = true
  await vorspulen(28 * MINUTE)
  assert.equal(dialog.open, false)
  server.offline = false
  await vorspulen(MINUTE)
  assert.equal(dialog.open, true)
  assert.equal(zeigt(), 'warnung')
})

await test('Lange Grenze (7 Tage) überläuft setTimeout nicht', () => {
  seite({ minuten: 10080 })
  assert.ok(timer.every((t) => t.at - jetzt <= 2 ** 31 - 1))
})

if (fehler) process.exit(1)
