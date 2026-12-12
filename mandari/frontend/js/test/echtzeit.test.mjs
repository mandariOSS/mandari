/**
 * Tests für die Echtzeit-Aktualisierung im Browser (`frontend/js/echtzeit.ts`, Issue #1821).
 *
 * - Eine Verbindung je Tab, Abo mit allen Themen der Seite und der Kennung des Tabs; Kopf `X-Echtzeit-Tab` an HTMX.
 * - Hinweise gesammelt: mehrere Hinweise kurz hintereinander ergeben einen Abruf je Bereich, höchstens einen je 1,5 s.
 * - Bereiche ohne Adresse bekommen nur das Ereignis `echtzeit` (Glocke).
 * - Tippt jemand im Bereich, wartet der Austausch, bis der Fokus geht; ebenso, solange `data-echtzeit-halt` gilt oder
 *   ein Formular darin ungespeicherte Eingaben der Person hat.
 * - Seitenmodus (`data-echtzeit-seite`): die Seite einmal holen, Bereiche über die id tauschen, danach
 *   `echtzeit:getauscht`; unveränderte Bereiche bleiben stehen. Gibt es die Ergebnisseite nicht mehr (404), die letzte
 *   mit denselben Filtern holen und die Adresse mitziehen, erst nach dem Austausch aller Bereiche (ist einer belegt,
 *   später und mit neu bestimmter Ersatzseite).
 * - `echtzeitKoepfe()` liefert die Kennung des Tabs für eigene `fetch`-Aufrufe.
 * - Unmittelbar vor dem Austausch noch einmal prüfen (auch mitgebrachte Teile, `hx-swap-oob`); gescheiterte Abrufe
 *   wiederholen.
 * - Das erste Abo nennt, seit wann der Stand der Seite gilt (Serverzeit); nach dem Wiederverbinden nicht.
 * - Läuft ein Abruf noch, lädt ein weiterer Hinweis danach genau einmal nach.
 * - Abbruch: Wiederverbinden mit Wartezeit, danach alle Bereiche einmal laden; ohne Anmeldung (4401) kein Versuch.
 * - Im Hintergrund kein Abruf; nach 2 Minuten zu, zurück im Vordergrund neu verbunden.
 * - `echtzeit-veraltet` zeigt „Neu laden“ einmal.
 * - Anwesenheit: erst nach dem Abo und nur mit abonniertem Raum, Lebenszeichen, im Hintergrund abgemeldet; „Gerade hier“
 *   mit den Namen anderer, nur aus dem Raum, in dem die Seite gerade ist; bearbeitete Formulare nur als Prüfsumme, der
 *   Hinweis steht im selben Formular der anderen.
 *   Formulare mit demselben Ziel unterscheiden sich über verborgene Felder und `hx-vals`.
 *
 * Ausführen mit: npm run test:echtzeit (DOM, WebSocket, Uhr und HTMX werden nachgebildet)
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
const ziel = join(build, 'echtzeit.cjs')
const htmxErsatz = join(build, 'htmx-ersatz.mjs')
mkdirSync(build, { recursive: true })
// HTMX braucht ein echtes DOM: Ersatz, der die Aufrufe an den Test weitergibt
writeFileSync(
  htmxErsatz,
  'export default { ajax: (...a) => globalThis.__htmx.ajax(...a), swap: (...a) => globalThis.__htmx.swap(...a) }\n',
)
execSync(
  `npx esbuild frontend/js/echtzeit.ts --bundle --format=cjs --platform=node --log-level=error --alias:htmx.org=./frontend/js/test/build/htmx-ersatz.mjs --outfile="${ziel}"`,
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
globalThis.setInterval = (fn, ms) => {
  const id = naechsteKennung++
  timer.push({ id, at: jetzt + ms, fn, alle: ms })
  return id
}
globalThis.clearTimeout = (id) => {
  timer = timer.filter((t) => t.id !== id)
}
globalThis.clearInterval = globalThis.clearTimeout
Date.now = () => jetzt
// Beginn des Seitenaufrufs (Uhr des Browsers), Grundlage für `seit`
const LADEZEIT = 900_000
Object.defineProperty(globalThis, 'performance', { value: { timeOrigin: LADEZEIT }, configurable: true })

/** Uhr um `ms` vorstellen und fällige Zeitgeber der Reihe nach ausführen (auch Promises dazwischen). */
async function vorspulen(ms) {
  const ende = jetzt + ms
  for (;;) {
    await new Promise((fertig) => setImmediate(fertig))
    const faellig = timer.filter((t) => t.at <= ende).sort((a, b) => a.at - b.at)[0]
    if (!faellig) break
    jetzt = faellig.at
    if (faellig.alle) faellig.at += faellig.alle
    else timer = timer.filter((t) => t !== faellig)
    faellig.fn()
  }
  jetzt = ende
  await new Promise((fertig) => setImmediate(fertig))
}

// ---- WebSocket, HTMX, Fenster -------------------------------------------------------------------------------------

class Verbindung {
  static alle = []

  constructor(url) {
    this.url = url
    this.gesendet = []
    this.geschlossen = null
    Verbindung.alle.push(this)
  }

  send(daten) {
    this.gesendet.push(JSON.parse(daten))
  }

  close(code) {
    this.geschlossen = code
  }

  // Was der Server tut
  melden(nachricht) {
    this.onmessage({ data: JSON.stringify(nachricht) })
  }

  beenden(code) {
    this.onclose?.({ code })
  }
}
globalThis.WebSocket = Verbindung

let abrufe = []
let offenerAbruf = null
let getauscht = []
globalThis.__htmx = {
  ajax: (methode, url, optionen) => {
    abrufe.push({ methode, url, swap: optionen.swap, kopf: optionen.headers, ziel: optionen.target.id })
    if (offenerAbruf) return offenerAbruf.promise
    return Promise.resolve()
  },
  swap: (ziel, html) => getauscht.push({ ziel: ziel.id, html }),
}

// Seitenmodus: Abruf der ganzen Seite, deren Bereiche der Server je Abruf neu rendert
let seitenabrufe = []
let seitenStand = 'A'
/** Abweichende Antwort des Servers je Adresse (etwa 404 für eine Ergebnisseite, die es nicht mehr gibt) */
let seitenAntwort = () => null
globalThis.fetch = async (url, optionen) => {
  seitenabrufe.push({ url, kopf: optionen.headers })
  return seitenAntwort(url) ?? { ok: true, status: 200, url, text: async () => seitenStand }
}
globalThis.DOMParser = class {
  parseFromString(stand) {
    return { getElementById: (id) => ({ outerHTML: `<section id="${id}">${stand}</section>` }) }
  }
}

