/**
 * Tests für den Live-Stand öffentlicher Sitzungen im Bürgerportal (`frontend/js/sitzung-stand.ts`, Issue #1821).
 *
 * - Abruf der Versionsadresse im Intervall (gestreut), mit `If-None-Match`, ohne Cookie; 304 lädt nichts nach.
 * - Neue Version: alle Bereiche mit einem Abruf holen, über die Kennung austauschen, Prüfwert erst danach merken.
 * - Im Hintergrund kein Abruf, zurück im Vordergrund einmal (gestreut).
 * - Fehler: wachsender Abstand, `Retry-After` gilt; 404/410 und `nachfragen: false` beenden das Nachfragen.
 * - Beschäftigte Bereiche (Eingabe, Tastatur) warten; aufgeklappte Abschnitte bleiben aufgeklappt.
 *
 * Ausführen mit: npm run test:echtzeit (DOM, Uhr, fetch und HTMX werden nachgebildet)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const build = join(here, 'build')
const ziel = join(build, 'sitzung-stand.cjs')
const htmxErsatz = join(build, 'htmx-ersatz-stand.mjs')
mkdirSync(build, { recursive: true })
writeFileSync(htmxErsatz, 'export default { swap: (...a) => globalThis.__htmx.swap(...a) }\n')
execSync(
  `npx esbuild frontend/js/sitzung-stand.ts --bundle --format=cjs --platform=node --log-level=error --alias:htmx.org=./frontend/js/test/build/htmx-ersatz-stand.mjs --outfile="${ziel}"`,
  { cwd: projectRoot, stdio: 'inherit' },
)

// ---- Uhr ----------------------------------------------------------------------------------------------------------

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
globalThis.window = globalThis
Date.now = () => jetzt

/** Uhr um `ms` vorstellen und fällige Zeitgeber der Reihe nach ausführen (auch Promises dazwischen). */
async function vorspulen(ms) {
  const ende = jetzt + ms
  for (;;) {
    for (let i = 0; i < 5; i++) await new Promise((fertig) => setImmediate(fertig))
    const faellig = timer.filter((t) => t.at <= ende).sort((a, b) => a.at - b.at)[0]
    if (!faellig) break
    jetzt = faellig.at
    timer = timer.filter((t) => t !== faellig)
    faellig.fn()
  }
  jetzt = ende
  for (let i = 0; i < 5; i++) await new Promise((fertig) => setImmediate(fertig))
}

// ---- Server, HTMX, DOM --------------------------------------------------------------------------------------------

/** Antworten der Versionsadresse bzw. der Teile, der Reihe nach; ohne Eintrag 304 */
let antworten = []
/** Abweichende Antworten der Teile (etwa 503), der Reihe nach; sonst `teileStand` */
let teileAntworten = []
let abrufe = []
let teileStand = 'A'
let getauscht = []

function antwort({ status = 200, json, text, kopf = {} }) {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: { get: (name) => kopf[name] ?? null },
    json: async () => json,
    text: async () => text ?? '',
  }
}

async function abruf(url, optionen) {
  abrufe.push({ url, optionen })
  if (url.endsWith('/teile/')) {
    const besonders = teileAntworten.shift()
    if (besonders) return antwort(besonders)
    return antwort({ text: teileStand, kopf: { 'X-Sitzung-Version': `v-${teileStand}` } })
  }
  const naechste = antworten.shift()
  if (naechste instanceof Error) throw naechste
  return antwort(naechste ?? { status: 304 })
}

globalThis.DOMParser = class {
  parseFromString(text) {
    return { getElementById: (id) => ({ outerHTML: `<section id="${id}">${text}</section>` }) }
  }
}

class Bereich {
  constructor(id) {
    this.id = id
    this.kinder = []
    this.details = []
    this.offen = false
  }

  closest() {
    return null
  }

  contains(element) {
    return this.kinder.includes(element)
  }

  querySelector(selektor) {
    return this.offen && selektor.includes('dialog[open]') ? {} : null
  }

  querySelectorAll(selektor) {
    return selektor === 'details[open][id]' ? this.details.filter((d) => d.open) : []
  }
}

class Abschnitt {
  constructor(id, open = false) {
    this.id = id
    this.open = open
  }

