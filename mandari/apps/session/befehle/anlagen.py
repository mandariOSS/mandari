# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anlagen als Befehle (Issues #25, #226, Befehlsschicht #1589): hochladen, ändern, ersetzen, löschen, Inhalt löschen.

- Das Recht hängt vom Elternobjekt ab: Vorlage „Vorlagen bearbeiten“, Sitzung „Sitzungen bearbeiten“, TOP „Tagesordnung
  bearbeiten“, Anhang eines eingereichten Antrags „Eingang von Anträgen bearbeiten“ (sonst 403). Nichtöffentliche
  Anlagen und Ziele gibt es ohne das passende NÖ-Sichtrecht nicht (404). Die öffentliche Fassung der Niederschrift
  ändert nur deren Ablauf (403).
- Ab der Vorlage zur Freigabe ist der Inhalt einer Vorlage festgeschrieben (409); geprüft wird am gespeicherten Stand
  der Vorlage unter ihrer Zeilensperre, unmittelbar vor dem Schreiben. Ö/NÖ bleibt umstellbar (Datenschutz).
- **Dateien** gehen wie bei der Einreichung als Anlage des Befehls mit (``Command.attachments``): Der Inhalt nennt Name,
  Größe und SHA-256, der Eigentümer prüft, dass die Datei dazu passt, dazu Dateityp, Größe und Virenscan
  (``file_service.validate_upload``). Über die Schnittstelle kommt die Datei als Teil ``attachment`` einer Anfrage
  mit ``multipart/form-data`` (``hub.commands.http``); ohne Datei lehnt der Befehl mit 422 ab.
