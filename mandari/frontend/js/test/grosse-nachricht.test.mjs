/**
 * Tests für zu große Nachrichten des Editors (`frontend/editor/collaboration.ts`).
 *
 * Der Server nimmt Nachrichten nur bis zu einer Grenze an (Daphne `--websocket-max-message-size`) und schließt bei
 * mehr die Verbindung. Der Provider verband dann neu und sendete dieselbe Nachricht wieder; gesichert wurde nie. Eine
 * zu große Nachricht bleibt deshalb ungesendet, `onZuGross` meldet es, und `flush()` sagt sofort „nicht gesichert“.
 *
 * Ausführen mit: npm run test:speichern
 */

import { execSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import assert from 'node:assert/strict'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const ziel = join(here, 'build', 'collaboration-gross.cjs')
execSync(
  `npx esbuild frontend/editor/collaboration.ts --bundle --format=cjs --platform=node --log-level=error --outfile="${ziel}"`,
  { cwd: projectRoot, stdio: 'inherit' },
)

// Kein `document`: Die Editor-Bibliotheken fragen beim Laden den Browser ab, sobald es eines gibt
globalThis.window = globalThis
globalThis.location = { reload: () => {} }

class Verbindung {
  static OPEN = 1
  static alle = []

  constructor(url) {
    this.url = url
    this.readyState = 0
    this.gesendet = []
    Verbindung.alle.push(this)
  }

  send(daten) {
    this.gesendet.push(daten)
  }

  close() {
    this.readyState = 3
  }

  annehmen() {
    this.readyState = 1
    this.onopen?.()
  }
}
Object.defineProperty(globalThis, 'WebSocket', { value: Verbindung, configurable: true, writable: true })

const require = createRequire(import.meta.url)
const { initCollaboration, MAX_NACHRICHT_BYTES } = require(ziel)

const GRENZE = 2000

function editor() {
  Verbindung.alle.length = 0
  const zuGross = []
  const collab = initCollaboration({
    wsUrl: 'ws://test/ws/documents/1/',
    user: { name: 'Test', color: '#000000' },
    autoSave: false,
    onZuGross: (bytes) => zuGross.push(bytes),
    maxNachrichtBytes: GRENZE,
  })
  const verbindung = Verbindung.alle[0]
  verbindung.annehmen()
  return { collab, zuGross, verbindung }
}

const typen = (verbindung) => verbindung.gesendet.map((n) => JSON.parse(n).type)
const bestaetigen = (verbindung) =>
  verbindung.onmessage?.({ data: JSON.stringify({ type: 'yjs_saved', content_hash: 'abc' }) })
const warte = (ms) => new Promise((fertig) => setTimeout(fertig, ms))

let bestanden = 0
async function pruefe(name, fn) {
  await fn()
  bestanden += 1
  console.log(`  OK   ${name}`)
}

await pruefe('Die Grenze passt zum Server (16 MB, docker-entrypoint.sh)', () => {
  assert.equal(MAX_NACHRICHT_BYTES, 16 * 1024 * 1024)
})

await pruefe('Kleine Änderungen und Sicherungen gehen wie bisher über die Verbindung', async () => {
  const { collab, zuGross, verbindung } = editor()
  collab.ydoc.getText('t').insert(0, 'kurz')
  assert.ok(typen(verbindung).includes('yjs_sync'))
  const sicherung = collab.flush(30)
  assert.equal(typen(verbindung).at(-1), 'yjs_save')
  assert.equal(await sicherung, false, 'ohne Bestätigung des Servers nach Ablauf der Wartezeit nicht gesichert')
  assert.deepEqual(zuGross, [])
  collab.destroy()
})

await pruefe('Zu große Änderung: ungesendet, gemeldet, die Verbindung bleibt', async () => {
  const { collab, zuGross, verbindung } = editor()
  const vorher = verbindung.gesendet.length
  // Umlaute zählen in UTF-8 doppelt: knapp unter der Grenze in Zeichen, darüber in Bytes
  collab.ydoc.getText('t').insert(0, 'ä'.repeat(900))
  assert.equal(verbindung.gesendet.length, vorher, 'nichts gesendet')
  assert.equal(zuGross.length, 1)
  assert.ok(zuGross[0] > GRENZE)
  assert.equal(verbindung.readyState, 1, 'die Verbindung steht weiter')
  assert.equal(Verbindung.alle.length, 1, 'kein neuer Verbindungsversuch')

  // Die Sicherung ist ebenso zu groß: flush meldet sofort „nicht gesichert“, ohne die Wartezeit abzuwarten
  const beginn = Date.now()
  assert.equal(await collab.flush(5000), false)
  assert.ok(Date.now() - beginn < 1000)
  assert.ok(!typen(verbindung).includes('yjs_save'))
  assert.equal(zuGross.length, 2)
  collab.destroy()
})

await pruefe('Ergebnis je Versuch: zu groß, verkleinert ohne Bestätigung offen, mit Bestätigung gesichert', async () => {
  const { collab, verbindung } = editor()
  const text = collab.ydoc.getText('t')
  text.insert(0, 'ä'.repeat(900))
  assert.equal(await collab.flushErgebnis(5000), 'zu_gross', 'zu groß: sofort, ohne Wartezeit')

  // Verkleinert: Die Sicherung geht hinaus, die Bestätigung bleibt aus. Das ist eine Störung (wiederholen), kein
  // Größenfehler, auch wenn der frühere Stand zu groß war
  text.delete(0, 850)
  assert.equal(await collab.flushErgebnis(30), 'offen')
  assert.equal(typen(verbindung).at(-1), 'yjs_save')

  // Mit Bestätigung des Servers gesichert: Die erste Antwort gilt der Sicherung ohne Bestätigung in der Zeit, erst
  // die zweite dieser
  const sicherung = collab.flushErgebnis(1000)
  bestaetigen(verbindung)
  bestaetigen(verbindung)
  assert.equal(await sicherung, 'gesichert')
  collab.destroy()
})

await pruefe('Eine späte Bestätigung gilt ihrer Sicherung, nicht einem späteren flush mit neuerem Stand', async () => {
  const { collab, verbindung } = editor()
  const text = collab.ydoc.getText('t')
  text.insert(0, 'eins')
  assert.equal(await collab.flushErgebnis(20), 'offen', 'keine Bestätigung in der Zeit')

  // Neue Eingabe, neuer flush; dann kommt die Bestätigung der ersten Sicherung
  text.insert(4, ' zwei')
  let ergebnis = null
  const zweite = collab.flushErgebnis(1000).then((e) => (ergebnis = e))
  bestaetigen(verbindung)
  await warte(20)
  assert.equal(ergebnis, null, 'der neuere Stand ist noch nicht bestätigt')

  bestaetigen(verbindung)
  await zweite
  assert.equal(ergebnis, 'gesichert')
  collab.destroy()
})

console.log(`\n${bestanden} Tests bestanden`)
process.exit(0)
