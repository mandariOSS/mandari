# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Snapshot einer Kommune mit Cursor-Übergabe – Einstieg in den Änderungsfeed
(``docs/adr/20260929-aenderungsfeed-format.md``).

``GET …/snapshot`` liefert den Gesamtstand einer Kommune als NDJSON: je Zeile ein JSON-Objekt. Die
erste Zeile nennt den ``snapshot_cursor`` und die Zahl der folgenden Zeilen (``objects``), alle weiteren
sind die Objekte der Kommune, wie sie die externen Listen ausgeben (Body, Gremien, Personen, Sitzungen,
Vorlagen, Orte – mit ihren Einbettungen). Danach liest der Abnehmer ``changes?after=<snapshot_cursor>``.
Beide Ausgaben der offenen Schnittstelle geben den Snapshot mit dieser einen Funktion aus
(``snapshot_response``).

**Übergabe ohne Verlust:** Der ``snapshot_cursor`` wird festgehalten, *bevor* das erste Objekt gelesen
wird. Er ist der Stand des Feeds in diesem Moment. Was sich danach ändert, steht im Feed hinter dem
Cursor – gleichgültig, ob der Snapshot die Änderung schon enthält oder nicht. Ein Objekt kann deshalb
nach dem Snapshot noch einmal als ``upsert`` erscheinen; Abnehmer verarbeiten das idempotent.

**Nur Öffentliches:** Der Snapshot enthält, was die Listen der Ausgabe enthalten, ohne Gelöschtes. Der
Cursor ist der des neuesten *öffentlichen* Ereignisses der Kommune: Er lässt nicht erkennen, ob oder
wann Nichtöffentliches geschah.

**Vollständigkeit:** Ein abgebrochener Abruf ist unabhängig von der Übertragung erkennbar: Es folgen
weniger Zeilen, als ``objects`` nennt. ``Content-Length`` allein genügt dafür nicht – ein Proxy, der
komprimiert, lässt sie weg.

**Betrieb:**

- Der Snapshot wird vollständig in eine temporäre Datei geschrieben, bevor die Übertragung beginnt.
  So liest nur die Anfrage selbst die Datenbank – ihre Verbindung geht am Ende der Anfrage sicher
  zurück (``apps.common.db_connections``) – und ein langsamer Abnehmer hält keine Verbindung fest.
  Bis die Datei fertig ist, fließt kein Byte; bei sehr großen Kommunen muss das Leerlauf-Zeitlimit
  vorgeschalteter Proxys das zulassen.
- Übertragen wird in Blöcken, unter ASGI über einen asynchronen Iterator (sonst läse Django die ganze
  Datei in den Speicher).
- Höchstens ``OPARL_SNAPSHOT_PARALLEL`` Snapshots entstehen gleichzeitig (weitere Anfragen: ``503`` mit
  ``Retry-After``), und je Client-Adresse höchstens einer (sonst ``429`` mit ``Retry-After``). Ein
  Client kann die Plätze also nicht allein belegen – auch nicht mit abgebrochenen Abrufen, deren
  Aufbau noch läuft.