  setAttribute(name) {
    if (name === 'open') this.open = true
  }
}

const KENNUNGEN = ['sitzung-kopfzeile', 'sitzung-tagesordnung', 'sitzung-hinweise']

function seite() {
  const bereiche = new Map(KENNUNGEN.map((id) => [id, new Bereich(id)]))
  const abschnitte = new Map()
  const hoerer = {}
  const dokument = {
    hidden: false,
    activeElement: null,
    bereiche,
    abschnitte,
    addEventListener: (art, fn) => {
      hoerer[art] = [...(hoerer[art] ?? []), fn]
    },
    ausloesen: (art) => {
      for (const fn of hoerer[art] ?? []) fn()
    },
    getElementById: (id) => bereiche.get(id) ?? abschnitte.get(id) ?? null,
    querySelector: () => null,
  }
  globalThis.__htmx = {
    swap: (alt, html) => {
      getauscht.push({ ziel: alt.id, html })
      // Der neue Bereich ersetzt den alten; aufgeklappte Abschnitte darin sind zunächst zu
      const neu = new Bereich(alt.id)
      neu.details = alt.details.map((d) => new Abschnitt(d.id))
      for (const d of neu.details) abschnitte.set(d.id, d)
      bereiche.set(alt.id, neu)
    },
  }
  return dokument
}

function wurzel(extra = {}) {
  return {
    dataset: {
      sitzungStand: '/insight/termine/1/stand/',
      sitzungTeile: '/insight/termine/1/stand/teile/',
      sitzungVersion: 'v-A',
      sitzungEtag: '"v-A-1"',
      sitzungIntervall: '20',
      ...extra,
    },
  }
}

function zuruecksetzen() {
  antworten = []
  teileAntworten = []
  abrufe = []
  teileStand = 'A'
  getauscht = []
  timer = []
  jetzt = 1_000_000
}

const require = createRequire(import.meta.url)
const { SitzungsStand, naechsterAbruf, fehlerWartezeit, installSitzungsStand } = require(ziel)

let bestanden = 0
let gescheitert = 0
async function test(name, fn) {
  zuruecksetzen()
  try {
    await fn()
    bestanden++
    console.log(`  ✓ ${name}`)
  } catch (fehler) {
    gescheitert++
    console.error(`  ✗ ${name}\n    ${fehler.stack ?? fehler}`)
  }
}

const standAbrufe = () => abrufe.filter((a) => a.url.endsWith('/stand/'))
const teileAbrufe = () => abrufe.filter((a) => a.url.endsWith('/teile/'))

/** Gestartet mit Zufall 0,5 (Intervall genau 20 s) */
function gestartet(dokument = seite(), daten = {}) {
  const stand = new SitzungsStand(wurzel(daten), dokument, () => 0.5, abruf)
  stand.starten()
  return { dokument, stand }
}

console.log('sitzung-stand.ts')

await test('Abstände: Intervall ±25 %, Fehler wachsend und gestreut, Retry-After gilt', async () => {
  assert.equal(naechsterAbruf(20, 0), 15_000)
  assert.equal(naechsterAbruf(20, 0.5), 20_000)
  assert.equal(naechsterAbruf(20, 0.999_999), 25_000)
  assert.equal(fehlerWartezeit(1, 0.5), 30_000)
  assert.equal(fehlerWartezeit(2, 0.5), 60_000)
  assert.equal(fehlerWartezeit(9, 0.5), 300_000)
  assert.equal(fehlerWartezeit(1, 0), 15_000)
  assert.equal(fehlerWartezeit(1, 0.5, 600), 600_000)
})

await test('fragt im Intervall mit If-None-Match und ohne Cookie; 304 lädt nichts nach', async () => {
  gestartet()
  await vorspulen(19_999)
  assert.equal(standAbrufe().length, 0)
  await vorspulen(1)
  assert.equal(standAbrufe().length, 1)
  const { optionen } = standAbrufe()[0]
  assert.equal(optionen.headers['If-None-Match'], '"v-A-1"')
  assert.equal(optionen.credentials, 'omit')
  assert.equal(optionen.cache, 'no-store')
  await vorspulen(20_000)
  assert.equal(standAbrufe().length, 2)
  assert.equal(teileAbrufe().length, 0)
  assert.equal(getauscht.length, 0)
})

