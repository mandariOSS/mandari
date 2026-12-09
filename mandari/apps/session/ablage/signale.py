# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Signale der Ablage (Issue #154), geladen aus ``apps/session/signals.py``.

- Mit einer neuen Vorlage, Sitzung oder einem neuen Gremium entsteht die Akte (``akten.anlegen_fuer``), auf jedem Weg,
  der das Objekt anlegt (Befehle, Import, Demodaten, Übernahme aus einem Antrag).
- Jede gespeicherte oder gelöschte Akte und jedes Dokument einer Akte kommt ins Änderungsprotokoll
  (``aenderungen.vermerken``). Anhänge eingereichter Anträge ohne Vorlage gehören zu keiner Akte und zählen nicht.

Beim Laden von Fixtures (``raw``) passiert nichts, beim Löschen eines ganzen Mandanten auch nicht: Seine Einträge im
Änderungsprotokoll gehen mit ihm (ein neuer Eintrag während der Kaskade verwiese auf den gelöschten Mandanten).
"""

from __future__ import annotations

from typing import Any

from django.db.models.signals import post_delete, post_save

from apps.session.audit import is_tenant_deleting
from apps.session.models import SessionAkte, SessionFile, SessionMeeting, SessionOrganization, SessionPaper

from . import aenderungen, akten


def akte_anlegen(sender: Any, instance: Any, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    if created and not raw:
        akten.anlegen_fuer(instance)


def akte_gespeichert(sender: Any, instance: SessionAkte, raw: bool = False, **kwargs: Any) -> None:
    if not raw:
        aenderungen.vermerken(instance.tenant_id, aenderungen.AKTE, instance.pk)


def akte_geloescht(sender: Any, instance: SessionAkte, **kwargs: Any) -> None:
    if is_tenant_deleting(instance.tenant_id):
        return
    aenderungen.vermerken(instance.tenant_id, aenderungen.AKTE, instance.pk, aenderungen.GELOESCHT)


def _in_akte(datei: SessionFile) -> bool:
    return bool(datei.paper_id or datei.meeting_id or datei.agenda_item_id or datei.akte_id)


def dokument_gespeichert(sender: Any, instance: SessionFile, raw: bool = False, **kwargs: Any) -> None:
    if not raw and _in_akte(instance):
        aenderungen.vermerken(instance.tenant_id, aenderungen.DOKUMENT, instance.pk)


def dokument_geloescht(sender: Any, instance: SessionFile, **kwargs: Any) -> None:
    if _in_akte(instance) and not is_tenant_deleting(instance.tenant_id):
        aenderungen.vermerken(instance.tenant_id, aenderungen.DOKUMENT, instance.pk, aenderungen.GELOESCHT)


for _modell in (SessionPaper, SessionMeeting, SessionOrganization):
    post_save.connect(akte_anlegen, sender=_modell, dispatch_uid=f"session_ablage_akte_{_modell.__name__}")
post_save.connect(akte_gespeichert, sender=SessionAkte, dispatch_uid="session_ablage_akte_gespeichert")
post_delete.connect(akte_geloescht, sender=SessionAkte, dispatch_uid="session_ablage_akte_geloescht")
post_save.connect(dokument_gespeichert, sender=SessionFile, dispatch_uid="session_ablage_dokument_gespeichert")
post_delete.connect(dokument_geloescht, sender=SessionFile, dispatch_uid="session_ablage_dokument_geloescht")
