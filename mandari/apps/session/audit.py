# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Audit-Logging für das Session RIS (Issue #23).

Revisionssichere Protokollierung aller relevanten Änderungen an den
zentralen Session-Models. Einträge entstehen automatisch über
Model-Signale (create/update/delete) sowie explizit über
:func:`log_event` für Spezial-Ereignisse (Freigabe, Veröffentlichung,
Einladungsversand, Absetzung, Datei-Ersetzung).

Die generischen Grundfunktionen (Thread-Local-Request, Feld-Diff,
Kaskadenlösch-Schutz) liegen seit Issue #66 im gemeinsamen Baustein
:mod:`apps.common.audit_core` und werden auch vom Work-Portal
(Fraktionssitzungen) genutzt. Dieses Modul behält seine bisherige
öffentliche API — das Session-Verhalten ändert sich nicht.

Sicherheit:
- Einträge sind unveränderbar (Save-/Delete-Guard auf dem Model).
- Verschlüsselte Felder werden niemals im Klartext protokolliert —
  nur die Tatsache, DASS sie geändert wurden.
- Der auslösende Nutzer wird über einen Thread-Local-Request ermittelt,
  den die SessionTenantMiddleware setzt.
"""

import hashlib
import logging
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from apps.common import audit_core

logger = logging.getLogger(__name__)

# Öffentliche API (unverändert) — delegiert an den gemeinsamen Baustein
set_current_request = audit_core.set_current_request
clear_current_request = audit_core.clear_current_request
get_current_request = audit_core.get_current_request
build_changes = audit_core.build_changes

# Felder, die nie in den Änderungs-Diff aufgenommen werden
_SKIP_FIELDS = audit_core.DEFAULT_SKIP_FIELDS

# Maximale Länge protokollierter Werte
_MAX_VALUE_LENGTH = audit_core.MAX_VALUE_LENGTH

# Platzhalter für verschlüsselte/binäre Felder
_MASKED = audit_core.MASKED

#: Platzhalter für Inhaltsfelder: Das Protokoll hält fest, dass sie sich geändert haben, nie ihren Wert
CHANGED = "[geändert]"

#: Inhaltsfelder je Modell (Datensparsamkeit, docs/PROTOKOLLIERUNG.md: „nie Inhalte“). Texte von Vorlagen,
#: Tagesordnungspunkten, Niederschriften, Anträgen und Anlagen stehen nicht im Änderungsprotokoll, auch nicht
#: gekürzt: Wer das Protokoll prüft, braucht keinen Zugriff auf Sitzungs- oder Vorlageninhalte, und der Diff
#: unterscheidet nicht zwischen öffentlich und nichtöffentlich. Dazu Kontaktangaben und Vermerke, die der
#: Löschlauf nach Fristablauf entfernt: Ein früherer Diff hielte sie sonst über die Löschung hinaus fest.
CONTENT_FIELDS: dict[str, frozenset[str]] = {
    "SessionPaper": frozenset({"main_text", "resolution_text", "financial_impact_note"}),
    "SessionAgendaItem": frozenset({"resolution_text", "protocol_note"}),
    "SessionProtocol": frozenset({"content"}),
    "SessionApplication": frozenset({"justification", "resolution_proposal", "financial_impact", "answer_text"}),
    "SessionFile": frozenset({"text_content"}),
    "SessionPerson": frozenset({"email", "contact_publish", "contact_consent_date", "contact_consent_evidence"}),
    "SessionAttendanceDisruption": frozenset({"note"}),
}

#: Inhaltsobjekte: Ihr Betreff oder Titel ist selbst Inhalt (ein nichtöffentlicher Betreff verrät oft schon die Sache).
#: Einträge ohne ausdrückliche Objekt-Beschreibung nennen sie deshalb neutral (:func:`objekt_referenz`), nie mit
#: ``str(instance)`` – wer das Protokoll prüft, braucht keinen Zugriff auf Sitzungs- oder Vorlageninhalte.
INHALT_MODELLE: frozenset[str] = frozenset(
    {
        "SessionPaper",
        "SessionPaperVersion",
        "SessionPaperVersionFile",
        "SessionMeeting",
        "SessionMeetingPackage",
        "SessionAgendaItem",
        "SessionProtocol",
        "SessionApplication",
        "SessionApplicationStation",
        "SessionApplicationProgress",
        "SessionSubmissionUpload",
        "SessionFile",
        "SessionFileVersion",
        "SessionCircularResolution",
    }
)

_serialize_value = audit_core.serialize_value

# Kaskadenlösch-Schutz-Scope für Session-Mandanten (Issue #56)
_TENANT_SCOPE = "session_tenant"

# Handlungen aus einer Vertretung (Issue #222)
_vertretung = threading.local()

#: Person eines laufenden Befehls (Befehlsschicht, Issue #1588)
_befehl_person: ContextVar[Any] = ContextVar("session_audit_befehl_person", default=None)


@contextmanager
def im_befehl(session_user: Any) -> Iterator[None]:
    """
    Einträge in diesem Block nennen die Person des Befehls (``apps.session.befehle``), auch die aus Model-Signalen.

    Über die Schnittstelle trägt die Anfrage keine Session-Person (die setzt nur die Middleware unter ``/session/``);
    ohne diesen Block stünde in Einträgen aus Signalen niemand. Eine Person aus der Anfrage oder ein ausdrücklich
    übergebener ``user`` gehen vor.
    """
    token = _befehl_person.set(session_user)
    try:
        yield
    finally:
        _befehl_person.reset(token)


def handelnde_person(tenant_id: Any) -> Any:
    """
    Wer gerade im Mandanten handelt: die Person der Anfrage unter ``/session/``, sonst die Person des laufenden Befehls.

    Über die Schnittstelle trägt die Anfrage keine Session-Person. Was die handelnde Person festhält (letzte inhaltliche
    Bearbeitung für das Vier-Augen-Prinzip, Ersteller einer Fassung), gilt so auf beiden Wegen. Nie eine Person eines
    anderen Mandanten; ``None`` bei Hintergrundläufen.
    """
    request = get_current_request()
    for person in (getattr(request, "session_user", None) if request is not None else None, _befehl_person.get()):
        if person is not None and person.tenant_id == tenant_id:
            return person
    return None


@contextmanager
def in_vertretung(principal):
    """
    Audit-Einträge in diesem Block als Handlung „in Vertretung für …“ kennzeichnen.

    Gilt auch für Einträge, die Model-Signale beim Speichern erzeugen (z. B. die Freigabe).
    Ohne vertretene Person (``None``) bleibt alles wie bisher.
    """
    previous = getattr(_vertretung, "principal", None)
    _vertretung.principal = principal
    try:
        yield
    finally:
        _vertretung.principal = previous


# =============================================================================
# Mandanten-Kaskadenlöschung (Issue #56)
# =============================================================================
#
# Beim Löschen eines kompletten SessionTenant löscht Django alle abhängigen
# Objekte in einer Kaskade. Die post_delete-Receiver würden dabei NEUE
# SessionAuditLog-Zeilen für den gerade verschwindenden Mandanten anlegen —
# der Collector kennt diese Zeilen nicht, sie blieben mit hängendem
# Fremdschlüssel zurück und das abschließende DELETE des Mandanten schlägt
# mit IntegrityError fehl. Daher wird der Mandant während seiner Löschung
# markiert und das Protokollieren übersprungen (die Audit-Zeilen des
# Mandanten werden ohnehin mitkaskadiert — es geht keine Historie verloren).


def mark_tenant_deleting(tenant_pk):
    """Mandanten-PK als 'wird gerade kaskadengelöscht' markieren (pre_delete)."""
    audit_core.mark_root_deleting(_TENANT_SCOPE, tenant_pk)


def unmark_tenant_deleting(tenant_pk):
    """Markierung nach Abschluss der Kaskadenlöschung entfernen (post_delete)."""
    audit_core.unmark_root_deleting(_TENANT_SCOPE, tenant_pk)


def is_tenant_deleting(tenant_pk) -> bool:
    """Läuft für diesen Mandanten gerade eine Kaskadenlöschung?"""
    return audit_core.is_root_deleting(_TENANT_SCOPE, tenant_pk)


def tenant_pre_delete(sender, instance, **kwargs):
    """pre_delete(SessionTenant): Kaskadenlöschung beginnt."""
    mark_tenant_deleting(instance.pk)


def tenant_post_delete(sender, instance, **kwargs):
    """post_delete(SessionTenant): Kaskadenlöschung abgeschlossen, Kettenkopf entfernen (Issue #221)."""
    from apps.common import audit_chain

    unmark_tenant_deleting(instance.pk)
    audit_chain.drop_head(audit_chain.SESSION, instance.pk)


def resolve_tenant(instance):
    """Tenant eines Session-Objekts ermitteln (direkt oder über Relation)."""
    tenant = getattr(instance, "tenant", None)
    if tenant is not None:
        return tenant
    meeting = getattr(instance, "meeting", None)
    if meeting is not None:
        return meeting.tenant
    organization = getattr(instance, "organization", None)
    if organization is not None:
        return getattr(organization, "tenant", None)
    attendance = getattr(instance, "attendance", None)
    if attendance is not None:
        return attendance.meeting.tenant
    return None


def log_event(
    action: str,
    instance: Any,
    *,
    tenant: Any = None,
    user: Any = None,
    changes: Any = None,
    request: Any = None,
    on_behalf_of: Any = None,
    object_repr: str | None = None,
    actor_from_request: bool = True,
) -> Any:
    """
    Audit-Eintrag schreiben.

    Args:
        action: Aktion aus den SessionAuditLog-Choices
        instance: Betroffenes Model-Objekt
        tenant: SessionTenant (sonst aus instance abgeleitet)
        user: SessionUser (sonst aus dem aktuellen Request abgeleitet)
        changes: Optionaler Änderungs-Diff (dict)
        request: Optionaler Request (sonst Thread-Local)
        on_behalf_of: Vertretene Person (sonst aus :func:`in_vertretung`), Issue #222
        object_repr: Objekt-Beschreibung statt :func:`objekt_referenz` (Lesezugriffe: nur Referenz, Issue #221)
        actor_from_request: ohne ``user`` die angemeldete Person des Requests eintragen; ``False``, wenn der Request
            für jemand anderen handelt (ein Dienst mit Access-Token, #565), und nur ``user`` gilt
    """
    entry = build_event(
        action,
        instance,
        tenant=tenant,
        user=user,
        changes=changes,
        request=request,
        on_behalf_of=on_behalf_of,
        object_repr=object_repr,
        actor_from_request=actor_from_request,
    )
    if entry is not None:
        # Schreiben über die Hash-Kette des Mandanten (SessionAuditLog.save, Issue #221)
        entry.save()
    return entry


def log_events(entries: Iterable[Any]) -> list[Any]:
    """
    Vorbereitete Einträge (:func:`build_event`) eines Mandanten gesammelt an seine Hash-Kette hängen (Issue #715).

    Jeder Eintrag behält seine eigene laufende Nummer und seinen Hash, in der gegebenen Reihenfolge – wie
    nacheinander mit :func:`log_event` geschrieben, aber mit einer Sperre des Kettenkopfs statt einer je Eintrag.
    ``None`` (nichts zu protokollieren) wird übersprungen.
    """
    from apps.common import audit_chain

    return audit_chain.append_many(audit_chain.SESSION, [entry for entry in entries if entry is not None])


def build_event(
    action: str,
    instance: Any,
    *,
    tenant: Any = None,
    user: Any = None,
    changes: Any = None,
    request: Any = None,
    on_behalf_of: Any = None,
    object_repr: str | None = None,
    actor_from_request: bool = True,
) -> Any:
    """
    Audit-Eintrag wie :func:`log_event` aufbauen, ohne ihn zu speichern (für :func:`log_events`).

    ``None``, wenn nichts zu protokollieren ist (kein Mandant, Mandant wird gerade gelöscht).
    """
    from apps.session.models import SessionAuditLog

    tenant = tenant or resolve_tenant(instance)
    if tenant is None:
        return None

    # Issue #56: Während einer Mandanten-Kaskadenlöschung nichts protokollieren
    if is_tenant_deleting(tenant.pk):
        return None

    request = request or get_current_request()
    if request is not None and user is None and actor_from_request:
        session_user = getattr(request, "session_user", None)
        if session_user is not None and session_user.tenant_id == tenant.pk:
            user = session_user
    if user is None and actor_from_request:
        handelnd = _befehl_person.get()
        if handelnd is not None and handelnd.tenant_id == tenant.pk:
            user = handelnd
    ip_address, user_agent = audit_core.get_client_meta(request)

    if on_behalf_of is None and actor_from_request:
        on_behalf_of = getattr(_vertretung, "principal", None)
    if on_behalf_of is not None and on_behalf_of.tenant_id != tenant.pk:
        on_behalf_of = None

    return SessionAuditLog(
        tenant=tenant,
        user=user,
        on_behalf_of=on_behalf_of,
        ip_address=ip_address,
        user_agent=user_agent,
        action=action,
        model_name=instance.__class__.__name__,
        object_id=instance.pk,
        object_repr=(objekt_referenz(instance) if object_repr is None else object_repr)[:500],
        changes=changes or {},
    )


def log_role_assignment(
    session_user: Any,
    old_roles: Any,
    new_roles: Any,
    *,
    request: Any = None,
    user: Any = None,
    reason: str = "",
    extra: Any = None,
) -> Any:
    """
    Rollenzuweisung eines Nutzers protokollieren (Issue #221): hinzugefügte und entzogene Rollen.

    Die M2M-Zuordnung löst kein ``post_save`` aus; ohne diesen direkten Eintrag bliebe eine
    Rechteausweitung unsichtbar. Ohne Unterschied entsteht kein Eintrag. ``extra`` ergänzt
    weitere Angaben, z. B. die einladende Person bei einer angenommenen Einladung.
    """
    old = {role.pk: role.name for role in old_roles}
    new = {role.pk: role.name for role in new_roles}
    added = sorted(new[pk] for pk in new.keys() - old.keys())
    removed = sorted(old[pk] for pk in old.keys() - new.keys())
    if not added and not removed:
        return None
    changes: dict[str, Any] = {"hinzugefuegt": added, "entzogen": removed}
    if reason:
        changes["anlass"] = reason
    if extra:
        changes.update(extra)
    return log_event(
        "roles_changed", session_user, tenant=session_user.tenant, user=user, request=request, changes=changes
    )


# =============================================================================
# Lesezugriffe (Issue #221)
# =============================================================================
#
# Lesezugriffe auf nichtöffentliche Inhalte werden datensparsam protokolliert: wer, wann,
# welches Objekt – nie der Inhalt. Wiederholte Aufrufe desselben Objekts durch dieselbe Person
# innerhalb von READ_DEDUP_SECONDS fasst der Eintrag des ersten Aufrufs zusammen. Der Merker
# liegt in der ohnehin geladenen und gespeicherten Login-Session: Ein wiederholter Aufruf kostet
# keine Abfrage, ein neuer Eintrag die drei Abfragen der Hash-Kette. Scheitert das
# Protokollieren, wird der Fehler geloggt und die Seite trotzdem ausgeliefert.

#: Zeitfenster, in dem wiederholte Lesezugriffe zusammengefasst werden
READ_DEDUP_SECONDS = 600
#: Session-Schlüssel des Merkers und dessen Obergrenze (älteste Einträge fallen heraus)
READ_SESSION_KEY = "audit_read_seen"
READ_SESSION_MAX = 200
#: Eigener Merker für Abrufe über die Session-API (Issue #366): verdrängt nie die Merker der Oberfläche
READ_SESSION_KEY_API = "audit_read_seen_api"


def _meeting_date(meeting: Any) -> str:
    from datetime import datetime

    from django.utils import timezone
    from django.utils.dateparse import parse_datetime

    start = getattr(meeting, "start", None)
    if isinstance(start, str):
        # Mit Text angelegt (``objects.create(start="…")``): Ein Datum wird daraus erst beim Neuladen
        start = parse_datetime(start)
    if not isinstance(start, datetime):
        return "ohne Datum"
    return (timezone.localtime(start) if timezone.is_aware(start) else start).strftime("%d.%m.%Y")


def read_reference(instance: Any) -> str:
    """Neutrale Objekt-Referenz für Lesezugriffe – ohne Betreff oder Titel (Datensparsamkeit)."""
    name = instance.__class__.__name__
    if name == "SessionPaper":
        return f"Vorlage {instance.reference or instance.pk}"
    if name == "SessionMeeting":
        return f"Sitzung vom {_meeting_date(instance)}"
    if name == "SessionAgendaItem":
        return f"TOP {instance.number or '?'}, Sitzung vom {_meeting_date(instance.meeting)}"
    if name == "SessionProtocol":
        return f"Niederschrift, Sitzung vom {_meeting_date(instance.meeting)}"
    if name == "SessionTenant":
        return "Protokoll"
    if name == "SessionTenantGroup":
        # Leitstellen-Übersicht (Issue #317): ein Eintrag je Mandant der Gruppe
        return f"Leitstellen-Übersicht {instance.name}"
    return f"{name} {instance.pk}"


def objekt_referenz(instance: Any) -> str:
    """
    Objekt-Beschreibung eines Eintrags ohne ausdrückliche Angabe: bei Inhaltsobjekten (``INHALT_MODELLE``) neutral wie
    bei Lesezugriffen, ohne Betreff oder Titel, sonst ``str(instance)``.

    Lädt nichts nach (Signale bei jedem Speichern): Die Sitzung eines TOP oder einer Niederschrift erscheint nur, wenn
    sie schon geladen ist.
    """
    name = instance.__class__.__name__
    if name not in INHALT_MODELLE:
        return str(instance)
    if name in ("SessionPaper", "SessionMeeting"):
        return read_reference(instance)
    if name in ("SessionAgendaItem", "SessionProtocol"):
        art = f"TOP {instance.number or '?'}" if name == "SessionAgendaItem" else "Niederschrift"
        if instance._meta.get_field("meeting").is_cached(instance) and instance.meeting is not None:
            return f"{art}, Sitzung vom {_meeting_date(instance.meeting)}"
        return art
    if name == "SessionPaperVersion":
        return f"Vorlage {instance.reference or 'ohne Nummer'}, Fassung {instance.number}"
    return f"{name} {instance.pk}"


def read_logging_enabled(tenant: Any) -> bool:
    """Protokolliert der Mandant Lesezugriffe auf nichtöffentliche Inhalte? (Standard: ja)."""
    privacy = (tenant.settings or {}).get("privacy", {})
    if not isinstance(privacy, dict):
        return True
    return bool(privacy.get("read_logging", True))


def _read_seen(request: Any, key: str, now: float, merker: str = READ_SESSION_KEY) -> bool:
    session = getattr(request, "session", None)
    if session is None:
        return False
    seen = session.get(merker)
    if not isinstance(seen, dict):
        return False
    stamp = seen.get(key)
    return isinstance(stamp, int | float) and now - stamp < READ_DEDUP_SECONDS


def _remember_read(request: Any, key: str, now: float, merker: str = READ_SESSION_KEY) -> None:
    session = getattr(request, "session", None)
    if session is None:
        return
    seen = session.get(merker)
    fresh = {
        k: v
        for k, v in (seen.items() if isinstance(seen, dict) else [])
        if isinstance(v, int | float) and now - v < READ_DEDUP_SECONDS
    }
    fresh[key] = now
    if len(fresh) > READ_SESSION_MAX:
        fresh = dict(sorted(fresh.items(), key=lambda item: item[1])[-READ_SESSION_MAX:])
    session[merker] = fresh


def log_read(
    request: Any,
    instance: Any,
    *,
    tenant: Any,
    user: Any = None,
    action: str = "view",
    changes: Any = None,
    respect_setting: bool = True,
    dedup_suffix: str = "",
    reference: str | None = None,
    merker: str = READ_SESSION_KEY,
) -> Any:
    """
    Lesezugriff protokollieren – datensparsam, zusammengefasst, fehlertolerant.

    Args:
        request: aktueller Request (für Nutzer, Session-Merker und IP)
        instance: gelesenes Objekt (nur die Referenz wird gespeichert)
        tenant: Mandant
        user: SessionUser (sonst aus dem Request)
        action: ``view`` (Ansicht), ``download`` (erzeugtes Dokument) oder ``audit_view``
        changes: knappe Angaben zum Umfang, nie Inhalte
        respect_setting: False für Zugriffe, die immer protokolliert werden (Protokoll-Einsicht)
        dedup_suffix: unterscheidet Zugriffe auf dasselbe Objekt (z. B. verschiedene Filter)
        reference: Objekt-Beschreibung statt :func:`read_reference` (z. B. für eine Liste)
        merker: Session-Schlüssel des Merkers (eigener für die Session-API)

    Returns: der neue Eintrag oder ``None`` (abgeschaltet, zusammengefasst oder Fehler)
    """
    if respect_setting and not read_logging_enabled(tenant):
        return None
    now = time.time()
    key = f"{tenant.pk}:{action}:{instance.__class__.__name__}:{instance.pk}:{dedup_suffix}"
    if _read_seen(request, key, now, merker):
        return None
    try:
        entry = log_event(
            action,
            instance,
            tenant=tenant,
            user=user,
            changes=changes,
            request=request,
            object_repr=read_reference(instance) if reference is None else reference,
        )
    except Exception:
        # Die Seite darf am Protokoll nicht scheitern; der Fehler landet im Betriebslog
        logger.exception("Lesezugriff konnte nicht protokolliert werden")
        return None
    _remember_read(request, key, now, merker)
    return entry


#: Vermerk in Lesezugriffen über die Session-API (Issue #366)
API_READ_V1 = "Session-API v1"
API_READ_LEGACY = "Session-API, abgekündigter Pfad"


def log_api_reads(
    request: Any, instances: Any, *, tenant: Any, user: Any, liste: str, umfang: str, zugriff: str
) -> Any:
    """
    Lesezugriff über die Session-API protokollieren (Issue #366): **ein** Eintrag je Abruf mit den Referenzen
    und Kennungen der nichtöffentlichen Objekte der Antwort, nie Inhalte.

    So kostet ein Abruf höchstens einen Eintrag (die Abfragen der Hash-Kette), egal wie viele Objekte die Seite
    enthält. Zusammengefasst wird wie in der Oberfläche für ``READ_DEDUP_SECONDS``: derselbe Abruf mit denselben
    nichtöffentlichen Objekten derselben Person schreibt keinen weiteren Eintrag. Der Merker liegt getrennt von
    dem der Oberfläche (``READ_SESSION_KEY_API``), damit viele Abrufe deren Zusammenfassung nicht verdrängen.
    Liefert den neuen Eintrag oder ``None``.
    """
    items = list(instances)
    if not items:
        return None
    # Wie log_read: Das Protokoll darf die Antwort nie scheitern lassen, auch nicht beim Aufbau der Angaben
    try:
        ids = [str(item.pk) for item in items]
        digest = hashlib.sha256(",".join(sorted(ids)).encode()).hexdigest()[:16]
        changes = {
            "umfang": umfang,
            "zugriff": zugriff,
            "anzahl": len(items),
            "objekte": [read_reference(item) for item in items],
            "kennungen": ids,
        }
    except Exception:
        logger.exception("Lesezugriff über die Session-API konnte nicht protokolliert werden")
        return None
    return log_read(
        request,
        tenant,
        tenant=tenant,
        user=user,
        changes=changes,
        dedup_suffix=f"api:{liste}:{digest}",
        reference=f"{liste} ({zugriff})",
        merker=READ_SESSION_KEY_API,
    )


#: Vermerk in Abrufen über die nichtöffentliche Ausgabe (Profil Nichtöffentliches von kommParl, Issue #565)
API_READ_NONPUBLIC = "Nichtöffentliche Ausgabe (kommParl)"
#: Höchstzahl der Kennungen je Eintrag; darüber nennt der Eintrag nur die Anzahl der übrigen
NONPUBLIC_MAX_IDS = 1000


def log_nonpublic_read(
    request: Any,
    *,
    tenant: Any,
    user: Any,
    anwendung: str,
    anwendung_name: str,
    dienst: bool,
    abruf: str,
    objekte: list[str],
    action: str = "view",
    mandatsperson: Any = None,
) -> Any:
    """
    Abruf mit nichtöffentlichen Inhalten über die nichtöffentliche Ausgabe protokollieren (Issue #565): **jeder**
    Abruf, ohne Zusammenfassung und unabhängig von der Einstellung für Lesezugriffe, mit Person (``user``, das
    Session-Konto) oder Dienst, Anwendung (Client-ID) und den Kennungen der nichtöffentlichen Objekte, nie Inhalte.

    Anders als :func:`log_read` scheitert der Abruf, wenn der Eintrag nicht geschrieben werden kann: Nichtöffentliches
    ohne Eintrag im Prüfprotokoll gibt es nicht. Der Aufrufer fängt den Fehler und antwortet ohne Inhalte.

    Wer abruft, steht nur in ``user`` (``None`` bei einem Dienst) oder, bei einem Mandatskonto ohne Zugang zum
    Sitzungsdienst (#761), als ``mandatsperson`` im Eintrag; eine Anmeldung im Browser, deren Cookie die Anfrage
    zufällig mitbringt, gilt nicht (``actor_from_request=False``).
    """
    kennungen = list(dict.fromkeys(objekte))
    changes = {
        "zugriff": API_READ_NONPUBLIC,
        "abruf": abruf,
        "anwendung": anwendung,
        "anwendung_name": anwendung_name,
        "handelnd": "Dienst" if dienst else "Person",
        "anzahl": len(kennungen),
        "kennungen": kennungen[:NONPUBLIC_MAX_IDS],
    }
    if mandatsperson is not None:
        changes["mandatsperson"] = {"kennung": str(mandatsperson.pk), "name": mandatsperson.display_name}
    if len(kennungen) > NONPUBLIC_MAX_IDS:
        changes["weitere"] = len(kennungen) - NONPUBLIC_MAX_IDS
    return log_event(
        action,
        tenant,
        tenant=tenant,
        user=user,
        changes=changes,
        request=request,
        object_repr=f"{abruf} ({API_READ_NONPUBLIC}, {anwendung_name})",
        actor_from_request=False,
    )


# =============================================================================
# Signal-Receiver (in signals.py registriert)
# =============================================================================


#: Entschädigungen mit sprechenden Aktionen je Posten (Sitzungsgeld, Monatspauschalen, Issue #221)
ALLOWANCE_MODELS = frozenset({"SessionAllowance", "SessionMonthlyAllowance"})
_ALLOWANCE_STATUS_ACTIONS = {
    "approved": "allowance_approved",
    "paid": "allowance_paid",
    "cancelled": "allowance_cancelled",
}


def _special_action(old_instance, new_instance) -> str | None:
    """Spezial-Ereignisse aus Statuswechseln ableiten."""
    model_name = new_instance.__class__.__name__

    old_status = getattr(old_instance, "status", None)
    new_status = getattr(new_instance, "status", None)
    if old_status != new_status:
        if model_name in ALLOWANCE_MODELS and new_status in _ALLOWANCE_STATUS_ACTIONS:
            return _ALLOWANCE_STATUS_ACTIONS[new_status]
        # Issue #318: Rücknahme einer veröffentlichten Niederschrift ist keine erneute Genehmigung
        if model_name == "SessionProtocol" and old_status == "published" and new_status == "approved":
            return "unpublish"
        if new_status == "approved":
            return "approve"
        if new_status == "published":
            return "publish"

    if model_name == "SessionMeeting":
        old_state = getattr(old_instance, "meeting_state", None)
        new_state = getattr(new_instance, "meeting_state", None)
        if old_state != new_state and new_state == "invitation_sent":
            return "invitation_sent"
        old_sent = getattr(old_instance, "invitation_sent_at", None)
        new_sent = getattr(new_instance, "invitation_sent_at", None)
        if old_sent is None and new_sent is not None:
            return "invitation_sent"

    if getattr(old_instance, "is_withdrawn", False) is False and getattr(new_instance, "is_withdrawn", False) is True:
        return "withdraw"

    return None


def audit_pre_save(sender, instance, **kwargs):
    """Alten Zustand für den Diff laden."""
    audit_core.capture_old_state(sender, instance)


def created_event(instance: Any, *, tenant: Any = None) -> Any:
    """
    Eintrag für ein neu angelegtes Objekt, wie ihn :func:`audit_post_save` schreibt – ungespeichert.

    Für gesammelt angelegte Objekte (``bulk_create`` löst keine Signale aus, Issue #715); schreiben mit
    :func:`log_events`.
    """
    action = "allowance_created" if instance.__class__.__name__ in ALLOWANCE_MODELS else "create"
    return build_event(action, instance, tenant=tenant)


def changed_event(old_instance: Any, instance: Any, *, tenant: Any = None) -> Any:
    """
    Eintrag für eine Änderung (inkl. Spezial-Ereignisse), wie ihn :func:`audit_post_save` schreibt – ungespeichert.

    ``old_instance`` ist der gespeicherte Stand vor der Änderung. ``None``, wenn sich nichts geändert hat.
    Für gesammelt gespeicherte Änderungen (``bulk_update``, Issue #715); schreiben mit :func:`log_events`.
    """
    changes = build_changes(old_instance, instance)
    if not changes:
        return None
    # Inhaltsfelder: nur die Tatsache der Änderung (wie bei verschlüsselten Feldern), nie alter oder neuer Wert
    for name in CONTENT_FIELDS.get(instance.__class__.__name__, ()):
        if name in changes:
            changes[name] = {"alt": CHANGED, "neu": CHANGED}
    action = _special_action(old_instance, instance) or "update"
    return build_event(action, instance, tenant=tenant, changes=changes)


def audit_post_save(sender, instance, created, **kwargs):
    """create/update (inkl. Spezial-Ereignisse) protokollieren."""
    if kwargs.get("raw"):
        return
    if created:
        entry = created_event(instance)
    else:
        old_instance = getattr(instance, "_audit_old", None)
        entry = build_event("update", instance) if old_instance is None else changed_event(old_instance, instance)
    if entry is not None:
        entry.save()


def audit_post_delete(sender, instance, **kwargs):
    """delete protokollieren (übersprungen während Mandanten-Kaskadenlöschung)."""
    # Schneller Pfad ohne DB-Zugriff: direkte tenant_id-Objekte (Issue #56)
    tenant_id = getattr(instance, "tenant_id", None)
    if tenant_id is not None and is_tenant_deleting(tenant_id):
        return
    log_event("delete", instance)
