# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Aktualisierung in Session (Issue #1821, Anleitung ``docs/ECHTZEIT.md``): Themen und ihre Prüfung.

Themen
    ``gremiensitzung.<sitzung>``: alles, was eine geöffnete Sitzung zeigt (Cockpit, Sitzungsseite, Ladung,
    Rückmeldungen): Stand der Sitzung, Tagesordnung, Anwesenheit, Störungen, Niederschrift, Versände.
    ``vorlage.<vorlage>``: die Seite einer Vorlage (Stand und Freigabe, Beratungsfolge, Beratungshistorie, Mitzeichnung,
    Anlagen, Fassungen, Bezüge).

    ``sitzungsmappe.<sitzung>``: die Sitzungsmappe in der Seitenleiste der Sitzung (Fassungen und ihr Stand). Eigenes
    Thema, weil die Mappe beim Nachladen ihren Fingerabdruck neu bildet: Sie lädt nur, wenn sich eine Fassung ändert,
    nicht bei jedem Hinweis zur Sitzung.

    Abonnieren darf, wer die Sitzung bzw. Vorlage sehen darf: aktives Konto in einem aktiven Mandanten, Sichtrecht,
    Nichtöffentliches nur mit dem NÖ-Recht (``visible_to`` wie die Seiten). Über den Socket geht kein Inhalt; jede
    Ansicht holt ihren Stand mit den eigenen Rechten.

    ``gremiensitzungen.<mandant>`` und ``vorlagen.<mandant>``: die Listen der Sitzungen und Vorlagen, gemeldet nur für
    öffentliche Sitzungen bzw. Vorlagen (für alle mit dem Sichtrecht im Mandanten). ``gremiensitzungen_noe.<mandant>``
    und ``vorlagen_noe.<mandant>``: dieselben Listen für nichtöffentliche, nur für Personen, die alles Nichtöffentliche
    der Sitzungen bzw. Vorlagen sehen (mandantenweites NÖ-Recht). Wer Nichtöffentliches nur in einzelnen Gremien sieht,
    bekommt keinen Hinweis dazu: Er verriete, wann sich in anderen Gremien etwas Nichtöffentliches ändert. Wer schon das
    Sichtrecht nur für ein Gremium oder Amt hat (#773), bekommt für die Listen keine Hinweise, wohl aber für jede Sitzung
    und Vorlage, die er öffnen darf.

Quellen
    Die Signale der Sitzung (``signals.cockpit_post_save``/``cockpit_post_delete``) bündeln Änderungen je Sitzung und
    Transaktion (``cockpit_service.notify_on_commit``); ``cockpit_service.notify`` meldet das Thema. Ebenso gebündelt
    melden Ladungsversand und Empfänger (Zustellung, Empfangsbestätigung, Erinnerung) für Ladung und Rückmeldungen;
    was per ``QuerySet.update`` speichert (Briefe zur Post, Bestätigung im Portal), ruft ``sitzung_melden`` selbst.

    Eine Vorlage meldet sich selbst und ihre Bezugsvorlage (Unternummern); ihre Beratungsstationen, TOPs, Anlagen,
    Mitzeichnungen und Fassungen melden die Vorlage. Wechselt ein TOP oder eine Unternummer die Vorlage, erfährt es
    auch die bisherige (``_audit_old`` aus dem Audit-Signal). Technische Felder (Texterkennung, OParl-Verknüpfung,
    Zeitstempel) melden allein nichts; Massenanlagen (``bulk_create``, Demo- und Lastdaten) ebenfalls nicht.

    Sitzungen und Vorlagen melden außerdem ihre Liste (``ignorieren`` wie oben, dazu Unterbrechung, Zugangsdaten und
    interne Notizen einer Sitzung); wechselt eine zwischen öffentlich und nichtöffentlich, beide Listen. Fassungen der
    Sitzungsmappe melden beim Anfordern und Löschen sich selbst, ihre Statuswechsel im Hintergrund
    (``QuerySet.update``) ``mappe_melden``.

    Ist Session abgeschaltet (``MODUL_SESSION=aus``), meldet ``register`` nichts an, und ``sitzung_melden`` tut nichts.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from typing import Any, Final

from apps.common import echtzeit

GREMIENSITZUNG: Final = "gremiensitzung"
VORLAGE: Final = "vorlage"
SITZUNGSMAPPE: Final = "sitzungsmappe"
GREMIENSITZUNGEN: Final = "gremiensitzungen"
GREMIENSITZUNGEN_NOE: Final = "gremiensitzungen_noe"
VORLAGEN: Final = "vorlagen"
VORLAGEN_NOE: Final = "vorlagen_noe"
GESAMTEXPORT: Final = "gesamtexport_session"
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

#: Funktion „Gast“ einer Besetzung (``SessionOrganizationMembership.role``): ohne Anwesenheit, wenn die Person nur so
#: geführt wird
GASTROLLE: Final = "guest"

#: Felder einer Sitzung, die keine Liste zeigt (Unterbrechung im Cockpit, Zugangsdaten, interne Notizen)
SITZUNG_OHNE_LISTE: Final = (*TECHNISCH, "interrupted_at", "remote_access_encrypted", "internal_notes_encrypted")

#: Themen angemeldet (``register``, nur mit aktivem Session)? Sonst melden ``sitzung_melden``/``vorlagen_melden`` nichts.
_angemeldet = False


def gremiensitzung(meeting_id: Any) -> str:
    """Thema einer Sitzung (Vorlagen: ``gremiensitzung.<uuid>``)."""
    return echtzeit.thema(GREMIENSITZUNG, meeting_id)


def vorlage(paper_id: Any) -> str:
    """Thema einer Vorlage (Vorlagen: ``vorlage.<uuid>``)."""
    return echtzeit.thema(VORLAGE, paper_id)


def sitzungsmappe(meeting_id: Any) -> str:
    """Thema der Sitzungsmappe einer Sitzung (Vorlagen: ``sitzungsmappe.<uuid>``)."""
    return echtzeit.thema(SITZUNGSMAPPE, meeting_id)


def gesamtexport(tenant_id: Any) -> str:
    """Thema der Gesamtexporte eines Mandanten (Seite der Administration)."""
    return echtzeit.thema(GESAMTEXPORT, tenant_id)


def sitzungsliste(tenant_id: Any, *, oeffentlich: bool = True) -> str:
    """Thema der Liste der Sitzungen eines Mandanten (öffentliche bzw. nichtöffentliche)."""
    return echtzeit.thema(GREMIENSITZUNGEN if oeffentlich else GREMIENSITZUNGEN_NOE, tenant_id)


def vorlagenliste(tenant_id: Any, *, oeffentlich: bool = True) -> str:
    """Thema der Liste der Vorlagen eines Mandanten (öffentliche bzw. nichtöffentliche)."""
    return echtzeit.thema(VORLAGEN if oeffentlich else VORLAGEN_NOE, tenant_id)


def themen_der_liste(tenant_id: Any, zugriff: Any, *, vorlagen: bool = False) -> str:
    """
    Themen einer Liste für ``data-echtzeit``: die öffentlichen immer, die nichtöffentlichen nur mit mandantenweitem
    NÖ-Recht (die Prüfung lehnte sie sonst ohnehin ab).
    """
    bilden = vorlagenliste if vorlagen else sitzungsliste
    alles_noe = getattr(zugriff, "alle_noe_vorlagen" if vorlagen else "alle_noe_sitzungen", False)
    themen = [bilden(tenant_id)]
    if alles_noe:
        themen.append(bilden(tenant_id, oeffentlich=False))
    return " ".join(themen)


def mappe_melden(meeting_id: Any) -> None:
    """Fassung der Sitzungsmappe ohne Signal geändert (Statuswechsel per ``QuerySet.update``): die Mappe nachladen."""
    if _angemeldet and meeting_id is not None:
        echtzeit.melden(sitzungsmappe(meeting_id))


def gesamtexport_melden(tenant_id: Any) -> None:
    """Gesamtexport des Mandanten hat seinen Stand geändert (Fortschritt per ``QuerySet.update``)."""
    if _angemeldet:
        echtzeit.melden(gesamtexport(tenant_id))


def sitzung_melden(meeting_id: Any) -> None:
    """Offene Ansichten der Sitzung nach dem Commit benachrichtigen (scheitert nie an der Aktion)."""
    if _angemeldet and meeting_id is not None:
        echtzeit.melden(gremiensitzung(meeting_id))


def vorlagen_melden(*paper_ids: Any) -> None:
    """Offene Seiten der Vorlagen nach dem Commit benachrichtigen (``None`` wird übersprungen)."""
    kennungen = {paper_id for paper_id in paper_ids if paper_id is not None}
    if _angemeldet and kennungen:
        echtzeit.melden(*(vorlage(paper_id) for paper_id in sorted(kennungen, key=str)))


def nur_gast(konto_im_mandanten: Any) -> bool:
    """
    Wird eine Person des Kontos (``SessionUser``) im Mandanten nur als Gast geführt: heute mit mindestens einer
    laufenden Besetzung als Gast und keiner anderen? Person des Kontos wie beim Mitwirkungsverbot
    (``visibility.personen_des_kontos``: dieselbe E-Mail-Adresse oder die verknüpfte OParl-Person, #761); mehr Treffer
    schränken mehr ein.
    """
    from django.db.models import Q
    from django.utils import timezone

    from apps.session.models import SessionOrganizationMembership, SessionPerson
    from apps.session.visibility import personen_des_kontos

    tag = timezone.localdate()
    besetzungen = (
        SessionOrganizationMembership.objects.filter(
            person__tenant_id=konto_im_mandanten.tenant_id, person__is_active=True
        )
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=tag))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=tag))
    )
    gaeste = besetzungen.filter(role=GASTROLLE).exclude(
        person_id__in=besetzungen.exclude(role=GASTROLLE).values("person_id")
    )
    return bool(
        personen_des_kontos(konto_im_mandanten, SessionPerson.objects.filter(pk__in=gaeste.values("person_id")))
    )


