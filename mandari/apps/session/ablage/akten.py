# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Akten der Ablage (Issue #154): automatisch angelegt, nach dem Aktenplan geordnet, nach der zentralen Prüfung sichtbar.

**Automatisch:** Jede Vorlage hat ihre Vorgangsakte, jede Sitzung ihre Sitzungsakte, jedes Gremium seine Gremienakte.
Sie entstehen mit dem Objekt (Signal beim Anlegen, ``signale.py``); den Bestand legt die Migration ``session.0091`` an,
nachträglich fehlende ``fehlende_anlegen`` (Verwaltungsbefehl ``session_akten_anlegen`` und nach jedem ``migrate``,
``post_migrate_anlegen``). Freie Ordner legt die Verwaltung über Befehle an.

**Dokumente einer Akte:** In Vorgangs- und Sitzungsakten liegen die Anlagen der Vorlage bzw. der Sitzung und ihrer
TOPs (Anlagen an einer Vorlage gehören immer zur Vorgangsakte, auch wenn sie zusätzlich an einem TOP hängen, wie
``file_service.file_parent``). Gremienakten und Ordner enthalten die Dokumente, die dort abgelegt sind
(``SessionFile.akte``). Dazu kommen in jeder Akte die Dokumente, die mandari beim Abschluss eingefroren und dort abgelegt
hat (Niederschrift, Einladung, Beschlussauszug; ``uebergabe``). Anhänge eingereichter Anträge gehören erst mit ihrer
Vorlage dazu.

**Aktenzeichen und Aufbewahrung:** Eine Akte steht unter dem Eintrag des Aktenplans, den die Verwaltung von Hand
gewählt hat, sonst unter dem der genauesten Zuordnungsregel (``Regelwerk``). Das Aktenzeichen ist das Kennzeichen dieses
Eintrags. Die Aufbewahrungsfrist eines Dokuments ist seine eigene, sonst die seiner Akte, sonst die des Eintrags.

**Sichtbarkeit:** Vorgangsakten nur mit „Vorlagen ansehen“ und nach der Regel für Vorlagen, Sitzungsakten nur mit
„Sitzungen ansehen“ und nach der Regel für Sitzungen; Gremienakten und Ordner mit einem der beiden Rechte. Dokumente
nach der Anlagenregel (``SessionFile.objects.visible_to``); Dokumente ohne Vorlage, Sitzung oder TOP behandelt sie wie
Anlagen an einer Vorlage.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any, Final

