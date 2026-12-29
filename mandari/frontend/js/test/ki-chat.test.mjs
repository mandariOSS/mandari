/**
 * Tests für den KI-Assistenten in Insight (`frontend/alpine/chat-app.ts`, vorher Inline-Skript in
 * templates/pages/chat.html, Issue #172): dasselbe Verhalten wie vorher, nur ohne Werte im Skript.
 *
 * - Die Werte kommen aus den Datenattributen, das CSRF-Token aus dem Meta-Tag.
 * - Einwilligung: mit Kennung; 409 (Anbieter gewechselt) lädt die Seite neu, sonst gilt sie.
 * - Fragen: Antwort mit Quellen und Restzahl; Einwilligung fehlt, Ratenlimit, gesperrter Inhalt, Verbindungsfehler.
 *
 * Ausführen mit: npm run test:alpine-csp
 * (baut chat-app.ts via esbuild nach CJS; Dokument, Fenster und fetch sind Attrappen)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const ziel = join(here, 'build', 'chat-app.cjs')
execSync(`npx esbuild frontend/alpine/chat-app.ts --bundle --format=cjs --platform=node --outfile="${ziel}"`, {
  cwd: projectRoot,
  stdio: 'inherit',
})

// ---------- Umgebung ----------

let neuGeladen = 0
globalThis.window = { location: { reload: () => neuGeladen++ } }
globalThis.document = {
  cookie: '',
  querySelector: (wahl) => (wahl === 'meta[name="csrf-token"]' ? { content: 'token-aus-meta' } : null),
}

/** Gesendete Anfragen und die nächsten Antworten (Objekt = JSON mit Status 200, Zahl = Status, Error = Netzfehler) */
let anfragen = []
let antworten = []
globalThis.fetch = async (adresse, optionen) => {
  anfragen.push({ adresse, optionen, nutzlast: JSON.parse(optionen.body) })
  const naechste = antworten.shift()
  if (naechste instanceof Error) throw naechste
  if (typeof naechste === 'number') return { status: naechste, json: async () => ({}) }
  return { status: 200, json: async () => naechste ?? {} }
}

const { chatApp } = createRequire(import.meta.url)(ziel)

function komponente(daten = {}) {
  neuGeladen = 0
  anfragen = []
  antworten = []
  const k = chatApp()
  k.$el = {
    dataset: {
      adresse: '/insight/chat/nachricht/',
      einwilligung: '0',
      kennung: 'anbieter-1',
      angemeldet: '1',
      ...daten,
    },
  }
  k.$refs = {}
  k.$nextTick = (fn) => fn()
  k.init()
  return k
}

let passed = 0
let failed = 0

async function test(name, fn) {
  try {
    await fn()
    console.log(`  ok  ${name}`)
    passed++
  } catch (fehler) {
    console.error(`  FEHLER  ${name}\n${fehler.stack}`)
    failed++
  }
}

// ---------- Werte aus dem Markup ----------

await test('liest Adresse, Einwilligung, Kennung und Anmeldung aus den Datenattributen', () => {
  const k = komponente({ einwilligung: '1', angemeldet: '0' })
  assert.equal(k.adresse, '/insight/chat/nachricht/')
  assert.equal(k.hasConsent, true)
  assert.equal(k.consentKennung, 'anbieter-1')
  assert.equal(k.isRegistered, false)
  assert.equal(komponente().hasConsent, false)
  assert.equal(komponente().isRegistered, true)
})

await test('Frage aus der Suche steht im Feld und wird nicht gesendet', () => {
  const k = komponente({ einwilligung: '1', frage: 'Wann kommt der Radweg?' })
  assert.equal(k.input, 'Wann kommt der Radweg?')
  assert.equal(anfragen.length, 0)
  assert.equal(komponente().input, '')
})

// ---------- Einwilligung ----------

await test('Einwilligung ohne Häkchen sendet nichts', async () => {
  const k = komponente()
  await k.giveConsent()
  assert.equal(anfragen.length, 0)
  assert.equal(k.hasConsent, false)
})

