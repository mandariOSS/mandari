# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fertige Snapshots großer Kommunen: einmal im Worker gebaut, vielfach ausgeliefert (Issue #2007).

Ein Snapshot (``hub.api.snapshot``) liest den ganzen Bestand einer Kommune. Bei großen dauert das Minuten, und jeder
Abnehmer bekommt dieselben Zeilen. Deshalb baut ihn der Worker und legt ihn gepackt in der Dokumentablage ab
(``snapshots/``); die Anwendung überträgt nur noch die Datei.

**Ablauf**

1. Ein Abruf ohne fertige Datei merkt den Bedarf vor (``SnapshotDatei.angefordert_at``), reiht den Befehl
   ``oparl_snapshots_bauen`` für die nächste volle Minute ein und antwortet mit ``503`` und ``Retry-After``. Alle
   Anforderungen einer Minute teilen sich einen Auftrag, und der Befehl baut nacheinander (eigener Prozess, eine
   Sperre): Auch viele Abrufe zugleich kosten höchstens einen Bau je Kommune und Form.
2. Liegt eine Datei bereit, bekommt sie jeder sofort. Ist sie älter als ``FRISCH``, stößt der Abruf ihre Erneuerung an
   und bekommt trotzdem die vorhandene: Was seither geschehen ist, nennt der Änderungsfeed ab ihrem Cursor.
3. Ohne Abrufe entsteht nichts. Dateien, die älter als ``HOECHSTENS`` sind, entfernt der Zeitplan
   ``snapshots_pflegen``.

**Nur Öffentliches:** Eine Datei hält den Stand ihres Cursors fest. Nimmt der Herausgeber danach etwas zurück (Grund
zurückgezogen, nicht mehr öffentlich, Datenschutz), wird sie nicht mehr ausgeliefert, sondern neu gebaut. Geprüft wird
bei jedem Abruf doppelt: im Journal (Ereignisse hinter der Folgenummer der Datei) und am Bestand, falls eine Quelle
keine Ereignisse schreibt. Dafür hält die Datei fest, welche Objekte vor dem Lesen zurückgenommen waren (``_ruecknahmen``);
sind es heute andere, gilt sie nicht. Zeitpunkte genügten nicht: Eine Rücknahme kann den ihren vor dem Snapshot setzen und
erst danach festgeschrieben werden. Was nur in der Quelle entfallen ist, meldet der Feed wie bisher als
``delete``. Ob es für die Kommune überhaupt einen Snapshot gibt, entscheidet die Ausgabe vorher
(``hub.api.aggregator``); nach einer Rücknahme der ganzen Kommune gilt ein neuer Abschnitt (``Feed.epoch``).

**Wie bisher sofort**, in der Anfrage gebaut, entstehen Snapshots kleiner Kommunen (weniger als ``GROSS`` Vorgänge) und
solche in Installationen ohne laufenden Worker oder ohne gemeinsame Dokumentablage.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import os
import re
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import IO, Any, Final, cast

from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.utils import timezone

from apps.common.api.conditional import conditional
from apps.events.models import Operation
from apps.events.presence import queue_served
from apps.events.tasks_backend import journal_backend
from apps.events.verwaltungsbefehle import befehl_ausfuehren
from hub.api import changes
from hub.api.snapshot import CONTENT_TYPE, CURSOR_HEADER, Frame, Snapshot, busy_response, pack, stream
from insight_core.models import (
    DEPUBLISHED_REASONS,
    OParlAgendaItem,
    OParlConsultation,
    OParlFile,
    OParlLegislativeTerm,
    OParlLocation,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    SnapshotDatei,
    withdrawn_q,
)
from insight_core.services import file_cache, file_store

logger = logging.getLogger(__name__)

#: Formen eines Snapshots (``SnapshotDatei.form``)
KOMMPARL: Final = "kommparl"
MANDARI: Final = "mandari"

#: Ab so vielen Vorgängen baut der Worker den Snapshot; darunter ist er in der Anfrage nach Sekunden fertig
GROSS: Final = 500
#: Danach stößt der nächste Abruf eine neue Datei an …
FRISCH: Final = timedelta(hours=24)
#: … und danach gibt es die alte nicht mehr. Grenze auch für das, was ohne Ereignis aus der Öffentlichkeit fällt
#: (Personen nach dem Ende ihres Amtes)
HOECHSTENS: Final = timedelta(hours=72)
#: Empfohlene Wartezeit eines Abnehmers, solange die Datei entsteht (Sekunden)
RETRY_AFTER: Final = 120

