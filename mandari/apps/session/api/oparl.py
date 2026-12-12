# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Spec-konforme OParl-1.1-API je Session-Mandant (Issue #35).

Die zweite Ausgabe der offenen Schnittstelle neben dem Aggregator (``hub.api``), auf den
Session-Modellen: Jeder aktive SessionTenant erhält unter
``/session/<slug>/api/oparl/`` einen vollwertigen OParl-System-Endpoint – sobald
die Verwaltung die Schnittstelle freigeschaltet hat (Issue #319,
``SessionTenant.oparl_public_since``); vorher antwortet jeder Endpunkt mit 404.

Dieses Modul legt fest, was eines Mandanten sichtbar ist und unter welchen Adressen: Endpunkte,
Sichtbarkeit, gelöschte Objekte. Wie ein Session-Objekt als OParl-Objekt aussieht, legt allein
``hub.ris.mapping.session`` fest (die eine Abbildung der Session-Objekte auf das kanonische Modell;
``_mapping`` reicht ihr, was sie aus Session braucht). Wie daraus Antworten werden – Zeitfilter,
Blättern, Listen-Hülle, ETag, Fehler –, steht in ``hub.api`` und gilt für beide Ausgaben gleich.

- **Auflösbare JSON-Objekt-Endpunkte** für alle Objekttypen (System, Body,
  Organization, Person, Membership, Meeting, AgendaItem, Paper, File,
  Consultation, LegislativeTerm, Location) — IDs zeigen auf JSON, nie auf HTML.
- **Sitzungsort** als eingebettetes Location-Objekt (``Meeting.location``); es gehört zur Sitzung und
  trägt deren Kennung. Die älteren Felder ``mandari:location*`` bleiben vorerst zusätzlich erhalten.
- **Bedingte Anfragen**: jede Antwort trägt einen ``ETag``, ``If-None-Match`` ergibt 304 (``hub.api.http``).
- **Echte Pagination** (``links.next``, konfigurierbare Seitengröße über
  ``OPARL_API_PAGE_SIZE``) und ``modified_since``/``created_since``-Filter
  (Zeitzonen-Pflicht, naive Zeitstempel -> HTTP 400).
- **Tombstones** (OParl 1.1 §2.8): gelöschte oder auf NÖ gestellte Objekte
  bleiben als gekürzte Objekte abrufbar und erscheinen in
  ``modified_since``-Listen (SessionOParlTombstone, oparl_publication.py).
- **NUR öffentliche Daten**: Sichtbarkeit strikt über die Querysets in
  oparl_publication.py (is_public auf Sitzung/TOP/Vorlage/Datei, Anlagen
  nur mit öffentlichem Elternobjekt).
