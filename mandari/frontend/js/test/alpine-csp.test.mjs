/**
 * Alpine-Ausdrücke in den Templates, die der CSP-Build von Alpine nicht ausführen kann (Issue #172).
 *
 * Der CSP-Build (`@alpinejs/csp`) wertet Ausdrücke ohne `eval` mit einem eigenen Parser aus. Er kennt nur
 * einzelne Ausdrücke: keine Anweisungsfolgen, kein `if`, keine Pfeilfunktionen, keine Template-Literale,
 * kein `??`/`?.`/`+=`/`typeof`/`new`, keine Methoden in Inline-`x-data`. Globale Namen (`window`,
 * `localStorage`, `JSON`, `Math` …) stehen nicht im Gültigkeitsbereich, Zuweisungen an DOM-Eigenschaften
 * sind gesperrt, `x-html` ist abgeschaltet. Solche Ausdrücke laufen erst im Browser auf einen Fehler.
 *
 * Diese Prüfung lässt den Parser des Builds über jedes Alpine-Attribut der Templates laufen und zählt je
 * Datei, was er nicht ausführen könnte. Die Zahl je Datei darf nur sinken (Ratchet); die Baseline steht in
 * `scripts/alpine_csp_baseline.json`. Neue Templates kommen ohne Funde aus (Muster:
 * docs/ENGINEERING_STANDARDS.md, Abschnitt 5.2).
 *
 * Ausführen mit: npm run test:alpine-csp            (prüfen)
 *                npm run test:alpine-csp -- --liste (alle Funde ausgeben)
 *                npm run test:alpine-csp -- --update (Baseline nach Verbesserungen nachziehen)
 */

