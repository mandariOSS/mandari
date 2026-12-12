# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche über die eigenen Inhalte einer Organisation in Work (Issue #1698).

Entscheidung: ``docs/adr/20261203-work-suche-verschluesselt.md``. Bausteine:

* ``kern`` – Normalisierung, Einträge, Suche nach Wörtern und Bedeutung, Ausschnitte (ohne Django).
* ``arten`` – welche Inhalte durchsucht werden: Text je Objekt, Rechte wie in der jeweiligen Ansicht, Adresse.
* ``ablage`` – der Index je Organisation in der Datenbank, verschlüsselt mit dem Mandantenschlüssel, und der
  Bestand im Arbeitsspeicher des Prozesses (nur entschlüsselt, solange er gebraucht wird).
* ``abonnement`` – hält den Index über Ereignisse der Drehscheibe aktuell (``work.content.changed``).
* ``bedeutung`` – Anschluss an eine Einbettung (Vektoren) aus dem eigenen Betrieb.
* ``dienst`` – die Suche für die Seite: Treffer nach Art gruppiert, nur was die Person sehen darf.
"""
