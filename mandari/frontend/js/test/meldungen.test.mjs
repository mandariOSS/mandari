/**
 * Tests für die Meldungen unten rechts (`frontend/js/alpine/toast.ts`) und die Hinweise auf neue Benachrichtigungen
 * (`static/js/notifications.js`): Jede Meldung steht einmal da und lässt sich schließen.
 *
 * - Die neueste steht vorn, nur ihre Zeit läuft; Fehler bleiben bis zum Schließen.
 * - Dieselbe Meldung noch einmal ergibt keine zweite, höchstens vier stehen gleichzeitig (Fehler zählen nicht mit).
 * - Unter dem Zeiger, mit Tastaturfokus und im verdeckten Reiter steht die Zeit still.
 * - Eine aus dem Verlauf zurückgeholte Seite zeigt ihre Meldungen nicht noch einmal.
 * - Eine Benachrichtigung wird in einem Browser einmal eingeblendet, nicht bei jedem Seitenaufruf.
 * - Eine Ankündigung auf Start steht einmal je Browser da, geht von selbst und gilt erst dann als gesehen, wenn sie vorn steht.
 *
 * Ausführen mit: npm run test:meldungen
 * (baut toast.ts via esbuild nach CJS, notifications.js läuft in einem eigenen Kontext)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const ziel = join(here, 'build', 'toast.cjs')
execSync(`npx esbuild frontend/js/alpine/toast.ts --bundle --format=cjs --platform=node --outfile="${ziel}"`, {
  cwd: projectRoot,
  stdio: 'inherit',
})

// ---------- Umgebung: Uhr von Hand, Fenster und Dokument als Attrappen ----------

let jetzt = 0
let naechsteFrist = 1
const fristen = new Map()
const uhr = {
  setTimeout(fn, dauer = 0) {
    const id = naechsteFrist++
    fristen.set(id, { fn, wann: jetzt + dauer })
    return id
  },
  clearTimeout(id) {
    fristen.delete(id)
  },
  /** Zeit vorstellen und fällige Fristen in ihrer Reihenfolge auslösen */
  vor(ms) {
    const ende = jetzt + ms
    for (;;) {
      const faellig = [...fristen].filter(([, f]) => f.wann <= ende).sort((a, b) => a[1].wann - b[1].wann)[0]
      if (!faellig) break
      fristen.delete(faellig[0])
      jetzt = faellig[1].wann
      faellig[1].fn()
    }
    jetzt = ende
  },
}

const HERKUNFT = 'https://mandari.example'
let serverMeldungen = null
let ankuendigungDaten = null
/** Lauscher am Dokument, etwa für den Wechsel des Reiters */
let dokumentLauscher = {}
let seitenMarke

globalThis.window = globalThis
globalThis.setTimeout = uhr.setTimeout
globalThis.clearTimeout = uhr.clearTimeout
globalThis.innerHeight = 800
globalThis.location = { origin: HERKUNFT }
globalThis.addEventListener = () => {}
Object.defineProperty(globalThis, 'performance', { value: { now: () => jetzt }, configurable: true })
/** Anfragen, die eine Meldung auslöst (Ankündigung gelesen) */
const anfragen = []
globalThis.fetch = async (adresse, angaben) => void anfragen.push([adresse, angaben.method, angaben.keepalive])
/** Ereignisse, die die Anzeige am Fenster auslöst */
const fensterEreignisse = []
globalThis.dispatchEvent = (ereignis) => {
  fensterEreignisse.push(ereignis.type)
  return true
}
globalThis.document = {
  body: { addEventListener() {} },
  documentElement: { dataset: {} },
  visibilityState: 'visible',
  cookie: '',
  addEventListener(name, fn) {
    dokumentLauscher[name] = fn
  },
  querySelector: () => null,
  querySelectorAll: () => [],
  getElementById: (id) =>
    id === 'django-messages' ? serverMeldungen : id === 'ankuendigung-meldung' ? ankuendigungDaten : null,
}

function speicher() {
  const werte = new Map()
  return {
    werte,
    getItem: (schluessel) => (werte.has(schluessel) ? werte.get(schluessel) : null),
    setItem: (schluessel, wert) => void werte.set(schluessel, String(wert)),
  }
}
globalThis.sessionStorage = speicher()
globalThis.localStorage = speicher()

const require = createRequire(import.meta.url)
const {
  toastManager,
  gleicheMeldung,
  sichererLink,
  schonGezeigt,
  anzeigedauer,
  ANKUENDIGUNG_GESEHEN_MS,
  ANKUENDIGUNG_MS,
  BLEIBT,
  MAX_SICHTBAR,
} = require(ziel)

/** Komponente wie von Alpine eingesetzt; `fokusDarin` steht für Tastaturfokus in den Meldungen */
function anzeige() {
  dokumentLauscher = {}
  const k = toastManager()
  k.fokusDarin = false
  // Alpine ruft das nach dem Aufbau der Komponente auf; hier sofort
  k.$nextTick = (fn) => fn()
  k.$root = {
    style: {},
    dataset: seitenMarke === undefined ? {} : { marke: seitenMarke },
    matches: (auswahl) => auswahl === ':focus-within' && k.fokusDarin,
    contains: (element) => element?.inMeldung === true,
    querySelector: () => null,
  }
  return k
}

const zeiger = (k, darauf, pointerType = 'mouse') => k.zeigerWechsel({ pointerType }, darauf)
const fokus = (k, darin) => {
  k.fokusDarin = darin
  k.fokusPruefen()
}
/** Ein Klick; `ziel` ist, was `closest` liefert (ein Knopf oder Link) */
const klick = (ziel = null) => ({ target: { closest: () => ziel, matches: () => false } })

const sichtbar = (k) => k.toasts.filter((t) => t.visible).map((t) => t.message)

let passed = 0
let failed = 0

function test(name, fn) {
  try {
    fn()
    passed++
    console.log(`  OK   ${name}`)
  } catch (err) {
    failed++
    console.error(`  FAIL ${name}`)
    console.error(`       ${err.stack || err.message}`)
  }
}

// ---------- Anzeige ----------

test('Eine Meldung verschwindet nach fünf Sekunden von selbst', () => {
  const k = anzeige()
  k.addToast('Gespeichert.', 'success')
  uhr.vor(4900)
  assert.deepEqual(sichtbar(k), ['Gespeichert.'])
  uhr.vor(200)
  assert.deepEqual(sichtbar(k), [])
  uhr.vor(400)
  assert.equal(k.toasts.length, 0)
})

test('Schließen entfernt die Meldung sofort, die übrigen bleiben', () => {
  const k = anzeige()
  k.addToast('Eins', 'info')
  k.addToast('Zwei', 'info')
  k.removeToast(k.toasts[0].id)
  assert.deepEqual(sichtbar(k), ['Zwei'])
  uhr.vor(400)
  assert.deepEqual(
    k.toasts.map((t) => t.message),
    ['Zwei'],
  )
  uhr.vor(6000)
})

