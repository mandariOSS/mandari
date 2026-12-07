# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Aktualisierung in Session (Issue #1821, Anleitung ``docs/ECHTZEIT.md``): Themen und ihre Prüfung.

Themen
    ``gremiensitzung.<sitzung>``: alles, was eine geöffnete Sitzung zeigt (Cockpit, Sitzungsseite, Ladung,
    Rückmeldungen): Stand der Sitzung, Tagesordnung, Anwesenheit, Störungen, Niederschrift, Versände.
    ``vorlage.<vorlage>``: die Seite einer Vorlage (Stand und Freigabe, Beratungsfolge, Beratungshistorie, Mitzeichnung,
    Anlagen, Fassungen, Bezüge).

    Abonnieren darf, wer die Sitzung bzw. Vorlage sehen darf: aktives Konto in einem aktiven Mandanten, Sichtrecht,
    Nichtöffentliches nur mit dem NÖ-Recht (``visible_to`` wie die Seiten). Über den Socket geht kein Inhalt; jede
    Ansicht holt ihren Stand mit den eigenen Rechten.

Quellen
    Die Signale der Sitzung (``signals.cockpit_post_save``/``cockpit_post_delete``) bündeln Änderungen je Sitzung und
    Transaktion (``cockpit_service.notify_on_commit``); ``cockpit_service.notify`` meldet das Thema. Ebenso gebündelt
    melden Ladungsversand und Empfänger (Zustellung, Empfangsbestätigung, Erinnerung) für Ladung und Rückmeldungen;
    was per ``QuerySet.update`` speichert (Briefe zur Post, Bestätigung im Portal), ruft ``sitzung_melden`` selbst.

    Eine Vorlage meldet sich selbst und ihre Bezugsvorlage (Unternummern); ihre Beratungsstationen, TOPs, Anlagen,
    Mitzeichnungen und Fassungen melden die Vorlage. Wechselt ein TOP oder eine Unternummer die Vorlage, erfährt es
    auch die bisherige (``_audit_old`` aus dem Audit-Signal). Technische Felder (Texterkennung, OParl-Verknüpfung,
    Zeitstempel) melden allein nichts; Massenanlagen (``bulk_create``, Demo- und Lastdaten) ebenfalls nicht.

    Ist Session abgeschaltet (``MODUL_SESSION=aus``), meldet ``register`` nichts an, und ``sitzung_melden`` tut nichts.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from typing import Any, Final

from apps.common import echtzeit

GREMIENSITZUNG: Final = "gremiensitzung"
VORLAGE: Final = "vorlage"
#: Felder, deren alleinige Änderung keine Vorlagenseite ändert (Zeitstempel, OParl-Verknüpfung, erkannter Text)
TECHNISCH: Final = ("updated_at", "public_modified_at", "nonpublic_updated_at", "oparl_paper", "oparl_file")
ANLAGE_TECHNISCH: Final = (*TECHNISCH, "text_content")
#: Felder eines TOPs, die die Beratungshistorie einer Vorlage nicht zeigt: Zeiten und Abstimmungsablauf aus dem Cockpit,
#: Stimmen (nur das Ergebnis steht dort), Umsetzung. ``nur`` ginge nicht: Volles Speichern (Formulare) meldet dann nie.
TOP_OHNE_HISTORIE: Final = (
    *TECHNISCH,
    "start_time",
    "end_time",
    "vote_opened_at",
    "vote_closed_at",
    "voting_method",
    "is_election",
    "votes_yes",
    "votes_no",
    "votes_abstain",
    "implementation_status",
    "implementation_recipient",
    "implementation_deadline",
    "implementation_note",
    "implementation_public",
    "implementation_public_note",
    "implementation_updated_at",
    "implementation_updated_by",
)

#: Themen angemeldet (``register``, nur mit aktivem Session)? Sonst melden ``sitzung_melden``/``vorlagen_melden`` nichts.
_angemeldet = False


def gremiensitzung(meeting_id: Any) -> str:
    """Thema einer Sitzung (Vorlagen: ``gremiensitzung.<uuid>``)."""
    return echtzeit.thema(GREMIENSITZUNG, meeting_id)


def vorlage(paper_id: Any) -> str:
    """Thema einer Vorlage (Vorlagen: ``vorlage.<uuid>``)."""
    return echtzeit.thema(VORLAGE, paper_id)


def sitzung_melden(meeting_id: Any) -> None:
    """Offene Ansichten der Sitzung nach dem Commit benachrichtigen (scheitert nie an der Aktion)."""
    if _angemeldet and meeting_id is not None:
        echtzeit.melden(gremiensitzung(meeting_id))


