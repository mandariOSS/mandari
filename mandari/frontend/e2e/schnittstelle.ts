/**
 * Verbindung zum Schlüsseldienst (Issue #1697): Befehle über die gemeinsame Schnittstelle mit der Browser-Sitzung,
 * Abfragen über /work/<Organisation>/e2e/… . Alles, was hier hinausgeht, sind öffentliche Schlüssel oder Chiffrat.
 */

import { csrfTokenAktuell } from '../js/csrf'

export class E2EAnfrageFehler extends Error {
  status: number
  art: string

  constructor(status: number, art: string, meldung: string) {
    super(meldung)
    this.status = status
    this.art = art
  }
}

/** Befehl `name` (Version 1) senden; liefert die Daten der Quittung. */
export async function befehl(
  org: string,
  name: string,
  inhalt: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const antwort = await fetch(`/api/mandari/v1/work/${encodeURIComponent(org)}/befehle/${name}/v1`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRFToken': csrfTokenAktuell(),
      'Idempotency-Key': crypto.randomUUID(),
    },
    body: JSON.stringify(inhalt),
  })
  const daten = await antwort.json().catch(() => ({}))
  if (!antwort.ok) {
    throw new E2EAnfrageFehler(
      antwort.status,
      String(daten.type || daten.kind || ''),
      String(daten.detail || 'Die Anfrage an den Schlüsseldienst ist gescheitert.'),
    )
  }
  return (daten.data || {}) as Record<string, unknown>
}

/** Abfrage `pfad` unter /work/<org>/e2e/; ``null`` bei 404. */
export async function abfrage<T = Record<string, unknown>>(
  org: string,
  pfad: string,
  parameter?: URLSearchParams,
): Promise<T | null> {
  const suche = parameter && [...parameter.keys()].length > 0 ? `?${parameter.toString()}` : ''
  const antwort = await fetch(`/work/${encodeURIComponent(org)}/e2e/${pfad}${suche}`, {
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
  })
  if (antwort.status === 404) return null
  if (!antwort.ok) throw new E2EAnfrageFehler(antwort.status, 'abfrage', 'Der Schlüsseldienst ist nicht erreichbar.')
  return (await antwort.json()) as T
}