test('Dieselbe Meldung noch einmal ergibt keine zweite: Sie rückt nach vorn, zählt mit und beginnt neu', () => {
  const k = anzeige()
  k.addToast('Kalender wird abgeglichen.', 'info')
  uhr.vor(3000)
  k.addToast('Aufgabe erstellt.', 'success')
  k.addToast('Kalender wird abgeglichen.', 'info')
  assert.deepEqual(sichtbar(k), ['Aufgabe erstellt.', 'Kalender wird abgeglichen.'])
  assert.deepEqual([k.reihe[0].anzahl, k.reihe[0].lauf], [2, 1])
  uhr.vor(4900)
  assert.deepEqual(sichtbar(k), ['Aufgabe erstellt.', 'Kalender wird abgeglichen.'], 'Frist beginnt neu')
  uhr.vor(200)
  assert.deepEqual(sichtbar(k), ['Aufgabe erstellt.'])
  uhr.vor(6000)
})

test('Fehler bleiben, bis jemand sie schließt', () => {
  const k = anzeige()
  k.addToast('Fehler beim Speichern.', 'error')
  k.addToast('Der Server hat einen Fehler gemeldet.', 'danger')
  uhr.vor(10 * 60 * 1000)
  assert.deepEqual(sichtbar(k), ['Fehler beim Speichern.', 'Der Server hat einen Fehler gemeldet.'])
  assert.equal(k.toasts[0].dauer, BLEIBT)
  k.schliessen(k.toasts[0], klick())
  assert.deepEqual(sichtbar(k), ['Der Server hat einen Fehler gemeldet.'])
  k.alleSchliessen()
  uhr.vor(400)
  assert.equal(k.toasts.length, 0)
})

test('Nur die vorderste Meldung läuft ab, verdeckte warten', () => {
  const k = anzeige()
  k.addToast('Eins', 'info')
  uhr.vor(2000)
  k.addToast('Zwei', 'info')
  assert.deepEqual([k.laeuft(k.toasts[0].id), k.laeuft(k.toasts[1].id)], [false, true])
  uhr.vor(5100)
  assert.deepEqual(sichtbar(k), ['Eins'], 'Zwei ist gegangen, Eins war so lange verdeckt')
  uhr.vor(2800)
  assert.deepEqual(sichtbar(k), ['Eins'], 'von fünf Sekunden waren zwei vorbei')
  uhr.vor(200)
  assert.deepEqual(sichtbar(k), [])
  uhr.vor(400)
})

test('Hinter einem Fehler geht nichts ungesehen, vor ihm läuft die Zeit', () => {
  const k = anzeige()
  k.addToast('Gespeichert.', 'success')
  k.addToast('Fehler beim Hochladen.', 'error')
  uhr.vor(60000)
  assert.deepEqual(sichtbar(k), ['Gespeichert.', 'Fehler beim Hochladen.'])
  k.addToast('Link kopiert', 'success')
  uhr.vor(5100)
  assert.deepEqual(sichtbar(k), ['Gespeichert.', 'Fehler beim Hochladen.'])
  k.removeToast(k.reihe[0].id)
  uhr.vor(5100)
  assert.deepEqual(sichtbar(k), [])
  uhr.vor(400)
})

test('Ein erledigter Zustand nimmt seine Meldung zurück und sagt es', () => {
  const k = anzeige()
  k.addToast('Keine Verbindung zum Server.', 'error', { kennung: 'verbindung' })
  k.addToast('Fehler beim Hochladen.', 'error')
  k.zustandErledigt({ kennung: 'verbindung', message: 'Die Verbindung steht wieder.' })
  assert.deepEqual(sichtbar(k), ['Fehler beim Hochladen.', 'Die Verbindung steht wieder.'])
  k.zustandErledigt({ kennung: 'verbindung', message: 'Die Verbindung steht wieder.' })
  k.zustandErledigt({ message: 'Ohne Kennung' })
  assert.equal(sichtbar(k).length, 2, 'ohne offene Meldung nichts')
  k.alleSchliessen()
  uhr.vor(400)
})

test('Gleicher Text mit anderer Art oder anderer Überschrift ist eine eigene Meldung', () => {
  const k = anzeige()
  k.addToast('Aufgabe geändert', 'info')
  k.addToast('Aufgabe geändert', 'error')
  k.addToast('Aufgabe geändert', 'info', { titel: 'Haushalt 2027' })
  assert.equal(k.toasts.length, 3)
  k.alleSchliessen()
  uhr.vor(400)
})

test('Eine geschlossene Meldung darf wiederkommen, wenn sie erneut ausgelöst wird', () => {
  const k = anzeige()
  k.addToast('Link kopiert', 'success')
  k.removeToast(k.toasts[0].id)
  k.addToast('Link kopiert', 'success')
  assert.deepEqual(sichtbar(k), ['Link kopiert'])
  uhr.vor(6000)
})

test('Höchstens vier Meldungen gleichzeitig, die älteste weicht', () => {
  const k = anzeige()
  for (let i = 1; i <= MAX_SICHTBAR + 2; i++) k.addToast(`Meldung ${i}`, 'info')
  assert.deepEqual(sichtbar(k), ['Meldung 3', 'Meldung 4', 'Meldung 5', 'Meldung 6'])
  k.alleSchliessen()
  uhr.vor(400)
})

test('Fehler zählen dabei nicht mit und weichen nie', () => {
  const k = anzeige()
  for (let i = 1; i <= MAX_SICHTBAR + 1; i++) k.addToast(`Fehler ${i}`, 'error')
  for (let i = 1; i <= MAX_SICHTBAR + 1; i++) k.addToast(`Meldung ${i}`, 'info')
  assert.equal(sichtbar(k).filter((m) => m.startsWith('Fehler')).length, MAX_SICHTBAR + 1)
  assert.equal(sichtbar(k).filter((m) => m.startsWith('Meldung')).length, MAX_SICHTBAR)
  k.alleSchliessen()
  uhr.vor(400)
})

test('Unter dem Zeiger steht die Zeit, danach läuft der Rest', () => {
  const k = anzeige()
  k.addToast('Beschluss erfasst', 'success')
  uhr.vor(3000)
  zeiger(k, true)
  assert.equal(k.offen, true)
  uhr.vor(20000)
  assert.deepEqual(sichtbar(k), ['Beschluss erfasst'])
  zeiger(k, false)
  uhr.vor(1900)
  assert.deepEqual(sichtbar(k), ['Beschluss erfasst'])
  uhr.vor(200)
  assert.deepEqual(sichtbar(k), [])
  uhr.vor(400)
})

test('Mit Tastaturfokus in der Meldung bleibt sie stehen', () => {
  const k = anzeige()
  k.addToast('Neue Benachrichtigung', 'info', { link: '/work/fraktion/notifications/' })
  fokus(k, true)
  uhr.vor(20000)
  assert.deepEqual(sichtbar(k), ['Neue Benachrichtigung'])
  fokus(k, false)
  uhr.vor(5100)
  assert.deepEqual(sichtbar(k), [])
  uhr.vor(400)
})

