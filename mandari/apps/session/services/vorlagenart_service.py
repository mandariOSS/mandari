# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagenarten je Mandant (Issue #150).

Eine Vorlagenart (``SessionPaperKind``) gehört zu einer festen Grundart (``VORLAGENARTEN``). Sie legt fest, welche
Abschnitte der Hausvorlage das Dokument hat, welche davon und welche Angaben vor der Vorlage zur Freigabe ausgefüllt
sein müssen, welche Beratungsfolge eine neue Vorlage bekommt sowie Nummernkreis und Hausvorlage. Was eine Art nicht
selbst regelt, nimmt die Vorgabe der Grundart (``VORGABEN``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apps.session.models import SessionPaper, SessionPaperKind, SessionTenant


@dataclass(frozen=True)
class Vorgabe:
    """Vorgabe einer Grundart: Kürzel und Abschnitte des Dokuments in ihrer Reihenfolge."""

    kuerzel: str
    abschnitte: tuple[str, ...]


#: Vorgaben je Grundart; Abschnittsschlüssel aus ``hausvorlage_service.STANDARD_ABSCHNITTE``
VORGABEN: dict[str, Vorgabe] = {
    "proposal": Vorgabe("BV", ("beschlussvorschlag", "sachverhalt", "begruendung", "finanzen", "klima")),
    "report": Vorgabe("MV", ("sachverhalt", "finanzen")),
    "motion": Vorgabe("A", ("beschlussvorschlag", "begruendung")),
    "inquiry": Vorgabe("AF", ("fragen", "begruendung")),
    "major_inquiry": Vorgabe("GA", ("fragen", "begruendung")),
    "answer": Vorgabe("AW", ("antwort",)),
    "recommendation": Vorgabe("BE", ("beschlussvorschlag", "begruendung")),
    "amendment": Vorgabe("ÄA", ("beschlussvorschlag", "begruendung")),
    "resolution": Vorgabe("R", ("beschlussvorschlag", "begruendung")),
    "bylaw": Vorgabe("S", ("beschlussvorschlag", "sachverhalt", "begruendung", "finanzen")),
    "budget": Vorgabe("H", ("beschlussvorschlag", "sachverhalt", "finanzen")),
    "other": Vorgabe("SO", ("sachverhalt",)),
}

#: Angaben, die eine Art vor der Vorlage zur Freigabe verlangen kann (Feld der Vorlage → Bezeichnung)
PFLICHTANGABEN: dict[str, str] = {
    "date": "Datum",
    "deadline": "Frist",
    "main_organization": "Federführendes Gremium",
    "lead_department": "Federführendes Amt",
    "originator_organization": "Einreichendes Gremium",
    "has_financial_impact": "Finanzielle Auswirkungen",
}

#: Rollen einer Station der Standard-Beratungsfolge (wie ``SessionConsultation.ROLE_CHOICES``)
ROLLEN = ("preliminary", "hearing", "decision", "information")


@dataclass(frozen=True)
class Station:
    """Station der Standard-Beratungsfolge: Gremium und Rolle."""

    gremium: str
    rolle: str


@dataclass(frozen=True)
class Regeln:
    """Regeln einer Vorlagenart nach Anwendung der Vorgaben der Grundart."""

    abschnitte: tuple[str, ...]
    pflichtabschnitte: tuple[str, ...]
    pflichtangaben: tuple[str, ...]
    beratungsfolge: tuple[Station, ...]


def _liste(wert: Any, erlaubt: Any = None) -> tuple[str, ...] | None:
    if not isinstance(wert, list):
        return None
    ergebnis: list[str] = []
    for eintrag in wert:
        if isinstance(eintrag, str) and eintrag not in ergebnis and (erlaubt is None or eintrag in erlaubt):
            ergebnis.append(eintrag)
    return tuple(ergebnis)


def regeln(art: SessionPaperKind | None, grundart: str) -> Regeln:
    """Regeln einer Art; fehlt die Art oder ein Wert, gilt die Vorgabe der Grundart."""
    roh: dict[str, Any] = art.rules if art is not None and isinstance(art.rules, dict) else {}
    vorgabe = VORGABEN.get(grundart, VORGABEN["other"])
    abschnitte = _liste(roh.get("sections"))
    stationen: list[Station] = []
    for eintrag in roh.get("consultations") or []:
        if isinstance(eintrag, dict) and isinstance(eintrag.get("organization"), str):
            rolle = eintrag.get("role") if eintrag.get("role") in ROLLEN else "preliminary"
            stationen.append(Station(eintrag["organization"], str(rolle)))
    return Regeln(
        abschnitte=abschnitte if abschnitte else vorgabe.abschnitte,
        pflichtabschnitte=_liste(roh.get("required_sections")) or (),
        pflichtangaben=_liste(roh.get("required_fields"), PFLICHTANGABEN) or (),
        beratungsfolge=tuple(stationen),
    )


def kuerzel(art: SessionPaperKind) -> str:
    """Kürzel der Art; ohne eigenes das der Grundart."""
    return str(art.short_name or VORGABEN.get(art.paper_type, VORGABEN["other"]).kuerzel)


def ensure_defaults(tenant: SessionTenant) -> None:
    """Fehlende Arten der Grundarten anlegen (neuer Mandant, wie die Datenmigration session/0087)."""
    from apps.session.models import VORLAGENARTEN, SessionPaperKind

    vorhanden = set(SessionPaperKind.objects.filter(tenant=tenant).values_list("paper_type", flat=True))
    SessionPaperKind.objects.bulk_create(
        [
            SessionPaperKind(tenant=tenant, paper_type=grundart, order=nummer)
            for nummer, (grundart, _) in enumerate(VORLAGENARTEN)
            if grundart not in vorhanden
        ]
    )


def arten(tenant: SessionTenant, *, nur_aktive: bool = True) -> list[SessionPaperKind]:
    """Arten des Mandanten in ihrer Reihenfolge."""
    from apps.session.models import SessionPaperKind

    abfrage = SessionPaperKind.objects.filter(tenant=tenant).select_related("number_range", "house_template")
    if nur_aktive:
        abfrage = abfrage.filter(is_active=True)
    return list(abfrage.order_by("order", "created_at"))


def art_fuer(paper: SessionPaper) -> SessionPaperKind | None:
    """Art einer Vorlage: die gewählte oder die erste aktive zur Grundart."""
    from apps.session.models import SessionPaperKind

    if paper.kind_id is not None:
        return paper.kind
    return (
        SessionPaperKind.objects.filter(tenant_id=paper.tenant_id, paper_type=paper.paper_type, is_active=True)
        .order_by("order", "created_at")
        .first()
    )


def auswahl(tenant: SessionTenant, *, aktuelle: SessionPaperKind | None = None) -> list[tuple[str, str]]:
    """Auswahl im Formular: (Kennung, „Kürzel – Bezeichnung“); eine inaktive aktuelle Art bleibt wählbar."""
    liste = arten(tenant)
    if aktuelle is not None and all(art.pk != aktuelle.pk for art in liste):
        liste.append(aktuelle)
    return [(str(art.pk), f"{kuerzel(art)} – {art.label}") for art in liste]
