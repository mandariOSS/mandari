# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückmeldung der Verwaltung an die Fraktion (Issue #316, Fortsetzung von #40).

Passiert in Session etwas am eingereichten Antrag (Eingang, Umwandlung in eine Vorlage, Beratung
terminiert, Ergebnis, Beschluss), meldet ein Signal die Antrags-ID. Nach dem Commit der
Session-Transaktion baut :func:`sync_application` den öffentlich zulässigen Rückmeldestand
(:mod:`apps.session.services.application_feedback`) und

1. setzt den Work-Status über die definierten Übergänge (``Motion.advance_to``) – aber nur, wenn sich
   der von der Verwaltung abgeleitete Stand geändert hat,
2. meldet jedes Ereignis genau einmal (Schlüssel in :class:`MotionAdministrationEvent`),
3. benachrichtigt Autor:in und Federführung – nur mit Angaben aus dem öffentlichen Stand.

Sicherheit: Die Zuordnung läuft ausschließlich über die gespeicherte Verknüpfung
``Motion.session_application``; zusätzlich muss die einreichende Organisation des Antrags die
Organisation des Dokuments sein. Fehler werden protokolliert und nie an Session weitergereicht – die
Verwaltung speichert ungestört.

**Andere Installation** (Issue #542): Arbeitet die Verwaltung in einer anderen mandari-Installation, gibt es kein
Signal. Der Zeitplan ``befehl:verwaltung_rueckmeldung_abrufen`` holt den Stand alle 15 Minuten mit dem Token der
Verbindung (:func:`sync_remote`) und hält Wartezeiten der Gegenstelle ein. Der Stand kommt in der Form der
Session-API v1 (``Feedback.as_dict``) und wird hier zum selben ``Feedback``; Status, Ereignisse und
Benachrichtigungen entstehen genau wie bei derselben Installation. Zugeordnet wird nur über
``RemoteSubmission`` des Dokuments und nur, solange die Organisation mit dieser Installation verbunden ist.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from django.db import transaction
from django.db.models import Case, CharField, F, OuterRef, Q, QuerySet, Subquery, Value, When
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from apps.session.services import application_feedback
from apps.session.services.application_feedback import Decision, Feedback, Station

from .models import Motion, MotionAdministrationEvent, RemoteSubmission, StatusTransitionError

if TYPE_CHECKING:
    from apps.session.models import SessionApplication
    from apps.tenants.models import Membership

logger = logging.getLogger(__name__)

#: Beschlussergebnis → Work-Status
OUTCOME_STATUS = {"approved": "adopted", "rejected": "rejected", "noted": "completed", "withdrawn": "withdrawn"}
#: Status, die die Rückmeldung der Verwaltung setzen darf (auch als Zwischenschritte)
FEEDBACK_STATUSES = frozenset({"submitted", "at_admin", "on_agenda", "adopted", "completed", "rejected", "withdrawn"})
#: Zwischenschritte beim Einreichen: Wer mit Freigaberecht einreicht, gibt damit frei
SUBMISSION_VIA = frozenset({"internal_review", "approved", "at_admin"})
#: Antragsstatus, deren Wechsel die Fraktion erfährt (eingereicht meldet die Einreichung selbst)
NOTIFIED_APPLICATION_STATUSES = frozenset({"received", "in_review", "accepted", "converted", "rejected", "withdrawn"})


@dataclass(frozen=True)
class Event:
    key: str
    kind: str
    title: str
    message: str


# =============================================================================
# Rückmeldestand für die Anzeige
# =============================================================================


def feedback_for(motion: Motion) -> Feedback | None:
    """Aktueller, öffentlich zulässiger Rückmeldestand eines eingereichten Dokuments (oder None)."""
    if motion.session_application_id is None:
        if not motion.administration_status:
            # Nie bei einer Verwaltung eingereicht: keine Abfrage (Seiten mit Abfragebudget)
            return None
        remote = remote_submission_for(motion)
        return feedback_from_dict(remote.feedback) if remote is not None and remote.feedback else None
    application = motion.session_application
    if application is None or application.submitting_organization_id != motion.organization_id:
        return None
    return application_feedback.build(application)


def remote_submission_for(motion: Motion) -> RemoteSubmission | None:
    """Einreichung des Dokuments bei einer anderen Installation (Issue #542) oder ``None``."""
    try:
        return motion.remote_submission
    except RemoteSubmission.DoesNotExist:
        return None


#: Kennungen der Gegenstelle, die in Schlüsseln der Ereignisse landen (``MotionAdministrationEvent.key``, 200 Zeichen)
_KENNUNG = re.compile(r"[A-Za-z0-9:._-]{1,80}")
#: Ergebnisse eines Beschlusses (``FeedbackDecision`` der Session-API v1)
_ERGEBNISSE = frozenset(OUTCOME_STATUS)


def remote_feedback_clean(data: Any) -> dict[str, Any]:
    """
    Rückmeldestand einer anderen Installation in der Form der Session-API v1, nur mit bekannten Feldern und begrenzten
    Längen (Issue #542). Was nicht passt, fällt weg oder wird leer; gespeichert wird nur diese Form.
    """
    data = data if isinstance(data, dict) else {}
    paper = data.get("paper") if isinstance(data.get("paper"), dict) else {}
    stations = [_station_clean(item) for item in _liste(data.get("stations")) if isinstance(item, dict)]
    decision = data.get("decision")
    return {
        "id": _text(data.get("id"), 36),
        "tenant_name": _text(data.get("tenant_name"), 255),
        "reference": _text(data.get("reference"), 100),
        "status": _text(data.get("status"), 40),
        "status_label": _text(data.get("status_label"), 100),
        "submitted_at": _zeit_text(data.get("submitted_at")),
        "received_at": _zeit_text(data.get("received_at")),
        "paper": {
            "converted": paper.get("converted") is True,
            "public": paper.get("public") is True,
            "reference": _text(paper.get("reference"), 50) or None,
            "reference_label": _text(paper.get("reference_label"), 50),
        },
        "stations": stations[:100],
        "decision": _decision_clean(decision) if isinstance(decision, dict) else None,
    }


def _station_clean(item: dict[str, Any]) -> dict[str, Any]:
    order = item.get("order")
    order = order if isinstance(order, int) and not isinstance(order, bool) and 0 <= order < 10_000 else 0
    if item.get("public") is not True:
        return {"order": order, "public": False}
    return {
        "key": _kennung(item.get("key")),
        "order": order,
        "public": True,
        "meeting": _kennung(item.get("meeting")) or None,
        "organization": _text(item.get("organization"), 200),
        "role": _text(item.get("role"), 40),
        "role_label": _text(item.get("role_label"), 100),
        "decisive": item.get("decisive") is True,
        "meeting_name": _text(item.get("meeting_name"), 300) or None,
        "start": _zeit_text(item.get("start")),
        "cancelled": item.get("cancelled") is True,
        "agenda_number": _text(item.get("agenda_number"), 20) or None,
        "removed_from_agenda": item.get("removed_from_agenda") is True,
        "result": _text(item.get("result"), 20) or None,
        "result_label": _text(item.get("result_label"), 100) or None,
        "resolution_number": _text(item.get("resolution_number"), 50) or None,
    }


def _decision_clean(item: dict[str, Any]) -> dict[str, Any] | None:
    result = item.get("result")
    if not isinstance(result, str) or result not in _ERGEBNISSE:
        return None
    return {
        "station": _kennung(item.get("station")),
        "result": result,
        "result_label": _text(item.get("result_label"), 100),
        "organization": _text(item.get("organization"), 200),
        "decided_on": _text(item.get("decided_on"), 10) if _date(item.get("decided_on")) else None,
        "resolution_number": _text(item.get("resolution_number"), 50) or None,
    }


def _liste(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any, laenge: int) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()[:laenge]


def _kennung(value: Any) -> str:
    text = value if isinstance(value, str) else ""
    return text if _KENNUNG.fullmatch(text) else ""


def _zeit_text(value: Any) -> str | None:
    zeitpunkt = _datetime(value)
    return zeitpunkt.isoformat() if zeitpunkt else None


def feedback_from_dict(data: dict[str, Any]) -> Feedback:
    """
    ``Feedback`` aus der Form der Session-API v1 (Issue #542), über :func:`remote_feedback_clean`. Nichtöffentliche
    Stationen tragen nur ihre Reihenfolge; öffentliche nennen ``key`` und ``meeting`` für Ereignisse ohne Doppel.
    """
    data = remote_feedback_clean(data)
    paper = data["paper"]
    stations = tuple(_station_from_dict(item) for item in data["stations"])
    decision = data["decision"]
    return Feedback(
        application_id=data["id"],
        application_reference=data["reference"],
        application_status=data["status"],
        application_status_label=data["status_label"],
        submitted_at=_datetime(data["submitted_at"]),
        received_at=_datetime(data["received_at"]),
        tenant_name=data["tenant_name"],
        reference_label=paper["reference_label"] or "Drucksache",
        converted=paper["converted"],
        paper_public=paper["public"],
        paper_reference=paper["reference"] or "",
        stations=stations,
        decision=_decision_from_dict(decision) if decision else None,
    )


def _station_from_dict(item: dict[str, Any]) -> Station:
    order = item["order"]
    if not item["public"]:
        return Station(key=f"nichtoeffentlich:{order}", order=order, public=False)
    return Station(
        key=item["key"] or f"station:{order}",
        order=order,
        public=True,
        organization=item["organization"],
        role=item["role"],
        role_label=item["role_label"],
        decisive=item["decisive"],
        meeting_key=item["meeting"] or ("termin" if item["meeting_name"] else ""),
        meeting_name=item["meeting_name"] or "",
        start=_datetime(item["start"]),
        cancelled=item["cancelled"],
        agenda_number=item["agenda_number"] or "",
        removed_from_agenda=item["removed_from_agenda"],
        result=item["result"] or "",
        result_label=item["result_label"] or "",
        resolution_number=item["resolution_number"] or "",
    )


def _decision_from_dict(item: dict[str, Any]) -> Decision:
    return Decision(
        station_key=item["station"],
        result=item["result"],
        result_label=item["result_label"],
        organization=item["organization"],
        decided_on=_date(item["decided_on"]),
        resolution_number=item["resolution_number"] or "",
    )


def _datetime(value: Any) -> datetime | None:
    """Zeitpunkt aus ISO 8601 mit Uhrzeit; ohne Zeitzone gilt UTC (Anzeige in Ortszeit braucht eine)."""
    if not isinstance(value, str) or "T" not in value or len(value) > 40:
        return None
    try:
        zeitpunkt = parse_datetime(value)
    except ValueError:
        return None
    if zeitpunkt is not None and timezone.is_naive(zeitpunkt):
        zeitpunkt = timezone.make_aware(zeitpunkt, UTC)
    return zeitpunkt


def _date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) > 10:
        return None
    try:
        return parse_date(value)
    except ValueError:
        return None


