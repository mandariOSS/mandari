/**
 * Tags einer Aufgabe beim Anlegen (templates/work/tasks/create.html, templates/work/tasks/neu/neu.html). Vorher
 * Inline-Objekt mit `JSON.parse(document.getElementById(…))`; der CSP-Build von Alpine kennt keine globalen Namen
 * und keine Anweisungsfolgen (Issue #172).
 *
 * Markup: `<fieldset x-data="tagListe" data-quelle="task-tags">` mit `{{ form.tags_list|json_script:"task-tags" }}`,
 * Feld `x-model="newTag"`, Knopf `@click="hinzufuegen"`, verstecktes Feld `:value="tagsJson"`.
 */

import { defineComponent } from '../js/alpine/component'
import { readJsonScript } from '../js/json-script'

export const tagListe = defineComponent(() => ({
  tags: [] as string[],
  newTag: '',

  init() {
    this.tags = readJsonScript<string[]>((this.$el as HTMLElement).dataset.quelle ?? 'task-tags') ?? []
  },

  /** Eingegebenen Tag übernehmen (leere Eingaben nicht) und das Feld leeren. */
  hinzufuegen() {
    const tag = this.newTag.trim()
    if (!tag) return
    this.tags.push(tag)
    this.newTag = ''
  },

  /** Wert des versteckten Felds `tags` */
  get tagsJson(): string {
    return JSON.stringify(this.tags)
  },
}))
