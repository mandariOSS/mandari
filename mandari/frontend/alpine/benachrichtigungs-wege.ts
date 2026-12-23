/**
 * Einstellungen › Benachrichtigungen (Issue #1987): sieben Bereiche mal drei Wege, einzelne Arten zum Aufklappen.
 *
 * Die Kästchen sind normale Formularfelder. Die Komponente hält zweierlei stimmig: Das Kästchen eines Bereichs
 * (`data-alle`) zeigt den Stand seiner Arten (`data-weg`) und setzt sie alle, und was nicht wirken kann, ist gesperrt:
 * E-Mail und Push einer Art ohne „In mandari“ und jede E-Mail bei „Keine E-Mails“.
 */

import { defineComponent } from '../js/alpine/component'

const feld = (label: Element): HTMLInputElement | null => label.querySelector('input')

function felder(bereich: Element, weg: string): HTMLInputElement[] {
  return Array.from(bereich.querySelectorAll(`[data-weg="${weg}"]`))
    .map(feld)
    .filter((eingabe): eingabe is HTMLInputElement => eingabe !== null)
}

export const benachrichtigungsWege = defineComponent(() => ({
  /** Aufgeklappte Bereiche */
  offen: [] as string[],
  ruhe: false,

  init() {
    this.abgleichen()
  },

  istOffen(bereich: string): boolean {
    return this.offen.includes(bereich)
  },

  umklappen(bereich: string) {
    this.offen = this.istOffen(bereich) ? this.offen.filter((name) => name !== bereich) : [...this.offen, bereich]
  },

  geaendert(ereignis: Event) {
    const ziel = ereignis.target
    if (ziel instanceof HTMLInputElement) {
      const alle = ziel.closest<HTMLElement>('[data-alle]')?.dataset.alle
      const bereich = ziel.closest('[data-bereich]')
      if (alle && bereich) {
        for (const eingabe of felder(bereich, alle)) if (!eingabe.disabled) eingabe.checked = ziel.checked
      }
    }
    this.abgleichen()
  },

  abgleichen() {
    const formular = this.$root
    this.ruhe = formular.querySelector<HTMLInputElement>('[name="quiet_hours_enabled"]')?.checked ?? false
    const ohneEmail = formular.querySelector<HTMLSelectElement>('[name="email_wahl"]')?.value === 'aus'
    for (const art of formular.querySelectorAll('[data-art]')) {
      const inMandari = felder(art, 'in_app')[0]?.checked ?? false
      for (const eingabe of felder(art, 'email')) eingabe.disabled = !inMandari || ohneEmail
      for (const eingabe of felder(art, 'push')) eingabe.disabled = !inMandari
    }
    for (const label of formular.querySelectorAll<HTMLElement>('[data-alle]')) {
      const bereich = label.closest('[data-bereich]')
      const alle = feld(label)
      if (!bereich || !alle) continue
      const waehlbar = felder(bereich, label.dataset.alle ?? '').filter((eingabe) => !eingabe.disabled)
      const gewaehlt = waehlbar.filter((eingabe) => eingabe.checked).length
      alle.disabled = waehlbar.length === 0
      alle.checked = gewaehlt > 0 && gewaehlt === waehlbar.length
      alle.indeterminate = gewaehlt > 0 && gewaehlt < waehlbar.length
    }
  },
}))
