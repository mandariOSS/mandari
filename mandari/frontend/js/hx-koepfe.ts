/**
 * Köpfe aus `hx-headers` des umgebenden Bereichs für `htmx.ajax`-Aufrufe.
 *
 * `htmx.ajax` ohne `source` erbt keine `hx-headers` (es fragt im Namen von `document.body`). Bereiche im neuen
 * Erscheinungsbild legen per `hx-headers='{"X-Work-Gestaltung": "neu"}'` fest, in welcher Fassung der Server die
 * Fragmente zeichnet (Issue #951); Skripte, die selbst anfragen, geben diese Köpfe hiermit mit.
 */
export function geerbteKoepfe(element: Element | null | undefined): Record<string, string> {
  const wert = element?.closest('[hx-headers]')?.getAttribute('hx-headers')
  if (!wert) return {}
  try {
    const koepfe = JSON.parse(wert) as unknown
    if (!koepfe || typeof koepfe !== 'object' || Array.isArray(koepfe)) return {}
    return Object.fromEntries(
      Object.entries(koepfe as Record<string, unknown>).filter(([, inhalt]) => typeof inhalt === 'string'),
    ) as Record<string, string>
  } catch {
    return {}
  }
}
