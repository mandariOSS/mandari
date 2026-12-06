// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Tests für die Schritte einer KI-Recherche in Work (`frontend/js/ki-fortschritt.ts`, Issue #1823):
 *
 * - Nach der Antwort leert die Rückfrage ihr Feld nur, wenn darin noch die gesendete Frage steht.
 * - Wird das Formular während der Anfrage entfernt (neue Recherche), endet die Abfrage der Schritte.
 *
 * Ausführen mit: npm run test:alpine-csp
 * (baut ki-fortschritt.ts via esbuild nach CJS; Dokument, Elemente, Zeitgeber und fetch sind Attrappen)
 */

import assert from 'node:assert/strict'
import { execSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const projectRoot = join(here, '..', '..', '..')
const ziel = join(here, 'build', 'ki-fortschritt.cjs')
execSync(`npx esbuild frontend/js/ki-fortschritt.ts --bundle --format=cjs --platform=node --outfile="${ziel}"`, {
  cwd: projectRoot,
  stdio: 'inherit',
})

// ---------- Umgebung ----------

class Element {
  constructor(tag = 'div', { dataset = {}, attribute = [], feld = null } = {}) {
    this.tagName = tag.toUpperCase()
    this.dataset = dataset
    this.attribute = new Set(attribute)
    this.feld = feld
    this.kinder = []
  }
  hasAttribute(name) {
    return this.attribute.has(name)
  }
  append(...kinder) {
    this.kinder.push(...kinder)
  }
  replaceChildren(...kinder) {
    this.kinder = kinder
  }
  querySelector(wahl) {
    if (wahl.includes('input')) return this.feld
    for (const kind of this.kinder) {
      if (kind.tagName === wahl.toUpperCase()) return kind
      const tiefer = kind.querySelector?.(wahl)
      if (tiefer) return tiefer
    }
    return null
  }
}
globalThis.HTMLElement = Element

const lauscher = {}
const bereiche = {}
globalThis.document = {
  body: { addEventListener: (art, fn) => (lauscher[art] = fn) },
  createElement: (tag) => new Element(tag),
  querySelector: (wahl) => bereiche[wahl] ?? null,
}

let naechsteNummer = 1
const zeitgeber = new Map()
globalThis.window = {
  setInterval: (fn) => {
    const nummer = naechsteNummer++
    zeitgeber.set(nummer, fn)
    return nummer
  },
  clearInterval: (nummer) => zeitgeber.delete(nummer),
}
globalThis.fetch = async () => ({ ok: true, json: async () => ({ schritte: [] }) })

const { installKiFortschritt } = createRequire(import.meta.url)(ziel)
installKiFortschritt()

function senden(art, elt, detail = {}) {
  lauscher[art]({ target: elt, detail: { elt, ...detail } })
}

function rueckfrage(text) {
  const feld = { value: text }
  bereiche['#ki-rueckfrage-schritte'] = new Element('div')
  const form = new Element('form', {
    dataset: { fortschritt: '/schritte/', fortschrittZiel: '#ki-rueckfrage-schritte' },
    attribute: ['data-nach-senden-leeren'],
    feld,
  })
  const parameter = {}
  senden('htmx:configRequest', form, { parameters: parameter })
  senden('htmx:beforeRequest', form)
  return { form, feld, parameter }
}

// ---------- Feld leeren ----------

{
  const { form, feld, parameter } = rueckfrage('Was wurde beschlossen?')
  assert.ok(parameter.lauf, 'Jede Anfrage bekommt eine Laufkennung')
  assert.equal(zeitgeber.size, 1, 'Während der Anfrage werden die Schritte abgefragt')
  senden('htmx:afterRequest', form, { successful: true })
  assert.equal(feld.value, '', 'Unverändert: Das Feld wird nach der Antwort geleert')
  assert.equal(zeitgeber.size, 0, 'Mit dem Ende der Anfrage endet die Abfrage')
}

{
  const { form, feld } = rueckfrage('Was wurde beschlossen?')
  feld.value = 'Und was kostet das?'
  senden('htmx:afterRequest', form, { successful: true })
  assert.equal(feld.value, 'Und was kostet das?', 'Weitergeschriebener Text bleibt stehen')
}

{
  const { form, feld } = rueckfrage('Was wurde beschlossen?')
  senden('htmx:afterRequest', form, { successful: false })
  assert.equal(feld.value, 'Was wurde beschlossen?', 'Nach einem Fehler bleibt die Frage zum erneuten Senden')
}

// ---------- Formular entfernt ----------

{
  const { form } = rueckfrage('Wo tagt der Rat?')
  assert.equal(zeitgeber.size, 1)
  senden('htmx:beforeCleanupElement', new Element('div'))
  assert.equal(zeitgeber.size, 1, 'Andere entfernte Elemente beenden nichts')
  senden('htmx:beforeCleanupElement', form)
  assert.equal(zeitgeber.size, 0, 'Wird das Formular entfernt, endet die Abfrage der Schritte')
}

console.log('ki-fortschritt: alle Prüfungen bestanden')
