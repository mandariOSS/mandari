# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abbildung der Objekte des RIS-Bestands auf das kanonische RIS-Modell (OParl 1.1).

Der RIS-Bestand (``insight_core``, Tabellen ``oparl_*``) hält die Ratsinformationen aller Kommunen:
aus fremden Ratsinformationssystemen geerntet und von Session-Mandanten gespiegelt. Diese Abbildung
ist die einzige Stelle, die seine Zeilen in kanonische Objekte übersetzt; der Aggregator
(``hub.api.aggregator``) gibt genau sie aus.

Grundsätze:

- **Kennungen und alle Verweise zeigen auf die eigene Schnittstelle** (``BestandUris``), nie auf die
  Adressen der Quellsysteme. Verweise werden bevorzugt über die Fremdschlüssel aufgelöst; wo der
  Bestand nur die Kennung der Quelle kennt (Beratung → Sitzung/Tagesordnungspunkt, Sitzung → Ort,
  Tagesordnungspunkt → Beratung), löst ``RefContext`` je Seite in einer Abfrage je Typ auf.
- ``created``/``modified`` kommen aus den Zeitstempeln der Quelle, ersatzweise aus den eigenen.
- Die Adresse im Quellsystem bleibt als Erweiterung ``mandari:originalId`` erhalten; ``web`` verweist
  auf die Seite im Bürgerportal.
- Dateien werden über den eigenen Abruf ausgeliefert (``accessUrl``/``downloadUrl``), nicht vom
  Server der Quelle.
- **Gelöschtes** (OParl 1.1 §2.8): In der Quelle gelöschte oder zurückgenommene Objekte sind im Bestand
  nur markiert und erscheinen als gekürzte Objekte (``tombstone``). Eingebettet werden sie nie: Die
  Vorlade-Funktionen (``prepare_*``) und ``RefContext`` lassen sie aus.
- **Keine Abfragen je Objekt.** Wer Listen abbildet, lädt die Beziehungen mit ``prepare_*`` vor und
  baut je Seite einen ``RefContext``.

Bekannte Einschränkung: Verweise ohne Fremdschlüssel im Bestand (``participant``, ``originatorPerson``,
``subOrganizationOf`` …) entfallen, statt Adressen der Quelle durchzureichen. ``originatorOrganization`` kommt aus
der Erkennung der antragstellenden Fraktionen (``insight_core.services.vorgang_urheber``, Issue #1138).

``VERSION`` steigt, wenn sich für dasselbe Objekt des Bestands die Abbildung ändert.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any, Final
from urllib.parse import urlsplit

from django.conf import settings
from django.db.models import F, Prefetch, Q, QuerySet
from django.urls import reverse
from mandari_oparl.qualitaet import plausibles_ende, sitzungsangaben

from apps.common import module
from hub.ris.canonical import (
    ORGANIZATION_TYPES,
    Objekt,
    as_list,
    clean,
    file_text,
    implementation_extension,
    iso,
    iso_date,
    iso_day,
    protocol_approval_extension,
    roll_call_extension,
    schema_type,
    tombstone,
    vote_extension,
    with_limited_text,
)
from hub.ris.mapping.session import ORGANIZATION_TYPES as SESSION_ORGANIZATION_TYPES
from hub.ris.selectors import (
    consultation_agenda_item_in_source,
    consultation_references_in_source,
    with_reference_checks,
)
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlLegislativeTerm,
    OParlLocation,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    PersonFraktion,
    VorgangUrheber,
)
from insight_core.services.file_reconcile import is_blocked
from insight_core.services.personen_liste import PersonAngaben, angaben_fuer
from insight_core.services.vorgang_urheber import urheber_je_vorgang

#: Version der Abbildung (2: Beschlussfassung und Genehmigung der Niederschrift aus eigenen Spalten, Issue #525;
#: 3: ``mandari:summaryAiGenerated`` zur KI-Zusammenfassung, Issue #938;
#: 4: antragstellende Fraktionen ``originatorOrganization``, ``mandari:originator…``, Issue #1138;
#: 5: ``kommparl:changes``/``kommparl:snapshot`` am Body und ``kommparl:conformsTo`` am System, Issue #1216;
#: 6: ``Body.web`` auf die Seite der Kommune, ``Body.ags``/``rgs`` aus der eigenen Pflege, Datumsfelder ohne Uhrzeit,
#: Issue #1282;
#: 7: Sitzungen mit geprüften Angaben: Absage aus dem Namen (``cancelled``, ``mandari:cancelledDerived``,
#: ``mandari:cancelledNote``, Name ohne Vermerk), ``end`` nur nach dem Beginn; ``mandari:organizationNotPublished``
#: für Gremien, die die Quelle nennt, aber nicht ausgibt; ``mandari:freshness`` am Body, ``equivalent`` ohne leere
#: Einträge, Issue #1441;
#: 8: der Body nennt die externen Listen ``membership``, ``agendaItem``, ``consultation``, ``file`` und
#: ``legislativeTermList``, Issue #1441;
#: 9: ``modified`` ohne Zeitstempel der Quelle aus der letzten Änderung mit Ereignis, Issue #1229;
#: 10: ``mandari:faction`` an der Person, die laufende Fraktion wie in der Personenliste)
VERSION: Final = 10

#: Einbettungen dieser Abbildung: eingebetteter Typ -> Typen, die ihn intern ausgeben (OParl 1.1, Kapitel „Schema“).
#: Der Änderungsfeed nennt danach auch das einbettende Objekt (``hub.api.changes``, Issue #1229); ein Test prüft die
#: Tabelle an den abgebildeten Objekten. Anders als in OParl 1.1 vorgesehen geben Kommune, Gremium und Vorlage keinen
#: Ort aus und der Tagesordnungspunkt keine Dateien. Der Sitzungsort ohne eigenes Objekt der Quelle gehört zur Sitzung
#: und trägt ihre Kennung (``meeting_location``).
EMBEDDINGS: Final[dict[str, frozenset[str]]] = {
    "legislativeterm": frozenset({"body"}),
    "membership": frozenset({"person"}),
    "agendaitem": frozenset({"meeting"}),
    "consultation": frozenset({"paper"}),
    "file": frozenset({"meeting", "paper"}),
    "location": frozenset({"meeting"}),
}

