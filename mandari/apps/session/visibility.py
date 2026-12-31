# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sichtbarkeit nichtöffentlicher Inhalte im Session RIS – eine Regel für alle Ansichten.

Listen, Auswahlfelder, Suche, Detailseiten, Aktionen und Arbeitsvorräte filtern über diese Bausteine
statt über eigene ``is_public``-Bedingungen:

- ``SessionMeeting.objects.visible_to(permissions)``: nichtöffentliche Sitzungen nur mit
  ``view_non_public_meetings``
- ``SessionAgendaItem.objects.visible_to(permissions)``: nichtöffentliche TOPs und alle TOPs
  nichtöffentlicher Sitzungen nur mit ``view_non_public_meetings``
- ``SessionPaper.objects.visible_to(permissions)``: nichtöffentliche Vorlagen nur mit
  ``view_non_public_papers``
- ``SessionFile.objects.visible_to(permissions)``: Gegenstück zu ``file_service.file_visible`` –
  Sichtrecht des Elternobjekts (Vorlage: ``view_papers``, Sitzung/TOP: ``view_meetings``, Anhang
  eines eingereichten Antrags: ``view_applications``), bei einer nichtöffentlichen Anlage oder einem
  nichtöffentlichen Elternobjekt zusätzlich das NÖ-Recht

Für Beziehungen liefern ``meeting_q``, ``agenda_item_q``, ``paper_q`` und ``file_q`` dieselbe
Bedingung mit Präfix, z. B. ``SessionCosignature.objects.filter(paper_q(permissions, "paper__"))``.

