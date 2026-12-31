# SPDX-License-Identifier: AGPL-3.0-or-later
"""
PDF-Fassung von Office-Anlagen (Issue #1774) für die Sitzungsmappe und die Ansicht im Browser.

Umgewandelt wird bei Bedarf, einmal je Inhalt: Das PDF liegt beim Inhalt der Anlage (``SessionFileBlob.pdf``),
verschlüsselt mit eigenem Datenschlüssel. Eine neue Fassung der Anlage hat einen neuen Inhalt und bekommt ihr eigenes
PDF; mit dem Inhalt verschwindet auch das PDF (Aufräumen und Datenschutz-Löschung in ``file_version_service``).

Das Original bleibt die Anlage. Das PDF ist aus ihm abgeleitet: Es steht nicht im Gesamtexport, geht nicht ins DMS und
nicht an die OParl-Schnittstelle. Wer es sehen darf, entscheidet die Anlage.

Kann der Dienst die Datei nicht lesen (beschädigt, mit Kennwort geschützt), merkt sich der Inhalt das
(``pdf_failed_at``). Ist der Dienst nicht erreichbar, versucht es der nächste Abruf noch einmal.
"""

from __future__ import annotations

import logging
from typing import Any, cast

from django.core.files.base import ContentFile, File
from django.utils import timezone

from apps.common import pdf_chromium, pdf_word
from apps.common.pdf_word import ENDUNGEN, WordPdfNichtMoeglichError, endung
from apps.session.dateiverweis import InhaltsverweisDatei
from apps.session.models import SessionFile, SessionFileBlob
from apps.session.services import file_version_service

logger = logging.getLogger(__name__)


class KeinPdfError(Exception):
    """Zu dieser Anlage gibt es keine PDF-Fassung; ``voruebergehend``: Ein späterer Versuch kann gelingen."""

    def __init__(self, *, voruebergehend: bool) -> None:
        super().__init__("vorübergehend" if voruebergehend else "endgültig")
        self.voruebergehend = voruebergehend


def ist_office(name: str) -> bool:
    """Office-Datei nach ihrer Endung?"""
    return endung(name) in ENDUNGEN


def moeglich(name: str) -> bool:
    """Office-Datei, und diese Installation hat einen PDF-Dienst (``GOTENBERG_URL``)?"""
    return ist_office(name) and pdf_chromium.verfuegbar()


def oeffnen(session_file: SessionFile) -> File[Any]:
    """
    PDF-Fassung der Anlage zum Lesen, bei Bedarf erst erzeugt; der Aufrufer schließt sie. ``KeinPdfError``, wenn es
    keine gibt. Ein fehlendes Original im Speicher meldet ``OSError`` wie beim Herunterladen.
    """
    if not moeglich(session_file.name):
        raise KeinPdfError(voruebergehend=ist_office(session_file.name))
    inhalt = _inhalt(session_file)
    if inhalt.pdf_failed_at is not None:
        raise KeinPdfError(voruebergehend=False)
    if inhalt.pdf and (handle := _lesen(inhalt)) is not None:
        return handle
    with cast(InhaltsverweisDatei, session_file.file).lesen() as original:
        daten = original.read()
    try:
        pdf = pdf_word.office_zu_pdf(daten, session_file.name, titel=_titel(session_file))
    except WordPdfNichtMoeglichError as fehler:
        logger.warning("Anlage %s: keine PDF-Fassung (%s)", session_file.pk, fehler)
        if fehler.endgueltig:
            SessionFileBlob.objects.filter(pk=inhalt.pk).update(pdf_failed_at=timezone.now())
        raise KeinPdfError(voruebergehend=not fehler.endgueltig) from fehler
    _ablegen(inhalt, pdf)
    return ContentFile(pdf)


def _titel(session_file: SessionFile) -> str:
    """
    Titel des PDFs: die erste Zeile des Texts. Nicht der Name der Anlage, denn dieselbe Datei kann an einer zweiten
    Anlage mit anderem Namen hängen, und das PDF gehört beiden.
    """
    text = str(session_file.text_content or "").strip()
    return " ".join(text.partition("\n")[0].split())[:120] or "Anlage"


def _inhalt(session_file: SessionFile) -> SessionFileBlob:
    """Inhalt der Anlage; Altbestand ohne Inhaltseintrag wird dabei erfasst (Issue #226)."""
    inhalt = cast(InhaltsverweisDatei, session_file.file).inhalt()
    if inhalt is not None:
        return inhalt
    fassung = file_version_service.ensure_current_version(session_file)
    if fassung is None:
        raise FileNotFoundError(str(session_file.pk))
    return fassung.blob


def _lesen(inhalt: SessionFileBlob) -> File[Any] | None:
    """Abgelegtes PDF; ``None``, wenn es im Speicher fehlt (etwa nach einer Rücksicherung) – dann entsteht es neu."""
    try:
        return cast("File[Any]", cast(Any, inhalt.pdf).lesen())
    except (OSError, ValueError):
        return None


def _ablegen(inhalt: SessionFileBlob, pdf: bytes) -> None:
    """
    PDF beim Inhalt speichern. Haben zwei Abrufe dieselbe Datei umgewandelt, gilt das erste PDF; das eigene verschwindet
    wieder. Dasselbe gilt, wenn der Inhalt inzwischen gelöscht ist.
    """
    alt = str(inhalt.pdf.name or "")
    inhalt.pdf.save("fassung.pdf", ContentFile(pdf), save=False)
    neu = str(inhalt.pdf.name)
    gespeichert = SessionFileBlob.objects.filter(pk=inhalt.pk, pdf=alt, purged_at__isnull=True).update(
        pdf=neu, pdf_schluessel=inhalt.pdf_schluessel, pdf_size=len(pdf)
    )
    file_version_service.release_storage_names([alt] if gespeichert else [neu])