BEFEHL: Final = "oparl_snapshots_bauen"
#: Zeitgrenze des Befehls und die Zeit, nach der er keinen weiteren Snapshot beginnt (Sekunden)
ZEITGRENZE: Final = 3600
BUDGET: Final = 2400

#: Ein Bau belegt neben der vorigen Datei auch die ungepackten Zeilen: zusammen höchstens so viel mal ihre Größe
PLATZ: Final = 10
_GZIP = re.compile(r"\bgzip\b(?!\s*;\s*q=0(?:\.0+)?\s*(?:,|$))")


def ordner() -> Path:
    return file_cache.cache_root() / "snapshots"


# =============================================================================
# Ausliefern
# =============================================================================


def antwort(
    request: HttpRequest, feed: changes.Feed, form: str, sofort: Callable[[], HttpResponseBase]
) -> HttpResponseBase:
    """
    Snapshot einer Kommune: die fertige Datei, bei kleinen Kommunen ``sofort`` in der Anfrage gebaut, sonst ``503``,
    bis der Worker die Datei gebaut hat.
    """
    zeile = SnapshotDatei.objects.filter(body_id=feed.body_id, form=form).first()
    if zeile is not None and _gilt(zeile, feed):
        fertig = _ausliefern(request, zeile)
        if fertig is not None:
            if zeile.erstellt_at is not None and zeile.erstellt_at < timezone.now() - FRISCH and _worker_bereit():
                anfordern(feed.body_id, form)
            return fertig
    if not _im_worker(feed.body_id):
        return sofort()
    anfordern(feed.body_id, form)
    if request.method == "HEAD":
        # Nennt den Cursor des Feeds und liest den Bestand nicht
        return sofort()
    return busy_response(
        503, "Der Snapshot dieser Kommune entsteht gerade. Bitte in einigen Minuten erneut abrufen.", RETRY_AFTER
    )


def _im_worker(body_id: uuid.UUID) -> bool:
    vorgaenge = OParlPaper.objects.filter(body_id=body_id, deleted=False).order_by()
    return vorgaenge[:GROSS].count() >= GROSS and _worker_bereit()


def _worker_bereit() -> bool:
    """Baut hier jemand, und sieht die Anwendung seine Dateien?"""
    return file_store.shared_store() and queue_served(befehl_ausfuehren.queue_name)


def _gilt(zeile: SnapshotDatei, feed: changes.Feed) -> bool:
    """Darf die Datei noch hinaus: derselbe Abschnitt, nicht zu alt, Cursor gültig, seither nichts zurückgenommen?"""
    if not zeile.datei or zeile.erstellt_at is None or zeile.abschnitt != feed.epoch:
        return False
    if zeile.erstellt_at < timezone.now() - HOECHSTENS:
        return False
    try:
        cursor = changes.decode_cursor(feed.body_id, zeile.cursor, feed.epoch)
    except changes.CursorExpiredError:
        return False
    return not changes.cursor_expired(cursor) and not zurueckgenommen_seit(zeile, feed)


def zurueckgenommen_seit(zeile: SnapshotDatei, feed: changes.Feed) -> bool:
    """Hat der Herausgeber seit dem Stand der Datei etwas zurückgenommen (Moduldokumentation, „Nur Öffentliches“)?"""
    danach = changes.events(feed.body_id, feed.producers).filter(seq__gt=zeile.folgenummer)
    if danach.filter(operation=Operation.REDACT).exists():
        return True
    if danach.filter(type=changes.DEPUBLISHED, payload__reason__in=sorted(DEPUBLISHED_REASONS)).exists():
        return True
    return _ruecknahmen(feed.body_id) != zeile.ruecknahmen


def _umfang(body_id: uuid.UUID) -> dict[type[Any], Q]:
    """Objekte, die ein Snapshot der Kommune enthalten kann, in einer eigenen Zeile oder eingebettet."""
    eigene, vorgang, sitzung = Q(body_id=body_id), Q(paper__body_id=body_id), Q(meeting__body_id=body_id)
    return {
        OParlLegislativeTerm: OParlLegislativeTerm.of_body(body_id),
        OParlOrganization: eigene,
        OParlPerson: eigene,
        # Person der einen, Gremium der anderen Kommune: Die Mitgliedschaft steht bei beiden
        OParlMembership: Q(person__body_id=body_id) | Q(organization__body_id=body_id),
        OParlMeeting: eigene,
        OParlAgendaItem: sitzung,
        OParlPaper: eigene,
        OParlConsultation: eigene | vorgang,
        OParlFile: eigene | vorgang | sitzung,
        OParlLocation: eigene,
    }


