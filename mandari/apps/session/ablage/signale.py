# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Signale der Ablage (Issue #154), geladen aus ``apps/session/signals.py``.

- Mit einer neuen Vorlage, Sitzung oder einem neuen Gremium entsteht die Akte (``akten.anlegen_fuer``), auf jedem Weg,
  der das Objekt anlegt (Befehle, Import, Demodaten, Übernahme aus einem Antrag).
- Jede gespeicherte oder gelöschte Akte und jedes Dokument einer Akte kommt ins Änderungsprotokoll
  (``aenderungen.vermerken``). Anhänge eingereichter Anträge ohne Vorlage gehören zu keiner Akte und zählen nicht.
- **Abgeleitete Angaben:** Titel, Aktenzeichen, Aufbewahrung, Status und Vertraulichkeit folgen auch aus Vorlage,
  Sitzung, TOP, Gremium, Aktenplan und Zuordnungsregeln. Ändert sich dort ein Feld, aus dem eine Angabe folgt
  (``ABGELEITET``), oder ein Eintrag bzw. eine Regel, kommen die betroffenen Akten und ihre Dokumente ins
  Protokoll (``akten.vermerken_mit_dokumenten``), in derselben Transaktion. Vor dem Speichern merkt sich das Signal
  die alten Werte (eine Abfrage, entfällt, wenn ``update_fields`` keines dieser Felder nennt). Massenänderungen mit
  ``QuerySet.update`` gehen an den Signalen vorbei; sie gibt es für diese Felder nicht.

