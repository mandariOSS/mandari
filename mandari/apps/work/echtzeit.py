# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Aktualisierung in Work (Issue #1821, Anleitung ``docs/ECHTZEIT.md``): Themen, ihre Prüfung und die Quellen.

Themen
    ``fraktionssitzung.<sitzung>``: alles, was eine geöffnete Fraktionssitzung zeigt (Anwesenheit und Zusagen,
    Tagesordnung, Vorschläge, Beschlüsse, Protokolleinträge, Stand der Sitzung). Abonnieren darf, wer die Sitzung auf
    ihrer Seite sehen darf: aktive Mitgliedschaft ohne Gaststatus mit ``faction.view_public`` und Sichtbarkeit nach der
    Sitzungsart (``sitzungsarten.darf_sehen``). Nichtöffentliches braucht keine eigene Prüfung: Über den Socket geht kein
    Inhalt, und die Seite holt ihren Stand mit den eigenen Rechten.
    ``ich.benachrichtigungen``: Glocke und Zahlen an der Navigation der Person.

Quellen
    Speichern und Löschen von Sitzung, Teilnahme, TOP, Beschluss und Protokolleintrag melden die Sitzung. Die Notizen
    eines TOPs speichert ``sitzung.notizen_speichern`` ohne Signal (``QuerySet.update``): Sie laufen schon live über das
    Mitschreiben (``faction.live``) und lösen keinen Abruf der ganzen Seite aus. Den Zähler der Glocke meldet
    ``NotificationHub`` überall dort, wo er seinen Zwischenspeicher verwirft.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any, Final

from apps.common import echtzeit

FRAKTIONSSITZUNG: Final = "fraktionssitzung"
BENACHRICHTIGUNGEN: Final = "benachrichtigungen"


def fraktionssitzung(meeting_id: Any) -> str:
    """Thema einer Fraktionssitzung (Vorlagen: ``fraktionssitzung.<uuid>``)."""
    return echtzeit.thema(FRAKTIONSSITZUNG, meeting_id)


def _fraktionssitzungen_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    from apps.tenants.models import Membership

    from .faction.models import FactionMeeting
    from .faction.sitzungsarten import darf_sehen

    mitgliedschaften = {
        m.organization_id: m
        for m in Membership.objects.filter(
            user_id=konto.pk, is_active=True, is_guest=False, organization__is_active=True
        ).select_related("organization")
    }
    if not mitgliedschaften:
        return []
    sitzungen = FactionMeeting.objects.filter(
        pk__in=kennungen, organization_id__in=list(mitgliedschaften)
    ).select_related("meeting_type")
    erlaubt = []
    for sitzung in sitzungen:
        mitglied = mitgliedschaften[sitzung.organization_id]
        if mitglied.has_permission("faction.view_public") and darf_sehen(mitglied, sitzung):
            erlaubt.append(sitzung.pk)
    return erlaubt


def _sitzung(meeting_id: Any) -> list[str]:
    return [fraktionssitzung(meeting_id)] if meeting_id else []


def _sitzung_des_tops(item_id: Any) -> list[str]:
    from .faction.models import FactionAgendaItem

    return _sitzung(FactionAgendaItem.objects.filter(pk=item_id).values_list("meeting_id", flat=True).first())


def benachrichtigungen_melden(konten: Iterable[Any]) -> None:
    """Glocke der ``konten`` (Kennungen der Konten) nach dem Commit neu laden lassen."""
    echtzeit.melden_ich(konten, BENACHRICHTIGUNGEN)


def register() -> None:
    """Themenarten und Quellen anmelden (aus ``WorkConfig.ready``)."""
    from .faction.models import (
        FactionAgendaItem,
        FactionAttendance,
        FactionDecision,
        FactionMeeting,
        FactionProtocolEntry,
    )

    echtzeit.registrieren(FRAKTIONSSITZUNG, _fraktionssitzungen_pruefen)
    echtzeit.ich_bereich(BENACHRICHTIGUNGEN)

    echtzeit.quelle(FactionMeeting, lambda sitzung: _sitzung(sitzung.pk))
    echtzeit.quelle(FactionAttendance, lambda teilnahme: _sitzung(teilnahme.meeting_id))
    echtzeit.quelle(FactionAgendaItem, lambda top: _sitzung(top.meeting_id))
    echtzeit.quelle(FactionProtocolEntry, lambda eintrag: _sitzung(eintrag.meeting_id))
    echtzeit.quelle(FactionDecision, lambda beschluss: _sitzung_des_tops(beschluss.agenda_item_id))
