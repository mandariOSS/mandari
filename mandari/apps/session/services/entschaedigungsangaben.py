# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Angaben zur Entschädigung, die Mandatstragende selbst einreichen (Issue #152): Kilometer, Stunden und Belege.

- **Was sich einreichen lässt** (:func:`arten`): nur Arten, für die die Verwaltung eine Entschädigungsregel hat, die am
  Tag des Anlasses gilt. Ohne solche Regeln gibt es den Weg für die Person nicht.
- **Anlass** (:func:`anlaesse`): eine eigene, anrechenbare Anwesenheit, die eigene Teilnahme an einer
  Fraktionssitzung oder ein anderer Tag, dann mit Beschreibung. Alles bis zu ein Jahr zurück.
- **Vorschlag für die Verwaltung** (:class:`Pruefung`): Postenart, Satz und Betrag nach der Regel am Tag des Anlasses,
  dazu, was beim Prüfen auffällt (andere Entfernung im Profil, mehr Stunden als die Anwesenheit ergibt). Gerechnet wird
  mit demselben Regelwerk wie im Abrechnungslauf; gibt es den Posten schon, gilt die Regel, die an ihm steht. Stammt er
  aus einem früheren Beleg, kommt der neue Betrag dazu.
- **Übernehmen und Ablehnen:** ``apps/session/befehle/angaben.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final

from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from apps.common.uploads import MB, PDF

from ..models import (
    ANGABEARTEN,
    POSTENARTEN,
    SessionAllowance,
    SessionAttendance,
    SessionEntschaedigungsangabe,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionFraktionssitzungTeilnahme,
    SessionPerson,
)
from . import allowance_service, entschaedigung_service
from .entschaedigung_service import EIGENER_SATZ, VERDIENSTAUSFALL_ART, Anlass, Regelwerk

VERDIENSTAUSFALL: Final = "verdienstausfall"
KM: Final = "km"
STUNDEN: Final = "stunden"
BETRAG: Final = "betrag"
#: Womit eine Art angegeben wird; alles andere als Betrag laut Beleg
EINHEITEN: Final = {
    "fahrtkosten_km": KM,
    VERDIENSTAUSFALL: STUNDEN,
    entschaedigung_service.HAUSHALTSFUEHRUNG: STUNDEN,
}
#: So weit darf der Anlass zurückliegen (Tage)
FRIST: Final = 366
#: Mehr offene Angaben einer Person nimmt Session nicht an
MAX_OFFEN: Final = 50
MAX_BYTES: Final = 10 * MB
BELEG_ENDUNGEN: Final = PDF | {".png", ".jpg", ".jpeg"}
MAX_STUNDEN: Final = Decimal("24")
MAX_KM: Final = Decimal("2000")


def einheit(art: str) -> str:
    """``km``, ``stunden`` oder ``betrag``."""
    return EINHEITEN.get(art, BETRAG)


@dataclass(frozen=True)
class Art:
    """Eine Art zur Auswahl; ohne Einheit km oder Stunden braucht sie einen Beleg."""

    wert: str
    text: str
    einheit: str


def fruehester_tag() -> date:
    return timezone.localdate() - timedelta(days=FRIST)


def arten(tenant: Any, *, am: date | None = None) -> list[Art]:
    """Arten, für die eine Regel gilt oder in der Frist galt; mit ``am`` nur, was an diesem Tag galt."""
    regeln = set(
        SessionEntschaedigungsregel.objects.filter(tenant=tenant, gueltig_ab__lte=am or timezone.localdate())
        .filter(Q(gueltig_bis__isnull=True) | Q(gueltig_bis__gte=am or fruehester_tag()))
        .values_list("art", flat=True)
    )
    if regeln & set(VERDIENSTAUSFALL_ART.values()):
        regeln.add(VERDIENSTAUSFALL)
    return [Art(wert, text, einheit(wert)) for wert, text in ANGABEARTEN if wert in regeln]


def anwesenheiten(person: SessionPerson) -> QuerySet[SessionAttendance]:
    """Eigene anrechenbare Anwesenheiten der letzten zwölf Monate, die neueste zuerst."""
    return (
        SessionAttendance.objects.filter(
            allowance_service.basis_q(""),
            person=person,
            meeting__tenant_id=person.tenant_id,
            meeting__start__date__gte=fruehester_tag(),
            meeting__start__lte=timezone.now(),
        )
        .select_related("meeting__organization")
        .order_by("-meeting__start")
    )


