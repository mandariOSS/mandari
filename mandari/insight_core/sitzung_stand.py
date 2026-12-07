# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Live-Stand öffentlicher Sitzungen im Bürgerportal (Issue #1821, Stufe 4; ``docs/ECHTZEIT.md``, „Bürgerportal“).

Die Prozessrolle ``web-public`` hat keine WebSockets. Statt einer offenen Verbindung fragt die Sitzungsseite eine sehr
billige Versionsadresse ab, solange die Sitzung heute stattfindet oder übertragen wird, und lädt bei neuer Version
die betroffenen Bereiche nach (``frontend/js/sitzung-stand.ts``):

- ``/insight/termine/<uuid>/stand/``: ``{"version": "…", "nachfragen": true}`` mit ``ETag``; stimmt
  ``If-None-Match``, antwortet sie mit 304. Keine Inhalte, nur ein Prüfwert.
- ``/insight/termine/<uuid>/stand/teile/``: die Bereiche Kopfzeile, Tagesordnung und Hinweise der Sitzungsseite
  (``pages/meetings/_stand_teile.html``), für alle gleich.

**Nur Öffentliches.** Die Version ist ein Prüfwert über die öffentlichen Angaben, die die Bereiche zeigen: Name,
Zeit, Status, Absage und Ort der Sitzung, die öffentliche Niederschrift, Stand der Übertragung und den gerade beratenen
Punkt, je öffentlichem Tagesordnungspunkt Nummer, Titel, Ergebnis, Abstimmung, Beschlusstext, Vorlagen und Dateien. Sie
liest nur den öffentlichen Bestand (Spiegel der Schnittstelle von Session, fremde RIS über den Ingestor); was Session
nicht veröffentlicht, steht dort nicht. Punkte, die die Quelle als nichtöffentlich angibt, und gelöschte bzw.
zurückgenommene Punkte zählen nicht mit, auch nicht als Anzahl; ebenso wenig Zeitstempel und die laufende Nummer der
Quelle (``order``), die sich auch mit Nichtöffentlichem ändern. Für nichtöffentliche, gelöschte und zurückgenommene
Sitzungen gibt es keine Version (404).

