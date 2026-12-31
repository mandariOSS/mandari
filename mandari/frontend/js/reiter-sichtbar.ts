/**
 * Reiterleisten rollen den aktiven Reiter ins Bild (Issue #944).
 *
 * Am Handy passen etwa die sechs Reiter der Einstellungen nicht nebeneinander. Die Leiste stünde sonst immer am Anfang,
 * und wer unter „Vorlagen“ arbeitet, sähe keinen aktiven Reiter. Gilt für c-rahmen.reiter, c-rahmen.umschalter und
 * c-ui.tabs (`.umschalter`) sowie für die Unterpunkte der Einstellungen. Bewegt nur die Leiste, nie die Seite.
 */

const LEISTEN = '.umschalter, .unterpunkte > ul'
const AKTIV = '[aria-current]:not([aria-current="false"]), [aria-selected="true"]'

function zeigen(wurzel: ParentNode): void {
  for (const leiste of wurzel.querySelectorAll<HTMLElement>(LEISTEN)) {
    const aktiv = leiste.querySelector<HTMLElement>(AKTIV)
    if (!aktiv || leiste.scrollWidth <= leiste.clientWidth) continue
    const rahmen = leiste.getBoundingClientRect()
    const reiter = aktiv.getBoundingClientRect()
    if (reiter.left >= rahmen.left && reiter.right <= rahmen.right) continue
    leiste.scrollLeft += reiter.left - rahmen.left - (rahmen.width - reiter.width) / 2
  }
}

export function installReiterSichtbar(): void {
  zeigen(document)
  // Gerät gedreht oder Fenster schmaler. Die Bildschirmtastatur ändert nur die Höhe, dann bleibt die Leiste stehen.
  let breite = window.innerWidth
  window.addEventListener('resize', () => {
    if (window.innerWidth === breite) return
    breite = window.innerWidth
    zeigen(document)
  })
  document.addEventListener('htmx:afterSettle', (event) => {
    if (event.target instanceof Element) zeigen(event.target)
  })
}
