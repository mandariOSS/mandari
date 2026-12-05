# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Live-Bearbeitung im Dokumenteditor als Befehl (Issue #1590, ``docs/adr/20261128-api-first-ohne-ausnahme.md``).

Die WebSocket-Verbindung des Editors (:mod:`apps.work.motions.consumers`) sichert über ``work.document.save_live``:
Zustand des gemeinsamen Editors (Yjs) und den Text daraus. Anders als ``work.document.save`` (Formular, Schnittstelle)
ohne Konfliktprüfung, weil der gemeinsame Editor die Änderungen zusammenführt, und ohne Aufforderung zum Neuladen;
Fassungen höchstens alle ``LIVE_FASSUNG_ABSTAND`` Sekunden und beim Schließen der letzten Verbindung (``final``).
Wie das Speichern des Textes steht das Sichern nicht im Prüfprotokoll; seine Geschichte sind die Fassungen.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import logging
from typing import Any, Final, cast

from django.db import transaction
from django.utils import timezone

from apps.work.sanitize import sanitize_editor_html
from hub.commands import CommandError, HandlerResult

from ..motions.models import Motion, MotionRevision, content_fingerprint
from ..motions.services import lock_for_save
from . import Kontext, befehl
from .antraege import KEINE_BERECHTIGUNG, zugaengliches_dokument

logger = logging.getLogger("apps.work.motions")

LIVE_SICHERN: Final = "work.document.save_live"
#: Fassung aus der Live-Bearbeitung
LIVE_FASSUNG: Final = "Automatische Sicherung (Kollaboration)"
#: Fassungen aus der Live-Bearbeitung höchstens in diesem Abstand (Sekunden), außer beim Schließen der letzten Verbindung
LIVE_FASSUNG_ABSTAND: Final = 600
ZUSTAND_UNGUELTIG: Final = "Der Zustand des Editors ist nicht lesbar."


#: Nur die Person selbst (eigene Oberfläche), nie eine Anwendung: Ohne Konfliktprüfung überschriebe sie die verbundenen
#: Editoren; Anwendungen speichern mit ``work.document.save``
@befehl(LIVE_SICHERN, recht="motions.view", gaeste=True, nur_person=True)
def live_sichern(kontext: Kontext) -> HandlerResult:
    """
    Stand der Live-Bearbeitung sichern: Zustand des gemeinsamen Editors (``state``) und Text (``content``). Ohne
    Konfliktprüfung (der gemeinsame Editor führt zusammen) und ohne Neuladen; eine Fassung höchstens alle
    ``LIVE_FASSUNG_ABSTAND`` Sekunden, mit ``final`` (letzte Verbindung schließt) sofort.

    Zustand und Text sichert nur, wer in der Live-Bearbeitung die Stufe Bearbeiten hat (``get_collab_access_level``,
    mit Status-Sperre): vor dem Bereinigen geprüft und noch einmal unter der Zeilensperre. Das gilt auch für Mitglieder
    anderer Organisationen über eine Freigabe an ihre Organisation (Issue #582): Wird sie entzogen, herabgestuft oder
    läuft sie ab, lehnt schon das nächste Sichern ab. ``final`` allein ändert
    keinen Inhalt; dafür genügt Zugriff auf das Dokument, auch wenn es inzwischen gesperrt ist (Fassung zum Stand der
    Freigabe oder Einreichung).
    """
    zustand: bytes | None = None
    if roh := kontext.inhalt.get("state"):
        try:
            zustand = base64.b64decode(str(roh), validate=True)
        except (ValueError, binascii.Error):
            raise CommandError.rule(ZUSTAND_UNGUELTIG, "state") from None
    text = kontext.inhalt.get("content")
    schreibt = zustand is not None or text is not None
    # Auch ein Dokument einer anderen Organisation, das mit der eigenen geteilt ist (Stufe Bearbeiten, Issue #582)
    gefunden = zugaengliches_dokument(kontext, abfrage=Motion.objects.defer(*Motion.YJS_FIELDS))
    if not _darf(gefunden, kontext.membership, schreibt=schreibt):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    # Bereinigt wird vor der Zeilensperre (Positivliste des Editors, apps/work/sanitize.py)
    neu = sanitize_editor_html(str(text)) if text is not None else None
    # Frisch und gesperrt: Wird das Dokument inzwischen freigegeben oder eingereicht, wartet der Statuswechsel, und
    # die Stufe gilt für diesen Stand (Status-Sperre, nur ``motions.edit_all`` schreibt dann weiter)
    motion = lock_for_save(gefunden)
    if not _darf(motion, kontext.membership, schreibt=schreibt):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    try:
        alt = motion.get_content_decrypted() or ""
    except Exception:
        alt = ""
    felder: list[str] = []
    if zustand is not None:
        motion.set_yjs_state(zustand)
        felder += Motion.YJS_FIELDS
    geaendert = bool(neu) and neu != alt
    if geaendert:
        cast(Any, motion).set_content_encrypted(neu)
        felder.append("content_encrypted")
    if felder:
        motion.save(update_fields=[*felder, "updated_at"])
    gespeichert = neu if neu else alt
    if geaendert or kontext.inhalt.get("final"):
        _live_fassung(motion, gespeichert, kontext.membership, sofort=bool(kontext.inhalt.get("final")))
    return kontext.quittung(motion, content_hash=content_fingerprint(gespeichert) if text is not None else None)


def _darf(motion: Motion, membership: Any, *, schreibt: bool) -> bool:
    """Schreiben: Stufe Bearbeiten in der Live-Bearbeitung; nur Fassung beim Verbindungsende: Zugriff genügt."""
    stufe = motion.get_collab_access_level(membership)
    return stufe == "edit" if schreibt else stufe is not None


def _live_fassung(motion: Motion, inhalt: str, membership: Any, *, sofort: bool) -> None:
    """
    Fassung aus der Live-Bearbeitung, wenn seit der letzten ``LIVE_FASSUNG_ABSTAND`` Sekunden vergangen sind (``sofort``:
    ohne Wartezeit) und sich der Text seitdem geändert hat. Scheitert sie, bleibt das Sichern gültig.
    """
    if not inhalt:
        return
    letzte = motion.revisions.order_by("-created_at").first()
    if letzte is not None:
        if not sofort and (timezone.now() - letzte.created_at).total_seconds() < LIVE_FASSUNG_ABSTAND:
            return
        with contextlib.suppress(Exception):
            if cast(Any, letzte).get_content_decrypted() == inhalt:
                return
    try:
        # Eigener Sicherungspunkt: Scheitert die Fassung, bleibt die Transaktion benutzbar
        with transaction.atomic():
            fassung = MotionRevision(
                motion=motion,
                version=motion.revisions.count() + 1,
                changed_by=membership,
                change_summary=LIVE_FASSUNG,
            )
            cast(Any, fassung).set_content_encrypted(inhalt)
            fassung.save()
    except Exception:
        logger.warning("Fassung aus der Live-Bearbeitung für %s gescheitert", motion.pk, exc_info=True)
