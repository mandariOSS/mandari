# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verbindung zur Website der Organisation als Befehle (Issue #1961, ``apps.work.website``).

- ``work.website.connect``: Domain und Schnittstellenschlüssel prüfen (``GET /me`` bei der Website) und die Website
  verbinden; mit ``website`` den Schlüssel einer verbundenen Website ersetzen. Die Quittung nennt die Kennung der
  Verbindung, nie den Schlüssel.
- ``work.website.disconnect``: Verbindung trennen; mandari vergisst den Schlüssel, auf der Website bleibt alles.
- ``work.website.check``: Verbindung mit dem gespeicherten Schlüssel prüfen und die Angaben der Website (Name,
  Sprachen, Stufen je Bereich, Ablauf des Schlüssels) erneuern.

Verbinden und Trennen verlangen „Website-Verbindung verwalten“ (``website.manage``) und nur die Person selbst
(Oberfläche oder Browser-Sitzung): Mit einem Access-Token könnte eine Anwendung sonst einen Schlüssel einer fremden
Website unterschieben. Prüfen darf, wer die Website sehen darf (``website.view``).

Inhalte der Website (Beiträge, Termine …) sind keine Befehle: Sie gehören der Website und gehen über deren
Schnittstelle (``apps.work.website.views``); mandari speichert davon nichts.
"""

from __future__ import annotations

from typing import Final

from hub.commands import CommandError, HandlerResult

from ..website import dienste
from ..website.models import Website
from ..website.verbindung import WebsiteError
from . import Kontext, befehl

VERBINDEN: Final = "work.website.connect"
TRENNEN: Final = "work.website.disconnect"
PRUEFEN: Final = "work.website.check"
RECHT: Final = "website.manage"

UNBEKANNT: Final = "Diese Website ist mit der Organisation nicht verbunden."
NUR_PERSON: Final = "Websites verbindet nur die Person selbst in der Oberfläche, nicht eine Anwendung in ihrem Namen."

#: Fehler der Website → Feld des Befehls
_FELD: Final = {
    "adresse": "address",
    "nur_https": "address",
    "internes_netz": "address",
    "keine_schnittstelle": "address",
    "fremde_website": "key",
    "schluessel": "key",
    "anmeldung": "key",
}


def _fehler(fehler: WebsiteError, *, mit_feld: bool = True) -> CommandError:
    """Fehler der Website als Problem: Feldfehler am Feld, „nicht erreichbar“ als 503, sonst als Regel mit Satz."""
    if mit_feld and fehler.code in _FELD:
        return CommandError.rule(fehler.meldung, _FELD[fehler.code])
    if fehler.code in ("nicht_erreichbar", "ueberlastet"):
        return CommandError.of(503, "website-nicht-erreichbar", fehler.meldung)
    return CommandError.rule(fehler.meldung)


@befehl(VERBINDEN, recht=RECHT, nur_person=NUR_PERSON)
def verbinden(kontext: Kontext) -> HandlerResult:
    """Website verbinden oder ihren Schlüssel ersetzen."""
    website = None
    if kontext.inhalt.get("website"):
        website = kontext.hole(Website, kontext.inhalt["website"], meldung=UNBEKANNT, sperren=True)
    try:
        website = dienste.verbinden(
            kontext.organization,
            kontext.membership,
            # Ohne neue Adresse gilt die gespeicherte Schnittstelle (auch unter einem eigenen Pfad)
            str(kontext.inhalt.get("address") or (website.api_url if website else "")),
            str(kontext.inhalt.get("key") or ""),
            website=website,
        )
    except WebsiteError as fehler:
        raise _fehler(fehler) from None
    kontext.protokoll("update", website, beschreibung="Website", verbunden=True)
    return kontext.quittung(website, stufen=website.stufen())


@befehl(TRENNEN, recht=RECHT, nur_person=NUR_PERSON)
def trennen(kontext: Kontext) -> HandlerResult:
    """Verbindung trennen."""
    website = kontext.hole(Website, kontext.inhalt["website"], meldung=UNBEKANNT, sperren=True)
    kontext.protokoll("update", website, beschreibung="Website", verbunden=False)
    # Quittung vor dem Löschen: danach hat das Objekt keine Kennung mehr
    quittung = kontext.quittung(website, disconnected=True)
    dienste.trennen(website)
    return quittung


@befehl(PRUEFEN, recht="website.view")
def pruefen(kontext: Kontext) -> HandlerResult:
    """Verbindung prüfen und die Angaben der Website erneuern."""
    website = kontext.hole(Website, kontext.inhalt["website"], meldung=UNBEKANNT, sperren=True)
    try:
        dienste.pruefen(website)
    except WebsiteError as fehler:
        raise _fehler(fehler, mit_feld=False) from None
    return kontext.quittung(website, stufen=website.stufen())