def vorlagen_melden(*paper_ids: Any) -> None:
    """Offene Seiten der Vorlagen nach dem Commit benachrichtigen (``None`` wird übersprungen)."""
    kennungen = {paper_id for paper_id in paper_ids if paper_id is not None}
    if _angemeldet and kennungen:
        echtzeit.melden(*(vorlage(paper_id) for paper_id in sorted(kennungen, key=str)))


def _pruefung(modell_name: str, recht: str) -> Callable[[Any, list[uuid.UUID]], Iterable[uuid.UUID]]:
    """
    Prüfung für Sitzungen oder Vorlagen: Welche ``kennungen`` sieht das Konto? Je Mandant, in dem es aktiv ist, eine
    Abfrage über dieselbe Auswahl wie die Seiten (``visible_to`` mit dem Zugriff der Person,
    ``rechte.pruefung.zugriff_fuer``); ohne ``recht`` keine.
    """

    def pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
        from django.apps import apps

        from apps.session.models import SessionUser
        from apps.session.rechte.pruefung import zugriff_fuer

        modell = apps.get_model("session", modell_name)
        je_mandant: dict[Any, list[uuid.UUID]] = {}
        for kennung, tenant_id in modell.objects.filter(pk__in=kennungen).values_list("pk", "tenant_id"):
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
            if recht not in zugriff:
                continue
            erlaubt += (
                modell.objects.visible_to(zugriff)
                .filter(pk__in=je_mandant[konto_im_mandanten.tenant_id], tenant_id=konto_im_mandanten.tenant_id)
                .values_list("pk", flat=True)
            )
        return erlaubt

    return pruefen


def _empfaenger_melden(empfaenger: Any) -> None:
    """Empfänger einer Ladung geändert: Sitzung des Versands melden (gebündelt je Transaktion)."""
    from apps.session.models import SessionInvitationDispatch, SessionInvitationRecipient
    from apps.session.services.cockpit_service import notify_on_commit

    feld = SessionInvitationRecipient._meta.get_field("dispatch")
    if feld.is_cached(empfaenger):
        versand: Any = feld.get_cached_value(empfaenger)
        meeting_id = versand.meeting_id if versand is not None else None
    else:
        meeting_id = (
            SessionInvitationDispatch.objects.filter(pk=empfaenger.dispatch_id)
            .values_list("meeting_id", flat=True)
            .first()
        )
    notify_on_commit(meeting_id)


def _bisher(instanz: Any, feld: str) -> Any:
    """Wert von ``feld`` vor dem Speichern (``_audit_old`` aus ``audit.audit_pre_save``), sonst ``None``."""
    return getattr(getattr(instanz, "_audit_old", None), feld, None)


def _vorlage_melden(paper: Any) -> None:
    """Vorlage gespeichert oder gelöscht: sie selbst und ihre Bezugsvorlage (jetzt und bisher, Unternummern)."""
    vorlagen_melden(paper.pk, paper.parent_paper_id, _bisher(paper, "parent_paper_id"))


def _top_melden(top: Any) -> None:
    """TOP geändert: die Vorlage darauf (Beratungshistorie) und die bisherige, wenn er die Vorlage wechselt."""
    vorlagen_melden(top.paper_id, _bisher(top, "paper_id"))


def _teil_melden(teil: Any) -> None:
    """Station, Mitzeichnung, Anlage oder Fassung geändert: ihre Vorlage."""
    vorlagen_melden(teil.paper_id)


def register() -> None:
    """Themenarten und Quellen anmelden (aus ``SessionConfig.ready``, nur mit aktivem Session)."""
    global _angemeldet
    from apps.session.models import (
        SessionAgendaItem,
        SessionConsultation,
        SessionCosignature,
        SessionFile,
        SessionInvitationDispatch,
        SessionInvitationRecipient,
        SessionPaper,
        SessionPaperVersion,
    )
    from apps.session.services.cockpit_service import VIEW_PERMISSION, notify_on_commit

    echtzeit.registrieren(GREMIENSITZUNG, _pruefung("SessionMeeting", VIEW_PERMISSION))
    echtzeit.registrieren(VORLAGE, _pruefung("SessionPaper", "view_papers"))

    echtzeit.beobachten(SessionInvitationDispatch, lambda versand: notify_on_commit(versand.meeting_id))
    echtzeit.beobachten(SessionInvitationRecipient, _empfaenger_melden)

    echtzeit.beobachten(SessionPaper, _vorlage_melden, ignorieren=TECHNISCH, kennung="vorlage")
    echtzeit.beobachten(SessionAgendaItem, _top_melden, ignorieren=TOP_OHNE_HISTORIE, kennung="vorlage")
    echtzeit.beobachten(SessionFile, _teil_melden, ignorieren=ANLAGE_TECHNISCH, kennung="vorlage")
    for teil in (SessionConsultation, SessionCosignature, SessionPaperVersion):
        echtzeit.beobachten(teil, _teil_melden, kennung="vorlage")
    _angemeldet = True
