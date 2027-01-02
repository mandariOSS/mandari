# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fraktionssitzung an den Sitzungsdienst melden (Issue #152): der Schritt nach dem Bestätigen der Anwesenheit.

Viele Hauptsatzungen zahlen Sitzungsgeld auch für Fraktionssitzungen. Statt einer Liste per E-Mail schlägt Work nach der
bestätigten Anwesenheit die Meldung vor; der Vorstand prüft Zeiten und Personen und sendet sie. Den Stand (gemeldet,
anerkannt, abgelehnt mit Begründung) zeigt die Seite der Sitzung.

Gefragt und gesendet wird nur über die Drehscheibe (``session.faction_meeting.report_state`` und
``session.faction_meeting.submit``). Der Schritt erscheint nur, wenn die Organisation mit einer Verwaltung in dieser
Installation verbunden ist, diese Fraktionssitzungen abrechnet und die Person Teilnahmen bestätigen darf.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from django.http import QueryDict
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.work.motions.verwaltung_lokal import verbundene_verwaltung
from hub.abfragen import abfragen
from hub.commands import CommandError

from .models import FactionMeeting

logger = logging.getLogger(__name__)

STAND: Final = "session.faction_meeting.report_state"
MELDEN: Final = "session.faction_meeting.submit"
ARTEN: Final = (("gesamt", "Gesamtfraktion"), ("vorstand", "Fraktionsvorstand"), ("arbeitskreis", "Arbeitskreis"))
GEMELDET: Final = "gemeldet"
ANERKANNT: Final = "anerkannt"
ABGELEHNT: Final = "abgelehnt"

NICHT_VERBUNDEN: Final = "Ihre Organisation ist nicht mit einer Verwaltung verbunden."
NIEMAND_GEWAEHLT: Final = "Bitte mindestens eine Person auswählen."


@dataclass(frozen=True)
class Person:
    """Ein anwesendes Mitglied im Dialog; ohne Zuordnung kennt die Verwaltung zu diesem Konto keine Person."""

    konto: str
    name: str
    zugeordnet: bool
    gewaehlt: bool
    ankunft: str = ""
    abgang: str = ""


@dataclass(frozen=True)
class Meldung:
    """Stand der Meldung und die Vorbelegung des Dialogs."""

    verwaltung: str
    status: str
    titel: str
    satz: str
    beginn: str
    ende: str
    art: str
    bezeichnung: str
    #: Rechnet die Verwaltung Fraktionssitzungen dieses Tages ab?
    angenommen: bool = True
    fraktion: str = ""
    fraktionen: list[dict[str, str]] = field(default_factory=list)
    personen: list[Person] = field(default_factory=list)
    arten: tuple[tuple[str, str], ...] = ARTEN

    @property
    def offen(self) -> bool:
        """Noch nicht gemeldet: der nächste Schritt der Seite."""
        return not self.status and self.moeglich

    @property
    def moeglich(self) -> bool:
        """Lässt sich (noch) melden oder ändern: Der Sitzungsdienst rechnet ab, kennt jemanden und hat nicht entschieden."""
        return self.angenommen and self.status in ("", GEMELDET) and bool(self.fraktionen)

    @property
    def erledigt(self) -> bool:
        return self.status in (GEMELDET, ANERKANNT)

    @property
    def ohne_zuordnung(self) -> list[Person]:
        return [person for person in self.personen if not person.zugeordnet]

    @property
    def mit_zeiten(self) -> bool:
        return any(person.ankunft or person.abgang for person in self.personen)


def meldung(meeting: FactionMeeting, membership: Any) -> Meldung | None:
    """Stand für die Seite; ``None``, wenn es den Schritt für diese Sitzung oder Person nicht gibt."""
    from .invitations import can_confirm_attendance

    if (
        meeting.status != "completed"
        or meeting.attendance_confirmed_at is None
        or not can_confirm_attendance(membership)
    ):
        return None
    verwaltung = verbundene_verwaltung(meeting.organization)
    if verwaltung is None:
        return None
    try:
        daten = abfragen(
            STAND,
            {"organization": str(meeting.organization_id), "meeting": str(meeting.pk)},
            mandant=verwaltung.mandant,
            akteur=f"user:{membership.user_id}",
        )
    except CommandError as fehler:
        # Verbindung zwischendurch beendet oder Session abgeschaltet: ohne den Schritt, die Seite bleibt nutzbar
        logger.info("Meldestand der Fraktionssitzung nicht verfügbar: %s", fehler.problem.kind)
        return None
    if not daten["accepts"] and daten["report"] is None:
        return None
    return _meldung(meeting, daten)


def _meldung(meeting: FactionMeeting, daten: dict[str, Any]) -> Meldung:
    bericht, anwesenheit = daten["report"], daten["attendance"]
    personen = _personen(meeting, set(daten["assigned"]), bericht)
    art, bezeichnung = (bericht["kind"], bericht["label"]) if bericht else _art(anwesenheit["meeting_type"])
    status = bericht["status"] if bericht else ""
    titel, satz = _stand(daten["administration"], bericht, personen, bool(daten["factions"]))
    return Meldung(
        verwaltung=daten["administration"],
        status=status,
        titel=titel,
        satz=satz,
        beginn=bericht["start"] if bericht else anwesenheit["start"],
        ende=bericht["end"] if bericht else anwesenheit["end"] or "",
        art=art,
        bezeichnung=bezeichnung,
        angenommen=daten["accepts"],
        fraktion=bericht["faction"] if bericht else "",
        fraktionen=list(daten["factions"]),
        personen=personen,
    )


