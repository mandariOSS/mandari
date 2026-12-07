/**
 * WebMCP an den Formularen des Bürgerportals (Issue #1309).
 *
 * Formulare mit `toolname` sind Werkzeuge für KI-Agenten im Browser (`insight_core/templatetags/webmcp.py`).
 *
 * Lesende Formulare (Suchen, Filter) tragen `toolautosubmit`. Die Suche schickt mit HTMX ab, der Kommunenwechsel mit
 * Alpine (`@submit.prevent`); beide unterbinden die Navigation. Ruft ein Agent das Werkzeug auf
 * (`SubmitEvent.agentInvoked`), bekäme er so kein Ergebnis. Deshalb schickt das Formular dann gewöhnlich ab: Der
 * Agent landet auf der Ergebnisseite und liest sie (WebMCP: ohne `respondWith()` navigiert das Formular). Ein Lauscher
 * in der Capture-Phase am Dokument hält das Ereignis vor den Handlern am Formular an; die Standardaktion (GET an
 * `action` mit den Feldern) bleibt. Für Menschen ändert sich nichts.
 *
 * Schreibende Formulare (Abo, Frage, Rückmeldung) haben kein `toolautosubmit`: Der Agent füllt aus, absenden muss die
 * Person. Hat der Agent ausgefüllt (Ereignis `toolactivated` an `document.modelContext` oder am Fenster), setzt das Skript die
 * Einwilligungen des Formulars zurück (Kästchen mit `data-einwilligung`): Sie gibt die Person selbst, ein vorab
 * gesetztes Häkchen wäre keine Einwilligung.
 */

type AgentSubmit = Event & { agentInvoked?: boolean }
type WerkzeugEreignis = Event & { toolName?: string }

/** Kommt das Absenden von einem Agenten und gehört das Formular zu einem WebMCP-Werkzeug? */
export function istAgentAufruf(event: Event): boolean {
  if ((event as AgentSubmit).agentInvoked !== true) return false
  const ziel = event.target as Element | null
  return Boolean(ziel && typeof ziel.hasAttribute === 'function' && ziel.hasAttribute('toolname'))
}

/** Einwilligungen eines Formulars zurücksetzen, nachdem ein Agent es ausgefüllt hat. */
export function einwilligungenZuruecksetzen(form: Pick<ParentNode, 'querySelectorAll'> | null | undefined): number {
  if (!form) return 0
  const felder = Array.from(form.querySelectorAll<HTMLInputElement>('input[data-einwilligung]'))
  for (const feld of felder) feld.checked = false
  return felder.length
}

/** Das Formular eines Werkzeugs (`toolname`) im Dokument. */
function formularZu(doc: Pick<Document, 'querySelectorAll'>, name: string): Element | undefined {
  return Array.from(doc.querySelectorAll('form[toolname]')).find((form) => form.getAttribute('toolname') === name)
}

type WebmcpDokument = Pick<Document, 'addEventListener'> &
  Partial<Pick<Document, 'querySelectorAll'>> & { modelContext?: EventTarget }

export function installWebmcpFormulare(
  doc: WebmcpDokument = document,
  fenster: Pick<EventTarget, 'addEventListener'> | undefined = typeof window === 'undefined' ? undefined : window,
): void {
  doc.addEventListener(
    'submit',
    (event) => {
      if (istAgentAufruf(event)) event.stopImmediatePropagation()
    },
    true,
  )
  const kontext = doc.modelContext
  if (!kontext || typeof doc.querySelectorAll !== 'function') return
  const suchen = doc.querySelectorAll.bind(doc) as Document['querySelectorAll']
  const uebernommen = (event: Event): void => {
    const name = (event as WerkzeugEreignis).toolName
    if (name) einwilligungenZuruecksetzen(formularZu({ querySelectorAll: suchen }, name) ?? null)
  }
  // Chrome meldet toolactivated je nach Fassung am Model Context oder am Fenster; zweimal zurücksetzen schadet nicht.
  if (typeof kontext.addEventListener === 'function') kontext.addEventListener('toolactivated', uebernommen)
  fenster?.addEventListener('toolactivated', uebernommen)
}
