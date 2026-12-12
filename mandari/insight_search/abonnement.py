# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``suchindex``: pflegt den Suchindex aus den Ereignissen der Datendrehscheibe (Issue #526).

Bis zum Umschalten schreiben drei Wege den Suchindex: Django-Signale, der Ingestor und
``reindex_elasticsearch``. Danach schreibt ihn nur dieses Abonnement (``docs/adr/20260929-ereignistechnik-postgres.md``,
Punkt 7, Issue #527). Vorher läuft es im **Schattenbetrieb** und schreibt einen Schattenindex
(``schatten-papers`` …, ``insight_search.indices``) mit derselben Abbildung; der Vergleich mit dem Live-Index
zeigt, ob die Ereignisse alles abdecken (``manage.py suchindex_schatten vergleichen``).

**Schalter** ``SEARCH_INDEX_SUBSCRIPTION`` (``insight_search.subscribers``):

- ``aus`` (Standard) registriert nichts; die alten Wege schreiben den Live-Index.
- ``schatten`` schreibt nur den Schattenindex, auch wenn das Abonnement in der Datenbank auf ``aktiv`` steht;
  die alten Wege schreiben weiter den Live-Index.
- ``aktiv`` schreibt den Live-Index und schaltet die alten Wege ab: Die Signale (``insight_core.signals``) und der
  Ingestor (``ingestor/src/config.py``, ``elasticsearch_writes_enabled``) schreiben nicht mehr,
  ``reindex_elasticsearch`` baut über ``vollbau`` mit der Folgenummer als Version. Steht das Abonnement in der
  Datenbank noch auf ``schatten``, pflegte den Live-Index niemand: Die Zustellung hält dann an
  (``TargetUnavailableError``, Rückstand wächst) und holt die Ereignisse nach, sobald es auf ``aktiv`` steht.

**Ablauf je Batch:**

1. Aus den Ereignissen die betroffenen Dokumente bestimmen (``affected``): Sitzung, Vorgang, Datei,
   Person, Gremium über ``aggregate_type``. Dazu die abhängigen Dokumente (Issue #821):

   - Datei oder Beratung → ihr Vorgang (Textvorschau, Dateinamen, Gremien), wie heute die Signale; bei einer
     Datei auch die übrigen Dateien des Vorgangs laut Bestand (Angaben zu Privatpersonen in einem Dokument nehmen
     allen den Volltext, Issue #1560), auch wenn das Ereignis den Vorgang nicht nennt (Texterkennung,
     Löschabgleich: ``ris.file.changed`` mit ``enriched`` in der Transaktion der Sperre, Issue #527);
   - Vorgang bzw. Sitzung → die Dateien, die direkt an ihm bzw. ihr hängen (Name und Aktenzeichen des
     Vorgangs, Name und Datum der Sitzung);
   - **Dateikontext** (``meeting_name``, ``meeting_date``, ``organization_names``, ``agenda_number``):
     Sitzung, Tagesordnungspunkt und Beratung → die Dateien der Vorgänge, die dort beraten werden. Nur
     wenn sich ein Feld ändert, das in den Kontext eingeht (``_CONTEXT_FIELDS``), das Objekt neu ist,
     gelöscht oder zurückgenommen wird: Eine Ratssitzung berät Dutzende Vorgänge mit je mehreren
     Dateien, und jede Datei trägt ihren ganzen Text;
   - **Orte einer Vorlage** (``ris.paper.located``, intern): nur mit der Abbildung 3 ihr eigenes Dokument (Feld
     ``orte``, Stadtteile über Flächen, Issue #940), nicht ihre Dateien;
   - **Gremium:** neu erkannt → die Vorgänge, deren Beratungen es nennen; umbenannt → zusätzlich seine
     Sitzungen mit deren Dateien und den Dateien der dort beratenen Vorgänge. Ein umbenanntes großes
     Gremium betrifft Tausende Dokumente; das ist selten und läuft in Abschnitten.

   **Sichtbarkeit:** Ein Ereignis ist nur Auslöser; jedes Dokument entsteht aus dem RIS-Bestand mit
   derselben Auswahl wie ``reindex_elasticsearch``, nie aus der Nutzlast. Ausgewertet werden öffentliche
   Ereignisse und je Typ die Klassen aus ``_VISIBILITY_BY_TYPE``: die Texterkennung (``intern``, eine
   Anreicherung ohne Inhalt) und Tagesordnungspunkte (auch ``nichtoeffentlich``: Die Quelle
   veröffentlicht einen nichtöffentlichen Punkt mit Nummer, und das Portal zeigt ihn so; sein Ereignis
   betrifft nur den Kontext von Dateien, nie ein eigenes Dokument). Im Schattenbetrieb nur die
   gewählten Kommunen (``SEARCH_INDEX_SHADOW_BODIES``).
2. Jedes Dokument aus dem **aktuellen** Bestand bauen (``insight_core.services.search_projection``,
   Dokumentbauer wie ``reindex_elasticsearch``). Gehört das Objekt nicht (mehr) in den Index, wird
   sein Dokument gelöscht. Dateien lösen ihren Kontext je Block gemeinsam auf (wenige Abfragen je
   Block statt drei bis fünf je Datei).
3. Schreiben mit **externer Version gleich Folgenummer** (``version_type=external``): Ein älterer
   Stand verliert gegen einen neueren (Konflikt 409, gezählt als ``stale``). Wiederholte oder
   nachgespielte Ereignisse schaden deshalb nicht (Zustellung mindestens einmal, Idempotenz hier). Der Vollbau
   schreibt mit ``external_gte``: Er liest den Bestand erst nach seiner Folgenummer und darf ein Dokument derselben
   Version deshalb ersetzen (sonst bliebe nach einem Vollbau ohne neuere Ereignisse jedes Dokument alt).

**Abbildung** (Issue #940): Je Batch fragt der Handler, welche Abbildung hinter den Namen der Live-Indizes liegt
(``indices.belegung``), und baut die Dokumente dafür (``search_projection.iter_documents``, Felder der Abbildung 3 nur
dort). Mit der Abbildung 3 (bei ``papers`` oder ``files``) betreffen auch das Ergebnis eines Tagesordnungspunkts sowie
Absage und Beginn einer Sitzung die Vorgänge, die dort beraten werden, und deren Dateien (Feld ``stand``). Ein Dokument mit ``oeffentlich: false`` schreibt er nie, er löscht es.
``nachholen`` stellt Ereignisse eines Bereichs von Folgenummern noch einmal in bestimmte Indizes zu (Neuaufbau einer
neuen Abbildung, ``insight_search.umbau``).

**Fehler:** Ist Elasticsearch nicht erreichbar oder überlastet (Verbindung, 429, 5xx, Schreibsperre des Index etwa
während der Umstellung), meldet der Handler ``TargetUnavailableError``; die Zustellung wartet und stellt denselben
Batch erneut zu, nichts wird geparkt. Lehnt Elasticsearch einzelne Dokumente ab (z. B. Feldtyp), wirft er
``DocumentsRejectedError``; die Zustellung parkt dann nur die betroffenen Ereignisse.

**Speicher:** Der Schattenbetrieb lässt sich auf Kommunen begrenzen und hat eine ungefähre
Obergrenze an Dokumenten (``SEARCH_INDEX_SHADOW_MAX_DOCS``, Prüfung je Batch): Ist sie erreicht,
werden vorhandene Dokumente weiter aktualisiert und gelöscht, neue nicht mehr angelegt
(``skipped_limit``). Dateitexte werden einzeln gebaut und in Paketen bis 8 MB gesendet.

**Dauer:** Ein Batch kann tausende abhängige Dokumente neu bauen (Gremium umbenannt). Der Handler meldet
deshalb je gesendetem Paket ein Lebenszeichen (``Delivery.alive``); die Zustellung leitet es an den Worker
weiter und verlängert die Lease (Issue #821).

**Kennzahlen:** Rückstand ``mandari_events_lag_seconds{subscription="suchindex"}`` (Zustellung),
Ergebnis je Dokument ``mandari_search_subscription_documents_total{target,result}`` (hier).
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, fields
from typing import Any, Final, NamedTuple

from django.conf import settings
from prometheus_client import Counter

from apps.events import Delivery, TargetUnavailableError
from apps.events.models import Event, Visibility
from apps.events.registry import type_filter
from hub.ris import anreicherung
from insight_core.services.search_projection import (
    context_file_ids,
    files_affecting_siblings,
    iter_all_documents,
    iter_documents,
    meetings_of_organizations,
    papers_consulted_in,
    papers_of_organizations,
    related_file_ids,
    related_paper_ids,
)
from insight_search.indices import (
    ABBILDUNG_ALT,
    ABBILDUNG_NEU,
    INDEXES,
    SHADOW_PREFIX,
    abbildungen,
    ensure_shadow_indices,
    shadow_name,
)

logger = logging.getLogger(__name__)

NAME: Final = "suchindex"
TYPES: Final = (
    "ris.meeting.*",
    "ris.paper.*",
    "ris.file.*",
    "ris.consultation.*",
    "ris.agendaitem.*",
    "ris.organization.*",
    "ris.person.*",
    # Mitgliedschaften entscheiden, ob eine Person im Index steht: nur mit laufendem Amt (Issue #1560)
    "ris.membership.*",
    "ris.object.depublished",
    # Beschlussfassung am Tagesordnungspunkt (mandari Session): ändert den Stand der dort beratenen Vorgänge
    "ris.resolution.adopted",
)
#: Ereignisse je Batch: Ein Batch kann ebenso viele Dateitexte bauen
BATCH: Final = 100
QUEUE: Final = "index"

#: Suchindex je kanonischem Objekttyp (``aggregate_type``)
INDEX_BY_AGGREGATE: Final[Mapping[str, str]] = {
    "Meeting": "meetings",
    "Paper": "papers",
    "Person": "persons",
    "Organization": "organizations",
    "File": "files",
}
#: Objekttypen, deren Änderung das Dokument ihres Vorgangs ändert
_PAPER_DEPENDENTS: Final = ("File", "Consultation")
#: Objekttypen, deren Änderung die Dokumente der Dateien ändert, die an ihnen hängen
_FILE_OWNERS: Final = ("Paper", "Meeting")
#: Ereignistypen, die den Kontext von Dateien ändern können, und je Objekttyp die Felder (Namen wie im
#: Vertrag), die in den Kontext eingehen. Ein Ereignis ohne Feldliste zählt immer.
_CONTEXT_EVENTS: Final = frozenset(
    {"ris.meeting.scheduled", "ris.meeting.changed", "ris.agendaitem.changed", "ris.consultation.changed"}
)
_CONTEXT_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    "Meeting": frozenset({"name", "start", "organization"}),
    # Name: Art der Unterlagen ohne Vorgang am Punkt (``search_arten``, Issue #1906)
    "AgendaItem": frozenset({"number", "name"}),
    "Consultation": frozenset({"meeting", "agendaItem", "agendaitem", "authoritative"}),
}
#: Felder je Objekttyp, die den Stand der dort beratenen Vorgänge ändern (Abbildung 3, Feld ``stand``,
#: ``search_zusatz.stand_aus``): beim Tagesordnungspunkt Ergebnis und Öffentlichkeit, bei der Sitzung die Absage (auch
#: über den Namen, Issue #1441) und der Beginn (welche Beratung die letzte ist)
_STAND_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    "AgendaItem": frozenset({"result", "public"}),
    "Meeting": frozenset({"cancelled", "start", "name"}),
}
#: Session meldet ein neues Ergebnis am Punkt als ``ris.resolution.adopted`` (``changed`` nennt ``result``), nur die
#: Rücknahme auf „offen“ als ``ris.agendaitem.changed``
_STAND_EVENTS: Final = frozenset(
    {"ris.agendaitem.changed", "ris.resolution.adopted", "ris.meeting.scheduled", "ris.meeting.changed"}
)
#: Indizes, deren Dokumente in der Abbildung 3 den Stand tragen (Dateien den ihres Vorgangs)
_MIT_STAND: Final = ("papers", "files")
#: Arten einer Änderung (Feld ``change``), die den Kontext immer betreffen bzw. nie
_CONTEXT_CHANGES: Final = frozenset({"added", "scheduled", "deleted"})
_CONTEXT_NEUTRAL: Final = frozenset({"moved", "withdrawn"})
#: Rücknahme eines Objekts (Löschmarkierung der Quelle, Rücknahme durch Session)
_DEPUBLISHED: Final = "ris.object.depublished"
#: Orte einer Vorlage geändert (``hub.ris.verortung``): betrifft nur das Feld ``orte`` der Vorlage (Abbildung 3)
_PAPER_LOCATED: Final = "ris.paper.located"
#: Sichtbarkeiten je Ereignistyp, die den Suchindex betreffen; alle übrigen Typen nur ``oeffentlich``.
#: Ein Ereignis ist nur Auslöser: Jedes Dokument entsteht aus dem RIS-Bestand mit derselben Auswahl wie
#: ``reindex_elasticsearch``, nie aus der Nutzlast. Die Texterkennung ist laut Vertrag ``intern``
#: (Anreicherung, Nutzlast ohne Inhalt). Einen nichtöffentlichen Tagesordnungspunkt veröffentlicht die
#: Quelle mit Nummer (``public: false``), das Portal zeigt ihn so; sein Ereignis ändert nur den Kontext
#: von Dateien (``agenda_number``), ein eigenes Dokument hat er nicht.
_VISIBILITY_BY_TYPE: Final[Mapping[str, frozenset[str]]] = {
    "ris.file.text_extracted": frozenset({Visibility.OEFFENTLICH.value, Visibility.INTERN.value}),
    # Orte einer Vorlage (Anreicherung, Nutzlast nur die Kennung; Ortsband über Flächen, Issue #940)
    "ris.paper.located": frozenset({Visibility.OEFFENTLICH.value, Visibility.INTERN.value}),
    "ris.agendaitem.changed": frozenset({Visibility.OEFFENTLICH.value, Visibility.NICHTOEFFENTLICH.value}),
}
_PUBLIC: Final = frozenset({Visibility.OEFFENTLICH.value})

#: Höchstens so viele Aktionen bzw. Bytes je Bulk-Anfrage
BULK_ACTIONS: Final = 100
BULK_BYTES: Final = 8 * 1024 * 1024
#: Statuscodes unter 500, bei denen Elasticsearch als Ganzes nicht verfügbar ist (überlastet)
_UNAVAILABLE: Final = frozenset({429})

DOCUMENTS = Counter(
    "mandari_search_subscription_documents_total",
    "Dokumente des Abonnements suchindex je Ziel (schatten, live) und Ergebnis",
    ["target", "result"],
)


class DocumentsRejectedError(Exception):
    """Elasticsearch hat einzelne Dokumente abgelehnt; die Zustellung parkt die betroffenen Ereignisse."""


@dataclass(frozen=True)
class Target:
    """Ein Dokument im Suchindex."""

    index: str
    id: uuid.UUID


class Operation(NamedTuple):
    """Schreiben (``document``) oder Löschen (``None``) eines Dokuments mit externer Version.

    ``version_type``: ``external`` für Ereignisse (gleiche Version verliert), ``external_gte`` für den Vollbau.
    """

    index_name: str
    id: str
    version: int
    document: dict[str, Any] | None
    version_type: str = "external"


@dataclass
class Tally:
    """Ergebnis je Dokument (Kennzahl ``mandari_search_subscription_documents_total``)."""

    indexed: int = 0
    deleted: int = 0
    #: Löschen eines Dokuments, das nicht im Index stand (etwa eine Datei ohne erkannten Text)
    absent: int = 0
    stale: int = 0
    skipped_body: int = 0
    skipped_limit: int = 0
    rejected: int = 0
    unavailable: int = 0

    def as_dict(self) -> dict[str, int]:
        return {feld.name: getattr(self, feld.name) for feld in fields(self)}

    def count_to(self, target: str) -> None:
        for ergebnis, anzahl in self.as_dict().items():
            if anzahl:
                DOCUMENTS.labels(target=target, result=ergebnis).inc(anzahl)


# --- Elasticsearch ------------------------------------------------------------------------------

_client_lock = threading.Lock()
_client: Any = None


def client() -> Any:
    """Elasticsearch-Client des Prozesses (threadsicher, einmal angelegt)."""
    global _client
    with _client_lock:
        if _client is None:
            from elasticsearch import Elasticsearch

            _client = Elasticsearch(settings.ELASTICSEARCH_URL, request_timeout=60)
        return _client


def _unavailable(exc: BaseException) -> bool:
    """Ist das Ziel als Ganzes nicht erreichbar (Verbindung, Zeitüberschreitung, Überlast)?"""
    from elastic_transport import TransportError
    from elasticsearch import ApiError

    if isinstance(exc, TransportError):
        return True
    if isinstance(exc, ApiError):
        status = int(getattr(getattr(exc, "meta", None), "status", 0) or 0)
        return status in _UNAVAILABLE or status >= 500
    return False


def index_name(index: str, *, shadow: bool) -> str:
    return shadow_name(index) if shadow else index


# --- betroffene Dokumente -----------------------------------------------------------------------


def _uuid(wert: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(wert))
    except (TypeError, ValueError, AttributeError):
        return None


def _seq(ereignis: Event) -> int:
    if ereignis.seq is None:  # Zugestellt werden nur nummerierte Ereignisse
        raise ValueError("Ereignis ohne Folgenummer")
    return ereignis.seq


def relevant(ereignis: Event) -> bool:
    """
    Betrifft das Ereignis seiner Sichtbarkeit nach den Suchindex (``_VISIBILITY_BY_TYPE``)? Nicht, wenn es nur Angaben
    einer Vorlage nennt, die mandari selbst ergänzt und die kein Dokument des Index enthält (Zusammenfassung,
    Antragsteller; ``hub.ris.anreicherung``, Issue #1229).
    """
    if str(ereignis.visibility) not in _VISIBILITY_BY_TYPE.get(ereignis.type, _PUBLIC):
        return False
    geaendert = _nutzlast(ereignis).get("changed") if ereignis.type == "ris.paper.changed" else None
    return not (isinstance(geaendert, list) and geaendert and set(geaendert) <= anreicherung.OWN_PAPER_FIELDS)


def _nutzlast(ereignis: Event) -> Mapping[str, Any]:
    return ereignis.payload if isinstance(ereignis.payload, dict) else {}


def changes_context(ereignis: Event) -> bool:
    """
    Ändert das Ereignis den Kontext der Dateien, die über eine Beratung an seinem Objekt hängen?

    Ja bei einer Rücknahme, bei einem neuen oder gelöschten Objekt und wenn ein Feld aus
    ``_CONTEXT_FIELDS`` geändert ist; ohne Feldliste im Zweifel ja. Ein verschobener oder abgesetzter
    Tagesordnungspunkt behält seine Nummer (sonst nennt ``changed`` sie).
    """
    felder = _CONTEXT_FIELDS.get(ereignis.aggregate_type)
    if felder is None:
        return False
    if ereignis.type == _DEPUBLISHED:
        return True
    if ereignis.type not in _CONTEXT_EVENTS:
        return False
    nutzlast = _nutzlast(ereignis)
    if nutzlast.get("change") in _CONTEXT_CHANGES:
        return True
    geaendert = nutzlast.get("changed")
    if isinstance(geaendert, list):
        return bool(felder.intersection(geaendert))
    return nutzlast.get("change") not in _CONTEXT_NEUTRAL


def changes_stand(ereignis: Event) -> bool:
    """
    Ändert das Ereignis den Stand der Vorgänge, die unter einem Tagesordnungspunkt bzw. in einer Sitzung beraten werden
    (Abbildung 3)? Ja bei einer Rücknahme, einem neuen oder gelöschten Objekt und wenn ein Feld aus ``_STAND_FIELDS``
    geändert ist (Ergebnis des Punkts; Absage oder Beginn der Sitzung); ohne Feldliste im Zweifel ja, außer bei einem
    verschobenen Punkt.
    """
    felder = _STAND_FIELDS.get(ereignis.aggregate_type)
    if felder is None:
        return False
    if ereignis.type == _DEPUBLISHED:
        return True
    if ereignis.type not in _STAND_EVENTS:
        return False
    nutzlast = _nutzlast(ereignis)
    if nutzlast.get("change") in _CONTEXT_CHANGES:
        return True
    geaendert = nutzlast.get("changed")
    if isinstance(geaendert, list):
        return bool(felder.intersection(geaendert))
    return nutzlast.get("change") != "moved"


def mit_stand(abbildung: Mapping[str, int]) -> bool:
    """Trägt einer der Zielindizes den Stand (Abbildung 3 bei ``papers`` oder ``files``, je für sich umstellbar)?"""
    return any(abbildung.get(index, ABBILDUNG_ALT) >= ABBILDUNG_NEU for index in _MIT_STAND)


def organization_change(ereignis: Event) -> str | None:
    """
    Änderung eines Gremiums (``ris.organization.changed``): ``neu`` (neu erkannt), ``name`` (umbenannt oder
    unbekannt, was) oder ``None`` (andere Felder, Rücknahme, andere Objekttypen). Die Rücknahme ändert keine
    Namen: Sitzungen und Vorgänge nennen auch ein gelöschtes Gremium weiter.
    """
    if ereignis.aggregate_type != "Organization" or ereignis.type == _DEPUBLISHED:
        return None
    nutzlast = _nutzlast(ereignis)
    if nutzlast.get("change") == "added":
        return "neu"
    geaendert = nutzlast.get("changed")
    return "name" if not isinstance(geaendert, list) or "name" in geaendert else None


def affected(
    events: Iterable[Event], bodies: frozenset[str] | None = None, *, stand: bool = False
) -> tuple[dict[Target, int], int]:
    """Betroffene Dokumente mit der höchsten Folgenummer, die sie betrifft; dazu die Zahl übergangener Ereignisse.

    ``bodies``: nur Ereignisse dieser Kommunen (Kennungen klein geschrieben); ``None`` = alle.
    Welche Sichtbarkeiten zählen, steht je Typ in ``_VISIBILITY_BY_TYPE`` (``relevant``).
    ``stand``: Vorgänge oder Dateien tragen den Stand (Abbildung 3): Ein geändertes Ergebnis eines Tagesordnungspunkts,
    eine abgesagte oder verlegte Sitzung betrifft die dort beratenen Vorgänge und ihre Dateien (``changes_stand``).
    Geänderte Orte einer Vorlage (``ris.paper.located``) betreffen nur ihr eigenes Dokument (Feld ``orte``), ohne
    Abbildung 3 nichts.
    """
    ziele: dict[Target, int] = {}
    uebergangen = 0
    abhaengige: dict[str, dict[uuid.UUID, int]] = {}
    besitzer: dict[str, dict[uuid.UUID, int]] = {}
    kontext: dict[str, dict[uuid.UUID, int]] = {}
    gremien: dict[str, dict[uuid.UUID, int]] = {}
    staende: dict[str, dict[uuid.UUID, int]] = {}

    def merken(ziel: Target, seq: int) -> None:
        if ziele.get(ziel, -1) < seq:
            ziele[ziel] = seq

    def vormerken(je_typ: dict[str, dict[uuid.UUID, int]], art: str, objekt: uuid.UUID, seq: int) -> None:
        objekte = je_typ.setdefault(art, {})
        objekte[objekt] = max(objekte.get(objekt, -1), seq)

    for ereignis in events:
        if not relevant(ereignis):
            continue
        if bodies is not None and (ereignis.body_id is None or str(ereignis.body_id) not in bodies):
            uebergangen += 1
            continue
        seq = _seq(ereignis)
        art, objekt = ereignis.aggregate_type, ereignis.aggregate_id
        if ereignis.type == _PAPER_LOCATED:
            # Stadtteile über Flächen stehen nur im Dokument der Vorlage, nicht in ihren Dateien
            if stand and art == "Paper":
                merken(Target("papers", objekt), seq)
            continue
        index = INDEX_BY_AGGREGATE.get(art)
        if index is not None:
            merken(Target(index, objekt), seq)
        if art == "Membership":
            # Die Person der Mitgliedschaft neu bauen: Mit dem Amt kommt sie in den Index oder fällt heraus
            person = _uuid(_nutzlast(ereignis).get("person"))
            if person is not None:
                merken(Target("persons", person), seq)
        if art in _PAPER_DEPENDENTS:
            vorgang = _uuid(_nutzlast(ereignis).get("paper"))
            if vorgang is not None:
                merken(Target("papers", vorgang), seq)
                if art == "File":
                    # Mit dem Text einer Datei kann der ganze Vorgang Personenbezug bekommen (Issue #1560): Auch
                    # die übrigen Dateien des Vorgangs neu bauen, sonst bliebe ihr Volltext im Index
                    vormerken(besitzer, "Paper", vorgang, seq)
            vormerken(abhaengige, art, objekt, seq)
        if art in _FILE_OWNERS:
            vormerken(besitzer, art, objekt, seq)
        if changes_context(ereignis):
            vormerken(kontext, art, objekt, seq)
        aenderung = organization_change(ereignis)
        if aenderung is not None:
            vormerken(gremien, aenderung, objekt, seq)
        if stand and changes_stand(ereignis):
            vormerken(staende, art, objekt, seq)

    # Gremien: Ein umbenanntes Gremium ändert seine Sitzungen (deren Dokument, ihre Dateien und die
    # Dateien der dort beratenen Vorgänge), ein neues wie ein umbenanntes die Vorgänge, die es nennen
    umbenannt = gremien.get("name", {})
    for sitzung, gremium in meetings_of_organizations(umbenannt):
        merken(Target("meetings", sitzung), umbenannt[gremium])
        vormerken(besitzer, "Meeting", sitzung, umbenannt[gremium])
        vormerken(kontext, "Meeting", sitzung, umbenannt[gremium])
    nennende: dict[uuid.UUID, int] = {}
    for objekte in gremien.values():
        for gremium, seq in objekte.items():
            nennende[gremium] = max(nennende.get(gremium, -1), seq)
    for vorgang, gremium in papers_of_organizations(nennende):
        merken(Target("papers", vorgang), nennende[gremium])
    # Ergebnis eines Tagesordnungspunkts, Absage oder Beginn einer Sitzung (Abbildung 3): der Stand der dort beratenen
    # Vorgänge und ihrer Dateien
    for art, objekte in staende.items():
        for vorgang, objekt in papers_consulted_in(art, objekte):
            merken(Target("papers", vorgang), objekte[objekt])
            vormerken(besitzer, "Paper", vorgang, objekte[objekt])
    # Der Vorgang laut Bestand (die Nutzlast nennt ihn nicht immer, etwa bei einer Rücknahme, bei erkanntem Text oder
    # beim Löschabgleich). Bei einer Datei auch seine übrigen Dateien (Issue #1560, wie oben), aber nur, wenn ihr Text
    # jetzt Angaben zu Privatpersonen nennt oder sie keinen Text mehr trägt (verworfen oder nach Frist gelöscht, Issue
    # #527); ein erkannter Text ohne Angaben ändert die Geschwister nicht
    dateien = abhaengige.get("File", {})
    aendern_geschwister = files_affecting_siblings(dateien) if dateien else set()
    for art, objekte in abhaengige.items():
        for objekt, vorgang in related_paper_ids(art, objekte).items():
            merken(Target("papers", vorgang), objekte[objekt])
            if art == "File" and objekt in aendern_geschwister:
                vormerken(besitzer, "Paper", vorgang, objekte[objekt])
    # Die Dateien eines Vorgangs bzw. einer Sitzung
    for art, objekte in besitzer.items():
        for datei, objekt in related_file_ids(art, objekte).items():
            merken(Target("files", datei), objekte[objekt])
    # Die Dateien, deren Kontext über eine Beratung an einer Sitzung, einem Punkt oder einer Beratung hängt
    for art, objekte in kontext.items():
        for datei, objekt in context_file_ids(art, objekte):
            merken(Target("files", datei), objekte[objekt])
    return ziele, uebergangen


# --- Schreiben ----------------------------------------------------------------------------------


def _aktion(operation: Operation) -> tuple[dict[str, Any], str | None]:
    kopf = {
        "_index": operation.index_name,
        "_id": operation.id,
        "version": operation.version,
        "version_type": operation.version_type,
    }
    if operation.document is None:
        return {"delete": kopf}, None
    return {"index": kopf}, json.dumps(operation.document, ensure_ascii=False, default=str)


def write(es: Any, operations: Iterable[Operation], tally: Tally, alive: Callable[[], None] | None = None) -> None:
    """
    Sendet die Operationen in Paketen (Anzahl und Größe begrenzt) und zählt das Ergebnis je Dokument.

    ``alive`` meldet nach jedem Paket ein Lebenszeichen (``Delivery.alive``): Ein Batch, der viele abhängige
    Dokumente neu baut, dauert sonst länger, als der Worker eine Rolle ohne Lebenszeichen hinnimmt.
    """
    paket: list[Any] = []
    anzahl = groesse = 0
    for operation in operations:
        kopf, quelle = _aktion(operation)
        paket.append(kopf)
        if quelle is not None:
            paket.append(quelle)
            groesse += len(quelle)
        anzahl += 1
        if anzahl >= BULK_ACTIONS or groesse >= BULK_BYTES:
            _senden(es, paket, tally)
            paket, anzahl, groesse = [], 0, 0
            if alive is not None:
                alive()
    if paket:
        _senden(es, paket, tally)


def _gesperrt(info: Mapping[str, Any]) -> bool:
    """Schreibsperre des Index (``index.blocks.write``, etwa während der Umstellung): vorübergehend, nicht abgelehnt."""
    fehler = info.get("error")
    return isinstance(fehler, dict) and fehler.get("type") == "cluster_block_exception"


def _senden(es: Any, paket: list[Any], tally: Tally) -> None:
    antwort = es.bulk(operations=paket)
    for eintrag in antwort["items"]:
        aktion, info = next(iter(eintrag.items()))
        status = int(info.get("status", 0))
        if 200 <= status < 300:
            if aktion == "delete":
                tally.deleted += 1
            else:
                tally.indexed += 1
        elif aktion == "delete" and status == 404:
            tally.absent += 1  # war nicht (mehr) im Index
        elif status == 409:
            tally.stale += 1  # neuerer Stand schon im Index (externe Version)
        elif status in _UNAVAILABLE or status >= 500 or _gesperrt(info):
            tally.unavailable += 1
        else:
            tally.rejected += 1
            fehler = info.get("error") or {}
            # Nur Fehlerart, nie die Meldung: Sie kann Ausschnitte des Dokuments enthalten
            logger.warning(
                "Suchindex: Dokument abgelehnt (%s/%s, Status %s, %s)",
                info.get("_index"),
                info.get("_id"),
                status,
                fehler.get("type") if isinstance(fehler, dict) else "unbekannt",
            )


# --- Vollbau ------------------------------------------------------------------------------------


def vollbau(
    es: Any,
    index: str,
    kommunen: list[uuid.UUID],
    version: int,
    *,
    shadow: bool,
    ziel: str | None = None,
    abbildung: int | None = None,
) -> Tally:
    """
    Baut einen Index für die Kommunen (leer = alle) einmal aus dem Bestand, mit externer Version ``version``.

    ``ziel``: Name des Index, in den geschrieben wird (Neuaufbau ``papers_v3``, ``insight_search.umbau``), sonst der
    Live- bzw. Schattenindex. ``abbildung``: Abbildung des Ziels; ohne Angabe die des Live-Index (``belegung``), im
    Schattenbetrieb die Abbildung 2.

    ``version`` ist die höchste Folgenummer **vor** dem Lesen (``apps.events.dispatch.head_seq``): Danach
    eintreffende Ereignisse gewinnen, ältere verlieren gegen den Vollbau (409, ``stale``). Ein Dokument derselben
    Version ersetzt er (``external_gte``): Es ist nicht neuer als der Bestand, den er danach liest. Das gilt für den
    Schattenindex (``suchindex_schatten aufbauen``) wie für den Live-Index (``reindex_elasticsearch`` mit
    ``SEARCH_INDEX_SUBSCRIPTION=aktiv``). Dokumente, die nicht mehr in den Index gehören, löscht der Vollbau nicht.
    Die Schattenindizes legt der Aufrufer an (``ensure_shadow_indices``).
    """
    tally = Tally()
    name = ziel or index_name(index, shadow=shadow)
    if abbildung is None:
        abbildung = ABBILDUNG_ALT if shadow else abbildungen(es)[index]
    operationen = (
        _veroeffentlicht(name, str(dokument["id"]), version, dokument, "external_gte")
        for dokument in iter_all_documents(index, kommunen, abbildung=abbildung)
    )
    write(es, operationen, tally)
    tally.count_to("schatten" if shadow else "live")
    return tally


def _veroeffentlicht(
    name: str, kennung: str, version: int, dokument: dict[str, Any] | None, version_type: str = "external"
) -> Operation:
    """Schreiben, oder Löschen, wenn das Dokument nichtöffentlich ist (``oeffentlich: false``, Inhalte aus Session)."""
    if dokument is not None and dokument.get("oeffentlich") is False:
        dokument = None
    return Operation(name, kennung, version, dokument, version_type)


# --- Obergrenze des Schattenindex -----------------------------------------------------------------


def shadow_document_count(es: Any) -> int:
    """Dokumente in allen Schattenindizes."""
    return int(es.count(index=f"{SHADOW_PREFIX}*", allow_no_indices=True)["count"])


def _vorhandene(es: Any, name: str, ids: list[uuid.UUID]) -> set[str]:
    antwort = es.mget(index=name, ids=[str(kennung) for kennung in ids], source=False)
    return {doc["_id"] for doc in antwort["docs"] if doc.get("found")}


def _operationen(
    es: Any,
    ziele: Mapping[Target, int],
    *,
    shadow: bool,
    bodies: frozenset[str] | None,
    full: bool,
    tally: Tally,
    abbildung: Mapping[str, int] | None = None,
    namen: Mapping[str, str] | None = None,
    version_type: str = "external",
) -> Iterator[Operation]:
    """
    Operationen für die betroffenen Dokumente. ``abbildung``: Abbildung je Index (Standard 2), ``namen``: Zielindex je
    Index (Standard Live- bzw. Schattenindex; Indizes ohne Eintrag entfallen dann).
    """
    for index in INDEXES:
        ids = [ziel.id for ziel in ziele if ziel.index == index]
        if not ids or (namen is not None and index not in namen):
            continue
        name = namen[index] if namen is not None else index_name(index, shadow=shadow)
        erlaubt = _vorhandene(es, name, ids) if full else None
        version_der_abbildung = (abbildung or {}).get(index, ABBILDUNG_ALT)
        for kennung, dokument in iter_documents(index, ids, abbildung=version_der_abbildung):
            version = ziele[Target(index, kennung)]
            if dokument is None:
                yield Operation(name, str(kennung), version, None, version_type)
            elif bodies is not None and str(dokument.get("body_id") or "").lower() not in bodies:
                tally.skipped_body += 1
            elif erlaubt is not None and str(kennung) not in erlaubt:
                tally.skipped_limit += 1
            else:
                yield _veroeffentlicht(name, str(kennung), version, dokument, version_type)


# --- Nachholen (Neuaufbau einer Abbildung, Issue #940) ------------------------------------------------------------

#: Ereignisse je Abschnitt beim Nachholen
NACHHOLEN_BLOCK: Final = 500


def nachholen(
    es: Any,
    *,
    von: int,
    bis: int,
    namen: Mapping[str, str],
    abbildung: Mapping[str, int],
    alive: Callable[[], None] | None = None,
) -> Tally:
    """
    Stellt die Ereignisse mit Folgenummer in (``von``, ``bis``] noch einmal zu, aber nur in die Indizes ``namen``
    (Index → Name, etwa ``papers`` → ``papers_v3``), mit deren Abbildung.

    Wie der Handler baut jedes Dokument aus dem aktuellen Bestand, mit der Folgenummer als externer Version, aber mit
    ``external_gte``: Ein Dokument derselben Version ersetzt es, denn es liest den Bestand später als der, der es schrieb
    (etwa das Abonnement, das kurz vor der Umstellung noch Dokumente ohne die neuen Felder schrieb). Ein neuerer Stand
    bleibt (Konflikt, ``stale``). Alle Kommunen; Ereignisse anderer Typen als ``TYPES`` zählen nicht.
    """
    tally = Tally()
    stand = mit_stand(abbildung)
    cursor = von
    while cursor < bis:
        block = list(
            Event.objects.filter(seq__gt=cursor, seq__lte=bis)
            .filter(type_filter(TYPES))
            .order_by("seq")[:NACHHOLEN_BLOCK]
        )
        if not block:
            break
        cursor = _seq(block[-1])
        ziele, _ = affected(block, None, stand=stand)
        operationen = _operationen(
            es,
            ziele,
            shadow=False,
            bodies=None,
            full=False,
            tally=tally,
            abbildung=abbildung,
            namen=namen,
            version_type="external_gte",
        )
        write(es, operationen, tally, alive)
    return tally


# --- Handler ------------------------------------------------------------------------------------


def shadow_bodies() -> frozenset[str] | None:
    """Kommunen des Schattenbetriebs (``SEARCH_INDEX_SHADOW_BODIES``); ``None`` = alle."""
    kommunen = frozenset(str(kennung).lower() for kennung in settings.SEARCH_INDEX_SHADOW_BODIES)
    return kommunen or None


def _mit_ziel(aufruf: Callable[[], None]) -> None:
    """Führt ``aufruf`` aus; ein nicht erreichbares Elasticsearch wird zu ``TargetUnavailableError``."""
    try:
        aufruf()
    except TargetUnavailableError:
        raise
    except Exception as exc:
        if _unavailable(exc):
            raise TargetUnavailableError("Elasticsearch nicht erreichbar") from exc
        raise


def waits_for_activation(*, shadow_state: bool) -> bool:
    """
    Hält die Zustellung an? Mit dem Schalter ``aktiv`` schreiben die alten Wege den Live-Index nicht mehr; steht das
    Abonnement in der Datenbank noch auf ``schatten`` (``shadow_state``), pflegte ihn sonst niemand.
    """
    return shadow_state and settings.SEARCH_INDEX_SUBSCRIPTION == "aktiv"


def suchindex(events: list[Event], delivery: Delivery) -> None:
    """Handler des Abonnements ``suchindex`` (idempotent über die externe Version)."""
    if waits_for_activation(shadow_state=delivery.shadow):
        # Nichts zustellen, nichts parken: Der Batch kommt wieder und geht in den Live-Index, sobald das Abonnement
        # auf aktiv steht (Admin: Pausieren, dann Fortsetzen (aktiv)). Bis dahin wächst der Rückstand.
        logger.warning(
            "Suchindex: Schalter SEARCH_INDEX_SUBSCRIPTION=aktiv, Abonnement %s steht noch auf schatten; "
            "Zustellung hält an, bis es auf aktiv steht",
            NAME,
        )
        raise TargetUnavailableError("Abonnement suchindex wartet auf den Zustand aktiv")
    shadow = settings.SEARCH_INDEX_SUBSCRIPTION != "aktiv"
    bodies = shadow_bodies() if shadow else None
    # Abbildung der Live-Indizes je Batch (eine Abfrage): Nach einer Umstellung gilt sie ab dem nächsten Batch
    abbildung: dict[str, int] = {}
    if not shadow:
        _mit_ziel(lambda: abbildung.update(abbildungen(client())))
    ziele, uebergangen = affected(events, bodies, stand=mit_stand(abbildung))
    delivery.alive()
    tally = Tally(skipped_body=uebergangen)
    ziel = "schatten" if shadow else "live"
    if not ziele:
        tally.count_to(ziel)
        return

    def schreiben() -> None:
        es = client()
        full = False
        if shadow:
            if not es.indices.exists(index=",".join(shadow_name(index) for index in INDEXES)):
                ensure_shadow_indices(es)
            obergrenze = int(settings.SEARCH_INDEX_SHADOW_MAX_DOCS)
            full = bool(obergrenze) and shadow_document_count(es) >= obergrenze
        operationen = _operationen(es, ziele, shadow=shadow, bodies=bodies, full=full, tally=tally, abbildung=abbildung)
        write(es, operationen, tally, delivery.alive)

    try:
        _mit_ziel(schreiben)
    finally:
        tally.count_to(ziel)
    if tally.skipped_limit:
        logger.warning(
            "Suchindex (Schatten): Obergrenze von %s Dokumenten erreicht, %s neue Dokumente nicht angelegt",
            settings.SEARCH_INDEX_SHADOW_MAX_DOCS,
            tally.skipped_limit,
        )
    if tally.unavailable:
        raise TargetUnavailableError("Elasticsearch überlastet oder nicht verfügbar")
    if tally.rejected:
        raise DocumentsRejectedError(f"{tally.rejected} Dokumente abgelehnt")