- **Öffentliche Niederschrift** (Issue #318): ``Meeting.resultsProtocol`` verweist auf die beim
  Veröffentlichen erzeugte Datei (nur öffentlicher Teil, nur öffentliche Sitzungen). Personen ohne geschützte Daten —
  verschlüsselte Felder (Telefon, Adresse, Bankdaten) werden nie gelesen, die E-Mail nur mit Einwilligung (Issue #319).
- **Änderungsfeed** (``…/api/oparl/body/kommparl/changes/``, wenn in der Installation eingeschaltet): dieselbe
  Ausgabe wie beim Aggregator, nach dem Profil von kommParl (``hub.api.changes``). Einträge gibt es nur für
  Objekte, die öffentlich sind oder es waren (``_addresses``).
- **Snapshot** (``…/api/oparl/body/kommparl/snapshot/``): Gesamtstand als NDJSON mit dem Cursor, ab dem der Feed
  fortsetzt (``hub.api.snapshot``) – jedes öffentliche Objekt in einer eigenen Zeile.
- Die älteren Formen ``…/body/changes/`` und ``…/body/snapshot/`` (``mandari:changes``, ``mandari:snapshot``)
  bleiben bis zu ihrem Wegfall und sind abgekündigt.
- **Profil Einreichung** (Issue #1228, ``apps/session/api/einreichung.py``): Mit eingeschaltetem OpenID-Connect-Anbieter
  nennen Body und Sitzungen die Adressen des Profils, und ``kommparl:conformsTo`` nennt seine Kennung. Die Endpunkte
  verlangen eine Anmeldung; die Objekte dieser Ausgabe bleiben anonym abrufbar.
- Anonym, lesend, CORS offen, Rate-Limit wie der Aggregator.
"""

from functools import partial

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Prefetch
from django.http import Http404

from apps.accounts.oidc import provider_enabled
from apps.session import oparl_publication as pub
from apps.session.models import (
    SessionAgendaItem,
    SessionConsultation,
    SessionFile,
    SessionOParlTombstone,
    SessionOrganizationMembership,
    SessionTenant,
)
from apps.session.services import file_service, meeting_format_service
from apps.session.services.insight_service import oparl_id_base, oparl_system_url
from hub.api import changes, kommparl, snapshot
from hub.api.http import endpoint, error_response, json_response
from hub.api.serialization import Gone, MergedEntries, TimeFilters, list_response, single_page
from hub.ris.canonical import with_limited_text
from hub.ris.mapping.session import EMBEDDINGS as SESSION_EMBEDDINGS
from hub.ris.mapping.session import SessionMapping, SessionSource


class TenantNotFoundError(Exception):
    """Mandant existiert nicht, ist inaktiv oder hat die Schnittstelle nicht freigeschaltet (JSON-404)."""


# Zeitfilter -> Vergleich auf den Session-Zeitstempeln created_at/updated_at
FILTER_LOOKUPS = {
    "created_since": "created_at__gte",
    "created_until": "created_at__lte",
    "modified_since": "updated_at__gte",
    "modified_until": "updated_at__lte",
}

# Dieselben Filter auf den Einträgen für Gelöschtes (deleted_at entspricht modified)
TOMBSTONE_LOOKUPS = {
    "created_since": "object_created_at__gte",
    "created_until": "object_created_at__lte",
    "modified_since": "deleted_at__gte",
    "modified_until": "deleted_at__lte",
}


def _results_protocol(meeting):
    """
    Öffentliche Fassung der Niederschrift (Issue #318): nur veröffentlicht, nur öffentliche Sitzung,
    nur die öffentliche Datei an genau dieser Sitzung.
    """
    try:
        protocol = meeting.protocol
    except ObjectDoesNotExist:
        return None
    if protocol is None or protocol.status != "published" or not meeting.is_public:
        return None
    file_obj = protocol.public_file
    if file_obj is None or not file_obj.is_public or file_obj.meeting_id != meeting.pk:
        return None
    return file_obj


def _implementation_public(item):
    """
    Umsetzungsstand eines Beschlusses öffentlich (Issue #525)? Dieselbe Regel wie die Beschlussseiten im Bürgerportal
    und die Ereignisse an die Drehscheibe: Freigabe der Verwaltung am Mandanten und am Beschluss, angenommen, nicht
    abgesetzt, öffentlicher TOP einer öffentlichen Sitzung, Mandant aktiv veröffentlicht.
    """
    from insight_core.services import decision_tracking

    return decision_tracking.is_publicly_visible(item)


#: Was die Abbildung aus Session braucht (die Drehscheibe importiert das Fachmodul nicht)
SOURCE = SessionSource(
    is_published=pub._is_published,
    download_name=file_service.download_name,
    mime_type=file_service.mime_type_for_name,
    # Ohne Prüfungen: Die Ausgabe nennt das Format, nicht die Hinweise für die Sitzungsvorbereitung
    meeting_format=lambda meeting: meeting_format_service.describe(meeting, checks=False),
    results_protocol=_results_protocol,
    implementation_public=_implementation_public,
)


def _mapping(tenant):
    """
    Abbildung für einen Mandanten. Basis aller IDs ist die öffentliche Adresse der Installation
    (``SITE_URL``), nicht der Host der Anfrage. Die kanonischen Kennungen, aus denen RIS-Bestand und
    Änderungsfeed ihre Objekt-Kennungen beziehen, bilden sich aus denselben Adressen auf der festgeschriebenen
    Basis der Installation (Issue #733, ADR docs/adr/20260929-kanonisches-modell.md); die Basis liest die
    Abbildung erst, wenn sie Kennungen braucht (Änderungsfeed, Snapshot).
    """
    from apps.session import hub_events
    from apps.session.api import nichtoeffentlich

    # Profil Nichtöffentliches (#565): nur wenn angeboten, nennt das System das Profil und die nichtöffentliche Ausgabe
    nonpublic = nichtoeffentlich.enabled()
    # Session meldet ihre Änderungen selbst (``SESSION_EVENTS``): Dann ändert sich ``modified`` nicht mit Änderungen,
    # die nicht öffentlich sind (Issue #1229). Die Profile nennt die Ausgabe nur im aktiven Betrieb; im Schattenbetrieb
    # bleibt eine Änderung bestehen, auch wenn ihr Ereignis scheitert
    events = hub_events.enabled(tenant)
    aktiv = hub_events.mode(tenant) == hub_events.AKTIV
    return SessionMapping(
        tenant,
        oparl_system_url(tenant),
        SOURCE,
        changes=changes.enabled(),
        id_base=partial(oparl_id_base, tenant),
        conforms_to=kommparl.conforms_to(
            feed_offered=changes.enabled() and aktiv, submission_offered=provider_enabled(), nonpublic=nonpublic
        ),
        public_modified=events,
        # Profil Einreichung (Issue #1228): nur mit eingeschaltetem OpenID-Connect-Anbieter, nur in dieser Ausgabe
        submission=provider_enabled(),
        nonpublic_system=nichtoeffentlich.system_url(tenant) if nonpublic else None,
    )


# =============================================================================
# Querysets je Objekttyp (mit Prefetch gegen N+1)
# =============================================================================


def _public_files_qs():
    # Eingebettete Dateien ohne Text: Er steht nur am Objekt-Endpunkt
    return (
        SessionFile.objects.filter(is_public=True)
        .select_related("paper", "meeting", "agenda_item__meeting")
        .defer("text_content")
    )


def _prepare_meetings(qs, tenant):
    # tenant__state_profile: Sitzungsformat (Erweiterung der Abbildung) ohne Abfrage je Sitzung
    # protocol__approval_meeting: Genehmigung der Niederschrift (Issue #525) ohne Abfrage je Sitzung
    # Die Niederschrift ist eingebettet und kommt ohne Text (er steht nur am Objekt-Endpunkt)
    return (
        qs.select_related("protocol__public_file__meeting", "protocol__approval_meeting", "tenant__state_profile")
        .defer("protocol__public_file__text_content")
        .prefetch_related(
            "joint_organizations",
            Prefetch(
                "agenda_items",
                queryset=pub.visible_agenda_items(tenant)
                .select_related("consultation__paper")
                .order_by("order", "number"),
            ),
            Prefetch("agenda_items__files", queryset=_public_files_qs()),
            "agenda_items__votes__person",
            Prefetch("files", queryset=_public_files_qs()),
        )
    )


def _prepare_papers(qs, tenant):
    return qs.prefetch_related(
        Prefetch("files", queryset=_public_files_qs()),
        Prefetch(
            "consultations",
            queryset=SessionConsultation.objects.select_related("meeting", "agenda_item__meeting"),
        ),
    )


def _prepare_persons(qs, tenant):
    return qs.prefetch_related("memberships")


def _prepare_organizations(qs, tenant):
    return qs.prefetch_related("memberships")


def _prepare_agenda_items(qs, tenant):
    # meeting__tenant: Freigabe des Umsetzungsstands (Issue #525) ohne Abfrage je TOP
    return qs.select_related("meeting__tenant", "consultation__paper").prefetch_related(
        Prefetch("files", queryset=_public_files_qs()),
        "votes__person",
    )


def _prepare_consultations(qs, tenant):
    return qs.select_related("paper", "meeting", "agenda_item__meeting")


def _prepare_files(qs, tenant):
    return qs.select_related("paper", "meeting", "agenda_item__meeting")


def _prepare_file_list(qs, tenant):
    # Die Liste gibt den Text nicht aus (nur der Objekt-Endpunkt)
    return _prepare_files(qs, tenant).defer("text_content")


def _prepare_file_object(qs, tenant):
    # Objekt-Endpunkt: Text höchstens bis zur Obergrenze, gekürzt in der Datenbank
    return with_limited_text(_prepare_files(qs, tenant))


# Segment -> (Queryset-Funktion, prepare, Abbildung, Objekttyp)
LIST_SPECS = {
    "organizations": (pub.visible_organizations, _prepare_organizations, SessionMapping.organization, "organization"),
    "people": (pub.visible_persons, _prepare_persons, SessionMapping.person, "person"),
    "memberships": (pub.visible_memberships, None, SessionMapping.membership, "membership"),
    "meetings": (pub.visible_meetings, _prepare_meetings, SessionMapping.meeting, "meeting"),
    "agendaitems": (pub.visible_agenda_items, _prepare_agenda_items, SessionMapping.agenda_item, "agendaitem"),
    "papers": (pub.visible_papers, _prepare_papers, SessionMapping.paper, "paper"),
    "consultations": (pub.visible_consultations, _prepare_consultations, SessionMapping.consultation, "consultation"),
    "files": (pub.visible_files, _prepare_file_list, SessionMapping.file, "file"),
    "legislativeterms": (pub.visible_legislative_terms, None, SessionMapping.legislative_term, "legislativeterm"),
}

# Objekttyp -> (Queryset-Funktion, prepare, Abbildung)
OBJECT_SPECS = {
    "organization": (pub.visible_organizations, _prepare_organizations, SessionMapping.organization),
    "person": (pub.visible_persons, _prepare_persons, SessionMapping.person),
    "membership": (pub.visible_memberships, None, SessionMapping.membership),
    "meeting": (pub.visible_meetings, _prepare_meetings, SessionMapping.meeting),
    "agendaitem": (pub.visible_agenda_items, _prepare_agenda_items, SessionMapping.agenda_item),
    "paper": (pub.visible_papers, _prepare_papers, SessionMapping.paper),
    "consultation": (pub.visible_consultations, _prepare_consultations, SessionMapping.consultation),
    # Der erkannte Text nur am Objekt-Endpunkt, nicht in Listen und Einbettungen
    "file": (pub.visible_files, _prepare_file_object, SessionMapping.file_with_text),
    "legislativeterm": (pub.visible_legislative_terms, None, SessionMapping.legislative_term),
}


def _get_tenant(tenant_slug):
    # Nicht freigeschaltet (Issue #319): nach außen wie ein unbekannter Mandant, ohne Hinweis auf die Existenz
    tenant = SessionTenant.objects.filter(slug=tenant_slug, is_active=True, oparl_public_since__isnull=False).first()
    if tenant is None:
        raise TenantNotFoundError(tenant_slug)
    return tenant


def session_oparl_endpoint(view):
    """``hub.api.http.endpoint`` + JSON-404 für unbekannte Mandanten."""

    def wrapper(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except TenantNotFoundError:
            return error_response(404, "Mandant nicht gefunden.")

    wrapper.__name__ = view.__name__
    wrapper.__doc__ = view.__doc__
    return endpoint(wrapper)


# =============================================================================
# Externe Listen (Gelöschtes nur in der inkrementellen Liste)
# =============================================================================


def _tombstone(mapping, entry):
    """Gekürztes Objekt für gelöschte/entöffentlichte Einträge (OParl 1.1 §2.8)."""
    return mapping.tombstone(entry.oparl_type, entry.object_id, entry.object_created_at, entry.deleted_at)


def _list_response(mapping, request, base_url, queryset, serializer, kind):
    """
    Externe Liste über ``hub.api.serialization`` ausgeben.

    Tombstones erscheinen NUR in Listen mit ``modified_since``-Filter —
    inkrementelle Clients bekommen Löschungen mit, Voll-Listen bleiben
    frei von Grabsteinen.
    """
    filters = TimeFilters.from_request(request)
    entries = filters.apply(queryset, FILTER_LOOKUPS).order_by("updated_at", "id")
    if filters.incremental:
        # Inkrementelle Abfrage: Objekte + Tombstones nach modified sortiert
        tombstones = SessionOParlTombstone.objects.filter(tenant=mapping.tenant, oparl_type=kind)
        entries = MergedEntries(entries, filters.apply(tombstones, TOMBSTONE_LOOKUPS))

    def render(page):
        return [
            _tombstone(mapping, entry.record) if isinstance(entry, Gone) else serializer(mapping, entry)
            for entry in page
        ]

    return list_response(request, base_url, entries, filters, render)


# =============================================================================
# Endpunkte
# =============================================================================


@session_oparl_endpoint
def system_view(request, tenant_slug):
    tenant = _get_tenant(tenant_slug)
    return json_response(_mapping(tenant).system())


@session_oparl_endpoint
def bodies_view(request, tenant_slug):
    mapping = _mapping(_get_tenant(tenant_slug))
    return json_response(single_page(mapping.uris.bodies(), [mapping.body()]))


@session_oparl_endpoint
def body_view(request, tenant_slug):
    tenant = _get_tenant(tenant_slug)
    return json_response(_mapping(tenant).body())


@session_oparl_endpoint
def list_view(request, tenant_slug, segment):
    tenant = _get_tenant(tenant_slug)
    spec = LIST_SPECS.get(segment.lower())
    if spec is None:
        return error_response(404, f"Unbekannte Liste '{segment}'. Verfügbar: {', '.join(sorted(LIST_SPECS))}.")
    qs_fn, prepare, serializer, kind = spec
    mapping = _mapping(tenant)
    queryset = qs_fn(tenant)
    if prepare:
        queryset = prepare(queryset, tenant)
    return _list_response(mapping, request, mapping.uris.list(segment.lower()), queryset, serializer, kind)


@session_oparl_endpoint
def object_view(request, tenant_slug, kind, pk):
    tenant = _get_tenant(tenant_slug)
    kind = kind.lower()
    mapping = _mapping(tenant)
    if kind == "location":
        return _location_response(mapping, pk)
    spec = OBJECT_SPECS.get(kind)
    if spec is None:
        kinds = ", ".join(sorted([*OBJECT_SPECS, "location"]))
        return error_response(404, f"Unbekannter Objekttyp '{kind}'. Verfügbar: {kinds}.")
    qs_fn, prepare, serializer = spec
    queryset = qs_fn(tenant)
    if prepare:
        queryset = prepare(queryset, tenant)
    obj = queryset.filter(pk=pk).first()
    if obj is not None:
        return json_response(serializer(mapping, obj))
    # OParl 1.1 §2.8: einmal veröffentlichte, dann gelöschte/entöffentlichte
    # Objekte bleiben als Tombstone (HTTP 200) abrufbar. NÖ-Objekte, die nie
    # veröffentlicht waren, liefern 404 — sie existieren nach außen nicht.
    tombstone = SessionOParlTombstone.objects.filter(tenant=tenant, oparl_type=kind, object_id=pk).first()
    if tombstone is not None:
        return json_response(_tombstone(mapping, tombstone))
    return error_response(404, f"{mapping.uris.obj(kind, pk)} nicht gefunden.")


def _location_response(mapping, pk):
    """
    Sitzungsort unter der Kennung seiner Sitzung (``SessionMapping.location``).

    Nur für öffentliche Sitzungen. Hat die Sitzung keine Ortsangabe (mehr) oder ist sie gelöscht bzw.
    nicht mehr öffentlich, bleibt die Adresse als gekürztes Objekt mit ``"deleted": true`` abrufbar
    (OParl 1.1 §2.8) – ohne Inhalte. Sitzungen, die nie öffentlich waren, ergeben 404.
    """
    meeting = pub.visible_meetings(mapping.tenant).filter(pk=pk).first()
    if meeting is not None:
        gone = mapping.tombstone("location", pk, meeting.created_at, mapping.modified_at(meeting))
        # Nur Termin einer nichtöffentlichen Sitzung (Issue #757): kein Ort
        return json_response((mapping.location(meeting) if meeting.is_public else None) or gone)
    tombstone = SessionOParlTombstone.objects.filter(tenant=mapping.tenant, oparl_type="meeting", object_id=pk).first()
    if tombstone is not None:
        return json_response(mapping.tombstone("location", pk, tombstone.object_created_at, tombstone.deleted_at))
    return error_response(404, f"{mapping.uris.obj('location', pk)} nicht gefunden.")


# =============================================================================
# Änderungsfeed
# =============================================================================

#: So viele Kennungen liest die Suche nach Adressen je Schritt
_ADDRESS_CHUNK = 2000


def _candidates(tenant, kind):
    """
    Kennungen öffentlicher und ehemals öffentlicher Objekte eines Typs, jüngste zuerst, mit „öffentlich“.

    Eine Funktion, keine Methode von ``_FeedIndex``: Die Suche hält eine offene Abfrage (unter PostgreSQL ein
    serverseitiger Cursor). Hielte der Generator den Index, entstünde ein Kreis (Index -> Suche -> Index), den erst
    die Speicherbereinigung auflöst, irgendwann später und womöglich in einer anderen Transaktion. Das Schließen des
    Cursors bräche dann die Transaktion ab. Ohne Kreis endet die Suche mit der Anfrage.
    """
    # Der Ort gehört zur Sitzung und trägt deren Kennung
    source = "meeting" if kind == "location" else kind
    spec = OBJECT_SPECS.get(source)
    if spec is None:
        return
    visible = spec[0](tenant).order_by("-updated_at").values_list("pk", flat=True)
    for pk in visible.iterator(_ADDRESS_CHUNK):
        yield pk, True
    tombstones = SessionOParlTombstone.objects.filter(tenant=tenant, oparl_type=source)
    for pk in tombstones.order_by("-deleted_at").values_list("object_id", flat=True).iterator(_ADDRESS_CHUNK):
        yield pk, False


class _FeedIndex:
    """
    Adressen und Einbettungen der Objekte eines Mandanten für den Änderungsfeed (``hub.api.changes.Feed``).

    Ereignisse nennen die kanonische Kennung eines Objekts: ``uuid5`` über seine Adresse in dieser
    Schnittstelle auf der festgeschriebenen Basis der Installation (``SessionUris.canonical_id``, ADR
    docs/adr/20260929-kanonisches-modell.md). Die Adresse enthält die Kennung des
    Session-Objekts und lässt sich aus der kanonischen Kennung nicht zurückrechnen. Gesucht wird deshalb
    unter den Objekten, die öffentlich sind (``visible_*``) oder es waren (``SessionOParlTombstone``) –
    zuletzt Geändertes zuerst, denn davon handeln die jüngsten Ereignisse.

    Was nie öffentlich war, hat hier keine Adresse und bekommt im Feed keinen Eintrag, auch wenn ein
    Ereignis es fälschlich als öffentlich meldet.

    Eine Anfrage fragt mehrmals (je gelesenem Abschnitt des Journals). Die Suche setzt deshalb dort fort,
    wo sie zuletzt aufgehört hat, und merkt sich die gesehenen Kennungen: Jeder Typ wird je Anfrage
    höchstens einmal durchlaufen, auch wenn Kennungen unauffindbar sind.

    Für die einbettenden Objekte (Issue #1229):

    - ``current``: nur Objekte, die die Schnittstelle derzeit ausliefert (``visible_*``, ohne Einträge für
      Gelöschtes),
    - ``related``: der Sitzungsort einer öffentlichen Sitzung (trägt ihre Kennung und ändert sich mit ihr), die
      Sitzung eines Orts und das einbettende Objekt eines Tagesordnungspunkts, einer Beratung, Datei oder
      Mitgliedschaft, solange es die Zeile gibt. Für gelöschte Zeilen nennt es die Rücknahme selbst
      (``ris.object.depublished``, Felder ``meeting``, ``paper``, ``agenda_item``).
    """

    def __init__(self, mapping):
        self.mapping = mapping
        self.tenant = mapping.tenant
        # je Typ: gesehene kanonische Kennungen -> Kennung des Session-Objekts, davon die öffentlichen, die offene Suche
        self._known = {}
        self._public = {}
        self._searches = {}

    def _find(self, kind, ids):
        """Kanonische Kennung -> Kennung des Session-Objekts, für die Kennungen, die es gibt (oder gab)."""
        wanted = set(ids)
        known = self._known.setdefault(kind, {})
        public = self._public.setdefault(kind, set())
        found = {key: known[key] for key in wanted if key in known}
        wanted -= found.keys()
        if not wanted:
            return found
        search = self._searches.get(kind)
        if search is None:
            search = self._searches[kind] = _candidates(self.tenant, kind)
        for pk, visible in search:
            key = self.mapping.uris.canonical_id(self.mapping.uris.obj(kind, pk))
            if key not in known:
                # Öffentliche Objekte kommen zuerst: Steht eine Kennung dort, gilt sie als öffentlich
                known[key] = pk
                if visible:
                    public.add(key)
            if key in wanted:
                found[key] = known[key]
                wanted.discard(key)
                if not wanted:
                    break
        return found

    def _body(self, ids):
        url = self.mapping.uris.body()
        key = self.mapping.uris.canonical_id(url)
        return {key: url} if key in set(ids) else {}

    def addresses(self, kind, ids):
        """Adressen der Objekte, die öffentlich sind oder es waren (``Feed.addresses``)."""
        if kind == "body":
            return self._body(ids)
        return {key: self.mapping.uris.obj(kind, pk) for key, pk in self._find(kind, ids).items()}

    def current(self, kind, ids):
        """Adressen der Objekte, die die Schnittstelle derzeit ausliefert (``Feed.current``)."""
        if kind == "body":
            return self._body(ids)
        found = self._find(kind, ids)
        public = self._public.get(kind, set())
        return {key: self.mapping.uris.obj(kind, pk) for key, pk in found.items() if key in public}

    def _ref(self, kind, pk):
        return self.mapping.uris.canonical_id(self.mapping.uris.obj(kind, pk))

    def related(self, kind, ids):
        """Mitgeänderte und einbettende Objekte, die die Ereignisse nicht nennen (``Feed.related``)."""
        found = self._find(kind, ids) if kind in _RELATED_KINDS else {}
        if not found:
            return {}
        by_pk = {pk: key for key, pk in found.items()}
        result = {}
        if kind == "meeting":
            # Der Sitzungsort einer öffentlichen Sitzung trägt ihre Kennung und ändert sich mit ihr. Entfällt er,
            # meldet Session seine Rücknahme selbst (``ris.object.depublished``)
            meetings = pub.visible_meetings(self.tenant).filter(pk__in=list(by_pk), is_public=True)
            for meeting in meetings:
                if self.mapping.location(meeting) is not None:
                    link = changes.Link("location", self._ref("location", meeting.pk), shared=True)
                    result[by_pk[meeting.pk]] = [link]
        elif kind == "location":
            for key, pk in found.items():
                result[key] = [changes.Link("meeting", self._ref("meeting", pk))]
        else:
            model, references = _EMBEDDED_IN[kind]
            fields = [name for name, _ in references]
            for pk, *parents in model.objects.filter(pk__in=list(by_pk)).values_list("pk", *fields):
                result[by_pk[pk]] = [
                    changes.Link(parent_kind, self._ref(parent_kind, parent))
                    for (_, parent_kind), parent in zip(references, parents, strict=True)
                    if parent is not None
                ]
        return result


#: Eingebettete Typen -> (Modell, (Fremdschlüssel, Typ des einbettenden Objekts) …) in Session
_EMBEDDED_IN = {
    "agendaitem": (SessionAgendaItem, (("meeting_id", "meeting"),)),
    "consultation": (SessionConsultation, (("paper_id", "paper"),)),
    "file": (SessionFile, (("paper_id", "paper"), ("meeting_id", "meeting"), ("agenda_item_id", "agendaitem"))),
    "membership": (SessionOrganizationMembership, (("person_id", "person"),)),
}
_RELATED_KINDS = frozenset({"meeting", "location", *_EMBEDDED_IN})


def _addresses(mapping):
    """Adressen der Objekte eines Mandanten für den Änderungsfeed (``_FeedIndex.addresses``)."""
    return _FeedIndex(mapping).addresses


def feed_addresses(tenant: SessionTenant) -> changes.Addresses:
    """
    Adressen der Objekte eines Mandanten zu ihren kanonischen Kennungen, wie der Änderungsfeed sie nennt: nur Objekte,
    die öffentlich sind oder waren (``_FeedIndex.addresses``). Für den Ereignisfeed der Dienste (Issue #1592).
    """
    return _FeedIndex(_mapping(tenant)).addresses


def _feed(tenant_slug, *, profile=False):
    """
    Feed des Mandanten samt Abbildung, mit den Adressen nach den Profilen von kommParl (``profile``) oder der
    älteren Form; ausgeschaltet gibt es die Adressen nicht.
    """
    if not changes.enabled():
        raise Http404("Diese Adresse gibt es nicht.")
    mapping = _mapping(_get_tenant(tenant_slug))
    uris = mapping.uris
    index = _FeedIndex(mapping)
    feed = changes.Feed(
        # Kommune im Journal: die kanonische Kennung des Body dieser Schnittstelle
        body_id=uris.canonical_id(uris.body()),
        url=uris.kommparl_changes() if profile else uris.changes(),
        snapshot_url=uris.kommparl_snapshot() if profile else uris.snapshot(),
        addresses=index.addresses,
        # Einbettungen der Abbildung (nur nach dem Profil genutzt, Issue #1229)
        embeds=SESSION_EMBEDDINGS,
        related=index.related,
        current=index.current,
    )
    return mapping, feed


@session_oparl_endpoint
def changes_view(request, tenant_slug):
    """Änderungsfeed des Mandanten in der älteren Form (``mandari:changes``, abgekündigt)."""
    mapping, feed = _feed(tenant_slug)
    return changes.deprecated(changes.changes_response(request, feed), mapping.uris.kommparl_changes())


@session_oparl_endpoint
def kommparl_changes_view(request, tenant_slug):
    """Änderungsfeed des Mandanten nach dem Profil von kommParl (``kommparl:changes``, ``hub.api.changes``)."""
    _, feed = _feed(tenant_slug, profile=True)
    return changes.kommparl_changes_response(request, feed)


#: Objektarten des Snapshots: die Listen, deren Objekte alle übrigen einbetten (Mitgliedschaften in
#: Personen, Tagesordnungspunkte und Anlagen in Sitzungen, Beratungen und Anlagen in Vorlagen)
SNAPSHOT_SEGMENTS = ("organizations", "people", "meetings", "papers")


def _section(mapping, segment):
    """Objektart des Snapshots: die Objekte einer externen Liste, wie die Liste sie ausgibt."""
    qs_fn, prepare, serializer, _ = LIST_SPECS[segment]
    queryset = qs_fn(mapping.tenant)
    if prepare:
        queryset = prepare(queryset, mapping.tenant)
    return snapshot.Section(queryset=queryset, render=lambda page: [serializer(mapping, obj) for obj in page])


def _locations(mapping):
    """Sitzungsorte öffentlicher Sitzungen: Sie gehören zur Sitzung und tragen deren Kennung."""
    meetings = pub.visible_meetings(mapping.tenant).filter(is_public=True)
    return snapshot.Section(
        queryset=meetings,
        render=lambda page: [data for meeting in page if (data := mapping.location(meeting)) is not None],
    )


@session_oparl_endpoint
def snapshot_view(request, tenant_slug):
    """
    Snapshot des Mandanten in der älteren Form (``mandari:snapshot``, abgekündigt): dieselben Objekte wie die
    Listen, deren Objekte alle übrigen einbetten.
    """
    mapping, feed = _feed(tenant_slug)
    sections = [_section(mapping, segment) for segment in SNAPSHOT_SEGMENTS]
    response = snapshot.snapshot_response(request, snapshot.Snapshot(feed, mapping.body, sections))
    return changes.deprecated(response, mapping.uris.kommparl_snapshot())


@session_oparl_endpoint
def kommparl_snapshot_view(request, tenant_slug):
    """
    Snapshot des Mandanten nach dem Profil von kommParl (``kommparl:snapshot``, ``hub.api.snapshot``): der Body und
    jedes öffentliche Objekt in einer eigenen Zeile – die Objekte aller externen Listen und die Sitzungsorte.
    """
    mapping, feed = _feed(tenant_slug, profile=True)
    sections = [*(_section(mapping, segment) for segment in LIST_SPECS), _locations(mapping)]
    return snapshot.kommparl_snapshot_response(request, snapshot.Snapshot(feed, mapping.body, sections))


@session_oparl_endpoint
def file_download_view(request, tenant_slug, pk):
    """Anonymer Datei-Abruf — ausschließlich öffentlich sichtbare Anlagen."""
    tenant = _get_tenant(tenant_slug)
    file_obj = pub.visible_files(tenant).filter(pk=pk).first()
    if file_obj is None or not file_obj.file:
        return error_response(404, "Datei nicht gefunden.")
    try:
        handle = file_obj.file.open("rb")
    except (OSError, ValueError):  # fehlt im Speicher oder nicht lesbar (verschlüsselt, Issue #1695)
        return error_response(404, "Datei nicht gefunden.")
    # Im Browser nur PDF und Rasterbilder; HTML, SVG und alles andere als Download (file_service)
    response = file_service.file_response(
        handle,
        file_service.download_name(file_obj),
        inline="download" not in request.GET,
    )
    response["Access-Control-Allow-Origin"] = "*"
    return response