function haltAbruf() {
  let fertig
  const promise = new Promise((aufloesen) => {
    fertig = aufloesen
  })
  offenerAbruf = { promise, fertig }
}

class Ziel {
  constructor() {
    this.hoerer = {}
  }

  addEventListener(art, fn) {
    if (!this.hoerer[art]) this.hoerer[art] = []
    this.hoerer[art].push(fn)
  }

  ausloesen(art, ereignis = {}) {
    for (const fn of this.hoerer[art] ?? []) fn(ereignis)
  }
}

globalThis.window = globalThis
const fenster = new Ziel()
globalThis.addEventListener = fenster.addEventListener.bind(fenster)
globalThis.location = {
  protocol: 'https:',
  host: 'app.example.org',
  href: 'https://app.example.org/work/fraktion/sitzung/',
  pathname: '/work/fraktion/sitzung/',
  reload: () => {},
}
if (typeof globalThis.CustomEvent === 'undefined') {
  globalThis.CustomEvent = class extends Event {
    constructor(art, init) {
      super(art)
      this.detail = init?.detail
    }
  }
}

// ---- Seite --------------------------------------------------------------------------------------------------------

class Bereich {
  constructor({ id, themen, url, swap }) {
    this.id = id
    this.themen = themen
    this.dataset = {}
    if (url) this.dataset.echtzeitUrl = url
    if (swap) this.dataset.echtzeitSwap = swap
    this.isConnected = true
    this.ereignisse = []
    this.kinder = []
    this.halt = false // eine umgebende Komponente setzt data-echtzeit-halt
    this.formulare = []
  }

  closest(selektor) {
    return selektor === '[data-echtzeit-halt]' && this.halt ? this : null
  }

  querySelectorAll(selektor) {
    return this.formulare.filter((form) => selektor === 'form[data-echtzeit-geaendert]' && form.geaendert)
  }

  getAttribute(name) {
    return name === 'data-echtzeit' ? this.themen : null
  }

  dispatchEvent(ereignis) {
    this.ereignisse.push(ereignis.type)
    return true
  }

  contains(element) {
    return element === this || this.kinder.includes(element)
  }

  querySelector() {
    return null
  }
}

const SITZUNG = 'fraktionssitzung.6f1c2d3e-0000-4000-8000-000000000001'

function seite() {
  const bereiche = [
    new Bereich({ id: 'fs-anwesenheit', themen: SITZUNG, url: '/teil/anwesenheit/' }),
    new Bereich({ id: 'fs-tagesordnung', themen: SITZUNG, url: '/teil/tagesordnung/', swap: 'innerHTML' }),
    new Bereich({ id: 'glocke', themen: 'ich.benachrichtigungen' }),
  ]
  const dokument = new Ziel()
  Object.assign(dokument, {
    hidden: false,
    activeElement: null,
    documentElement: { dataset: {} },
    body: new Ziel(),
    bereiche,
    angehaengt: [],
    // Anwesenheit: die Zeile (`data-echtzeit-da`), Formulare der Seite und eingesetzte Hinweise
    da: null,
    formulare: [],
    hinweise: [],
    querySelector: (selektor) => (selektor === '[data-echtzeit-da]' ? dokument.da : null),
    querySelectorAll: (selektor) => {
      if (selektor === '[data-echtzeit]') return bereiche.filter((b) => b.isConnected)
      if (selektor === 'form') return dokument.formulare
      if (selektor === 'form[data-echtzeit-geaendert]') return dokument.formulare.filter((f) => f.geaendert)
      if (selektor === '[data-echtzeit-auch]') return dokument.hinweise
      throw new Error(`Selektor im Test nicht unterstützt: ${selektor}`)
    },
    getElementById: (id) =>
      bereiche.find((b) => b.id === id && b.isConnected) ?? dokument.angehaengt.find((e) => e.id === id) ?? null,
    createElement: () => {
      const element = {
        attribute: {},
        setAttribute(name, wert) {
          this.attribute[name] = wert
        },
        append() {},
        addEventListener() {},
        remove() {
          dokument.hinweise = dokument.hinweise.filter((h) => h !== element)
          if (element.form) element.form.vorne = element.form.vorne.filter((h) => h !== element)
        },
      }
      return element
    },
  })
  dokument.body.appendChild = (element) => dokument.angehaengt.push(element)
  return dokument
}

function zuruecksetzen() {
  Verbindung.alle = []
  abrufe = []
  offenerAbruf = null
  getauscht = []
  seitenabrufe = []
  seitenStand = 'A'
  seitenAntwort = () => null
  timer = []
}

const require = createRequire(import.meta.url)
const {
  Echtzeit,
  wartezeit,
  socketUrl,
  alleThemen,
  echtzeitAbonniert,
  echtzeitKoepfe,
  installEchtzeit,
  istBeschaeftigt,
  weichtAb,
  aufzaehlen,
  formularSchluessel,
  ersatzSeiten,
  pruefsumme,
  DA_TAKT_MS,
  DA_FORMULARE_MS,
  DA_ABSTAND_MS,
} = require(ziel)

/**
 * Wartet auf echte Versprechen (Web Crypto rechnet außerhalb der nachgebildeten Uhr): bis die Bedingung gilt, höchstens
 * `grenzeMs` echte Zeit (nicht eine feste Zahl von Runden: Ein ausgelasteter Rechner liefert den Hash später).
 */
async function bisWahr(bedingung, grenzeMs = 10_000) {
  const ende = process.hrtime.bigint() + BigInt(grenzeMs) * 1_000_000n
  while (!bedingung() && process.hrtime.bigint() < ende) await new Promise((fertig) => setImmediate(fertig))
  assert.ok(bedingung(), 'Bedingung nicht eingetreten')
}

/** Zeile „Gerade hier“ für das Thema `raum` */
function daZeile(raum) {
  return {
    attribute: { 'data-echtzeit-da': raum },
    getAttribute(name) {
      return this.attribute[name] ?? null
    },
    textContent: '',
    hidden: true,
  }
}

/**
 * Formular mit Attributen; `geaendert` und abweichendes Textfeld: ungespeicherte Eingaben; `verborgen`: verborgene
 * Felder als `{ name: wert }`
 */
