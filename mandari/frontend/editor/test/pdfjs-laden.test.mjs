/**
 * Tests für die Wahl des pdf.js-Builds (`frontend/editor/pdfjs-laden.ts`).
 *
 * Der moderne Build ruft neueste Funktionen ohne Ersatz auf (Safari vor 26.2 zeigte in der Sitzungsvorbereitung
 * keine Unterlagen). Fehlt eine, lädt `ladePdfJs` den Legacy-Build mit core-js-Ersatz.
 *
 * - `modernerBuildMoeglich` erkennt fehlende Funktionen.
 * - Jede Funktion, die der Legacy-Build ersetzt, ist geprüft oder bewusst ausgenommen: Kommt mit einem Update von
 *   pdf.js ein neuer Ersatz dazu, schlägt der Test an, bis die Prüfung ergänzt ist.
 *
 * Ausführen mit: npm run test:satz
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const outFile = join(here, 'build', 'pdfjs-laden.cjs')

execSync(
  `npx esbuild frontend/editor/pdfjs-laden.ts --bundle --format=cjs --platform=node --log-level=error --external:pdfjs-dist --external:pdfjs-dist/* --outfile="${outFile}"`,
  { cwd: projectRoot, stdio: 'inherit' },
)

const require = createRequire(import.meta.url)
const { modernerBuildMoeglich } = require(outFile)

/** Umgebung, in der alle Funktionen des modernen Builds vorhanden sind (Nachbildung, unabhängig von Node). */
function vollstaendig() {
  const f = () => {}
  return {
    Map: { prototype: { getOrInsertComputed: f } },
    WeakMap: { prototype: { getOrInsertComputed: f } },
    Math: { sumPrecise: f },
    Promise: { try: f },
    URL: { parse: f },
    Uint8Array: { fromBase64: f, prototype: { toHex: f } },
    Set: { prototype: { union: f } },
    Iterator: { prototype: { map: f } },
  }
}

assert.equal(modernerBuildMoeglich(vollstaendig()), true, 'alle Funktionen da: moderner Build')

// Safari 18.x bis 26.1: Map-Upsert und Math.sumPrecise fehlen
const safari18 = vollstaendig()
delete safari18.Map.prototype.getOrInsertComputed
delete safari18.WeakMap.prototype.getOrInsertComputed
delete safari18.Math.sumPrecise
assert.equal(modernerBuildMoeglich(safari18), false, 'Safari vor 26.2: Legacy-Build')

for (const [besitzer, name] of [
  ['Map', 'getOrInsertComputed'],
  ['Math', 'sumPrecise'],
  ['Promise', 'try'],
  ['URL', 'parse'],
  ['Uint8Array', 'fromBase64'],
  ['Iterator', 'map'],
]) {
  const u = vollstaendig()
  const ziel = name in u[besitzer] ? u[besitzer] : u[besitzer].prototype
  delete ziel[name]
  assert.equal(modernerBuildMoeglich(u), false, `ohne ${besitzer}.${name}: Legacy-Build`)
}
const ohneIterator = vollstaendig()
delete ohneIterator.Iterator
assert.equal(modernerBuildMoeglich(ohneIterator), false, 'ohne Iterator: Legacy-Build')

// Ersatz im Legacy-Build: jede Funktion geprüft oder bewusst ausgenommen
const legacy = join(projectRoot, 'node_modules', 'pdfjs-dist', 'legacy', 'build')
const module = new Set()
for (const datei of ['pdf.mjs', 'pdf.worker.mjs']) {
  for (const treffer of readFileSync(join(legacy, datei), 'utf8').matchAll(/core-js\/modules\/([a-z0-9.-]+)\.js/g)) {
    module.add(treffer[1])
  }
}
assert.ok(module.size > 0, 'Legacy-Build bringt core-js-Ersatz mit')
/**
 * Von `modernerBuildMoeglich` erfasst: je Gruppe prüft sie einen Stellvertreter, den alle Browser zusammen mit den
 * übrigen Funktionen der Gruppe eingeführt haben. Bewusst als vollständige Liste der Namen: Ein neues Modul, auch
 * eines aus einer bekannten Gruppe, fällt auf und muss hier mit Blick auf die Prüfung eingetragen werden.
 */
const geprueft = new Set([
  'es.map.get-or-insert',
  'es.map.get-or-insert-computed',
  'es.weak-map.get-or-insert',
  'es.weak-map.get-or-insert-computed',
  'es.math.sum-precise',
  'es.promise.try',
  'web.url.parse',
  'es.uint8-array.from-base64',
  'es.uint8-array.set-from-base64',
  'es.uint8-array.set-from-hex',
  'es.uint8-array.to-base64',
  'es.uint8-array.to-hex',
  'es.set.difference.v2',
  'es.set.intersection.v2',
  'es.set.is-disjoint-from.v2',
  'es.set.is-subset-of.v2',
  'es.set.is-superset-of.v2',
  'es.set.symmetric-difference.v2',
  'es.set.union.v2',
  'es.iterator.constructor',
  'es.iterator.drop',
  'es.iterator.every',
  'es.iterator.filter',
  'es.iterator.find',
  'es.iterator.flat-map',
  'es.iterator.for-each',
  'es.iterator.map',
  'es.iterator.some',
  'es.iterator.take',
  'es.iterator.to-array',
])
/** Ältere Funktionen bzw. Fehlerkorrekturen, die jeder Browser mit dem modernen Build hat */
const ausgenommen = new Set([
  'es.array.includes',
  'es.array.push',
  'es.json.parse',
  'es.json.stringify',
  'es.typed-array.with',
  'web.dom-exception.stack',
  'web.self',
])
const offen = [...module].filter((m) => !ausgenommen.has(m) && !geprueft.has(m))
assert.deepEqual(offen, [], `Neuer Ersatz im Legacy-Build von pdf.js, Prüfung in pdfjs-laden.ts ergänzen: ${offen}`)

console.log('pdfjs-laden: alle Tests bestanden')