- **Ablage (Issue #154):** Liegt das Original im DMS oder läuft die Übergabe, ist die Kopie schreibgeschützt: kein
  Umbenennen, kein Löschen (409). Ersetzen legt eine neue Fassung an; danach führt wieder mandari, bis sie übergeben ist.
  Während der Übergabe geht auch das nicht (409). Abgelegte Dokumente (Gremienakte, Ordner) ändert, wer Vorlagen oder
  Sitzungen bearbeiten darf.
- ``session.fileblob.purge``: Datenschutz-Löschung eines gespeicherten Inhalts (Recht „Einstellungen verwalten“), mit
  Grund im Prüfprotokoll.

Gespeichert wird über ``file_version_service`` (Fassungen, Deduplizierung je Mandant); Ereignisse für die Drehscheibe
(Issue #534) entstehen über ``hub_events.track`` im selben Commit.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any, Final

from django.core.files.uploadedfile import UploadedFile

from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..ablage import fuehrung
from ..models import SessionAgendaItem, SessionFile, SessionFileBlob, SessionMeeting, SessionPaper
from ..services import file_service, file_version_service, paper_version_service, vertraulichkeit
from . import Kontext, befehl

HOCHLADEN: Final = "session.file.upload"
AENDERN: Final = "session.file.update"
ERSETZEN: Final = "session.file.replace"
LOESCHEN: Final = "session.file.delete"
INHALT_LOESCHEN: Final = "session.fileblob.purge"

#: Anlagen-Ziel -> benötigtes Bearbeitungsrecht (ein TOP gehört zur Sitzung, auch mit verknüpfter Vorlage)
ZIEL_RECHTE: Final = {"paper": "edit_papers", "meeting": "edit_meetings", "agenda_item": "tagesordnung.bearbeiten"}
#: Mindestens eines davon braucht jede Änderung an Anlagen; das genaue prüft die Fachfunktion am Elternobjekt
BEARBEITEN: Final = ("edit_papers", "edit_meetings", "tagesordnung.bearbeiten", "process_applications")

UNBEKANNT: Final = "Anlage nicht gefunden."
ZIEL_UNBEKANNT: Final = "Das Ziel der Anlage ist nicht bekannt."
INHALT_UNBEKANNT: Final = "Der Inhalt ist nicht bekannt."
FEHLENDES_RECHT: Final = "Fehlende Berechtigung"
DATEI_FEHLT: Final = (
    "Die Datei liegt dem Befehl nicht bei. Über die Schnittstelle kommt sie als Teil „attachment“ einer Anfrage mit "
    "multipart/form-data."
)
DATEI_PASST_NICHT: Final = "Die Datei passt nicht zu Größe und SHA-256 im Inhalt."
GRUND_FEHLT: Final = "Bitte einen Grund für die Löschung angeben."
#: Art der Absage, wenn der Inhalt der Vorlage inzwischen festgeschrieben ist (die Oberfläche bricht dann ab)
FESTGESCHRIEBEN: Final = "festgeschrieben"
#: Art der Absage, wenn das Original im DMS liegt oder die Übergabe läuft (Issue #154)
SCHREIBGESCHUETZT: Final = "schreibgeschuetzt"

_BLOCK: Final = 1024 * 1024


@befehl(HOCHLADEN, eines_von=("edit_papers", "edit_meetings", "tagesordnung.bearbeiten"), im_bereich=True)
def hochladen(kontext: Kontext) -> HandlerResult:
    """Eine Datei als Anlage an Vorlage, Sitzung oder TOP; legt Fassung 1 an (Issue #226)."""
    inhalt = kontext.inhalt
    art = inhalt["target_type"]
    ziel = _ziel(kontext, art, inhalt["target"])
    datei = _datei(kontext)
    _pruefen(datei)
    # Typ aus der (geprüften) Endung – die Angabe des Browsers ist frei wählbar
    mime_type = file_service.mime_type_for_name(datei.name or "")
    session_file = SessionFile(
        tenant=kontext.tenant,
        name=datei.name or "",
        mime_type=mime_type,
        size=datei.size or 0,
        is_public=bool(inhalt.get("is_public")),
        created_by=kontext.session_user,
        text_content=file_service.extract_text(_lesen(datei), mime_type, datei.name or ""),
    )
    setattr(session_file, art, ziel)
    _stufe(kontext, session_file)
    # Speichert Inhalt (dedupliziert) und Anlage, legt Fassung 1 an (Issue #226); Drehscheibe (Issue #534)
    with hub_events.track(kontext.tenant) as tracked:
        # Festschreibung am gespeicherten Stand der Vorlage: Virenscan und Textauslese oben dauern
        _unverschlossen(session_file)
        tracked.file(session_file)
        file_version_service.attach_upload(session_file, datei, user=kontext.session_user)
        vertraulichkeit.gespeichert(session_file, vorher=False, von=kontext.session_user)
    return kontext.quittung(session_file, version=session_file.version)


@befehl(AENDERN, eines_von=BEARBEITEN, im_bereich=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """Name und Ö/NÖ einer Anlage; der Name gehört ab der Freigabe zum festgeschriebenen Inhalt, Ö/NÖ nicht."""
    session_file = _anlage(kontext, kontext.inhalt["file"])
    umbenannt = False
    if "name" in kontext.inhalt:
        name = kontext.texte("name")["name"]
        umbenannt = name != session_file.name
        if umbenannt and paper_version_service.content_locked(session_file.paper):
            raise CommandError.of(409, FESTGESCHRIEBEN, paper_version_service.CONTENT_LOCKED_MESSAGE)
        if umbenannt and fuehrung.schreibgeschuetzt(session_file):
            raise CommandError.of(409, SCHREIBGESCHUETZT, fuehrung.SCHREIBGESCHUETZT)
        session_file.name = name
    if "is_public" in kontext.inhalt:
        # Anhänge eines Antrags bleiben nichtöffentlich, bis sie an einer Vorlage hängen (#584)
        session_file.is_public = bool(kontext.inhalt["is_public"]) and not file_service.is_application_file(
            session_file
        )
    vertraulich_vorher = session_file.is_confidential
    _stufe(kontext, session_file)
    # Drehscheibe (Issue #534): umbenannt, veröffentlicht oder zurückgenommen
    with hub_events.track(kontext.tenant) as tracked:
        if umbenannt:
            # Festschreibung am gespeicherten Stand der Vorlage, unmittelbar vor dem Schreiben
            _unverschlossen(session_file)
        tracked.file(session_file)
        session_file.save()
        vertraulichkeit.gespeichert(session_file, vorher=vertraulich_vorher, von=kontext.session_user)
    return kontext.quittung(
        session_file, is_public=session_file.is_public, is_confidential=session_file.is_confidential
    )


@befehl(ERSETZEN, eines_von=BEARBEITEN, im_bereich=True)
def ersetzen(kontext: Kontext) -> HandlerResult:
    """Neue Fassung einer Anlage; die bisherige bleibt im Verlauf abrufbar. Gleicher Inhalt ändert nichts."""
    session_file = _anlage(kontext, kontext.inhalt["file"])
    if paper_version_service.content_locked(session_file.paper):
        raise CommandError.of(409, FESTGESCHRIEBEN, paper_version_service.CONTENT_LOCKED_MESSAGE)
    if fuehrung.uebergabe_laeuft(session_file):
        raise CommandError.of(409, SCHREIBGESCHUETZT, fuehrung.UEBERGABE_LAEUFT)
    datei = _datei(kontext)
    _pruefen(datei)
    alt_name, alt_version = session_file.name, session_file.version
    mime_type = file_service.mime_type_for_name(datei.name or "")
    text_content = file_service.extract_text(_lesen(datei), mime_type, datei.name or "")
    # Neue Fassung; die bisherige bleibt im Verlauf abrufbar (Issue #226); Drehscheibe (Issue #534)
    with hub_events.track(kontext.tenant) as tracked:
        # Festschreibung am gespeicherten Stand der Vorlage: Virenscan und Textauslese oben dauern
        _unverschlossen(session_file)
        tracked.file(session_file)
        neu = file_version_service.replace_content(
            session_file, datei, user=kontext.session_user, mime_type=mime_type, text_content=text_content
        )
    if neu is None:
        return kontext.quittung(session_file, version=session_file.version, replaced=False)
    # Neue Fassung eines übergebenen Dokuments: mandari führt, bis sie im DMS liegt (Issue #154)
    fuehrung.neue_fassung(session_file)
    kontext.protokoll(
        "replace",
        session_file,
        datei={"alt": alt_name, "neu": session_file.name},
        version={"alt": alt_version, "neu": session_file.version},
    )
    return kontext.quittung(session_file, version=session_file.version, replaced=True)


@befehl(LOESCHEN, eines_von=BEARBEITEN, im_bereich=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Anlage löschen (Prüfprotokoll über das Signal); wer sie öffentlich kannte, erfährt die Rücknahme."""
    session_file = _anlage(kontext, kontext.inhalt["file"])
    if paper_version_service.content_locked(session_file.paper):
        raise CommandError.of(409, FESTGESCHRIEBEN, paper_version_service.CONTENT_LOCKED_MESSAGE)
    if fuehrung.schreibgeschuetzt(session_file):
        raise CommandError.of(409, SCHREIBGESCHUETZT, fuehrung.SCHREIBGESCHUETZT)
    quittung = kontext.quittung(session_file)
    # Drehscheibe (Issue #534): Wer die Anlage öffentlich kannte, erfährt die Rücknahme
    with hub_events.track(kontext.tenant) as tracked:
        # Festschreibung am gespeicherten Stand der Vorlage, unmittelbar vor dem Löschen
        _unverschlossen(session_file)
        tracked.file(session_file)
        session_file.delete()
    return quittung


@befehl(INHALT_LOESCHEN, recht="manage_settings", nur_person=True)
def inhalt_loeschen(kontext: Kontext) -> HandlerResult:
    """
    Inhalt endgültig löschen (Datenschutz), auch aus gesicherten Fassungen. Nicht für den aktuellen Inhalt einer
    Anlage und nicht für die beschlossene Fassung (``file_version_service.purge_blocker``).
    """
    blob = kontext.hole(SessionFileBlob, kontext.inhalt["blob"], meldung=INHALT_UNBEKANNT)
    grund = str(kontext.inhalt.get("reason", "")).strip()
    if not grund:
        raise CommandError.rule(GRUND_FEHLT, "reason")
    try:
        file_version_service.purge_content(blob, user=kontext.session_user, reason=grund)
    except file_version_service.PurgeRefusedError as exc:
        raise CommandError.of(409, "nicht-loeschbar", str(exc)) from None
    return kontext.quittung(blob)


# =============================================================================
# Hilfen
# =============================================================================


def bearbeitungsrecht(session_file: SessionFile) -> str:
    """Benötigtes Bearbeitungsrecht für eine Anlage: das ihres Elternobjekts."""
    if session_file.paper_id:
        return ZIEL_RECHTE["paper"]
    if file_service.is_application_file(session_file):
        return "process_applications"
    return ZIEL_RECHTE["agenda_item" if session_file.agenda_item_id else "meeting"]


def darf_bearbeiten(session_file: SessionFile, rechte: Any) -> bool:
    """
    Bearbeitungsrecht für eine Anlage: das ihres Elternobjekts; abgelegte Dokumente einer Gremienakte oder eines
    Ordners (Issue #154) mit „Vorlagen bearbeiten“ oder „Sitzungen bearbeiten“.
    """
    if session_file.akte_id and not (session_file.paper_id or session_file.meeting_id or session_file.agenda_item_id):
        return bool({"edit_papers", "edit_meetings"} & set(rechte))
    return bearbeitungsrecht(session_file) in rechte


def _anlage(kontext: Kontext, kennung: Any) -> SessionFile:
    """
    Anlage zum Ändern, Ersetzen oder Löschen: Bearbeitungsrecht des Elternobjekts (sonst 403), nichtöffentliche Anlage
    oder Anlage an einem NÖ-Objekt nur mit NÖ-Sichtrecht (sonst 404), nie die öffentliche Fassung der Niederschrift.
    """
    queryset = SessionFile.objects.select_related("paper", "meeting", "agenda_item__meeting")
    session_file: SessionFile = kontext.hole(queryset, kennung, meldung=UNBEKANNT)
    if not darf_bearbeiten(session_file, kontext.rechte):
        raise CommandError.of(403, "keine-berechtigung", FEHLENDES_RECHT)
    if not file_service.non_public_allowed(kontext.rechte, session_file):
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    if file_service.is_public_protocol_file(session_file):
        raise CommandError.of(403, "keine-berechtigung", file_service.PROTOCOL_FILE_MESSAGE)
    return session_file


def _stufe(kontext: Kontext, session_file: SessionFile) -> None:
    """Stufe „vertraulich“ aus dem Inhalt übernehmen (Issue #774)."""
    fehler = vertraulichkeit.stufe_uebernehmen(session_file, kontext.inhalt)
    if fehler:
        raise CommandError.rule(fehler, "is_public")


def _ziel(kontext: Kontext, art: str, kennung: Any) -> Any:
    """Vorlage, Sitzung oder TOP des Mandanten: Bearbeitungsrecht am Ziel (sonst 403), nach der Ö/NÖ-Regel (sonst 404)."""
    recht = ZIEL_RECHTE[art]
    if not kontext.irgendwo(recht):
        raise CommandError.of(403, "keine-berechtigung", FEHLENDES_RECHT)
    queryset: Any
    if art == "paper":
        queryset = SessionPaper.objects.filter(tenant=kontext.tenant)
    elif art == "meeting":
        queryset = SessionMeeting.objects.filter(tenant=kontext.tenant)
    else:
        queryset = SessionAgendaItem.objects.filter(meeting__tenant=kontext.tenant)
    ziel = queryset.visible_to(kontext.rechte).filter(pk=kennung).first()
    if ziel is None:
        raise CommandError.of(404, "nicht-gefunden", ZIEL_UNBEKANNT)
    kontext.bezug(ziel)
    if recht not in kontext.rechte:
        raise CommandError.of(403, "keine-berechtigung", FEHLENDES_RECHT)
    return ziel


def _datei(kontext: Kontext) -> UploadedFile[bytes]:
    """Die Datei des Befehls zur Angabe ``upload`` im Inhalt (Größe und SHA-256 geprüft)."""
    angabe: Mapping[str, Any] = kontext.inhalt["upload"]
    anlagen = kontext.command.attachments
    handle = anlagen.get(angabe["sha256"])
    if handle is None:
        # Eine Datei liegt bei, aber mit anderem Inhalt als angegeben: passt nicht, statt „fehlt“
        raise CommandError.rule(DATEI_PASST_NICHT if anlagen else DATEI_FEHLT, "upload")
    if set(anlagen) != {angabe["sha256"]} or _messen(handle) != (angabe["size"], angabe["sha256"]):
        raise CommandError.rule(DATEI_PASST_NICHT, "upload")
    if isinstance(handle, UploadedFile):
        handle.name = angabe["name"]
        return handle
    return UploadedFile(file=handle, name=angabe["name"], size=angabe["size"])


def _messen(handle: Any) -> tuple[int, str]:
    """Größe und SHA-256 einer Datei; liest sie einmal ganz und setzt sie an den Anfang zurück."""
    digest = hashlib.sha256()
    size = 0
    handle.seek(0)
    for block in iter(lambda: handle.read(_BLOCK), b""):
        digest.update(block)
        size += len(block)
    handle.seek(0)
    return size, digest.hexdigest()


def _lesen(datei: UploadedFile[bytes]) -> bytes:
    data: bytes = datei.read()
    datei.seek(0)
    return data


def _pruefen(datei: UploadedFile[bytes]) -> None:
    """Dateityp, Größe und Virenscan; Absage mit dem Satz der Prüfung."""
    try:
        file_service.validate_upload(datei)
    except file_service.FileValidationError as exc:
        raise CommandError.rule(str(exc), "upload") from None
    except Exception:
        # Der Virenscan meldet einen Befund mit eigener Ausnahme; nach außen nur der feste Satz
        raise CommandError.rule(f"Datei '{datei.name}' wurde vom Virenscan abgelehnt.", "upload") from None


def _unverschlossen(session_file: SessionFile) -> None:
    try:
        file_version_service.ensure_content_unlocked(session_file)
    except file_version_service.ContentLockedError as exc:
        raise CommandError.of(409, FESTGESCHRIEBEN, str(exc)) from None