import assert from 'node:assert/strict'
import { readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

// Der Parser des CSP-Builds liegt nur als ES-Modul-Quelle in einem CommonJS-Paket: als data:-Modul laden.
// Er importiert nichts, ist also für sich lauffähig.
const parserQuelle = readFileSync(createRequire(import.meta.url).resolve('@alpinejs/csp/src/parser.js'))
const { Parser, Tokenizer } = await import(`data:text/javascript;base64,${parserQuelle.toString('base64')}`)

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const repoRoot = join(projectRoot, '..')
const templates = join(projectRoot, 'templates')
const baselinePfad = join(repoRoot, 'scripts', 'alpine_csp_baseline.json')

// Direktiven ohne Ausdruck (Name, Klassen oder Selektor statt JavaScript)
const OHNE_AUSDRUCK = new Set(['ref', 'transition', 'cloak', 'ignore', 'teleport', 'collapse', 'anchor'])
// Direktiven mit Ausdruck (Alpine-Kern, die eingebundenen Plugins Focus und Collapse, eigene Direktiven)
const MIT_AUSDRUCK = new Set([
  'data',
  'init',
  'show',
  'if',
  'text',
  'html',
  'on',
  'bind',
  'model',
  'modelable',
  'effect',
  'for',
  'id',
  'trap',
  'ki-html', // eigene Direktiven (frontend/js/alpine/csp-helfer.ts)
  'server-html',
  'bereinigt-html',
])

// Namen, die im CSP-Build nicht im Gültigkeitsbereich stehen. Bewusst ohne Namen, die auch Komponentenzustand
// sein können (`open`, `close`, `focus`, `name`, `status` …): Die Prüfung soll keine Fehlalarme liefern.
const GLOBALE = new Set([
  'window',
  'document',
  'globalThis',
  'self',
  'top',
  'parent',
  'frames',
  'opener',
  'localStorage',
  'sessionStorage',
  'indexedDB',
  'location',
  'history',
  'navigator',
  'screen',
  'alert',
  'confirm',
  'prompt',
  'JSON',
  'Math',
  'Date',
  'Number',
  'String',
  'Boolean',
  'Object',
  'Array',
  'Symbol',
  'BigInt',
  'RegExp',
  'Error',
  'Promise',
  'Map',
  'Set',
  'WeakMap',
  'Intl',
  'Reflect',
  'Proxy',
  'parseInt',
  'parseFloat',
  'isNaN',
  'isFinite',
  'encodeURIComponent',
  'decodeURIComponent',
  'encodeURI',
  'decodeURI',
  'setTimeout',
  'setInterval',
  'clearTimeout',
  'clearInterval',
  'requestAnimationFrame',
  'cancelAnimationFrame',
  'queueMicrotask',
  'structuredClone',
  'console',
  'fetch',
  'FormData',
  'URL',
  'URLSearchParams',
  'Blob',
  'FileReader',
  'CustomEvent',
  'Event',
  'matchMedia',
  'getComputedStyle',
  'scrollTo',
  'scrollBy',
  'scrollX',
  'scrollY',
  'innerWidth',
  'innerHeight',
  'crypto',
  'performance',
  'eval',
  'Function',
  'this',
  // eigene globale Funktionen und Bibliotheken (frontend/js/main.ts, htmx-setup.ts, motion-tracking.ts)
  'htmx',
  'Alpine',
  'lucide',
  'showToast',
  'confirmAction',
  'bereinigeKiHtml',
  'kiMarkdownHtml',
  'mandariMotionMeta',
  'mandariApprovalRequest',
  'mandariApprovalDecide',
  'MandariEditor',
])

// Im Evaluator des CSP-Builds gesperrte Eigenschaften (node_modules/@alpinejs/csp/src/parser.js)
const GESPERRT = new Set([
  'constructor',
  'prototype',
  '__proto__',
  '__defineGetter__',
  '__defineSetter__',
  'insertAdjacentHTML',
  'insertAdjacentElement',
  'insertAdjacentText',
  'setAttribute',
  'setAttributeNS',
  'setAttributeNode',
  'setAttributeNodeNS',
  'createElement',
  'createElementNS',
  'createDocumentFragment',
  'createContextualFragment',
  'appendChild',
  'insertBefore',
  'replaceChild',
])

// Magics, hinter denen DOM-Objekte stehen: Zuweisungen an ihre Eigenschaften sperrt der CSP-Build
const DOM_WURZELN = new Set(['$el', '$refs', '$event', '$root'])

const KOMMENTAR = /<!--[\s\S]*?-->|\{%\s*comment\s*%\}[\s\S]*?\{%\s*endcomment\s*%\}/g
const DJANGO = /\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\}|\{#[\s\S]*?#\}/g
const PLATZHALTER = /\u0001(\d+)\n*\u0002/g
const TAG = /<([a-zA-Z][\w.:-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>/g
// Vor dem Namen Leerraum oder das Ende eines Django-Tags (`{% if x %}@click="…"{% endif %}`)
const ATTRIBUT = /(?:^|[\s\u0002])([^\s"'=<>/\u0001\u0002]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g
const ENTITAETEN = { '&quot;': '"', '&#34;': '"', '&#39;': "'", '&apos;': "'", '&lt;': '<', '&gt;': '>' }

function htmlDateien(verzeichnis, ergebnis = [], endung = '.html') {
  for (const eintrag of readdirSync(verzeichnis, { withFileTypes: true })) {
    const pfad = join(verzeichnis, eintrag.name)
    if (eintrag.isDirectory()) htmlDateien(pfad, ergebnis, endung)
    else if (eintrag.name.endsWith(endung)) ergebnis.push(pfad)
  }
  return ergebnis
}

let registriert = null
/**
 * Namen, die per `Alpine.data('name', …)` registriert sind (TypeScript unter frontend/ und Inline-Skripte der
 * Templates). Nur diese findet `x-data="name"` im CSP-Build; globale Funktionen aus Inline-Skripten nicht.
 */
function registrierteKomponenten() {
  if (registriert) return registriert
  registriert = new Set()
  const dateien = [...htmlDateien(join(projectRoot, 'frontend'), [], '.ts'), ...htmlDateien(templates)]
  for (const datei of dateien) {
    for (const treffer of readFileSync(datei, 'utf8').matchAll(/Alpine\.data\(\s*['"]([\w$]+)['"]/g)) {
      registriert.add(treffer[1])
    }
  }
  return registriert
}

/** `x-data="name"` bzw. `x-data="name(…)"`: Name der Komponente, sonst null (Objektliteral). */
function komponentenName(baum) {
  if (baum.type === 'Identifier') return baum.name
  if (baum.type === 'CallExpression' && baum.callee.type === 'Identifier') return baum.callee.name
  return null
}

/**
 * Django-Tags maskieren und HTML-Kommentare leeren (Zeilenumbrüche bleiben erhalten, damit die Zeilennummern
 * stimmen). Kommentare zeigen oft Beispiel-Markup, das Alpine nie auswertet.
 */
function maskieren(text) {
  const originale = []
  const ohneKommentare = text.replace(KOMMENTAR, (k) => k.replace(/[^\n]/g, ' '))
  const maskiert = ohneKommentare.replace(DJANGO, (tag) => {
    originale.push(tag)
    return `\u0001${originale.length - 1}${'\n'.repeat((tag.match(/\n/g) || []).length)}\u0002`
  })
  return { maskiert, originale }
}

/**
 * Ausdruck mit Django-Tags in einen prüfbaren Ausdruck überführen: Ausgaben (`{{ }}`, `{% url %}` …) werden
 * zum Namen `__dj`, bei `{% if %}`/`{% for %}` zählt der erste Zweig, Kommentare fallen weg.
 */
function entmaskieren(wert, originale) {
  let ergebnis = ''
  let ueberspringen = 0 // Tiefe, ab der ein else-Zweig übersprungen wird
  let tiefe = 0
  let rest = 0
  for (const treffer of wert.matchAll(PLATZHALTER)) {
    if (!ueberspringen) ergebnis += wert.slice(rest, treffer.index)
    rest = treffer.index + treffer[0].length
    const tag = originale[Number(treffer[1])]
    if (tag.startsWith('{#')) continue
    if (tag.startsWith('{{')) {
      if (!ueberspringen) ergebnis += '__dj'
      continue
    }
    const name = tag.slice(2, -2).trim().split(/\s+/)[0]
    if (/^(if|ifchanged|for|with|block|spaceless|autoescape|filter|localize|blocktranslate|blocktrans)$/.test(name)) {
      tiefe += 1
    } else if (/^(elif|else|empty|plural)$/.test(name)) {
      if (!ueberspringen) ueberspringen = tiefe
    } else if (/^end/.test(name)) {
      if (ueberspringen === tiefe) ueberspringen = 0
      tiefe -= 1
    } else if (!ueberspringen) {
      ergebnis += '__dj'
    }
  }
  if (!ueberspringen) ergebnis += wert.slice(rest)
  return ergebnis.replace(/&(?:quot|#34|#39|apos|lt|gt);/g, (e) => ENTITAETEN[e]).replace(/&amp;/g, '&')
}

/** Attributname → Direktive ohne Präfix (`on`, `bind`, `data` …) oder null, wenn es kein Alpine-Attribut ist. */
function direktive(name, cottonTag) {
  if (name.startsWith('@')) return 'on'
  if (name.startsWith('::')) return 'bind' // django-cotton: `::class` wird zu `:class`
  if (name.startsWith(':')) return cottonTag ? null : 'bind' // in Cotton-Tags ist `:prop` eine Template-Bindung
  if (!name.startsWith('x-')) return null
  const basis = name.slice(2).split(/[:.]/)[0]
  if (OHNE_AUSDRUCK.has(basis)) return null
  return MIT_AUSDRUCK.has(basis) ? basis : null
}

function parse(ausdruck) {
  return new Parser(new Tokenizer(ausdruck).tokenize()).parse()
}

/** Probleme im Syntaxbaum: globale Namen, gesperrte Eigenschaften, Zuweisungen an DOM-Objekte. */
function baumPruefen(knoten, funde) {
  if (!knoten || typeof knoten !== 'object') return
  if (Array.isArray(knoten)) {
    for (const k of knoten) baumPruefen(k, funde)
    return
  }
  switch (knoten.type) {
    case 'Identifier':
      if (GLOBALE.has(knoten.name)) funde.add(`globaler Name „${knoten.name}“`)
      return
    case 'MemberExpression':
      baumPruefen(knoten.object, funde)
      if (knoten.computed) baumPruefen(knoten.property, funde)
      else if (GESPERRT.has(knoten.property.name)) funde.add(`gesperrte Eigenschaft „${knoten.property.name}“`)
      return
    case 'AssignmentExpression':
    case 'UpdateExpression': {
      const ziel = knoten.left ?? knoten.argument
      if (ziel?.type === 'MemberExpression') {
        let wurzel = ziel
        while (wurzel.type === 'MemberExpression') wurzel = wurzel.object
        // `$event.detail.x = …` trifft ein gewöhnliches Objekt (htmx-Konfiguration); tiefer (`detail.elt.…`) kann DOM sein
        const kette = []
        for (let k = ziel; k.type === 'MemberExpression'; k = k.object) kette.unshift(k.computed ? '' : k.property.name)
        const istDetail =
          wurzel.type === 'Identifier' && wurzel.name === '$event' && kette[0] === 'detail' && kette.length === 2
        if (wurzel.type === 'Identifier' && DOM_WURZELN.has(wurzel.name) && !istDetail) {
          funde.add('Zuweisung an ein DOM-Objekt')
        }
      }
      break
    }
    case 'Property':
      if (knoten.computed) baumPruefen(knoten.key, funde)
      baumPruefen(knoten.value, funde)
      return
  }
  for (const [schluessel, wert] of Object.entries(knoten)) {
    if (schluessel !== 'type') baumPruefen(wert, funde)
  }
}

/** Ausdruck einer Direktive prüfen; liefert die Gründe, warum der CSP-Build ihn nicht ausführen kann. */
export function ausdruckPruefen(art, ausdruck) {
  if (art === 'html') return ['x-html ist im CSP-Build abgeschaltet']
  let text = ausdruck.trim()
  if (!text) return []
  if (art === 'for') {
    const teile = text.match(/^[\s\S]*?\s+(?:in|of)\s+([\s\S]*)$/)
    if (!teile) return ['x-for ohne „in“']
    text = teile[1]
  }
  const funde = new Set()
  try {
    const baum = parse(text)
    baumPruefen(baum, funde)
    const name = art === 'data' ? komponentenName(baum) : null
    if (name && name !== '__dj' && !registrierteKomponenten().has(name)) {
      funde.add(`x-data „${name}“ nicht per Alpine.data registriert`)
    }
    // x-model schreibt über `<ausdruck> = __placeholder` zurück (auch das darf kein DOM-Objekt treffen)
    if (art === 'model') baumPruefen(parse(`${text} = __placeholder`), funde)
  } catch (fehler) {
    funde.add(`Syntax: ${fehler.message}`)
  }
  return [...funde]
}

/** Alle Funde einer Template-Datei: Liste aus { zeile, attribut, ausdruck, gruende }. */
export function dateiPruefen(text) {
  const { maskiert, originale } = maskieren(text)
  const funde = []
  for (const tag of maskiert.matchAll(TAG)) {
    const tagname = tag[1].toLowerCase()
    if (tagname === 'c-vars') continue
    const cottonTag = tagname.startsWith('c-')
    for (const attr of tag[2].matchAll(ATTRIBUT)) {
      const art = direktive(attr[1], cottonTag)
      if (!art) continue
      const roh = attr[2] ?? attr[3]
      const ausdruck = entmaskieren(roh, originale)
      const gruende = ausdruckPruefen(art, ausdruck)
      // Ausdrücke an <iframe> und <script> wertet der CSP-Build gar nicht aus (evaluator.js)
      if (tagname === 'iframe' || tagname === 'script') gruende.push(`Ausdruck an <${tagname}>`)
      if (gruende.length) {
        const versatz = tag.index + 1 + tag[1].length + attr.index + attr[0].indexOf(attr[1])
        const zeile = maskiert.slice(0, versatz).split('\n').length
        funde.push({ zeile, attribut: attr[1], ausdruck: ausdruck.replace(/\s+/g, ' ').trim(), gruende })
      }
    }
  }
  return funde
}

/** Prüfung der Prüfung: Ändert ein Alpine-Update den Parser, fällt das hier auf statt in einer stillen Zählung. */
function selbstpruefung() {
  const tauglich = [
    ['on', 'open = !open'],
    ['on', "$dispatch('open-item-panel', { id: 'x' })"],
    ['on', '$event.detail.successful && (showModal = false)'],
    ['for', '(eintrag, i) in eintraege'],
    ['data', "{ offen: false, liste: [1, 2], name: '' }"],
    ['bind', "aktiv ? 'a' : 'b'"],
    ['model', 'form.titel'],
  ]
  const untauglich = [
    ['on', 'a(); b()'],
    ['on', 'if (a) b()'],
    ['init', "$watch('x', wert => speichern(wert))"],
    ['bind', '`/work/${slug}/`'],
    ['bind', "localStorage.getItem('x')"],
    ['on', "$el.value = ''"],
    ['data', '{ zaehle() { return 1 } }'],
    ['show', 'liste?.length'],
    ['html', 'inhalt'],
    ['model', '$refs.feld.value'],
  ]
  for (const [art, ausdruck] of tauglich) {
    assert.deepEqual(ausdruckPruefen(art, ausdruck), [], `fälschlich gemeldet: ${art}="${ausdruck}"`)
  }
  for (const [art, ausdruck] of untauglich) {
    assert.ok(ausdruckPruefen(art, ausdruck).length > 0, `nicht erkannt: ${art}="${ausdruck}"`)
  }
  const html = [
    '<div x-data="{ a: {% if x %}true{% else %}false{% endif %}, b: \'{{ wert|escapejs }}\' }">',
    '<c-ui.button :field="form.email" ::aria-expanded="offen.toString()" @click="offen = !offen">',
    '<!-- <div @click="a(); b()"> -->',
    '<iframe :src="adresse"></iframe>',
    '<span {% if x %}@click="a(); b()"{% endif %}></span>',
  ].join('\n')
  const funde = dateiPruefen(html)
  assert.deepEqual(
    funde.map((f) => [f.zeile, f.attribut]),
    [
      [4, ':src'],
      [5, '@click'],
    ],
    `Template-Beispiel falsch ausgewertet: ${JSON.stringify(funde)}`,
  )
}

function main(argv) {
  selbstpruefung()
  const ergebnis = {}
  const alle = []
  let geprueft = 0
  for (const datei of htmlDateien(templates)) {
    const rel = relative(projectRoot, datei).split(sep).join('/')
    const funde = dateiPruefen(readFileSync(datei, 'utf8'))
    geprueft += 1
    if (funde.length) ergebnis[rel] = funde.length
    for (const fund of funde) alle.push({ datei: rel, ...fund })
  }
  const gesamt = alle.length
  const sortiert = Object.fromEntries(Object.entries(ergebnis).sort(([a], [b]) => a.localeCompare(b)))

  if (argv.includes('--liste')) {
    for (const f of alle) console.log(`${f.datei}:${f.zeile}  ${f.attribut}="${f.ausdruck}"\n    → ${f.gruende.join('; ')}`)
  }
  if (argv.includes('--update')) {
    writeFileSync(baselinePfad, `${JSON.stringify({ gesamt, dateien: sortiert }, null, 2)}\n`)
    console.log(`Baseline geschrieben: ${gesamt} Ausdrücke in ${Object.keys(sortiert).length} Templates`)
    return 0
  }

  const baseline = JSON.parse(readFileSync(baselinePfad, 'utf8'))
  const mehr = []
  for (const [rel, anzahl] of Object.entries(sortiert)) {
    const erlaubt = baseline.dateien[rel] ?? 0
    if (anzahl > erlaubt) mehr.push(`${rel}: ${anzahl} (Baseline ${erlaubt})`)
  }
  if (mehr.length) {
    console.error('Alpine-Ausdrücke, die der CSP-Build nicht ausführen kann, haben zugenommen:')
    for (const zeile of mehr) console.error(`  ${zeile}`)
    for (const f of alle.filter((f) => mehr.some((m) => m.startsWith(`${f.datei}:`)))) {
      console.error(`  ${f.datei}:${f.zeile}  ${f.attribut}="${f.ausdruck}"\n      → ${f.gruende.join('; ')}`)
    }
    console.error('Muster für CSP-taugliche Ausdrücke: docs/ENGINEERING_STANDARDS.md, Abschnitt 5.2')
    return 1
  }
  console.log(`✓ ${gesamt} Alpine-Ausdrücke ohne CSP-Build-Tauglichkeit (Baseline ${baseline.gesamt}), ${geprueft} Templates geprüft`)
  if (gesamt < baseline.gesamt) {
    console.log('Hinweis: weniger als in der Baseline – nachziehen mit: npm run test:alpine-csp -- --update')
  }
  return 0
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  process.exitCode = main(process.argv.slice(2))
}