await test('neue Version: Teile einmal holen, alle Bereiche tauschen, danach den neuen Prüfwert senden', async () => {
  gestartet()
  teileStand = 'B'
  antworten.push({ json: { version: 'v-B', nachfragen: true }, kopf: { ETag: '"v-B-1"' } })
  await vorspulen(20_000)
  assert.equal(teileAbrufe().length, 1)
  assert.equal(teileAbrufe()[0].optionen.credentials, 'omit')
  assert.deepEqual(
    getauscht.map((t) => t.ziel),
    KENNUNGEN,
  )
  await vorspulen(20_000)
  assert.equal(standAbrufe().at(-1).optionen.headers['If-None-Match'], '"v-B-1"')
  assert.equal(teileAbrufe().length, 1)
})

await test('gleiche Version mit neuem Prüfwert: nichts nachladen', async () => {
  gestartet()
  antworten.push({ json: { version: 'v-A', nachfragen: true }, kopf: { ETag: '"v-A-1"' } })
  await vorspulen(20_000)
  assert.equal(teileAbrufe().length, 0)
})

await test('unveränderte Bereiche werden nicht erneut getauscht', async () => {
  gestartet()
  teileStand = 'B'
  antworten.push({ json: { version: 'v-B', nachfragen: true }, kopf: { ETag: '"v-B-1"' } })
  await vorspulen(20_000)
  // Der Server meldet eine neue Version, die Teile sind aber gleich (Version eilt den Teilen um Sekunden voraus)
  antworten.push({ json: { version: 'v-C', nachfragen: true }, kopf: { ETag: '"v-C-1"' } })
  await vorspulen(20_000)
  assert.equal(teileAbrufe().length, 2)
  assert.equal(getauscht.length, 3)
})

await test('im Hintergrund kein Abruf, zurück im Vordergrund einmal gestreut', async () => {
  const { dokument } = gestartet()
  dokument.hidden = true
  dokument.ausloesen('visibilitychange')
  await vorspulen(120_000)
  assert.equal(standAbrufe().length, 0)
  dokument.hidden = false
  dokument.ausloesen('visibilitychange')
  await vorspulen(1500) // Zufall 0,5 von 3 s
  assert.equal(standAbrufe().length, 1)
})

await test('Fehler: wachsender Abstand; nach Erfolg wieder im Intervall', async () => {
  gestartet()
  antworten.push(new Error('Netz weg'), { status: 502 }, { status: 503, kopf: { 'Retry-After': '600' } })
  await vorspulen(20_000)
  assert.equal(standAbrufe().length, 1)
  await vorspulen(29_999)
  assert.equal(standAbrufe().length, 1, 'erst nach 30 s')
  await vorspulen(1)
  assert.equal(standAbrufe().length, 2)
  await vorspulen(60_000)
  assert.equal(standAbrufe().length, 3)
  await vorspulen(599_999)
  assert.equal(standAbrufe().length, 3, 'Retry-After 600 s')
  await vorspulen(1)
  assert.equal(standAbrufe().length, 4) // 304
  await vorspulen(20_000)
  assert.equal(standAbrufe().length, 5)
})

for (const status of [404, 410]) {
  await test(`${status} beendet das Nachfragen`, async () => {
    const { stand } = gestartet()
    antworten.push({ status })
    await vorspulen(20_000)
    await vorspulen(600_000)
    assert.equal(standAbrufe().length, 1)
    assert.equal(stand.beendet, true)
  })
}

await test('nachfragen: false beendet nach dem letzten Austausch', async () => {
  const { stand } = gestartet()
  teileStand = 'B'
  antworten.push({ json: { version: 'v-B', nachfragen: false }, kopf: { ETag: '"v-B-0"' } })
  await vorspulen(20_000)
  assert.equal(getauscht.length, 3)
  assert.equal(stand.beendet, true)
  await vorspulen(600_000)
  assert.equal(standAbrufe().length, 1)
})