function formular(attribute, { geaendert = false, verborgen = {} } = {}) {
  return {
    tag: 'form',
    attribute,
    geaendert,
    vorne: [],
    elements: [
      ...Object.entries(verborgen).map(([name, value]) => ({
        tagName: 'INPUT',
        type: 'hidden',
        name,
        value,
        defaultValue: value,
      })),
      { tagName: 'INPUT', type: 'text', name: 'title', value: geaendert ? 'neu' : 'alt', defaultValue: 'alt' },
    ],
    getAttribute(name) {
      return this.attribute[name] ?? null
    },
    prepend(element) {
      element.form = this
      this.vorne.unshift(element)
    },
  }
}

const zuletzt = (ws, art) => ws.gesendet.filter((n) => n.type === art).at(-1)

/** Einfache Selektoren (`tag`, `[attr]`, `[attr="wert"]`, durch Komma getrennt) gegen ein Element aus `{tag, attribute}`. */
function passt(element, selektor) {
  return selektor
    .split(',')
    .map((teil) => teil.trim())
    .some((einfach) => {
      const treffer = einfach.match(/^([a-z]*)((?:\[[^\]]+\])*)$/)
      if (!treffer) throw new Error(`Selektor im Test nicht unterstützt: ${einfach}`)
      if (treffer[1] && treffer[1] !== element.tag) return false
      for (const [, name, wert] of treffer[2].matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)) {
        if (!(name in element.attribute)) return false
        if (wert !== undefined && element.attribute[name] !== wert) return false
      }
      return true
    })
}

/** Bereich mit diesen Kindern (für istBeschaeftigt) */
function mitKindern(...kinder) {
  return {
    closest: () => null,
    contains: () => false,
    querySelector: (selektor) => kinder.find((kind) => passt(kind, selektor)) ?? null,
    querySelectorAll: () => [],
  }
}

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

/** Verbundene Seite: Verbindung aufgebaut, Abo geschickt, Abrufe aus dem Aufbau verworfen. */
async function verbundeneSeite() {
  const dokument = seite()
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  const ws = Verbindung.alle.at(-1)
  ws.melden({ type: 'verbunden' })
  await vorspulen(5000)
  abrufe = []
  return { dokument, echtzeit, ws }
}

const anwesenheitUndTagesordnung = (liste) => liste.map((a) => a.ziel).sort()

console.log('echtzeit.ts')

await test('Hilfsfunktionen: Wartezeit gestreut, Adresse, Themen sortiert ohne Doppelte', () => {
  assert.equal(wartezeit(0, 0), 500)
  assert.equal(wartezeit(0, 0.5), 1000)
  assert.equal(wartezeit(2, 0.999), 7495)
  assert.equal(wartezeit(99, 0.5), 60_000)
  assert.equal(socketUrl({ protocol: 'https:', host: 'a.example' }), 'wss://a.example/ws/echtzeit/')
  assert.equal(socketUrl({ protocol: 'http:', host: 'localhost:8000' }), 'ws://localhost:8000/ws/echtzeit/')
  assert.deepEqual(alleThemen(seite()), [SITZUNG, 'ich.benachrichtigungen'])
})

await test('eine Verbindung, Abo mit allen Themen und dem Tab, Kopf an HTMX', async () => {
  const dokument = seite()
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  assert.equal(Verbindung.alle.length, 1)
  const ws = Verbindung.alle[0]
  assert.equal(ws.url, 'wss://app.example.org/ws/echtzeit/')

  ws.melden({ type: 'verbunden' })
  assert.deepEqual(ws.gesendet, [
    { type: 'abonnieren', themen: [SITZUNG, 'ich.benachrichtigungen'], tab: echtzeit.tab, seit: LADEZEIT - 1000 },
  ])
  assert.equal(dokument.documentElement.dataset.echtzeit, 'verbunden')

  const anfrage = { detail: { headers: {} } }
  dokument.body.ausloesen('htmx:configRequest', anfrage)
  assert.equal(anfrage.detail.headers['X-Echtzeit-Tab'], echtzeit.tab)
})

await test('Hinweise gesammelt: ein Abruf je Bereich, höchstens einer je 1,5 s', async () => {
  const { dokument, ws } = await verbundeneSeite()
  for (let i = 0; i < 3; i++) ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(100)
  assert.equal(abrufe.length, 0, 'noch nicht: Hinweise werden gesammelt')
  await vorspulen(100)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit', 'fs-tagesordnung'])
  const tagesordnung = abrufe.find((a) => a.ziel === 'fs-tagesordnung')
  assert.equal(tagesordnung.swap, 'innerHTML')
  assert.equal(tagesordnung.kopf['X-Echtzeit'], '1')
  assert.equal(abrufe.find((a) => a.ziel === 'fs-anwesenheit').swap, 'outerHTML')
  assert.ok(dokument.bereiche[0].ereignisse.includes('echtzeit'))
  assert.equal(dokument.bereiche[2].ereignisse.length, 0, 'Glocke hat ein anderes Thema')

  abrufe = []
  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(1000)
  assert.equal(abrufe.length, 0, 'Mindestabstand')
  await vorspulen(600)
  assert.equal(abrufe.length, 2)
})

await test('Bereich ohne Adresse bekommt nur das Ereignis', async () => {
  const { dokument, ws } = await verbundeneSeite()
  ws.melden({ type: 'geaendert', thema: 'ich.benachrichtigungen' })
  await vorspulen(2000)
  assert.deepEqual(dokument.bereiche[2].ereignisse, ['echtzeit'])
  assert.equal(abrufe.length, 0)
})