test('Im verdeckten Reiter steht die Zeit still', () => {
  const k = anzeige()
  seiteMit([], undefined)
  k.init()
  k.addToast('Gespeichert.', 'success')
  document.visibilityState = 'hidden'
  dokumentLauscher.visibilitychange()
  uhr.vor(60000)
  assert.deepEqual(sichtbar(k), ['Gespeichert.'])
  document.visibilityState = 'visible'
  dokumentLauscher.visibilitychange()
  uhr.vor(5100)
  assert.deepEqual(sichtbar(k), [])
  uhr.vor(400)
})

test('Am Touch-Gerät öffnet ein Tipp den Stapel und einer daneben schließt ihn; der Zeiger zählt nicht', () => {
  const k = anzeige()
  seiteMit([], undefined)
  k.init()
  k.addToast('Eins', 'info')
  k.addToast('Zwei', 'info')
  zeiger(k, true, 'touch')
  assert.equal(k.offen, false)
  k.tippen(klick({}))
  assert.equal(k.offen, false, 'ein Tipp auf Link oder Knopf öffnet nicht')
  k.tippen(klick())
  assert.equal(k.offen, true)
  uhr.vor(20000)
  assert.deepEqual(sichtbar(k), ['Eins', 'Zwei'])
  dokumentLauscher.pointerdown({ target: { inMeldung: true } })
  assert.equal(k.offen, true)
  dokumentLauscher.pointerdown({ target: {} })
  assert.equal(k.offen, false)
  k.alleSchliessen()
  uhr.vor(400)
})

test('Wischen schließt eine Meldung, ein kurzer Ruck nicht; mit der Maus gilt es nicht', () => {
  const k = anzeige()
  k.addToast('Eins', 'error')
  const id = k.toasts[0].id
  const wisch = (weg, pointerType = 'touch') => {
    k.greifen({ pointerType, clientX: 100, clientY: 0 }, id)
    k.ziehen({ clientX: 100 + weg })
    k.lage(k.toasts[0])
    k.loslassen()
  }
  wisch(200, 'mouse')
  wisch(40)
  assert.deepEqual(sichtbar(k), ['Eins'])
  assert.equal(k.lage(k.toasts[0])['--zug'], '0px')
  wisch(-90)
  assert.deepEqual(sichtbar(k), [])
  assert.equal(k.lage(k.toasts[0])['--zug'], '-270px', 'sie geht in der Richtung des Wischens')
  uhr.vor(400)
})

test('Schließen unter dem Zeiger hält spätere Meldungen nicht dauerhaft fest', () => {
  const k = anzeige()
  k.addToast('Eins', 'info')
  zeiger(k, true)
  k.removeToast(k.toasts[0].id)
  k.addToast('Zwei', 'info')
  uhr.vor(5100)
  assert.deepEqual(sichtbar(k), [])
  uhr.vor(400)
})

test('Lage im Stapel: geschlossen schauen zwei hinter der vordersten hervor, offen stehen alle untereinander', () => {
  const k = anzeige()
  for (let i = 1; i <= 4; i++) k.addToast(`Meldung ${i}`, 'info')
  k.toasts.forEach((t, i) => {
    k.hoehen[t.id] = 50 + i * 10
  })
  const [erste, zweite, dritte, vierte] = k.toasts
  assert.deepEqual([vierte, dritte, zweite, erste].map((t) => k.platz(t)), ['vorn', 'hinten', 'hinten', 'verborgen'])
  assert.deepEqual([k.lage(vierte)['--weg'], k.lage(dritte)['--weg'], k.lage(zweite)['--weg']], ['0px', '10px', '20px'])
  assert.equal(k.lage(zweite)['--hoehe'], '80px', 'so hoch wie die vorderste')
  assert.equal(k.stapelhoehe(), '100px')
  zeiger(k, true)
  assert.ok([erste, zweite, dritte, vierte].every((t) => k.platz(t) === 'vorn'))
  assert.deepEqual([k.lage(vierte)['--weg'], k.lage(dritte)['--weg'], k.lage(zweite)['--weg']], ['0px', '88px', '166px'])
  assert.equal(k.lage(zweite)['--hoehe'], '60px')
  assert.equal(k.stapelhoehe(), `${80 + 70 + 60 + 50 + 3 * 8}px`)
  assert.equal(k.ueberlang, false)
  k.hoehen[erste.id] = 600
  assert.equal(k.ueberlang, true, 'höher als das Fenster: scrollen')
  k.alleSchliessen()
  uhr.vor(400)
})

test('Überschrift und Ziel kommen aus dem Ereignis, fremde Ziele nicht', () => {
  const k = anzeige()
  k.addToast('Bitte bis Freitag prüfen', 'info', { titel: 'Neue Aufgabe', link: '/work/fraktion/tasks/7/' })
  k.addToast('Fremd', 'info', { link: 'https://boese.example/x' })
  k.addToast('Skript', 'info', { link: 'javascript:alert(1)' })
  // htmx hängt bei Server-Meldungen das auslösende Element an; Überschrift und Ziel fehlen dann
  k.addToast('Vom Server', 'success', { message: 'Vom Server', type: 'success', elt: {} })
  assert.deepEqual(
    k.toasts.map((t) => [t.titel, t.link]),
    [
      ['Neue Aufgabe', '/work/fraktion/tasks/7/'],
      ['', ''],
      ['', ''],
      ['', ''],
    ],
  )
  uhr.vor(6000)
})

test('sichererLink: nur Adressen dieser Anwendung, als Pfad', () => {
  assert.equal(sichererLink('/work/a/b/?x=1#y', HERKUNFT), '/work/a/b/?x=1#y')
  assert.equal(sichererLink(`${HERKUNFT}/work/a/`, HERKUNFT), '/work/a/')
  assert.equal(sichererLink('//boese.example/x', HERKUNFT), '')
  assert.equal(sichererLink('/\\boese.example/x', HERKUNFT), '')
  assert.equal(sichererLink('https://boese.example/', HERKUNFT), '')
  // Eigene Herkunft mit einem Pfad, der als href wieder eine fremde Adresse wäre
  assert.equal(sichererLink(`${HERKUNFT}//boese.example/x`, HERKUNFT), '')
  assert.equal(sichererLink('/.//boese.example/x', HERKUNFT), '')
  assert.equal(sichererLink('/a/..//boese.example/x', HERKUNFT), '')
  // Auch zur eigenen Herkunft: Als href hieße das Ziel sonst „/x“ statt „//mandari.example/x“
  assert.equal(sichererLink(`${HERKUNFT}//mandari.example/x`, HERKUNFT), '')
  assert.equal(sichererLink(`${HERKUNFT}/\\boese.example/x`, HERKUNFT), '')
  assert.equal(sichererLink('javascript:alert(1)', HERKUNFT), '')
  assert.equal(sichererLink('', HERKUNFT), '')
  assert.equal(sichererLink(undefined, HERKUNFT), '')
  assert.equal(sichererLink({ href: '/x' }, HERKUNFT), '')
})

