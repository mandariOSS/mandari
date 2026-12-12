/**
 * Tagesordnung einer Sitzung per Ziehen umsortieren (HTML5 Drag and Drop, je Teil), Sitzungsdienst in beiden Rahmen
 * (Issue #944): templates/session/neu/sitzung.html und die bisherige Seite templates/session/meetings/detail.html, die
 * dafür bis #172 ein eigenes Inline-Skript hatte.
 *
 * Markup: ein Element mit `data-tagesordnung-reihenfolge="<URL>"` umschließt die Teile (`data-agenda-section`), deren
 * Zeilen `data-agenda-item="<id>"` tragen und ziehbar sind. Nach dem Ablegen geht die neue Reihenfolge aller Zeilen als
 * `order=<id>,<id>,…` an die URL (POST), danach lädt die Seite neu; ohne Netz meldet ein Hinweis, dass nichts
 * gespeichert ist. Ohne Maus bleiben die Knöpfe „nach oben/unten“.
 *
 * Echtzeit (Issue #1821): Während des Ziehens hält `data-echtzeit-halt` den Austausch der Tagesordnung an; nach einem
 * Austausch (`echtzeit:getauscht`) richtet sich die neue Tagesordnung ein. Jede Wurzel nur einmal (`data-sortieren`).
 */

import { showToast } from './alpine/toast'
import { csrfToken } from './csrf'
import { GETAUSCHT } from './echtzeit'

/** Reihenfolge der Zeilen in Dokumentreihenfolge über alle Teile. */
export function reihenfolge(wurzel: ParentNode): string[] {
  return Array.from(wurzel.querySelectorAll<HTMLElement>('[data-agenda-section] [data-agenda-item]'))
    .map((zeile) => zeile.dataset.agendaItem ?? '')
    .filter((id) => id !== '')
}

function zeileVon(ziel: EventTarget | null): HTMLElement | null {
  return ziel instanceof Element ? (ziel.closest('[data-agenda-item]') as HTMLElement | null) : null
}

async function speichern(url: string, wurzel: HTMLElement): Promise<void> {
  const body = new URLSearchParams({ order: reihenfolge(wurzel).join(',') })
  try {
    await fetch(url, {
      method: 'POST',
      headers: {
        'X-CSRFToken': csrfToken(),
        'X-Requested-With': 'XMLHttpRequest',
        'Content-Type': 'application/x-www-form-urlencoded',
      },
      body: body.toString(),
    })
  } catch {
    // Ohne Netz nicht neu laden (die Seite ginge verloren): Bescheid geben und die Tagesordnung wieder freigeben,
    // damit sie weiter live bleibt
    delete wurzel.dataset.speichert
    delete wurzel.dataset.echtzeitHalt
    showToast('Die neue Reihenfolge ist nicht gespeichert. Bitte prüfen Sie die Verbindung und laden Sie neu.', 'error')
    return
  }
  window.location.reload()
}

function einrichten(wurzel: HTMLElement): void {
  const url = wurzel.dataset.tagesordnungReihenfolge
  if (!url || wurzel.dataset.sortieren) return
  wurzel.dataset.sortieren = '1'
  let gezogen: HTMLElement | null = null
  for (const teil of Array.from(wurzel.querySelectorAll<HTMLElement>('[data-agenda-section]'))) {
    teil.addEventListener('dragstart', (event) => {
      gezogen = zeileVon(event.target)
      if (!gezogen) return
      wurzel.dataset.echtzeitHalt = '1'
      if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move'
    })
    teil.addEventListener('dragover', (event) => {
      const zeile = zeileVon(event.target)
      if (!zeile || !gezogen || zeile === gezogen || zeile.parentElement !== gezogen.parentElement) return
      event.preventDefault()
      const rechteck = zeile.getBoundingClientRect()
      const danach = event.clientY - rechteck.top > rechteck.height / 2
      zeile.parentElement?.insertBefore(gezogen, danach ? zeile.nextSibling : zeile)
    })
    teil.addEventListener('drop', (event) => {
      event.preventDefault()
      if (!gezogen) return
      wurzel.dataset.speichert = '1'
      void speichern(url, wurzel)
    })
    teil.addEventListener('dragend', () => {
      gezogen = null
      // Nach dem Ablegen lädt die Seite neu; bis dahin bleibt die neue Reihenfolge stehen
      if (!wurzel.dataset.speichert) delete wurzel.dataset.echtzeitHalt
    })
  }
}

function allesEinrichten(root: ParentNode): void {
  for (const wurzel of Array.from(root.querySelectorAll<HTMLElement>('[data-tagesordnung-reihenfolge]'))) {
    einrichten(wurzel)
  }
}

/** Alle Tagesordnungen der Seite einrichten, beim Laden und nach jedem Austausch durch die Echtzeit-Aktualisierung. */
export function installTagesordnungSortieren(root: Document | Element = document): void {
  allesEinrichten(root)
  root.addEventListener(GETAUSCHT, (event) => {
    if (event.target instanceof Element) allesEinrichten(event.target)
  })
}