def with_administration_reference(queryset: QuerySet[Motion]) -> QuerySet[Motion]:
    """
    Drucksachennummer für Listen als ``administration_reference`` annotieren (eine Unterabfrage).

    Dieselbe Regel wie :func:`feedback_for`: erste Vorlage des Antrags, Nummer nur wenn veröffentlicht,
    und nur für Anträge der eigenen Organisation.
    """
    from apps.session.models import SessionPaper
    from apps.session.oparl_publication import UNVEROEFFENTLICHT

    published_reference = Case(
        When(Q(is_public=True) & ~Q(status__in=UNVEROEFFENTLICHT), then=F("reference")),
        default=Value(""),
        output_field=CharField(),
    )
    first_paper = (
        SessionPaper.objects.filter(
            source_application=OuterRef("session_application"),
            source_application__submitting_organization=OuterRef("organization"),
            tenant=OuterRef("session_application__tenant"),
        )
        .order_by("created_at")
        .annotate(published_reference=published_reference)
        .values("published_reference")[:1]
    )
    # Andere Installation (Issue #542): Nummer aus dem zuletzt abgerufenen Stand, nur bei veröffentlichter Vorlage
    return queryset.annotate(administration_reference=Subquery(first_paper, output_field=CharField()))


def fill_remote_references(motions: Any, organization: Any) -> None:
    """
    Drucksachennummer für Einreichungen bei einer anderen Installation (Issue #542) an Dokumenten einer Liste setzen,
    deren ``administration_reference`` leer ist. Der Stand liegt verschlüsselt und lässt sich nicht in der Abfrage
    lesen; die Liste lädt ``remote_submission`` mit (``select_related``), entschlüsselt wird nur für diese Dokumente.
    """
    for motion in motions:
        if getattr(motion, "administration_reference", "") or motion.session_application_id:
            continue
        remote = remote_submission_for(motion)
        if remote is None:
            continue
        motion.organization = organization  # dieselbe Organisation, keine Abfrage beim Entschlüsseln
        motion.administration_reference = remote.paper_reference


