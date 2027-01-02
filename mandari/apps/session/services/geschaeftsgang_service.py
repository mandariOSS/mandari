# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geschäftsgang von Anträgen und Anfragen (Issue #1769): Federführung, Stationen der Ämter, Zwischenstand und Fristen.

- **Federführung:** ein Amt bearbeitet den Antrag. Wer diesem Amt zugeordnet ist (Einstellungen „Mitzeichnung und
  Ämter“), steuert den Vorgang; dazu alle mit dem Recht „Anträge bearbeiten“.
- **Stationen:** beteiligte Ämter geben eine Stellungnahme ab, gleichzeitig oder nacheinander. An der Reihe sind alle
  offenen Stationen mit der niedrigsten Reihenfolge (``naechste_starten``).
- **Zwischenstand:** eine kurze Meldung mit Wartegrund für die Einreichenden, getrennt von allem Internen. Die jüngste
  gilt; jede hält fest, bis wann sie galt.
- **Fristen:** die Antwortfrist folgt der genauesten Regel des Mandanten (``passende_regel``) und zählt ab dem Tag nach
  dem Eingang (§§ 187, 188 BGB). Fällt sie auf ein Wochenende, bleibt es dabei; Ausnahmen setzt die Verwaltung am Antrag.

Vertretung wie bei der Mitzeichnung (Issue #222): Wer eine Person im Umfang „Arbeitsvorrat“ vertritt, handelt für deren
Ämter, wenn die vertretene Person Anträge selbst sehen darf.

Geschrieben wird nur aus ``apps/session/befehle/geschaeftsgang.py`` und ``antraege.py``.
"""

from __future__ import annotations

import calendar
import logging
from collections.abc import Collection, Iterable
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.db import transaction
from django.db.models import Q, QuerySet
from django.urls import reverse
from django.utils import timezone

from ..rechte.aemter import eigene_aemter, konten_der_aemter
from ..rechte.bereiche import AMT
from ..rechte.pruefung import eigener_zugriff
from . import delegation_service

if TYPE_CHECKING:
    from ..models import SessionApplication, SessionApplicationStation, SessionResponsePeriod, SessionUser

logger = logging.getLogger(__name__)

#: Rechte: den Vorgang sehen und steuern
SEHEN: Final = "view_applications"
STEUERN: Final = "antrag.beantworten"
#: „Sehen“ im Rechtekatalog – für Personen, für die jemand handelt oder die Post bekommen
SEHEN_RECHT: Final = "antrag.sehen"
#: Mailart (geht immer als Auftrag raus)
MAIL: Final = "session.geschaeftsgang"
#: Stände vor der Bearbeitung; mit dem ersten Schritt im Geschäftsgang steht der Antrag auf „In Prüfung“
VOR_DER_BEARBEITUNG: Final = ("submitted", "received")
#: Ereignis für Fachverfahren und Work (Vertrag ``hub/contracts/schemas/submission.progress_changed``)
EREIGNIS: Final = "submission.progress_changed"


# =============================================================================
# Fristen
# =============================================================================


def gremientyp(antrag: SessionApplication) -> str:
    """
    Typ des einreichenden Gremiums. Einreichungen aus mandari Work kommen von einer Fraktion oder Gruppe; bis die
    Verwaltung das Gremium einträgt, gilt für sie die Regel für Fraktionen.
    """
    if antrag.origin_organization is not None:
        return str(antrag.origin_organization.organization_type)
    return "faction" if antrag.submitting_organization_id else ""


def passende_regel(tenant_id: Any, art: str, typ: str) -> SessionResponsePeriod | None:
    """Genaueste Regel: zuerst Art und Gremium, dann nur die Art, dann nur das Gremium, zuletzt die für alle."""
    from ..models import SessionResponsePeriod

    regeln = SessionResponsePeriod.objects.filter(
        tenant_id=tenant_id, application_type__in={"", art}, organization_type__in={"", typ}
    )
    return max(regeln, key=lambda r: (bool(r.application_type), bool(r.organization_type)), default=None)


def fristende(eingang: date, menge: int, einheit: str) -> date:
    """Letzter Tag der Frist; Monate enden am Tag gleicher Zahl, sonst am Monatsletzten (§ 188 Abs. 2 und 3 BGB)."""
    if einheit == "months":
        monate = eingang.year * 12 + eingang.month - 1 + menge
        jahr, monat = monate // 12, monate % 12 + 1
        return date(jahr, monat, min(eingang.day, calendar.monthrange(jahr, monat)[1]))
    return eingang + timedelta(days=menge * (7 if einheit == "weeks" else 1))


def frist_setzen(antrag: SessionApplication) -> None:
    """Antwortfrist nach der passenden Regel; ohne Regel keine. Speichert nicht."""
    regel = passende_regel(antrag.tenant_id, antrag.application_type, gremientyp(antrag))
    antrag.response_period = regel
    eingang = timezone.localtime(antrag.submitted_at).date() if antrag.submitted_at else timezone.localdate()
    antrag.response_due = fristende(eingang, regel.amount, regel.unit) if regel is not None else None


# =============================================================================
# Zuständigkeit
# =============================================================================


def aemter(session_user: SessionUser) -> dict[Any, SessionUser | None]:
    """Ämter, für die diese Person handelt: die eigenen (``None``) und die vertretener Personen (die Person)."""
    ergebnis: dict[Any, SessionUser | None] = dict.fromkeys(eigene_aemter(session_user))
    for person in delegation_service.principals(session_user, delegation_service.SCOPE_WORKLIST):
        # Nie mehr, als die vertretene Person selbst darf: mit Geltungsbereich nur ihre Ämter darin
        zugriff = eigener_zugriff(person)
        ueberall, im_bereich = zugriff.mandantenweit(SEHEN_RECHT), zugriff.kontext.kennungen(SEHEN_RECHT, AMT)
        for kennung in eigene_aemter(person):
            if ueberall or str(kennung) in im_bereich:
                ergebnis.setdefault(kennung, person)
    return ergebnis


def darf_steuern(antrag: SessionApplication, rechte: Collection[str], eigene: Collection[Any]) -> bool:
    """Antragsbearbeitung oder federführendes Amt: Stationen, Termin, Zwischenstand und Antwort."""
    return STEUERN in rechte or (antrag.lead_department_id is not None and antrag.lead_department_id in eigene)


def meine_antraege(session_user: SessionUser) -> QuerySet[SessionApplication]:
    """Arbeitsvorrat „Meine Ämter“: offene Anträge, die ein eigenes Amt führt oder zu denen es an der Reihe ist."""
    from ..models import SessionApplication

    kennungen = list(aemter(session_user))
    if not kennungen:
        return SessionApplication.objects.none()
    an_der_reihe = Q(
        stations__department__in=kennungen, stations__status="requested", stations__started_at__isnull=False
    )
    return (
        SessionApplication.objects.filter(
            Q(lead_department__in=kennungen) | an_der_reihe, tenant_id=session_user.tenant_id
        )
        .exclude(status__in=SessionApplication.FINAL_STATUSES)
        .distinct()
    )


# =============================================================================
# Ablauf
# =============================================================================


def in_bearbeitung(antrag: SessionApplication, session_user: SessionUser | None) -> bool:
    """Eingegangener Antrag wird mit dem ersten Schritt „In Prüfung“; hält den Eingang fest. Speichert nicht."""
    if antrag.status not in VOR_DER_BEARBEITUNG:
        return False
    antrag.status = "in_review"
    if antrag.received_at is None:
        antrag.received_at, antrag.received_by = timezone.now(), session_user
    return True


def naechste_starten(antrag: SessionApplication) -> list[SessionApplicationStation]:
    """Alle offenen Stationen mit der niedrigsten Reihenfolge sind an der Reihe; liefert die neu begonnenen."""
    offen = list(antrag.stations.filter(status="requested").select_related("department").order_by("order"))
    begonnen = []
    for station in offen:
        if station.order == offen[0].order and station.started_at is None:
            station.started_at = timezone.now()
            station.save(update_fields=["started_at"])
            begonnen.append(station)
    return begonnen


def zwischenstand(antrag: SessionApplication) -> Any:
    """Geltender Zwischenstand (der jüngste, solange die Bearbeitung läuft) oder ``None``."""
    return antrag.progress.filter(ended_at__isnull=True).select_related("department").first()


def zwischenstand_beenden(antrag: SessionApplication) -> None:
    antrag.progress.filter(ended_at__isnull=True).update(ended_at=timezone.now())


def beenden(antrag: SessionApplication) -> None:
    """Mit dem Abschluss enden offene Anforderungen und der Zwischenstand (aus ``SessionApplication.save``)."""
    for station in antrag.stations.filter(status="requested"):
        station.status, station.completed_at = "cancelled", timezone.now()
        station.save(update_fields=["status", "completed_at"])
    zwischenstand_beenden(antrag)


def aktuelle_aemter(antrag: SessionApplication) -> list[Any]:
    """Wo der Vorgang gerade liegt: die Ämter an der Reihe, sonst das federführende; nach dem Abschluss keines."""
    if not antrag.is_open:
        return []
    aktiv = [station.department for station in antrag.stations.all() if station.is_active]
    if aktiv:
        return aktiv
    return [antrag.lead_department] if antrag.lead_department is not None else []


def melden(antrag: SessionApplication, anlass: str) -> None:
    """
    Schritt im Geschäftsgang melden: Ereignis an die Drehscheibe und Hinweis an Work, beides in dieser Transaktion.

    Die Nutzlast nennt Kennungen, Codes und Daten, nie Texte oder Personen; den Stand holen Empfänger über den
    Rückmeldestand (``application_feedback``), der weglässt, was intern ist.
    """
    from ..rueckmeldung_hinweise import schedule_sync

    nutzlast: dict[str, Any] = {"submission": str(antrag.pk), "change": anlass, "status": antrag.status}
    if antrag.submitting_organization_id:
        nutzlast["submitting_organization"] = str(antrag.submitting_organization_id)
    if antrag.lead_department_id:
        nutzlast["lead_department"] = str(antrag.lead_department_id)
    if aktuell := [str(amt.pk) for amt in aktuelle_aemter(antrag)]:
        nutzlast["current_departments"] = aktuell
    if (stand := zwischenstand(antrag)) is not None and stand.waiting_reason:
        nutzlast["waiting_reason"] = stand.waiting_reason
    for feld in ("response_due", "expected_on", "completed_on"):
        if (tag := getattr(antrag, feld)) is not None:
            nutzlast[feld] = tag.isoformat()
    _ereignis(antrag, nutzlast)
    schedule_sync(antrag.pk)


def _ereignis(antrag: SessionApplication, nutzlast: dict[str, Any]) -> None:
    """Ereignis nach dem Schalter des Mandanten; im Schattenbetrieb bleibt der Schritt trotz eines Fehlers bestehen."""
    from apps.events import CanonicalRef, publish, tenant_ref

    from .. import hub_events

    modus = hub_events.mode(antrag.tenant)
    if modus == hub_events.AUS:
        return

    def schreiben() -> None:
        publish(
            EREIGNIS,
            version=1,
            aggregate=CanonicalRef("Submission", antrag.pk),
            tenant=tenant_ref("session", antrag.tenant_id),
            visibility="nichtoeffentlich",
            payload=nutzlast,
        )

    if modus == hub_events.AKTIV:
        schreiben()
        return
    try:
        with transaction.atomic():
            schreiben()
    except Exception as exc:  # noqa: BLE001 – Schattenbetrieb: der Schritt im Geschäftsgang geht vor
        logger.warning("Ereignis %s im Schattenbetrieb übersprungen (%s)", EREIGNIS, type(exc).__name__)


# =============================================================================
# Mails an die Ämter
# =============================================================================


def empfaenger(antrag: SessionApplication, amt_ids: Iterable[Any], *, ausser: SessionUser | None = None) -> list[str]:
    """Adressen der Personen eines Amts, die diesen Antrag sehen dürfen, und ihrer Vertretungen; ohne ``ausser``."""
    from ..models import SessionUser

    personen = [
        person
        for person in SessionUser.objects.filter(
            konten_der_aemter(antrag.tenant_id, list(amt_ids)),
            tenant_id=antrag.tenant_id,
            is_active=True,
            user__is_active=True,
        )
        .select_related("user", "tenant")
        .prefetch_related("roles")
        if eigener_zugriff(person).gilt_fuer(SEHEN_RECHT, antrag)
    ]
    alle = personen + [
        vertretung
        for vertretung, _ in delegation_service.notification_deputies(personen)
        if eigener_zugriff(vertretung).gilt_fuer(SEHEN_RECHT, antrag)
    ]
    return sorted({p.user.email for p in alle if p.user.email and (ausser is None or p.pk != ausser.pk)})


def adresse(antrag: SessionApplication) -> str:
    pfad = reverse(
        "session:application_detail", kwargs={"tenant_slug": antrag.tenant.slug, "application_id": antrag.pk}
    )
    return f"{str(settings.SITE_URL).rstrip('/')}{pfad}"


def bezeichnung(antrag: SessionApplication) -> str:
    return f"{antrag.reference} „{antrag.title}“" if antrag.reference else f"„{antrag.title}“"


def _senden(antrag: SessionApplication, an: list[str], betreff: str, satz: str) -> None:
    from apps.common import mail

    if not an:
        return
    text = f"Guten Tag,\n\n{satz}\n\nZum Vorgang: {adresse(antrag)}\n\nMit freundlichen Grüßen\n{antrag.tenant.name}"
    if not mail.send(kind=MAIL, subject=betreff, body=text, to=an, fail_silently=True):
        logger.warning("Mail zum Geschäftsgang von %s nicht versendet.", antrag.pk)


def _nach_commit(antrag: SessionApplication, amt_ids: list[Any], betreff: str, satz: str, von: Any) -> None:
    if not amt_ids:
        return
    transaction.on_commit(lambda: _senden(antrag, empfaenger(antrag, amt_ids, ausser=von), betreff, satz), robust=True)


def federfuehrung_mitteilen(antrag: SessionApplication, von: SessionUser | None) -> None:
    if antrag.lead_department is None:
        return
    frist = f" Die Antwortfrist endet am {antrag.response_due:%d.%m.%Y}." if antrag.response_due else ""
    _nach_commit(
        antrag,
        [antrag.lead_department_id],
        f"Federführung: {antrag.reference or antrag.title}",
        f"{antrag.lead_department.name} ist jetzt federführend für {bezeichnung(antrag)}.{frist}",
        von,
    )


def stationen_mitteilen(
    antrag: SessionApplication, stationen: list[SessionApplicationStation], von: SessionUser | None
) -> None:
    """Ämtern an der Reihe die Anforderung mitteilen."""
    for station in stationen:
        bis = f" bis zum {station.due_on:%d.%m.%Y}" if station.due_on else ""
        _nach_commit(
            antrag,
            [station.department_id],
            f"Stellungnahme angefordert: {antrag.reference or antrag.title}",
            f"zu {bezeichnung(antrag)} wird {station.department.name}{bis} um eine Stellungnahme gebeten.",
            von,
        )


def stellungnahme_mitteilen(antrag: SessionApplication, station: SessionApplicationStation, von: Any) -> None:
    """Dem federführenden Amt mitteilen, dass eine Stellungnahme vorliegt und ob noch welche offen sind."""
    if antrag.lead_department_id is None:
        return
    offen = antrag.stations.filter(status="requested").count()
    rest = "Damit liegen alle Stellungnahmen vor." if not offen else f"Noch offen: {offen}."
    _nach_commit(
        antrag,
        [antrag.lead_department_id],
        f"Stellungnahme liegt vor: {antrag.reference or antrag.title}",
        f"{station.department.name} hat zu {bezeichnung(antrag)} Stellung genommen. {rest}",
        von,
    )
