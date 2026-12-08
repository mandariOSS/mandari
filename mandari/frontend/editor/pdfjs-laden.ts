/**
 * pdf.js bei Bedarf laden: eigener Chunk samt Worker, einmal je Seite.
 *
 * Genutzt vom Briefkopf im Editor (letterhead.ts), vom Satz (Briefpapier) und von der Blattansicht der
 * Sitzungsvorbereitung (frontend/alpine/pdf-blatt.ts). Schlägt das Laden fehl, liefert die Funktion `null`; die
 * Aufrufer zeigen dann einen Hinweis, den PDF-Betrachter des Browsers oder lassen die Vorschau weg.
 *
 * Der moderne Build von pdf.js ruft neueste JavaScript-Funktionen ohne Ersatz auf (`Map.prototype.getOrInsertComputed`,
 * `Math.sumPrecise`, Safari erst ab 26.2). Fehlt eine davon, lädt die Funktion den Legacy-Build: Er bringt den Ersatz
 * (core-js) mit und läuft ab Safari 17.4. Moderne Browser laden weiter nur den schlanken Build.
 */

export type PdfJsModul = typeof import('pdfjs-dist')

let laden: Promise<PdfJsModul | null> | null = null

/** Funktionen, die der moderne Build voraussetzt und der Legacy-Build ersetzt (Liste der core-js-Module dort). */
export function modernerBuildMoeglich(umgebung: typeof globalThis = globalThis): boolean {
  const u = umgebung as unknown as Record<string, Record<string, unknown> | undefined>
  const vorhanden = (besitzer: unknown, name: string) =>
    typeof (besitzer as Record<string, unknown> | undefined)?.[name] === 'function'
  const iterator = u.Iterator as { prototype?: unknown } | undefined
  return (
    vorhanden(u.Map?.prototype, 'getOrInsertComputed') &&
    vorhanden(u.WeakMap?.prototype, 'getOrInsertComputed') &&
    vorhanden(u.Math, 'sumPrecise') &&
    vorhanden(u.Promise, 'try') &&
    vorhanden(u.URL, 'parse') &&
    vorhanden(u.Uint8Array, 'fromBase64') &&
    vorhanden(u.Uint8Array?.prototype, 'toHex') &&
    vorhanden(u.Set?.prototype, 'union') &&
    vorhanden(iterator?.prototype, 'map')
  )
}

async function importieren(): Promise<PdfJsModul> {
  if (modernerBuildMoeglich()) {
    const [pdfjsLib, worker] = await Promise.all([
      import('pdfjs-dist'),
      import('pdfjs-dist/build/pdf.worker.min.mjs?url'),
    ])
    pdfjsLib.GlobalWorkerOptions.workerSrc = worker.default
    return pdfjsLib
  }
  const [pdfjsLib, worker] = await Promise.all([
    import('pdfjs-dist/legacy/build/pdf.mjs'),
    import('pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'),
  ])
  pdfjsLib.GlobalWorkerOptions.workerSrc = worker.default
  return pdfjsLib as unknown as PdfJsModul
}

export function ladePdfJs(): Promise<PdfJsModul | null> {
  if (!laden) {
    laden = importieren().catch((err) => {
      console.warn('PDF.js konnte nicht geladen werden:', err)
      // Beim nächsten Aufruf erneut versuchen (z. B. nach einem kurzen Netzaussetzer)
      laden = null
      return null
    })
  }
  return laden
}
