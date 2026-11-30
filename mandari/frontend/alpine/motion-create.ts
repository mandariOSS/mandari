/**
 * Neues Dokument, Schritt 1 (Alpine-Komponente `createMotion`, #172).
 *
 * Die Vorlagenliste kommt aus dem View per
 * `{{ template_options|json_script:"motion-template-options" }}`, der vorbelegte Dokumenttyp als
 * `data-default-type` am Formular. Wechselt der Typ, springt die Vorlage auf die Standardvorlage
 * des Typs (oder eine typunabhängige).
 *
 * Die Auswahl „Briefkopf“ folgt der Vorlage: Bringt sie ein eigenes Briefpapier mit, steht es dort,
 * sonst der Standard-Briefkopf der Organisation (`data-default-letterhead`). Sonst gewänne beim Anlegen
 * der vorbelegte Standard-Briefkopf gegen das Briefpapier der Vorlage (#1600). Von Hand bleibt jeder
 * Briefkopf wählbar.
 *
 * Markup: `templates/work/motions/create.html` und `work/motions/neu/neu.html` (#951).
 */

import { defineComponent } from '../js/alpine/component'
import { readJsonScript } from '../js/json-script'

export const TEMPLATE_OPTIONS_ID = 'motion-template-options'

export interface TemplateOption {
  id: string
  name: string
  description: string
  type_name: string | null
  letterhead_name: string | null
  letterhead_id: string | null
  motion_type_id: string | null
  is_default: boolean
}

/** Vorlagen, die zum Dokumenttyp passen (ohne Typ: alle; typunabhängige Vorlagen immer). */
export function templatesForType(templates: TemplateOption[], documentType: string): TemplateOption[] {
  if (!documentType) return templates
  return templates.filter((tpl) => !tpl.motion_type_id || tpl.motion_type_id === documentType)
}

/** Briefkopf zur Vorlage: ihr eigenes Briefpapier, sonst der Standard-Briefkopf der Organisation. */
export function letterheadForTemplate(template: TemplateOption | null, defaultLetterhead: string): string {
  return template?.letterhead_id || defaultLetterhead
}

export const createMotion = defineComponent(() => ({
  documentType: '',
  legacyType: 'motion',
  title: '',
  selectedTemplate: '',
  letterhead: '',
  defaultLetterhead: '',
  allTemplates: [] as TemplateOption[],

  init() {
    this.allTemplates = readJsonScript<TemplateOption[]>(TEMPLATE_OPTIONS_ID) ?? []
    this.documentType = this.$el.dataset.defaultType ?? ''
    this.defaultLetterhead = this.$el.dataset.defaultLetterhead ?? ''
    const standard = this.filteredTemplates.find((tpl) => tpl.is_default)
    if (standard) this.selectedTemplate = standard.id
    this.letterhead = letterheadForTemplate(this.selectedTemplateInfo, this.defaultLetterhead)
    this.$watch('selectedTemplate', () => {
      this.letterhead = letterheadForTemplate(this.selectedTemplateInfo, this.defaultLetterhead)
    })
  },

  get filteredTemplates(): TemplateOption[] {
    return templatesForType(this.allTemplates, this.documentType)
  },

  get selectedTemplateInfo(): TemplateOption | null {
    return this.allTemplates.find((tpl) => tpl.id === this.selectedTemplate) ?? null
  },

  filterTemplates() {
    const standard = this.filteredTemplates.find((tpl) => tpl.is_default)
    this.selectedTemplate = standard ? standard.id : ''
  },
}))