def _ruecknahmen(body_id: uuid.UUID) -> str:
    """Kennwert der Objekte der Kommune, die der Herausgeber zurückgenommen hat. Markiert sind wenige Zeilen."""
    kennwert = hashlib.sha256()
    for modell, umfang in _umfang(body_id).items():
        markiert = modell._default_manager.filter(umfang, withdrawn_q()).order_by().values_list("pk", flat=True)
        for kennung in sorted(set(markiert)):
            kennwert.update(f"{modell.__name__}:{kennung};".encode())
    return kennwert.hexdigest()


def _ausliefern(request: HttpRequest, zeile: SnapshotDatei) -> HttpResponseBase | None:
    """Datei übertragen, gepackt oder – ohne ``gzip`` beim Abnehmer – beim Lesen entpackt; ``None``: Sie fehlt."""
    pfad = ordner() / zeile.datei
    gepackt = _GZIP.search(request.headers.get("Accept-Encoding", "").lower()) is not None
    # Erst ohne die Datei: 304 und HEAD brauchen sie nicht
    kopf = _kopfzeilen(HttpResponse(content_type=CONTENT_TYPE), zeile, gepackt)
    if not pfad.is_file():
        return None
    bedingt = conditional(request, kopf)
    if bedingt is not kopf or request.method == "HEAD":
        return bedingt
    try:
        datei = pfad.open("rb") if gepackt else cast("IO[bytes]", gzip.open(pfad, "rb"))  # noqa: SIM115 – die Antwort schließt sie
    except FileNotFoundError:
        return None
    return _kopfzeilen(stream(request, datei), zeile, gepackt)


def _kopfzeilen(response: HttpResponseBase, zeile: SnapshotDatei, gepackt: bool) -> HttpResponseBase:
    response[CURSOR_HEADER] = zeile.cursor
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Expose-Headers"] = f"{CURSOR_HEADER}, Content-Length, ETag"
    # Aufbewahren ja, vor der Wiederverwendung aber nachfragen: So wirkt eine Rücknahme sofort
    response["Cache-Control"] = "no-cache"
    response["Vary"] = "Accept-Encoding"
    kennung = zeile.datei.split(".", 1)[0].rsplit("-", 1)[-1]
    response["ETag"] = f'"{kennung}-gzip"' if gepackt else f'"{kennung}"'
    if gepackt:
        response["Content-Encoding"] = "gzip"
        response["Content-Length"] = str(zeile.groesse)
    return response


# =============================================================================
# Anfordern
# =============================================================================


def anfordern(body_id: uuid.UUID, form: str) -> bool:
    """Bau vormerken und einreihen; ``False``: Er ist schon vorgemerkt."""
    jetzt = timezone.now()
    zeile, neu = SnapshotDatei.objects.get_or_create(body_id=body_id, form=form, defaults={"angefordert_at": jetzt})
    if not neu:
        offen = SnapshotDatei.objects.filter(pk=zeile.pk, angefordert_at__isnull=True)
        if not offen.update(angefordert_at=jetzt):
            return False
    einreihen()
    return True


def einreihen() -> None:
    """Befehl zur nächsten vollen Minute einreihen; alle Anforderungen bis dahin teilen sich diesen Auftrag."""
    minute = timezone.now().replace(second=0, microsecond=0) + timedelta(minutes=1)
    journal_backend().enqueue_once(
        befehl_ausfuehren, f"{BEFEHL}:{minute:%Y%m%d%H%M}", [BEFEHL, [], ZEITGRENZE], {}, run_after=minute
    )


# =============================================================================
# Bauen und aufräumen (Worker)
# =============================================================================

#: Inhalt und Form eines Snapshots nach Kommune und Form; ``None``: Es gibt für die Kommune (jetzt) keinen
Quelle = Callable[[uuid.UUID, str], tuple[Snapshot, Frame] | None]


def offene_bauen(quelle: Quelle, *, budget: float = BUDGET) -> Counter[str]:
    """
    Angeforderte Snapshots nacheinander bauen, älteste Anforderung zuerst, bis keiner mehr offen oder ``budget``
    (Sekunden) verbraucht ist. Ein gescheiterter bleibt vorgemerkt; der Zeitplan reiht ihn wieder ein.
    """
    ergebnis: Counter[str] = Counter()
    gescheitert: list[int] = []
    ende = time.monotonic() + budget
    while time.monotonic() < ende:
        offen = SnapshotDatei.objects.filter(angefordert_at__isnull=False).exclude(pk__in=gescheitert)
        zeile = offen.order_by("angefordert_at", "pk").first()
        if zeile is None:
            break
        try:
            ergebnis["gebaut" if bauen(zeile, quelle) else "entfallen"] += 1
        except Exception:
            logger.exception("Snapshot %s der Kommune %s nicht gebaut", zeile.form, zeile.body_id)
            gescheitert.append(zeile.pk)
            ergebnis["gescheitert"] += 1
    return ergebnis


