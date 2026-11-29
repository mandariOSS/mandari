/**
 * Absatzformat (Issue #1600): Abstand vor und nach dem Absatz, Zeilenabstand, Einzüge, Tabulatorweite und eine eigene
 * Schrift des Absatzes. Treu übernommene PDFs (apps/work/motions/pdf_treu.py) bringen diese Angaben als Stil am Absatz
 * mit; ohne diese Erweiterung verwürfe TipTap sie beim Laden und der Text verlöre seine Lage auf der Seite.
 *
 * Die Werte bleiben, wie sie im HTML stehen (z. B. `12.5pt`). Die Positivliste des Servers (apps/work/sanitize.py)
 * lässt nur Längen zu; Schrift und Größe prüft sie gegen den Schriftsatz.
 */

import { Extension } from '@tiptap/core'
import Paragraph from '@tiptap/extension-paragraph'

type Stile = Record<string, string>

/** Attributname → CSS-Eigenschaft (Absätze und Überschriften) */
const ABSATZ: Stile = {
  abstandOben: 'margin-top',
  abstandUnten: 'margin-bottom',
  // Negativ: Eine Zeile des Originals ragt über den Satzspiegel
  abstandRechts: 'margin-right',
  // Abstand oben auf der Seite (Word behält ihn dort, die Satz-Kette setzt den Block sonst an den Satzspiegel)
  innenOben: 'padding-top',
  zeilenhoehe: 'line-height',
  einzugLinks: 'padding-left',
  einzugRechts: 'padding-right',
  einzugErste: 'text-indent',
  tabweite: 'tab-size',
  absatzSchrift: 'font-family',
  absatzGroesse: 'font-size',
  wortabstand: 'word-spacing',
}

/**
 * Textläufe: Abstand davor (große Lücke in der Zeile des Originals, etwa Unterschriften nebeneinander), Wort- und
 * Zeichenabstand, Zeilenhöhe 0 bei eigener Schrift oder Größe (die Zeile bestimmt dann allein der Absatz)
 */
const LAUF: Stile = {
  laufAbstand: 'margin-left',
  laufWortabstand: 'word-spacing',
  laufZeichenabstand: 'letter-spacing',
  laufZeilenhoehe: 'line-height',
}

/** Bilder im Textfluss: Abstand davor, Lage von links, Breite */
const BILD: Stile = {
  bildOben: 'margin-top',
  bildUnten: 'margin-bottom',
  bildLinks: 'margin-left',
  bildBreite: 'width',
}

/** Tabellen mit den Rahmen des Originals: Abstand davor, Lage von links */
const TABELLE: Stile = {
  tabelleOben: 'margin-top',
  tabelleLinks: 'margin-left',
}

/** Zellen solcher Tabellen: Rahmen je Seite, Schattierung, Abstand rechts (Umbruchkante des Texts) */
const ZELLE: Stile = {
  zelleRahmenOben: 'border-top',
  zelleRahmenRechts: 'border-right',
  zelleRahmenUnten: 'border-bottom',
  zelleRahmenLinks: 'border-left',
  zelleFarbe: 'background-color',
  zelleInnenRechts: 'padding-right',
}

/** Arten der Tabelle: ohne Rahmen (Spalten) oder mit den Rahmen des Originals */
const RAHMEN = new Set(['ohne', 'treu'])

function attribute(stile: Stile) {
  return Object.fromEntries(
    Object.entries(stile).map(([name, eigenschaft]) => [
      name,
      {
        default: null,
        parseHTML: (el: HTMLElement) => el.style.getPropertyValue(eigenschaft).trim() || null,
        renderHTML: (werte: Record<string, unknown>) => {
          const wert = werte[name]
          return typeof wert === 'string' && wert ? { style: `${eigenschaft}: ${wert}` } : {}
        },
      },
    ]),
  )
}

export const Absatzformat = Extension.create({
  name: 'absatzformat',

  addGlobalAttributes() {
    return [
      { types: ['paragraph', 'heading'], attributes: attribute(ABSATZ) },
      { types: ['image'], attributes: attribute(BILD) },
      { types: ['textStyle'], attributes: attribute(LAUF) },
      {
        // Tabelle ohne Rahmen (Spalten) oder mit den Rahmen eines treu übernommenen PDFs
        types: ['table'],
        attributes: {
          ...attribute(TABELLE),
          rahmen: {
            default: null,
            parseHTML: (el: HTMLElement) => {
              const art = el.getAttribute('data-rahmen')
              return art && RAHMEN.has(art) ? art : null
            },
            renderHTML: (werte: Record<string, unknown>) =>
              typeof werte.rahmen === 'string' && RAHMEN.has(werte.rahmen) ? { 'data-rahmen': werte.rahmen } : {},
          },
        },
      },
      { types: ['tableCell', 'tableHeader'], attributes: attribute(ZELLE) },
    ]
  },
})

/**
 * Absatz, der Tabulatoren behält: Ein Absatz mit Tabulatorweite (Listenzeichen ⇥ Text, „Ratsantrag ⇥ Datum“) wird
 * ohne Zusammenfassen des Leerraums gelesen. Sonst machte ProseMirror aus dem Tabulator ein Leerzeichen.
 */
export const AbsatzMitTabulator = Paragraph.extend({
  parseHTML() {
    return [{ tag: 'p[style*="tab-size"]', preserveWhitespace: 'full' as const }, ...(this.parent?.() ?? [])]
  },
})