**Zwei Formen (Issue #1216):** ``kommparl_snapshot_response`` gibt den Snapshot nach dem Profil Snapshot von
kommParl aus (``kommparl:snapshot`` am Body): Kopfzeile ``SnapshotHeader`` mit ``type``, ``body``, ``cursor`` und
``generated``, danach die Objektzeilen, zuletzt die Schlusszeile ``SnapshotEnd`` mit der Zahl der Objektzeilen
(``count``). Fehlt sie, ist der Abruf abgebrochen. Die Ausgabe legt fest, welche Objekte darin stehen; nach dem
Profil jedes öffentliche Objekt der Körperschaft in einer eigenen Zeile, gleich welchen Typs.
``snapshot_response`` gibt die ältere Form aus (``mandari:snapshot``, abgekündigt).

**Fertige Dateien (Issue #2007):** Der Aggregator lässt den Snapshot einer großen Kommune im Worker bauen und liefert die
Datei an alle Abnehmer aus (``hub.api.snapshot_ablage``, ``pack``). Hier entsteht er nur noch für kleine Kommunen, für
Mandanten von Session und wo kein Worker läuft.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import IO, Any, Final

from django.conf import settings
from django.core.cache import cache
from django.core.handlers.asgi import ASGIRequest
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase

from hub.api import changes, kommparl
from hub.api.http import client_ip, error_response
from hub.ris.canonical import Objekt, iso

#: Objekte je Abfrage beim Lesen des Bestands
PAGE_SIZE: Final = 200
#: Blockgröße der Übertragung
BLOCK_SIZE: Final = 2**16
CONTENT_TYPE: Final = "application/x-ndjson; charset=utf-8"
#: Kopfzeile der Antwort mit dem Cursor (steht auch in der ersten Zeile des Inhalts)
CURSOR_HEADER: Final = "Snapshot-Cursor"

#: So lange gilt ein belegter Platz höchstens, falls ein Prozess ihn nicht mehr freigibt (Sekunden)
_SLOT_SECONDS: Final = 900
_RETRY_AFTER: Final = 30


@dataclass(frozen=True)
class Section:
    """
    Eine Objektart des Snapshots.

    - ``queryset``: die sichtbaren Objekte (ohne Gelöschtes), mit vorgeladenen Beziehungen
    - ``render``: eine Seite auf kanonische Objekte abbilden (ein Aufruf je Seite, damit Verweise
      gesammelt aufgelöst werden können)
    """

    queryset: QuerySet[Any]
    render: Callable[[list[Any]], list[Objekt]]


@dataclass(frozen=True)
class Snapshot:
    """Der Snapshot einer Kommune in einer Ausgabe: ihr Feed, ihr Body und ihre Objekte."""

    feed: changes.Feed
    body: Callable[[], Objekt]
    sections: Sequence[Section]


def parallel() -> int:
    """Snapshots, die gleichzeitig entstehen dürfen (``OPARL_SNAPSHOT_PARALLEL``)."""
    return max(1, int(getattr(settings, "OPARL_SNAPSHOT_PARALLEL", 2)))


# =============================================================================
# Bestand lesen
# =============================================================================


def _pages(queryset: QuerySet[Any]) -> Iterator[list[Any]]:
    """
    Alle Objekte in Seiten nach ihren Kennungen, die eine Abfrage vorab festhält: Ändert sich der Bestand während des
    Lesens, rutscht kein Objekt zwischen zwei Seiten durch. Was danach hinzukommt, steht im Feed hinter dem Cursor; was
    danach entfällt, fehlt auch hier (die Seite prüft die Bedingungen noch einmal).

    Fortlaufend „die nächsten 200 nach der letzten Kennung“ zu suchen, läse je Seite alle Zeilen der Kommune neu oder
    liefe über den Schlüsselindex durch den Bestand aller Kommunen (Issue #2007).
    """
    ids = list(queryset.order_by("pk").values_list("pk", flat=True))
    for start in range(0, len(ids), PAGE_SIZE):
        page = list(queryset.filter(pk__in=ids[start : start + PAGE_SIZE]).order_by("pk"))
        if page:
            yield page


def read(sections: Sequence[Section]) -> Iterator[Objekt]:
    """Alle Objekte dieser Objektarten, seitenweise gelesen."""
    for section in sections:
        for page in _pages(section.queryset):
            yield from section.render(page)


def objects(snapshot: Snapshot) -> Iterator[Objekt]:
    """Alle Objekte der Kommune nach dem Body, wie die externen Listen sie ausgeben."""
    return read(snapshot.sections)


def _line(data: Objekt) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def write(snapshot: Snapshot, spool: IO[bytes]) -> tuple[Objekt, int]:
    """
    Body und alle Objekte der Kommune zeilenweise in ``spool`` schreiben (ohne die Kopfzeile).

    Ergebnis: der Body und die Zahl der geschriebenen Zeilen. Derselbe Weg dient der Messung von Bauzeit
    und Größe vor dem Einschalten (``manage.py oparl_snapshot_messen``).
    """
    body = snapshot.body()
    spool.write(_line(body))
    count = 1
    for data in objects(snapshot):
        spool.write(_line(data))
        count += 1
    return body, count


# =============================================================================
# Begrenzung gleichzeitiger Snapshots
# =============================================================================


@dataclass(frozen=True)
class _Slots:
    """Belegte Plätze einer Anfrage: ein gemeinsamer und der ihrer Client-Adresse, mit eigenem Zeichen."""

    token: str
    keys: tuple[str, ...]


def _release(slots: _Slots) -> None:
    """
    Plätze freigeben – nur, solange sie noch diese Anfrage tragen. Ist ein Platz nach ``_SLOT_SECONDS``
    verfallen und inzwischen neu vergeben, bleibt der andere Abruf unberührt.
    """
    for key in slots.keys:
        if cache.get(key) == slots.token:
            cache.delete(key)


def _acquire(client: str) -> _Slots | HttpResponse:
    """Den Platz der Client-Adresse und einen gemeinsamen Platz belegen; sonst die Absage."""
    token = uuid.uuid4().hex
    own = f"oparl_api:snapshot:client:{client}"
    if not cache.add(own, token, timeout=_SLOT_SECONDS):
        return busy_response(429, "Für diese Adresse entsteht bereits ein Snapshot. Bitte danach erneut abrufen.")
    for number in range(parallel()):
        key = f"oparl_api:snapshot:{number}"
        if cache.add(key, token, timeout=_SLOT_SECONDS):
            return _Slots(token, (own, key))
    _release(_Slots(token, (own,)))
    return busy_response(503, "Es entstehen gerade zu viele Snapshots gleichzeitig. Bitte später erneut abrufen.")


def busy_response(status: int, message: str, retry_after: int = _RETRY_AFTER) -> HttpResponse:
    """Absage auf Zeit: Der Snapshot ist gerade nicht zu haben, ein späterer Abruf lohnt."""
    response = error_response(status, message)
    response["Retry-After"] = str(retry_after)
    response["Cache-Control"] = "no-store"
    return response


# =============================================================================
# Übertragung
# =============================================================================


def _blocks(first: bytes, spool: IO[bytes], last: bytes = b"") -> Iterator[bytes]:
    try:
        if first:
            yield first
        while block := spool.read(BLOCK_SIZE):
            yield block
        if last:
            yield last
    finally:
        spool.close()


async def _async_blocks(first: bytes, spool: IO[bytes], last: bytes = b"") -> AsyncIterator[bytes]:
    """Blöcke der Datei für ASGI; das Lesen blockiert den Ereignis-Loop nicht."""
    try:
        if first:
            yield first
        while block := await asyncio.to_thread(spool.read, BLOCK_SIZE):
            yield block
        if last:
            yield last
    finally:
        spool.close()


def stream(request: HttpRequest, spool: IO[bytes], first: bytes = b"", last: bytes = b"") -> StreamingHttpResponse:
    """Datei in Blöcken übertragen, davor und danach je eine Zeile; die Antwort schließt die Datei."""
    content = _async_blocks(first, spool, last) if isinstance(request, ASGIRequest) else _blocks(first, spool, last)
    return StreamingHttpResponse(content, content_type=CONTENT_TYPE)


def _headers(response: HttpResponseBase, cursor: str) -> None:
    response[CURSOR_HEADER] = cursor
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Expose-Headers"] = f"{CURSOR_HEADER}, Content-Length"
    # Ein Gesamtabzug gehört in keinen Zwischenspeicher
    response["Cache-Control"] = "no-store"


#: Kopfzeile aus Body, Cursor, Zeitpunkt des Cursors und Zahl der Objektzeilen
Header = Callable[[Objekt, str, datetime, int], Objekt]


@dataclass(frozen=True)
class Frame:
    """Form eines Snapshots: seine Kopfzeile und – im Profil von kommParl – die Schlusszeile."""

    header: Header
    end: Callable[[int], Objekt] | None = None


@dataclass(frozen=True)
class Position:
    """Stand des Feeds, ab dem ein Abnehmer nach dem Snapshot weiterliest: Cursor, seine Folgenummer, Zeitpunkt."""

    cursor: str
    seq: int
    created: datetime


def position(feed: changes.Feed) -> Position:
    """Stand des Feeds festhalten, *bevor* das erste Objekt gelesen wird. Alles, was danach geschieht, steht dahinter."""
    seq = changes.head(feed.body_id, feed.producers)
    return Position(changes.encode_cursor(feed.body_id, seq, changes.today(), feed.epoch), seq, datetime.now(UTC))


def mandari_frame(feed: changes.Feed) -> Frame:
    """
    Ältere Form (``mandari:snapshot``). Erste Zeile: ``snapshot_cursor``, Adresse des Body, fertige Adresse für den
    Feed (``changes``), Zeitpunkt des Cursors (``created``) und die Zahl der folgenden Zeilen (``objects``); danach je
    Zeile ein Objekt.
    """

    def header(body: Objekt, cursor: str, created: datetime, count: int) -> Objekt:
        return {
            "snapshot_cursor": cursor,
            "body": body.get("id"),
            "changes": f"{feed.url}?after={cursor}",
            "created": iso(created, fractions=True),
            "objects": count,
        }

    return Frame(header)


def kommparl_frame() -> Frame:
    """
    Profil Snapshot von kommParl: Kopfzeile (``profiles/snapshot/SnapshotHeader.json``) mit dem Cursor, ab dem der
    Änderungsfeed fortsetzt, und dem Zeitpunkt auf die Sekunde, danach je Zeile ein Objekt, zuletzt die Schlusszeile
    (``profiles/snapshot/SnapshotEnd.json``) mit der Zahl der Objektzeilen.
    """

    def header(body: Objekt, cursor: str, created: datetime, count: int) -> Objekt:
        return {
            "type": kommparl.SNAPSHOT_HEADER,
            "body": body.get("id"),
            "cursor": cursor,
            "generated": changes.seconds(created),
        }

    def end(count: int) -> Objekt:
        return {"type": kommparl.SNAPSHOT_END, "count": count}

    return Frame(header, end)


def kommparl_lines(body: Objekt, sections: Sequence[Section], start: Position) -> Iterator[bytes]:
    """
    Snapshot nach dem Profil von kommParl als Folge von Zeilen, ohne Zwischendatei. Für Bestände, die nicht über das Netz
    gehen (Gesamtexport, Issue #1795) und deshalb auch Nichtöffentliches enthalten dürfen.
    """
    frame = kommparl_frame()
    yield _line(frame.header(body, start.cursor, start.created, 0))
    yield _line(body)
    count = 1
    for data in read(sections):
        yield _line(data)
        count += 1
    if frame.end:
        yield _line(frame.end(count))


def snapshot_response(request: HttpRequest, snapshot: Snapshot) -> HttpResponseBase:
    """
    Snapshot als NDJSON in der älteren Form (``mandari_frame``).

    ``HEAD`` liefert nur die Kopfzeilen mit dem Cursor, ohne den Bestand zu lesen.
    """
    return _response(request, snapshot, mandari_frame(snapshot.feed))


def kommparl_snapshot_response(request: HttpRequest, snapshot: Snapshot) -> HttpResponseBase:
    """
    Snapshot als NDJSON nach dem Profil Snapshot von kommParl (``kommparl_frame``).

    ``HEAD`` liefert nur die Kopfzeilen mit dem Cursor, ohne den Bestand zu lesen.
    """
    return _response(request, snapshot, kommparl_frame())


def _first_and_last(frame: Frame, body: Objekt, start: Position, count: int) -> tuple[bytes, bytes]:
    first = _line(frame.header(body, start.cursor, start.created, count))
    return first, _line(frame.end(count)) if frame.end else b""


def pack(snapshot: Snapshot, frame: Frame, target: IO[bytes], spool: IO[bytes]) -> tuple[Position, int]:
    """
    Ganzen Snapshot gepackt (gzip) nach ``target`` schreiben, über die leere Zwischendatei ``spool`` (die Kopfzeile der
    älteren Form nennt die Zahl der Zeilen, die erst am Ende feststeht). Ergebnis: Stand des Feeds und Objektzeilen.
    """
    start = position(snapshot.feed)
    body, count = write(snapshot, spool)
    first, last = _first_and_last(frame, body, start, count)
    spool.seek(0)
    with gzip.GzipFile(filename="", mode="wb", compresslevel=6, fileobj=target, mtime=0) as packed:
        packed.write(first)
        shutil.copyfileobj(spool, packed, BLOCK_SIZE)
        packed.write(last)
    return start, count


def _response(request: HttpRequest, snapshot: Snapshot, frame: Frame) -> HttpResponseBase:
    """Snapshot schreiben und übertragen: Kopfzeile, Objektzeilen und – wenn die Form sie hat – eine Schlusszeile."""
    # Vor dem Lesen: Stand des Feeds festhalten. Alles, was sich ab jetzt ändert, steht dahinter.
    start = position(snapshot.feed)

    if request.method == "HEAD":
        head = HttpResponse(content_type=CONTENT_TYPE)
        _headers(head, start.cursor)
        return head

    slots = _acquire(client_ip(request))
    if isinstance(slots, HttpResponse):
        return slots

    spool: IO[bytes] = tempfile.TemporaryFile()  # noqa: SIM115 – die Antwort schließt die Datei nach der Übertragung
    try:
        body, count = write(snapshot, spool)
        size = spool.tell()
        spool.seek(0)
    except BaseException:
        spool.close()
        raise
    finally:
        _release(slots)

    first, last = _first_and_last(frame, body, start, count)
    response = stream(request, spool, first, last)
    response["Content-Length"] = str(len(first) + size + len(last))
    _headers(response, start.cursor)
    return response