from django.db import connection, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.session.models import (
    AKTE_GREMIUM,
    AKTE_ORDNER,
    AKTE_SITZUNG,
    AKTE_VORGANG,
    DOKUMENTARTEN,
    ENDGUELTIG,
    ENTWURF,
    FUEHRT_MANDARI,
    SessionAblageAenderung,
    SessionAkte,
    SessionAktenplanEintrag,
    SessionAktenplanRegel,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from apps.session.rechte.pruefung import als_zugriff
from apps.session.visibility import meeting_q, paper_q

from . import aenderungen

VORLAGEN_SEHEN: Final = "view_papers"
SITZUNGEN_SEHEN: Final = "view_meetings"
#: Status einer Vorlage ab der Freigabe: Mit dem Abschluss sind Vorlage und Anlagen endgültig
VORLAGE_ABGESCHLOSSEN: Final = frozenset({"approved", "scheduled", "completed"})
#: Bezug einer automatischen Akte: Modell → (Art, Feld der Akte)
BEZUG: Final[dict[type[Any], tuple[str, str]]] = {
    SessionPaper: (AKTE_VORGANG, "paper"),
    SessionMeeting: (AKTE_SITZUNG, "meeting"),
    SessionOrganization: (AKTE_GREMIUM, "organization"),
}
_DOKUMENTARTEN: Final = dict(DOKUMENTARTEN)


# =============================================================================
# Anlegen
# =============================================================================


def anlegen_fuer(objekt: SessionPaper | SessionMeeting | SessionOrganization) -> SessionAkte:
    """Akte zu einer Vorlage, Sitzung oder einem Gremium; legt sie an, wenn es sie noch nicht gibt."""
    art, feld = BEZUG[type(objekt)]
    akte, _ = SessionAkte.objects.get_or_create(
        art=art, **{f"{feld}_id": objekt.pk}, defaults={"tenant_id": objekt.tenant_id}
    )
    return akte


def fehlende_anlegen(tenant: SessionTenant | None = None) -> int:
    """
    Akten für Vorlagen, Sitzungen und Gremien ohne Akte (alle Mandanten oder einer); liefert die Zahl der neuen Akten.

    Für Bestände, die an den Signalen vorbei entstanden sind (``bulk_create``, Lastdaten). Die neuen Akten kommen ins
    Änderungsprotokoll, damit ein angebundenes DMS sie über den Feed erfährt.
    """
    neu = 0
    for modell, (art, feld) in BEZUG.items():
        objekte = modell.objects.all() if tenant is None else modell.objects.filter(tenant=tenant)
        vorhanden = SessionAkte.objects.filter(art=art).values(f"{feld}_id")
        fehlend = [
            SessionAkte(tenant_id=tenant_id, art=art, **{f"{feld}_id": pk})
            for pk, tenant_id in objekte.exclude(pk__in=vorhanden).values_list("pk", "tenant_id")
        ]
        # Akten und ihre Einträge im Änderungsprotokoll gemeinsam: Bricht der Lauf ab, fehlt beides und eine
        # Wiederholung holt beides nach
        with transaction.atomic():
            SessionAkte.objects.bulk_create(fehlend, batch_size=2000, ignore_conflicts=True)
            # Bei einem Wettlauf mit dem Signal bleibt die schon vorhandene Akte; gezählt wird, was wirklich neu ist
            angelegt = list(
                SessionAkte.objects.filter(pk__in=[akte.pk for akte in fehlend]).values_list("pk", "tenant_id")
            )
            aenderungen.vermerken_viele([(tenant_id, SessionAblageAenderung.AKTE, pk) for pk, tenant_id in angelegt])
        neu += len(angelegt)
    return neu


def post_migrate_anlegen(sender: Any, **kwargs: Any) -> None:
    """
    Nach jedem ``migrate``: Akten für Objekte, die ein älteres Image während des Deploys ohne Akte angelegt hat
    (zwischen der Migration ``session.0091`` und dem Umschalten). Idempotent; ein Fehler bricht den Deploy nicht ab.
    """
    import logging

    try:
        with transaction.atomic():
            neu = fehlende_anlegen()
    except Exception:
        logging.getLogger(__name__).exception("Ablage: Abgleich der Akten nach migrate fehlgeschlagen.")
        return
    if neu:
        logging.getLogger(__name__).info("Ablage: %s fehlende Akten angelegt.", neu)


# =============================================================================
# Änderungsprotokoll für abgeleitete Angaben
# =============================================================================

#: Feld des Gremiums, nach dem eine Regel je Aktenart auswählt (wie ``_merkmale``)
_GREMIUM_FELD: Final = {
    AKTE_VORGANG: "paper__main_organization_id",
    AKTE_SITZUNG: "meeting__organization_id",
    AKTE_GREMIUM: "organization_id",
}


def regel_q(regel: SessionAktenplanRegel) -> Q:
    """Akten, für die diese Regel in Frage kommt (ohne Eintrag von Hand); reicht als Obermenge für das Protokoll."""
    bedingung = Q(art=regel.aktenart, aktenplan__isnull=True)
    if regel.paper_type:
        bedingung &= Q(paper__paper_type=regel.paper_type)
    if regel.organization_id and regel.aktenart in _GREMIUM_FELD:
        bedingung &= Q(**{_GREMIUM_FELD[regel.aktenart]: regel.organization_id})
    return bedingung


def akten_der_regel(regel: SessionAktenplanRegel) -> QuerySet[SessionAkte]:
    return SessionAkte.objects.filter(tenant_id=regel.tenant_id).filter(regel_q(regel))


def akten_des_eintrags(eintrag: SessionAktenplanEintrag) -> QuerySet[SessionAkte]:
    """Akten, die unter dem Eintrag stehen oder stehen könnten: von Hand zugeordnet oder über eine seiner Regeln."""
    bedingung = Q(aktenplan_id=eintrag.pk)
    for regel in SessionAktenplanRegel.objects.filter(eintrag_id=eintrag.pk):
        bedingung |= regel_q(regel)
    return SessionAkte.objects.filter(tenant_id=eintrag.tenant_id).filter(bedingung)


def vermerken_mit_dokumenten(auswahl: QuerySet[SessionAkte], *, dokumente: bool = True) -> int:
    """
    Akten und alle ihre Dokumente ins Änderungsprotokoll, weil sich abgeleitete Angaben geändert haben (Titel,
    Aktenzeichen, Aufbewahrung, Status, Vertraulichkeit); liefert die Zahl der Einträge. Ein angebundenes DMS liest
    sie über den Feed nach. Lieber eine Akte zu viel als eine zu wenig.
    """
    eintraege: list[tuple[uuid.UUID, str, uuid.UUID]] = [
        (tenant_id, aenderungen.AKTE, pk) for tenant_id, pk in auswahl.values_list("tenant_id", "pk")
    ]
    if not eintraege:
        return 0
    if dokumente:
        sitzungen = auswahl.filter(art=AKTE_SITZUNG).values("meeting_id")
        bedingung = (
            Q(paper_id__in=auswahl.filter(art=AKTE_VORGANG).values("paper_id"))
            | Q(paper__isnull=True, meeting_id__in=sitzungen)
            | Q(paper__isnull=True, agenda_item__meeting_id__in=sitzungen)
            | Q(
                akte_id__in=auswahl.filter(art__in=(AKTE_GREMIUM, AKTE_ORDNER)).values("pk"),
                paper__isnull=True,
                meeting__isnull=True,
                agenda_item__isnull=True,
            )
        )
        eintraege += [
            (tenant_id, aenderungen.DOKUMENT, pk)
            for tenant_id, pk in SessionFile.objects.filter(bedingung).values_list("tenant_id", "pk").distinct()
        ]
    return aenderungen.vermerken_viele(eintraege)


def akte_von(datei: SessionFile) -> SessionAkte | None:
    """Akte eines Dokuments: Vorgangsakte seiner Vorlage, Sitzungsakte seiner Sitzung (auch über den TOP), sonst die
    abgelegte; ``None`` für Anhänge eingereichter Anträge ohne Vorlage."""
    if datei.paper_id:
        return SessionAkte.objects.filter(paper_id=datei.paper_id).first()
    meeting_id = datei.agenda_item.meeting_id if datei.agenda_item is not None else datei.meeting_id
    if meeting_id:
        return SessionAkte.objects.filter(meeting_id=meeting_id).first()
    return datei.akte


def ist_abgelegt(datei: SessionFile) -> bool:
    """Liegt das Dokument selbst in einer Gremienakte oder einem Ordner (ohne Vorlage, Sitzung oder TOP)?"""
    return not (datei.paper_id or datei.meeting_id or datei.agenda_item_id)


# =============================================================================
# Aktenplan
# =============================================================================


def aktenplan(tenant: SessionTenant, *, nur_aktive: bool = False, auch: uuid.UUID | None = None) -> list[Any]:
    """
    Einträge des Aktenplans nach Kennzeichen (verschlüsselt: die Datenbank kann nicht danach sortieren);
    ``nur_aktive`` lässt inaktive weg, außer dem Eintrag ``auch`` (etwa die Zuordnung einer Akte von Hand).
    """
    eintraege = SessionAktenplanEintrag.objects.filter(tenant=tenant)
    if nur_aktive:
        eintraege = eintraege.filter(Q(is_active=True) | Q(pk=auch))
    return sorted(eintraege, key=lambda eintrag: (str(eintrag.kennzeichen), str(eintrag.titel)))


def kennzeichen_vergeben(eintrag: SessionAktenplanEintrag) -> bool:
    """
    Hat ein anderer Eintrag des Mandanten dieses Kennzeichen? Die Kennzeichen sind verschlüsselt; die Prüfung läuft
    deshalb in Python, unter einer Sperre je Mandant bis zum Ende der Transaktion (zwei gleichzeitige Befehle sehen
    sich so gegenseitig).
    """
    if connection.vendor == "postgresql":
        schluessel = hashlib.blake2b(f"session.aktenplan:{eintrag.tenant_id}".encode(), digest_size=8).digest()
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [int.from_bytes(schluessel, "big", signed=True)])
    andere = SessionAktenplanEintrag.objects.filter(tenant_id=eintrag.tenant_id).exclude(pk=eintrag.pk)
    return any(str(anderer.kennzeichen) == str(eintrag.kennzeichen) for anderer in andere)