test('gleicheMeldung findet nur sichtbare Meldungen', () => {
  const liste = [{ id: 1, message: 'A', type: 'info', visible: false, titel: '', link: '' }]
  assert.equal(gleicheMeldung(liste, 'A', 'info', '', ''), undefined)
  liste[0].visible = true
  assert.equal(gleicheMeldung(liste, 'A', 'info', '', '')?.id, 1)
})

test('Gleicher Hinweis mit anderem Ziel ist eine eigene Meldung: Kein Ziel geht verloren', () => {
  const k = anzeige()
  k.addToast('Bitte prüfen', 'info', { titel: 'Neue Aufgabe', link: '/work/fraktion/tasks/7/' })
  k.addToast('Bitte prüfen', 'info', { titel: 'Neue Aufgabe', link: '/work/fraktion/tasks/8/' })
  k.addToast('Bitte prüfen', 'info', { titel: 'Neue Aufgabe', link: '/work/fraktion/tasks/8/' })
  assert.deepEqual(
    k.toasts.map((t) => t.link),
    ['/work/fraktion/tasks/7/', '/work/fraktion/tasks/8/'],
  )
  uhr.vor(6000)
})

test('Die Anzeige meldet, sobald sie zuhört', () => {
  delete document.documentElement.dataset.meldungen
  fensterEreignisse.length = 0
  const k = anzeige()
  let spaeter
  k.$nextTick = (fn) => {
    spaeter = fn
  }
  seiteMit([], undefined)
  k.init()
  assert.equal(document.documentElement.dataset.meldungen, undefined, 'während des Aufbaus hört noch niemand zu')
  spaeter()
  assert.equal(document.documentElement.dataset.meldungen, 'bereit')
  assert.deepEqual(fensterEreignisse, ['meldungen-bereit'])
})

// ---------- Meldungen des Servers ----------

function seiteMit(meldungen, marke) {
  serverMeldungen = { textContent: JSON.stringify(meldungen) }
  seitenMarke = marke
}

test('Meldungen des Servers erscheinen beim Laden der Seite', () => {
  globalThis.sessionStorage = speicher()
  seiteMit([{ message: 'Einstellung gespeichert', tags: 'success' }], '1794912345.123456')
  const k = anzeige()
  k.init()
  assert.deepEqual(sichtbar(k), ['Einstellung gespeichert'])
  assert.equal(k.toasts[0].type, 'success')
  uhr.vor(6000)
})

test('Eine Meldung des Servers kann Überschrift und Ziel tragen, aber nur ein Ziel dieser Anwendung', () => {
  globalThis.sessionStorage = speicher()
  seiteMit(
    [
      {
        titel: 'E-Mail-Adresse noch nicht bestätigt',
        message: 'Jetzt bestätigen.',
        tags: 'warning',
        link: '/accounts/adresse-bestaetigen/?next=%2Fwork%2Ffraktion%2F',
        dauer: 15000,
      },
      { message: 'Fremdes Ziel', tags: 'info', link: 'https://boese.example/x' },
      { message: 'Erfolgreich angemeldet.', tags: 'success' },
    ],
    '1794912345.777777',
  )
  const k = anzeige()
  k.init()
  assert.deepEqual(
    k.toasts.map((t) => [t.type, t.titel, t.link]),
    [
      ['warning', 'E-Mail-Adresse noch nicht bestätigt', '/accounts/adresse-bestaetigen/?next=%2Fwork%2Ffraktion%2F'],
      ['info', '', ''],
      ['success', '', ''],
    ],
  )
  // Der Hinweis mit eigener Dauer steht noch, wenn die üblichen Meldungen (eine nach der anderen) gegangen sind
  uhr.vor(10500)
  assert.deepEqual(
    k.toasts.filter((t) => t.visible).map((t) => t.titel),
    ['E-Mail-Adresse noch nicht bestätigt'],
  )
  uhr.vor(15000)
  assert.equal(k.toasts.filter((t) => t.visible).length, 0)
})

test('anzeigedauer: Fehler bleiben, Warnungen und lange Texte stehen länger', () => {
  assert.equal(anzeigedauer(undefined, 'error'), BLEIBT)
  assert.equal(anzeigedauer(15000, 'error'), BLEIBT)
  assert.equal(anzeigedauer(undefined, 'warning', 'kurz'), 10000)
  assert.equal(anzeigedauer(undefined, 'info', 'x'.repeat(120)), 7000)
  assert.equal(anzeigedauer(undefined, 'info', 'x'.repeat(2000)), 15000)
})

test('anzeigedauer: eigene Dauer nur mit einer Zahl, nie kürzer und höchstens 30 Sekunden', () => {
  assert.equal(anzeigedauer(undefined), 5000)
  assert.equal(anzeigedauer('15000'), 5000)
  assert.equal(anzeigedauer(100), 5000)
  assert.equal(anzeigedauer(15000), 15000)
  assert.equal(anzeigedauer(10 ** 9), 30000)
  assert.equal(anzeigedauer(Number.NaN), 5000)
})

test('Dieselbe Seite aus dem Verlauf zeigt ihre Meldungen nicht noch einmal', () => {
  globalThis.sessionStorage = speicher()
  seiteMit([{ message: 'Aufgabe gelöscht', tags: 'success' }], '1794912345.000001')
  const zuerst = anzeige()
  zuerst.init()
  assert.deepEqual(sichtbar(zuerst), ['Aufgabe gelöscht'])
  uhr.vor(6000)
  const zurueck = anzeige()
  zurueck.init()
  assert.deepEqual(sichtbar(zurueck), [])
  // Eine neue Antwort des Servers hat eine andere Kennung
  seiteMit([{ message: 'Aufgabe gelöscht', tags: 'success' }], '1794912399.000002')
  const neu = anzeige()
  neu.init()
  assert.deepEqual(sichtbar(neu), ['Aufgabe gelöscht'])
  uhr.vor(6000)
})

test('Ohne Kennung oder ohne Speicher erscheinen die Meldungen wie bisher', () => {
  globalThis.sessionStorage = speicher()
  seiteMit([{ message: 'Ohne Kennung', tags: 'info' }])
  for (let i = 0; i < 2; i++) {
    const k = anzeige()
    k.init()
    assert.deepEqual(sichtbar(k), ['Ohne Kennung'])
    uhr.vor(6000)
  }
  assert.equal(schonGezeigt('1.5', null), false)
  const gesperrt = {
    getItem() {
      throw new Error('gesperrt')
    },
    setItem() {
      throw new Error('gesperrt')
    },
  }
  assert.equal(schonGezeigt('1.5', gesperrt), false)
})

test('Seite ohne Meldungen merkt sich nichts', () => {
  const s = speicher()
  globalThis.sessionStorage = s
  seiteMit([], undefined)
  const k = anzeige()
  k.init()
  assert.deepEqual(sichtbar(k), [])
  assert.equal(s.werte.size, 0)
})