``permissions`` ist der ``Zugriff`` einer Person (``SessionMixin.session_permissions``, in Befehlen
``kontext.rechte``) oder eine Menge bisheriger Rechtenamen. Die Regel selbst steht in der zentralen Prüfung
(``apps.session.rechte.pruefung``, Issue #773); die Bausteine hier reichen nur weiter. Mit einem ``Zugriff`` wirken auch
Rechte mit Geltungsbereich, mit einer bloßen Menge nur die bisherigen Rechtenamen. Die Basis-Sichtrechte für Sitzungen
und Vorlagen prüfen die Views selbst, solange sie mandantenweit gelten; nur bei Anlagen, deren Elternobjekte
verschiedene Rechte verlangen, gehören sie zur Regel.

**Vertraulich** (``is_confidential``, Issue #774) steht über allen NÖ-Rechten: Solche Vorlagen, TOPs und Anlagen sieht
nur der benannte Kreis. Auch das gehört zur Regel der Bausteine; eine bloße Menge von Rechtenamen (Vorabfassungen,
Mappen, Vertretungen) sieht nie etwas Vertrauliches.

``Sicht`` (Issue #565) baut darauf auf: dieselbe Regel für die nichtöffentliche Ausgabe der Schnittstelle (Profil
Nichtöffentliches von kommParl) mit denselben Geltungsbereichen wie die Oberfläche, erweitert um das
Mitwirkungsverbot (``sicht_fuer_person``), und für Dienste, die an einen Mandanten gebunden sind
(``sicht_fuer_dienst``). Rechte aus dem Mandat (#761, ``rechte.mandat``) gehören dazu: für Personen mit Zugang zum
Sitzungsdienst zusätzlich zu ihrer Rolle, für Mandatskonten ohne Zugang allein (``sicht_fuer_mandat``).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from django.db import models
from django.db.models import Q

from .rechte.kreis import NIEMAND, Kreis
from .rechte.mandat import OHNE, Mandatsrechte, fuer_person
from .rechte.pruefung import als_zugriff, sitzungen_der_gremien_q, vorlagen_der_bereiche_q

if TYPE_CHECKING:
    # Nur für die Typparameter der QuerySets unten (als Zeichenkette, sonst zirkulärer Import)
    from .models import SessionAgendaItem, SessionFile, SessionMeeting, SessionPaper  # noqa: F401

NON_PUBLIC_MEETINGS = "view_non_public_meetings"
NON_PUBLIC_PAPERS = "view_non_public_papers"
#: Feld, an dem Öffentlich/Nichtöffentlich eines Objekts hängt; wer auf einen Ö/NÖ-Wechsel reagiert (etwa die
#: Rückmeldung an die einreichende Fraktion, ``rueckmeldung_hinweise``), nennt es über diese Konstante
SICHTBARKEITSFELD = "is_public"

#: Stufen einer Vorlage, eines TOP und einer Anlage (Issue #774)
OEFFENTLICH = "oeffentlich"
NICHTOEFFENTLICH = "nichtoeffentlich"
VERTRAULICH = "vertraulich"
#: Beschriftung je Stufe; Sitzungen kennen nur die ersten beiden
STUFEN = {OEFFENTLICH: "öffentlich", NICHTOEFFENTLICH: "nichtöffentlich", VERTRAULICH: "vertraulich"}


def meeting_q(permissions: Collection[str], prefix: str = "") -> Q:
    """Sitzungen: nichtöffentliche nur mit dem NÖ-Sichtrecht für Sitzungen (oder dessen Geltungsbereich)."""
    return als_zugriff(permissions).sitzung_q(prefix)


def agenda_item_q(permissions: Collection[str], prefix: str = "") -> Q:
    """TOPs: nichtöffentliche TOPs und TOPs nichtöffentlicher Sitzungen nur mit dem NÖ-Sichtrecht."""
    return als_zugriff(permissions).top_q(prefix)


def paper_q(permissions: Collection[str], prefix: str = "") -> Q:
    """Vorlagen: nichtöffentliche nur mit dem NÖ-Sichtrecht für Vorlagen (oder dessen Geltungsbereich)."""
    return als_zugriff(permissions).vorlage_q(prefix)


def circular_q(permissions: Collection[str], prefix: str = "") -> Q:
    """Umlaufverfahren: nichtöffentliche nur mit dem NÖ-Sichtrecht für Sitzungen (oder dessen Geltungsbereich)."""
    return als_zugriff(permissions).umlauf_q(prefix)


def application_q(permissions: Collection[str], prefix: str = "") -> Q:
    """Anträge und Anfragen: mit „Anträge sehen“ nur im Geltungsbereich die darin, sonst keine Einschränkung."""
    return als_zugriff(permissions).antrag_q(prefix)


def optional(condition: Q, relation: str) -> Q:
    """
    Optionale Beziehung: leer oder sichtbar. Eine leere Bedingung (volles Recht) bleibt leer –
    ``Q() | Q(x__isnull=True)`` ergäbe in Django sonst nur ``x__isnull=True``.
    """
    if not condition:
        return Q()
    return condition | Q(**{f"{relation}__isnull": True})


def file_q(permissions: Collection[str], prefix: str = "") -> Q:
    """Anlagen nach der Regel von ``file_service.file_visible`` (``Zugriff.anlage_q``)."""
    return als_zugriff(permissions).anlage_q(prefix)


def meeting_visible(permissions: Collection[str], meeting: Any) -> bool:
    """Einzelne Sitzung nach :func:`meeting_q` (für bereits geladene Objekte)."""
    return als_zugriff(permissions).sieht_sitzung(meeting)


def agenda_item_visible(permissions: Collection[str], item: Any) -> bool:
    """Einzelner TOP nach :func:`agenda_item_q` (für bereits geladene Objekte)."""
    return als_zugriff(permissions).sieht_top(item)


def stufe(objekt: Any) -> str:
    """Stufe eines Objekts (``OEFFENTLICH``, ``NICHTOEFFENTLICH``, ``VERTRAULICH``); keine Prüfung."""
    if getattr(objekt, "is_confidential", False):
        return VERTRAULICH
    return OEFFENTLICH if objekt.is_public else NICHTOEFFENTLICH


def oeffentlichkeit(objekt: Any) -> str:
    """Stufe eines Objekts als Wort (Infoblock der Hausvorlage, Issue #150); keine Prüfung."""
    return STUFEN[stufe(objekt)]


def paper_visible(permissions: Collection[str], paper: Any) -> bool:
    """Einzelne Vorlage nach :func:`paper_q` (für bereits geladene Objekte)."""
    return als_zugriff(permissions).sieht_vorlage(paper)


def consultation_hidden(permissions: Collection[str], station: Any) -> bool:
    """
    Station der Beratungsfolge auf einem TOP oder in einer Sitzung, die die Person nicht sehen darf.

    Eine öffentliche Vorlage kann nichtöffentlich beraten werden (etwa im stets nichtöffentlichen Hauptausschuss).
    Von einer solchen Station zeigt die Beratungsfolge ohne NÖ-Sichtrecht nur, dass es sie gibt: weder Sitzung und
    TOP noch Gremium, Rolle und Ergebnis – wie die OParl-Ausgabe und die Rückmeldung an Fraktionen.
    """
    zugriff = als_zugriff(permissions)
    return bool(
        (station.agenda_item_id and not zugriff.sieht_top(station.agenda_item))
        or (station.meeting_id and not zugriff.sieht_sitzung(station.meeting))
    )


class MeetingQuerySet(models.QuerySet["SessionMeeting"]):
    def visible_to(self, permissions: Collection[str]) -> MeetingQuerySet:
        return self.filter(meeting_q(permissions))


class AgendaItemQuerySet(models.QuerySet["SessionAgendaItem"]):
    def visible_to(self, permissions: Collection[str]) -> AgendaItemQuerySet:
        return self.filter(agenda_item_q(permissions))


class PaperQuerySet(models.QuerySet["SessionPaper"]):
    def visible_to(self, permissions: Collection[str]) -> PaperQuerySet:
        return self.filter(paper_q(permissions))


class FileQuerySet(models.QuerySet["SessionFile"]):
    def visible_to(self, permissions: Collection[str]) -> FileQuerySet:
        return self.filter(file_q(permissions))

    def mit_textstand(self) -> FileQuerySet:
        """``ohne_text`` je Anlage, ohne den Text zu laden: Ein leerer Text steht auch verschlüsselt leer da (#1774)."""
        leer = models.ExpressionWrapper(models.Q(text_content=""), output_field=models.BooleanField())
        return self.annotate(ohne_text=leer)


# =============================================================================
# Sicht einer Person oder eines Dienstes (Profil Nichtöffentliches von kommParl, Issue #565)
# =============================================================================

#: Vorlagen im Entwurf oder in der Prüfung sind Arbeitsstände der Verwaltung; die Sicht gibt sie nicht aus
ARBEITSSTAENDE = ("draft", "review")


@dataclass(frozen=True)
class Sicht:
    """
    Was eine Person oder ein Dienst an Nichtöffentlichem eines Mandanten sieht: die Regel der Oberfläche
    (``meeting_q``, ``agenda_item_q``, ``paper_q``, ``file_q`` mit den Rechten aus ``SessionPermissionChecker``),
    erweitert um Rechte mit Geltungsbereich und befristete Zuweisungen aus dem Zugriffskontext (``apps.session.rechte``,
    nur bei eingeschaltetem Schalter des Mandanten) und um das Mitwirkungsverbot.

    - ``alles``: ein Dienst, der an diesen Mandanten gebunden ist, sieht alles Nichtöffentliche
    - ``permissions``: bisherige Rechtenamen der Person, wie die Oberfläche sie prüft, dazu die Häkchen aus befristeten
      mandantenweiten Zuweisungen
    - ``sitzung_gremien``: Gremien, in denen ``sitzung.sehen`` und ``sitzung.noe_sehen`` mit Geltungsbereich gelten
    - ``vorlage_koerperschaften``, ``vorlage_aemter``, ``vorlage_gremien``: Geltungsbereiche von ``vorlage.sehen`` und
      ``vorlage.noe_sehen`` (Körperschaft der Vorlage, federführendes Amt, Gremien der Beratungsfolge)
    - ``gesperrte_tops``: Tagesordnungspunkte, bei denen die Person als befangen vermerkt ist (Mitwirkungsverbot); sie
      und ihre Anlagen sieht sie nur, soweit sie öffentlich sind
    - ``gesperrte_vorlagen``: Vorlagen, die an einem dieser Tagesordnungspunkte beraten werden (Beratung oder Vorlage
      des TOP); auch sie und ihre Anlagen nur, soweit sie öffentlich sind (kommParl: „Tagesordnungspunkt und seine
      Unterlagen“)
    - ``kreis``: für welche vertraulichen Vorlagen, TOPs und Anlagen die Person benannt ist (Issue #774). Vertrauliches
      gibt die Sicht nur dafür aus, einem Dienst also nie; das Mitwirkungsverbot geht auch hier vor.
    - ``mandat``: was die Besetzung der Person abdeckt (Issue #761): Unterlagen geladener Sitzungen, dazu Gremien, von
      denen sie nur Ladung und Tagesordnung sieht (``top_gelistet``). Vertrauliches und Mitwirkungsverbot gehen vor.

    Arbeitsstände (Vorlagen im Entwurf oder in der Prüfung) zeigt die Sicht nie. Die Q-Ausdrücke filtern Listen, die
    Prüfungen auf einzelnen, schon geladenen Objekten dienen der Abbildung (``hub.ris.mapping.session.SessionSicht``).
    Beide folgen derselben Regel.
    """

    alles: bool = False
    permissions: frozenset[str] = frozenset()
    sitzung_gremien: frozenset[str] = frozenset()
    vorlage_koerperschaften: frozenset[str] = frozenset()
    vorlage_aemter: frozenset[str] = frozenset()
    vorlage_gremien: frozenset[str] = frozenset()
    gesperrte_tops: frozenset[str] = frozenset()
    gesperrte_vorlagen: frozenset[str] = frozenset()
    kreis: Kreis = NIEMAND
    mandat: Mandatsrechte = OHNE

    # -- Rechte ------------------------------------------------------------------------------------------------

    @property
    def alle_sitzungen(self) -> bool:
        """Nichtöffentliches aller Sitzungen des Mandanten (wie in der Oberfläche: Sitzungen sehen und NÖ-Recht)."""
        return self.alles or {"view_meetings", NON_PUBLIC_MEETINGS} <= self.permissions

    @property
    def alle_vorlagen(self) -> bool:
        """Nichtöffentliche Vorlagen des Mandanten (wie in der Oberfläche: Vorlagen sehen und NÖ-Recht)."""
        return self.alles or {"view_papers", NON_PUBLIC_PAPERS} <= self.permissions

    # -- Listenfilter --------------------------------------------------------------------------------------------

    def sitzung_noe_q(self, prefix: str = "") -> Q:
        """Sitzungen, deren nichtöffentliche Inhalte die Sicht zeigt (gleich, ob die Sitzung öffentlich ist)."""
        if self.alle_sitzungen:
            return Q()
        bereich = sitzungen_der_gremien_q(self.sitzung_gremien, prefix)
        return _verodert(bereich, self.mandat.sitzung_q(prefix)) or Q(**{f"{prefix}pk__in": []})

    def meeting_q(self, prefix: str = "") -> Q:
        """Sitzungen der Sicht: öffentliche, nichtöffentliche mit veröffentlichtem Termin und die der NÖ-Rechte."""
        if self.alle_sitzungen:
            return Q()
        sichtbar = Q(**{f"{prefix}is_public": True}) | Q(**{f"{prefix}date_public": True}) | self.sitzung_noe_q(prefix)
        return _verodert(sichtbar, self.mandat.tagesordnung_q(prefix)) or sichtbar

    def top_noe_q(self, prefix: str = "") -> Q:
        """
        Tagesordnungspunkte, deren nichtöffentliche Inhalte die Sicht zeigt (ohne Mitwirkungsverbot, Vertrauliches nur
        für den Kreis).
        """
        bedingung = _oder_alles(self.sitzung_noe_q(f"{prefix}meeting__"))
        bedingung |= Q(**{f"{prefix}is_confidential": True, f"{prefix}meeting__is_public": True})
        bedingung &= self.kreis.top_q(prefix)
        if self.gesperrte_tops:
            bedingung &= ~Q(**{f"{prefix}pk__in": sorted(self.gesperrte_tops)})
        return bedingung

    def agenda_item_q(self, prefix: str = "") -> Q:
        """
        Tagesordnungspunkte der Sicht: öffentliche öffentlicher Sitzungen, die der NÖ-Rechte und die nur mit Nummer und
        Überschrift gelisteten (:meth:`top_gelistet`).
        """
        oeffentlich = Q(**{f"{prefix}is_public": True, f"{prefix}meeting__is_public": True})
        sichtbar = oeffentlich | self.top_noe_q(prefix)
        gelistet = self.mandat.tagesordnung_q(f"{prefix}meeting__")
        if gelistet is None:
            return sichtbar
        gelistet &= Q(**{f"{prefix}is_confidential": False})
        if self.gesperrte_tops:
            gelistet &= ~Q(**{f"{prefix}pk__in": sorted(self.gesperrte_tops)})
        return sichtbar | gelistet

    def vorlage_noe_q(self, prefix: str = "") -> Q:
        """
        Vorlagen, deren nichtöffentliche Inhalte die Sicht zeigt (ohne Arbeitsstände und Mitwirkungsverbot,
        Vertrauliches nur für den Kreis).
        """
        frei = ~Q(**{f"{prefix}status__in": ARBEITSSTAENDE}) & self.kreis.vorlage_q(prefix)
        if self.gesperrte_vorlagen:
            frei &= ~Q(**{f"{prefix}pk__in": sorted(self.gesperrte_vorlagen)})
        if self.alle_vorlagen:
            return frei
        vertraulich = Q(**{f"{prefix}is_confidential": True})
        bereich = vorlagen_der_bereiche_q(
            self.vorlage_koerperschaften, self.vorlage_aemter, self.vorlage_gremien, prefix
        )
        return (_verodert(vertraulich, bereich, self.mandat.vorlage_q(prefix)) or vertraulich) & frei

    def paper_q(self, prefix: str = "") -> Q:
        """Vorlagen der Sicht: veröffentlichte und die der NÖ-Rechte, nie Arbeitsstände."""
        veroeffentlicht = Q(**{f"{prefix}is_public": True}) & ~Q(**{f"{prefix}status__in": ARBEITSSTAENDE})
        return veroeffentlicht | self.vorlage_noe_q(prefix)

    def file_q(self, prefix: str = "") -> Q:
        """
        Anlagen der Sicht, nach dem Bezugsobjekt in der Reihenfolge von ``file_service.file_parent`` (Vorlage vor TOP
        vor Sitzung): öffentliche Anlagen öffentlicher Bezugsobjekte und Anlagen, deren Bezugsobjekt die Sicht mit
        seinen nichtöffentlichen Inhalten zeigt. Anhänge von Anträgen und Anlagen ohne Bezugsobjekt nie; die
        öffentliche Fassung einer Niederschrift nur, solange sie veröffentlicht ist. Hängt eine Anlage (auch) an einem
        Tagesordnungspunkt mit Mitwirkungsverbot, zeigt die Sicht sie nur nach der öffentlichen Regel.
        """

        def cond(**lookups: Any) -> Q:
            return Q(**{f"{prefix}{key}": value for key, value in lookups.items()})

        noe_vorlage = self.vorlage_noe_q(f"{prefix}paper__")
        if self.gesperrte_tops:
            noe_vorlage &= ~cond(agenda_item_id__in=sorted(self.gesperrte_tops))
        an_vorlage = cond(paper__isnull=False) & (
            (cond(is_public=True, paper__is_public=True) & ~cond(paper__status__in=ARBEITSSTAENDE)) | noe_vorlage
        )
        an_top = cond(paper__isnull=True, agenda_item__isnull=False) & (
            cond(is_public=True, agenda_item__is_public=True, agenda_item__meeting__is_public=True)
            | self.top_noe_q(f"{prefix}agenda_item__")
        )
        an_sitzung = cond(paper__isnull=True, agenda_item__isnull=True, meeting__isnull=False) & (
            cond(is_public=True, meeting__is_public=True) | _oder_alles(self.sitzung_noe_q(f"{prefix}meeting__"))
        )
        # Vertrauliche Anlage (Issue #774): nur für den Kreis der Anlage und nur, wenn die Sicht das Bezugsobjekt zeigt
        benannt = cond(is_confidential=True) & (
            cond(paper__isnull=False, paper__is_public=True)
            | cond(paper__isnull=True, agenda_item__is_public=True, agenda_item__meeting__is_public=True)
            | cond(paper__isnull=True, agenda_item__isnull=True, meeting__is_public=True)
        )
        if self.gesperrte_tops:
            benannt &= cond(agenda_item__isnull=True) | ~cond(agenda_item_id__in=sorted(self.gesperrte_tops))
        if self.gesperrte_vorlagen:
            benannt &= cond(paper__isnull=True) | ~cond(paper_id__in=sorted(self.gesperrte_vorlagen))
        benannt &= cond(paper__isnull=True) | ~cond(paper__status__in=ARBEITSSTAENDE)
        unveroeffentlichte_fassung = cond(public_protocol__isnull=False) & ~cond(public_protocol__status="published")
        return (an_vorlage | an_top | an_sitzung | benannt) & self.kreis.anlage_q(prefix) & ~unveroeffentlichte_fassung

    # -- Prüfungen geladener Objekte (für die Abbildung) ---------------------------------------------------------

    def sitzung_noe(self, meeting: Any) -> bool:
        """Zeigt die Sicht die nichtöffentlichen Inhalte dieser Sitzung?"""
        if self.alle_sitzungen:
            return True
        if self.sitzung_gremien and any(
            str(org_id) in self.sitzung_gremien for org_id in meeting.participating_organization_ids
        ):
            return True
        return self.mandat.sieht_sitzung(meeting)

    def tagesordnung(self, meeting: Any) -> bool:
        """Zeigt die Sicht von dieser Sitzung Ladung und Tagesordnung, aber keine Unterlagen (Zuhörrecht, #761)?"""
        return not self.sitzung_noe(meeting) and self.mandat.sieht_tagesordnung(meeting)

    def top_gelistet(self, item: Any) -> bool:
        """Zeigt die Sicht von diesem nichtöffentlichen TOP nur Nummer und Überschrift (Zuhörrecht, #761)?"""
        if item.is_confidential or str(item.pk) in self.gesperrte_tops:
            return False
        return self.tagesordnung(item.meeting)

    def top_noe(self, item: Any) -> bool:
        """Zeigt die Sicht die nichtöffentlichen Inhalte dieses Tagesordnungspunkts (kein Mitwirkungsverbot)?"""
        if str(item.pk) in self.gesperrte_tops or not self.kreis.top(item):
            return False
        return bool(item.is_confidential and item.meeting.is_public) or self.sitzung_noe(item.meeting)

    def vorlage_noe(self, paper: Any) -> bool:
        """Zeigt die Sicht diese Vorlage mit ihren nichtöffentlichen Inhalten (nie Arbeitsstände, kein Mitwirkungsverbot)?"""
        if paper.status in ARBEITSSTAENDE or str(paper.pk) in self.gesperrte_vorlagen:
            return False
        if paper.is_confidential:
            return self.kreis.vorlage(paper)
        if self.alle_vorlagen:
            return True
        if str(paper.body_id) in self.vorlage_koerperschaften or str(paper.lead_department_id) in self.vorlage_aemter:
            return True
        if self.vorlage_gremien and any(
            str(c.organization_id) in self.vorlage_gremien for c in paper.consultations.all()
        ):
            return True
        return self.mandat.sieht_vorlage(paper)

    def anlage_noe(self, file_obj: Any) -> bool:
        """Zeigt die Sicht diese Anlage über die nichtöffentlichen Inhalte ihres Bezugsobjekts?"""
        if getattr(file_obj, "public_protocol_id", None) is not None:
            return False  # öffentliche Fassung einer Niederschrift: nur nach der öffentlichen Regel
        if file_obj.agenda_item_id and str(file_obj.agenda_item_id) in self.gesperrte_tops:
            return False  # hängt an einem TOP mit Mitwirkungsverbot: nur nach der öffentlichen Regel
        if not self.kreis.anlage(file_obj):
            return False
        # Vertrauliche Anlage an einem öffentlichen Bezugsobjekt: Die Benennung ersetzt das NÖ-Recht
        benannt = bool(file_obj.is_confidential)
        if file_obj.paper_id:
            paper = file_obj.paper
            gesperrt = paper.status in ARBEITSSTAENDE or str(paper.pk) in self.gesperrte_vorlagen
            return self.vorlage_noe(paper) or (benannt and paper.is_public and not gesperrt)
        if file_obj.agenda_item_id:
            item = file_obj.agenda_item
            return self.top_noe(item) or (benannt and item.is_public and item.meeting.is_public)
        if file_obj.meeting_id:
            return self.sitzung_noe(file_obj.meeting) or (benannt and file_obj.meeting.is_public)
        return False


def _oder_alles(bedingung: Q) -> Q:
    """Eine leere Bedingung heißt „alle“; in einer Oder-Verknüpfung ginge sie verloren, deshalb ausdrücklich."""
    return bedingung if bedingung else Q(pk__isnull=False)


def _verodert(*bedingungen: Q | None) -> Q | None:
    """Oder-Verknüpfung der vorhandenen Bedingungen; ``None`` ohne eine."""
    ergebnis: Q | None = None
    for bedingung in bedingungen:
        if bedingung is not None:
            ergebnis = bedingung if ergebnis is None else ergebnis | bedingung
    return ergebnis


def sicht_fuer_dienst() -> Sicht:
    """Sicht eines Dienstes, der an den Mandanten gebunden ist: alles Nichtöffentliche außer Arbeitsständen."""
    return Sicht(alles=True)


def sicht_fuer_person(session_user: Any, *, tag: date | None = None) -> Sicht:
    """
    Sicht einer Person im Mandanten ihres Kontos (``SessionUser``), bei jedem Abruf neu berechnet.

    - Rechte wie in der Oberfläche (``SessionPermissionChecker``), dazu die Häkchen aus befristeten mandantenweiten
      Zuweisungen und die Geltungsbereiche aus dem Zugriffskontext (nur bei eingeschaltetem Schalter des Mandanten;
      abgelaufene Zuweisungen wirken nicht)
    - Rechte aus dem Mandat des Kontos (Issue #761), auch neben Schreibrechten: Die Sicht liest nur
    - Mitwirkungsverbot: :func:`mitwirkungsverbote` und die dort beratenen Vorlagen (:func:`vorlagen_an_tops`)
    """
    from .rechte import katalog
    from .rechte.pruefung import zugriff_fuer

    # Dieselben Rechte und Geltungsbereiche wie die zentrale Prüfung der Oberfläche (#773)
    zugriff = zugriff_fuer(session_user, tag=tag)
    permissions = set(zugriff) | katalog.haekchen_aus_rechten(zugriff.kontext.mandantenweit)
    gesperrte_tops = mitwirkungsverbote(session_user)
    return Sicht(
        permissions=frozenset(permissions),
        sitzung_gremien=zugriff.sitzung_gremien,
        vorlage_koerperschaften=zugriff.vorlage_koerperschaften,
        vorlage_aemter=zugriff.vorlage_aemter,
        vorlage_gremien=zugriff.vorlage_gremien,
        gesperrte_tops=gesperrte_tops,
        gesperrte_vorlagen=vorlagen_an_tops(gesperrte_tops),
        kreis=zugriff.kreis,
        mandat=zugriff.mandat,
    )


def sicht_fuer_mandat(person: Any, *, tag: date | None = None) -> Sicht:
    """
    Sicht einer Mandatsperson (``SessionPerson``) ohne Zugang zum Sitzungsdienst (Issue #761): nur, was ihre Besetzung
    abdeckt, dazu Vertrauliches, für das ihr Gremium benannt ist. Grundlage für die nichtöffentliche Ausgabe und
    „Meine Gremien“ (#1903). Der Aufrufer prüft, dass die Person mit dem anfragenden Konto verknüpft ist.
    """
    from .models import SessionVote

    befangen = SessionVote.objects.filter(vote="excluded", person=person).values_list("agenda_item_id", flat=True)
    gesperrte_tops = frozenset(str(pk) for pk in befangen)
    return Sicht(
        gesperrte_tops=gesperrte_tops,
        gesperrte_vorlagen=vorlagen_an_tops(gesperrte_tops),
        kreis=Kreis(person=person, tag=tag) if person.is_active else NIEMAND,
        mandat=fuer_person(person, tag=tag),
    )


def mitwirkungsverbote(session_user: Any) -> frozenset[str]:
    """
    Tagesordnungspunkte, bei denen eine Person des Kontos als befangen vermerkt ist (festgestelltes Mitwirkungsverbot,
    ``SessionVote`` mit ``excluded``).

    Als Person des Kontos gilt, was :func:`personen_des_kontos` unter den Personen mit einem vermerkten
    Mitwirkungsverbot findet. Die Sperre schränkt nur ein: Mehr Treffer sperren mehr, sie geben nie Zugriff.
    """
    from .models import SessionPerson, SessionVote

    befangen = SessionVote.objects.filter(vote="excluded", person__tenant_id=session_user.tenant_id)
    kandidaten = personen_des_kontos(session_user, SessionPerson.objects.filter(pk__in=befangen.values("person_id")))
    if not kandidaten:
        return frozenset()
    tops = befangen.filter(person_id__in=kandidaten).values_list("agenda_item_id", flat=True)
    return frozenset(str(pk) for pk in tops)


def personen_des_kontos(session_user: Any, personen: models.QuerySet[Any]) -> set[Any]:
    """
    Kennungen der ``personen``, die zum Konto (``SessionUser``) gehören, nur für Einschränkungen.

    Als Person des Kontos gilt die verknüpfte (``SessionPerson.account``, Issue #1899), dazu jede Person mit derselben
    E-Mail-Adresse (ohne Groß- und Kleinschreibung) und die früher über ``SessionUser.oparl_person`` zugeordnete.
    Mehr Treffer schränken mehr ein, sie geben nie Zugriff (Mitwirkungsverbot, Gäste ohne Anwesenheit).

    Die Adressen sind verschlüsselt (#1696): Verglichen wird nach dem Entschlüsseln, nur unter ``personen``. Ist eine
    Adresse gerade nicht lesbar (Schlüsseltresor), zählt sie als Treffer.
    """
    from apps.common.feldverschluesselung import Unlesbar

    konto = getattr(session_user.user, "email", "") or ""
    email = str(konto).strip().casefold()
    kandidaten: set[Any] = set(personen.filter(account_id=session_user.user_id).values_list("pk", flat=True))
    if email or isinstance(konto, Unlesbar):
        for pk, wert in personen.order_by().values_list("pk", "email"):
            if isinstance(konto, Unlesbar) or isinstance(wert, Unlesbar) or str(wert or "").strip().casefold() == email:
                kandidaten.add(pk)
    if session_user.oparl_person_id is not None:
        kandidaten.update(personen.filter(oparl_person_id=session_user.oparl_person_id).values_list("pk", flat=True))
    return kandidaten


def vorlagen_an_tops(tops: Collection[str]) -> frozenset[str]:
    """Vorlagen, die an diesen Tagesordnungspunkten beraten werden: über ihre Beratung oder als Vorlage des TOP."""
    if not tops:
        return frozenset()
    from .models import SessionAgendaItem, SessionConsultation

    kennungen = sorted(uuid.UUID(kennung) for kennung in tops)
    direkt = SessionAgendaItem.objects.filter(pk__in=kennungen, paper_id__isnull=False).values_list(
        "paper_id", flat=True
    )
    beraten = SessionConsultation.objects.filter(agenda_item_id__in=kennungen).values_list("paper_id", flat=True)
    return frozenset(str(pk) for pk in [*direkt, *beraten])