# Verbreitete Angaben fremder Quellen, die keiner der sieben Werte sind, aber eindeutig dazugehören.
# Manche RIS ordnen nach dem Kommunalrecht: Hauptorgan (Rat, Kreistag) und Hilfsorgan (Ausschüsse,
# Beiräte) sind Gremien; Amt, Dienststelle und Organisationseinheit gehören zur Verwaltung.
_ORGANIZATION_TYPE_SYNONYMS: Final[dict[str, str]] = {
    "ausschuss": "Gremium",
    "ausschüsse": "Gremium",
    "rat": "Gremium",
    "beirat": "Gremium",
    "beiräte": "Gremium",
    "kommission": "Gremium",
    "kommissionen": "Gremium",
    "gremien": "Gremium",
    "hauptorgan": "Gremium",
    "hauptorgane": "Gremium",
    "hilfsorgan": "Gremium",
    "hilfsorgane": "Gremium",
    "fraktionen": "Fraktion",
    "parteien": "Partei",
    "institutionen": "Institution",
    "amt": "Verwaltungsbereich",
    "ämter": "Verwaltungsbereich",
    "fachbereich": "Verwaltungsbereich",
    "fachbereiche": "Verwaltungsbereich",
    "dezernat": "Verwaltungsbereich",
    "dezernate": "Verwaltungsbereich",
    "dienststelle": "Verwaltungsbereich",
    "dienststellen": "Verwaltungsbereich",
    "organisationseinheit": "Verwaltungsbereich",
    "organisationseinheiten": "Verwaltungsbereich",
    "verwaltung": "Verwaltungsbereich",
}

_ORGANIZATION_TYPE_LOOKUP: Final[dict[str, str]] = {
    **_ORGANIZATION_TYPE_SYNONYMS,
    **SESSION_ORGANIZATION_TYPES,
    **{value.casefold(): value for value in ORGANIZATION_TYPES},
}


def organization_type(value: object) -> str | None:
    """
    ``organizationType`` als Wert der Spezifikation (oder ``None`` ohne Angabe).

    Werte der Spezifikation bleiben (Schreibweise vereinheitlicht), Schlüssel des Session-RIS und
    verbreitete Angaben fremder Quellen werden zugeordnet, alles andere gilt als „Sonstiges“.
    """
    text = str(value or "").strip()
    if not text:
        return None
    return _ORGANIZATION_TYPE_LOOKUP.get(text.casefold(), "Sonstiges")


# =============================================================================
# Adressen
# =============================================================================


class BestandUris:
    """
    Adressen der Objekte des RIS-Bestands in der eigenen Schnittstelle.

    ``base`` ist die öffentliche Adresse des Aggregators (``OPARL_BASE_URL``), ``site`` die der
    Installation (``SITE_URL``, für ``web`` und den Datei-Abruf) – beide unabhängig vom Host einer
    Anfrage.
    """

    def __init__(self, base: str, site: str) -> None:
        self.base = base.rstrip("/")
        self.site = site.rstrip("/")

    def system(self) -> str:
        return f"{self.base}/v1/system"

    def bodies(self) -> str:
        return f"{self.base}/v1/bodies"

    def obj(self, kind: str, pk: Any) -> str:
        return f"{self.base}/v1/{kind}/{pk}"

    def list(self, body_id: Any, segment: str) -> str:
        """Externe Objektliste einer Kommune."""
        return f"{self.base}/v1/body/{body_id}/{segment}"

    def changes(self, body_id: Any) -> str:
        """Änderungsfeed einer Kommune in der älteren Form (``mandari:changes``, abgekündigt)."""
        return self.list(body_id, "changes")

    def snapshot(self, body_id: Any) -> str:
        """Snapshot einer Kommune in der älteren Form (``mandari:snapshot``, abgekündigt)."""
        return self.list(body_id, "snapshot")

    def kommparl_changes(self, body_id: Any) -> str:
        """Änderungsfeed einer Kommune nach dem Profil von kommParl (``kommparl:changes``)."""
        return self.list(body_id, "kommparl/changes")

    def kommparl_snapshot(self, body_id: Any) -> str:
        """Snapshot einer Kommune nach dem Profil von kommParl (``kommparl:snapshot``)."""
        return self.list(body_id, "kommparl/snapshot")

    def web(self, path: str) -> str:
        """Seite im Bürgerportal."""
        return f"{self.site}/insight/{path}"


def body_page(body: OParlBody) -> str:
    """
    Pfad der Seite einer Kommune im Bürgerportal relativ zu ``/insight/`` (``BestandUris.web``): ``k/<slug>/`` für
    gelistete Kommunen mit Slug, sonst leer (die Startseite). Dieselbe Regel wie ``indexierung.stadtseite_url``.
    """
    if body.slug and body.is_listed and not body.deleted:
        return f"k/{body.slug}/"
    return ""


def _schluessel(value: str | None) -> str | None:
    """Amtlicher Schlüssel aus der eigenen Pflege, ohne Leerraum; leer -> ``None``."""
    value = (value or "").strip()
    return value or None


def gemeindeschluessel(body: OParlBody) -> str | None:
    """
    Gepflegter Amtlicher Gemeindeschlüssel einer Kommune, nur achtstellig wie ``Body.ags`` in OParl 1.1.

    Höhere Ebenen tragen ihn gekürzt (Kreis fünf, Regierungsbezirk drei Stellen, ``OParlBody.is_regional_level``);
    das ist kein Gemeindeschlüssel, dann gilt die Angabe der Quelle.
    """
    value = _schluessel(body.ags)
    return value if value is not None and len(value) == 8 else None


# =============================================================================
# Vorladen: Beziehungen, die die Abbildung liest (ohne Gelöschtes)
# =============================================================================


def _embedded_files() -> QuerySet[OParlFile]:
    """
    Eingebettete Dateien ohne Text: Er steht nur am Objekt-Endpunkt (``file_with_text``) und kann Millionen Zeichen
    lang sein. ``raw_json`` bleibt, ``_file_day`` liest es je Datei.
    """
    return OParlFile.objects.filter(deleted=False).defer("text_content")


def public_agenda_items(queryset: QuerySet[OParlAgendaItem]) -> QuerySet[OParlAgendaItem]:
    """
    Tagesordnungspunkte, die die Schnittstelle ausgibt: ohne die, die die Quelle nichtöffentlich kennzeichnet
    (``public: false``).

    Wie im Bürgerportal und in den Ereignissen des Ingestors: Deren Ereignisse gehen nur an Empfänger der Sichtbarkeit
    ``nichtoeffentlich``, und wird ein öffentlicher Punkt nichtöffentlich, meldet der Änderungsfeed ihn als ``delete``
    (``nonPublic``). Unter seiner Adresse steht dann das gekürzte Objekt mit ``deleted: true`` (Profil Änderungsfeed,
    „Operationen“, Issue #1229); die Sitzung bettet ihn nicht mehr ein, keine Beratung verweist auf ihn.
    """
    return queryset.exclude(public=False)


def prepare_meetings(queryset: QuerySet[OParlMeeting]) -> QuerySet[OParlMeeting]:
    return queryset.prefetch_related(
        Prefetch("organizations", queryset=OParlOrganization.objects.filter(deleted=False).only("id")),
        Prefetch("agenda_items", queryset=public_agenda_items(OParlAgendaItem.objects.filter(deleted=False))),
        Prefetch("files", queryset=_embedded_files()),
    )


def prepare_papers(queryset: QuerySet[OParlPaper]) -> QuerySet[OParlPaper]:
    return queryset.prefetch_related(
        Prefetch("files", queryset=_embedded_files()),
        # Quellenprüfung der Bezüge gleich in der Abfrage der Beratungen (RefContext.for_consultations)
        Prefetch("consultations", queryset=with_reference_checks(OParlConsultation.objects.filter(deleted=False))),
    )