def bauen(zeile: SnapshotDatei, quelle: Quelle) -> bool:
    """Einen Snapshot bauen und die Datei austauschen; ``False``: Für die Kommune gibt es keinen, die Zeile entfällt."""
    gefunden = quelle(zeile.body_id, zeile.form)
    if gefunden is None:
        _entfernen(zeile)
        return False
    snapshot, form = gefunden
    if not file_cache.has_room_for(PLATZ * zeile.groesse):
        raise OSError("Zu wenig Platz in der Dokumentablage (FILE_CACHE_MIN_FREE_GB)")
    start = time.monotonic()
    # Vor dem Lesen: Was danach festgeschrieben wird, ändert den Kennwert, gleich ob es in der Datei steht
    ruecknahmen = _ruecknahmen(zeile.body_id)
    ordner().mkdir(parents=True, exist_ok=True)
    name = f"{zeile.body_id}-{zeile.form}-{uuid.uuid4().hex}.ndjson.gz"
    teil = ordner() / f"{name}.part"
    try:
        with tempfile.TemporaryFile(dir=ordner()) as zwischen, teil.open("wb") as ziel:
            stand, objekte = pack(snapshot, form, ziel, zwischen)
        teil.chmod(file_store.FILE_MODE)
        groesse = teil.stat().st_size
        os.replace(teil, ordner() / name)
    finally:
        teil.unlink(missing_ok=True)
    bisher = zeile.datei
    ersetzt = SnapshotDatei.objects.filter(pk=zeile.pk).update(
        angefordert_at=None,
        erstellt_at=stand.created,
        cursor=stand.cursor,
        folgenummer=stand.seq,
        abschnitt=snapshot.feed.epoch,
        ruecknahmen=ruecknahmen,
        objekte=objekte,
        groesse=groesse,
        datei=name,
    )
    _loeschen(bisher)
    if not ersetzt:
        # Die Kommune ist währenddessen gelöscht worden
        _loeschen(name)
        return False
    logger.info(
        "Snapshot %s der Kommune %s: %d Objekte, %.1f MB gepackt, %.0f s",
        zeile.form,
        zeile.body_id,
        objekte,
        groesse / 1024 / 1024,
        time.monotonic() - start,
    )
    return True


def _entfernen(zeile: SnapshotDatei) -> None:
    SnapshotDatei.objects.filter(pk=zeile.pk).delete()
    _loeschen(zeile.datei)


def _loeschen(name: str) -> None:
    """Datei entfernen. Wer sie gerade überträgt, liest zu Ende; was sich nicht löschen lässt, holt ``pflegen`` nach."""
    if not name:
        return
    try:
        (ordner() / name).unlink(missing_ok=True)
    except OSError:
        logger.warning("Snapshot-Datei %s lässt sich noch nicht entfernen", name, exc_info=True)


def pflegen() -> int:
    """
    Abgelaufene Snapshots und Reste abgebrochener Läufe entfernen, liegen gebliebene Anforderungen wieder einreihen;
    Rückgabe: Zahl der entfernten Dateien.
    """
    entfernt = 0
    for zeile in SnapshotDatei.objects.filter(erstellt_at__lt=timezone.now() - HOECHSTENS):
        # Nur diesen Stand: Inzwischen kann der Worker eine neue Datei eingetragen haben. Eine offene Anforderung bleibt
        stand = SnapshotDatei.objects.filter(pk=zeile.pk, datei=zeile.datei)
        if not stand.filter(angefordert_at__isnull=True).delete()[0] and not stand.update(datei="", erstellt_at=None):
            continue
        _loeschen(zeile.datei)
        entfernt += 1
    if ordner().is_dir():
        bekannt = set(SnapshotDatei.objects.exclude(datei="").values_list("datei", flat=True))
        # Eine Datei entsteht kurz vor ihrer Zeile; erst nach der Zeitgrenze eines Laufs ist sie sicher ein Rest
        alt = time.time() - 2 * ZEITGRENZE
        for eintrag in os.scandir(ordner()):
            if eintrag.name not in bekannt and eintrag.is_file() and eintrag.stat().st_mtime < alt:
                Path(eintrag.path).unlink(missing_ok=True)
                entfernt += 1
    if SnapshotDatei.objects.filter(angefordert_at__isnull=False).exists():
        einreihen()
    return entfernt
