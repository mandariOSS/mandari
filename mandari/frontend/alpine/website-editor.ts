/**
 * Editor für HTML-Felder der Website-Verwaltung (Alpine-Komponente `websiteEditor`, Issue #1961).
 *
 * Markup (templates/work/website/_formular.html): ein Rahmen mit `x-data="websiteEditor"` um das Textfeld des Felds
 * (`<textarea data-website-html="1">`). Der Editor blendet das Textfeld aus und schreibt bei jeder Änderung das HTML
 * hinein; gesendet wird also weiter das Formular. Ohne JavaScript bleibt das Textfeld mit HTML.
 *
 * Erlaubt ist, was die Website-API v2 für Texte annimmt: Absätze, Zwischenüberschriften (h2, h3), fett, kursiv,
 * Listen, Zitate und Links (http, https, mailto). Eingefügtes aus Word oder Webseiten räumt `cleanPastedHtml` auf.
 * Die Website prüft und bereinigt das HTML selbst noch einmal.
 *
 * Knöpfe rufen Methoden ohne Argumente (CSP-Build von Alpine); `aktiv` hält den Zustand für `aria-pressed`.
 */

import { Editor } from '@tiptap/core'
import Link from '@tiptap/extension-link'
import StarterKit from '@tiptap/starter-kit'
import { cleanPastedHtml } from '../editor/paste-cleanup'
import { defineComponent } from '../js/alpine/component'

interface Aktiv {
  fett: boolean
  kursiv: boolean
  h2: boolean
  h3: boolean
  liste: boolean
  nummern: boolean
  zitat: boolean
  link: boolean
}

const LEER: Aktiv = {
  fett: false,
  kursiv: false,
  h2: false,
  h3: false,
  liste: false,
  nummern: false,
  zitat: false,
  link: false,
}

/** Erlaubte Linkziele: Webadressen und E-Mail */
export function linkErlaubt(adresse: string): boolean {
  return /^(https?:\/\/|mailto:)/i.test(adresse.trim())
}

export const websiteEditor = defineComponent(() => {
  let editor: Editor | null = null

  return {
    bereit: false,
    aktiv: { ...LEER } as Aktiv,

    init() {
      const wurzel = this.$el as HTMLElement
      const feld = wurzel.querySelector<HTMLTextAreaElement>('textarea[data-website-html]')
      const flaeche = wurzel.querySelector<HTMLElement>('[data-website-editor]')
      if (!feld || !flaeche) return
      editor = new Editor({
        element: flaeche,
        content: feld.value,
        extensions: [
          StarterKit.configure({
            heading: { levels: [2, 3] },
            codeBlock: false,
            code: false,
            horizontalRule: false,
            // Link stellen wir selbst ein (nur http, https, mailto); Unterstreichen kennt die Website nicht
            link: false,
            underline: false,
          }),
          Link.configure({ openOnClick: false, autolink: true, protocols: ['mailto'], isAllowedUri: linkErlaubt }),
        ],
        editorProps: {
          attributes: {
            class: 'ws-editor-text',
            role: 'textbox',
            'aria-multiline': 'true',
            'aria-labelledby': feld.getAttribute('aria-labelledby') || `${feld.id}-label`,
          },
          transformPastedHTML: cleanPastedHtml,
        },
        onUpdate: ({ editor: e }) => {
          feld.value = e.isEmpty ? '' : e.getHTML()
          feld.dispatchEvent(new Event('input', { bubbles: true }))
        },
        onTransaction: () => this.zustand(),
      })
      feld.hidden = true
      this.bereit = true
      this.zustand()
    },

    destroy() {
      editor?.destroy()
      editor = null
    },

    zustand() {
      if (!editor) return
      this.aktiv = {
        fett: editor.isActive('bold'),
        kursiv: editor.isActive('italic'),
        h2: editor.isActive('heading', { level: 2 }),
        h3: editor.isActive('heading', { level: 3 }),
        liste: editor.isActive('bulletList'),
        nummern: editor.isActive('orderedList'),
        zitat: editor.isActive('blockquote'),
        link: editor.isActive('link'),
      }
    },

    fett() {
      editor?.chain().focus().toggleBold().run()
    },
    kursiv() {
      editor?.chain().focus().toggleItalic().run()
    },
    h2() {
      editor?.chain().focus().toggleHeading({ level: 2 }).run()
    },
    h3() {
      editor?.chain().focus().toggleHeading({ level: 3 }).run()
    },
    liste() {
      editor?.chain().focus().toggleBulletList().run()
    },
    nummern() {
      editor?.chain().focus().toggleOrderedList().run()
    },
    zitat() {
      editor?.chain().focus().toggleBlockquote().run()
    },
    link() {
      if (!editor) return
      if (editor.isActive('link')) {
        editor.chain().focus().unsetLink().run()
        return
      }
      const bisher = String(editor.getAttributes('link').href || 'https://')
      const adresse = window.prompt('Adresse des Links (https://… oder mailto:…)', bisher)
      if (adresse === null) return
      if (!linkErlaubt(adresse)) {
        window.alert('Bitte eine Adresse mit https:// oder mailto: angeben.')
        return
      }
      editor.chain().focus().extendMarkRange('link').setLink({ href: adresse.trim() }).run()
    },
    rueckgaengig() {
      editor?.chain().focus().undo().run()
    },
    wiederholen() {
      editor?.chain().focus().redo().run()
    },
  }
})
