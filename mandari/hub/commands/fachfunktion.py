# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsame Bausteine für die Fachfunktionen der Module (``docs/adr/20261128-api-first-ohne-ausnahme.md``).

Session (``apps.session.befehle``) und Work (``apps.work.befehle``) haben je einen eigenen ``Kontext`` mit ihrem
Mandanten und ihrem Rechtemodell. Was dabei gleich ist, steht hier einmal:

- ``person_aus``: Kennung der Person aus dem Auslöser ``user:<id>``.
- ``hole_im_mandanten``: Objekt nur im Mandanten des Befehls, sonst 404 (Mandantentrennung).
- ``texte_aus``: Textfelder ohne Leerraum am Rand; nur Leerraum ergibt 422 am Feld.
- ``quittung_fuer``: Quittung mit der Kennung des Objekts.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Final

from django.core.exceptions import ImproperlyConfigured
from django.db import models

from .problems import CommandError
from .types import HandlerResult

#: Auslöser einer Person (``hub.commands.oberflaeche.ausfuehren``, Schnittstelle)
PERSON_PREFIX: Final = "user:"
#: Feste Meldungen (nie mit Werten aus dem Inhalt)
NUR_LEERZEICHEN: Final = "darf nicht nur aus Leerzeichen bestehen"
LEERE_ANGABE: Final = "Bitte die Angaben prüfen."


def person_aus(actor_ref: str | None) -> uuid.UUID | None:
    """Kennung der Person aus ``user:<uuid>``; ``None`` für andere Auslöser oder eine ungültige Kennung."""
    if not actor_ref or not actor_ref.startswith(PERSON_PREFIX):
        return None
    try:
        return uuid.UUID(actor_ref.removeprefix(PERSON_PREFIX))
    except ValueError:
        return None


def hole_im_mandanten(
    modell: type[models.Model] | models.QuerySet[Any],
    kennung: Any,
    *,
    feld: str,
    mandant: Any,
    meldung: str,
    sperren: bool = False,
    bezug: Mapping[str, Any] | None = None,
) -> Any:
    """
    Objekt mit der Kennung im Mandanten des Befehls, sonst 404 mit ``meldung``.

    Ohne ``bezug`` filtert es über das Feld ``feld`` des Modells (``tenant``, ``organization``); Modelle ohne dieses
    Feld nennen den Weg zum Mandanten selbst (etwa ``{"meeting__tenant": mandant}``). ``sperren`` sperrt die Zeile
    bis zum Ende des Befehls.
    """
    abfrage = modell.all() if isinstance(modell, models.QuerySet) else modell._default_manager.all()
    filter_ = dict(bezug or {})
    if not filter_:
        if not any(f.name == feld for f in abfrage.model._meta.get_fields()):
            raise ImproperlyConfigured(
                f"{abfrage.model.__name__} hat kein Feld {feld}: Bezug zum Mandanten angeben "
                f"(Weg über ein verbundenes Objekt bis zu {feld})"
            )
        filter_ = {feld: mandant}
    if sperren:
        abfrage = abfrage.select_for_update(of=("self",))
    gefunden = abfrage.filter(pk=kennung, **filter_).first()
    if gefunden is None:
        raise CommandError.of(404, "nicht-gefunden", meldung)
    return gefunden


def texte_aus(inhalt: Mapping[str, Any], felder: tuple[str, ...]) -> dict[str, str]:
    """
    Die genannten Textfelder des Inhalts ohne Leerraum am Rand, soweit vorhanden.

    Ein Feld, das nur aus Leerraum besteht, ergibt 422 mit dem Feld (der Vertrag prüft nur die Länge).
    """
    werte = {name: str(inhalt[name]).strip() for name in felder if name in inhalt}
    leer = {name: NUR_LEERZEICHEN for name, wert in werte.items() if not wert}
    if leer:
        raise CommandError.invalid(LEERE_ANGABE, leer)
    return werte


def quittung_fuer(objekt: Any, **daten: Any) -> HandlerResult:
    """Quittung mit der Kennung des Objekts; ``daten`` nur Kennungen und Codes, nie Inhalte."""
    kennung = objekt.pk
    return HandlerResult(
        reference=str(kennung),
        aggregate_id=kennung if isinstance(kennung, uuid.UUID) else None,
        data=daten,
    )