def target_status(feedback: Feedback) -> str:
    """Work-Status, der dem Stand der Verwaltung entspricht."""
    if feedback.decision is not None:
        return OUTCOME_STATUS[feedback.decision.result]
    if feedback.application_status == "withdrawn":
        return "withdrawn"
    if feedback.application_status == "rejected":
        return "rejected"
    if any(
        station.public and station.scheduled and not station.cancelled and not station.removed_from_agenda
        for station in feedback.stations
    ):
        return "on_agenda"
    if feedback.application_status == "submitted":
        return "submitted"
    return "at_admin"


# =============================================================================
# Anstoß aus den Session-Signalen
# =============================================================================


def schedule_sync(application_id: Any) -> None:
    """Rückmeldung nach dem Commit der Session-Transaktion anstoßen (bricht nie ab)."""
    if application_id is None:
        return
    transaction.on_commit(lambda: _safe_sync(application_id), robust=True)


def _safe_sync(application_id: Any) -> None:
    try:
        sync_application(application_id)
    except Exception:  # noqa: BLE001 – Rückmeldungen dürfen die Verwaltung nie stören
        logger.exception("Rückmeldung an Work für Antrag %s fehlgeschlagen", application_id)


def sync_application(application_id: Any) -> list[Event]:
    """
    Rückmeldestand eines Antrags ins verknüpfte Work-Dokument übernehmen.

    Returns:
        Die neu gemeldeten Ereignisse (für Tests und Protokoll).
    """
    from apps.session.models import SessionApplication

    application = SessionApplication.objects.select_related("tenant").filter(pk=application_id).first()
    if application is None:
        return []
    motion = (
        Motion.objects.select_related("organization", "author__user", "responsible__user")
        .filter(session_application=application)
        .first()
    )
    if motion is None:
        return []
    if application.submitting_organization_id != motion.organization_id:
        # Verknüpfung passt nicht mehr zur einreichenden Organisation: nichts preisgeben
        logger.warning("Rückmeldung verworfen: Antrag %s gehört nicht zur Organisation des Dokuments", application.pk)
        return []

    feedback = application_feedback.build(application)
    with transaction.atomic():
        locked = Motion.objects.select_for_update().get(pk=motion.pk)
        _apply_status(locked, feedback)
        # Erste Rückmeldung für ein Dokument, das vor Issue #316 eingereicht wurde: Stand übernehmen,
        # ohne alles Bisherige noch einmal zu melden.
        silent = not MotionAdministrationEvent.objects.filter(motion=locked).exists()
        new_events = _record_events(locked, feedback)
    if silent:
        return new_events
    for event in _collapse(new_events):
        _notify(motion, event.title, event.message)
    return new_events