test('schonGezeigt behält nur die letzten Seitenstände und verträgt fremde Inhalte', () => {
  const s = speicher()
  for (let i = 0; i < 30; i++) assert.equal(schonGezeigt(`m${i}`, s), false)
  assert.equal(schonGezeigt('m29', s), true)
  assert.equal(schonGezeigt('m0', s), false, 'alte Stände fallen heraus')
  s.setItem('mandari:meldungen-gezeigt', '{"kein": "Feld"}')
  assert.equal(schonGezeigt('m5', s), false)
  s.setItem('mandari:meldungen-gezeigt', 'kein JSON')
  assert.equal(schonGezeigt('m5', s), false)
})

// ---------- Ankündigung auf Start (apps/work/dashboard/hinweise.py) ----------

const GELESEN = '/work/fraktion/notifications/7/mark-read/'

/** Start mit einer Ankündigung; der Browser behält `localStorage` über Seitenwechsel */
function start(kennung = 'konto:work-update', meldungen = []) {
  seiteMit(meldungen, meldungen.length ? '1794912345.5' : undefined)
  ankuendigungDaten = {
    textContent: JSON.stringify({
      kennung,
      titel: 'Was ist neu in Work',
      message: 'In der Hilfe steht, was sich geändert hat.',
      gelesen_url: GELESEN,
      aktionen: [
        { text: 'Was ist neu', link: 'https://docs.example/work/was-ist-neu/', gelesen: true },
        { text: 'Rückmeldung geben', link: '/work/fraktion/support/', gelesen: false },
      ],
    }),
  }
  const k = anzeige()
  k.init()
  ankuendigungDaten = null
  return k
}
const TITEL = 'In der Hilfe steht, was sich geändert hat.'

test('Ankündigung steht einmal je Browser da und geht von selbst', () => {
  globalThis.localStorage = speicher()
  const erste = start()
  assert.deepEqual(sichtbar(erste), [TITEL])
  assert.equal(erste.toasts[0].type, 'neuigkeit')
  uhr.vor(ANKUENDIGUNG_MS + 1)
  assert.deepEqual(sichtbar(erste), [])

  assert.deepEqual(sichtbar(start()), [], 'beim nächsten Aufruf von Start nicht noch einmal')
  const neue = start('konto:work-update-2')
  assert.deepEqual(sichtbar(neue), [TITEL], 'eine neue Ankündigung erscheint')
  uhr.vor(ANKUENDIGUNG_MS + 400)
})

test('Ankündigung gilt erst nach einigen Sekunden als gesehen', () => {
  globalThis.localStorage = speicher()
  start()
  uhr.vor(ANKUENDIGUNG_GESEHEN_MS - 1000)
  fristen.clear() // Seite verlassen
  assert.deepEqual(sichtbar(start()), [TITEL])
  uhr.vor(ANKUENDIGUNG_MS + 400)
})

test('Ankündigung hinter einer Rückmeldung oder im verdeckten Reiter gilt nicht als gesehen', () => {
  globalThis.localStorage = speicher()
  globalThis.sessionStorage = speicher()
  const k = start('konto:work-update', [{ message: 'Fehler beim Speichern.', tags: 'error' }])
  assert.deepEqual(sichtbar(k), [TITEL, 'Fehler beim Speichern.'])
  uhr.vor(60000)
  assert.equal(globalThis.localStorage.werte.size, 0)
  k.removeToast(k.reihe[0].id)
  uhr.vor(ANKUENDIGUNG_GESEHEN_MS + 1)
  assert.equal(globalThis.localStorage.werte.size, 1)
  uhr.vor(ANKUENDIGUNG_MS)
  assert.deepEqual(sichtbar(k), [])
})

test('Schließen und Folgen des Links melden die Ankündigung als gelesen, „Rückmeldung geben“ nicht', () => {
  globalThis.localStorage = speicher()
  const faelle = [
    [(k) => k.schliessen(k.toasts[0], klick()), 1],
    [(k) => k.alleSchliessen(), 1],
    [(k) => k.aktionFolgen(k.toasts[0], k.toasts[0].aktionen[0]), 1],
    [(k) => k.aktionFolgen(k.toasts[0], k.toasts[0].aktionen[1]), 0],
  ]
  for (const [handlung, erwartet] of faelle) {
    anfragen.length = 0
    const k = start()
    handlung(k)
    assert.deepEqual(sichtbar(k), [])
    assert.deepEqual(anfragen, Array(erwartet).fill([GELESEN, 'POST', true]))
    fristen.clear()
  }
})

// ---------- Hinweise auf neue Benachrichtigungen (static/js/notifications.js) ----------

const NOTIFICATIONS = readFileSync(join(projectRoot, 'static', 'js', 'notifications.js'), 'utf8')

/** Eine Seite in Work mit eigenem Skriptlauf; `browser` (Speicher) überdauert Seitenwechsel */
function seite(browser, antworten, { sichtbar = true, bereit = true, zusatz = '', tab = speicher() } = {}) {
  const gezeigt = []
  const abrufe = []
  const lauscher = {}
  // Nachrichten des Service Workers (Push-Mitteilungen) und die Adressen, die die Seite selbst setzt
  const arbeiter = {}
  const adressen = []
  let takt
  const fenster = {
    location: {
      pathname: '/work/fraktion/tasks/',
      origin: 'https://mandari.example',
      href: `https://mandari.example/work/fraktion/tasks/${zusatz}`,
    },
    history: { state: null, replaceState: (_stand, _titel, adresse) => adressen.push(adresse) },
    localStorage: browser,
    sessionStorage: tab,
    addEventListener(name, fn) {
      lauscher[name] = fn
    },
    dispatchEvent(ereignis) {
      // Als eigene Objekte dieses Kontexts, damit der Vergleich nicht an fremden Prototypen scheitert
      if (ereignis.type === 'show-toast') gezeigt.push(JSON.parse(JSON.stringify(ereignis.detail)))
    },
  }
  const kontext = {
    window: fenster,
    document: {
      readyState: 'complete',
      title: 'Aufgaben | Fraktion',
      visibilityState: sichtbar ? 'visible' : 'hidden',
      documentElement: { dataset: bereit ? { meldungen: 'bereit' } : {} },
      querySelector: () => ({ dataset: { orgSlug: 'fraktion', konto: '17' } }),
      addEventListener() {},
    },
    CustomEvent: class {
      constructor(type, init) {
        this.type = type
        this.detail = init?.detail
      }
    },
    navigator: { serviceWorker: { addEventListener: (name, fn) => (arbeiter[name] = fn) } },
    URL,
    console: { ...console, error() {} },
    setInterval: (fn) => {
      takt = fn
      return 1
    },
    // Die Frist eines Abrufs läuft über die Uhr des Tests
    setTimeout: uhr.setTimeout,
    clearTimeout: uhr.clearTimeout,
    AbortController,
    encodeURIComponent,
    fetch: async (adresse, angaben) => {
      abrufe.push(adresse)
      if (antworten[0] === HAENGT) {
        antworten.shift()
        // Eine Antwort, die nie kommt: endet nur durch den Abbruch
        await new Promise((_, abgelehnt) => {
          angaben.signal.addEventListener('abort', () => abgelehnt(new Error('abgebrochen')))
        })
      }
      if (antworten[0] === OHNE_NETZ) {
        antworten.shift()
        throw new Error('kein Netz')
      }
      // Ein Eintrag darf ein Versprechen sein: So lässt sich eine Antwort im Test verzögern
      const antwort = await (antworten.shift() ?? { notifications: [], count: 0 })
      const status = antwort.status ?? 200
      return { ok: status < 400, status, json: async () => antwort }
    },
  }
  vm.runInNewContext(NOTIFICATIONS, kontext)
  return { takt: () => takt(), gezeigt, abrufe, adressen, arbeiter, fenster, lauscher, dokument: kontext.document, modul: fenster.MandariNotifications }
}

