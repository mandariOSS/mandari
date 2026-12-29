/**
 * Auswahl unter „Aus dem Ratsinformationssystem“ (Alpine-Komponente `fsRisVorschlaege`, Issue #1826): Vorlagen, die
 * Work für die Fraktionssitzung vorschlägt, einzeln oder alle ankreuzen und gesammelt aufnehmen oder ablehnen.
 *
 * Die Haken sind gewöhnliche Felder (`item_ids`) des Formulars; die Knöpfe senden es mit ihrer Aktion.
 *
 * Markup: templates/work/faction/neu/_vb_ris_vorschlaege.html.
 */

import { defineComponent } from '../js/alpine/component'

export const fsRisVorschlaege = defineComponent(() => ({
  gewaehlt: [] as string[],
  alle: [] as string[],

  init() {
    const felder = (this.$el as HTMLElement).querySelectorAll<HTMLInputElement>('input[name="item_ids"]')
    this.alle = Array.from(felder, (feld) => feld.value)
  },

  get alleGewaehlt(): boolean {
    return this.alle.length > 0 && this.gewaehlt.length === this.alle.length
  },

  /** „Alle auswählen“ zeigt eine Teilauswahl als Strich (nur als Eigenschaft setzbar, `x-effect`) */
  teilweiseZeigen(feld: HTMLInputElement) {
    feld.indeterminate = this.gewaehlt.length > 0 && !this.alleGewaehlt
  },

  alleUmschalten(an: boolean) {
    this.gewaehlt = an ? [...this.alle] : []
  },

  get auswahlText(): string {
    return this.gewaehlt.length ? `${this.gewaehlt.length} von ${this.alle.length} gewählt` : 'Alle auswählen'
  },
}))