@dataclass(frozen=True)
class Regelwerk:
    """Aktenplan und Zuordnungsregeln eines Mandanten, einmal gelesen für eine Liste von Akten."""

    eintraege: dict[uuid.UUID, SessionAktenplanEintrag] = field(default_factory=dict)
    regeln: tuple[SessionAktenplanRegel, ...] = ()

    @classmethod
    def laden(cls, tenant: SessionTenant) -> Regelwerk:
        eintraege = {e.pk: e for e in SessionAktenplanEintrag.objects.filter(tenant=tenant)}
        regeln = tuple(SessionAktenplanRegel.objects.filter(tenant=tenant).order_by("created_at"))
        return cls(eintraege=eintraege, regeln=regeln)

    def eintrag(self, akte: SessionAkte) -> SessionAktenplanEintrag | None:
        """Eintrag von Hand, sonst der der genauesten Regel (bei gleicher Genauigkeit die ältere Regel)."""
        if akte.aktenplan_id:
            return self.eintraege.get(akte.aktenplan_id)
        regel = passende_regel(akte, self.regeln, self.eintraege)
        return self.eintraege.get(regel.eintrag_id) if regel is not None else None

    def aktenzeichen(self, akte: SessionAkte) -> str:
        eintrag = self.eintrag(akte)
        return eintrag.kennzeichen if eintrag is not None else ""

    def aufbewahrung(self, akte: SessionAkte, datei: SessionFile | None = None) -> int | None:
        """Aufbewahrungsfrist in Jahren: die des Dokuments, sonst die der Akte, sonst die ihres Eintrags."""
        if datei is not None and datei.aufbewahrung_jahre is not None:
            return int(datei.aufbewahrung_jahre)
        if akte.aufbewahrung_jahre is not None:
            return int(akte.aufbewahrung_jahre)
        eintrag = self.eintrag(akte)
        return (
            int(eintrag.aufbewahrung_jahre) if eintrag is not None and eintrag.aufbewahrung_jahre is not None else None
        )