const warten = () => new Promise((fertig) => setImmediate(fertig))
/** Platzhalter in der Liste der Antworten: Dieser Abruf bekommt keine Antwort */
const HAENGT = Symbol('hängt')
/** Dieser Abruf scheitert sofort */
const OHNE_NETZ = Symbol('ohne Netz')
const meldung = (nr, zeit) => ({
  id: `n${nr}`,
  title: `Titel ${nr}`,
  message: `Text ${nr}`,
  link: `/work/fraktion/tasks/${nr}/`,
  created_at: zeit,
})
const T1 = '2026-11-17T09:00:00.100000+00:00'
const T2 = '2026-11-17T09:05:00.200000+00:00'
const T3 = '2026-11-17T09:06:00.300000+00:00'
const SCHLUESSEL = 'mandari:hinweise-stand:17:fraktion'

async function asyncTest(name, fn) {
  try {
    await fn()
    passed++
    console.log(`  OK   ${name}`)
  } catch (err) {
    failed++
    console.error(`  FAIL ${name}`)
    console.error(`       ${err.stack || err.message}`)
  }
}

await asyncTest('Erster Besuch in einem Browser: nichts nachholen, Stand merken', async () => {
  const browser = speicher()
  const s = seite(browser, [{ notifications: [meldung(1, T1)], count: 1 }])
  await warten()
  assert.deepEqual(s.gezeigt, [])
  assert.equal(browser.getItem(SCHLUESSEL), T1)
  assert.deepEqual(s.abrufe, ['/work/fraktion/notifications/latest/'])
  assert.equal(s.dokument.title, '(1) Aufgaben | Fraktion')
})

await asyncTest('Ungelesene Benachrichtigung erscheint nicht bei jedem Seitenaufruf erneut', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  // Der Server liefert mit since nur Neueres: nichts, obwohl eine ungelesen ist (count 1)
  for (let aufruf = 0; aufruf < 3; aufruf++) {
    const s = seite(browser, [{ notifications: [], count: 1 }])
    await warten()
    assert.deepEqual(s.gezeigt, [])
    assert.deepEqual(s.abrufe, [`/work/fraktion/notifications/latest/?since=${encodeURIComponent(T1)}`])
    assert.equal(s.dokument.title, '(1) Aufgaben | Fraktion')
  }
  assert.equal(browser.getItem(SCHLUESSEL), T1)
})

await asyncTest('Neue Benachrichtigung: einmal einblenden, mit Titel und Ziel, danach nicht mehr', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  const s = seite(browser, [
    { notifications: [meldung(2, T2)], count: 2 },
    { notifications: [], count: 2 },
  ])
  await warten()
  assert.deepEqual(s.gezeigt, [
    { message: 'Text 2', titel: 'Titel 2', link: '/work/fraktion/tasks/2/', type: 'info' },
  ])
  assert.equal(browser.getItem(SCHLUESSEL), T2)
  await s.modul.poll()
  assert.equal(s.gezeigt.length, 1)
  assert.equal(s.abrufe[1], `/work/fraktion/notifications/latest/?since=${encodeURIComponent(T2)}`)
  // Nächste Seite, anderer Reiter: derselbe Stand im Browser
  const naechste = seite(browser, [{ notifications: [], count: 2 }])
  await warten()
  assert.deepEqual(naechste.gezeigt, [])
})

await asyncTest('Mehrere neue Benachrichtigungen: ein Hinweis auf die Übersicht', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  const s = seite(browser, [{ notifications: [meldung(3, T3), meldung(2, T2)], count: 3 }])
  await warten()
  assert.deepEqual(s.gezeigt, [
    { message: 'Sie haben 2 neue Benachrichtigungen.', titel: '', link: '/work/fraktion/notifications/', type: 'info' },
  ])
  assert.equal(browser.getItem(SCHLUESSEL), T3, 'Stand ist die neueste')
  const viele = s.modul.hinweis(
    [1, 2, 3, 4, 5].map((nr) => meldung(nr, T1)),
    '/work/fraktion/notifications/',
  )
  assert.equal(viele.message, 'Sie haben mehrere neue Benachrichtigungen.')
})

await asyncTest('Beim ersten Besuch gab es keine ungelesene: die nächste ist neu', async () => {
  const browser = speicher()
  const s = seite(browser, [
    { notifications: [], count: 0 },
    { notifications: [meldung(1, T1)], count: 1 },
  ])
  await warten()
  assert.equal(browser.getItem(SCHLUESSEL), '')
  assert.equal(s.dokument.title, 'Aufgaben | Fraktion')
  await s.modul.poll()
  assert.equal(s.gezeigt.length, 1)
  assert.equal(s.abrufe[1], '/work/fraktion/notifications/latest/', 'ohne Stand kein since')
  assert.equal(browser.getItem(SCHLUESSEL), T1)
})

await asyncTest('Browser ohne Speicher: je Seite einmal, kein Fehler', async () => {
  const gesperrt = {
    getItem() {
      throw new Error('gesperrt')
    },
    setItem() {
      throw new Error('gesperrt')
    },
  }
  const s = seite(gesperrt, [
    { notifications: [meldung(1, T1)], count: 1 },
    { notifications: [meldung(2, T2)], count: 2 },
    { notifications: [], count: 2 },
  ])
  await warten()
  assert.deepEqual(s.gezeigt, [])
  await s.modul.poll()
  assert.equal(s.gezeigt.length, 1)
  assert.equal(s.abrufe[1], `/work/fraktion/notifications/latest/?since=${encodeURIComponent(T1)}`)
  await s.modul.poll()
  assert.equal(s.gezeigt.length, 1)
})

await asyncTest('Speicher lässt sich lesen, aber nicht schreiben: trotzdem nur einmal', async () => {
  const werte = new Map([[SCHLUESSEL, T1]])
  const nurLesen = {
    getItem: (schluessel) => (werte.has(schluessel) ? werte.get(schluessel) : null),
    setItem() {
      throw new Error('voll')
    },
  }
  const s = seite(nurLesen, [
    { notifications: [meldung(2, T2)], count: 2 },
    { notifications: [], count: 2 },
    { notifications: [], count: 2 },
  ])
  await warten()
  assert.equal(s.gezeigt.length, 1)
  await s.modul.poll()
  await s.modul.poll()
  assert.equal(s.gezeigt.length, 1)
  // Der Stand dieser Seite ist weiter als der Speicher und gilt für die nächsten Abrufe
  assert.deepEqual(s.abrufe.slice(1), [
    `/work/fraktion/notifications/latest/?since=${encodeURIComponent(T2)}`,
    `/work/fraktion/notifications/latest/?since=${encodeURIComponent(T2)}`,
  ])
})