def _personen(meeting: FactionMeeting, zugeordnet: set[str], bericht: dict[str, Any] | None) -> list[Person]:
    """Anwesende Mitglieder nach Namen; gewählt sind beim ersten Mal alle zugeordneten, danach die gemeldeten."""
    gemeldet = {eintrag["account"]: eintrag for eintrag in bericht["accounts"]} if bericht else None
    personen = []
    for teilnahme in meeting.attendances.filter(status="present", is_guest=False).select_related("membership__user"):
        if teilnahme.membership is None:
            continue
        konto = str(teilnahme.membership.user_id)
        eintrag = (gemeldet or {}).get(konto)
        # Vorbelegt ist nur das ausdrückliche Auschecken; „anwesend seit“ hält fest, wann jemand den Haken gesetzt hat.
        # Für Gemeldete gilt, was gemeldet ist, auch ein leerer Abgang.
        abgang = _frueher_weg(meeting, teilnahme) if eintrag is None else eintrag.get("departure") or ""
        personen.append(
            Person(
                konto=konto,
                name=teilnahme.get_display_name(),
                zugeordnet=konto in zugeordnet,
                gewaehlt=konto in zugeordnet and (gemeldet is None or konto in gemeldet),
                ankunft=(eintrag or {}).get("arrival") or "",
                abgang=abgang,
            )
        )
    return sorted(personen, key=lambda person: person.name.casefold())


def _frueher_weg(meeting: FactionMeeting, teilnahme: Any) -> str:
    weg: datetime | None = teilnahme.checked_out_at
    if weg is None or meeting.end is None or not (meeting.started_at or meeting.start) < weg < meeting.end:
        return ""
    return f"{timezone.localtime(weg):%H:%M}"


def _art(sitzungsart: str) -> tuple[str, str]:
    """Art der Meldung aus dem Namen der Sitzungsart in Work; im Dialog änderbar."""
    name = sitzungsart.casefold()
    if "vorstand" in name:
        return "vorstand", ""
    if "arbeitskreis" in name or "arbeitsgruppe" in name or name.startswith(("ak ", "ag ")):
        return "arbeitskreis", sitzungsart
    return "gesamt", ""


def _stand(
    verwaltung: str, bericht: dict[str, Any] | None, personen: list[Person], mit_fraktion: bool
) -> tuple[str, str]:
    """Titel und Satz des Schritts je Stand."""
    if bericht is None:
        if not mit_fraktion:
            return (
                "Meldung an den Sitzungsdienst",
                f"{verwaltung} führt zu keinem der Anwesenden ein Mandatskonto in einer Fraktion. Der Sitzungsdienst "
                "kann die Konten verknüpfen.",
            )
        return "An den Sitzungsdienst melden", f"Grundlage des Sitzungsgelds bei {verwaltung}."
    zahl = bericht["participants"]
    wer = "eine Person" if zahl == 1 else f"{zahl} Personen"
    if bericht["status"] == ANERKANNT:
        return "Vom Sitzungsdienst anerkannt", f"{_am(bericht['decided_at'])}Gemeldet: {wer}."
    if bericht["status"] == ABGELEHNT:
        grund = f" Begründung: {bericht['note']}" if bericht["note"] else ""
        return "Vom Sitzungsdienst abgelehnt", f"{_am(bericht['decided_at'])}Gemeldet: {wer}.{grund}"
    return "An den Sitzungsdienst gemeldet", f"{_am(bericht['reported_at'])}{verwaltung} prüft die Meldung ({wer})."


def _am(zeitpunkt: str | None) -> str:
    wann = parse_datetime(zeitpunkt) if zeitpunkt else None
    return f"Am {timezone.localtime(wann):%d.%m.%Y}. " if wann is not None else ""


def inhalt(meeting: FactionMeeting, post: QueryDict) -> dict[str, Any]:
    """Formular des Dialogs in der Form des Befehls; leere Angaben fehlen."""
    teilnehmende = []
    for konto in post.getlist("teilnehmende"):
        eintrag = {"account": konto}
        for feld in ("ankunft", "abgang"):
            if wert := post.get(f"{feld}-{konto}", "").strip():
                eintrag[feld] = wert
        teilnehmende.append(eintrag)
    daten: dict[str, Any] = {
        "submitting_organization": str(meeting.organization_id),
        "meeting": str(meeting.pk),
        "beginn": post.get("beginn", "").strip(),
        "ende": post.get("ende", "").strip(),
        "art": post.get("art") or "gesamt",
        "teilnehmende": teilnehmende,
    }
    if fraktion := post.get("faction", "").strip():
        daten["faction"] = fraktion
    if daten["art"] == "arbeitskreis" and (bezeichnung := post.get("bezeichnung", "").strip()):
        daten["bezeichnung"] = bezeichnung
    return daten


def namen(meeting: FactionMeeting, konten: list[str]) -> list[str]:
    """Namen der Anwesenden zu Konten aus der Quittung, für den Hinweis „nicht zugeordnet“."""
    kennungen = [uuid.UUID(konto) for konto in konten]
    teilnahmen = meeting.attendances.filter(membership__user__in=kennungen).select_related("membership__user")
    return sorted((teilnahme.get_display_name() for teilnahme in teilnahmen), key=str.casefold)
