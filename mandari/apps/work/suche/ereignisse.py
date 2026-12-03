# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignis ``work.content.changed`` (Issue #1698): Work meldet jede Änderung an einem durchsuchbaren Inhalt in das
Journal der Drehscheibe; das Abonnement ``work.suche`` (``abonnement``) hält damit den Suchindex aktuell.

Gemeldet wird über Signale (``post_save``, ``post_delete`` der Modelle aus ``arten.QUELLEN``; ein Punkt der
Checkliste meldet seine Aufgabe). Das ist die lose Kopplung, für die Signale erlaubt sind (Engineering-Standards,
Abschnitt 1): Keine Fachfunktion muss an den Index denken. Das Ereignis entsteht in der Transaktion der Änderung
(als Sicherungspunkt) bzw. direkt danach, wenn keine offen ist. Es nennt nur Organisation, Art und Kennung; der
Inhalt bleibt in der Datenbank. Scheitert das Melden, bleibt die Änderung bestehen (Protokolleintrag); der nächste
Aufbau (``work_suchindex aufbauen``) holt es nach.

Nur mit ``WORK_SUCHE=aktiv`` (beim Start, wie das Abonnement); sonst verbindet Work keine Signale und schreibt kein
Ereignis. Änderungen, die ``QuerySet.update`` statt ``save`` schreiben (Notizen der Fraktions-TOPs,
``faction/sitzung.py`` und ``faction/kette.py``; Umhängen an neu veröffentlichte RIS-Objekte, ``ris/verknuepfungen.py``),
melden sich selbst über ``melden`` bzw. ``melden_fuer``.

Rechte ändern sich ohne Ereignis an diesem Inhalt (Freigabe, Rolle, Vereidigung): Die Suche prüft sie bei jeder
Anfrage neu (``arten``), das Ereignis ist dafür nicht nötig.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any, Final

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models.signals import post_delete, post_save

from apps.events import CanonicalRef, publish, tenant_ref

from . import arten

logger = logging.getLogger(__name__)

TYP: Final = "work.content.changed"
VERSION: Final = 1

#: Kanonischer Typ des Aggregats; sonst der Name des Modells
AGGREGATE: Final[dict[str, str]] = {"work.motion": "Document", "work.motiondocument": "DocumentFile"}
#: Felder, deren Änderung den Index nicht berührt: Speichert ein Aufruf nur sie (``update_fields``), entfällt das
#: Ereignis (der Editor speichert seinen Zustand laufend)
OHNE_INHALT: Final = frozenset(
    {
        "yjs_document_encrypted",
        "yjs_document_legacy",
        "meta_version",
        "updated_at",
        "notes_updated_at",
        "reminder_date",
        "position",
        "order",
        "invitation_sent",
        "invitation_sent_at",
        "reminder_sent_at",
        "rsvp_reminder_sent_at",
        "agenda_reminder_sent_at",
    }
)


def aktiv() -> bool:
    return str(getattr(settings, "WORK_SUCHE", "aus")) == "aktiv"


def _organization_id(instance: Any, quelle: arten.Quelle) -> Any:
    """Organisation entlang ``org_pfad`` (``motion__organization`` → ``instance.motion.organization_id``)."""
    teile = quelle.org_pfad.split("__")
    objekt = instance
    try:
        for teil in teile[:-1]:
            objekt = getattr(objekt, teil)
    except ObjectDoesNotExist:
        return None
    return getattr(objekt, f"{teile[-1]}_id", None) if objekt is not None else None


def melden(instance: Any, *, geloescht: bool) -> bool:
    """``work.content.changed`` zu einem Objekt schreiben; ``True``, wenn geschrieben."""
    if not aktiv():
        return False
    quelle = arten.quelle_fuer(instance)
    if quelle is None:
        return False
    organization_id = _organization_id(instance, quelle)
    if organization_id is None:
        return False
    try:
        with transaction.atomic():
            publish(
                TYP,
                version=VERSION,
                aggregate=CanonicalRef(AGGREGATE.get(instance._meta.label_lower, type(instance).__name__), instance.pk),
                tenant=tenant_ref("org", organization_id),
                visibility="intern",
                operation="delete" if geloescht else "upsert",
                payload={"organization": str(organization_id), "kind": quelle.art, "object": str(instance.pk)},
            )
    except Exception:  # noqa: BLE001 – der Index darf keine Änderung verhindern; der Aufbau holt es nach
        logger.exception("Suchindex: Ereignis zu %s %s nicht geschrieben", quelle.art, instance.pk)
        return False
    return True


def melden_fuer(modell: Any, kennungen: Iterable[Any]) -> int:
    """Nach ``QuerySet.update`` an Objekten einer Quelle: je Objekt ``work.content.changed``; Anzahl der Meldungen.
    Modelle ohne Quelle und ``WORK_SUCHE=aus`` melden nichts."""
    if not aktiv() or arten.NACH_MODELL.get(modell._meta.label_lower) is None:
        return 0
    return sum(melden(objekt, geloescht=False) for objekt in modell._default_manager.filter(pk__in=list(kennungen)))


def _gespeichert(sender: Any, instance: Any, raw: bool = False, update_fields: Any = None, **_kwargs: Any) -> None:
    if raw or (update_fields and set(update_fields) <= OHNE_INHALT):
        return
    melden(instance, geloescht=False)


def _geloescht(sender: Any, instance: Any, **_kwargs: Any) -> None:
    melden(instance, geloescht=True)


def _checkliste(sender: Any, instance: Any, raw: bool = False, **_kwargs: Any) -> None:
    """Ein Punkt der Checkliste gehört zum Text seiner Aufgabe."""
    if raw or not aktiv():
        return
    try:
        task = instance.task
    except ObjectDoesNotExist:
        return
    melden(task, geloescht=False)


def _verbindungen() -> list[tuple[Any, Any, Any, str]]:
    from django.apps import apps

    verbindungen: list[tuple[Any, Any, Any, str]] = []
    for quelle in arten.QUELLEN:
        modell = apps.get_model(quelle.modell)
        verbindungen.append((post_save, _gespeichert, modell, f"work.suche.gespeichert.{quelle.art}"))
        verbindungen.append((post_delete, _geloescht, modell, f"work.suche.geloescht.{quelle.art}"))
    checkliste = apps.get_model("work.TaskChecklistItem")
    verbindungen.append((post_save, _checkliste, checkliste, "work.suche.checkliste.gespeichert"))
    verbindungen.append((post_delete, _checkliste, checkliste, "work.suche.checkliste.geloescht"))
    return verbindungen


def register() -> bool:
    """Signale verbinden (``WorkConfig.ready``), nur mit ``WORK_SUCHE=aktiv``; ``True``, wenn verbunden.

    Ohne Schalter bleiben die Modelle ohne Empfänger: Ein ``post_delete``-Empfänger nähme Django das schnelle Löschen
    in einer Abfrage (Kaskaden lüden sonst jede Aufgabe, jeden Kommentar einzeln).
    """
    if not aktiv():
        return False
    for signal, empfaenger, modell, kennung in _verbindungen():
        signal.connect(empfaenger, sender=modell, dispatch_uid=kennung)
    return True


def abmelden() -> None:
    """Signale trennen (Tests, die den Schalter umstellen)."""
    for signal, _empfaenger, modell, kennung in _verbindungen():
        signal.disconnect(sender=modell, dispatch_uid=kennung)