# =============================================================================
# Andere Installation: Abruf über die Session-API v1 (Issue #542)
# =============================================================================

#: Abstand der Abrufe ohne Wartezeit der Gegenstelle
SYNC_INTERVAL = timedelta(minutes=15)
#: Abzug vom Abstand nach einem erfolgreichen Abruf (Dauer eines Abrufs, höchstens die Gesamtfrist)
SYNC_PUFFER = timedelta(minutes=1)
#: So viele Einreichungen höchstens je Lauf
SYNC_BATCH = 200
#: Endgültige Antragsstände: Danach ändert sich nur noch der Beschluss nicht mehr
FINAL_STATUSES = frozenset({"withdrawn", "rejected"})


#: Eine Vormerkung, die niemand festgehalten hat, schließt der Zeitplan danach selbst ab (dieselbe Fassung der
#: Verbindung vorausgesetzt): etwa wenn das Festhalten scheiterte und die Person es nicht wiederholt hat
VORMERKUNG_FRIST = timedelta(minutes=30)


def remote_due(now: datetime | None = None) -> QuerySet[RemoteSubmission]:
    """
    Einreichungen, deren Stand jetzt abzurufen ist: nicht abgeschlossen, Wartezeit vorbei. Vormerkungen (siehe
    ``ris_submission.remember_remote_receipt``) erst nach ``VORMERKUNG_FRIST``: Bis dahin hält die Person selbst fest.
    """
    now = now or timezone.now()
    return RemoteSubmission.objects.filter(
        Q(next_sync_at__isnull=True) | Q(next_sync_at__lte=now),
        Q(feedback_at__isnull=False) | Q(submitted_at__lte=now - VORMERKUNG_FRIST),
        abgeschlossen=False,
    ).order_by("feedback_at", "created_at")


