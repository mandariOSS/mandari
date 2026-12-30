# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Reiter „Beratungsverlauf“ der Sitzungsvorbereitung (Issue #1855): der Weg der Vorlage eines TOPs an einer Stelle.

Stationen, Stand-Satz und die Spur der eigenen Organisation kommen aus ``apps.work.ris.weg``, derselben Quelle wie auf
der Vorgangsseite der Recherche. Hier entsteht daraus die Antwort für die Seite: Die Station der gerade vorbereiteten
Sitzung ist gekennzeichnet, die übrigen führen in ihre Vorbereitung, verbundene Vorlagen in die Recherche. Zwischen den
Beratungen stehen die Fraktionssitzungen mit Beschluss und Notizen (Issue #1826), soweit die Person den TOP dort sehen
darf; den Beschluss übernimmt sie mit einem Knopf als Position.

Gelesen wird nur; der Abruf kommt erst, wenn jemand den Reiter öffnet (``AgendaVerlaufAPIView``), nicht für alle TOPs
mit dem Seitenaufbau. Recht ist „Sitzungen vorbereiten“ wie für die übrigen Reiter.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from django.urls import reverse
from django.utils import timezone

from apps.work.ris import weg as wege

from . import selectors

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization
    from insight_core.models import OParlAgendaItem


def _datum(wert: date | datetime | None) -> str:
    """„20.02.2026“; ohne Datum leer."""
    if wert is None:
        return ""
    if isinstance(wert, datetime) and timezone.is_aware(wert):
        wert = timezone.localtime(wert)
    return wert.strftime("%d.%m.%Y")


def _position(position: Any) -> dict[str, Any] | None:
    """Position der Organisation an einer Station (``apps.work.ris.fraktion.Position``)."""
    if position is None:
        return None
    return {
        "code": position.code,
        "label": position.label,
        "endgueltig": position.endgueltig,
        "ergebnis": position.ergebnis,
        "begruendung": position.begruendung,
        "rede": position.rede,
        "abweichend": position.abweichend,
    }


def _fraktion(beratung: Any) -> dict[str, Any] | None:
    """Was die Fraktionssitzung beschlossen und notiert hat (``apps.work.faction.rueckfluss.Fraktionsberatung``)."""
    if beratung is None:
        return None
    return {
        "beschluss": beratung.beschluss,
        "beschlusstext": beratung.beschlusstext,
        "notiz": beratung.notiz,
        "position": beratung.position,
    }


def _station(organization: Organization, station: wege.Station, hier: OParlAgendaItem) -> dict[str, Any]:
    ist_hier = station.punkt_id == hier.pk or (station.punkt_id is None and station.sitzung_id == hier.meeting_id)
    if station.art == wege.FRAKTION:
        ziel = wege.seite(organization, station)
    else:
        ziel = "" if ist_hier else wege.vorbereitung(organization, station)
    return {
        "art": station.art,
        "gremium": station.titel,
        "datum": "" if station.voraussichtlich else (_datum(station.wann) or station.datum_text),
        "voraussichtlich": _datum(station.wann) if station.voraussichtlich else "",
        "zustand": station.zustand,
        "zustandText": station.zustand_text,
        "sonderweg": station.sonderweg,
        "detail": station.detail,
        "ergebnis": station.ergebnis,
        "entscheidet": station.entscheidet,
        "oeffentlich": station.oeffentlich,
        "hinweis": station.hinweis,
        "zitat": station.zitat,
        "hier": ist_hier,
        "vorbereitungUrl": ziel,
        "vorlageUrl": wege.seite(organization, station) if station.vorlage_id is not None else "",
        "position": _position(station.position),
        "fraktion": _fraktion(station.beratung),
    }


def _eingebracht(weg: wege.Weg) -> dict[str, Any] | None:
    """Erste Station: Datum, Art und Antragsteller der Vorlage, dazu das eigene Dokument, aus dem sie entstand."""
    anfang = weg.eingebracht
    if anfang is None:
        return None
    dokument = anfang.dokument
    return {
        "datum": _datum(anfang.wann),
        "art": anfang.art,
        "von": anfang.von,
        "dokument": {"titel": dokument.titel, "status": dokument.status, "url": dokument.url} if dokument else None,
    }


def weg_der_vorlage(
    organization: Organization, agenda_item: OParlAgendaItem, membership: Membership | None = None
) -> dict[str, Any]:
    """
    Weg der Vorlage eines TOPs für den Reiter „Beratungsverlauf“.

    ``vorlage`` ist ``None`` für TOPs ohne Vorlage; dann gibt es auch keine Stationen. Sonst: Stand-Satz, Einbringung,
    Stationen in zeitlicher Reihenfolge (ohne Termin am Ende) und die Vorgangsseite der Recherche.
    """
    paper = selectors.get_primary_paper_for_item(agenda_item)
    if paper is None:
        return {"vorlage": None, "stand": "", "eingebracht": None, "stationen": []}

    weg = wege.weg_der_vorlage(organization, paper, membership=membership)
    return {
        "vorlage": {
            "name": paper.name or "Ohne Titel",
            "reference": paper.reference or "",
            "paperType": paper.paper_type or "",
            "url": reverse("work:ris_paper_detail", kwargs={"org_slug": organization.slug, "paper_id": paper.pk}),
        },
        "stand": weg.stand,
        "eingebracht": _eingebracht(weg),
        "stationen": [_station(organization, station, agenda_item) for station in weg.stationen],
    }