await asyncTest('Ein Abruf zur Zeit: Ein zweiter wartet nicht daneben', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  let antworten
  const spaet = new Promise((fertig) => {
    antworten = fertig
  })
  const s = seite(browser, [spaet])
  await warten()
  await s.modul.poll()
  await s.modul.poll()
  assert.equal(s.abrufe.length, 1, 'solange der erste Abruf läuft, geht kein zweiter raus')
  antworten({ notifications: [meldung(2, T2)], count: 2 })
  await warten()
  assert.equal(s.gezeigt.length, 1)
  await s.modul.poll()
  assert.equal(s.abrufe.length, 2)
  assert.equal(s.gezeigt.length, 1)
})

await asyncTest('Verdeckter Reiter: zeigt nichts und verbraucht den Hinweis nicht', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  const verdeckt = seite(browser, [{ notifications: [meldung(2, T2)], count: 2 }], { sichtbar: false })
  await warten()
  assert.deepEqual(verdeckt.gezeigt, [])
  assert.equal(browser.getItem(SCHLUESSEL), T1, 'der Stand bleibt, bis jemand den Hinweis sehen kann')
  assert.equal(verdeckt.dokument.title, '(2) Aufgaben | Fraktion', 'die Zahl im Titel folgt trotzdem')
  // Der sichtbare Reiter bekommt den Hinweis
  const sichtbar = seite(browser, [{ notifications: [meldung(2, T2)], count: 2 }])
  await warten()
  assert.equal(sichtbar.gezeigt.length, 1)
  assert.equal(browser.getItem(SCHLUESSEL), T2)
  // Wird der verdeckte Reiter sichtbar, fragt er neu ab und zeigt nichts doppelt
  verdeckt.dokument.visibilityState = 'visible'
  await verdeckt.modul.poll()
  assert.deepEqual(verdeckt.gezeigt, [])
  assert.equal(verdeckt.abrufe[1], `/work/fraktion/notifications/latest/?since=${encodeURIComponent(T2)}`)
})

await asyncTest('Erster Besuch in einem verdeckten Reiter merkt noch nichts', async () => {
  const browser = speicher()
  const s = seite(browser, [{ notifications: [meldung(1, T1)], count: 1 }], { sichtbar: false })
  await warten()
  assert.equal(browser.getItem(SCHLUESSEL), null)
  assert.deepEqual(s.gezeigt, [])
})

await asyncTest('Anzeige hört noch nicht zu: Der Hinweis wartet und geht nicht verloren', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  const s = seite(browser, [{ notifications: [meldung(2, T2)], count: 2 }], { bereit: false })
  await warten()
  assert.deepEqual(s.gezeigt, [])
  assert.equal(typeof s.lauscher['meldungen-bereit'], 'function')
  s.lauscher['meldungen-bereit']()
  assert.equal(s.gezeigt.length, 1)
  assert.equal(s.gezeigt[0].titel, 'Titel 2')
})

await asyncTest('Ein Abruf ohne Antwort endet nach der Frist und hält die nächsten nicht auf', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  const s = seite(browser, [HAENGT, { notifications: [meldung(2, T2)], count: 2 }])
  await warten()
  await s.modul.poll()
  assert.equal(s.abrufe.length, 1, 'der hängende Abruf sperrt zunächst')
  uhr.vor(8100)
  await warten()
  await s.modul.poll()
  assert.equal(s.abrufe.length, 2)
  assert.equal(s.gezeigt.length, 1)
})

await asyncTest('Verspätete Antwort eines anderen Reiters: nichts doppelt, der Stand geht nicht zurück', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  let antworten
  const spaet = new Promise((fertig) => {
    antworten = fertig
  })
  // Reiter A fragt mit dem Stand T1, seine Antwort (nur die zweite Benachrichtigung) lässt auf sich warten
  const a = seite(browser, [spaet])
  await warten()
  // Reiter B bekommt inzwischen beide neuen und merkt sich die neueste
  const b = seite(browser, [{ notifications: [meldung(3, T3), meldung(2, T2)], count: 3 }])
  await warten()
  assert.equal(b.gezeigt.length, 1)
  assert.equal(browser.getItem(SCHLUESSEL), T3)
  antworten({ notifications: [meldung(2, T2)], count: 3 })
  await warten()
  assert.deepEqual(a.gezeigt, [], 'die zweite Benachrichtigung hat Reiter B schon gezeigt')
  assert.equal(browser.getItem(SCHLUESSEL), T3, 'eine ältere Antwort setzt den Stand nicht zurück')
})

await asyncTest('auswerten: nur Späteres zeigen, Stand nie zurück, gleiche Millisekunde nach Schreibweise', async () => {
  const { modul } = seite(speicher(), [])
  await warten()
  const klar = (wert) => JSON.parse(JSON.stringify(wert))
  assert.deepEqual(klar(modul.auswerten([meldung(2, T2)], T3)), { zeigen: [], stand: T3 })
  assert.deepEqual(klar(modul.auswerten([meldung(3, T3), meldung(2, T2)], T2)), { zeigen: [meldung(3, T3)], stand: T3 })
  assert.deepEqual(klar(modul.auswerten([meldung(1, T1)], '')), { zeigen: [meldung(1, T1)], stand: T1 })
  assert.deepEqual(klar(modul.auswerten([], T1)), { zeigen: [], stand: T1 })
  assert.deepEqual(klar(modul.auswerten([meldung(1, T1)], undefined)), { zeigen: [], stand: T1 })
  assert.deepEqual(klar(modul.auswerten('kein Feld', T1)), { zeigen: [], stand: T1 })
  const frueher = '2026-11-17T09:00:00.100100+00:00'
  const spaeter = '2026-11-17T09:00:00.100900+00:00'
  assert.deepEqual(klar(modul.auswerten([meldung(5, spaeter)], frueher)).zeigen.length, 1)
  assert.deepEqual(klar(modul.auswerten([meldung(4, frueher)], spaeter)), { zeigen: [], stand: spaeter })
  // Unlesbarer Stand im Speicher (von Hand geändert): alles gilt als neu, danach stimmt der Stand wieder
  assert.deepEqual(klar(modul.auswerten([meldung(1, T1)], 'kaputt')), { zeigen: [meldung(1, T1)], stand: T1 })
})

await asyncTest('Benachrichtigung ohne Text: der Titel ist die Meldung; ohne Ziel führt sie zur Übersicht', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  const s = seite(browser, [
    { notifications: [{ id: 'n9', title: 'Sitzung beginnt', message: '', link: '', created_at: T2 }], count: 1 },
  ])
  await warten()
  assert.deepEqual(s.gezeigt, [
    { message: 'Sitzung beginnt', titel: '', link: '/work/fraktion/notifications/', type: 'info' },
  ])
})