def sync_remote(remote: RemoteSubmission) -> list[Event]:
    """
    Rückmeldestand einer Einreichung bei einer anderen Installation abrufen und übernehmen (siehe Moduldokumentation).

    Störungen der Verbindung (Token abgelehnt) erscheinen in den Einstellungen der Organisation; eine Wartezeit der
    Gegenstelle (``Retry-After``) verschiebt den nächsten Abruf. Liefert die neu gemeldeten Ereignisse.
    """
    return _sync_remote(remote)[0]


def _sync_remote(remote: RemoteSubmission, beginn: datetime | None = None) -> tuple[list[Event], Any]:
    """
    Wie :func:`sync_remote`, dazu der ``VerwaltungError`` eines gescheiterten Abrufs (sonst ``None``). ``beginn``: Beginn
    des Laufs, nach dem sich der nächste Termin richtet (ohne Angabe jetzt).
    """
    from . import ris_submission, verwaltung_entfernt

    beginn = beginn or timezone.now()

    motion = Motion.objects.select_related("organization", "author__user", "responsible__user").get(pk=remote.motion_id)
    connection = ris_submission.get_connection(motion.organization)
    vormerkung = ris_submission.vorgemerkt(remote)
    if (
        connection is None
        or not connection.is_remote
        or connection.remote_url != remote.remote_url
        or (vormerkung and not ris_submission.gleiche_fassung(remote, connection))
    ):
        # Verbindung getrennt oder auf eine andere Verwaltung umgestellt (eine Vormerkung: neu verbunden): nichts
        # abrufen, nichts preisgeben
        _remote_state(remote, error="getrennt", wait=SYNC_INTERVAL * 4)
        return [], None
    try:
        roh = verwaltung_entfernt.rueckmeldung_holen(connection, remote.application_id)
        data = remote_feedback_clean(roh)
    except verwaltung_entfernt.VerwaltungError as fehler:
        if fehler.code in verwaltung_entfernt.DAUERHAFT:
            ris_submission.record_remote_error(connection, fehler.code)
        wait = timedelta(seconds=fehler.retry_after) if fehler.retry_after else SYNC_INTERVAL
        _remote_state(remote, error=fehler.code, wait=max(wait, SYNC_INTERVAL))
        return [], fehler
    ris_submission.record_remote_reachable(connection)

    if vormerkung:
        # Angenommen, aber nie festgehalten: wie beim Festhalten abschließen (Status, Ereignisse ohne Benachrichtigung,
        # Bestätigung an die einreichende Person, falls noch Mitglied)
        try:
            ris_submission.record_remote_receipt(motion, remote.eingereicht_von, connection, roh)
        except ris_submission.SubmissionError:
            _remote_state(remote, error="fehler", wait=SYNC_INTERVAL * 4)
        return [], None
    if data == remote.feedback and not remote.sync_error:
        # Unverändert: nur den nächsten Abruf festhalten (keine weiteren Schreibvorgänge je Abruf)
        RemoteSubmission.objects.filter(pk=remote.pk).update(next_sync_at=_next_sync(beginn))
        return [], None
    feedback = feedback_from_dict(data)
    with transaction.atomic():
        locked = Motion.objects.select_for_update().get(pk=motion.pk)
        remote.motion = locked
        remote.set_feedback(data)
        if data["reference"]:
            # Methoden der verschlüsselten Felder entstehen erst mit dem Modell (EncryptedTextField)
            cast(Any, remote).set_reference_encrypted(data["reference"])
        remote.abgeschlossen = is_final(data)
        remote.feedback_at = timezone.now()
        remote.next_sync_at = _next_sync(beginn)
        remote.sync_error = ""
        remote.save(
            update_fields=[
                "feedback_encrypted",
                "reference_encrypted",
                "abgeschlossen",
                "feedback_at",
                "next_sync_at",
                "sync_error",
            ]
        )
        _apply_status(locked, feedback)
        silent = not MotionAdministrationEvent.objects.filter(motion=locked).exists()
        new_events = _record_events(locked, feedback)
    if silent:
        return new_events, None
    for event in _collapse(new_events):
        _notify(motion, event.title, event.message)
    return new_events, None


def _next_sync(beginn: datetime) -> datetime:
    """
    Nächster Abruf nach einem erfolgreichen: am Takt des Zeitplans, gerechnet ab dem Beginn des Laufs, nicht ab dem Ende
    dieses Abrufs. So wählt der nächste Lauf auch Einreichungen aus, die in einem langen Sammellauf spät dran waren;
    eine Minute Puffer für die Ungenauigkeit des Takts.
    """
    return beginn + SYNC_INTERVAL - SYNC_PUFFER