def prepare_files(queryset: QuerySet[OParlFile]) -> QuerySet[OParlFile]:
    """Objekt-Endpunkt ``file``: Text höchstens bis zur Obergrenze, gekürzt in der Datenbank (``with_limited_text``)."""
    return with_limited_text(queryset)


def prepare_organizations(queryset: QuerySet[OParlOrganization]) -> QuerySet[OParlOrganization]:
    return queryset.prefetch_related(
        Prefetch(
            "memberships",
            queryset=OParlMembership.objects.filter(deleted=False).only("id", "organization_id"),
        ),
    )


def prepare_persons(queryset: QuerySet[OParlPerson]) -> QuerySet[OParlPerson]:
    return queryset.prefetch_related(
        Prefetch("memberships", queryset=OParlMembership.objects.filter(deleted=False)),
    )


def mcp_url() -> str | None:
    """
    Adresse des MCP-Servers des Bürgerportals (``insight_ai.mcp``), über die KI-Assistenten dieselben Ratsdaten abrufen
    (Issue #1309); ``None``, solange der Betrieb ihn nicht eingeschaltet hat (``INSIGHT_MCP_ENABLED``) und ohne
    Bürgerportal (Issue #1594).
    """
    if not getattr(settings, "INSIGHT_MCP_ENABLED", False) or not module.aktiv(module.PORTAL):
        return None
    return f"{str(getattr(settings, 'SITE_URL', '')).rstrip('/')}{reverse('insight_mcp')}"


def prepare_bodies(queryset: QuerySet[OParlBody]) -> QuerySet[OParlBody]:
    # Stand des Abrufs der Quelle (Issue #1441) in derselben Abfrage, ohne die Quelle selbst zu laden
    return queryset.annotate(
        source_synced_at=F("source__last_successful_sync"),
        source_full_synced_at=F("source__last_successful_full_sync"),
    ).prefetch_related(
        Prefetch("legislative_terms", queryset=OParlLegislativeTerm.objects.filter(deleted=False)),
        # Mit anderen Kommunen der Quelle geteilte Wahlperioden (Issue #1453)
        Prefetch("shared_legislative_terms", queryset=OParlLegislativeTerm.objects.filter(deleted=False)),
    )


def _freshness(body: OParlBody) -> Objekt | None:
    """
    Stand des Abrufs bei mandari für die Kommune: letzter erfolgreicher und letzter vollständiger Abgleich mit der
    Quelle, wie ``mandari:freshness`` im Änderungsfeed. ``modified`` der Objekte stammt von der Quelle und sagt
    nichts darüber, wie frisch der Bestand ist. Ohne Quelle oder ohne erfolgreichen Abgleich ``None``.
    """
    if hasattr(body, "source_synced_at"):
        # Annotation aus prepare_bodies
        synced_at = getattr(body, "source_synced_at", None)
        full_synced_at = getattr(body, "source_full_synced_at", None)
    else:
        # Nicht über prepare_bodies geladen (Einbettung, Tests): die Quelle einzeln lesen
        source = body.source
        synced_at = source.last_successful_sync if source is not None else None
        full_synced_at = source.last_successful_full_sync if source is not None else None
    return clean({"synced_at": iso(synced_at), "full_synced_at": iso(full_synced_at)}) or None


def _adressen(wert: Any) -> list[str]:
    """
    Liste von Adressen aus den Rohdaten: nur Einträge mit ``http``/``https`` und Host. Leere Einträge
    (``equivalent: [\"\"]``) und anderer Text fallen weg, das Schema verlangt Adressen.
    """
    if not isinstance(wert, list):
        return []
    adressen = []
    for eintrag in wert:
        if not isinstance(eintrag, str):
            continue
        adresse = eintrag.strip()
        # Leerraum oder Steuerzeichen mitten im Eintrag: Text, keine Adresse („https://keine adresse“)
        if any(zeichen.isspace() or not zeichen.isprintable() for zeichen in adresse):
            continue
        try:
            teile = urlsplit(adresse)
            host = teile.hostname
        except ValueError:
            # Unlesbare Adresse (etwa eine offene eckige Klammer): wie jeder andere ungültige Eintrag
            continue
        if teile.scheme in ("http", "https") and host:
            adressen.append(adresse)
    return adressen


# =============================================================================
# Einbettungen für den Änderungsfeed (Issue #1229): je Aufruf eine Abfrage
# =============================================================================


def meetings_embedding_locations(body_id: Any, location_ids: Iterable[Any]) -> dict[Any, list[Any]]:
    """
    Sitzungen einer Kommune, die einen der Orte einbetten (ohne Gelöschte): Ort -> Sitzungen.

    Wie ``RefContext.for_meetings``: Die Sitzung nennt ihren Ort in den Rohdaten mit der Kennung der Quelle, als
    Adresse oder als eingebettetes Objekt.
    """
    by_ext = dict(OParlLocation.objects.filter(pk__in=list(location_ids)).values_list("external_id", "pk"))
    if not by_ext:
        return {}
    refs = list(by_ext)
    meetings = (
        OParlMeeting.objects.filter(body_id=body_id, deleted=False)
        .filter(Q(raw_json__location__in=refs) | Q(raw_json__location__id__in=refs))
        .values_list("pk", "raw_json__location")
        .order_by("pk")
    )
    found: dict[Any, list[Any]] = {}
    for meeting_id, value in meetings:
        location_id = by_ext.get(_reference(value) or "")
        if location_id is not None:
            found.setdefault(location_id, []).append(meeting_id)
    return found


def meetings_with_own_location(meeting_ids: Iterable[Any], *, deleted: bool | None = None) -> set[Any]:
    """
    Sitzungen mit Ortsangabe: Ihr Ort ist unter ihrer eigenen Kennung abrufbar (``meeting_location``), solange sie
    nicht gelöscht sind. ``deleted``: nur gelöschte bzw. nicht gelöschte Sitzungen; ``None``: alle.
    """
    meetings = OParlMeeting.objects.filter(pk__in=list(meeting_ids))
    if deleted is not None:
        meetings = meetings.filter(deleted=deleted)
    located = meetings.filter(Q(location_name__gt="") | Q(location_address__gt=""))
    return set(located.values_list("pk", flat=True))


# =============================================================================
# Verweise über Kennungen der Quelle: je Seite eine Abfrage je Typ
# =============================================================================


def _reference(value: object) -> str | None:
    """Kennung eines Verweises aus den Rohdaten (Adresse oder eingebettetes Objekt)."""
    if isinstance(value, dict):
        found = value.get("id")
        return found if isinstance(found, str) else None
    if isinstance(value, str):
        return value
    return None


def _location_ext(raw_json: Any) -> str | None:
    """Kennung des Ortes aus den Rohdaten einer Sitzung."""
    return _reference((raw_json or {}).get("location"))


