/**
 * Druck der Satz-Kette (Issue #1584): Vite-Einstieg der Druckansicht (templates/satz/druck.html).
 *
 * Setzt den Text mit denselben Erweiterungen und derselben Kette wie die Seitenansicht des Editors, nur ohne Lücke
 * zwischen den Seiten und ohne Briefpapier-Bild (das legt der Server als Vektor unter das PDF). Danach meldet die Seite
 * `window.satzFertig = true`; darauf wartet die PDF-Erzeugung (headless Chromium, apps/common/pdf_chromium.py).
 * Scheitert der Satz, wirft die Seite einen Fehler in die Konsole: Die Erzeugung bricht dann ab und der Server nimmt
 * den bisherigen Weg.
 */

import { Editor } from '@tiptap/core'
import { dokumentErweiterungen, dokumentStarterKit } from '../editor/basis'
import { vorlagenErweiterungen } from '../editor/vorlage'
import { SatzSteuerung } from './steuerung'
import type { SatzKonfig } from './vertrag'

declare global {
  interface Window {
    satzFertig?: boolean
    satzSeiten?: number
  }
}

async function setzen(): Promise<void> {
  const konfigEl = document.getElementById('satz-konfig')
  const inhaltEl = document.getElementById('satz-inhalt') as HTMLTemplateElement | null
  const rahmen = document.getElementById('editor-container')
  if (!konfigEl?.textContent || !inhaltEl || !rahmen) throw new Error('Druckansicht unvollständig')
  const konfig = JSON.parse(konfigEl.textContent) as SatzKonfig
  // Druckseite so hoch wie die Bögen der Kette. Ein treu übernommenes PDF behält die Größe seines Originals (etwa
  // 297,04 statt 297 mm), und Chromium teilt die Seiten im Druck an ganzen Pixeln: Die Bögen bekommen deshalb genau
  // diese Höhe. Sonst wanderte der Inhalt mit jeder Seite um den Unterschied, über viele Seiten um Zeilen. Die Breite
  // bleibt, wie sie ist: Von ihr hängt der Zeilenumbruch ab.
  const pxJeMm = 96 / 25.4
  const hoehePx = Math.round(konfig.seite.hoehe_mm * pxJeMm)
  konfig.seite = { ...konfig.seite, hoehe_mm: hoehePx / pxJeMm }
  const seite = document.createElement('style')
  seite.textContent = `@page { size: ${konfig.seite.breite_mm}mm ${hoehePx}px; margin: 0; }`
  document.head.appendChild(seite)

  const editor = new Editor({
    element: rahmen,
    editable: false,
    content: inhaltEl.innerHTML,
    // Vorlagen in Session: Dokument aus festen Abschnitten mit gesperrten Überschriften (frontend/editor/vorlage.ts)
    extensions: konfig.vorlage
      ? [
          dokumentStarterKit(false, true),
          ...vorlagenErweiterungen(),
          ...dokumentErweiterungen({ satz: true, placeholder: '' }),
        ]
      : [dokumentStarterKit(), ...dokumentErweiterungen({ satz: true, placeholder: '' })],
  })
  const satz = new SatzSteuerung(editor, rahmen, { luecke: 0, druck: true })
  const ergebnis = await satz.setzen(konfig)
  if (!ergebnis) throw new Error('Satz ohne Ergebnis')
  // Ein zweiter Durchlauf mit allen geladenen Schriften (auch denen, die erst der erste Satz angefordert hat)
  const zweiter = await satz.jetzt()
  window.satzSeiten = (zweiter ?? ergebnis).seiten
  window.satzFertig = true
  // „Drucken …“ im Editor: Druckdialog des Browsers mit genau diesen Seiten
  if (new URLSearchParams(window.location.search).get('drucken') === '1') window.print()
}

setzen().catch((err: unknown) => {
  console.error('Satz fehlgeschlagen:', err)
  // Uncaught: Die PDF-Erzeugung bricht bei einer Ausnahme in der Konsole ab (failOnConsoleExceptions)
  window.setTimeout(() => {
    window.satzFertig = true
    throw err instanceof Error ? err : new Error(String(err))
  })
})