def is_final(data: dict[str, Any]) -> bool:
    """Endgültiger Stand (bereinigte Form): zurückgenommen, abgelehnt oder mit Beschluss; danach kein Abruf mehr."""
    decision = data.get("decision")
    return data.get("status") in FINAL_STATUSES or (isinstance(decision, dict) and bool(decision.get("result")))


def apply_remote_feedback(motion: Motion, feedback: Feedback) -> list[Event]:
    """Status und Ereignisse eines Stands übernehmen, ohne Benachrichtigung (erster Stand beim Festhalten)."""
    _apply_status(motion, feedback)
    return _record_events(motion, feedback)


def _remote_state(remote: RemoteSubmission, *, error: str, wait: timedelta) -> None:
    RemoteSubmission.objects.filter(pk=remote.pk).update(sync_error=error, next_sync_at=timezone.now() + wait)


#: Sperre gegen parallele Läufe des Zeitplans; länger als ein Lauf dauern kann (``SYNC_BATCH`` mal Gesamtfrist)
SYNC_LOCK = "work:verwaltung-rueckmeldung:sperre"
SYNC_LOCK_SECONDS = 60 * 60
#: Codes, nach denen der Lauf die übrigen Einreichungen derselben Organisation auslässt
_VERBINDUNG_GESTOERT = frozenset({"nicht_erreichbar", "ueberlastet", "anmeldung", "kein_recht", "demo"})


def sync_remote_due(limit: int = SYNC_BATCH) -> int:
    """
    Alle fälligen Einreichungen abrufen (Zeitplan); eine gestörte Einreichung hält die anderen nicht auf. Ist eine
    Gegenstelle nicht erreichbar oder lehnt sie ab, lässt der Lauf die übrigen Einreichungen derselben Organisation aus
    und verschiebt sie mit derselben Wartezeit. Läuft schon ein Lauf, tut ein zweiter nichts (Cache-Sperre).
    """
    from django.core.cache import cache

    if not cache.add(SYNC_LOCK, 1, timeout=SYNC_LOCK_SECONDS):
        return 0
    count = 0
    beginn = timezone.now()
    gestoert: dict[Any, tuple[str, timedelta]] = {}
    try:
        for remote in list(remote_due(beginn).select_related("motion__organization")[:limit]):
            organisation = remote.motion.organization_id
            if organisation in gestoert:
                code, wait = gestoert[organisation]
                _remote_state(remote, error=code, wait=wait)
                continue
            try:
                _events, fehler = _sync_remote(remote, beginn)
            except Exception:  # noqa: BLE001 – ein Fehler je Einreichung stoppt den Lauf nicht
                logger.exception(
                    "Rückmeldung aus einer anderen Installation für Dokument %s gescheitert", remote.motion_id
                )
                _remote_state(remote, error="fehler", wait=SYNC_INTERVAL)
                fehler = None
            if fehler is not None and fehler.code in _VERBINDUNG_GESTOERT:
                wait = timedelta(seconds=fehler.retry_after) if fehler.retry_after else SYNC_INTERVAL
                gestoert[organisation] = (fehler.code, max(wait, SYNC_INTERVAL))
            count += 1
    finally:
        cache.delete(SYNC_LOCK)
    return count


def _apply_status(motion: Motion, feedback: Feedback) -> None:
    """Work-Status nachziehen, wenn sich der Stand der Verwaltung geändert hat."""
    target = target_status(feedback)
    if target == motion.administration_status:
        return
    motion.administration_status = target
    motion.save(update_fields=["administration_status"])
    if motion.status == target or motion.status not in FEEDBACK_STATUSES:
        # Außerhalb der Rückmelde-Status (z. B. archiviert, zurück in Entwurf) entscheidet die Fraktion
        return
    try:
        motion.advance_to(target, via=FEEDBACK_STATUSES)
    except StatusTransitionError:
        logger.info("Kein Übergang von %s zu %s für Dokument %s", motion.status, target, motion.pk)


# =============================================================================
# Ereignisse (idempotent) und Benachrichtigungstexte
# =============================================================================


def _record_events(motion: Motion, feedback: Feedback) -> list[Event]:
    # Doppelte Schlüssel (z. B. zwei Stationen derselben Sitzung) nur einmal melden
    candidates = list({event.key: event for event in _events(motion, feedback)}.values())
    if not candidates:
        return []
    known = set(
        MotionAdministrationEvent.objects.filter(motion=motion, key__in=[e.key for e in candidates]).values_list(
            "key", flat=True
        )
    )
    new = [event for event in candidates if event.key not in known]
    MotionAdministrationEvent.objects.bulk_create(
        [MotionAdministrationEvent(motion=motion, key=event.key, kind=event.kind) for event in new],
        ignore_conflicts=True,
    )
    return new


