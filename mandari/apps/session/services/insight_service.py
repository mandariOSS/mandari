# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Insight-Durchstich: Session-Mandanten als OParl-Quelle im Bürgerportal
(Issue #36).

Eine Session-Kommune erscheint automatisch im Insight-Bürgerportal, sobald
der Mandant die Veröffentlichung aktiviert (SessionTenant.insight_publish) –
vorausgesetzt, seine OParl-Schnittstelle ist freigeschaltet (Issue #319,
``SessionTenant.oparl_public_since``). Vorher wird keine Quelle registriert:

1. Die spec-konforme OParl-API des Mandanten (Issue #35) wird als ganz
   normale OParlSource registriert.
2. Der Ingestor (Daemon) bzw. der lokale Sync-Befehl
   ``manage.py sync_session_insight`` spiegelt die öffentlichen Daten in
   die Insight-Modelle — inkl. modified_since-Inkrementen und Tombstones.

Wird die Veröffentlichung deaktiviert, wird die Quelle inaktiv gesetzt
(kein weiterer Sync; bereits gespiegelte Daten bleiben, bis die Kommune
eine Löschung beauftragt — Muster purge_deleted, siehe docs/OPARL_API.md).

Wird der Mandant selbst deaktiviert (Issue #317), nimmt ``retract_source`` die
Bürgerportal-Quelle vollständig zurück: Quelle inaktiv, Kommune nicht mehr
gelistet, alle gespiegelten Einträge als zurückgenommen markiert (wie
``oparl_publication.retract_from_portal``). ``restore_source`` macht genau das
beim Reaktivieren rückgängig – ohne Einträge, die in Session inzwischen gelöscht
oder nichtöffentlich sind (Tombstone).

Beendet der Mandant die Veröffentlichung (Issue #618, ``insight_end_mode``), wählt er,
was mit dem Bestand geschieht: vorübergehend abschalten, als Archiv behalten oder
dauerhaft zurücknehmen. ``sync_publication_state`` setzt das um; den Stand, nach dem
das Bürgerportal Seiten, Suche, Sitemaps und OParl richtet, trägt die Quelle
(``insight_core.publication``, ``apply_portal_state``).
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings as django_settings
from django.db import transaction
from django.db.models import Max, Q
from django.urls import reverse
from django.utils import timezone
from mandari_oparl.ids import SOURCE_ID_BASE_KEY

from apps.common.identifiers import identifier_base

logger = logging.getLogger(__name__)


def oparl_system_url(tenant, base_url: str | None = None) -> str:
    """
    Absolute System-URL der Mandanten-OParl-API (Einstiegspunkt für den Ingestor).

    Ohne ``base_url`` ist das die öffentliche Adresse aus ``SITE_URL`` und zugleich die Basis aller IDs,
    die die Schnittstelle vergibt (``hub.ris.mapping.session.SessionUris``), unabhängig vom Host der Anfrage.
    """
    base = (base_url or getattr(django_settings, "SITE_URL", "http://localhost:8000")).rstrip("/")
    path = reverse("session:oparl_system", kwargs={"tenant_slug": tenant.slug})
    return f"{base}{path}"


def oparl_id_base(tenant) -> str:
    """
    System-URL der Mandanten-OParl-API auf der festgeschriebenen Basis der Kennungen (Issue #733).

    Aus ihr bilden sich die kanonischen Kennungen der Objekte des Mandanten (``SessionUris.canonical_id``),
    unabhängig von ``SITE_URL``: Nach einem Domainwechsel folgen die Adressen der neuen Domain, die
    Kennungen bleiben. Solange ``SITE_URL`` die festgeschriebene Basis ist, gleicht sie ``oparl_system_url``.
    """
    path = reverse("session:oparl_system", kwargs={"tenant_slug": tenant.slug})
    return f"{identifier_base()}{path}"


#: Ausnahme von der robots.txt für die Dateien der eigenen Session-Quelle (Format: insight_core/services/file_robots.py).
#: Die robots.txt dieser Installation sperrt /session/ für fremde Crawler; das Bürgerportal derselben Installation ist
#: keiner. Ohne Ausnahme zeigte es für veröffentlichte Anlagen nur „Diese Kommune untersagt automatische Abrufe“.
ROBOTS_KEY = "robots_override"
EIGENE_DATEIEN = {
    "scope": "files",
    "note": "Eigener Sitzungsdienst dieser Installation (robots.txt gilt fremden Crawlern)",
}


def register_source(tenant, base_url: str | None = None):
    """
    OParl-Quelle für den Mandanten anlegen/aktivieren (idempotent).

    Returns:
        (OParlSource, created)
    """
    from insight_core.models import OParlSource

    url = oparl_system_url(tenant, base_url)
    source, created = OParlSource.objects.get_or_create(
        url=url,
        defaults={
            "name": f"Sitzungsdienst {tenant.name}",
            "sync_config": {
                "source_type": OParlSource.SOURCE_TYPE_OPARL,
                "session_tenant": tenant.slug,
                SOURCE_ID_BASE_KEY: oparl_id_base(tenant),
                ROBOTS_KEY: EIGENE_DATEIEN,
            },
        },
    )
    changed = created
    if not source.is_active:
        source.is_active = True
        changed = True
    sync_config = source.sync_config if isinstance(source.sync_config, dict) else {}
    if sync_config.get("session_tenant") != tenant.slug:
        sync_config["session_tenant"] = tenant.slug
        sync_config.setdefault("source_type", OParlSource.SOURCE_TYPE_OPARL)
        source.sync_config = sync_config
        changed = True
    if not sync_config.get(SOURCE_ID_BASE_KEY):
        # Basis der Kennungen für Ingestor und Spiegel (Issue #733), bei älteren Quellen nachgetragen. Einmal
        # gesetzt, bleibt sie: Die Kennungen des Bestands dieser Quelle sind daraus gebildet.
        sync_config[SOURCE_ID_BASE_KEY] = oparl_id_base(tenant)
        source.sync_config = sync_config
        changed = True
    if ROBOTS_KEY not in sync_config:
        # Ältere Quellen: die Ausnahme für die eigenen Dateien nachtragen (siehe EIGENE_DATEIEN)
        sync_config[ROBOTS_KEY] = EIGENE_DATEIEN
        source.sync_config = sync_config
        changed = True
    if changed and not created:
        source.save(update_fields=["is_active", "sync_config", "updated_at"])
    if created:
        logger.info("[Insight] OParl-Quelle für Session-Mandant '%s' registriert: %s", tenant.slug, url)
    return source, created


def deactivate_source(tenant, base_url: str | None = None):
    """Quelle deaktivieren (kein weiterer Sync). Returns True, wenn eine Quelle betroffen war."""
    from insight_core.models import OParlSource

    url = oparl_system_url(tenant, base_url)
    updated = OParlSource.objects.filter(url=url, is_active=True).update(is_active=False)
    if updated:
        logger.info("[Insight] OParl-Quelle für Session-Mandant '%s' deaktiviert.", tenant.slug)
    return bool(updated)


def sync_publication_state(tenant, base_url: str | None = None) -> "PortalChange":
    """
    Quellen und Bürgerportal an Veröffentlichungs-Schalter und Ende-Möglichkeit angleichen.

    - veröffentlicht: Quelle aktiv, eine frühere Rücknahme aufgehoben, kein Hinweis
    - veröffentlicht, aber OParl-Schnittstelle nicht freigeschaltet (Issue #319): keine Quelle, bis zur Freischaltung
    - vorübergehend abgeschaltet bzw. Archiv: Quelle inaktiv, Bestand (wieder) da, Stand an der Quelle
    - dauerhaft zurückgenommen: Quelle zurückgenommen (``retract_source``), Stand an der Quelle
    - leer (alter Stand): nur die Quelle inaktiv

    Deaktivierte Mandanten regelt ``tenant_provisioning.on_active_changed``; hier nur die Quelle aus.
    """
    from apps.session.models import SessionTenant

    change = PortalChange()
    if not tenant.is_active:
        deactivate_source(tenant, base_url)
        return change
    mode = tenant.insight_end_mode or ""
    if tenant.insight_publish and tenant.oparl_public:
        register_source(tenant, base_url)
        # Eine Rücknahme aus der Zeit der Deaktivierung bzw. dauerhaften Rücknahme endet mit der Veröffentlichung
        change = restore_source(tenant)
    elif tenant.insight_publish:
        # Die Schnittstelle antwortet noch mit 404 – das Bürgerportal registriert die Quelle erst danach
        deactivate_source(tenant, base_url)
    elif mode == SessionTenant.PORTAL_END_WITHDRAWN:
        change = retract_source(tenant)
    elif mode in SessionTenant.PORTAL_END_KEEPS_ENTRY:
        # Aus einer dauerhaften Rücknahme heraus kommt der Bestand zurück, die Quelle bleibt aus
        change = restore_source(tenant, activate=False)
        deactivate_source(tenant, base_url)
    else:
        deactivate_source(tenant, base_url)
    apply_portal_state(tenant)
    return change


def portal_state_for(tenant: Any) -> str | None:
    """
    Stand im Bürgerportal (``insight_core.publication``) für den Mandanten; ``None`` = kein Stand.

    Deaktivierte Mandanten haben keinen: Ihre Rücknahme (``retract_source``, Issue #317) wirkt schon
    auf Einträge und Listung; beim Reaktivieren gilt wieder die gewählte Möglichkeit.
    """
    from apps.session.models import SessionTenant
    from insight_core import publication

    if not tenant.is_active or tenant.insight_publish:
        return None
    return {
        SessionTenant.PORTAL_END_PAUSED: publication.PAUSED,
        SessionTenant.PORTAL_END_ARCHIVED: publication.ARCHIVED,
        SessionTenant.PORTAL_END_WITHDRAWN: publication.WITHDRAWN,
    }.get(tenant.insight_end_mode or "")


def apply_portal_state(tenant: Any) -> int:
    """Stand an allen Bürgerportal-Quellen des Mandanten setzen bzw. aufheben; Zahl der Änderungen."""
    from insight_core import publication

    mode = portal_state_for(tenant)
    return sum(publication.set_source_state(source, mode) for source in session_sources(tenant))


# =============================================================================
# Rücknahme beim Deaktivieren des Mandanten (Issue #317)
# =============================================================================

#: Merker in ``OParlSource.sync_config``: Zeitpunkt der Rücknahme und vorher gelistete Kommunen
RETRACTION_KEY = "session_retraction"


@dataclass
class PortalChange:
    """Was Rücknahme bzw. Wiederherstellung im Bürgerportal bewirkt haben (Ausgabe und Audit)."""

    sources: int = 0
    bodies: int = 0
    entries: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"quellen": self.sources, "kommunen": self.bodies, "eintraege": self.entries}


def session_sources(tenant: Any) -> Any:
    """
    Bürgerportal-Quellen des Mandanten: seine eigene OParl-API (URL ``…/session/<slug>/api/oparl/``)
    bzw. als Session-Quelle registriert (``sync_config.session_tenant``). Fremde Quellen, die der
    Mandant nur verknüpft hat (``oparl_body``), gehören nicht dazu.
    """
    from insight_core.models import OParlSource

    marker = f"/session/{tenant.slug}/api/oparl/"
    return OParlSource.objects.filter(Q(url__contains=marker) | Q(sync_config__session_tenant=tenant.slug))


def _entry_querysets(body_ids: list[Any]) -> list[Any]:
    """Alle gespiegelten Einträge der Kommunen – über indizierte Fremdschlüssel, nicht über URLs."""
    from insight_core.models import (
        OParlAgendaItem,
        OParlConsultation,
        OParlFile,
        OParlLegislativeTerm,
        OParlMeeting,
        OParlMembership,
        OParlOrganization,
        OParlPaper,
        OParlPerson,
    )

    return [
        OParlMeeting.objects.filter(body__in=body_ids),
        OParlAgendaItem.objects.filter(meeting__body__in=body_ids),
        OParlPaper.objects.filter(body__in=body_ids),
        OParlConsultation.objects.filter(Q(body__in=body_ids) | Q(paper__body__in=body_ids)).distinct(),
        OParlFile.objects.filter(
            Q(body__in=body_ids) | Q(paper__body__in=body_ids) | Q(meeting__body__in=body_ids)
        ).distinct(),
        OParlOrganization.objects.filter(body__in=body_ids),
        OParlPerson.objects.filter(body__in=body_ids),
        OParlMembership.objects.filter(Q(organization__body__in=body_ids) | Q(person__body__in=body_ids)).distinct(),
        OParlLegislativeTerm.objects.filter(body__in=body_ids),
    ]


def _location_queryset(body_ids: list[Any]) -> Any:
    """
    Orte im Bestand der Kommunen – nur für die Rücknahme.

    Session führt den Ort an der Sitzung; Spiegel und Ingestor schreiben ihn als Text an die Sitzung
    und legen kein eigenes Objekt an. Steht trotzdem eines im Bestand (älterer Stand des Ingestors), wird
    es mit zurückgenommen. ``restore_source`` holt es nicht zurück: Der Ort kommt mit der Sitzung wieder.
    """
    from hub.ris import selectors as ris

    return ris.locations(body_ids)


def retract_source(tenant: Any) -> PortalChange:
    """
    Bürgerportal-Quelle des Mandanten zurücknehmen (Deaktivieren, Issue #317); idempotent.

    Quelle inaktiv (kein Sync mehr), Kommune nicht mehr gelistet (kein Einstieg, keine Auswahl),
    jeder gespiegelte Eintrag per ``mark_deleted`` zurückgenommen – Einzel-Speichern, damit auch
    Suchindex und Signale folgen. Alle Einträge tragen denselben Zeitpunkt; mit den vorher
    gelisteten Kommunen steht er an der Quelle, damit ``restore_source`` genau das zurückholt.

    Der Zeitpunkt bleibt zusätzlich dauerhaft an der Quelle (``publication.note_retraction``): Rücknahme
    und Wiederherstellung erscheinen nicht im Journal, ein Cursor des Änderungsfeeds von vorher gilt
    danach nicht mehr.
    """
    from insight_core import publication
    from insight_core.models import REASON_WITHDRAWN, OParlBody

    change = PortalChange()
    for source in session_sources(tenant):
        config = dict(source.sync_config) if isinstance(source.sync_config, dict) else {}
        record = config.get(RETRACTION_KEY)
        bodies = list(OParlBody.objects.filter(source=source))
        listed = {str(body.pk) for body in bodies if body.is_listed}
        frueher = _parse_stamp(record.get("at")) if isinstance(record, dict) else None
        if isinstance(record, dict):
            # Schon zurückgenommen: ursprünglichen Zeitpunkt behalten, Listung zusammenführen
            listed |= set(record.get("listed_bodies") or [])
        when = frueher or _retraction_stamp(
            [body.pk for body in bodies], after=_parse_stamp(publication.retracted_at(config))
        )
        config[RETRACTION_KEY] = {"at": when.isoformat(), "listed_bodies": sorted(listed)}
        publication.note_retraction(config, when)
        source.is_active = False
        source.sync_config = config
        source.save(update_fields=["is_active", "sync_config", "updated_at"])
        change.sources += 1
        for body in bodies:
            if body.is_listed:
                body.is_listed = False
                body.save(update_fields=["is_listed", "updated_at"])
                change.bodies += 1
        body_ids = [body.pk for body in bodies]
        for queryset in [*_entry_querysets(body_ids), _location_queryset(body_ids)]:
            for obj in queryset.filter(deleted=False).iterator(chunk_size=500):
                obj.mark_deleted(when, reason=REASON_WITHDRAWN)
                change.entries += 1
    if change.sources:
        logger.info("[Insight] Bürgerportal-Quelle für Session-Mandant '%s' zurückgenommen.", tenant.slug)
    return change


def restore_source(tenant: Any, *, activate: bool = True) -> PortalChange:
    """
    Rücknahme aus ``retract_source`` aufheben (Reaktivieren bzw. erneutes Veröffentlichen); idempotent.

    Nur für aktive Mandanten; mit ``activate`` (Standard) nur für veröffentlichende mit freigeschalteter
    OParl-Schnittstelle, deren Quelle wieder synchronisiert. Ohne ``activate`` kommt der Bestand zurück, die Quelle bleibt aus
    (vorübergehend abgeschaltet oder Archiv, Issue #618). Zurück kommen genau die Einträge mit dem
    Zeitpunkt der Rücknahme, außer denen, die in Session inzwischen einen Tombstone haben (gelöscht
    oder nichtöffentlich). Die Kommune wird wieder gelistet, sofern sie es vorher war.
    """
    from apps.session.models import SessionOParlTombstone
    from insight_core.models import OParlBody

    change = PortalChange()
    if not tenant.is_active or (activate and not (tenant.insight_publish and tenant.oparl_public)):
        return change

    def zurueckgenommen() -> set[str]:
        return {
            f"{kind}/{object_id}"
            for kind, object_id in SessionOParlTombstone.objects.filter(tenant=tenant).values_list(
                "oparl_type", "object_id"
            )
        }

    tombstoned = zurueckgenommen()
    now = timezone.now()
    restored: list[Any] = []
    for source in session_sources(tenant):
        config = dict(source.sync_config) if isinstance(source.sync_config, dict) else {}
        record = config.pop(RETRACTION_KEY, None)
        if not isinstance(record, dict):
            continue
        when = _parse_stamp(record.get("at"))
        listed = set(record.get("listed_bodies") or [])
        bodies = list(OParlBody.objects.filter(source=source))
        for body in bodies:
            if str(body.pk) in listed and not body.is_listed:
                body.is_listed = True
                body.save(update_fields=["is_listed", "updated_at"])
                change.bodies += 1
        if when is not None:
            for queryset in _entry_querysets([body.pk for body in bodies]):
                for obj in queryset.filter(deleted=True, deleted_at=when).iterator(chunk_size=500):
                    if _oparl_tail(obj.external_id) in tombstoned:
                        continue
                    obj.deleted, obj.deleted_at, obj.oparl_modified = False, None, now
                    obj.save(update_fields=["deleted", "deleted_at", "oparl_modified", "updated_at"])
                    restored.append(obj)
                    change.entries += 1
        if activate:
            source.is_active = True
        source.sync_config = config
        source.save(update_fields=["is_active", "sync_config", "updated_at"])
        change.sources += 1
    if restored:
        # Nachprüfung nach dem Commit: Wird ein Objekt während der Wiederherstellung nichtöffentlich oder
        # gelöscht, fand seine eigene Rücknahme die Zeile noch als zurückgenommen vor und änderte nichts, während
        # die oben gelesene Liste es noch nicht kannte. Solche Zeilen gehen wieder aus dem Portal.
        transaction.on_commit(lambda: _retract_overtaken(restored, zurueckgenommen, tombstoned), robust=True)
    if change.sources:
        logger.info("[Insight] Bürgerportal-Quelle für Session-Mandant '%s' wiederhergestellt.", tenant.slug)
    return change


def _retract_overtaken(restored: list[Any], current: Any, known: set[str]) -> int:
    """Wiederhergestellte Einträge zurücknehmen, deren Rücknahme in Session erst während des Laufs entstand."""
    from hub.ris import retraction

    neu = current() - known
    if not neu:
        return 0
    anzahl = 0
    for obj in restored:
        if _oparl_tail(obj.external_id) in neu and retraction.retract(obj, reason=retraction.REASON_WITHDRAWN):
            anzahl += 1
    return anzahl


def _retraction_stamp(body_ids: list[Any], *, after: datetime | None = None) -> datetime:
    """
    Zeitpunkt der Rücknahme, echt später als jede frühere Rücknahme eines Eintrags dieser Kommunen
    und als die letzte Rücknahme der Quelle (``after``).

    ``restore_source`` erkennt die Einträge der Rücknahme an diesem Zeitpunkt; ein zufällig
    gleicher Zeitpunkt (grobe Systemuhr) darf früher Zurückgenommenes nicht wiederbeleben. Der
    Änderungsfeed beginnt mit jeder Rücknahme einen neuen Abschnitt; dafür muss sich der Zeitpunkt
    von dem der letzten unterscheiden.
    """
    stamp = timezone.now()
    if after is not None and after >= stamp:
        stamp = after + timedelta(microseconds=1)
    for queryset in _entry_querysets(body_ids):
        latest = queryset.filter(deleted=True).aggregate(latest=Max("deleted_at"))["latest"]
        if latest is not None and latest >= stamp:
            stamp = latest + timedelta(microseconds=1)
    return stamp


def _parse_stamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _oparl_tail(external_id: str) -> str:
    """``…/api/oparl/meeting/<id>/`` → ``meeting/<id>`` (Abgleich mit Session-Tombstones)."""
    return "/".join((external_id or "").rstrip("/").split("/")[-2:])


def antragszahlen_fuer_portal(tenant: Any, jahr: int) -> dict[str, Any]:
    """
    Kennzahlen zu Anträgen und Anfragen fürs Bürgerportal (Issue #1769), ohne nichtöffentliche Vorgänge: Gesamtzahlen,
    die Jahre zur Wahl und die Aufschlüsselung nach Gremium, nach Amt nur, wenn der Mandant die beteiligten Ämter auch
    den Einreichenden zeigt. Ob er veröffentlicht, prüft der Aufrufer (``insight_core.portal.antragszahlen_quelle``).
    """
    from . import antragskennzahlen

    auswahl = antragskennzahlen.Auswahl(jahr, nur_oeffentlich=True)
    bestand = antragskennzahlen.vorgaenge(tenant.pk, auswahl)
    return {
        "jahre": antragskennzahlen.jahre(tenant.pk),
        "zahlen": antragskennzahlen.auswerten(tenant.pk, auswahl, bestand),
        "gremien": antragskennzahlen.aufschluesseln(tenant.pk, auswahl, "gremium", bestand),
        "aemter": antragskennzahlen.aufschluesseln(tenant.pk, auswahl, "amt", bestand)
        if tenant.processing_feedback == tenant.PROCESSING_FULL
        else [],
    }