await test('Einwilligung sendet Kennung und CSRF-Token aus dem Meta-Tag', async () => {
  const k = komponente()
  k.consentChecked = true
  antworten = [{ ok: true }]
  await k.giveConsent()
  assert.equal(anfragen.length, 1)
  assert.equal(anfragen[0].adresse, '/insight/chat/nachricht/')
  assert.equal(anfragen[0].optionen.method, 'POST')
  assert.equal(anfragen[0].optionen.headers['X-CSRFToken'], 'token-aus-meta')
  assert.deepEqual(anfragen[0].nutzlast, { consent: true, kennung: 'anbieter-1' })
  assert.equal(k.hasConsent, true)
  assert.equal(neuGeladen, 0)
})

await test('409 (Anbieter seit dem Seitenaufruf gewechselt) lädt die Seite neu', async () => {
  const k = komponente()
  k.consentChecked = true
  antworten = [409]
  await k.giveConsent()
  assert.equal(neuGeladen, 1)
  assert.equal(k.hasConsent, false)
})

await test('Netzfehler bei der Einwilligung blendet den Dialog trotzdem aus (der Server prüft bei jeder Frage)', async () => {
  const k = komponente()
  k.consentChecked = true
  antworten = [new Error('offline')]
  await k.giveConsent()
  assert.equal(k.hasConsent, true)
})

// ---------- Fragen ----------

await test('Antwort mit Quellen und Restzahl; der Verlauf enthält die neue Frage', async () => {
  const k = komponente({ einwilligung: '1' })
  antworten = [
    { response: 'Antwort', sources: [{ title: 'Vorlage 1', url: '/v/1' }], remaining_today: 4, remaining_week: 20 },
  ]
  await k.sendMessage('Was gilt?')
  assert.deepEqual(anfragen[0].nutzlast, { message: 'Was gilt?', history: [{ role: 'user', content: 'Was gilt?' }] })
  assert.deepEqual(k.messages, [
    { role: 'user', content: 'Was gilt?' },
    { role: 'assistant', content: 'Antwort', sources: [{ title: 'Vorlage 1', url: '/v/1' }] },
  ])
  assert.equal(k.remainingToday, 4)
  assert.equal(k.remainingWeek, 20)
  assert.equal(k.isLoading, false)
})

await test('Fehlermeldungen stehen nicht im mitgesendeten Verlauf', async () => {
  const k = komponente({ einwilligung: '1' })
  k.messages = [
    { role: 'user', content: 'Erste' },
    { role: 'error', content: 'Fehler' },
    { role: 'assistant', content: 'Eins' },
  ]
  antworten = [{ response: 'Zwei' }]
  await k.sendMessage('Zweite')
  assert.deepEqual(
    anfragen[0].nutzlast.history.map((m) => m.content),
    ['Erste', 'Eins', 'Zweite'],
  )
})

await test('Einwilligung fehlt: Dialog wieder zeigen, Frage aus dem Verlauf nehmen', async () => {
  const k = komponente({ einwilligung: '1' })
  antworten = [{ error: 'consent_required' }]
  await k.sendMessage('Frage')
  assert.equal(k.hasConsent, false)
  assert.deepEqual(k.messages, [])
})

await test('Ratenlimit: Meldung und Restzahlen, ohne Zahlen bleibt die Leiste leer', async () => {
  const k = komponente({ einwilligung: '1' })
  antworten = [{ error: 'rate_limited', message: 'Limit erreicht', remaining_today: 0, remaining_week: 3 }]
  await k.sendMessage('Frage')
  assert.deepEqual(k.messages.at(-1), { role: 'error', content: 'Limit erreicht' })
  assert.equal(k.remainingToday, 0)
  assert.equal(k.remainingWeek, 3)

  antworten = [{ error: 'rate_limited', message: 'Limit erreicht' }]
  await k.sendMessage('Noch eine')
  assert.equal(k.remainingToday, null)
  assert.equal(k.remainingWeek, null)
})