def _events(motion: Motion, feedback: Feedback) -> list[Event]:
    """
    Alle Ereignisse, die der aktuelle Stand belegt – Texte nur aus öffentlich zulässigen Angaben.

    Termine und Ergebnisse sind an die Sitzung gebunden: Eine Station berät die Vorlage je Sitzung
    einmal. Speichern, Umsortieren, TOP-Anlage oder Neu-Nummerieren erzeugen deshalb nie eine zweite
    Meldung; eine Verschiebung auf eine andere Sitzung ist ein neuer Termin.
    """
    prefix = feedback.application_id
    title = motion.title
    ref = feedback.display_reference or "ohne Nummer"
    events: list[Event] = []

    status = feedback.application_status
    if status in NOTIFIED_APPLICATION_STATUSES:
        label = feedback.application_status_label
        if status == "converted" and feedback.paper_reference:
            message = (
                f"Ihr Antrag „{title}“ ({feedback.application_reference}) wurde bei {feedback.tenant_name} in eine "
                f"Vorlage umgewandelt: {feedback.reference_label} {feedback.paper_reference}."
            )
        else:
            message = (
                f"Ihr Antrag „{title}“ ({feedback.application_reference}) hat bei {feedback.tenant_name} "
                f"jetzt den Status „{label}“."
            )
        events.append(Event(f"{prefix}:antrag:{status}", "status", f"Verwaltung: {label}", message))

    if feedback.paper_reference:
        events.append(
            Event(
                f"{prefix}:vorlage:{feedback.paper_reference}",
                "paper",
                f"{feedback.reference_label} {feedback.paper_reference}",
                f"Ihr Antrag „{title}“ wird bei {feedback.tenant_name} als {feedback.reference_label} "
                f"{feedback.paper_reference} geführt.",
            )
        )

    for station in feedback.public_stations:
        if station.scheduled and not station.cancelled:
            events.append(
                Event(
                    f"{prefix}:termin:{station.meeting_key}",
                    "scheduled",
                    "Beratung terminiert",
                    f"Ihr Antrag „{title}“ ({ref}) wird am {_when(station)} im Gremium „{station.organization}“ "
                    f"beraten ({station.role_label}).",
                )
            )
        if not station.result or not station.scheduled:
            continue
        decision = feedback.decision
        if decision is not None and decision.station_key == station.key:
            number = f" Beschlussnummer: {decision.resolution_number}." if decision.resolution_number else ""
            events.append(
                Event(
                    f"{prefix}:beschluss:{station.meeting_key}:{station.result}",
                    "decision",
                    f"Beschluss: {station.result_label}",
                    f"Ihr Antrag „{title}“ ({ref}) wurde am {_day(station)} im Gremium „{station.organization}“ "
                    f"entschieden: {station.result_label}.{number}",
                )
            )
        else:
            events.append(
                Event(
                    f"{prefix}:ergebnis:{station.meeting_key}:{station.result}",
                    "result",
                    f"Beratungsergebnis: {station.result_label}",
                    f"Ihr Antrag „{title}“ ({ref}) wurde am {_day(station)} im Gremium „{station.organization}“ "
                    f"beraten ({station.role_label}): {station.result_label}.",
                )
            )
    return events


def _collapse(events: list[Event]) -> list[Event]:
    """Umwandlung mit Nummer meldet die Nummer bereits – keine zweite Benachrichtigung dafür."""
    kinds = {event.kind for event in events}
    converted_with_number = any(e.kind == "status" and e.key.endswith(":antrag:converted") for e in events)
    if converted_with_number and "paper" in kinds:
        return [event for event in events if event.kind != "paper"]
    return events


def _when(station: Station) -> str:
    if station.start is None:
        return "einem noch offenen Termin"
    return timezone.localtime(station.start).strftime("%d.%m.%Y um %H:%M Uhr")


def _day(station: Station) -> str:
    if station.start is None:
        return "einem nicht genannten Tag"
    return timezone.localtime(station.start).strftime("%d.%m.%Y")