**Last.** Beide Antworten kommen aus dem Cache (Valkey in Produktion): die Version ``STAND_SEKUNDEN`` lang, die Teile
je Version ``TEILE_SEKUNDEN`` lang. Je beobachteter Sitzung rechnet höchstens ein Abruf alle ``STAND_SEKUNDEN`` die
Version aus der Datenbank (sechs bis sieben kleine Abfragen) und, unter einer kurzen Sperre, einer je neuer Version die
Teile, gleich wie viele zuschauen. Die ``SitzungsStandMiddleware`` beantwortet beide Adressen vor Sitzung und
Anmeldung: Ohne sie schriebe jeder Abruf wegen ``SESSION_SAVE_EVERY_REQUEST`` die Sitzung zurück (wie bei den
öffentlichen Medien, Issue #667).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, TypeGuard

from django.core.cache import cache
from django.core.exceptions import DisallowedHost
from django.db.models import Q
from django.http import HttpRequest, HttpResponseBase
from django.urls import Resolver404, resolve
from django.utils import timezone

if TYPE_CHECKING:
    from .models import OParlAgendaItem, OParlMeeting

#: Sekunden, die eine berechnete Version im Cache gilt (höchstens so lange sieht eine Seite einen alten Stand)
STAND_SEKUNDEN: Final = 5
#: Sekunden, die die Teile einer Version im Cache bleiben
TEILE_SEKUNDEN: Final = 600
#: Höchstens so lange gilt die Sperre, unter der ein Abruf die Teile einer Sitzung rendert
SPERRE_SEKUNDEN: Final = 10
#: Sekunden zwischen zwei Abrufen im Browser (gestreut um ±25 %, ``frontend/js/sitzung-stand.ts``)
INTERVALL: Final = 20
#: Dauer einer Sitzung ohne (brauchbares) Ende und Nachlauf danach: so lange fragt die Seite auch nach Mitternacht
DAUER_OHNE_ENDE: Final = timedelta(hours=6)
NACHLAUF: Final = timedelta(hours=2)

#: Zeichen am Ende des Cache-Schlüssels: bei geänderter Form hochzählen (ältere Images lesen den Schlüssel nie)
_FORM: Final = "1"
#: Adressen des kurzen Wegs (``insight_core.urls``)
URL_NAMEN: Final = frozenset({"meeting_stand", "meeting_stand_teile"})
_PFAD: Final = re.compile(r"^/insight/termine/[0-9a-fA-F-]{32,36}/stand/(?:teile/)?$")

#: Kennzeichen nichtöffentlicher Sitzungen in den Rohdaten (Termin ohne Inhalte, Issue #757; nichtöffentliche Ausgabe)
_NICHTOEFFENTLICH: Final = ("mandari:nonPublic", "kommparl:nonPublic")
#: Felder eines Tagesordnungspunkts, die die Seite zeigt (Nummer, Titel, Ergebnis, Abstimmung, Beschluss). Ohne
#: ``order``: Die Quelle zählt damit alle Punkte durch, auch nichtöffentliche (Session ``apply_order``); ein
#: eingeschobener nichtöffentlicher Punkt änderte sonst die Version
_PUNKT_FELDER: Final = (
    "id",
    "number",
    "name",
    "result",
    "resolution_text",
    "resolution_number",
    "vote_method",
    "vote_result",
    "votes_yes",
    "votes_no",
    "votes_abstain",
    "roll_call",
)


@dataclass(frozen=True)
class Stand:
    """Stand einer öffentlichen Sitzung für die Versionsadresse."""

    version: str
    #: Kommune der Sitzung (Veröffentlichungsstand, Issue #618)
    body_id: str
    #: Soll die Seite weiter nachfragen (heute, läuft, wird übertragen)?
    nachfragen: bool
    #: Tagesordnungspunkt, der laut Übertragung gerade beraten wird (nur öffentliche, sichtbare Punkte)
    top_id: str = ""

    @property
    def etag(self) -> str:
        # „nachfragen“ gehört dazu: Endet das Nachfragen bei gleicher Version, erfährt es die Seite trotzdem
        return f'"{self.version}-{1 if self.nachfragen else 0}"'


def _schluessel(meeting_id: object) -> str:
    return f"insight:sitzung-stand:{_FORM}:{meeting_id}"


def teile_schluessel(meeting_id: object, version: str) -> str:
    return f"insight:sitzung-teile:{_FORM}:{meeting_id}:{version}"


def sperre_schluessel(meeting_id: object) -> str:
    return f"insight:sitzung-teile-sperre:{_FORM}:{meeting_id}"


def oeffentlich(meeting: OParlMeeting | None) -> TypeGuard[OParlMeeting]:
    """Öffentliche Sitzung im Bestand: nicht gelöscht, nicht zurückgenommen, kein bloßer Termin einer nichtöffentlichen."""
    if meeting is None or meeting.deleted or meeting.withdrawn_by_publisher:
        return False
    rohdaten = meeting.raw_json if isinstance(meeting.raw_json, dict) else {}
    return not any(rohdaten.get(kennzeichen) is True for kennzeichen in _NICHTOEFFENTLICH)


def oeffentliche_punkte(meeting_id: uuid.UUID) -> list[OParlAgendaItem]:
    """
    Öffentliche, sichtbare Tagesordnungspunkte mit den Feldern ``_PUNKT_FELDER``, in fester Reihenfolge, die nicht von
    anderen Punkten abhängt. Ohne gelöschte und zurückgenommene Punkte und ohne die, die die Quelle als nichtöffentlich
    angibt (Spalte oder Rohdaten, wie ``insight_core.seo._ausdruecklich_nichtoeffentlich``). Eine Abfrage.
    """
    from .models import OParlAgendaItem

    # Ohne Schlüssel „public“ in den Rohdaten gilt der Punkt als öffentlich; ein bloßes exclude() ließe ihn wegen NULL
    # in SQL ebenfalls weg
    ohne_angabe_oder_oeffentlich = Q(raw_json__public__isnull=True) | ~Q(raw_json__public=False)
    return list(
        OParlAgendaItem.objects.filter(meeting_id=meeting_id, deleted=False, public=True)
        .filter(ohne_angabe_oder_oeffentlich)
        .order_by("number", "id")
        .only(*_PUNKT_FELDER, "external_id", "meeting_id")
    )


def _anhaenge(punkte: list[OParlAgendaItem]) -> list[Any]:
    """Vorlagen und Dateien an den öffentlichen Punkten, wie die Tagesordnung sie zeigt (zwei Abfragen)."""
    from hub.ris import selectors as ris_selectors

    vorlagen = ris_selectors.papers_of_agenda_items(punkte)
    dateien = ris_selectors.files_of_agenda_items(punkte)
    return [
        [
            punkt.pk,
            [[p.pk, p.paper_type, p.reference, p.name] for p in vorlagen.get(punkt.pk, [])],
            [
                [d.pk, d.name, d.file_name, d.size, d.source_missing_since is not None]
                for d in dateien.get(punkt.pk, [])
            ],
        ]
        for punkt in punkte
        if punkt.pk in vorlagen or punkt.pk in dateien
    ]


def nachfragen(meeting: Any, jetzt: datetime, live_status: str | None) -> bool:
    """
    Soll eine offene Sitzungsseite nachfragen? Während einer Übertragung immer; sonst am Tag der Sitzung (Ortszeit)
    und bis ``NACHLAUF`` nach ihrem Ende (ohne Ende ``DAUER_OHNE_ENDE`` nach Beginn), auch über Mitternacht. Abgesagte
    Sitzungen und solche ohne Beginn nicht.
    """
    from hub.live.models import BroadcastStatus

    if live_status == BroadcastStatus.LIVE:
        return True
    if meeting.cancelled or meeting.start is None:
        return False
    if timezone.localdate(meeting.start) == timezone.localdate(jetzt):
        return True
    ende = meeting.end if meeting.end and meeting.end > meeting.start else meeting.start + DAUER_OHNE_ENDE
    return bool(meeting.start <= jetzt <= ende + NACHLAUF)


def _pruefwert(teile: Iterable[Any]) -> str:
    text = json.dumps(list(teile), default=str, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def berechnen(meeting_id: object, jetzt: datetime | None = None) -> Stand | None:
    """Stand aus der Datenbank (ohne Cache); ``None`` für unbekannte und nichtöffentliche Sitzungen."""
    from hub.live import selectors as live_selectors
    from hub.ris import selectors as ris_selectors

    meeting = ris_selectors.meeting_by_id(meeting_id)
    if not oeffentlich(meeting):
        return None
    punkte = oeffentliche_punkte(meeting.pk)
    protokoll = ris_selectors.protocol_file(meeting)
    live = live_selectors.live_verweis(meeting)
    sichtbar = {punkt.pk for punkt in punkte}
    top_id = str(live.top_id) if live is not None and live.top_id in sichtbar else ""
    version = _pruefwert(
        [
            [
                meeting.name,
                meeting.meeting_state,
                meeting.cancelled,
                meeting.start,
                meeting.end,
                meeting.location_name,
                meeting.location_address,
            ],
            ris_selectors.broadcast_info(meeting),
            [protokoll.pk, protokoll.file_date, protokoll.size] if protokoll is not None else None,
            [live.status if live is not None else None, top_id],
            [[getattr(punkt, feld) for feld in _PUNKT_FELDER] for punkt in punkte],
            _anhaenge(punkte),
        ]
    )
    return Stand(
        version=version,
        body_id=str(meeting.body_id),
        nachfragen=nachfragen(meeting, jetzt or timezone.now(), live.status if live is not None else None),
        top_id=top_id,
    )


def stand(meeting_id: object) -> Stand | None:
    """Stand aus dem Cache, sonst berechnet und ``STAND_SEKUNDEN`` gemerkt (auch „gibt es nicht“)."""
    gemerkt = cache.get(_schluessel(meeting_id))
    if isinstance(gemerkt, dict):
        if not gemerkt.get("v"):
            return None
        return Stand(
            version=str(gemerkt["v"]),
            body_id=str(gemerkt.get("b", "")),
            nachfragen=bool(gemerkt.get("n")),
            top_id=str(gemerkt.get("t", "")),
        )
    return auffrischen(meeting_id)


def auffrischen(meeting_id: object, jetzt: datetime | None = None) -> Stand | None:
    """Stand aus der Datenbank berechnen und ``STAND_SEKUNDEN`` merken (auch „gibt es nicht“)."""
    neu = berechnen(meeting_id, jetzt)
    # Nur einfache Werte in den Cache (wie insight_core.publication): ein anderes Image liest sie ohne Pickle-Klassen
    wert = {"v": neu.version, "b": neu.body_id, "n": neu.nachfragen, "t": neu.top_id} if neu is not None else {"v": ""}
    cache.set(_schluessel(meeting_id), wert, STAND_SEKUNDEN)
    return neu


def vergessen(meeting_id: object) -> None:
    """Gemerkten Stand verwerfen (Tests, Werkzeuge); die Seiten bemerken eine Änderung sonst nach ``STAND_SEKUNDEN``."""
    cache.delete(_schluessel(meeting_id))


#: Endungen, die ein komprimierender Webserver an den Prüfwert hängt (Caddy ``encode``: ``"…-gzip"``)
_KODIERUNGEN: Final = re.compile(r'-(?:gzip|zstd|br)"$')


def etag_passt(request: HttpRequest, etag: str) -> bool:
    """Nennt ``If-None-Match`` diesen Prüfwert (auch schwach, ``W/…``, mit Endung der Kompression oder ``*``)?"""
    kopf = request.headers.get("If-None-Match", "")
    if not kopf:
        return False
    werte = {_KODIERUNGEN.sub('"', wert.strip().removeprefix("W/")) for wert in kopf.split(",")}
    return "*" in werte or etag in werte


# ---------------------------------------------------------------------------
# Kurzer Weg vor Sitzung und Anmeldung
# ---------------------------------------------------------------------------


def kurzer_weg(request: HttpRequest) -> HttpResponseBase | None:
    """
    Antwort der Versionsadresse bzw. der Teile ohne Sitzung, Anmeldung und Cookie – oder ``None`` für den regulären
    Weg. Den nehmen andere Methoden als GET/HEAD, unzulässige Hosts, eigene Hosts eines Portals
    (``PortalHostMiddleware`` prüft dort die Kommune) und der Wartungsmodus.
    """
    if request.method not in ("GET", "HEAD") or not _PFAD.match(request.path_info):
        return None
    try:
        request.get_host()
    except DisallowedHost:
        return None
    from apps.common.maintenance import wartungsmodus_aktiv

    from .portal import host_slug

    if host_slug(request) is not None or wartungsmodus_aktiv():
        return None
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return None
    if match.url_name not in URL_NAMEN:
        return None
    # Für die Metriken (apps/common/metrics.py): gezählt unter dem Namen der Adresse wie auf dem regulären Weg
    request.resolver_match = match
    antwort: HttpResponseBase = match.func(request, *match.args, **match.kwargs)
    return antwort


class SitzungsStandMiddleware:
    """
    Versionsadresse und Teile der Sitzungsseite vor ``SessionMiddleware`` beantworten (wie
    ``mandari.media.PublicMediaMiddleware``): Sicherheits- und CSP-Kopf, Request-ID und Metriken gelten weiter, Sitzung,
    Anmeldung und – solange der Cache trifft – die Datenbank bleiben außen vor.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        antwort = kurzer_weg(request)
        return antwort if antwort is not None else self.get_response(request)