def teilnahmen(person: SessionPerson) -> QuerySet[SessionFraktionssitzungTeilnahme]:
    """Eigene Teilnahmen an gemeldeten oder anerkannten Fraktionssitzungen der letzten zwölf Monate."""
    return (
        SessionFraktionssitzungTeilnahme.objects.filter(
            person=person,
            sitzung__tenant_id=person.tenant_id,
            sitzung__datum__gte=fruehester_tag(),
            sitzung__datum__lte=timezone.localdate(),
        )
        .exclude(sitzung__status=SessionFraktionssitzung.STATUS_ABGELEHNT)
        .select_related("sitzung__fraktion")
        .order_by("-sitzung__datum")
    )


def eigene(person: SessionPerson) -> list[SessionEntschaedigungsangabe]:
    """
    Angaben der Person, die noch etwas sagen: offene, abgelehnte und übernommene mit einem Hinweis der Verwaltung.
    Übernommene ohne Hinweis stehen nur als Posten in der Übersicht.
    """
    angaben = (
        SessionEntschaedigungsangabe.objects.filter(tenant_id=person.tenant_id, person=person)
        .filter(Q(status=SessionEntschaedigungsangabe.EINGEREICHT) | Q(entschieden_am__date__gte=fruehester_tag()))
        .select_related("attendance__meeting__organization", "fraktionsteilnahme__sitzung__fraktion")
        .order_by("-created_at")
    )
    # Der Hinweis ist verschlüsselt, deshalb hier und nicht in der Abfrage
    return [a for a in angaben if a.status != SessionEntschaedigungsangabe.UEBERNOMMEN or a.begruendung]


def abgerechnet(angabe: SessionEntschaedigungsangabe) -> bool:
    """Gibt es zu Anlass und Art schon einen Posten, der sich nicht mehr ändern lässt?"""
    if not (angabe.attendance or angabe.fraktionsteilnahme):
        return False
    return (
        SessionAllowance.objects.filter(
            tenant_id=angabe.tenant_id,
            attendance=angabe.attendance,
            fraktionsteilnahme=angabe.fraktionsteilnahme,
            kind=angabe.art,
        )
        .exclude(status="pending", export_reference="")
        .exists()
    )


# --- Prüfung durch die Verwaltung -----------------------------------------------------------------------------------


@dataclass
class Pruefung:
    """Vorschlag zu einer Angabe: der Posten, der beim Übernehmen entsteht oder geändert wird."""

    angabe: Any
    kind: str
    menge: Decimal | None = None
    einzelsatz: Decimal | None = None
    #: ``None``: nicht berechenbar, die Verwaltung gibt den Betrag selbst an
    betrag: Decimal | None = None
    #: Posten desselben Anlasses und derselben Art, wenn es ihn schon gibt
    posten: Any = None
    #: Der Posten stammt aus einem früheren Beleg: ``betrag`` ist die Summe, nicht der Betrag dieser Angabe
    dazu: bool = False
    hinweise: list[str] = field(default_factory=list)

    @property
    def art_text(self) -> str:
        return _artname(self.kind)

    @property
    def einheit(self) -> str:
        return einheit(self.angabe.art)

    @property
    def posten_offen(self) -> bool:
        """Es gibt den Posten, und er lässt sich noch ändern."""
        return self.posten is not None and self.posten.status == "pending" and not self.posten.export_reference


#: Posten desselben Anlasses, nach Anwesenheit oder Teilnahme und Art
Bestand = dict[tuple[uuid.UUID | None, str], Any]


def offene(tenant: Any) -> QuerySet[SessionEntschaedigungsangabe]:
    """Angaben, über die noch niemand entschieden hat, die älteste zuerst."""
    return (
        SessionEntschaedigungsangabe.objects.filter(tenant=tenant, status=SessionEntschaedigungsangabe.EINGEREICHT)
        .select_related(
            "person",
            "attendance__person",
            "attendance__meeting__organization",
            "fraktionsteilnahme__person",
            "fraktionsteilnahme__sitzung__fraktion",
        )
        .order_by("created_at")
    )