def _merkmale(akte: SessionAkte) -> tuple[str, uuid.UUID | None]:
    """(Vorlagenart, Gremium) einer Akte für die Regeln."""
    if akte.art == AKTE_VORGANG and akte.paper is not None:
        return str(akte.paper.paper_type or ""), akte.paper.main_organization_id
    if akte.art == AKTE_SITZUNG and akte.meeting is not None:
        return "", akte.meeting.organization_id
    if akte.art == AKTE_GREMIUM:
        return "", akte.organization_id
    return "", None


def passende_regel(
    akte: SessionAkte,
    regeln: Iterable[SessionAktenplanRegel],
    eintraege: dict[uuid.UUID, SessionAktenplanEintrag],
) -> SessionAktenplanRegel | None:
    """
    Genaueste Regel für die Akte: gleiche Aktenart, Vorlagenart und Gremium passen oder sind leer, Regeln zu inaktiven
    Einträgen zählen nicht. Vorlagenart und Gremium vor Vorlagenart vor Gremium vor keinem.
    """
    if akte.art == AKTE_ORDNER:
        return None
    vorlagenart, gremium = _merkmale(akte)
    beste: tuple[int, SessionAktenplanRegel] | None = None
    for regel in regeln:
        eintrag = eintraege.get(regel.eintrag_id)
        if regel.aktenart != akte.art or eintrag is None or not eintrag.is_active:
            continue
        if regel.paper_type and regel.paper_type != vorlagenart:
            continue
        if regel.organization_id and regel.organization_id != gremium:
            continue
        genauigkeit = (2 if regel.paper_type else 0) + (1 if regel.organization_id else 0)
        if beste is None or genauigkeit > beste[0]:
            beste = (genauigkeit, regel)
    return beste[1] if beste is not None else None


# =============================================================================
# Angaben je Akte und Dokument
# =============================================================================


def titel(akte: SessionAkte) -> str:
    """Titel für Listen: Nummer und Betreff der Vorlage, Name und Datum der Sitzung, Name des Gremiums, Ordnertitel."""
    if akte.art == AKTE_VORGANG and akte.paper is not None:
        return " ".join(teil for teil in (akte.paper.reference, str(akte.paper.name or "")) if teil)
    if akte.art == AKTE_SITZUNG and akte.meeting is not None:
        datum = timezone.localtime(akte.meeting.start).strftime("%d.%m.%Y") if akte.meeting.start else ""
        return f"{akte.meeting.name} am {datum}" if datum else str(akte.meeting.name)
    if akte.art == AKTE_GREMIUM and akte.organization is not None:
        return str(akte.organization.name)
    return str(akte.titel or "")


def dokumentart(datei: SessionFile) -> str:
    """Dokumentart: die gesetzte, sonst aus dem Bezug (Anlage an Vorlage, Sitzung oder TOP; sonst „sonstiges“)."""
    if datei.dokumentart:
        return str(datei.dokumentart)
    return "sonstiges" if ist_abgelegt(datei) else "anlage"


def dokumentart_text(datei: SessionFile) -> str:
    return _DOKUMENTARTEN.get(dokumentart(datei), "")


def status(datei: SessionFile) -> str:
    """
    Status Entwurf oder endgültig: endgültig, wenn so gesetzt, wenn die Vorlage der Anlage abgeschlossen (freigegeben)
    ist oder wenn das Original schon im DMS liegt oder übergeben wird.
    """
    if datei.ablage_status == ENDGUELTIG or datei.fuehrung != FUEHRT_MANDARI:
        return ENDGUELTIG
    if datei.paper_id and datei.paper is not None and datei.paper.status in VORLAGE_ABGESCHLOSSEN:
        return ENDGUELTIG
    return ENTWURF