await test('beschäftigter Bereich wartet ohne neuen Abruf, der Prüfwert bleibt alt, bis alles getauscht ist', async () => {
  const dokument = seite()
  const feld = { matches: (selektor) => selektor.includes('input') }
  dokument.bereiche.get('sitzung-tagesordnung').kinder.push(feld)
  dokument.activeElement = feld
  gestartet(dokument)
  teileStand = 'B'
  antworten.push({ json: { version: 'v-B', nachfragen: true }, kopf: { ETag: '"v-B-1"' } })
  await vorspulen(20_000)
  assert.deepEqual(
    getauscht.map((t) => t.ziel),
    ['sitzung-kopfzeile', 'sitzung-hinweise'],
  )
  // Alle 3 s ein Versuch aus den schon geholten Teilen: weiterhin beschäftigt, kein weiterer Abruf
  await vorspulen(9000)
  assert.equal(getauscht.length, 2)
  assert.equal(standAbrufe().length, 1)
  assert.equal(teileAbrufe().length, 1)
  // Nächster Abruf im Intervall: gleiche Version, schon geholt, also keine Teile noch einmal; der alte Prüfwert gilt
  antworten.push({ json: { version: 'v-B', nachfragen: true }, kopf: { ETag: '"v-B-1"' } })
  await vorspulen(11_000)
  assert.equal(standAbrufe().length, 2)
  assert.equal(standAbrufe().at(-1).optionen.headers['If-None-Match'], '"v-A-1"')
  assert.equal(teileAbrufe().length, 1)
  // Fokus geht: beim nächsten Versuch tauscht auch die Tagesordnung, danach gilt der neue Prüfwert
  dokument.activeElement = null
  await vorspulen(3000)
  assert.deepEqual(
    getauscht.map((t) => t.ziel),
    ['sitzung-kopfzeile', 'sitzung-hinweise', 'sitzung-tagesordnung'],
  )
  assert.equal(teileAbrufe().length, 1)
  await vorspulen(20_000)
  assert.equal(standAbrufe().at(-1).optionen.headers['If-None-Match'], '"v-B-1"')
})

await test('Teile gerade in Arbeit (503): nach 3 s erneut fragen, dann tauschen', async () => {
  gestartet()
  teileStand = 'B'
  teileAntworten.push({ status: 503, kopf: { 'Retry-After': '3' } })
  antworten.push(
    { json: { version: 'v-B', nachfragen: true }, kopf: { ETag: '"v-B-1"' } },
    { json: { version: 'v-B', nachfragen: true }, kopf: { ETag: '"v-B-1"' } },
  )
  await vorspulen(20_000)
  assert.equal(getauscht.length, 0)
  await vorspulen(3000)
  assert.equal(standAbrufe().length, 2)
  assert.equal(teileAbrufe().length, 2)
  assert.equal(getauscht.length, 3)
})

await test('Retry-After gilt auch nach der Rückkehr in den Vordergrund', async () => {
  const { dokument } = gestartet()
  antworten.push({ status: 503, kopf: { 'Retry-After': '600' } })
  await vorspulen(20_000)
  assert.equal(standAbrufe().length, 1)
  dokument.hidden = true
  dokument.ausloesen('visibilitychange')
  await vorspulen(60_000)
  dokument.hidden = false
  dokument.ausloesen('visibilitychange')
  await vorspulen(10_000)
  assert.equal(standAbrufe().length, 1, 'nicht vor Ablauf von Retry-After')
  await vorspulen(530_000)
  assert.equal(standAbrufe().length, 2)
})

await test('aufgeklappte namentliche Stimmen bleiben nach dem Austausch aufgeklappt', async () => {
  const dokument = seite()
  dokument.bereiche.get('sitzung-tagesordnung').details = [new Abschnitt('stimmen-1', true), new Abschnitt('stimmen-2')]
  gestartet(dokument)
  teileStand = 'B'
  antworten.push({ json: { version: 'v-B', nachfragen: true }, kopf: { ETag: '"v-B-1"' } })
  await vorspulen(20_000)
  assert.equal(dokument.abschnitte.get('stimmen-1').open, true)
  assert.equal(dokument.abschnitte.get('stimmen-2').open, false)
})

await test('ohne data-sitzung-stand startet nichts', async () => {
  assert.equal(installSitzungsStand({ querySelector: () => null }), null)
})

console.log(`\n${bestanden} bestanden, ${gescheitert} gescheitert`)
if (gescheitert) process.exit(1)
