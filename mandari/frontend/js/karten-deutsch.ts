/**
 * Zoomknöpfe aller Karten auf Deutsch (WCAG 3.1.2, #98): Leaflet nennt sie sonst „Zoom in“ und „Zoom out“, als Hinweis
 * und für Vorlesegeräte. Vor dem Anlegen einer Karte aufrufen; ohne den Zoom-Baustein geschieht nichts.
 */
export function kartenAufDeutsch(leaflet: unknown): void {
  const zoom = (leaflet as { Control?: { Zoom?: { mergeOptions?: (optionen: Record<string, string>) => void } } })
    .Control?.Zoom
  zoom?.mergeOptions?.({ zoomInTitle: 'Vergrößern', zoomOutTitle: 'Verkleinern' })
}
