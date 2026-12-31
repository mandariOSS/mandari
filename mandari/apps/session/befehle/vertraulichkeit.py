# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benannter Kreis vertraulicher Unterlagen als Befehle (Issue #774); Regeln in ``services/vertraulichkeit.py``.

- **Kreis festlegen:** ``session.confidential_access.save`` an Vorlage, TOP oder Anlage. Nur wer die Unterlage selbst
  sieht (sonst 404) und ihr Bearbeitungsrecht hat (sonst 403). Die Stufe selbst setzen die Befehle der Unterlage
  (``is_confidential``).
- **Zugang wiederherstellen:** ``session.confidential_access.recover`` mit „Einstellungen verwalten“, wenn niemand mehr
  an eine Unterlage kommt. Die Administration nimmt eine **andere** Person auf und sieht dabei weder Titel noch Inhalt;
  der Grund steht im Prüfprotokoll.

Beide sendet nur die Person selbst. Prüfprotokoll und Quittung nennen Kennungen und Namen der Benannten, nie den Titel.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..models import SessionAgendaItem, SessionFile, SessionOrganization, SessionPaper, SessionRole, SessionUser
from ..services import vertraulichkeit
from . import Kontext, befehl
from .anlagen import FEHLENDES_RECHT, UNBEKANNT, ZIEL_RECHTE, _anlage, _ziel

KREIS_SPEICHERN: Final = "session.confidential_access.save"
WIEDERHERSTELLEN: Final = "session.confidential_access.recover"

NICHT_VERTRAULICH: Final = "Die Unterlage ist nicht vertraulich. Einen Kreis gibt es nur für Vertrauliches."
EMPFAENGER_UNBEKANNT: Final = "Mindestens eine Angabe ist nicht (mehr) bekannt. Bitte die Seite neu laden."
PERSON_UNBEKANNT: Final = "Die Person ist nicht bekannt oder ihr Zugang ist gesperrt."
NICHT_SELBST: Final = (
    "Sich selbst können Sie nicht aufnehmen. Bitte wählen Sie die Person, die mit der Unterlage arbeiten soll."
)
SCHON_BENANNT: Final = "Die Person gehört schon zum Kreis."
GRUND_FEHLT: Final = "Bitte einen Grund angeben."

#: Feld im Befehl je Empfängerart (``vertraulichkeit.Empfaenger``)
_FELDER: Final = {"personen": "users", "rollen": "roles", "gremien": "organizations"}


@befehl(KREIS_SPEICHERN, eines_von=("edit_papers", "edit_meetings", "process_applications"), nur_person=True)
def kreis_speichern(kontext: Kontext) -> HandlerResult:
    """Den Kreis einer vertraulichen Unterlage auf genau diese Personen, Rollen, Ämter und Gremien setzen."""
    inhalt = kontext.inhalt
    objekt = _unterlage(kontext)
    if not objekt.is_confidential:
        raise CommandError.of(409, "nicht-vertraulich", NICHT_VERTRAULICH)
    _sperren(objekt)
    empfaenger = vertraulichkeit.Empfaenger(
        **{art: frozenset(str(kennung) for kennung in inhalt[feld]) for art, feld in _FELDER.items()}
    )
    if not empfaenger and not (isinstance(objekt, SessionAgendaItem) and vertraulichkeit.abgeleitet(objekt)):
        raise CommandError.rule(vertraulichkeit.KREIS_LEER, "users")
    fehlend = vertraulichkeit.unbekannt(kontext.tenant, empfaenger, vertraulichkeit.benannt(objekt))
    if fehlend:
        raise CommandError.invalid(EMPFAENGER_UNBEKANNT, {_FELDER[art]: EMPFAENGER_UNBEKANNT for art in fehlend})
    dazu, weg = vertraulichkeit.kreis_setzen(objekt, empfaenger, von=kontext.session_user)
    if dazu or weg:
        kontext.protokoll("update", objekt, vertraulicher_kreis={"dazu": _namen(dazu), "entfernt": _namen(weg)})
    return kontext.quittung(objekt)


