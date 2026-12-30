# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Word-Hausvorlagen als Befehle (Issue #1902).

- ``session.documenttemplate.save``: Word-Datei für Einladung, Niederschrift oder Beschlussauszug einer Körperschaft; sie
  ersetzt die bisherige. Geprüft wird alles, was später schiefginge (unbekannte und fehlende Platzhalter, Makros,
  Verweise nach außen); jeder Fehler steht als Satz in der Absage (422). Die Datei geht als Anlage des Befehls mit.
- ``session.documenttemplate.delete``: zurück zum Layout von mandari.

Recht im Mandanten: „Einstellungen verwalten“.
"""

from __future__ import annotations

from typing import Any, Final

from django.core.files.base import ContentFile
from django.db import transaction

from apps.common import wordvorlage
from apps.common.uploads import MB, validate_upload
from hub.commands import CommandError, HandlerResult

from ..models import SessionBody, SessionDocumentTemplate
from ..services import body_service, dokumentvorlagen
from . import Kontext, befehl
from .anlagen import _datei, _lesen

SPEICHERN: Final = "session.documenttemplate.save"
LOESCHEN: Final = "session.documenttemplate.delete"

UNBEKANNT: Final = "Für dieses Dokument ist keine eigene Vorlage hinterlegt."
KOERPERSCHAFT_UNBEKANNT: Final = "Die Körperschaft ist nicht bekannt."
MAX_BYTES: Final = 10 * MB


@befehl(SPEICHERN, recht="manage_settings")
def speichern(kontext: Kontext) -> HandlerResult:
    """Vorlage prüfen und hinterlegen; eine bisherige wird ersetzt."""
    from django.core.exceptions import ValidationError

    art, body = kontext.inhalt["kind"], _koerperschaft(kontext)
    datei = _datei(kontext)
    try:
        validate_upload(datei, allowed=frozenset({".docx"}), max_bytes=MAX_BYTES, bezeichnung="Word-Datei")
    except ValidationError as fehler:
        raise CommandError.rule(" ".join(fehler.messages), "upload") from fehler
    daten = _lesen(datei)
    befund = wordvorlage.pruefen(daten, dokumentvorlagen.ARTEN[art].katalog)
    if befund.fehler:
        raise CommandError.rules([("upload", satz) for satz in befund.fehler])
    vorlage = SessionDocumentTemplate.objects.filter(tenant=kontext.tenant, body=body, kind=art).first()
    if vorlage is None:
        vorlage = SessionDocumentTemplate(tenant=kontext.tenant, body=body, kind=art)
    alt = vorlage.file.name if vorlage.file else ""
    vorlage.name, vorlage.uploaded_by = str(datei.name or "")[:255], kontext.session_user
    vorlage.file = ContentFile(wordvorlage.bereinigen(daten), name="vorlage.docx")
    vorlage.save()
    if alt:
        ablage = vorlage.file.storage
        transaction.on_commit(lambda: ablage.delete(alt))
    kontext.protokoll("update" if alt else "create", vorlage, dokument=vorlage.get_kind_display())
    return kontext.quittung(vorlage, kind=art, warnings=len(befund.hinweise))


@befehl(LOESCHEN, recht="manage_settings")
def loeschen(kontext: Kontext) -> HandlerResult:
    """Eigene Vorlage entfernen; danach gilt wieder das Layout von mandari."""
    vorlage = SessionDocumentTemplate.objects.filter(
        tenant=kontext.tenant, body=_koerperschaft(kontext), kind=kontext.inhalt["kind"]
    ).first()
    if vorlage is None:
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    quittung = kontext.quittung(vorlage, kind=vorlage.kind)
    kontext.protokoll("delete", vorlage, dokument=vorlage.get_kind_display())
    vorlage.delete()
    return quittung


def _koerperschaft(kontext: Kontext) -> SessionBody:
    """Genannte Körperschaft des Mandanten, ohne Angabe die Standardkörperschaft."""
    kennung: Any = kontext.inhalt.get("body")
    if not kennung:
        return body_service.default_body(kontext.tenant)
    body = body_service.bodies(kontext.tenant, include_inactive=True).filter(pk=kennung).first()
    if body is None:
        raise CommandError.rule(KOERPERSCHAFT_UNBEKANNT, "body")
    return body
