/**
 * Vorlagen in Session (Issue #150): Dokument aus festen Abschnitten der Hausvorlage.
 *
 * Das Dokument besteht nur aus Abschnitten (`abschnitt`). Jeder beginnt mit seiner gesperrten Überschrift
 * (`abschnittTitel`, ein Atom ohne bearbeitbaren Text), danach folgen beliebige Blöcke des Dokumenteditors.
 * Platzhalter (`platzhalter`) sind Atome im Text, die den echten Wert zeigen (Vorlagennummer, Datum …).
 * Der Strukturschutz verwirft jede Änderung, die Abschnitte entfernt, hinzufügt, vertauscht oder umbenennt; nur das
 * Laden des Dokuments darf das (Meta `vorlageStruktur`).
 *
 * HTML wie auf dem Server (apps/session/services/vorlagen_inhalt.py):
 *   <section data-abschnitt="sachverhalt" data-pflicht="true"><h2 data-abschnitt-titel="">Sachverhalt</h2>…</section>
 *   <span data-platzhalter="vorlagennummer">V/0001/2027</span>
 *
 * Ohne Alpine: Editor (frontend/alpine/vorlagen-editor.ts) und Druck (frontend/satz/druck.ts) nutzen dieselben Knoten.
 */

import { Extension, mergeAttributes, Node } from '@tiptap/core'
import Document from '@tiptap/extension-document'
import type { Node as PMNode } from '@tiptap/pm/model'
import { Plugin, PluginKey } from '@tiptap/pm/state'

/** Meta einer Transaktion, die die Abschnitte setzen darf (Laden des Dokuments) */
export const STRUKTUR_META = 'vorlageStruktur'

export interface VorlagenOptionen {
  /** Aktuelle Werte der Platzhalter (Schlüssel → Text); ohne Wert zeigt der Platzhalter den Text aus dem HTML */
  werte?: Record<string, string>
}

const VorlagenDokument = Document.extend({ content: 'abschnitt+' })

const Abschnitt = Node.create({
  name: 'abschnitt',
  group: 'abschnitt',
  content: 'abschnittTitel block+',
  defining: true,
  isolating: true,
  addAttributes() {
    return {
      key: {
        default: '',
        parseHTML: (el: HTMLElement) => el.getAttribute('data-abschnitt') ?? '',
        renderHTML: (attrs: Record<string, unknown>) => ({ 'data-abschnitt': attrs.key }),
      },
      pflicht: {
        default: false,
        parseHTML: (el: HTMLElement) => el.getAttribute('data-pflicht') === 'true',
        renderHTML: (attrs: Record<string, unknown>) => ({ 'data-pflicht': attrs.pflicht ? 'true' : 'false' }),
      },
    }
  },
  parseHTML() {
    return [{ tag: 'section[data-abschnitt]' }]
  },
  renderHTML({ HTMLAttributes }) {
    return ['section', mergeAttributes(HTMLAttributes, { class: 'vorlage-abschnitt' }), 0]
  },
})

const AbschnittTitel = Node.create({
  name: 'abschnittTitel',
  atom: true,
  selectable: false,
  draggable: false,
  addAttributes() {
    return {
      titel: {
        default: '',
        parseHTML: (el: HTMLElement) => (el.textContent ?? '').trim(),
        renderHTML: () => ({}),
      },
    }
  },
  parseHTML() {
    // Vor der Überschrift des StarterKits: h2 mit Kennzeichen ist die gesperrte Überschrift eines Abschnitts
    return [{ tag: 'h2[data-abschnitt-titel]', priority: 60 }]
  },
  renderHTML({ node }) {
    return [
      'h2',
      { 'data-abschnitt-titel': '', contenteditable: 'false', class: 'vorlage-abschnitt-titel' },
      String(node.attrs.titel ?? ''),
    ]
  },
})

const Platzhalter = Node.create<VorlagenOptionen>({
  name: 'platzhalter',
  group: 'inline',
  inline: true,
  atom: true,
  selectable: true,
  addOptions() {
    return { werte: {} }
  },
  addAttributes() {
    return {
      key: {
        default: '',
        parseHTML: (el: HTMLElement) => el.getAttribute('data-platzhalter') ?? '',
        renderHTML: (attrs: Record<string, unknown>) => ({ 'data-platzhalter': attrs.key }),
      },
      wert: {
        default: '',
        parseHTML: (el: HTMLElement) => el.textContent ?? '',
        renderHTML: () => ({}),
      },
    }
  },
  parseHTML() {
    return [{ tag: 'span[data-platzhalter]', priority: 60 }]
  },
  renderHTML({ node, HTMLAttributes }) {
    const key = String(node.attrs.key ?? '')
    const wert = this.options.werte?.[key] ?? String(node.attrs.wert ?? '')
    return ['span', mergeAttributes(HTMLAttributes, { class: 'vorlage-platzhalter' }), wert]
  },
  renderText({ node }) {
    const key = String(node.attrs.key ?? '')
    return this.options.werte?.[key] ?? String(node.attrs.wert ?? '')
  },
})

/** Kennungen und Überschriften der Abschnitte in ihrer Reihenfolge */
export function struktur(doc: PMNode): string {
  const teile: string[] = []
  doc.forEach((abschnitt) => {
    const titel = abschnitt.firstChild?.type.name === 'abschnittTitel' ? String(abschnitt.firstChild.attrs.titel) : '!'
    teile.push(`${abschnitt.type.name}:${String(abschnitt.attrs.key ?? '')}:${titel}`)
  })
  return teile.join('|')
}

const Strukturschutz = Extension.create({
  name: 'strukturschutz',
  addProseMirrorPlugins() {
    return [
      new Plugin({
        key: new PluginKey('strukturschutz'),
        filterTransaction(tr, state) {
          if (!tr.docChanged || tr.getMeta(STRUKTUR_META)) return true
          return struktur(tr.doc) === struktur(state.doc)
        },
      }),
    ]
  },
})

/** Erweiterungen einer Vorlage; dazu das StarterKit ohne eigenes Dokument (`dokumentStarterKit(…, true)`) */
export function vorlagenErweiterungen(optionen: VorlagenOptionen = {}) {
  return [
    VorlagenDokument,
    Abschnitt,
    AbschnittTitel,
    Platzhalter.configure({ werte: optionen.werte ?? {} }),
    Strukturschutz,
  ]
}

/** Abschnitt an der Schreibmarke: Position seines Knotens und seine Kennung; `null` außerhalb */
export function abschnittBei(doc: PMNode, pos: number): { pos: number; key: string } | null {
  const $pos = doc.resolve(Math.min(pos, doc.content.size))
  for (let tiefe = $pos.depth; tiefe > 0; tiefe--) {
    const knoten = $pos.node(tiefe)
    if (knoten.type.name === 'abschnitt') return { pos: $pos.before(tiefe), key: String(knoten.attrs.key) }
  }
  return null
}