await test('Gesperrter Inhalt: Meldung, Restzahl nur mit Zahl aktualisiert', async () => {
  const k = komponente({ einwilligung: '1' })
  k.remainingToday = 5
  antworten = [{ error: 'content_blocked', message: 'Nicht erlaubt' }]
  await k.sendMessage('Frage')
  assert.deepEqual(k.messages.at(-1), { role: 'error', content: 'Nicht erlaubt' })
  assert.equal(k.remainingToday, 5)

  antworten = [{ error: 'content_blocked', message: 'Nicht erlaubt', remaining_today: 4, remaining_week: 9 }]
  await k.sendMessage('Frage')
  assert.equal(k.remainingToday, 4)
  assert.equal(k.remainingWeek, 9)
})

await test('Andere Fehler zeigen die Meldung, sonst den Fehlercode', async () => {
  const k = komponente({ einwilligung: '1' })
  antworten = [{ error: 'unbekannt' }, { error: 'x', message: 'Etwas ging schief' }]
  await k.sendMessage('Eins')
  await k.sendMessage('Zwei')
  assert.deepEqual(
    k.messages.filter((m) => m.role === 'error').map((m) => m.content),
    ['unbekannt', 'Etwas ging schief'],
  )
})

await test('Verbindungsfehler: Meldung, Laden endet', async () => {
  const k = komponente({ einwilligung: '1' })
  antworten = [new Error('offline')]
  await k.sendMessage('Frage')
  assert.equal(k.messages.at(-1).role, 'error')
  assert.match(k.messages.at(-1).content, /Verbindungsfehler/)
  assert.equal(k.isLoading, false)
})

await test('Absenden: Eingabe gekürzt und geleert; leer oder während des Ladens nichts', async () => {
  const k = komponente({ einwilligung: '1' })
  const feld = { style: { height: '120px' } }
  k.$refs.chatInput = feld
  antworten = [{ response: 'Ok' }]
  k.input = '  Frage  '
  k.handleSubmit()
  await new Promise((fertig) => setImmediate(fertig))
  assert.equal(anfragen.length, 1)
  assert.equal(anfragen[0].nutzlast.message, 'Frage')
  assert.equal(k.input, '')
  assert.equal(feld.style.height, '44px')

  k.input = '   '
  k.handleSubmit()
  k.isLoading = true
  k.input = 'Noch eine'
  k.handleSubmit()
  assert.equal(anfragen.length, 1)
  assert.equal(k.input, 'Noch eine')
})

await test('Restzahl in Worten: die knappere Grenze aus Tag und Woche', () => {
  const k = komponente()
  const text = (heute, woche) => {
    k.remainingToday = heute
    k.remainingWeek = woche
    return k.restText()
  }
  assert.equal(text(5, null), 'Noch 5 Fragen heute.')
  assert.equal(text(5, 5), 'Noch 5 Fragen heute.')
  assert.equal(text(1, 9), 'Noch 1 Frage heute.')
  assert.equal(text(0, 9), 'Heute sind keine Fragen mehr möglich.')
  assert.equal(text(19, 2), 'Noch 2 Fragen diese Woche.')
  assert.equal(text(19, 1), 'Noch 1 Frage diese Woche.')
  assert.equal(text(19, 0), 'Diese Woche sind keine Fragen mehr möglich.')
  assert.equal(text(0, 0), 'Diese Woche sind keine Fragen mehr möglich.')
  assert.equal(k.rest(), 0)
})

await test('Eingabetaste sendet; mit Umschalttaste oder während der Zeicheneingabe nicht', async () => {
  const k = komponente({ einwilligung: '1' })
  antworten = [{ response: 'Ok' }]
  k.input = 'Frage'
  let verhindert = 0
  const taste = (zusatz) => ({ shiftKey: false, isComposing: false, preventDefault: () => verhindert++, ...zusatz })
  k.eingabetaste(taste({ shiftKey: true }))
  k.eingabetaste(taste({ isComposing: true }))
  assert.equal(anfragen.length, 0)
  assert.equal(verhindert, 0)
  k.eingabetaste(taste())
  await new Promise((fertig) => setImmediate(fertig))
  assert.equal(anfragen.length, 1)
  assert.equal(verhindert, 1)
})

console.log(`\n${passed} bestanden, ${failed} fehlgeschlagen`)
process.exit(failed > 0 ? 1 : 0)