def _recipients(motion: Motion) -> list[Membership]:
    """Autor:in und Federführung – nur aktive Mitglieder der Organisation des Dokuments."""
    recipients: list[Membership] = []
    for member in (motion.author, motion.responsible):
        if (
            member is not None
            and member.is_active
            and member.organization_id == motion.organization_id
            and all(member.pk != known.pk for known in recipients)
        ):
            recipients.append(member)
    return recipients


def _notify(motion: Motion, title: str, message: str) -> None:
    from apps.work.notifications.services import NotificationHub

    for recipient in _recipients(motion):
        try:
            NotificationHub.notify_motion_ris_status(motion, recipient, title, message)
        except Exception:  # noqa: BLE001 – eine gescheiterte Benachrichtigung stoppt die übrigen nicht
            logger.exception("Benachrichtigung zur Rückmeldung für Dokument %s fehlgeschlagen", motion.pk)


# =============================================================================
# Einreichung: Ereignis festhalten und Eingangsbestätigung
# =============================================================================


def record_submission(motion: Motion, application: SessionApplication) -> None:
    """Einreichung als erstes Ereignis festhalten (danach meldet die Rückmeldung jede Änderung)."""
    record_submission_key(motion, application.pk)


def record_submission_key(motion: Motion, application_id: Any) -> None:
    """Erstes Ereignis zur Kennung des Antrags, auch in einer anderen Installation (Issue #542)."""
    MotionAdministrationEvent.objects.get_or_create(
        motion=motion, key=f"{application_id}:antrag:submitted", defaults={"kind": "submitted"}
    )


@dataclass(frozen=True)
class RemoteTenant:
    name: str
    reference_label: str


@dataclass(frozen=True)
class RemoteApplication:
    """
    Antrag bei einer anderen Installation, wie ihn Seiten und Mails von ``SessionApplication`` lesen (Issue #542):
    Eingangsnummer, Status, Eingang, Verwaltung. Inhalte des Antrags kennt Work selbst; die andere Installation liefert
    sie nicht zurück.
    """

    pk: Any
    reference: str
    status: str
    status_label: str
    submitted_at: datetime | None
    received_at: datetime | None
    tenant: RemoteTenant
    remote_url: str
    target_organization: None = None
    resolution_proposal: str = ""
    justification: str = ""
    financial_impact: str = ""

    def get_status_display(self) -> str:
        return self.status_label

    def get_application_type_display(self) -> str:
        return ""


def remote_application(motion: Motion) -> RemoteApplication | None:
    """``RemoteApplication`` aus der Einreichung des Dokuments bei einer anderen Installation, sonst ``None``."""
    remote = remote_submission_for(motion)
    if remote is None:
        return None
    feedback = feedback_from_dict(remote.feedback or {})
    return RemoteApplication(
        pk=remote.application_id,
        reference=remote.reference or feedback.application_reference,
        status=feedback.application_status or "submitted",
        status_label=feedback.application_status_label or "Eingereicht",
        submitted_at=remote.submitted_at,
        received_at=feedback.received_at,
        tenant=RemoteTenant(name=remote.tenant_name or feedback.tenant_name, reference_label=feedback.reference_label),
        remote_url=remote.remote_url,
    )


def send_receipt(motion_id: Any, membership_id: Any) -> bool:
    """
    Eingangsbestätigung an die einreichende Person – über den Mailweg der Organisation (eigenes SMTP
    oder mandari-Versand). Ein Versandfehler wird protokolliert und nie weitergereicht.
    """
    from apps.tenants.models import Membership
    from apps.work.organization.emails import absolute_url, send_organization_mail

    try:
        motion = Motion.objects.select_related("organization", "session_application__tenant").get(pk=motion_id)
        membership = Membership.objects.select_related("user").get(
            pk=membership_id, organization_id=motion.organization_id
        )
        application = motion.session_application or remote_application(motion)
        if application is None or not membership.user.email:
            return False
        status_url = absolute_url(
            reverse("work:document_submit_ris", kwargs={"org_slug": motion.organization.slug, "motion_id": motion.pk})
        )
        return send_organization_mail(
            motion.organization,
            template="submission_receipt.html",
            subject=f"Eingangsbestätigung: {application.reference} bei {application.tenant.name}",
            to=membership.user.email,
            context={
                "motion": motion,
                "application": application,
                "recipient": membership.user,
                "status_url": status_url,
            },
        )
    except Exception:  # noqa: BLE001 – die Einreichung ist bereits erfolgt
        logger.exception("Eingangsbestätigung für Dokument %s konnte nicht versendet werden", motion_id)
        return False
