# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Website der Organisation in Work verwalten (Issue #1961).

Eine Fraktion verbindet ihre Website mit Domain und Schnittstellenschlüssel. Die Website muss die Website-API v2
sprechen (zuerst das CMS der Volt-Fraktion Münster): REST mit OpenAPI-3.1-Beschreibung unter ``/-/api/v2/`` und ein
MCP-Server unter ``/-/mcp/``. Work liest die Beschreibung der verbundenen Website und baut daraus Listen, Formulare und
Aktionen; deshalb funktioniert jede Website mit kompatibler Schnittstelle, ohne dass mandari jedes Feld kennt.

Aufbau:

- ``models.Website``: Verbindung (Domain, Adressen, Schlüssel verschlüsselt mit dem Mandantenschlüssel, Stufen aus
  ``GET /me``). Angelegt, umgestellt und getrennt nur über die Befehle ``work.website.*`` (``apps.work.befehle.website``).
- ``verbindung``: Client für REST und MCP mit dem Schutz der Verbindungen zu anderen Installationen (nur https, keine
  internen Netze, keine Weiterleitungen, Fristen und Größen begrenzt) und festen Meldungen je Fehler.
- ``beschreibung``: Bereiche, Operationen, Felder und Stufen aus der ``openapi.json`` (``x-required-scope``,
  ``x-mcp-tool``); eine Adapter-Schicht, damit später andere Systeme dazukommen können.
- ``formulare``: Formulare aus den JSON-Schemas der Operationen (HTML-Felder mit Editor, Auswahl aus Aufzählungen und
  aus verknüpften Bereichen wie Kategorien und Medien).
- ``assistent``: KI-Assistent mit den Werkzeugen des MCP-Servers der Website. Lesen und Entwürfe darf er selbst; was
  online wirkt (veröffentlichen, zurückziehen, Veröffentlichtes ändern), wird ein Vorschlag, den eine Person mit dem
  Recht dazu bestätigt.
- ``views``: Seiten unter ``/work/<organisation>/website/``.

Eigentümer der Inhalte ist die Website: Beiträge, Termine und Medien liegen dort, nicht in mandari. Work ruft ihre
Schnittstelle deshalb außerhalb von Befehlen und Transaktionen auf; das Änderungsprotokoll der Organisation hält jede
Aktion fest (Bereich, Vorgang, Kennung, nie Inhalte oder Schlüssel). Befehle gibt es nur für das, was mandari speichert:
die Verbindung.

Rechte (``apps.common.permissions``): ``website.view`` (ansehen), ``website.edit`` (Entwürfe anlegen und ändern,
Medien hochladen, KI-Assistent), ``website.publish`` (veröffentlichen, planen, zurückziehen, Veröffentlichtes ändern)
und ``website.manage`` (Verbindung einrichten, Schlüssel ersetzen, trennen). Der Schlüssel begrenzt zusätzlich, was
die Website zulässt; wirksam ist das Kleinere von beidem.
"""
