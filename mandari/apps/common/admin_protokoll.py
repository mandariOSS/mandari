# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Admin-Protokoll ohne Klartext (Teil von #1695).

Django schreibt bei jeder Änderung im Admin ``str(obj)`` nach ``django_admin_log.object_repr``. Für Modelle mit
verschlüsselten Inhalten stünde dort Klartext (Sitzungstitel, Namen, Betreffe), unverschlüsselt und in jeder
Sicherung. ``einschalten()`` (aus ``CommonConfig.ready``) ersetzt deshalb ``LogEntryManager.log_actions``, über das
``ModelAdmin.log_addition``, ``log_change`` und ``log_deletions`` schreiben: Es trägt für jedes Modell nur Art und
Kennung ein („Sitzung 3f2a…“) und nimmt aus ``change_message`` die Bezeichnungen von Inline-Objekten (etwa eines TOPs,
der auf der Seite der Sitzung angelegt wurde). Den Bestand bereinigt ``manage.py admin_protokoll_neutralisieren``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from django.contrib.admin.models import LogEntry, LogEntryManager
from django.contrib.contenttypes.models import ContentType
from django.db import models

#: Djangos ``log_actions``, bevor ``einschalten`` sie ersetzt (der Test vergleicht die Signatur)
DJANGO_LOG_ACTIONS = LogEntryManager.log_actions

#: Statt der Bezeichnung eines Inline-Objekts in ``change_message`` (eine Kennung steht dort nicht, gelöschte
#: Objekte haben keine mehr)
VERBORGEN = "–"


def neutrale_bezeichnung(modell: type[models.Model] | None, kennung: Any, *, ersatz: str = "Eintrag") -> str:
    """Art und Kennung statt ``str(obj)``, gekürzt auf die Länge von ``object_repr``."""
    art = str(modell._meta.verbose_name) if modell is not None else ersatz
    return (f"{art} {kennung}" if kennung not in (None, "") else art)[:200]


def neutrale_nachricht(nachricht: str | list[Any]) -> str | list[Any]:
    """
    ``change_message`` ohne Bezeichnungen von Inline-Objekten: Bei „hinzugefügt“, „geändert“ und „gelöscht“ nennt
    Django ``str(obj)`` des Inline-Objekts. Der Schlüssel ``object`` bleibt (``LogEntry.get_change_message`` setzt ihn
    ein), sein Wert wird ``VERBORGEN``. Text, der keine solche Liste ist, und unveränderte Listen kommen gleich zurück.
    """
    liste: Any = nachricht
    if isinstance(nachricht, str):
        if not nachricht.lstrip().startswith("["):
            return nachricht
        try:
            liste = json.loads(nachricht)
        except json.JSONDecodeError:
            return nachricht
    if not isinstance(liste, list):
        return nachricht
    geaendert = False
    neu: list[Any] = []
    for teil in liste:
        if isinstance(teil, dict):
            ersetzt = {}
            for art, angaben in teil.items():
                if isinstance(angaben, dict) and angaben.get("object", VERBORGEN) != VERBORGEN:
                    angaben = {**angaben, "object": VERBORGEN}
                    geaendert = True
                ersetzt[art] = angaben
            teil = ersetzt
        neu.append(teil)
    if not geaendert:
        return nachricht
    return json.dumps(neu) if isinstance(nachricht, str) else neu


def _log_actions(
    self: LogEntryManager,
    user_id: Any,
    queryset: Iterable[models.Model],
    action_flag: int,
    change_message: str | list[Any] = "",
    *,
    single_object: bool = False,
) -> LogEntry | list[LogEntry]:
    """Wie ``LogEntryManager.log_actions`` (Django 6.1), aber mit ``neutrale_bezeichnung`` statt ``str(obj)``."""
    change_message = neutrale_nachricht(change_message)
    if isinstance(change_message, list):
        change_message = json.dumps(change_message)
    eintraege = [
        self.model(
            user_id=user_id,
            content_type_id=ContentType.objects.get_for_model(obj, for_concrete_model=False).id,
            object_id=obj.pk,
            object_repr=neutrale_bezeichnung(type(obj), obj.pk),
            action_flag=action_flag,
            change_message=change_message,
        )
        for obj in queryset
    ]
    if len(eintraege) == 1:
        eintraege[0].save()
        return eintraege[0] if single_object else eintraege
    return self.model.objects.bulk_create(eintraege)


def einschalten() -> None:
    """Admin-Protokoll ab jetzt ohne Klartext (einmal beim Start)."""
    LogEntryManager.log_actions = _log_actions  # type: ignore[assignment,method-assign]
