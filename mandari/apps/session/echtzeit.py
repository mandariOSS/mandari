# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Aktualisierung in Session (Issue #1821, Anleitung ``docs/ECHTZEIT.md``): Themen und ihre Prüfung.

Themen
    ``gremiensitzung.<sitzung>``: alles, was eine geöffnete Sitzung zeigt (Cockpit, Sitzungsseite): Stand der
    Sitzung, Tagesordnung, Anwesenheit, Störungen, Niederschrift. Abonnieren darf, wer die Sitzung sehen darf: aktives
    Konto in einem aktiven Mandanten, Sichtrecht für Sitzungen, nichtöffentliche Sitzungen nur mit dem NÖ-Recht
    (``SessionMeeting.objects.visible_to``, wie die Seiten und das bisherige Cockpit). Über den Socket geht kein
    Inhalt; jede Ansicht holt ihren Stand mit den eigenen Rechten.

Quellen
    Die Signale der Sitzung (``signals.cockpit_post_save``/``cockpit_post_delete``) bündeln Änderungen je Sitzung und
    Transaktion (``cockpit_service.notify_on_commit``); ``cockpit_service.notify`` meldet das Thema. Ebenso gebündelt
    melden Ladungsversand und Empfänger (Zustellung, Empfangsbestätigung, Erinnerung) für Ladung und Rückmeldungen;
    was per ``QuerySet.update`` speichert (Briefe zur Post, Bestätigung im Portal), ruft ``sitzung_melden`` selbst. Ist
    Session abgeschaltet (``MODUL_SESSION=aus``), meldet ``register`` nichts an, und ``sitzung_melden`` tut nichts.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any, Final

from apps.common import echtzeit

GREMIENSITZUNG: Final = "gremiensitzung"

#: Themen angemeldet (``register``, nur mit aktivem Session)? Sonst meldet ``sitzung_melden`` nichts.
_angemeldet = False


def gremiensitzung(meeting_id: Any) -> str:
    """Thema einer Sitzung (Vorlagen: ``gremiensitzung.<uuid>``)."""
    return echtzeit.thema(GREMIENSITZUNG, meeting_id)


def sitzung_melden(meeting_id: Any) -> None:
    """Offene Ansichten der Sitzung nach dem Commit benachrichtigen (scheitert nie an der Aktion)."""
    if _angemeldet and meeting_id is not None:
        echtzeit.melden(gremiensitzung(meeting_id))


def _sitzungen_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    """
    Sitzungen, die das Konto sieht: je Mandant, in dem es aktiv ist, eine Abfrage über dieselbe Auswahl wie die Seiten
    (``visible_to`` mit dem Zugriff der Person, ``rechte.pruefung.zugriff_fuer``).
    """
    from apps.session.models import SessionMeeting, SessionUser
    from apps.session.rechte.pruefung import zugriff_fuer
    from apps.session.services.cockpit_service import VIEW_PERMISSION

    je_mandant: dict[Any, list[uuid.UUID]] = {}
    for kennung, tenant_id in SessionMeeting.objects.filter(pk__in=kennungen).values_list("pk", "tenant_id"):
        je_mandant.setdefault(tenant_id, []).append(kennung)
    if not je_mandant:
        return []
    erlaubt: list[uuid.UUID] = []
    for konto_im_mandanten in (
        SessionUser.objects.filter(
            user_id=konto.pk, is_active=True, tenant__is_active=True, tenant_id__in=list(je_mandant)
        )
        .select_related("tenant")
        .prefetch_related("roles")
    ):
        zugriff = zugriff_fuer(konto_im_mandanten)
        if VIEW_PERMISSION not in zugriff:
            continue
        erlaubt += (
            SessionMeeting.objects.visible_to(zugriff)
            .filter(pk__in=je_mandant[konto_im_mandanten.tenant_id], tenant_id=konto_im_mandanten.tenant_id)
            .values_list("pk", flat=True)
        )
    return erlaubt


def _empfaenger_melden(empfaenger: Any) -> None:
    """Empfänger einer Ladung geändert: Sitzung des Versands melden (gebündelt je Transaktion)."""
    from apps.session.models import SessionInvitationDispatch, SessionInvitationRecipient
    from apps.session.services.cockpit_service import notify_on_commit

    feld = SessionInvitationRecipient._meta.get_field("dispatch")
    if feld.is_cached(empfaenger):
        meeting_id = feld.get_cached_value(empfaenger).meeting_id
    else:
        meeting_id = (
            SessionInvitationDispatch.objects.filter(pk=empfaenger.dispatch_id)
            .values_list("meeting_id", flat=True)
            .first()
        )
    notify_on_commit(meeting_id)


def register() -> None:
    """Themenarten und Quellen anmelden (aus ``SessionConfig.ready``, nur mit aktivem Session)."""
    global _angemeldet
    from apps.session.models import SessionInvitationDispatch, SessionInvitationRecipient
    from apps.session.services.cockpit_service import notify_on_commit

    echtzeit.registrieren(GREMIENSITZUNG, _sitzungen_pruefen)
    echtzeit.beobachten(SessionInvitationDispatch, lambda versand: notify_on_commit(versand.meeting_id))
    echtzeit.beobachten(SessionInvitationRecipient, _empfaenger_melden)
    _angemeldet = True