await test('beim Tippen im Bereich warten, nach dem Verlassen nachholen', async () => {
  const { dokument, ws } = await verbundeneSeite()
  const eingabe = { matches: () => true }
  dokument.bereiche[0].kinder.push(eingabe)
  dokument.activeElement = eingabe

  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(2000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-tagesordnung'])

  dokument.activeElement = null
  dokument.ausloesen('focusout')
  await vorspulen(2000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit', 'fs-tagesordnung'])
})

await test('solange eine Komponente anhält (Ziehen), wartet der Austausch', async () => {
  const { dokument, ws } = await verbundeneSeite()
  dokument.bereiche[0].halt = true

  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(2000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-tagesordnung'])

  dokument.bereiche[0].halt = false
  await vorspulen(3000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit', 'fs-tagesordnung'])
})

await test('ungespeicherte Eingaben im Formular: warten, bis sie gespeichert oder zurückgenommen sind', async () => {
  const { dokument, ws } = await verbundeneSeite()
  const wahl = { tagName: 'INPUT', type: 'radio', checked: true, defaultChecked: false }
  const name = { tagName: 'INPUT', type: 'text', value: 'Klausur', defaultValue: 'Klausur' }
  const form = {
    geaendert: true,
    elements: [wahl, name, { tagName: 'BUTTON', type: 'submit' }],
    removeAttribute() {
      this.geaendert = false
    },
  }
  dokument.bereiche[0].formulare.push(form)

  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(2000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-tagesordnung'], 'Auswahl noch nicht gespeichert')

  wahl.checked = false // zurückgenommen
  await vorspulen(3000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit', 'fs-tagesordnung'])
  assert.equal(form.geaendert, false, 'wieder frei')
})

await test('Eingaben merken: Speichern und ausdrückliche Such- oder Filterzeilen, keine Formulare ohne Methode', async () => {
  const { dokument } = await verbundeneSeite()
  const formular = (methode, attribute = {}) => ({
    method: methode === 'post' ? 'post' : 'get',
    gemerkt: false,
    getAttribute: (name) => (name === 'method' ? methode : null),
    hasAttribute: (name) => name in attribute,
    setAttribute() {
      this.gemerkt = true
    },
  })
  const eingabe = (form) => dokument.ausloesen('input', { isTrusted: true, target: { closest: () => form } })
  const speichern = formular('post')
  const suche = formular('GET')
  const htmx = formular(null, { 'hx-post': '/x/' })
  const ohneMethode = formular(null)
  for (const form of [speichern, suche, htmx, ohneMethode]) eingabe(form)
  assert.deepEqual(
    [speichern, suche, htmx, ohneMethode].map((form) => form.gemerkt),
    [true, true, true, false],
  )
})

await test('angenommene Themen: erst nach „abonniert“, ohne Abgelehntes, weg nach dem Trennen', async () => {
  const { dokument, ws } = await verbundeneSeite()
  assert.equal(echtzeitAbonniert(SITZUNG, dokument), false, 'vor der Antwort')
  ws.melden({ type: 'abonniert', themen: [SITZUNG], abgelehnt: ['ich.benachrichtigungen'] })
  assert.equal(echtzeitAbonniert(SITZUNG, dokument), true)
  assert.equal(echtzeitAbonniert('ich.benachrichtigungen', dokument), false, 'abgelehnt')
  ws.beenden(1006)
  assert.equal(echtzeitAbonniert(SITZUNG, dokument), false, 'getrennt')
})

await test('weichtAb: Auswahlliste ohne selected beginnt mit der ersten Option', () => {
  const option = (selected, defaultSelected = false) => ({ selected, defaultSelected })
  const liste = (optionen, multiple = false) => ({ elements: [{ tagName: 'SELECT', multiple, options: optionen }] })
  assert.equal(weichtAb(liste([option(true), option(false)])), false)
  assert.equal(weichtAb(liste([option(false), option(true)])), true)
  assert.equal(weichtAb(liste([option(false), option(true, true)])), false)
  assert.equal(weichtAb(liste([option(false), option(false)], true)), false)
  assert.equal(weichtAb(liste([option(true), option(false)], true)), true)
})

await test('seit: beim ersten Abo in Serverzeit, nach dem Wiederverbinden nicht (dann lädt alles nach)', async () => {
  const dokument = seite()
  new Echtzeit(dokument, () => 0).starten()
  const ws = Verbindung.alle[0]
  ws.melden({ type: 'verbunden', zeit: jetzt + 5000 })
  assert.equal(ws.gesendet[0].seit, LADEZEIT + 5000 - 1000, 'Uhr des Browsers 5 s hinter dem Server')

  ws.beenden(1006)
  await vorspulen(600)
  Verbindung.alle[1].melden({ type: 'verbunden', zeit: jetzt })
  assert.equal(Verbindung.alle[1].gesendet[0].seit, undefined)
})

await test('Antwort kommt, während jemand zu tippen begonnen hat: nicht austauschen, später nachholen', async () => {
  const { dokument, ws } = await verbundeneSeite()
  const anwesenheit = dokument.bereiche[0]
  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(2000)
  abrufe = []

  const eingabe = { matches: () => true }
  anwesenheit.kinder.push(eingabe)
  dokument.activeElement = eingabe
  const detail = { target: anwesenheit, shouldSwap: true, requestConfig: { headers: { 'X-Echtzeit': '1' } } }
  dokument.body.ausloesen('htmx:beforeSwap', { detail })
  assert.equal(detail.shouldSwap, false)

  dokument.activeElement = null
  await vorspulen(3500)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit'])
})

await test('Fokus per Tastatur hält den Bereich an, Fokus nach einem Mausklick nicht', () => {
  const bereich = { ...mitKindern(), contains: () => true }
  const knopf = (sichtbar) => ({
    matches: (selektor) => {
      if (selektor === ':focus-visible') return sichtbar
      return false
    },
  })
  assert.equal(istBeschaeftigt(bereich, knopf(true)), true, 'per Tastatur')
  assert.equal(istBeschaeftigt(bereich, knopf(false)), false, 'nach einem Mausklick')
  const ohneSelektor = {
    matches: (selektor) => {
      if (selektor === ':focus-visible') throw new SyntaxError('unbekannter Selektor')
      return false
    },
  }
  assert.equal(istBeschaeftigt(bereich, ohneSelektor), false, 'alter Browser ohne :focus-visible')
})

await test('offen sind nur Popups, Dialoge und Halt; Aufklapper und Links vom Server nicht', () => {
  const offen = (tag, attribute) => istBeschaeftigt(mitKindern({ tag, attribute }), null)

  assert.equal(offen('button', { 'aria-haspopup': 'menu', 'aria-expanded': 'true' }), true, 'Menü offen')
  assert.equal(offen('button', { 'aria-haspopup': 'menu', 'aria-expanded': 'false' }), false, 'Menü zu')
  assert.equal(offen('dialog', { open: '' }), true)
  assert.equal(offen('div', { 'data-echtzeit-halt': '' }), true)
  assert.equal(offen('details', { open: '', 'data-echtzeit-halt-offen': '' }), true, 'Eintragen aufgeklappt')
  assert.equal(offen('details', { 'data-echtzeit-halt-offen': '' }), false, 'Eintragen zugeklappt')
  assert.equal(offen('details', { open: '' }), false, 'gewöhnlicher Aufklapper')
  // Aufgeklappter TOP (vom Server) und Anwesenheit im Kopf (Komponente außerhalb) halten nicht an
  assert.equal(offen('a', { href: '?top=1', 'aria-expanded': 'true', 'aria-controls': 'd-1' }), false)
  assert.equal(offen('button', { 'aria-controls': 'fs-anwesenheit', 'aria-expanded': 'true' }), false)
})

await test('mitgebrachter Teil mit offenem Menü bleibt stehen; die Antwort kommt erst wieder, wenn er frei ist', async () => {
  const { dokument } = await verbundeneSeite()
  const kopf = new Bereich({ id: 'fs-kopf', themen: SITZUNG })
  kopf.halt = true
  dokument.angehaengt.push(kopf)
  const haupt = { target: dokument.bereiche[0], shouldSwap: true, requestConfig: { headers: { 'X-Echtzeit': '1' } } }
  const teil = { target: kopf, shouldSwap: true }

  dokument.body.ausloesen('htmx:beforeSwap', { detail: haupt })
  dokument.body.ausloesen('htmx:oobBeforeSwap', { detail: teil })
  assert.equal(haupt.shouldSwap, true)
  assert.equal(teil.shouldSwap, false)

  await vorspulen(10_000)
  assert.deepEqual(abrufe, [], 'kein Abruf, solange das Menü im Kopf offen ist')
  kopf.halt = false
  await vorspulen(3500)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit'])

  // Eigene Anfragen (ohne X-Echtzeit) bleiben unberührt
  await vorspulen(1000)
  const eigene = { target: kopf, shouldSwap: true }
  dokument.body.ausloesen('htmx:oobBeforeSwap', { detail: eigene })
  assert.equal(eigene.shouldSwap, true)
})

await test('gescheiterter Abruf: erneut mit wachsendem Abstand', async () => {
  const { dokument } = await verbundeneSeite()
  const fehler = { detail: { elt: dokument.bereiche[0], requestConfig: { headers: { 'X-Echtzeit': '1' } } } }

  dokument.body.ausloesen('htmx:responseError', fehler)
  await vorspulen(1500)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit'], 'nach 2 s × 0,5')

  abrufe = []
  dokument.body.ausloesen('htmx:responseError', fehler)
  await vorspulen(1500)
  assert.equal(abrufe.length, 0, 'zweiter Versuch erst nach 4 s × 0,5')
  await vorspulen(1000)
  assert.equal(abrufe.length, 1)
})

await test('Seitenmodus: einmal holen, über die id tauschen, danach echtzeit:getauscht', async () => {
  const BOARD = 'aufgaben.6f1c2d3e-0000-4000-8000-000000000002'
  const dokument = seite()
  const board = new Bereich({ id: 'aufgaben-board', themen: BOARD })
  const kopf = new Bereich({ id: 'aufgaben-kopf', themen: BOARD })
  for (const bereich of [board, kopf]) {
    bereich.dataset.echtzeitSeite = '1'
    dokument.bereiche.push(bereich)
  }
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  Verbindung.alle[0].melden({ type: 'verbunden' })
  await vorspulen(5000)
  seitenabrufe = []
  getauscht = []

  seitenStand = 'B'
  Verbindung.alle[0].melden({ type: 'geaendert', thema: BOARD })
  await vorspulen(2000)
  assert.equal(seitenabrufe.length, 1, 'ein Abruf für beide Bereiche')
  assert.equal(seitenabrufe[0].kopf['X-Echtzeit'], '1')
  assert.deepEqual(getauscht.map((t) => t.ziel).sort(), ['aufgaben-board', 'aufgaben-kopf'])
  assert.ok(board.ereignisse.includes('echtzeit:getauscht'), 'Komponenten binden danach neu (Sortable)')
  assert.equal(abrufe.length, 0, 'die Sitzungsbereiche bleiben unberührt')

  getauscht = []
  Verbindung.alle[0].melden({ type: 'geaendert', thema: BOARD })
  await vorspulen(2000)
  assert.equal(seitenabrufe.length, 2)
  assert.equal(getauscht.length, 0, 'unverändert: nichts tauschen')
})

await test('Seitenmodus: Ergebnisseite gibt es nicht mehr (404): letzte Seite mit denselben Filtern', async () => {
  assert.deepEqual(ersatzSeiten('https://app.example.org/s/?state=draft&page=2'), [
    'https://app.example.org/s/?state=draft&page=last',
    'https://app.example.org/s/?state=draft',
  ])
  assert.deepEqual(ersatzSeiten('https://app.example.org/s/?state=draft&page=last'), [
    'https://app.example.org/s/?state=draft',
  ])
  assert.deepEqual(ersatzSeiten('https://app.example.org/s/?state=draft'), [], 'ohne Seitenzahl kein Ersatz')

  const LISTE = 'gremiensitzungen.6f1c2d3e-0000-4000-8000-000000000003'
  const vorher = { ...globalThis.location }
  const alt = 'https://app.example.org/session/x/sitzungen/?state=draft&page=2'
  const ersetzt = []
  Object.assign(globalThis.location, { href: alt, pathname: '/session/x/sitzungen/' })
  globalThis.history = {
    state: null,
    replaceState: (_zustand, _titel, adresse) => {
      ersetzt.push(adresse)
      globalThis.location.href = adresse
    },
  }
  try {
    const dokument = seite()
    const liste = new Bereich({ id: 'sitzungen-liste', themen: LISTE })
    liste.dataset.echtzeitSeite = '1'
    dokument.bereiche.push(liste)
    const echtzeit = new Echtzeit(dokument, () => 0)
    echtzeit.starten()
    Verbindung.alle[0].melden({ type: 'verbunden' })
    await vorspulen(5000)
    seitenabrufe = []
    getauscht = []
    // Ein Entwurf ist inzwischen terminiert: Seite 2 der Entwürfe gibt es nicht mehr
    seitenAntwort = (url) => (url === alt ? { ok: false, status: 404, url, text: async () => '' } : null)
    seitenStand = 'B'

    Verbindung.alle[0].melden({ type: 'geaendert', thema: LISTE })
    await vorspulen(2000)
    const letzte = 'https://app.example.org/session/x/sitzungen/?state=draft&page=last'
    assert.deepEqual(
      seitenabrufe.map((a) => a.url),
      [alt, letzte],
    )
    assert.deepEqual(
      getauscht.map((t) => t.ziel),
      ['sitzungen-liste'],
      'Liste und Seitenzahlen der gültigen Seite',
    )
    assert.deepEqual(ersetzt, [letzte], 'die Adresse zieht mit, die Filter bleiben')
    assert.equal(dokument.angehaengt.length, 0, 'kein „Neu laden“')

    seitenStand = 'C'
    Verbindung.alle[0].melden({ type: 'geaendert', thema: LISTE })
    await vorspulen(2000)
    assert.equal(seitenabrufe.at(-1).url, letzte, 'der nächste Hinweis holt gleich die gültige Seite')
  } finally {
    Object.assign(globalThis.location, vorher)
    delete globalThis.history
  }
})

await test('Seitenmodus: Ersatzseite erst übernehmen, wenn alle Bereiche frei sind; dann neu bestimmen', async () => {
  const LISTE = 'gremiensitzungen.6f1c2d3e-0000-4000-8000-000000000003'
  const vorher = { ...globalThis.location }
  const alt = 'https://app.example.org/session/x/sitzungen/?state=draft&page=2'
  const letzte = 'https://app.example.org/session/x/sitzungen/?state=draft&page=last'
  const ersetzt = []
  Object.assign(globalThis.location, { href: alt, pathname: '/session/x/sitzungen/' })
  globalThis.history = {
    state: null,
    replaceState: (_zustand, _titel, adresse) => {
      ersetzt.push(adresse)
      globalThis.location.href = adresse
    },
  }
  try {
    const dokument = seite()
    const kopf = new Bereich({ id: 'sitzungen-kopf', themen: LISTE })
    const liste = new Bereich({ id: 'sitzungen-liste', themen: LISTE })
    for (const bereich of [kopf, liste]) {
      bereich.dataset.echtzeitSeite = '1'
      dokument.bereiche.push(bereich)
    }
    const echtzeit = new Echtzeit(dokument, () => 0)
    echtzeit.starten()
    Verbindung.alle[0].melden({ type: 'verbunden' })
    await vorspulen(5000)
    seitenabrufe = []
    getauscht = []
    seitenAntwort = (url) => (url === alt ? { ok: false, status: 404, url, text: async () => '' } : null)
    seitenStand = 'B'

    // In der Liste wird gerade gefiltert: Der Kopf allein holt die Ersatzseite, tauscht aber nicht
    liste.halt = true
    Verbindung.alle[0].melden({ type: 'geaendert', thema: LISTE })
    await vorspulen(2000)
    assert.deepEqual(
      seitenabrufe.map((a) => a.url),
      [alt, letzte],
    )
    assert.deepEqual(getauscht, [], 'nichts tauschen, solange die Liste belegt ist')
    assert.deepEqual(ersetzt, [], 'die Adresse bleibt bei der sichtbaren Liste')
    assert.equal(globalThis.location.href, alt)

    await vorspulen(10_000)
    assert.equal(seitenabrufe.length, 2, 'kein Abruf, solange die Liste belegt ist')

    // Die Liste ist frei: Der nächste Versuch bestimmt die Ersatzseite neu und tauscht beide mit der Adresse
    liste.halt = false
    seitenStand = 'C'
    await vorspulen(4000)
    assert.deepEqual(
      seitenabrufe.map((a) => a.url),
      [alt, letzte, alt, letzte],
    )
    assert.deepEqual(getauscht.map((t) => t.ziel).sort(), ['sitzungen-kopf', 'sitzungen-liste'])
    assert.ok(getauscht.every((t) => t.html.includes('C')), 'beide aus der neuen Antwort')
    assert.deepEqual(ersetzt, [letzte])
  } finally {
    Object.assign(globalThis.location, vorher)
    delete globalThis.history
  }
})

await test('läuft ein Abruf noch, lädt ein weiterer Hinweis danach genau einmal', async () => {
  const { ws } = await verbundeneSeite()
  haltAbruf()
  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(2000)
  assert.equal(abrufe.length, 2)
  ws.melden({ type: 'geaendert', thema: SITZUNG })
  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(2000)
  assert.equal(abrufe.length, 2, 'nicht parallel')
  const { fertig } = offenerAbruf
  offenerAbruf = null
  fertig()
  await vorspulen(2000)
  assert.equal(abrufe.length, 4)
})

await test('Abbruch: neu verbinden mit Wartezeit und alles einmal laden; 4401 ohne neuen Versuch', async () => {
  const { dokument, ws } = await verbundeneSeite()
  ws.beenden(1006)
  assert.equal(dokument.documentElement.dataset.echtzeit, undefined)
  await vorspulen(499)
  assert.equal(Verbindung.alle.length, 1)
  await vorspulen(1)
  assert.equal(Verbindung.alle.length, 2)

  const neu = Verbindung.alle[1]
  neu.melden({ type: 'verbunden' })
  await vorspulen(5000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit', 'fs-tagesordnung'])
  assert.ok(dokument.bereiche[2].ereignisse.includes('echtzeit'), 'auch die Glocke holt nach')

  neu.beenden(4401)
  await vorspulen(600_000)
  assert.equal(Verbindung.alle.length, 2)
})

await test('im Hintergrund kein Abruf, nach 2 Minuten zu, im Vordergrund wieder da', async () => {
  const { dokument, ws } = await verbundeneSeite()
  dokument.hidden = true
  dokument.ausloesen('visibilitychange')
  ws.melden({ type: 'geaendert', thema: SITZUNG })
  await vorspulen(60_000)
  assert.equal(abrufe.length, 0)
  assert.equal(ws.geschlossen, null)
  await vorspulen(60_000)
  assert.equal(ws.geschlossen, 1000)

  dokument.hidden = false
  dokument.ausloesen('visibilitychange')
  assert.equal(Verbindung.alle.length, 2)
  Verbindung.alle[1].melden({ type: 'verbunden' })
  await vorspulen(5000)
  assert.deepEqual(anwesenheitUndTagesordnung(abrufe), ['fs-anwesenheit', 'fs-tagesordnung'])
})

await test('ohne Live-Bereiche keine Verbindung', () => {
  const dokument = seite()
  for (const bereich of dokument.bereiche) bereich.isConnected = false
  new Echtzeit(dokument, () => 0).starten()
  assert.equal(Verbindung.alle.length, 0)
})

await test('veraltete Seite: „Neu laden“ genau einmal', async () => {
  const { dokument } = await verbundeneSeite()
  dokument.body.ausloesen('echtzeit-veraltet')
  dokument.body.ausloesen('echtzeit-veraltet')
  assert.equal(dokument.angehaengt.length, 1)
  assert.equal(dokument.angehaengt[0].id, 'echtzeit-veraltet')
})

await test('echtzeitKoepfe: leer ohne Verbindung, sonst die Kennung des Tabs', () => {
  assert.deepEqual(echtzeitKoepfe(), {})
  globalThis.document = seite()
  const echtzeit = installEchtzeit()
  assert.deepEqual(echtzeitKoepfe(), { 'X-Echtzeit-Tab': echtzeit.tab })
})

await test('Anwesenheit: Hilfsfunktionen (Namen, Schlüssel eines Formulars, Prüfsumme)', async () => {
  assert.equal(aufzaehlen([]), '')
  assert.equal(aufzaehlen(['Anna']), 'Anna')
  assert.equal(aufzaehlen(['Anna', 'Ben']), 'Anna und Ben')
  assert.equal(aufzaehlen(['Anna', 'Ben', 'Cem', 'Dana']), 'Anna, Ben, Cem und Dana')
  assert.equal(aufzaehlen(['Anna', 'Ben', 'Cem', 'Dana', 'Eda']), 'Anna, Ben, Cem und 2 weitere')
  const schluessel = (attribute) => formularSchluessel(formular(attribute))
  assert.equal(schluessel({ id: 'angaben', action: '/x/' }), 'id=angaben')
  assert.equal(schluessel({ 'data-echtzeit-formular': 'rueckmeldung', id: 'r-1' }), 'data-echtzeit-formular=rueckmeldung')
  assert.equal(schluessel({ 'hx-post': '/top/1/' }), 'hx-post=/top/1/')
  assert.equal(schluessel({ action: ' ' }), '', 'ohne Ziel kein Schlüssel')
  const summe = await pruefsumme(SITZUNG, 'id=angaben')
  assert.match(summe, /^[0-9a-f]{16}$/)
  assert.equal(await pruefsumme(SITZUNG, 'id=angaben'), summe)
  assert.notEqual(await pruefsumme('vorlage.6f1c2d3e-0000-4000-8000-000000000009', 'id=angaben'), summe)
})

await test('Anwesenheit: Formulare mit demselben Ziel unterscheiden sich über verborgene Felder und hx-vals', () => {
  const ziel = '/work/fraktion/sitzungen/1/aktion/'
  const oeffentlich = formular({ 'hx-post': ziel }, { verborgen: { action: 'add_item', visibility: 'public' } })
  const intern = formular({ 'hx-post': ziel }, { verborgen: { action: 'add_item', visibility: 'internal' } })
  const schluessel = formularSchluessel(oeffentlich)
  assert.equal(schluessel, `hx-post=${ziel}|action=add_item&visibility=public`)
  assert.notEqual(formularSchluessel(intern), schluessel, 'öffentlicher und nichtöffentlicher TOP verschieden')
  // Je Seitenaufruf andere Werte zählen nicht: In zwei Browsern bleibt der Schlüssel gleich
  const andererBrowser = formular(
    { 'hx-post': ziel },
    {
      verborgen: {
        visibility: 'public',
        action: 'add_item',
        csrfmiddlewaretoken: 'b',
        idempotency_key: '2',
        geladen_vote_result: 'x',
      },
    },
  )
  assert.equal(formularSchluessel(andererBrowser), schluessel)
  // hx-vals statt verborgener Felder (Panels der Fraktionssitzung)
  const notiz = formular({ 'hx-post': ziel, 'hx-vals': '{"action": "update"}' })
  const beschluss = formular({ 'hx-post': ziel, 'hx-vals': '{"action": "record_decision"}' })
  assert.equal(formularSchluessel(notiz), `hx-post=${ziel}|hx-vals={"action": "update"}`)
  assert.notEqual(formularSchluessel(beschluss), formularSchluessel(notiz))
  // Ein fester Schlüssel geht vor (stabil, auch wenn sich die Felder ändern)
  const fest = formular(
    { 'data-echtzeit-formular': 'top-neu-oeffentlich', 'hx-post': ziel },
    { verborgen: { action: 'add_item' } },
  )
  assert.equal(formularSchluessel(fest), 'data-echtzeit-formular=top-neu-oeffentlich')
})

await test('Anwesenheit: nach dem Abo melden, Lebenszeichen, „Gerade hier“, im Hintergrund abmelden', async () => {
  const dokument = seite()
  const zeile = daZeile(SITZUNG)
  dokument.da = zeile
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  const ws = Verbindung.alle[0]
  ws.melden({ type: 'verbunden' })
  await vorspulen(10)
  assert.equal(zuletzt(ws, 'da'), undefined, 'erst nach dem Abo')

  ws.melden({ type: 'abonniert', themen: [SITZUNG, 'ich.benachrichtigungen'], abgelehnt: [] })
  await bisWahr(() => zuletzt(ws, 'da'))
  assert.deepEqual(zuletzt(ws, 'da'), { type: 'da', raum: SITZUNG, bearbeitet: [] })
  const vorher = ws.gesendet.length
  ws.melden({ type: 'abonniert', themen: [SITZUNG, 'ich.benachrichtigungen'], abgelehnt: [] })
  await vorspulen(10)
  assert.equal(ws.gesendet.length, vorher, 'unverändert: nichts doppelt')
  await vorspulen(DA_TAKT_MS)
  assert.equal(ws.gesendet.length, vorher + 1, 'Lebenszeichen')

  ws.melden({
    type: 'anwesend',
    raum: SITZUNG,
    personen: [
      { name: 'Anna Beispiel', bearbeitet: [] },
      { name: 'Ben Muster', bearbeitet: [] },
    ],
  })
  await bisWahr(() => !zeile.hidden)
  assert.equal(zeile.textContent, 'Gerade hier: Anna Beispiel und Ben Muster')

  await vorspulen(DA_ABSTAND_MS)
  dokument.hidden = true
  dokument.ausloesen('visibilitychange')
  await bisWahr(() => zuletzt(ws, 'da').raum === null)
  assert.deepEqual(zuletzt(ws, 'da'), { type: 'da', raum: null, bearbeitet: [] })
  assert.equal(zeile.hidden, true, 'im Hintergrund nicht „gerade hier“')

  ws.melden({ type: 'anwesend', raum: SITZUNG, personen: [{ name: 'Anna Beispiel', bearbeitet: [] }] })
  ws.beenden(1006)
  await vorspulen(10)
  assert.equal(zeile.hidden, true, 'ohne Verbindung niemand')
})

await test('Anwesenheit: nach einem Raumwechsel nicht die Namen des alten Raums zeigen', async () => {
  const VORLAGE = 'vorlage.6f1c2d3e-0000-4000-8000-000000000009'
  const dokument = seite()
  const zeile = daZeile(SITZUNG)
  dokument.da = zeile
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  const ws = Verbindung.alle[0]
  ws.melden({ type: 'verbunden' })
  ws.melden({ type: 'abonniert', themen: [SITZUNG, 'ich.benachrichtigungen'], abgelehnt: [] })
  ws.melden({ type: 'anwesend', raum: SITZUNG, personen: [{ name: 'Anna Beispiel', bearbeitet: [] }] })
  await bisWahr(() => !zeile.hidden)
  assert.equal(zeile.textContent, 'Gerade hier: Anna Beispiel')

  // Die Seite wechselt in einen anderen Raum (etwa per HTMX auf eine Vorlage), die Liste des alten ist noch da
  dokument.bereiche.push(new Bereich({ id: 'vorlage', themen: VORLAGE }))
  zeile.attribute['data-echtzeit-da'] = VORLAGE
  echtzeit.pruefen()
  await bisWahr(() => zeile.hidden)
  assert.equal(zeile.textContent, '', 'die Namen des alten Raums verschwinden sofort')

  // Eine verspätete Liste des alten Raums zeigt nichts; die des neuen schon
  ws.melden({ type: 'anwesend', raum: SITZUNG, personen: [{ name: 'Anna Beispiel', bearbeitet: [] }] })
  await vorspulen(10)
  assert.equal(zeile.hidden, true)
  ws.melden({ type: 'anwesend', raum: VORLAGE, personen: [{ name: 'Cem Neu', bearbeitet: [] }] })
  await bisWahr(() => !zeile.hidden)
  assert.equal(zeile.textContent, 'Gerade hier: Cem Neu')
})

await test('Anwesenheit: ohne abonnierten Raum nichts melden', async () => {
  const dokument = seite()
  dokument.da = daZeile('vorlage.6f1c2d3e-0000-4000-8000-000000000009')
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  const ws = Verbindung.alle[0]
  ws.melden({ type: 'verbunden' })
  ws.melden({ type: 'abonniert', themen: [SITZUNG], abgelehnt: [] })
  await vorspulen(DA_TAKT_MS + 10)
  assert.equal(zuletzt(ws, 'da'), undefined, 'das Thema der Zeile steht nicht in den Bereichen der Seite')
})

await test('Anwesenheit: bearbeitete Formulare als Prüfsumme, Hinweis im selben Formular der anderen', async () => {
  const dokument = seite()
  dokument.da = daZeile(SITZUNG)
  const angaben = formular({ id: 'angaben' })
  const anderes = formular({ id: 'ruecklauf' })
  const ohneZiel = formular({})
  dokument.formulare.push(angaben, anderes, ohneZiel)
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  const ws = Verbindung.alle[0]
  ws.melden({ type: 'verbunden' })
  ws.melden({ type: 'abonniert', themen: [SITZUNG, 'ich.benachrichtigungen'], abgelehnt: [] })
  await bisWahr(() => zuletzt(ws, 'da'))
  await vorspulen(DA_ABSTAND_MS)

  // Die Person tippt in „angaben“ und im Formular ohne Ziel
  for (const form of [angaben, ohneZiel]) {
    form.geaendert = true
    form.elements[0].value = 'neu'
  }
  dokument.ausloesen('input', {
    isTrusted: true,
    target: { closest: () => ({ method: 'post', setAttribute() {}, hasAttribute: () => false, getAttribute: () => null }) },
  })
  const summe = await pruefsumme(SITZUNG, 'id=angaben')
  await vorspulen(DA_FORMULARE_MS)
  await bisWahr(() => zuletzt(ws, 'da').bearbeitet.length)
  assert.deepEqual(zuletzt(ws, 'da'), { type: 'da', raum: SITZUNG, bearbeitet: [summe] }, 'nur als Prüfsumme')
  assert.ok(!JSON.stringify(ws.gesendet).includes('angaben'), 'der Schlüssel geht nicht hinaus')

  ws.melden({ type: 'anwesend', raum: SITZUNG, personen: [{ name: 'Anna Beispiel', bearbeitet: [summe] }] })
  await bisWahr(() => angaben.vorne.length === 1)
  assert.equal(angaben.vorne[0].textContent, 'Anna Beispiel bearbeitet das gerade auch.')
  assert.equal(angaben.vorne[0].attribute.role, 'status')
  assert.equal(anderes.vorne.length, 0)

  dokument.hinweise = [...angaben.vorne]
  ws.melden({
    type: 'anwesend',
    raum: SITZUNG,
    personen: [
      { name: 'Anna Beispiel', bearbeitet: [summe] },
      { name: 'Ben Muster', bearbeitet: [summe] },
    ],
  })
  await bisWahr(() => angaben.vorne.length === 1 && angaben.vorne[0].textContent.includes('Ben'))
  assert.equal(angaben.vorne[0].textContent, 'Anna Beispiel und Ben Muster bearbeiten das gerade auch.')

  dokument.hinweise = [...angaben.vorne]
  ws.melden({ type: 'anwesend', raum: SITZUNG, personen: [] })
  await bisWahr(() => angaben.vorne.length === 0)
  assert.equal(dokument.da.hidden, true)
})

await test('Anwesenheit: schnelles Wechseln der Fenster bleibt unter der Grenze des Servers', async () => {
  const dokument = seite()
  dokument.da = daZeile(SITZUNG)
  const echtzeit = new Echtzeit(dokument, () => 0)
  echtzeit.starten()
  const ws = Verbindung.alle[0]
  ws.melden({ type: 'verbunden' })
  ws.melden({ type: 'abonniert', themen: [SITZUNG], abgelehnt: [] })
  await bisWahr(() => zuletzt(ws, 'da'))
  const meldungen = () => ws.gesendet.filter((n) => n.type === 'da').length
  const vorher = meldungen()

  // 40 Wechsel in 20 Sekunden (ohne Drossel 40 Meldungen, der Server schlösse nach 30 je Minute)
  for (let i = 0; i < 40; i++) {
    dokument.hidden = !dokument.hidden
    dokument.ausloesen('visibilitychange')
    await vorspulen(500)
  }
  assert.ok(meldungen() - vorher <= Math.ceil(20_000 / DA_ABSTAND_MS) + 1, `zu viele: ${meldungen() - vorher}`)

  // Am Ende stimmt der Stand: wieder im Vordergrund, also im Raum
  await vorspulen(DA_ABSTAND_MS)
  await bisWahr(() => zuletzt(ws, 'da').raum === SITZUNG)
  assert.equal(dokument.hidden, false)
})

console.log(`\n${bestanden} bestanden, ${gescheitert} gescheitert`)
if (gescheitert) process.exit(1)