@befehl(WIEDERHERSTELLEN, recht="manage_settings", nur_person=True, bestaetigung=True)
def wiederherstellen(kontext: Kontext) -> HandlerResult:
    """Eine andere Person in den Kreis aufnehmen, ohne die Unterlage zu sehen; mit Grund im Prüfprotokoll."""
    inhalt = kontext.inhalt
    modell, bezug = {
        "paper": (SessionPaper, "tenant"),
        "agenda_item": (SessionAgendaItem, "meeting__tenant"),
        "file": (SessionFile, "tenant"),
    }[inhalt["target_type"]]
    objekt = kontext.hole(modell, inhalt["target"], meldung=UNBEKANNT, sperren=True, **{bezug: kontext.tenant})
    if not objekt.is_confidential:
        raise CommandError.of(409, "nicht-vertraulich", NICHT_VERTRAULICH)
    grund = str(inhalt["reason"]).strip()
    if not grund:
        raise CommandError.rule(GRUND_FEHLT, "reason")
    if kontext.session_user is not None and str(inhalt["user"]) == str(kontext.session_user.pk):
        raise CommandError.rule(NICHT_SELBST, "user")
    bisher = vertraulichkeit.benannt(objekt)
    person = str(inhalt["user"])
    if person in bisher.personen:
        raise CommandError.rule(SCHON_BENANNT, "user")
    neu = vertraulichkeit.Empfaenger(personen=bisher.personen | {person}, rollen=bisher.rollen, gremien=bisher.gremien)
    if vertraulichkeit.unbekannt(kontext.tenant, neu, bisher):
        raise CommandError.rule(PERSON_UNBEKANNT, "user")
    dazu, _ = vertraulichkeit.kreis_setzen(objekt, neu, von=kontext.session_user)
    kontext.protokoll("update", objekt, vertraulicher_kreis={"wiederhergestellt": _namen(dazu)}, grund=grund)
    return kontext.quittung(objekt, user=person)


def _unterlage(kontext: Kontext) -> Any:
    """Die Unterlage mit Bearbeitungsrecht (sonst 403), soweit die Person sie sieht (sonst 404)."""
    art = kontext.inhalt["target_type"]
    if art == "file":
        return _anlage(kontext, kontext.inhalt["target"])
    if ZIEL_RECHTE[art] not in kontext.rechte:
        raise CommandError.of(403, "keine-berechtigung", FEHLENDES_RECHT)
    return _ziel(kontext, art, kontext.inhalt["target"])


def _sperren(objekt: Any) -> None:
    """Zeile bis zum Ende des Befehls sperren: zwei gleichzeitige Änderungen des Kreises warten aufeinander."""
    type(objekt)._default_manager.select_for_update(of=("self",)).filter(pk=objekt.pk).values_list("pk").first()


def _namen(empfaenger: vertraulichkeit.Empfaenger) -> list[str]:
    """Benannte mit Namen für das Prüfprotokoll."""
    # mandant: Die Benannten hat ``vertraulichkeit`` vorher im Mandanten der Unterlage gesucht
    personen = SessionUser.objects.select_related("user").filter(pk__in=empfaenger.personen)
    # mandant: siehe oben
    rollen = SessionRole.objects.filter(pk__in=empfaenger.rollen)
    # mandant: siehe oben
    gremien = SessionOrganization.objects.filter(pk__in=empfaenger.gremien)

    def sortiert(werte: Iterable[str]) -> list[str]:
        return sorted(werte, key=str.casefold)

    return [
        *sortiert(p.user.get_display_name() for p in personen),
        *sortiert(f"Rolle {rolle.name}" for rolle in rollen),
        *sortiert(gremium.name for gremium in gremien),
    ]
