# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Speicherschonende Löschung einer Kommune (OParlBody) samt aller RIS-Daten.

Djangos Standard-Delete sammelt ALLE abhängigen Objekte im RAM (Collector) —
bei einer Kommune mit hunderttausenden agenda_items/files führt das zum
OOM-Kill des Web-Containers. Dieser Service löscht stattdessen in kleinen
Batches über das ORM (Kaskaden und Signale bleiben intakt, Speicher bleibt
begrenzt) und läuft als Background-Task.

Verweisen Daten anderer Module (Arbeitsdaten der Fraktionen, Mandanten- und
Session-Verknüpfungen) oder Abos und Ratsfragen des Bürgerportals noch auf
RIS-Daten der Kommune, wird nichts gelöscht (Issues #421, #524). Der Admin prüft
das schon auf der Bestätigungsseite; die Prüfung hier schützt jeden anderen
Aufrufer. Abgeleitete Geodaten (Straßen, Adressen, Verortungen, Umringe) gehen
mit der Kommune; sie zeigen mit PROTECT auf sie und werden deshalb vor den
RIS-Daten ausdrücklich entfernt.
"""

import logging
from typing import Any

from django.db import transaction
from django.db.models import ProtectedError
from django.tasks import task

from insight_core.services.external_references import ExternalReference, external_references

logger = logging.getLogger(__name__)

BATCH_SIZE = 2000


def _chunked_delete(queryset, batch_size: int = BATCH_SIZE) -> int:
    """Löscht ein Queryset in Batches. Gibt die Gesamtzahl gelöschter Zeilen zurück."""
    model = queryset.model
    total = 0
    while True:
        pks = list(queryset.values_list("pk", flat=True)[:batch_size])
        if not pks:
            return total
        deleted, _ = model.objects.filter(pk__in=pks).delete()
        total += deleted


def body_references(body_id: str) -> list[ExternalReference]:
    """Datensätze anderer Module, die auf die Kommune oder ihre RIS-Daten verweisen (je Typ)."""
    from insight_core.models import OParlBody

    return external_references(OParlBody.objects.filter(pk=body_id))


def _geteilte_wahlperioden_uebergeben(body: Any) -> int:
    """
    Wahlperioden der Kommune, die weitere Kommunen über ``shared_bodies`` nennen, bleiben erhalten (Issue #1453):
    Sie gehen an die Kommune über, die als nächste verknüpft wurde (älteste Verknüpfung), deren Verknüpfung entfällt.
    Unter Sperre der Wahlperioden: Eine gleichzeitige Löschung einer anderen Kommune übergibt nicht zugleich an diese.
    Gibt die Zahl der übergebenen Wahlperioden zurück.
    """
    from insight_core.models import OParlLegislativeTerm

    zuordnung = OParlLegislativeTerm.shared_bodies.through
    geteilt = zuordnung.objects.exclude(oparlbody_id=body.pk).values("oparllegislativeterm_id")
    uebergeben = 0
    with transaction.atomic():
        for term in OParlLegislativeTerm.objects.select_for_update().filter(body=body, pk__in=geteilt):
            naechste = (
                zuordnung.objects.select_for_update()
                .filter(oparllegislativeterm_id=term.pk)
                .exclude(oparlbody_id=body.pk)
                .order_by("id")
                .first()
            )
            if naechste is None:
                continue
            term.body_id = naechste.oparlbody_id
            term.save(update_fields=["body", "updated_at"])
            naechste.delete()
            uebergeben += 1
    return uebergeben


def delete_body_data(body_id: str) -> dict:
    """
    Löscht alle Daten einer Kommune in Kind-zuerst-Reihenfolge.

    Reihenfolge ist wichtig: große Kind-Tabellen zuerst, damit der finale
    body.delete() nur noch eine kleine Kaskade übrig hat.
    """
    from insight_core.models import (
        OParlAgendaItem,
        OParlBody,
        OParlConsultation,
        OParlFile,
        OParlLegislativeTerm,
        OParlLocation,
        OParlMeeting,
        OParlMembership,
        OParlOrganization,
        OParlPaper,
        OParlPerson,
        SnapshotDatei,
        abgeleitete_geodaten_entfernen,
    )

    try:
        body = OParlBody.objects.get(id=body_id)
    except OParlBody.DoesNotExist:
        logger.warning(f"[BodyDeletion] Body {body_id} existiert nicht (mehr).")
        return {"deleted": 0, "body": None}

    body_name = body.name
    references = body_references(body_id)
    if references:
        logger.warning(
            "[BodyDeletion] Löschung von '%s' (%s) abgebrochen: Daten anderer Module verweisen noch auf "
            "RIS-Daten der Kommune: %s",
            body_name,
            body_id,
            "; ".join(str(reference) for reference in references),
        )
        return {"deleted": 0, "body": body_name, "blocked_by": [str(reference) for reference in references]}

    logger.info(f"[BodyDeletion] Starte Löschung von '{body_name}' ({body_id})")

    # Ablage nach SHA-256 (#788): Referenzen freigeben, damit Inhalte ohne andere Nutzer aufgeräumt werden
    from . import sitemaps
    from .file_store import release_queryset

    release_queryset(OParlFile.objects.filter(body=body, blob__isnull=False))

    counts = {}
    # Abgeleitete Geodaten zuerst: Verortungen und Planbezüge halten sonst die Vorgänge auf (PROTECT, Issue #524)
    counts["derived_geodata"] = abgeleitete_geodaten_entfernen(OParlBody.objects.filter(pk=body.pk))
    logger.info(f"[BodyDeletion] {body_name}: {counts['derived_geodata']} abgeleitete Geodaten gelöscht")
    # Wahlperioden, die andere Kommunen der Quelle mitnutzen, gehen vorher an eine von ihnen über (Issue #1453)
    counts["legislative_terms_handed_over"] = _geteilte_wahlperioden_uebergeben(body)
    steps = [
        ("files", OParlFile.objects.filter(body=body)),
        ("consultations", OParlConsultation.objects.filter(body=body)),
        ("agenda_items", OParlAgendaItem.objects.filter(meeting__body=body)),
        ("memberships", OParlMembership.objects.filter(organization__body=body)),
        ("meetings", OParlMeeting.objects.filter(body=body)),
        ("papers", OParlPaper.objects.filter(body=body)),
        ("persons", OParlPerson.objects.filter(body=body)),
        ("organizations", OParlOrganization.objects.filter(body=body)),
        ("locations", OParlLocation.objects.filter(body=body)),
        # Ohne Wahlperioden, die eine andere Kommune noch nutzt (gleichzeitige Löschung, Issue #1453): Sie gehen
        # unmittelbar vor dem Löschen der Kommune noch einmal über
        (
            "legislative_terms",
            OParlLegislativeTerm.objects.filter(body=body).exclude(
                pk__in=OParlLegislativeTerm.shared_bodies.through.objects.exclude(oparlbody_id=body.pk).values(
                    "oparllegislativeterm_id"
                )
            ),
        ),
    ]
    for name, qs in steps:
        counts[name] = _chunked_delete(qs)
        logger.info(f"[BodyDeletion] {body_name}: {counts[name]} {name} gelöscht")

    # Restliche kleine Kaskade über den normalen Delete — jetzt speicherunkritisch. Rückmeldungen zu Seiten
    # behalten ihren Satz ohne Kommune (SET_NULL). Geodaten, die ein Import währenddessen angelegt hat, gehen mit.
    try:
        with transaction.atomic():
            counts["legislative_terms_handed_over"] += _geteilte_wahlperioden_uebergeben(body)
            counts["derived_geodata"] += abgeleitete_geodaten_entfernen(OParlBody.objects.filter(pk=body.pk))
            deleted, detail = body.delete()
            # Ohne Fremdschlüssel, geht deshalb nicht mit der Kaskade. Die Datei eines Snapshots ist ohne ihre Zeile nicht
            # mehr abrufbar; vom Datenträger nimmt sie der Zeitplan ``snapshots_pflegen``
            counts["sitemaps"] = sitemaps.vergessen(body_id)
            counts["snapshots"] = SnapshotDatei.objects.filter(body_id=body_id).delete()[0]
    except ProtectedError:
        # Während des Laufs neu entstanden, etwa ein Abo: Die Kommune bleibt mit diesen Daten stehen
        references = body_references(body_id)
        logger.warning(
            "[BodyDeletion] Kommune '%s' (%s) bleibt: Während der Löschung sind Verweise entstanden: %s",
            body_name,
            body_id,
            "; ".join(str(reference) for reference in references),
        )
        total = sum(wert for name, wert in counts.items() if name != "legislative_terms_handed_over")
        return {"deleted": total, "body": body_name, "detail": counts, "blocked_by": [str(r) for r in references]}
    counts["body_cascade"] = deleted
    total = sum(wert for name, wert in counts.items() if name != "legislative_terms_handed_over")
    logger.info(f"[BodyDeletion] '{body_name}' vollständig gelöscht ({total} Zeilen): {counts}")
    return {"deleted": total, "body": body_name, "detail": counts}


@task
def delete_body_task(body_id: str):
    """Background-Task-Wrapper für die Kommune-Löschung."""
    try:
        return delete_body_data(body_id)
    except Exception:
        logger.exception(f"[BodyDeletion] Löschung von Body {body_id} fehlgeschlagen")
        raise
