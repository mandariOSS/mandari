# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dateien an Dokumenten der Fraktion als Befehle (Issue #1590): Dokumente aus PDF oder DOCX übernehmen, Anhänge
hochladen, umbenennen und entfernen.

- ``work.document.import`` (Recht „Anträge erstellen“): je Datei ein neues Dokument mit dem Text und der Datei als
  Anhang (``apps/work/motions/import_service.py``). Eine Datei, die sich nicht lesen lässt, verhindert die anderen
  nicht; die Quittung nennt je Datei das Dokument oder einen Fehler als Code, dazu Hinweise als Code mit Seitenzahlen.
- ``work.document_attachment.create``, ``.rename`` und ``.delete`` (Recht „Anträge bearbeiten“ und das Bearbeitungsrecht
  am Dokument, ``Motion.can_edit`` ohne Status-Sperre): Anhänge nach ``apps/work/motions/attachments.py``. Hat das
  Dokument schon ``MAX_ATTACHMENTS`` Anhänge, nennt die Quittung die übrigen Dateien unter ``over_limit``.

Dateien gehen als Anlagen des Befehls mit (``formulare.anlagen`` und ``formulare.dateien``), über die Schnittstelle als
Teile ``attachment`` einer Anfrage mit ``multipart/form-data``. Dateityp und Größe prüft der Befehl mit derselben
Regel wie die Seite; eine ungeeignete Datei ergibt 422 an ihrer Stelle im Inhalt (die Seite lässt sie vorher mit
Hinweis weg). Das Prüfprotokoll nennt Dokumente und Anhänge nie mit Titel oder Dateinamen.
"""

from __future__ import annotations

import contextlib
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..motions import attachments
from ..motions.import_service import ablehnungsgrund, motion_import_service
from ..motions.models import Motion, MotionDocument
from ..motions.services import FremdeAuswahlError, document_type_for
from . import Kontext, befehl, formulare
from .antraege import DOKUMENT, KEIN_ZUGRIFF, bearbeitbar, dokument

IMPORTIEREN: Final = "work.document.import"
ANHAENGEN: Final = "work.document_attachment.create"
UMBENENNEN: Final = "work.document_attachment.rename"
ENTFERNEN: Final = "work.document_attachment.delete"

ANHANG_UNBEKANNT: Final = "Der Anhang ist nicht bekannt."
ANHANG: Final = "Anhang eines Dokuments"
#: Felder des Inhalts mit den Dateien
DATEIEN: Final = "files"


def _ungeeignete(dateien: list[Any], pruefung: Any) -> None:
    """422 mit der Stelle jeder Datei, die die Prüfung der Seite nicht besteht (Dateityp, Größe)."""
    fehler = [(f"/{DATEIEN}/{nummer}", grund) for nummer, datei in enumerate(dateien) if (grund := pruefung(datei))]
    if fehler:
        raise CommandError.rules(fehler)


def _ergebnis(nummer: int, ergebnis: Any) -> dict[str, Any]:
    """Eintrag der Quittung je Datei: Dokument oder Fehler als Code, Hinweis als Code mit Seitenzahlen."""
    eintrag: dict[str, Any] = {"index": nummer}
    if ergebnis.success and ergebnis.motion is not None:
        eintrag["document"] = str(ergebnis.motion.pk)
    else:
        eintrag["error"] = ergebnis.error_code
    if ergebnis.notice_code:
        eintrag["notice"] = dict(ergebnis.notice_code)
    return eintrag


@befehl(IMPORTIEREN, recht="motions.create")
def importieren(kontext: Kontext) -> HandlerResult:
    """Je Datei (PDF oder DOCX) ein neues Dokument; die Quittung nennt je Datei Dokument oder Fehler."""
    dateien = formulare.dateien(kontext, DATEIEN)
    _ungeeignete(dateien, ablehnungsgrund)
    # Ein fremder oder unbekannter Dokumenttyp bleibt wie bisher unbeachtet
    dokumenttyp = None
    with contextlib.suppress(FremdeAuswahlError):
        dokumenttyp = document_type_for(kontext.organization, kontext.inhalt.get("document_type") or "")
    ergebnisse = motion_import_service.import_multiple_files(
        files=dateien,
        organization=kontext.organization,
        author=kontext.membership,
        motion_type=dokumenttyp,
        visibility=kontext.inhalt.get("visibility", "private"),
    )
    eintraege = [_ergebnis(nummer, ergebnis) for nummer, ergebnis in enumerate(ergebnisse)]
    for ergebnis in ergebnisse:
        if ergebnis.success and ergebnis.motion is not None:
            kontext.protokoll("create", ergebnis.motion, beschreibung=DOKUMENT, importiert=True)
    return kontext.quittung(
        kontext.organization,
        documents=[eintrag["document"] for eintrag in eintraege if "document" in eintrag],
        files=eintraege,
    )


@befehl(ANHAENGEN, recht="motions.edit")
def anhaengen(kontext: Kontext) -> HandlerResult:
    """Dateien an das Dokument hängen; was über die Höchstzahl der Anhänge hinausgeht, nennt ``over_limit``."""
    motion = bearbeitbar(kontext, sperren=True)
    dateien = formulare.dateien(kontext, DATEIEN)
    _ungeeignete(dateien, attachments.pruefen)
    angelegt, voll = attachments.add_attachments(motion, kontext.membership, dateien)
    for anhang in angelegt:
        kontext.protokoll("create", anhang, beschreibung=ANHANG)
    return kontext.quittung(motion, attachments=[str(anhang.pk) for anhang in angelegt], over_limit=voll)


def _anhang(kontext: Kontext) -> MotionDocument:
    """Anhang eines Dokuments der Organisation, das die Person bearbeiten darf (sonst 404 bzw. 403)."""
    anhang: MotionDocument = kontext.hole(
        MotionDocument,
        kontext.inhalt["document_attachment"],
        meldung=ANHANG_UNBEKANNT,
        sperren=True,
        motion__organization=kontext.organization,
    )
    motion: Motion = dokument(kontext, anhang.motion_id)
    if not motion.can_edit(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_ZUGRIFF)
    return anhang


@befehl(UMBENENNEN, recht="motions.edit")
def umbenennen(kontext: Kontext) -> HandlerResult:
    """Anzeigenamen ändern; die Endung bleibt, sie bestimmt Typ und Auslieferung."""
    anhang = _anhang(kontext)
    fehler = attachments.rename_attachment(anhang, str(kontext.inhalt["filename"]))
    if fehler:
        raise CommandError.rule(fehler, "filename")
    kontext.protokoll("update", anhang, beschreibung=ANHANG)
    return kontext.quittung(anhang, document=str(anhang.motion_id))


@befehl(ENTFERNEN, recht="motions.edit")
def entfernen(kontext: Kontext) -> HandlerResult:
    """Anhang entfernen; die Datei im Speicher erst nach dem Festschreiben."""
    anhang = _anhang(kontext)
    quittung = kontext.quittung(anhang, document=str(anhang.motion_id))
    kontext.protokoll("delete", anhang, beschreibung=ANHANG)
    attachments.delete_attachment(anhang)
    return quittung