#: Felder einer Sitzung, die genau eine Datei nennen
SPECIAL_MEETING_FILES: Final = ("invitation", "resultsProtocol", "verbatimProtocol")


def _special_file_exts(raw: Any) -> list[str]:
    """Kennungen von Einladung und Niederschriften aus den Rohdaten einer Sitzung."""
    if not isinstance(raw, dict):
        return []
    verweise = (_reference(raw.get(feld)) for feld in SPECIAL_MEETING_FILES)
    return [v for v in verweise if v]


def _organization_exts(raw: Any) -> list[str]:
    """Gremien, die die Quelle an einer Sitzung nennt: Kennungen im Quellsystem, in ihrer Reihenfolge."""
    genannt = raw.get("organization") if isinstance(raw, dict) else None
    if not isinstance(genannt, list):
        return []
    verweise = [g if isinstance(g, str) else g.get("id") if isinstance(g, dict) else None for g in genannt]
    return list(dict.fromkeys(v for v in verweise if isinstance(v, str) and v))


class RefContext:
    """Löst Verweise über Kennungen der Quelle für eine ganze Seite in einer Abfrage je Typ auf."""

    def __init__(self) -> None:
        # Kennung der Quelle -> Kennung im Bestand
        self.meeting_by_ext: dict[str, Any] = {}
        self.agenda_item_by_ext: dict[str, Any] = {}
        # Kennung der Quelle -> Ort (wird eingebettet)
        self.location_by_ext: dict[str, OParlLocation] = {}
        # Kennung des Tagesordnungspunkts in der Quelle -> Kennungen seiner Beratungen
        self.consultations_by_agenda_ext: dict[str, list[Any]] = {}
        # Beratungen, deren Sitzung bzw. Tagesordnungspunkt zu ihrer Quelle gehört (sonst nennt sie keinen)
        self.consultations_with_meeting: set[Any] = set()
        self.consultations_with_agenda_item: set[Any] = set()
        # Vorgang -> antragstellende Fraktionen (Issue #1138)
        self.urheber_by_paper: dict[Any, list[VorgangUrheber]] = {}
        # Kennungen der Quelle von Gremien, die Sitzungen nennen und die im Bestand stehen (Issue #1441)
        self.organization_exts: set[str] = set()
        # Kennung der Quelle -> Einladung oder Niederschrift, die an einer anderen oder keiner Sitzung hängt
        # (Issue #1441)
        self.file_by_ext: dict[str, OParlFile] = {}
        # Person -> laufende Fraktion wie in der Personenliste (nur Personen mit Fraktion)
        self.faction_by_person: dict[Any, PersonAngaben] = {}
        # Gremien im Bestand, auf die eine gepflegte Fraktionszuordnung verweist (ohne Gelöschte)
        self.faction_organizations: set[Any] = set()

    @classmethod
    def empty(cls, objects: Iterable[Any]) -> RefContext:
        return cls()

    @classmethod
    def for_persons(cls, persons: Iterable[OParlPerson]) -> RefContext:
        """
        Für Personen: die laufende Fraktion wie in der Personenliste des Bürgerportals (``personen_liste.angaben_fuer``,
        wenige Abfragen je Seite). Nennt das RIS keine Fraktion, gilt die bestätigte oder gepflegte Zuordnung in mandari.
        """
        ctx = cls()
        persons = list(persons)
        if not persons:
            return ctx
        ctx.faction_by_person = {
            pid: angaben
            for pid, angaben in angaben_fuer(persons).items()
            if angaben.fraktion is not None or angaben.fraktion_lokal is not None
        }
        verwiesen = {
            organisation_id
            for angaben in ctx.faction_by_person.values()
            if (organisation_id := getattr(angaben.fraktion_lokal, "organisation_id", None))
        }
        if verwiesen:
            ctx.faction_organizations = set(
                OParlOrganization.objects.filter(pk__in=verwiesen, deleted=False).values_list("pk", flat=True)
            )
        return ctx

    @classmethod
    def for_meetings(cls, meetings: Iterable[OParlMeeting]) -> RefContext:
        """
        Für Sitzungen: Ort, die Beratungen der eingebetteten Tagesordnungspunkte und die Sitzung, in der die
        Niederschrift genehmigt wurde.
        """
        ctx = cls()
        location_exts = set()
        agenda_exts = set()
        approving_exts = set()
        organization_exts: set[str] = set()
        file_exts: set[str] = set()
        bodies: set[Any] = set()
        for meeting in meetings:
            ext = _location_ext(meeting.raw_json)
            if ext:
                location_exts.add(ext)
            organization_exts.update(_organization_exts(meeting.raw_json))
            # Einladung und Niederschriften, die die Rohdaten nennen, die aber nicht unter den Dateien der Sitzung
            # stehen: Eine Datei hat nur eine Sitzung; nennen mehrere Sitzungen dieselbe Einladung, fehlte sie
            # allen bis auf eine
            eigene = {f.external_id for f in meeting.files.all()}
            fehlend = {v for v in _special_file_exts(meeting.raw_json) if v not in eigene}
            if fehlend:
                file_exts.update(fehlend)
                bodies.add(meeting.body_id)
            if meeting.protocol_approved_in_external_id:
                approving_exts.add(meeting.protocol_approved_in_external_id)
            for item in meeting.agenda_items.all():
                agenda_exts.add(item.external_id)
        if approving_exts:
            ctx.meeting_by_ext = dict(
                OParlMeeting.objects.filter(external_id__in=approving_exts, deleted=False).values_list(
                    "external_id", "id"
                )
            )
        if organization_exts:
            # Im Bestand, auch ohne Zuordnung zur Sitzung: nur was hier fehlt, gibt die Quelle nicht aus
            ctx.organization_exts = set(
                OParlOrganization.objects.filter(external_id__in=organization_exts, deleted=False).values_list(
                    "external_id", flat=True
                )
            )
        if file_exts:
            # Nur wenn etwas fehlt (sonst keine weitere Abfrage), nur aus den Kommunen dieser Sitzungen
            ctx.file_by_ext = {
                f.external_id: f for f in _embedded_files().filter(external_id__in=file_exts, body_id__in=bodies)
            }
        if location_exts:
            ctx.location_by_ext = {
                loc.external_id: loc
                for loc in OParlLocation.objects.filter(external_id__in=location_exts, deleted=False)
            }
        ctx._load_consultations(agenda_exts)
        return ctx

    @classmethod
    def for_agenda_items(cls, items: Iterable[OParlAgendaItem]) -> RefContext:
        ctx = cls()
        ctx._load_consultations({item.external_id for item in items})
        return ctx

    @classmethod
    def for_consultations(cls, consultations: Iterable[OParlConsultation]) -> RefContext:
        """
        Für Beratungen: Sitzung und Tagesordnungspunkt kennt der Bestand nur über die Kennung der Quelle. Sie gelten
        nur, wenn sie zur Quelle der Beratung gehören (``consultation_references_in_source``).
        """
        ctx = cls()
        consultations = list(consultations)
        mit_bezug = [c for c in consultations if c.meeting_external_id or c.agenda_item_external_id]
        if all(hasattr(c, "meeting_in_source") and hasattr(c, "agenda_item_in_source") for c in mit_bezug):
            # Schon mit with_reference_checks geladen (prepare_papers): keine weitere Abfrage
            ctx.consultations_with_meeting = {c.pk for c in mit_bezug if c.meeting_in_source}  # type: ignore[attr-defined]
            ctx.consultations_with_agenda_item = {
                c.pk
                for c in mit_bezug
                if c.agenda_item_in_source  # type: ignore[attr-defined]
            }
        else:
            ctx.consultations_with_meeting, ctx.consultations_with_agenda_item = consultation_references_in_source(
                c.pk for c in mit_bezug
            )
        meeting_exts = {c.meeting_external_id for c in consultations if c.meeting_external_id}
        agenda_exts = {c.agenda_item_external_id for c in consultations if c.agenda_item_external_id}
        if meeting_exts:
            ctx.meeting_by_ext = dict(
                OParlMeeting.objects.filter(external_id__in=meeting_exts, deleted=False).values_list(
                    "external_id", "id"
                )
            )
        if agenda_exts:
            ctx.agenda_item_by_ext = dict(
                public_agenda_items(
                    OParlAgendaItem.objects.filter(external_id__in=agenda_exts, deleted=False)
                ).values_list("external_id", "id")
            )
        return ctx

    @classmethod
    def for_papers(cls, papers: Iterable[OParlPaper]) -> RefContext:
        """Für Vorlagen: Die eingebetteten Beratungen brauchen Sitzung und Tagesordnungspunkt; dazu die Antragsteller."""
        papers = list(papers)
        ctx = cls.for_consultations([c for paper in papers for c in paper.consultations.all()])
        if papers:
            ctx.urheber_by_paper = urheber_je_vorgang(paper.id for paper in papers)
        return ctx

    def _load_consultations(self, agenda_exts: set[str]) -> None:
        if not agenda_exts:
            return
        pairs = (
            OParlConsultation.objects.filter(agenda_item_external_id__in=agenda_exts, deleted=False)
            .filter(consultation_agenda_item_in_source())
            .values_list("agenda_item_external_id", "id")
        )
        for agenda_ext, consultation_id in pairs:
            if agenda_ext is not None:
                self.consultations_by_agenda_ext.setdefault(agenda_ext, []).append(consultation_id)