def pruefen(
    tenant: Any,
    angaben: Sequence[Any],
    *,
    kind: str | None = None,
    menge: Decimal | None = None,
    sperren: bool = False,
) -> list[Pruefung]:
    """
    Vorschlag je Angabe nach der Regel am Tag des Anlasses; lädt Regeln, Profile und Posten für alle auf einmal.

    ``kind`` und ``menge`` ersetzen die Vorgabe (Entscheidung der Verwaltung). Ohne eigene Menge gilt höchstens, was die
    Regel an Stunden je Tag zulässt. ``sperren``: vorhandene Posten bis zum Ende der Transaktion sperren (Übernehmen).
    """
    if not angaben:
        return []
    tage = [angabe.datum for angabe in angaben]
    werk = Regelwerk.laden(tenant, {angabe.person_id for angabe in angaben}, min(tage), max(tage))
    bestand = _bestand(tenant, angaben, sperren=sperren)
    return [_vorschlag(angabe, werk, bestand, kind, menge) for angabe in angaben]


def _bestand(tenant: Any, angaben: Sequence[Any], *, sperren: bool) -> Bestand:
    uebernommen = SessionEntschaedigungsangabe.objects.filter(
        tenant=tenant, posten=OuterRef("pk"), status=SessionEntschaedigungsangabe.UEBERNOMMEN
    )
    posten = (
        SessionAllowance.objects.filter(tenant=tenant)
        .filter(
            Q(attendance_id__in=[a.attendance_id for a in angaben if a.attendance_id])
            | Q(fraktionsteilnahme_id__in=[a.fraktionsteilnahme_id for a in angaben if a.fraktionsteilnahme_id])
        )
        .select_related("regel")
        .annotate(aus_angabe=Exists(uebernommen))
    )
    if sperren:
        posten = posten.select_for_update(of=("self",))
    return {(p.attendance_id or p.fraktionsteilnahme_id, p.kind): p for p in posten}


def _vorschlag(angabe: Any, werk: Regelwerk, bestand: Bestand, kind: str | None, menge: Decimal | None) -> Pruefung:
    unlesbar = angabe.person_id in werk.unlesbar
    profil = None if unlesbar else werk.profile.get(angabe.person_id)
    kind = kind or _postenart(angabe.art, profil)
    bezug = angabe.attendance_id or angabe.fraktionsteilnahme_id
    ergebnis = Pruefung(angabe, kind, posten=bestand.get((bezug, kind)))
    if unlesbar:
        ergebnis.hinweise.append("Das Entschädigungsprofil ist gerade nicht lesbar.")
    if ergebnis.posten is not None and not ergebnis.posten_offen:
        ergebnis.hinweise.append("Der Posten zu diesem Anlass ist nicht mehr offen, übernehmen geht deshalb nicht.")
    anderer = _anderer_posten(bestand, bezug, kind)
    if anderer is not None:
        ergebnis.hinweise.append(f"Für diesen Anlass gibt es schon einen Posten „{_artname(anderer.kind)}“.")
    anlass = _anlass(angabe)
    # Ein vorhandener Posten behält seine Regel; der Vorschlag rechnet mit ihr, wie danach das Speichern
    regel = getattr(ergebnis.posten, "regel", None) or werk.regel(kind, anlass)
    if regel is None:
        ergebnis.hinweise.append("Für diesen Tag und Anlass gilt keine Regel.")
    elif ergebnis.posten is None and not werk.zaehler.erlaubt(
        angabe.person_id, entschaedigung_service.Vorschlag(kind, Decimal(0), regel=regel), angabe.datum
    ):
        ergebnis.hinweise.append("Die Höchstzahl der Regel ist an diesem Tag oder in diesem Jahr schon erreicht.")
    if ergebnis.einheit == BETRAG:
        ergebnis.dazu = ergebnis.posten_offen and ergebnis.posten.aus_angabe
        summe = angabe.betrag + (ergebnis.posten.amount if ergebnis.dazu else 0)
        ergebnis.betrag = _gedeckelt(summe, regel)
        if ergebnis.betrag != summe:
            ergebnis.hinweise.append(f"Die Regel zahlt höchstens {allowance_service.csv_amount(ergebnis.betrag)} €.")
        return ergebnis
    ergebnis.menge = menge if menge is not None else angabe.menge
    if ergebnis.einheit == KM and profil is not None and profil.entfernung and profil.entfernung * 2 != angabe.menge:
        ergebnis.hinweise.append(f"Im Profil stehen {_zahl(profil.entfernung * 2)} km hin und zurück.")
    if regel is None:
        return ergebnis
    if ergebnis.einheit == STUNDEN:
        _stunden_pruefen(ergebnis, anlass, regel, werk, eigene_menge=menge is not None)
    satz = regel.betrag
    if kind in EIGENER_SATZ:
        eigener = profil.stundensatz_betrag if profil is not None else None
        if eigener is None:
            ergebnis.hinweise.append("Im Entschädigungsprofil fehlt der Stundensatz.")
            return ergebnis
        satz = min(eigener, satz)
    ergebnis.einzelsatz = satz
    ergebnis.betrag = _gedeckelt((ergebnis.menge or Decimal(0)) * satz, regel)
    return ergebnis