Beim Laden von Fixtures (``raw``) passiert nichts, beim Löschen eines ganzen Mandanten auch nicht: Seine Einträge im
Änderungsprotokoll gehen mit ihm (ein neuer Eintrag während der Kaskade verwiese auf den gelöschten Mandanten).
"""

from __future__ import annotations

from typing import Any, Final, cast

from django.db import models
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save

from apps.session.audit import is_tenant_deleting
from apps.session.models import (
    SessionAgendaItem,
    SessionAkte,
    SessionAktenplanEintrag,
    SessionAktenplanRegel,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
)
from apps.session.visibility import SICHTBARKEITSFELD

from . import aenderungen, akten

#: Felder der Fachobjekte, aus denen Angaben einer Akte oder ihrer Dokumente folgen
ABGELEITET: Final[dict[type[models.Model], tuple[str, ...]]] = {
    # Titel (Nummer, Betreff), Zuordnungsregel (Vorlagenart, Federführung), Status, Vertraulichkeit
    SessionPaper: ("reference", "name", "paper_type", "main_organization", "status", SICHTBARKEITSFELD),
    # Titel (Name, Datum), Zuordnungsregel (Gremium), Vertraulichkeit der Anlagen von Sitzung und TOPs
    SessionMeeting: ("name", "start", "organization", SICHTBARKEITSFELD),
    # Titel der Gremienakte
    SessionOrganization: ("name",),
    # Vertraulichkeit der Anlagen am TOP
    SessionAgendaItem: (SICHTBARKEITSFELD,),
}
#: Felder einer Akte, die auch Angaben ihrer Dokumente bestimmen (Aufbewahrung über den Eintrag oder die Akte)
_AKTE_FUER_DOKUMENTE: Final = frozenset({"aktenplan", "aktenplan_id", "aufbewahrung_jahre"})
_VORHER: Final = "_ablage_vorher"


def akte_anlegen(sender: Any, instance: Any, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    if created and not raw:
        akten.anlegen_fuer(instance)


def akte_gespeichert(
    sender: Any,
    instance: SessionAkte,
    created: bool = False,
    raw: bool = False,
    update_fields: Any = None,
    **kwargs: Any,
) -> None:
    if raw:
        return
    if created or (update_fields is not None and not set(update_fields) & _AKTE_FUER_DOKUMENTE):
        aenderungen.vermerken(instance.tenant_id, aenderungen.AKTE, instance.pk)
        return
    # Aktenplan oder Frist der Akte gelten auch für ihre Dokumente
    akten.vermerken_mit_dokumenten(SessionAkte.objects.filter(pk=instance.pk))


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


# =============================================================================
# Abgeleitete Angaben
# =============================================================================


def _spalten(sender: type[models.Model]) -> list[str]:
    return [cast("models.Field[Any, Any]", sender._meta.get_field(feld)).attname for feld in ABGELEITET[sender]]


def vorher_merken(sender: Any, instance: Any, raw: bool = False, update_fields: Any = None, **kwargs: Any) -> None:
    """Alte Werte der beobachteten Felder, bevor ein vorhandenes Objekt gespeichert wird."""
    instance.__dict__.pop(_VORHER, None)
    if raw or instance._state.adding or instance.pk is None:
        return
    spalten = _spalten(sender)
    if update_fields is not None and not set(update_fields) & {*ABGELEITET[sender], *spalten}:
        return
    vorher = sender._base_manager.filter(pk=instance.pk).values_list(*spalten).first()
    if vorher is not None:
        instance.__dict__[_VORHER] = tuple(vorher)


def abgeleitet_geaendert(sender: Any, instance: Any, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    """Hat sich ein beobachtetes Feld geändert, kommen die betroffenen Akten und Dokumente ins Protokoll."""
    vorher = instance.__dict__.pop(_VORHER, None)
    if created or raw or vorher is None:
        return
    if tuple(getattr(instance, spalte) for spalte in _spalten(sender)) == vorher:
        return
    if sender is SessionAgendaItem:
        dateien = SessionFile.objects.filter(agenda_item_id=instance.pk, paper__isnull=True)
        aenderungen.vermerken_viele(
            (tenant_id, aenderungen.DOKUMENT, pk) for tenant_id, pk in dateien.values_list("tenant_id", "pk")
        )
        return
    _art, feld = akten.BEZUG[sender]
    auswahl = SessionAkte.objects.filter(**{f"{feld}_id": instance.pk})
    # Der Name eines Gremiums steht nur im Titel seiner Akte, nicht in den Angaben der Dokumente
    akten.vermerken_mit_dokumenten(auswahl, dokumente=sender is not SessionOrganization)


def eintrag_gespeichert(
    sender: Any, instance: SessionAktenplanEintrag, created: bool = False, raw: bool = False, **kwargs: Any
) -> None:
    # Ein neuer Eintrag hat noch keine Akten und keine Regeln
    if not created and not raw:
        akten.vermerken_mit_dokumenten(akten.akten_des_eintrags(instance))


def eintrag_wird_geloescht(sender: Any, instance: SessionAktenplanEintrag, **kwargs: Any) -> None:
    # Vor dem Löschen: danach sind Regeln und Zuordnung von Hand schon fort
    if not is_tenant_deleting(instance.tenant_id):
        akten.vermerken_mit_dokumenten(akten.akten_des_eintrags(instance))


def regel_gespeichert(sender: Any, instance: SessionAktenplanRegel, raw: bool = False, **kwargs: Any) -> None:
    if not raw:
        akten.vermerken_mit_dokumenten(akten.akten_der_regel(instance))


def regel_geloescht(sender: Any, instance: SessionAktenplanRegel, **kwargs: Any) -> None:
    if not is_tenant_deleting(instance.tenant_id):
        akten.vermerken_mit_dokumenten(akten.akten_der_regel(instance))


for _modell in (SessionPaper, SessionMeeting, SessionOrganization):
    post_save.connect(akte_anlegen, sender=_modell, dispatch_uid=f"session_ablage_akte_{_modell.__name__}")
for _beobachtet in ABGELEITET:
    pre_save.connect(vorher_merken, sender=_beobachtet, dispatch_uid=f"session_ablage_vorher_{_beobachtet.__name__}")
    post_save.connect(
        abgeleitet_geaendert, sender=_beobachtet, dispatch_uid=f"session_ablage_abgeleitet_{_beobachtet.__name__}"
    )
post_save.connect(akte_gespeichert, sender=SessionAkte, dispatch_uid="session_ablage_akte_gespeichert")
post_delete.connect(akte_geloescht, sender=SessionAkte, dispatch_uid="session_ablage_akte_geloescht")
post_save.connect(dokument_gespeichert, sender=SessionFile, dispatch_uid="session_ablage_dokument_gespeichert")
post_delete.connect(dokument_geloescht, sender=SessionFile, dispatch_uid="session_ablage_dokument_geloescht")
post_save.connect(
    eintrag_gespeichert, sender=SessionAktenplanEintrag, dispatch_uid="session_ablage_eintrag_gespeichert"
)
pre_delete.connect(
    eintrag_wird_geloescht, sender=SessionAktenplanEintrag, dispatch_uid="session_ablage_eintrag_geloescht"
)
post_save.connect(regel_gespeichert, sender=SessionAktenplanRegel, dispatch_uid="session_ablage_regel_gespeichert")
post_delete.connect(regel_geloescht, sender=SessionAktenplanRegel, dispatch_uid="session_ablage_regel_geloescht")