# =============================================================================
# Abbildung je Objekttyp
# =============================================================================


def _timestamps(obj: Any) -> Objekt:
    """
    ``created``/``modified`` aus den Zeitstempeln der Quelle, ersatzweise aus den eigenen. Für ``modified`` ist das der
    Zeitpunkt, zu dem der Abgleich die Zeile zuletzt mit einem Ereignis geschrieben hat (``public_modified_at``, Issue
    #1229), nicht ``updated_at``: Das stempeln auch Arbeiten ohne Änderung der Ausgabe (Texterkennung, Verortung), und
    das Profil Änderungsfeed verlangt für jede Änderung von ``modified`` einen Eintrag. ``updated_at`` gilt nur noch für
    Zeilen, die der Abgleich seitdem nicht geschrieben hat (``manage.py modified_festschreiben``).
    """
    return {
        "created": iso(obj.oparl_created or obj.created_at),
        "modified": iso(obj.oparl_modified or getattr(obj, "public_modified_at", None) or obj.updated_at),
    }


def _file_day(file_obj: OParlFile) -> str | None:
    """
    ``File.date`` als Datum ``yyyy-mm-dd``: der Tag, den die Quelle nennt.

    Nennt die Quelle ein reines Datum, gilt es unverändert. Nennt sie einen Zeitpunkt (oder fehlen die
    Rohdaten), gilt der Tag des gespeicherten Zeitpunkts in der Zeitzone der Installation: Mitternacht
    UTC – so speichert der Ingestor ein reines Datum – bleibt dort derselbe Tag, und ein Zeitpunkt mit
    lokalem Versatz (``2026-03-05T00:00:00+01:00``) rutscht nicht auf den Vortag.
    """
    stated = (file_obj.raw_json or {}).get("date")
    if isinstance(stated, str) and len(stated) == 10:
        try:
            return date.fromisoformat(stated).isoformat()
        except ValueError:
            pass
    return iso_day(file_obj.file_date)