def _kreis_des_mandanten(modell_name: str) -> Callable[[Any, uuid.UUID], Any]:
    """
    Kreis der Anwesenheit (Stufe 4): der Mandant der Sitzung bzw. Vorlage, wenn das Konto dort aktiv ist und seine
    Person dort nicht nur als Gast geführt wird (``nur_gast``). Gäste erscheinen nicht und sehen niemanden, wie in Work.
    Wer die Seite sieht, prüft schon das Abo; der Kreis hält die Namen im Mandanten.
    """

    def kreis(konto: Any, kennung: uuid.UUID) -> Any:
        from django.apps import apps

        from apps.session.models import SessionUser

        modell = apps.get_model("session", modell_name)
        tenant_id = modell.objects.filter(pk=kennung).values_list("tenant_id", flat=True).first()
        if tenant_id is None:
            return None
        konto_im_mandanten = (
            SessionUser.objects.filter(user_id=konto.pk, tenant_id=tenant_id, is_active=True, tenant__is_active=True)
            .select_related("user")
            .first()
        )
        if konto_im_mandanten is None or nur_gast(konto_im_mandanten):
            return None
        return tenant_id

    return kreis


def _pruefung(modell_name: str, recht: str) -> Callable[[Any, list[uuid.UUID]], Iterable[uuid.UUID]]:
    """
    Prüfung für Sitzungen oder Vorlagen: Welche ``kennungen`` sieht das Konto? Je Mandant, in dem es aktiv ist, eine
    Abfrage über dieselbe Auswahl wie die Seiten (``visible_to`` mit dem Zugriff der Person,
    ``rechte.pruefung.zugriff_fuer``); ohne ``recht`` keine. Gilt es nur in einem Geltungsbereich (#773), genügt das: Die
    Auswahl nennt dann nur, was dort liegt.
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
            if recht not in zugriff.irgendwo_menge:
                continue
            erlaubt += (
                modell.objects.visible_to(zugriff)
                .filter(pk__in=je_mandant[konto_im_mandanten.tenant_id], tenant_id=konto_im_mandanten.tenant_id)
                .values_list("pk", flat=True)
            )
        return erlaubt

    return pruefen


def _mandanten_mit(recht: str, noe: str | None = None) -> Callable[[Any, list[uuid.UUID]], Iterable[uuid.UUID]]:
    """
    Prüfung für Listen eines Mandanten: aktives Konto im aktiven Mandanten mit ``recht``, mit ``noe`` zusätzlich diese
    Eigenschaft des Zugriffs (``alle_noe_sitzungen``, ``alle_noe_vorlagen``: Nichtöffentliches im ganzen Mandanten).
    """

    def pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
        from apps.session.models import SessionUser
        from apps.session.rechte.pruefung import zugriff_fuer

        erlaubt: list[uuid.UUID] = []
        for konto_im_mandanten in (
            SessionUser.objects.filter(
                user_id=konto.pk, is_active=True, tenant__is_active=True, tenant_id__in=kennungen
            )
            .select_related("tenant")
            .prefetch_related("roles")
        ):
            zugriff = zugriff_fuer(konto_im_mandanten)
            if recht in zugriff and (noe is None or getattr(zugriff, noe)):
                erlaubt.append(konto_im_mandanten.tenant_id)
        return erlaubt

    return pruefen


def _oeffentlich_bisher_und_jetzt(instanz: Any) -> set[bool]:
    """Öffentlich jetzt und vor dem Speichern (``_audit_old``): eine Liste oder, beim Wechsel, beide."""
    from apps.session.visibility import SICHTBARKEITSFELD

    jetzt = bool(getattr(instanz, SICHTBARKEITSFELD))
    bisher = _bisher(instanz, SICHTBARKEITSFELD)
    return {jetzt} if bisher is None else {jetzt, bool(bisher)}


def _sitzungsliste_melden(meeting: Any) -> None:
    """Sitzung gespeichert oder gelöscht: die Liste der Sitzungen ihres Mandanten (öffentlich bzw. nichtöffentlich)."""
    if meeting.tenant_id:
        echtzeit.melden(
            *(sitzungsliste(meeting.tenant_id, oeffentlich=o) for o in sorted(_oeffentlich_bisher_und_jetzt(meeting)))
        )


def _vorlagenliste_melden(paper: Any) -> None:
    """Vorlage gespeichert oder gelöscht: die Liste der Vorlagen ihres Mandanten (öffentlich bzw. nichtöffentlich)."""
    if paper.tenant_id:
        echtzeit.melden(
            *(vorlagenliste(paper.tenant_id, oeffentlich=o) for o in sorted(_oeffentlich_bisher_und_jetzt(paper)))
        )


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
        SessionMeeting,
        SessionMeetingPackage,
        SessionPaper,
        SessionPaperVersion,
    )
    from apps.session.services.cockpit_service import VIEW_PERMISSION, notify_on_commit

    echtzeit.registrieren(GREMIENSITZUNG, _pruefung("SessionMeeting", VIEW_PERMISSION))
    echtzeit.registrieren(VORLAGE, _pruefung("SessionPaper", "view_papers"))
    echtzeit.registrieren(SITZUNGSMAPPE, _pruefung("SessionMeeting", VIEW_PERMISSION))
    echtzeit.registrieren(GREMIENSITZUNGEN, _mandanten_mit(VIEW_PERMISSION))
    echtzeit.registrieren(GREMIENSITZUNGEN_NOE, _mandanten_mit(VIEW_PERMISSION, "alle_noe_sitzungen"))
    echtzeit.registrieren(VORLAGEN, _mandanten_mit("view_papers"))
    echtzeit.registrieren(GESAMTEXPORT, _mandanten_mit("manage_settings"))
    echtzeit.registrieren(VORLAGEN_NOE, _mandanten_mit("view_papers", "alle_noe_vorlagen"))

    # Anwesenheit (Stufe 4): Sitzung und Vorlage, nur innerhalb des Mandanten
    echtzeit.anwesenheit(GREMIENSITZUNG, _kreis_des_mandanten("SessionMeeting"))
    echtzeit.anwesenheit(VORLAGE, _kreis_des_mandanten("SessionPaper"))

    echtzeit.beobachten(SessionInvitationDispatch, lambda versand: notify_on_commit(versand.meeting_id))
    echtzeit.beobachten(SessionInvitationRecipient, _empfaenger_melden)

    echtzeit.beobachten(SessionPaper, _vorlage_melden, ignorieren=TECHNISCH, kennung="vorlage")
    echtzeit.beobachten(SessionAgendaItem, _top_melden, ignorieren=TOP_OHNE_HISTORIE, kennung="vorlage")
    echtzeit.beobachten(SessionFile, _teil_melden, ignorieren=ANLAGE_TECHNISCH, kennung="vorlage")
    for teil in (SessionConsultation, SessionCosignature, SessionPaperVersion):
        echtzeit.beobachten(teil, _teil_melden, kennung="vorlage")

    # Listen der Sitzungen und Vorlagen
    echtzeit.beobachten(SessionMeeting, _sitzungsliste_melden, ignorieren=SITZUNG_OHNE_LISTE, kennung="liste")
    echtzeit.beobachten(SessionPaper, _vorlagenliste_melden, ignorieren=TECHNISCH, kennung="liste")
    # Sitzungsmappe: Anfordern und Löschen; Statuswechsel im Hintergrund melden ``mappe_melden``
    echtzeit.quelle(SessionMeetingPackage, lambda fassung: [sitzungsmappe(fassung.meeting_id)])
    _angemeldet = True