def vertraulichkeit(datei: SessionFile) -> str:
    """
    „oeffentlich“, „nichtoeffentlich“ oder „vertraulich“ nach der Regel für Anlagen (die Anlage selbst oder ihr Bezug).

    Vertraulich (Issue #774) ist auch ein eingefrorenes Dokument, das einen vertraulichen TOP zeigt. Die Akte im DMS
    bleibt damit vollständig; wer Vertrauliches dort sieht, regelt die Verwaltung im DMS nach dieser Angabe.
    """
    from apps.session.services import file_service

    if not file_service.is_non_public(datei):
        return "oeffentlich"
    return "vertraulich" if file_service.is_confidential(datei) else "nichtoeffentlich"


def dms_link(datei: SessionFile) -> str:
    """
    Weg „Im DMS öffnen“: die Adresse, die das DMS bei der Übergabe genannt hat, nur mit ``https`` (eine andere Adresse,
    etwa ``javascript:``, erscheint nie als Link).
    """
    return datei.dms_link


# =============================================================================
# Sichtbarkeit
# =============================================================================


def darf_ablage_sehen(rechte: Collection[str]) -> bool:
    """Die Ablage öffnet, wer Vorlagen oder Sitzungen sehen darf."""
    return VORLAGEN_SEHEN in rechte or SITZUNGEN_SEHEN in rechte


def akten_q(rechte: Collection[str]) -> Q:
    """Bedingung für die Akten, die diese Rechte zeigen (siehe Moduldokumentation)."""
    bedingung = Q(pk__in=[])
    # Mit einem Geltungsbereich (Issue #773) die Akten der Vorlagen und Sitzungen darin: Die Filter grenzen ein.
    # Gremienakten und Ordner gehören zu keinem Geltungsbereich; sie zeigt nur ein Recht im ganzen Mandanten.
    irgendwo = als_zugriff(rechte).irgendwo_menge
    if VORLAGEN_SEHEN in irgendwo:
        bedingung |= Q(art=AKTE_VORGANG) & paper_q(rechte, "paper__")
    if SITZUNGEN_SEHEN in irgendwo:
        bedingung |= Q(art=AKTE_SITZUNG) & meeting_q(rechte, "meeting__")
    if darf_ablage_sehen(rechte):
        bedingung |= Q(art__in=[AKTE_GREMIUM, AKTE_ORDNER])
    return bedingung


def sichtbare_akten(tenant: SessionTenant, rechte: Collection[str]) -> QuerySet[SessionAkte]:
    return (
        SessionAkte.objects.filter(tenant=tenant)
        .filter(akten_q(rechte))
        .select_related("paper", "meeting", "organization", "aktenplan")
    )


def dokumente_q(akte: SessionAkte) -> Q:
    """Bedingung für die Dokumente einer Akte (siehe Moduldokumentation)."""
    abgelegt = Q(akte=akte, paper__isnull=True, meeting__isnull=True, agenda_item__isnull=True)
    if akte.art == AKTE_VORGANG:
        return Q(paper_id=akte.paper_id) | abgelegt
    if akte.art == AKTE_SITZUNG:
        an_sitzung = Q(meeting_id=akte.meeting_id) | Q(agenda_item__meeting_id=akte.meeting_id)
        return (Q(paper__isnull=True) & an_sitzung) | abgelegt
    return abgelegt


def dokumente(akte: SessionAkte, rechte: Collection[str]) -> QuerySet[SessionFile]:
    """Dokumente der Akte, die diese Rechte zeigen; neueste zuerst, ohne den erkannten Text."""
    return (
        SessionFile.objects.filter(tenant_id=akte.tenant_id)
        .filter(dokumente_q(akte))
        .visible_to(rechte)
        .select_related("paper", "meeting", "agenda_item__meeting", "akte")
        .defer("text_content")
        .order_by("-created_at")
    )


def alle_dokumente(akte: SessionAkte) -> QuerySet[SessionFile]:
    """Alle Dokumente der Akte ohne Sichtprüfung (Schnittstelle für ein gebundenes DMS, Leerprüfung von Ordnern)."""
    return (
        SessionFile.objects.filter(tenant_id=akte.tenant_id)
        .filter(dokumente_q(akte))
        .select_related("paper", "meeting", "agenda_item__meeting", "akte")
        .defer("text_content")
        .order_by("-created_at")
    )
