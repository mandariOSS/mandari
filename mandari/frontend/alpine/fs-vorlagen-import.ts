/**
 * Auswahl im Dialog „Vorlagen in die Tagesordnung importieren“ (Alpine-Komponente `fsVorlagenImport`, Issue #1819).
 *
 * Suchen und Filtern ersetzt nur den Bereich mit den Treffern (HTMX). Die Auswahl liegt hier und bleibt dabei
 * erhalten: je gewählter Zeile (`t:<Punkt>` oder `v:<Vorlage>`) der Teil der Tagesordnung und ob ein Änderungsantrag
 * vorbereitet wird. Das Formular unten trägt sie als versteckte Felder (`punkt`, `vorlage`, `intern`, `antrag`);
 * `antrag` nennt die Vorlage der Zeile (`data-antrag`), auch wenn der Ratspunkt mehrere hat.
 *
 * Wer „Änderungsantrag vorbereiten“ ankreuzt, bespricht die Strategie meist vertraulich: Die Zeile wechselt dann in den
 * nichtöffentlichen Teil, solange die Person den Teil nicht selbst gewählt hat und ihn wählen darf.
 *
 * Markup: templates/work/faction/neu/_vb_ris_auswahl.html, _vb_ris_bereich.html, _vb_ris_zeile.html.
 */

import { defineComponent } from '../js/alpine/component'

type Teil = 'public' | 'internal'

interface Wahl {
  titel: string
  teil: Teil
  antrag: boolean
  /** Nichtöffentlicher Ratspunkt: nur nichtöffentlicher Teil */
  intern: boolean
  /** Teil von Hand gewählt */
  manuell: boolean
  /** Vorlage, zu der der Änderungsantrag entsteht */
  antragId: string
  /** Die Vorlage steht schon als TOP ohne Ratspunkt: Der Import verknüpft ihn, der Teil bleibt */
  nachtrag: boolean
}

export const fsVorlagenImport = defineComponent(() => ({
  gewaehlt: {} as Record<string, Wahl>,
  schluessel: [] as string[],
  teilWaehlbar: false,

  init() {
    this.teilWaehlbar = (this.$el as HTMLElement).dataset.teilWaehlbar === '1'
  },

  istGewaehlt(k: string): boolean {
    return k in this.gewaehlt
  },

  umschalten(ereignis: Event) {
    const feld = ereignis.target as HTMLInputElement
    const k = feld.value
    if (!feld.checked) {
      this.entfernen(k)
      return
    }
    if (this.istGewaehlt(k)) return
    const zeile = feld.closest<HTMLElement>('[data-schluessel]')
    const intern = zeile?.hasAttribute('data-intern') ?? false
    this.gewaehlt[k] = {
      titel: zeile?.dataset.titel ?? '',
      teil: intern ? 'internal' : 'public',
      antrag: false,
      intern,
      manuell: false,
      antragId: zeile?.dataset.antrag ?? '',
      nachtrag: zeile?.hasAttribute('data-nachtrag') ?? false,
    }
    this.schluessel.push(k)
  },

  entfernen(k: string) {
    delete this.gewaehlt[k]
    this.schluessel = this.schluessel.filter((x) => x !== k)
  },

  leeren() {
    this.gewaehlt = {}
    this.schluessel = []
  },

  istTeil(k: string, teil: Teil): boolean {
    return this.gewaehlt[k]?.teil === teil
  },

  setzeTeil(k: string, teil: Teil) {
    const wahl = this.gewaehlt[k]
    if (!wahl || wahl.intern) return
    wahl.teil = teil
    wahl.manuell = true
  },

  mitAntrag(k: string): boolean {
    return this.gewaehlt[k]?.antrag === true
  },

  setzeAntrag(k: string, ereignis: Event) {
    const wahl = this.gewaehlt[k]
    if (!wahl) return
    wahl.antrag = (ereignis.target as HTMLInputElement).checked
    if (wahl.antrag && this.teilWaehlbar && !wahl.manuell && !wahl.nachtrag) wahl.teil = 'internal'
  },

  antragKennung(k: string): string {
    return this.gewaehlt[k]?.antragId || this.kennung(k)
  },

  get anzahl(): number {
    return this.schluessel.length
  },

  get antraege(): number {
    return this.schluessel.filter((k) => this.gewaehlt[k]?.antrag).length
  },

  get standText(): string {
    const n = this.anzahl
    if (n === 0) return 'Noch nichts gewählt.'
    const gewaehlt = n === 1 ? '1 gewählt' : `${n} gewählt`
    const a = this.antraege
    if (a === 0) return `${gewaehlt}.`
    return `${gewaehlt}, ${a === 1 ? 'davon 1 mit Änderungsantrag' : `davon ${a} mit Änderungsantrag`}.`
  },

  get knopfText(): string {
    const n = this.anzahl
    return n === 0 ? 'Importieren' : `${n} importieren`
  },

  feldname(k: string): string {
    return k.startsWith('t:') ? 'punkt' : 'vorlage'
  },

  kennung(k: string): string {
    return k.slice(2)
  },

  /** Nach dem Import (Antwort: neue Tagesordnung) den Dialog schließen; bei Fehlern bleibt die Auswahl. */
  nachImport(ereignis: CustomEvent<{ successful: boolean }>) {
    if (!ereignis.detail?.successful) return
    ;(this.$el as HTMLElement).closest('dialog')?.close()
  },
}))