def _postenart(art: str, profil: Any) -> str:
    """Postenart zur Angabe; beim Verdienstausfall nach dem Profil, ohne Angabe dort der Regelsatz."""
    if art != VERDIENSTAUSFALL:
        return art
    return VERDIENSTAUSFALL_ART.get(getattr(profil, "verdienstausfall", "") or "", VERDIENSTAUSFALL_ART["regel"])


def postenarten(art: str) -> list[tuple[str, str]]:
    """Postenarten zur Wahl der Verwaltung: beim Verdienstausfall alle, sonst nur die eine der Angabe."""
    if art != VERDIENSTAUSFALL:
        return [(art, _artname(art))]
    return [(kind, _artname(kind)) for kind in VERDIENSTAUSFALL_ART.values()]


def _artname(kind: str) -> str:
    return str(dict(POSTENARTEN).get(kind, kind))


def _anderer_posten(bestand: Bestand, bezug: Any, kind: str) -> Any:
    """Posten desselben Anlasses, der dieselbe Zeit oder denselben Weg unter anderem Namen zahlt."""
    zeit = {*VERDIENSTAUSFALL_ART.values(), entschaedigung_service.HAUSHALTSFUEHRUNG}
    weg = {entschaedigung_service.WEGEPAUSCHALE, entschaedigung_service.FAHRTKOSTEN_KM, "fahrtkosten_beleg"}
    for gruppe in (zeit, weg):
        if kind in gruppe:
            for andere in sorted(gruppe - {kind}):
                posten = bestand.get((bezug, andere))
                if posten is not None and posten.status != "cancelled":
                    return posten
    return None


def _anlass(angabe: Any) -> Anlass:
    if angabe.attendance is not None:
        return entschaedigung_service.anlass_aus_anwesenheit(angabe.attendance)
    if angabe.fraktionsteilnahme is not None:
        return entschaedigung_service.anlass_aus_teilnahme(angabe.fraktionsteilnahme)
    return Anlass(person=angabe.person, art="", gremium=None, tag=angabe.datum, beginn=None, ende=None)


def _stunden_pruefen(ergebnis: Pruefung, anlass: Anlass, regel: Any, werk: Regelwerk, *, eigene_menge: bool) -> None:
    """Stunden mit der Anwesenheit vergleichen und auf die an diesem Tag noch freien Stunden der Regel begrenzen."""
    angegeben = ergebnis.menge or Decimal(0)
    nach_regel = entschaedigung_service.stunden(anlass, regel)
    if nach_regel is not None and angegeben > nach_regel:
        ergebnis.hinweise.append(f"Aus Anwesenheit und Regel ergeben sich {_zahl(nach_regel)} Stunden.")
    if regel.hoechststunden_tag is None:
        return
    gezaehlt = werk.zaehler.stunden[(anlass.person.pk, anlass.tag)]
    if ergebnis.posten is not None and ergebnis.posten.status != "cancelled":
        gezaehlt -= ergebnis.posten.menge or Decimal(0)
    frei = max(regel.hoechststunden_tag - gezaehlt, Decimal(0))
    if angegeben > frei:
        ergebnis.hinweise.append(f"Nach der Regel sind an diesem Tag noch {_zahl(frei)} Stunden frei.")
        if not eigene_menge:
            ergebnis.menge = frei


def _gedeckelt(betrag: Decimal, regel: Any) -> Decimal:
    betrag = betrag.quantize(Decimal("0.01"))
    grenze = regel.hoechstbetrag if regel is not None else None
    return min(betrag, grenze) if grenze is not None else betrag


def _zahl(wert: Decimal) -> str:
    """Kilometer oder Stunden ohne überflüssige Nullen: „12“ oder „3,5“."""
    return f"{wert.normalize():f}".replace(".", ",")