const KENNUNG = '0b9f2c3a-6d1e-4c57-9a55-1f0f6f2f8a10'
const GELESEN_ADRESSE = `/work/fraktion/notifications/${KENNUNG}/mark-read/`
const LATEST = '/work/fraktion/notifications/latest/'

await asyncTest('Aus einer Mitteilung oder Mail geöffnet: gelesen, die Kennung verschwindet aus der Adresse', async () => {
  const s = seite(speicher(), [], { zusatz: `?open=7&benachrichtigung=${KENNUNG}#kommentare` })
  await warten()
  assert.deepEqual(s.adressen, ['/work/fraktion/tasks/?open=7#kommentare'])
  assert.equal(s.abrufe.filter((adresse) => adresse === GELESEN_ADRESSE).length, 1)
  assert.ok(s.abrufe.includes(LATEST), 'die Zahl an der Glocke folgt')

  const fremd = seite(speicher(), [], { zusatz: '?benachrichtigung=../../x' })
  await warten()
  assert.deepEqual(fremd.abrufe, [LATEST], 'nur Kennungen')
})

await asyncTest('Scheitert das Markieren, folgt es mit der nächsten Abfrage oder auf der nächsten Seite', async () => {
  const markiert = (s) => s.abrufe.filter((adresse) => adresse === GELESEN_ADRESSE).length
  const ungelesen = { notifications: [meldung(1, T1)], count: 1 }
  const tab = speicher()
  const geoeffnet = { tab, zusatz: `?benachrichtigung=${KENNUNG}` }
  const s = seite(speicher(), [OHNE_NETZ, ungelesen, { status: 503 }, ungelesen], geoeffnet)
  await warten()
  assert.deepEqual([markiert(s), s.abrufe.length], [1, 2])
  s.takt()
  await warten()
  assert.deepEqual([markiert(s), s.dokument.title], [2, '(1) Aufgaben | Fraktion'])

  // Neue Seite im selben Tab, die Kennung steht nicht mehr in der Adresse
  const naechste = seite(speicher(), [{ status: 200 }, ungelesen], { tab })
  await warten()
  naechste.takt()
  await warten()
  assert.equal(markiert(naechste), 1)
  assert.equal(naechste.dokument.title, 'Aufgaben | Fraktion')
  naechste.takt()
  await warten()
  assert.equal(markiert(naechste), 1, 'einmal genügt')

  // Der Server kennt die Benachrichtigung nicht (mehr): kein weiterer Versuch
  const fehlt = seite(speicher(), [{ status: 404 }], geoeffnet)
  await warten()
  fehlt.takt()
  await warten()
  assert.equal(markiert(fehlt), 1)
})

await asyncTest('Nach dem Markieren fragt die Seite neu ab, auch wenn schon ein Abruf unterwegs ist', async () => {
  let antworten
  const unterwegs = new Promise((fertig) => {
    antworten = fertig
  })
  const s = seite(speicher(), [{ status: 200 }, unterwegs, { notifications: [], count: 0 }], {
    zusatz: `?benachrichtigung=${KENNUNG}`,
  })
  await warten()
  assert.equal(s.abrufe.length, 2, 'der erste Abruf läuft noch')
  antworten({ notifications: [meldung(1, T1)], count: 1 })
  await warten()
  assert.deepEqual([s.abrufe.length, s.dokument.title], [3, 'Aufgaben | Fraktion'])
})

/** Der Service Worker fragt, ob die Seite die Benachrichtigung selbst zeigt; liefert ihre Antworten bis hierher */
async function mitteilungEingetroffen(s) {
  const antworten = []
  s.arbeiter.message({ data: { art: 'benachrichtigung' }, ports: [{ postMessage: (wert) => antworten.push(wert.zeigt) }] })
  assert.deepEqual(antworten, [], 'erst nach dem Abruf')
  await warten()
  return antworten
}

await asyncTest('Push-Mitteilung: Die Seite sagt nur zu, was sie wirklich zeigt', async () => {
  const mitStand = () => {
    const browser = speicher()
    browser.setItem(SCHLUESSEL, T1)
    return browser
  }
  // Ein Abruf ist schon unterwegs und kennt die neue Benachrichtigung noch nicht: Der zweite bringt sie
  let antworten
  const unterwegs = new Promise((fertig) => {
    antworten = fertig
  })
  const s = seite(mitStand(), [unterwegs, { notifications: [meldung(2, T2)], count: 1 }])
  await warten()
  const zusagen = []
  s.arbeiter.message({ data: { art: 'benachrichtigung' }, ports: [{ postMessage: (wert) => zusagen.push(wert.zeigt) }] })
  await warten()
  assert.deepEqual([zusagen, s.abrufe.length], [[], 1])
  antworten({ notifications: [], count: 0 })
  await warten()
  assert.deepEqual([zusagen, s.abrufe.length, s.gezeigt.length], [[true], 2, 1])

  // Der Abruf scheitert: Die Mitteilung des Geräts übernimmt
  const ohneNetz = seite(mitStand(), [{ notifications: [], count: 0 }, OHNE_NETZ])
  await warten()
  assert.deepEqual(await mitteilungEingetroffen(ohneNetz), [false])

  // Erster Besuch in diesem Browser: Die Seite holt nichts nach, sie merkt sich nur den Stand
  const neu = seite(speicher(), [OHNE_NETZ, { notifications: [meldung(1, T1)], count: 1 }])
  await warten()
  assert.deepEqual(await mitteilungEingetroffen(neu), [false])
  assert.deepEqual(neu.gezeigt, [])
})

await asyncTest('Push-Mitteilung bei offener Seite: Die Seite fragt ab und zeigt sie selbst, im Hintergrund nicht', async () => {
  for (const sichtbar of [true, false]) {
    const s = seite(speicher(), [], { sichtbar })
    await warten()
    assert.deepEqual(await mitteilungEingetroffen(s), [sichtbar])
    s.arbeiter.message({ data: { art: 'geoeffnet', ziel: `https://mandari.example/work/fraktion/tasks/?benachrichtigung=${KENNUNG}` }, ports: [] })
    await warten()
    assert.equal(s.abrufe.filter((adresse) => adresse === GELESEN_ADRESSE).length, 1)
    assert.deepEqual(s.adressen, [], 'die offene Seite behält ihre Adresse')
  }
})

await asyncTest('Zahl im Seitentitel folgt dem Stand, auch wenn sie sich ändert', async () => {
  const browser = speicher()
  browser.setItem(SCHLUESSEL, T1)
  const s = seite(browser, [
    { notifications: [], count: 3 },
    { notifications: [], count: 120 },
    { notifications: [], count: 0 },
  ])
  await warten()
  assert.equal(s.dokument.title, '(3) Aufgaben | Fraktion')
  await s.modul.poll()
  assert.equal(s.dokument.title, '(99+) Aufgaben | Fraktion')
  await s.modul.poll()
  assert.equal(s.dokument.title, 'Aufgaben | Fraktion')
})

console.log(`\n${passed} bestanden, ${failed} fehlgeschlagen`)
process.exit(failed > 0 ? 1 : 0)