class BestandMapping:
    """Abbildung der Objekte des RIS-Bestands; je Objekttyp eine Methode, Ergebnis ist ein OParl-Objekt."""

    def __init__(
        self,
        base: str,
        site: str,
        *,
        license_url: str = "",
        changes: bool = False,
        conforms_to: Sequence[str] = (),
    ) -> None:
        self.uris = BestandUris(base, site)
        self.license_url = license_url
        #: Die Ausgabe bietet Änderungsfeed und Snapshot an; der Body nennt dann deren Adressen
        self.changes = changes
        #: Kennungen aus kommParl, die die Ausgabe vollständig erfüllt (``System``, ``kommparl:conformsTo``)
        self.conforms_to = list(conforms_to)

    # -- System, Körperschaft, Wahlperiode -------------------------------------------------------

    def system(self) -> Objekt:
        return clean(
            {
                "id": self.uris.system(),
                "type": schema_type("system"),
                "oparlVersion": "https://schema.oparl.org/1.1/",
                "kommparl:conformsTo": self.conforms_to,
                # Übergreifende Lizenz nur, wenn der Betreiber eine festlegt (OPARL_LICENSE_URL); sonst gilt
                # die Angabe der jeweiligen Kommune am Body
                "license": self.license_url or None,
                "body": self.uris.bodies(),
                "name": "mandari — aggregierte Ratsinformationen",
                "contactEmail": "hello@mandari.de",
                "website": "https://mandari.de",
                "vendor": "https://mandari.de",
                "product": "https://github.com/mandariOSS/mandari",
                # MCP-Server des Bürgerportals für KI-Assistenten, nur wenn eingeschaltet (Issue #1309)
                "mandari:mcp": mcp_url(),
            }
        )

    def body(self, body: OParlBody, ctx: RefContext | None = None) -> Objekt:
        raw = body.raw_json or {}
        # Feed und Snapshot gibt es nur für gelistete Kommunen (``hub.api.aggregator``)
        offers_feed = self.changes and body.is_listed
        data = clean(
            {
                "id": self.uris.obj("body", body.id),
                "type": schema_type("body"),
                "system": self.uris.system(),
                "name": body.name,
                "shortName": body.short_name,
                "website": body.website,
                "license": body.license,
                "licenseValidSince": iso(body.license_valid_since),
                "oparlSince": raw.get("oparlSince"),
                # Gepflegte Schlüssel (resolve_body_geodata, Verwaltung) vor der Angabe der Quelle: Die meisten
                # Systeme nennen keinen, und Abnehmer finden eine Kommune am sichersten über ihn (Issue #1282)
                "ags": gemeindeschluessel(body) or raw.get("ags"),
                "rgs": _schluessel(body.rgs) or raw.get("rgs"),
                # Nur Adressen: Quellen liefern hier auch eine Liste mit einem leeren Eintrag (Issue #1441)
                "equivalent": _adressen(raw.get("equivalent")),
                "contactEmail": raw.get("contactEmail"),
                "contactName": raw.get("contactName"),
                "classification": body.classification,
                "organization": self.uris.list(body.id, "organizations"),
                "person": self.uris.list(body.id, "people"),
                "meeting": self.uris.list(body.id, "meetings"),
                "paper": self.uris.list(body.id, "papers"),
                "locationList": self.uris.list(body.id, "locations"),
                # Externe Listen der Objekte, die sonst eingebettet in ihrem Träger stehen (OParl 1.1, Issue #1441)
                "membership": self.uris.list(body.id, "memberships"),
                "agendaItem": self.uris.list(body.id, "agendaitems"),
                "consultation": self.uris.list(body.id, "consultations"),
                "file": self.uris.list(body.id, "files"),
                "legislativeTermList": self.uris.list(body.id, "legislativeterms"),
                "web": self.uris.web(body_page(body)),
                **_timestamps(body),
                "mandari:originalId": body.external_id,
                "mandari:slug": body.slug,
                "mandari:displayName": body.get_display_name(),
                # Wie frisch der Bestand der Kommune bei mandari ist (Issue #1441)
                "mandari:freshness": _freshness(body),
                # Abgekündigt: dieselbe URL steht im Standardfeld ``locationList``
                "mandari:locationList": self.uris.list(body.id, "locations"),
                # Änderungsfeed und Snapshot nach den Profilen von kommParl; die älteren Formen sind abgekündigt
                "kommparl:changes": self.uris.kommparl_changes(body.id) if offers_feed else None,
                "kommparl:snapshot": self.uris.kommparl_snapshot(body.id) if offers_feed else None,
                "mandari:changes": self.uris.changes(body.id) if offers_feed else None,
                "mandari:snapshot": self.uris.snapshot(body.id) if offers_feed else None,
            }
        )
        # Pflichtfeld in OParl 1.1: auch ohne Wahlperiode vorhanden (leere Liste)
        # Eigene und geteilte (Issue #1453): Eine Wahlperiode mit derselben Kennung bei mehreren Kommunen der Quelle
        # gehört der, die sie zuerst gespeichert hat, und steht bei allen
        terms = {term.id: term for term in (*body.legislative_terms.all(), *body.shared_legislative_terms.all())}
        data["legislativeTerm"] = [self.legislative_term(term) for term in terms.values()]
        return data

    def legislative_term(self, term: OParlLegislativeTerm, ctx: RefContext | None = None) -> Objekt:
        return clean(
            {
                "id": self.uris.obj("legislativeterm", term.id),
                "type": schema_type("legislativeterm"),
                "body": self.uris.obj("body", term.body_id) if term.body_id else None,
                "name": term.name,
                "startDate": iso_date(term.start_date),
                "endDate": iso_date(term.end_date),
                **_timestamps(term),
                "mandari:originalId": term.external_id,
            }
        )

    # -- Gremien, Personen, Mitgliedschaften -----------------------------------------------------

    def organization(self, organization: OParlOrganization, ctx: RefContext | None = None) -> Objekt:
        raw = organization.raw_json or {}
        kind = organization_type(organization.organization_type)
        return clean(
            {
                "id": self.uris.obj("organization", organization.id),
                "type": schema_type("organization"),
                "body": self.uris.obj("body", organization.body_id),
                "name": organization.name,
                "shortName": organization.short_name,
                "organizationType": kind,
                "classification": organization.classification,
                "post": raw.get("post"),
                "startDate": iso_date(organization.start_date),
                "endDate": iso_date(organization.end_date),
                "website": organization.website,
                "membership": [self.uris.obj("membership", m.id) for m in organization.memberships.all()],
                "web": self.uris.web(f"gremien/{organization.id}/"),
                **_timestamps(organization),
                "mandari:originalId": organization.external_id,
                # Angabe der Quelle, wenn sie keiner der Werte der Spezifikation ist
                "mandari:originalOrganizationType": organization.organization_type
                if organization.organization_type != kind
                else None,
            }
        )

    def person(self, person: OParlPerson, ctx: RefContext | None = None) -> Objekt:
        """
        Person mit Name, Titel und Mitgliedschaften. Anrede, Geschlecht, E-Mail-Adresse, Telefonnummer und Lebenslauf
        gibt mandari nicht weiter (Datensparsamkeit, Issue #1560), auch wenn die Quelle sie nennt.
        """
        raw = person.raw_json or {}
        return clean(
            {
                "id": self.uris.obj("person", person.id),
                "type": schema_type("person"),
                "body": self.uris.obj("body", person.body_id),
                "name": person.name or person.display_name,
                "familyName": person.family_name,
                "givenName": person.given_name,
                "affix": raw.get("affix"),
                "title": as_list(raw.get("title") or person.title),
                "status": as_list(raw.get("status")),
                # OParl 1.1 bettet Memberships in Person ein
                "membership": [self.membership(m) for m in person.memberships.all()],
                "web": self.uris.web(f"personen/{person.id}/"),
                **_timestamps(person),
                "mandari:originalId": person.external_id,
                "mandari:faction": self._faction(ctx.faction_by_person.get(person.id), ctx) if ctx else None,
            }
        )

    def _faction(self, angaben: PersonAngaben | None, ctx: RefContext) -> Objekt | None:
        """
        Laufende Fraktion einer Person wie in der Personenliste. Viele RIS führen Fraktionen nicht als Gremium mit
        Mitgliedschaften; dann kommt sie aus der bestätigten oder gepflegten Zuordnung in mandari (``source``
        ``mandari``, ``note`` mit dem öffentlichen Quellenhinweis). ``organization`` nur, wenn die Fraktion als Gremium
        im Bestand steht. Die Live-Übertragung wird nie als Quelle genannt (wie in der Personenliste).
        """
        if angaben is None:
            return None
        if angaben.fraktion is not None:
            org = angaben.fraktion
            return clean(
                {
                    "name": org.name,
                    "shortName": org.short_name,
                    "organization": self.uris.obj("organization", org.id),
                    "source": "ris",
                }
            )
        lokal = angaben.fraktion_lokal
        if lokal is None:
            return None
        voll = getattr(lokal, "name", "") or lokal.bezeichnung
        organisation_id = getattr(lokal, "organisation_id", None)
        aus_ris = getattr(lokal, "quelle", "") == PersonFraktion.QUELLE_OPARL
        return clean(
            {
                "name": voll,
                "shortName": lokal.bezeichnung if lokal.bezeichnung != voll else None,
                "organization": self.uris.obj("organization", organisation_id)
                if organisation_id in ctx.faction_organizations
                else None,
                "source": "ris" if aus_ris else "mandari",
                "note": lokal.hinweis or None,
            }
        )

    def membership(self, membership: OParlMembership, ctx: RefContext | None = None) -> Objekt:
        return clean(
            {
                "id": self.uris.obj("membership", membership.id),
                "type": schema_type("membership"),
                "person": self.uris.obj("person", membership.person_id),
                "organization": self.uris.obj("organization", membership.organization_id),
                "role": membership.role,
                "votingRight": membership.voting_right,
                "startDate": iso_date(membership.start_date),
                "endDate": iso_date(membership.end_date),
                **_timestamps(membership),
                "mandari:originalId": membership.external_id,
            }
        )

    # -- Sitzung, Ort, Tagesordnung ------------------------------------------------------------------

    def meeting(self, meeting: OParlMeeting, ctx: RefContext) -> Objekt:
        raw = meeting.raw_json or {}
        files = list(meeting.files.all())
        files_by_ext = {f.external_id: f for f in files}

        def besondere(feld: str) -> OParlFile | None:
            """Datei der Sitzung; hängt sie an einer anderen oder keiner Sitzung, über die Kennung der Quelle."""
            ext = _reference(raw.get(feld)) or ""
            return files_by_ext.get(ext) or ctx.file_by_ext.get(ext)

        invitation = besondere("invitation")
        results_protocol = besondere("resultsProtocol")
        verbatim_protocol = besondere("verbatimProtocol")
        special = {f.pk for f in (invitation, results_protocol, verbatim_protocol) if f is not None}
        auxiliary = [f for f in files if f.pk not in special]

        location = ctx.location_by_ext.get(_location_ext(raw) or "")
        location_data = self.location(location) if location else self.meeting_location(meeting)

        # Name, Absage und Ende geprüft wie beim Abruf (Issue #1441): Die Ausgabe stimmt damit auch für Sitzungen, die
        # der Ingestor seit der Einführung der Prüfung nicht neu geschrieben hat. Maßgeblich ist der Name der Quelle
        # aus den Rohdaten, ohne Rohdaten der gespeicherte.
        quellname = raw.get("name")
        angaben = sitzungsangaben(
            {
                "name": quellname if isinstance(quellname, str) and quellname else meeting.name,
                "cancelled": raw.get("cancelled"),
                "meetingState": meeting.meeting_state,
            }
        )
        im_namen = angaben.vermerk is not None
        cancelled = bool(meeting.cancelled) or angaben.abgesagt

        # Gremien, die die Quelle nennt, die aber im Bestand fehlen (Issue #1441): Die Quelle gibt sie nicht öffentlich
        # aus. Der Verweis geht nicht verloren, steht aber als Angabe der Quelle in einer Erweiterung.
        fehlend = [verweis for verweis in _organization_exts(raw) if verweis not in ctx.organization_exts]

        return clean(
            {
                "id": self.uris.obj("meeting", meeting.id),
                "type": schema_type("meeting"),
                "name": angaben.name if im_namen else meeting.name,
                "meetingState": meeting.meeting_state,
                "cancelled": cancelled,
                "start": iso(meeting.start),
                "end": iso(plausibles_ende(meeting.start, meeting.end)),
                "location": location_data,
                "organization": [self.uris.obj("organization", org.id) for org in meeting.organizations.all()],
                "invitation": self.file(invitation) if invitation else None,
                "resultsProtocol": self.file(results_protocol) if results_protocol else None,
                "verbatimProtocol": self.file(verbatim_protocol) if verbatim_protocol else None,
                "auxiliaryFile": [self.file(f) for f in auxiliary],
                # OParl 1.1 bettet Tagesordnungspunkte in Meeting ein
                "agendaItem": [self.agenda_item(item, ctx) for item in meeting.agenda_items.all()],
                "web": self.uris.web(f"termine/{meeting.id}/"),
                **_timestamps(meeting),
                "mandari:originalId": meeting.external_id,
                # Absage, die die Quelle nicht in ``cancelled``, sondern nur in den Namen schreibt (Issue #1441):
                # als abgeleitet gekennzeichnet, mit dem Vermerk im Wortlaut der Quelle
                "mandari:cancelledDerived": True if im_namen and angaben.abgeleitet else None,
                "mandari:cancelledNote": angaben.vermerk if im_namen else None,
                "mandari:organizationNotPublished": fehlend,
                # Abgekündigt: Der Ort steht als Location-Objekt in ``location``
                "mandari:locationName": meeting.location_name if not location else None,
                "mandari:locationAddress": meeting.location_address if not location else None,
                # Genehmigung der Niederschrift (Issue #525); die genehmigende Sitzung nur, wenn sie im Bestand ist
                "mandari:protocolApproval": protocol_approval_extension(meeting, self._approving_meeting(meeting, ctx)),
            }
        )

    def _approving_meeting(self, meeting: OParlMeeting, ctx: RefContext) -> str | None:
        approving = ctx.meeting_by_ext.get(meeting.protocol_approved_in_external_id or "")
        return self.uris.obj("meeting", approving) if approving else None

    def location(self, location: OParlLocation, ctx: RefContext | None = None) -> Objekt:
        return clean(
            {
                "id": self.uris.obj("location", location.id),
                "type": schema_type("location"),
                "description": location.description,
                "streetAddress": location.street_address,
                "room": location.room,
                "postalCode": location.postal_code,
                "locality": location.locality,
                "geojson": location.geojson,
                "bodies": [self.uris.obj("body", location.body_id)] if location.body_id else None,
                **_timestamps(location),
                "mandari:originalId": location.external_id,
            }
        )

    def meeting_location(self, meeting: OParlMeeting, ctx: RefContext | None = None) -> Objekt | None:
        """
        Sitzungsort als Location-Objekt, wenn die Quelle nur Text geliefert hat (kein eigenes Location-Objekt).

        Das Objekt gehört zur Sitzung und trägt deren Kennung: ``…/location/<Kennung der Sitzung>``.
        ``None`` ohne Ortsangabe.
        """
        parts = [part for part in (meeting.location_name, meeting.location_address) if part]
        if not parts:
            return None
        return clean(
            {
                "id": self.uris.obj("location", meeting.id),
                "type": schema_type("location"),
                "description": ", ".join(parts),
                "bodies": [self.uris.obj("body", meeting.body_id)] if meeting.body_id else None,
                "meetings": [self.uris.obj("meeting", meeting.id)],
                **_timestamps(meeting),
            }
        )

    def agenda_item(self, item: OParlAgendaItem, ctx: RefContext) -> Objekt:
        consultation_ids = ctx.consultations_by_agenda_ext.get(item.external_id, [])
        return clean(
            {
                "id": self.uris.obj("agendaitem", item.id),
                "type": schema_type("agendaitem"),
                "meeting": self.uris.obj("meeting", item.meeting_id),
                "number": item.number,
                "order": item.order,
                "name": item.name,
                "public": item.public,
                "consultation": self.uris.obj("consultation", consultation_ids[0]) if consultation_ids else None,
                "result": item.result,
                "mandari:resultFromFile": True if item.result and item.result_from_file else None,
                "resolutionText": item.resolution_text,
                **_timestamps(item),
                "mandari:originalId": item.external_id,
                # Beschlussfassung aus dem Quell-RIS (mandari Session, Issue #525): Nummer, Summen der Abstimmung,
                # Einzelstimmen nur bei namentlicher Abstimmung, veröffentlichter Umsetzungsstand
                "mandari:resolutionNumber": item.resolution_number,
                "mandari:vote": vote_extension(item),
                "mandari:rollCall": roll_call_extension(item),
                "mandari:implementation": implementation_extension(item),
            }
        )

    # -- Vorlage, Beratung, Datei -----------------------------------------------------------------

    def paper(self, paper: OParlPaper, ctx: RefContext) -> Objekt:
        raw = paper.raw_json or {}
        files = list(paper.files.all())
        files_by_ext = {f.external_id: f for f in files}
        main_file = files_by_ext.get(_reference(raw.get("mainFile")) or "")
        auxiliary = [f for f in files if main_file is None or f.pk != main_file.pk]

        return clean(
            {
                "id": self.uris.obj("paper", paper.id),
                "type": schema_type("paper"),
                "body": self.uris.obj("body", paper.body_id),
                "name": paper.name,
                "reference": paper.reference,
                "date": iso_date(paper.date),
                "paperType": paper.paper_type,
                "mainFile": self.file(main_file) if main_file else None,
                "auxiliaryFile": [self.file(f) for f in auxiliary],
                # OParl 1.1 bettet Consultations in Paper ein
                "consultation": [self.consultation(c, ctx) for c in paper.consultations.all()],
                "web": self.uris.web(f"vorgaenge/{paper.id}/"),
                **_timestamps(paper),
                "mandari:originalId": paper.external_id,
                "mandari:summary": paper.summary,
                # Die Zusammenfassung erzeugt eine KI, ungeprüft (EU AI Act Art. 50, Issue #938, docs/KI.md#6-kennzeichnung-nach-eu-ai-act-art-50)
                "mandari:summaryAiGenerated": True if paper.summary else None,
                **self._urheber(ctx.urheber_by_paper.get(paper.id, [])),
            }
        )

    def _urheber(self, urheber: list[VorgangUrheber]) -> Objekt:
        """
        Antragstellende Fraktionen (Issue #1138, ``docs/OPARL_API.md``): ``originatorOrganization`` nur mit
        Organisationsobjekt im Bestand, sonst der Name in ``mandari:originatorName``; ``mandari:originator`` nennt alle
        mit Name, Kurzform und Art, ``mandari:originatorSource`` den Weg der Erkennung.
        """
        if not urheber:
            return {}
        return {
            "originatorOrganization": [
                self.uris.obj("organization", u.organisation_id) for u in urheber if u.organisation_id
            ],
            "mandari:originatorName": [u.bezeichnung for u in urheber if not u.organisation_id],
            "mandari:originator": [
                clean(
                    {
                        "name": u.bezeichnung,
                        "shortName": u.kurzform,
                        "type": u.art,
                        "organization": self.uris.obj("organization", u.organisation_id) if u.organisation_id else None,
                    }
                )
                for u in urheber
            ],
            "mandari:originatorSource": urheber[0].herkunft,
        }

    def consultation(self, consultation: OParlConsultation, ctx: RefContext) -> Objekt:
        meeting_id = None
        if consultation.pk in ctx.consultations_with_meeting:
            meeting_id = ctx.meeting_by_ext.get(consultation.meeting_external_id or "")
        agenda_item_id = None
        if consultation.pk in ctx.consultations_with_agenda_item:
            agenda_item_id = ctx.agenda_item_by_ext.get(consultation.agenda_item_external_id or "")
        return clean(
            {
                "id": self.uris.obj("consultation", consultation.id),
                "type": schema_type("consultation"),
                "paper": self.uris.obj("paper", consultation.paper_id) if consultation.paper_id else None,
                "meeting": self.uris.obj("meeting", meeting_id) if meeting_id else None,
                "agendaItem": self.uris.obj("agendaitem", agenda_item_id) if agenda_item_id else None,
                "authoritative": consultation.authoritative,
                "role": consultation.role,
                **_timestamps(consultation),
                "mandari:originalId": consultation.external_id,
            }
        )

    def file(self, file_obj: OParlFile, ctx: RefContext | None = None, *, include_text: bool = False) -> Objekt:
        proxy_url = self.uris.web(f"dokumente/{file_obj.id}/preview/")
        return clean(
            {
                "id": self.uris.obj("file", file_obj.id),
                "type": schema_type("file"),
                "name": file_obj.name,
                "fileName": file_obj.file_name,
                # ALLRIS nennt nur „pdf“, OParl verlangt den vollständigen Typ
                "mimeType": "application/pdf" if file_obj.mime_type == "pdf" else file_obj.mime_type,
                "size": file_obj.size,
                # OParl 1.1: Datum (yyyy-mm-dd), kein Zeitpunkt
                "date": _file_day(file_obj),
                # Dateien werden über den eigenen Abruf ausgeliefert (stabil, auch wenn der Server der
                # Quelle nicht erreichbar ist; der Abnehmer verbindet sich nicht mit dem RIS der Kommune)
                "accessUrl": proxy_url,
                "downloadUrl": f"{proxy_url}?download=1",
                # Gesperrte Dokumente (in der Quelle gelöscht oder nicht mehr abrufbar, #787): kein Text
                "text": file_text(file_obj) if include_text and not is_blocked(file_obj) else None,
                "paper": [self.uris.obj("paper", file_obj.paper_id)] if file_obj.paper_id else None,
                "meeting": [self.uris.obj("meeting", file_obj.meeting_id)] if file_obj.meeting_id else None,
                **_timestamps(file_obj),
                "mandari:originalId": file_obj.external_id,
                "mandari:originalAccessUrl": file_obj.access_url,
                "mandari:sha256": file_obj.sha256_hash,
                "mandari:pageCount": file_obj.page_count,
            }
        )

    def file_with_text(self, file_obj: OParlFile, ctx: RefContext | None = None) -> Objekt:
        """Datei samt erkanntem Text (Objekt-Endpunkt; in Listen und Einbettungen entfällt der Text)."""
        return self.file(file_obj, ctx, include_text=True)

    # -- Gelöschtes --------------------------------------------------------------------------------

    def tombstone(self, kind: str, obj: Any) -> Objekt:
        """
        Gekürztes Objekt für in der Quelle Gelöschtes oder Zurückgenommenes (OParl 1.1 §2.8).

        ``modified`` ist der Zeitpunkt der Löschung. ``kind`` kann vom Typ der Zeile abweichen: Der Ort
        einer Sitzung ohne eigenes Location-Objekt trägt die Kennung und die Zeitstempel der Sitzung.
        """
        return tombstone(
            self.uris.obj(kind, obj.id),
            kind,
            obj.oparl_created or obj.created_at,
            obj.oparl_modified or obj.deleted_at or getattr(obj, "public_modified_at", None) or obj.updated_at,
        )
