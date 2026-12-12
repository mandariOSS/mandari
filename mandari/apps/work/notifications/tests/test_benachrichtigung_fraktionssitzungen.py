# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``benachrichtigung`` für Fraktionssitzungen (Issue #529): Einladung und Aktualisierung, „Offene erinnern“,
Änderung durch die Reihe, Protokoll genehmigt, TOP-Vorschlag eingereicht und entschieden entstehen in der Anfrage nur
noch als Ereignis; Hinweise in Work und Mails (als Auftrag) legt erst das Abonnement im Worker an.

Aufbau wie ``test_benachrichtigung_mitglieder_support.py``: echte Zustellung (``deliver_batch``), Folgenummer über
``_nummerieren``. Die Tagesordnung als PDF ist ersetzt (``_pdf``); sie hat eigene Tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import time, timedelta
from typing import Any, cast

import pytest
from django.core import mail
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from prometheus_client import REGISTRY

from apps.events import registry
from apps.events.dispatch import deliver_batch, ensure_subscription, rewind
from apps.events.models import Event
from apps.events.registry import Subscriber, get
from apps.work import subscribers
from apps.work.befehle import fraktionssitzungen as fs
from apps.work.faction import ereignisse, invitations
from apps.work.faction.models import FactionAgendaItem, FactionAttendance, FactionMeeting, FactionMeetingSchedule
from apps.work.faction.services import FactionMeetingEmailService, ProtocolApprovalService
from apps.work.notifications import abonnement
from apps.work.notifications.models import Notification, NotificationType
from apps.work.tests.befehlshilfen import api

pytestmark = pytest.mark.django_db

EINLADUNG = "work.fraktion.einladung"


@pytest.fixture(autouse=True)
def _pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", lambda self, meeting, **_: b"%PDF-1.4 test")


@pytest.fixture
def leeres_register(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Subscriber]]:
    """Eigenes Register: Was ein Test registriert, bleibt nicht für andere stehen."""
    eintraege: dict[str, Subscriber] = {}
    monkeypatch.setattr(registry, "_REGISTRY", eintraege)
    yield eintraege


@pytest.fixture
def vorsitz(org: Any, make_member: Any) -> Any:
    return make_member(
        org,
        ["faction.view_public", "faction.invite", "faction.manage", "agenda.approve", "agenda.create"],
        email="vorsitz@example.org",
        first_name="Vera",
    )


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["faction.view_public", "agenda.propose"], email="mitglied@example.org", first_name="Mia")


@pytest.fixture
def sitzung(org: Any, vorsitz: Any, mitglied: Any) -> FactionMeeting:
    meeting = FactionMeeting.objects.create(
        organization=org,
        title="Fraktionssitzung Dezember",
        start=timezone.now() + timedelta(days=3),
        status="planned",
        rsvp_enabled=True,
        created_by=vorsitz,
    )
    FactionAgendaItem.objects.create(meeting=meeting, number="1", title="Haushalt", visibility="public", order=1)
    for membership in (vorsitz, mitglied):
        FactionAttendance.objects.create(meeting=meeting, membership=membership, status="invited")
    return meeting


def _abonnement(settings: Any, modus: str = "aktiv") -> Subscriber:
    settings.WORK_NOTIFICATION_SUBSCRIPTION = modus
    assert subscribers.register()
    spec = get(abonnement.NAME)
    ensure_subscription(spec)
    return spec


def _nummerieren() -> None:
    hoechste = Event.objects.aggregate(hoechste=Max("seq"))["hoechste"] or 0
    for event in Event.objects.filter(seq__isnull=True).order_by("id"):
        hoechste += 1
        Event.objects.filter(pk=event.pk).update(seq=hoechste)


def _zustellen(spec: Subscriber) -> int:
    _nummerieren()
    return deliver_batch(spec).delivered


def _einladungen(adresse: str) -> list[Any]:
    return [m for m in mail.outbox if adresse in m.to and "Einladung" in m.subject]


def _hinweise(empfaenger: Any, art: str) -> list[Notification]:
    return list(Notification.objects.filter(recipient=empfaenger, notification_type=art))


def _zaehler(typ: str, ergebnis: str) -> float:
    labels = {"type": typ, "result": ergebnis}
    return REGISTRY.get_sample_value("mandari_notification_subscription_total", labels) or 0.0


def _einladen(vorsitz: Any, org: Any, sitzung: FactionMeeting) -> dict[str, Any]:
    antwort = api(vorsitz.user, org, fs.EINLADEN, {"meeting": str(sitzung.pk)})
    assert antwort.status_code == 201, antwort.content
    daten: dict[str, Any] = antwort.json()["data"]
    return daten


# -- Einladung -------------------------------------------------------------------------------------


def test_ohne_schalter_laedt_die_anfrage_wie_bisher_ein(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aus"
    daten = _einladen(vorsitz, org, sitzung)

    assert daten["versendet"] == 2 and not daten.get("im_hintergrund")
    assert len(_einladungen("mitglied@example.org")) == 1
    assert not Event.objects.filter(type=ereignisse.EINGELADEN).exists()


def test_einladung_wird_ereignis_und_erst_das_abonnement_versendet(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings)
    daten = _einladen(vorsitz, org, sitzung)

    assert daten["im_hintergrund"] is True and daten["versendet"] is None
    [ereignis] = Event.objects.filter(type=ereignisse.EINGELADEN)
    assert (ereignis.aggregate_type, ereignis.aggregate_id) == ("FactionMeeting", sitzung.pk)
    assert ereignis.payload == {"faction_meeting": str(sitzung.pk), "organization": str(org.pk), "update": False}
    assert ereignis.actor_ref == f"user:{vorsitz.user_id}"
    assert not mail.outbox, "keine Mail in der Anfrage"
    assert not Notification.objects.exists()
    sitzung.refresh_from_db()
    assert sitzung.status == "invited" and sitzung.invitation_sent and sitzung.invitation_sent_at is not None

    assert _zustellen(spec) >= 1
    [einladung] = _einladungen("mitglied@example.org")
    assert einladung.subject == "Einladung: Fraktionssitzung Dezember"
    assert {anhang[0] for anhang in einladung.attachments} == {"tagesordnung.pdf", "sitzung.ics"}
    assert len(_einladungen("vorsitz@example.org")) == 1
    [hinweis] = _hinweise(mitglied, NotificationType.FACTION_INVITATION)
    assert hinweis.event_key == f"{ereignis.event_id}:{mitglied.pk}"
    teilnahme = FactionAttendance.objects.get(meeting=sitzung, membership=mitglied)
    assert teilnahme.invitation_mailed_at is not None and teilnahme.invitation_error == ""


def test_aktualisierung_geht_als_eigenes_ereignis_raus(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    FactionAttendance.objects.filter(meeting=sitzung, membership=vorsitz).update(status="declined")

    daten = _einladen(vorsitz, org, sitzung)
    assert daten["aktualisierung"] is True and daten["im_hintergrund"] is True
    assert Event.objects.filter(type=ereignisse.EINGELADEN, payload__update=True).count() == 1

    _zustellen(spec)
    betreffe = [m.subject for m in _einladungen("mitglied@example.org")]
    assert betreffe == ["Einladung: Fraktionssitzung Dezember", "Aktualisierte Einladung: Fraktionssitzung Dezember"]
    assert len(_einladungen("vorsitz@example.org")) == 1, "abgesagt: keine Aktualisierung"


def test_opt_out_gilt_erst_nach_dem_versand_als_angemeldet(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    org.settings = {**(org.settings or {}), "faction": {"invitation_mode": "opt_out"}}
    org.save(update_fields=["settings"])
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    assert set(sitzung.attendances.values_list("status", flat=True)) == {"invited"}

    _zustellen(spec)
    assert len(_einladungen("mitglied@example.org")) == 1
    assert set(sitzung.attendances.values_list("status", flat=True)) == {"confirmed"}


def test_spaeter_nachgetragene_bleiben_dem_einladungslauf(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    org: Any,
    make_member: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Wer nach dem Versand dazukommt, bekommt seine Einladung über den Einladungslauf, nicht zusätzlich hier."""
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    neu = make_member(org, ["faction.view_public"], email="neu@example.org")
    FactionAttendance.objects.create(meeting=sitzung, membership=neu, status="invited")
    FactionAttendance.objects.filter(meeting=sitzung, membership=neu).update(
        created_at=sitzung.attendances.get(membership=mitglied).created_at + timedelta(days=1)
    )

    _zustellen(spec)
    assert not _einladungen("neu@example.org")
    assert len(_einladungen("mitglied@example.org")) == 1


def test_umschalten_ohne_doppelte_einladung(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    """Abonnement schon aktiv, Anwendung noch im Schatten: Die Anfrage hat eingeladen, das Abonnement nichts dazu."""
    spec = _abonnement(settings, "aktiv")
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "schatten"
    daten = _einladen(vorsitz, org, sitzung)
    assert daten["versendet"] == 2
    assert Event.objects.filter(type=ereignisse.EINGELADEN).count() == 1
    assert len(_einladungen("mitglied@example.org")) == 1
    assert len(_hinweise(mitglied, NotificationType.FACTION_INVITATION)) == 1

    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aktiv"
    _zustellen(spec)
    assert len(_einladungen("mitglied@example.org")) == 1
    assert len(_einladungen("vorsitz@example.org")) == 1
    assert len(_hinweise(mitglied, NotificationType.FACTION_INVITATION)) == 1


def test_zusage_vor_dem_auftrag_bekommt_die_einladung_trotzdem(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    """Wer über den Hinweis in Work zusagt, bevor der Auftrag läuft, bekommt die Mail mit Tagesordnung trotzdem; wer
    absagt, nicht."""
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    jetzt = timezone.now()
    FactionAttendance.objects.filter(meeting=sitzung, membership=mitglied).update(
        status="confirmed", responded_at=jetzt
    )
    FactionAttendance.objects.filter(meeting=sitzung, membership=vorsitz).update(status="declined", responded_at=jetzt)

    _zustellen(spec)
    assert len(_einladungen("mitglied@example.org")) == 1
    assert not _einladungen("vorsitz@example.org")


def test_opt_out_meldet_spaeter_nachgetragene_nicht_an(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    org: Any,
    make_member: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Zwischen Anfrage und Auftrag nachgetragen: ohne Einladung auch nicht angemeldet; das macht der Einladungslauf."""
    org.settings = {**(org.settings or {}), "faction": {"invitation_mode": "opt_out"}}
    org.save(update_fields=["settings"])
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    neu = make_member(org, ["faction.view_public"], email="neu@example.org")
    FactionAttendance.objects.create(meeting=sitzung, membership=neu, status="invited")
    sitzung.refresh_from_db()
    assert sitzung.invitation_sent_at is not None
    FactionAttendance.objects.filter(meeting=sitzung, membership=neu).update(
        created_at=sitzung.invitation_sent_at + timedelta(seconds=1)
    )

    _zustellen(spec)
    assert FactionAttendance.objects.get(meeting=sitzung, membership=mitglied).status == "confirmed"
    assert FactionAttendance.objects.get(meeting=sitzung, membership=neu).status == "invited"
    assert not _einladungen("neu@example.org")


def test_gescheiterter_auftrag_steht_im_versandergebnis(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Die Anfrage hat „wird versendet“ gemeldet; scheitert der Auftrag als Ganzes, steht der Grund je Person da."""

    def kaputt(self: Any, meeting: Any, **_: Any) -> bytes:
        raise RuntimeError("PDF kaputt")

    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", kaputt)

    _zustellen(spec)
    assert not _einladungen("mitglied@example.org")
    teilnahme = FactionAttendance.objects.get(meeting=sitzung, membership=mitglied)
    assert teilnahme.invitation_error == invitations.IM_HINTERGRUND_GESCHEITERT
    assert teilnahme.invitation_mailed_at is None


def test_aktiv_vermerkt_die_einladung_nur_mit_ereignis(
    settings: Any, monkeypatch: pytest.MonkeyPatch, sitzung: Any, vorsitz: Any
) -> None:
    """Ereignis und „eingeladen“ in einer Transaktion: Scheitert das eine, bleibt auch das andere aus."""
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aktiv"

    def kaputt(meeting: Any) -> None:
        raise RuntimeError("Speichern gescheitert")

    monkeypatch.setattr(invitations, "_als_eingeladen_vermerken", kaputt)
    with pytest.raises(RuntimeError, match="Speichern"):
        invitations.dispatch_invitations(sitzung, actor=vorsitz, aus_der_anfrage=True)

    assert not Event.objects.filter(type=ereignisse.EINGELADEN).exists()
    sitzung.refresh_from_db()
    assert sitzung.invitation_sent_at is None and sitzung.status == "planned"


def test_schatten_vergleicht_und_versendet_nichts(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings, "schatten")
    gleich = _zaehler(ereignisse.EINGELADEN, "gleich")
    fehlt = _zaehler(ereignisse.EINGELADEN, "fehlt")
    _einladen(vorsitz, org, sitzung)
    [ereignis] = Event.objects.filter(type=ereignisse.EINGELADEN)
    assert len(_einladungen("mitglied@example.org")) == 1, "bisheriger Weg"

    # Das Ereignis entsteht nach dem bisherigen Weg, mit dem Zeitpunkt davor: Ein Worker, der schon "aktiv" liest,
    # findet Mail und Hinweis als seit dem Ereignis versendet und legt nichts dazu
    teilnahme = FactionAttendance.objects.get(meeting=sitzung, membership=mitglied)
    [hinweis] = _hinweise(mitglied, NotificationType.FACTION_INVITATION)
    assert teilnahme.invitation_mailed_at is not None
    assert ereignis.occurred_at <= teilnahme.invitation_mailed_at
    assert ereignis.occurred_at <= hinweis.created_at

    _zustellen(spec)
    assert len(_einladungen("mitglied@example.org")) == 1, "Schatten versendet nichts"
    assert len(_hinweise(mitglied, NotificationType.FACTION_INVITATION)) == 1
    assert _zaehler(ereignisse.EINGELADEN, "gleich") == gleich + 2
    assert _zaehler(ereignisse.EINGELADEN, "fehlt") == fehlt


def test_doppelte_zustellung_laedt_einmal_ein(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    """Zustellung mindestens einmal: Nachspielen legt weder Hinweis noch Einladung doppelt an."""
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    mails = len(mail.outbox)
    hinweise = Notification.objects.count()

    erstes = Event.objects.order_by("seq").first()
    assert erstes is not None and erstes.seq is not None
    rewind(abonnement.NAME, erstes.seq)
    deliver_batch(spec)
    assert len(mail.outbox) == mails
    assert Notification.objects.count() == hinweise


def test_abgesagte_sitzung_bekommt_keine_einladung_mehr(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    FactionMeeting.objects.filter(pk=sitzung.pk).update(status="cancelled")

    _zustellen(spec)
    assert not mail.outbox
    assert not Notification.objects.exists()


# -- Offene erinnern -------------------------------------------------------------------------------


def test_offene_erinnern_wird_ereignis_und_auftrag(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    FactionAttendance.objects.filter(meeting=sitzung, membership=vorsitz).update(status="confirmed")
    mail.outbox = []

    antwort = api(vorsitz.user, org, fs.OFFENE_ERINNERN, {"meeting": str(sitzung.pk)})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["im_hintergrund"] is True
    [ereignis] = Event.objects.filter(type=ereignisse.OFFENE_ERINNERT)
    assert ereignis.payload == {"faction_meeting": str(sitzung.pk), "organization": str(org.pk)}
    assert not mail.outbox

    _zustellen(spec)
    assert [m.to for m in mail.outbox] == [["mitglied@example.org"]]
    assert mail.outbox[0].subject == "Bitte um Rückmeldung: Fraktionssitzung Dezember"
    assert FactionAttendance.objects.get(meeting=sitzung, membership=mitglied).rsvp_reminder_mailed_at is not None

    # Nachspielen erinnert nicht ein zweites Mal
    ereignis.refresh_from_db()
    assert ereignis.seq is not None
    rewind(abonnement.NAME, ereignis.seq)
    deliver_batch(spec)
    assert len(mail.outbox) == 1


# -- TOP-Vorschläge --------------------------------------------------------------------------------


def test_vorschlag_und_entscheidung_kommen_aus_dem_abonnement(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings)
    antwort = api(mitglied.user, org, "work.factionagendaitem.propose", {"meeting": str(sitzung.pk), "title": "Radweg"})
    assert antwort.status_code == 201, antwort.content
    [vorschlag] = FactionAgendaItem.objects.filter(meeting=sitzung, proposal_status="proposed")
    [ereignis] = Event.objects.filter(type=ereignisse.VORGESCHLAGEN)
    assert ereignis.payload == {
        "agenda_item": str(vorschlag.pk),
        "faction_meeting": str(sitzung.pk),
        "organization": str(org.pk),
    }
    assert not Notification.objects.exists(), "nicht mehr in der Anfrage"

    _zustellen(spec)
    [hinweis] = _hinweise(vorsitz, NotificationType.FACTION_MEETING_UPDATED)
    assert "Radweg" in hinweis.message and hinweis.event_key == f"{ereignis.event_id}:{vorsitz.pk}"
    assert not _hinweise(mitglied, NotificationType.FACTION_MEETING_UPDATED)

    antwort = api(
        vorsitz.user, org, "work.factionagendaitem.reject", {"item": str(vorschlag.pk), "reason": "Passt nicht"}
    )
    assert antwort.status_code == 201, antwort.content
    [entschieden] = Event.objects.filter(type=ereignisse.VORSCHLAG_ENTSCHIEDEN)
    assert entschieden.payload["accepted"] is False
    hinweis.refresh_from_db()
    assert hinweis.is_read, "der Hinweis auf den Vorschlag gilt gleich bei der Entscheidung als gelesen"
    assert not _hinweise(mitglied, NotificationType.FACTION_PROPOSAL_DECIDED)

    _zustellen(spec)
    [entscheidung] = _hinweise(mitglied, NotificationType.FACTION_PROPOSAL_DECIDED)
    assert entscheidung.title == "TOP-Vorschlag abgelehnt" and "Passt nicht" in entscheidung.message
    assert entscheidung.actor == vorsitz


# -- Protokoll und Reihe ---------------------------------------------------------------------------


def test_protokoll_genehmigt_aus_dem_abonnement(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings)
    FactionMeeting.objects.filter(pk=sitzung.pk).update(status="completed", start=timezone.now() - timedelta(hours=3))
    sitzung.refresh_from_db()
    with transaction.atomic():
        assert cast(Any, ProtocolApprovalService).approve_protocol(
            sitzung, approved_in_meeting=None, approved_by=vorsitz
        )
    assert Event.objects.filter(type=ereignisse.PROTOKOLL_GENEHMIGT).count() == 1
    assert not Notification.objects.exists()

    _zustellen(spec)
    [hinweis] = _hinweise(mitglied, NotificationType.FACTION_PROTOCOL_APPROVED)
    assert hinweis.actor == vorsitz
    assert not _hinweise(vorsitz, NotificationType.FACTION_PROTOCOL_APPROVED)
    assert not mail.outbox


def test_aenderung_durch_die_reihe_nennt_die_gespeicherten_angaben(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    spec = _abonnement(settings)
    reihe = FactionMeetingSchedule.objects.create(
        organization=org, name="Montagsrunde", weekday=0, time=time(18, 0), default_location="Rathaus"
    )
    vorher = sitzung.start
    # Der Ort ist verschlüsselt (#1695): über save(), nicht über update()
    sitzung.status, sitzung.start, sitzung.location = "invited", vorher + timedelta(hours=1), "Rathaus, Raum 2"
    sitzung.save(update_fields=["status", "start", "location", "updated_at"])
    sitzung.refresh_from_db()
    with transaction.atomic():
        assert ereignisse.verlegt(
            sitzung, schedule=reihe, vorher=vorher, aenderungen=["beginn", "ort"], termin_geaendert=True, actor=vorsitz
        )
    [ereignis] = Event.objects.filter(type=ereignisse.VERLEGT)
    assert ereignis.payload["changes"] == ["beginn", "ort"] and ereignis.payload["date_changed"] is True

    _zustellen(spec)
    [hinweis] = _hinweise(mitglied, NotificationType.FACTION_MEETING_UPDATED)
    assert "Montagsrunde" in hinweis.message
    assert "neuer Ort: Rathaus, Raum 2" in hinweis.message and "neuer Beginn" in hinweis.message
    assert hinweis.metadata == {"meeting_id": str(sitzung.pk), "reihe": True, "termin": True}
    assert not _hinweise(vorsitz, NotificationType.FACTION_MEETING_UPDATED), "wer geändert hat, nicht"


def test_unbekannte_aenderung_wird_kein_ereignis(settings: Any, sitzung: Any, vorsitz: Any) -> None:
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aktiv"
    reihe = FactionMeetingSchedule.objects.create(
        organization=sitzung.organization, name="Montagsrunde", weekday=0, time=time(18, 0)
    )
    with pytest.raises(ValueError, match="Unbekannte"), transaction.atomic():
        ereignisse.verlegt(sitzung, schedule=reihe, vorher=sitzung.start, aenderungen=["raum"], termin_geaendert=False)


# -- Nacharbeit zu #1804 (Befunde aus dem Review) ----------------------------------------------------


def _opt_out(org: Any) -> None:
    org.settings = {**(org.settings or {}), "faction": {"invitation_mode": "opt_out"}}
    org.save(update_fields=["settings"])


def _kaputtes_pdf(self: Any, meeting: Any, **_: Any) -> bytes:
    raise RuntimeError("PDF kaputt")


def test_erneutes_einladen_nach_gescheitertem_auftrag_meldet_opt_out_an(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    make_member: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Scheitert der Auftrag des Erstversands als Ganzes, steht die Sitzung trotzdem auf „eingeladen“; das erneute
    Einladen läuft als Aktualisierung. Deren Auftrag holt die Anmeldung im Opt-out-Modus nach, ohne eine
    gespeicherte Absage zu überschreiben."""
    _opt_out(org)
    abwesend = make_member(org, ["faction.view_public"], email="abwesend@example.org")
    FactionAttendance.objects.create(meeting=sitzung, membership=abwesend, status="invited")
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", _kaputtes_pdf)
    _zustellen(spec)
    assert not _einladungen("mitglied@example.org")
    assert set(sitzung.attendances.values_list("status", flat=True)) == {"invited"}

    FactionAttendance.objects.filter(meeting=sitzung, membership=abwesend).update(
        status="declined", responded_at=timezone.now()
    )
    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", lambda self, meeting, **_: b"%PDF-1.4 test")
    daten = _einladen(vorsitz, org, sitzung)
    assert daten["aktualisierung"] is True
    _zustellen(spec)

    assert len(_einladungen("mitglied@example.org")) == 1
    assert FactionAttendance.objects.get(meeting=sitzung, membership=mitglied).status == "confirmed"
    assert FactionAttendance.objects.get(meeting=sitzung, membership=vorsitz).status == "confirmed"
    assert FactionAttendance.objects.get(meeting=sitzung, membership=abwesend).status == "declined"


def test_nach_gelungenem_erstversand_meldet_keine_aktualisierung_mehr_an(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    """Der Merker steht nur bis zum Auftrag des Erstversands: Danach meldet eine Aktualisierung niemanden mehr an, auch
    keine wieder offene Teilnahme."""
    _opt_out(org)
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    sitzung.refresh_from_db()
    assert sitzung.invitation_registration_pending
    _zustellen(spec)
    sitzung.refresh_from_db()
    assert not sitzung.invitation_registration_pending
    assert FactionAttendance.objects.get(meeting=sitzung, membership=mitglied).status == "confirmed"

    FactionAttendance.objects.filter(meeting=sitzung, membership=mitglied).update(status="invited")
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    assert FactionAttendance.objects.get(meeting=sitzung, membership=mitglied).status == "invited"


def test_nach_dem_rueckweg_auf_aus_holt_das_erneute_einladen_die_anmeldung_nach(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Der Auftrag des Erstversands scheitert, dann geht der Schalter zurück auf ``aus``: Das erneute Einladen auf dem
    bisherigen Weg holt die Anmeldung im Opt-out-Modus nach."""
    _opt_out(org)
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", _kaputtes_pdf)
    _zustellen(spec)

    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aus"
    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", lambda self, meeting, **_: b"%PDF-1.4 test")
    _einladen(vorsitz, org, sitzung)
    assert len(_einladungen("mitglied@example.org")) == 1
    assert set(sitzung.attendances.values_list("status", flat=True)) == {"confirmed"}
    sitzung.refresh_from_db()
    assert not sitzung.invitation_registration_pending


def test_gescheiterter_erstversand_im_opt_in_meldet_nach_dem_wechsel_niemanden_an(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Der Erstversand lief im Opt-in-Modus und scheiterte, danach stellt die Organisation auf Opt-out um. Das erneute
    Einladen holt keine Anmeldung nach, die der Erstversand nicht gemacht hätte."""
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", _kaputtes_pdf)
    _zustellen(spec)
    _opt_out(org)

    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", lambda self, meeting, **_: b"%PDF-1.4 test")
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    assert len(_einladungen("mitglied@example.org")) == 1
    assert set(sitzung.attendances.values_list("status", flat=True)) == {"invited"}


def test_teilweise_gescheiterter_erstversand_meldet_beim_erneuten_einladen_alle_an(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Der Auftrag des Erstversands bricht nach der ersten Mail ab. Das erneute Einladen meldet im Opt-out-Modus auch an,
    wer die erste Mail schon bekam."""
    _opt_out(org)
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    original = FactionMeetingEmailService._send_invitation_email
    versendet: list[Any] = []

    def bricht_ab(self: Any, meeting: Any, attendance: Any, **kwargs: Any) -> bool:
        if versendet:
            raise RuntimeError("Worker beendet")
        versendet.append(attendance)
        return original(self, meeting, attendance, **kwargs)

    monkeypatch.setattr(FactionMeetingEmailService, "_send_invitation_email", bricht_ab)
    _zustellen(spec)
    assert len([m for m in mail.outbox if "Einladung" in m.subject]) == 1
    assert set(sitzung.attendances.values_list("status", flat=True)) == {"invited"}

    monkeypatch.setattr(FactionMeetingEmailService, "_send_invitation_email", original)
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    assert set(sitzung.attendances.values_list("status", flat=True)) == {"confirmed"}
    sitzung.refresh_from_db()
    assert not sitzung.invitation_registration_pending


def test_wiederholter_auftrag_verschickt_nach_einer_aktualisierung_die_neue_fassung(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Ein Auftrag bricht nach dem Versand ab, bevor er ihn vermerkt, dann kommt eine Aktualisierung. Seine
    Wiederholung verschickt die neue Fassung, statt sie im Postausgang als schon verschickt zu überspringen: Der
    Schlüssel trägt die Fassung."""
    from apps.common import mail as mailversand
    from apps.work.faction import services

    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    mail.outbox = []

    # Wie der Postausgang: derselbe Schlüssel gilt als schon übergeben
    gesehen: set[str] = set()
    senden = mailversand.send

    def wie_im_postausgang(**kwargs: Any) -> bool:
        if kwargs["idempotency_key"] in gesehen:
            return True
        gesehen.add(kwargs["idempotency_key"])
        return senden(**kwargs)

    monkeypatch.setattr(mailversand, "send", wie_im_postausgang)
    FactionMeeting.objects.filter(pk=sitzung.pk).update(invitation_sequence=1)
    seit = timezone.now()
    with monkeypatch.context() as abbruch:
        abbruch.setattr(services, "_record_invitation_result", lambda *args, **kwargs: None)
        invitations.einladung_im_auftrag(sitzung.pk, update=True, seit=seit, schluessel="j1")
    assert len(_einladungen("mitglied@example.org")) == 1

    FactionMeeting.objects.filter(pk=sitzung.pk).update(invitation_sequence=2)
    seit_2 = timezone.now()
    assert invitations.einladung_im_auftrag(sitzung.pk, update=True, seit=seit, schluessel="j1") == 2
    assert len(_einladungen("mitglied@example.org")) == 2
    assert FactionAttendance.objects.get(meeting=sitzung, membership=mitglied).invitation_mailed_sequence == 2
    assert invitations.einladung_im_auftrag(sitzung.pk, update=True, seit=seit_2, schluessel="j2") == 0


def test_aeltere_aktualisierung_unterdrueckt_die_neuere_nicht(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Der Auftrag der Aktualisierung A liest die Sitzung, dann kommt Aktualisierung B, erst danach geht Mail A raus.
    Der Auftrag von B schreibt trotzdem alle an; eine Wiederholung derselben Fassung nicht mehr."""
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    mail.outbox = []

    FactionMeeting.objects.filter(pk=sitzung.pk).update(invitation_sequence=1)
    seit_a = timezone.now()
    zeit_b: list[Any] = []

    def b_dazwischen(self: Any, meeting: Any, **_: Any) -> bytes:
        if not zeit_b:
            zeit_b.append(timezone.now())
            FactionMeeting.objects.filter(pk=meeting.pk).update(invitation_sequence=2)
        return b"%PDF-1.4 test"

    monkeypatch.setattr(FactionMeetingEmailService, "build_agenda_pdf", b_dazwischen)
    assert invitations.einladung_im_auftrag(sitzung.pk, update=True, seit=seit_a, schluessel="a") == 2
    teilnahme = FactionAttendance.objects.get(meeting=sitzung, membership=mitglied)
    assert teilnahme.invitation_mailed_sequence == 1 and teilnahme.invitation_mailed_at >= zeit_b[0]

    assert invitations.einladung_im_auftrag(sitzung.pk, update=True, seit=zeit_b[0], schluessel="b") == 2
    assert len(_einladungen("mitglied@example.org")) == 2
    teilnahme.refresh_from_db()
    assert teilnahme.invitation_mailed_sequence == 2

    # Wiederholung derselben Fassung und der späte Auftrag einer älteren: nichts mehr
    assert invitations.einladung_im_auftrag(sitzung.pk, update=True, seit=zeit_b[0], schluessel="b2") == 0
    assert invitations.einladung_im_auftrag(sitzung.pk, update=True, seit=seit_a, schluessel="a2") == 0
    assert len(_einladungen("mitglied@example.org")) == 2


def test_aeltere_fassung_setzt_die_gemerkte_nicht_zurueck(sitzung: Any, mitglied: Any) -> None:
    from apps.work.faction.services import _record_invitation_result

    teilnahme = FactionAttendance.objects.get(meeting=sitzung, membership=mitglied)
    _record_invitation_result(teilnahme, fassung=3)
    _record_invitation_result(teilnahme, fassung=2)
    _record_invitation_result(teilnahme, error="Der Versand ist fehlgeschlagen.")
    teilnahme.refresh_from_db()
    assert teilnahme.invitation_mailed_sequence == 3


def _freigabe_faellig(org: Any) -> None:
    org.settings = {**(org.settings or {}), "faction": {"invitation_dispatch": "approval"}}
    org.save(update_fields=["settings"])


def test_freigabe_quittiert_den_versand_im_hintergrund_als_gestartet(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    _freigabe_faellig(org)
    spec = _abonnement(settings)
    antwort = api(vorsitz.user, org, fs.VERSAND_FREIGEBEN, {"meeting": str(sitzung.pk)})
    assert antwort.status_code == 201, antwort.content
    daten = antwort.json()["data"]
    assert daten["im_hintergrund"] is True and daten["versendet"] is False
    assert not mail.outbox

    _zustellen(spec)
    assert len(_einladungen("mitglied@example.org")) == 1


def test_freigabe_meldet_in_der_oberflaeche_versand_gestartet(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    org: Any,
    client_for: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Beide Erscheinungsbilder schicken die Freigabe an dieselbe Aktion; die Meldung sagt „gestartet“."""
    from django.contrib.messages import get_messages
    from django.urls import reverse

    _freigabe_faellig(org)
    _abonnement(settings)
    url = reverse("work:faction_action", kwargs={"org_slug": org.slug, "meeting_id": sitzung.id})
    antwort = client_for(vorsitz.user).post(url, {"action": "release_invitations"})
    meldungen = [str(m) for m in get_messages(antwort.wsgi_request)]
    assert any("Versand gestartet" in m for m in meldungen), meldungen
    assert not any("wurden versendet" in m for m in meldungen), meldungen


@pytest.fixture
def vertretung(org: Any, make_member: Any, mitglied: Any) -> Any:
    from apps.work.organization.models import MemberAbsence

    vertreterin = make_member(org, ["faction.view_public"], email="vertretung@example.org")
    heute = timezone.now().date()
    MemberAbsence.objects.create(
        organization=org,
        membership=mitglied,
        start_date=heute - timedelta(days=1),
        end_date=heute + timedelta(days=1),
        deputy=vertreterin,
        notify_deputy=True,
    )
    return vertreterin


def _an(adresse: str) -> list[Any]:
    return [m for m in mail.outbox if adresse in m.to]


def test_vertretung_bekommt_einladung_und_protokoll_mit_mail(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    vertretung: Any,
    sitzung: Any,
) -> None:
    """Wie ohne Abonnement: Die Vertretung bekommt den Hinweis zur Einladung und zum Protokoll als Mail, einmal."""
    spec = _abonnement(settings)
    _einladen(vorsitz, org, sitzung)
    _zustellen(spec)
    [hinweis] = _hinweise(vertretung, NotificationType.FACTION_INVITATION)
    assert hinweis.title.startswith("[Vertretung]")
    [vertretungsmail] = _an("vertretung@example.org")
    assert vertretungsmail.subject.startswith("[Vertretung]")

    FactionMeeting.objects.filter(pk=sitzung.pk).update(status="completed", start=timezone.now() - timedelta(hours=3))
    sitzung.refresh_from_db()
    with transaction.atomic():
        assert cast(Any, ProtocolApprovalService).approve_protocol(
            sitzung, approved_in_meeting=None, approved_by=vorsitz
        )
    _zustellen(spec)
    assert _hinweise(vertretung, NotificationType.FACTION_PROTOCOL_APPROVED)
    assert len(_an("vertretung@example.org")) == 2

    # Nachspielen schickt der Vertretung nichts doppelt
    erstes = Event.objects.order_by("seq").first()
    assert erstes is not None and erstes.seq is not None
    rewind(abonnement.NAME, erstes.seq)
    deliver_batch(spec)
    assert len(_an("vertretung@example.org")) == 2


def test_vertretung_im_schatten_ohne_mail_aus_dem_abonnement(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    vertretung: Any,
    sitzung: Any,
) -> None:
    spec = _abonnement(settings, "schatten")
    _einladen(vorsitz, org, sitzung)
    assert len(_an("vertretung@example.org")) == 1, "bisheriger Weg"
    _zustellen(spec)
    assert len(_an("vertretung@example.org")) == 1, "Schatten versendet nichts"
    assert len(_hinweise(vertretung, NotificationType.FACTION_INVITATION)) == 1


def test_vertretung_beim_umschalten_nur_einmal(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    vertretung: Any,
    sitzung: Any,
) -> None:
    """Abonnement schon aktiv, Anwendung noch im Schatten: Hinweis und Mail an die Vertretung kommen aus der Anfrage,
    das Abonnement legt nichts dazu."""
    spec = _abonnement(settings, "aktiv")
    settings.WORK_NOTIFICATION_SUBSCRIPTION = "schatten"
    _einladen(vorsitz, org, sitzung)
    assert len(_an("vertretung@example.org")) == 1

    settings.WORK_NOTIFICATION_SUBSCRIPTION = "aktiv"
    _zustellen(spec)
    assert len(_an("vertretung@example.org")) == 1
    assert len(_hinweise(vertretung, NotificationType.FACTION_INVITATION)) == 1


def test_hinweis_zum_vorschlag_nach_der_entscheidung_wird_abgeraeumt(
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    leeres_register: dict[str, Subscriber],
    org: Any,
    vorsitz: Any,
    mitglied: Any,
    sitzung: Any,
) -> None:
    """Die Regel zum Vorschlag liest ihn noch offen, die Entscheidung kommt dazwischen, der Hinweis wird erst danach
    festgeschrieben: Die Regel zur Entscheidung räumt ihn ab."""
    spec = _abonnement(settings)
    antwort = api(mitglied.user, org, "work.factionagendaitem.propose", {"meeting": str(sitzung.pk), "title": "Radweg"})
    assert antwort.status_code == 201, antwort.content
    [vorschlag] = FactionAgendaItem.objects.filter(meeting=sitzung, proposal_status="proposed")
    antwort = api(vorsitz.user, org, "work.factionagendaitem.reject", {"item": str(vorschlag.pk), "reason": "Nein"})
    assert antwort.status_code == 201, antwort.content

    echt = abonnement._top

    def noch_offen(event: Event) -> Any:
        item = echt(event)
        if item is not None and event.type == ereignisse.VORGESCHLAGEN:
            item.proposal_status = "proposed"  # vor der Entscheidung gelesen
        return item

    monkeypatch.setattr(abonnement, "_top", noch_offen)
    _zustellen(spec)
    [hinweis] = [
        h for h in _hinweise(vorsitz, NotificationType.FACTION_MEETING_UPDATED) if "decision" not in h.metadata
    ]
    assert hinweis.is_read


def test_neuer_beginn_bittet_auch_ohne_date_changed_um_pruefung(
    settings: Any, leeres_register: dict[str, Subscriber], org: Any, vorsitz: Any, mitglied: Any, sitzung: Any
) -> None:
    """``beginn`` in ``changes`` heißt immer: Zu- oder Absage prüfen (auch an Absagen, am neuen Termin kann es passen);
    ein anderes Ende allein nicht."""
    spec = _abonnement(settings)
    reihe = FactionMeetingSchedule.objects.create(organization=org, name="Montagsrunde", weekday=0, time=time(18, 0))
    vorher = sitzung.start
    sitzung.status, sitzung.start = "invited", vorher + timedelta(hours=1)
    sitzung.end = sitzung.start + timedelta(hours=3)
    sitzung.save(update_fields=["status", "start", "end", "updated_at"])
    FactionAttendance.objects.filter(meeting=sitzung, membership=mitglied).update(status="declined")
    sitzung.refresh_from_db()
    with transaction.atomic():
        ereignisse.verlegt(sitzung, schedule=reihe, vorher=vorher, aenderungen=["beginn"], termin_geaendert=False)
        ereignisse.verlegt(sitzung, schedule=reihe, vorher=vorher, aenderungen=["ende"], termin_geaendert=False)

    _zustellen(spec)
    [beginn] = _hinweise(mitglied, NotificationType.FACTION_MEETING_UPDATED)
    assert "neuer Beginn" in beginn.message and "Bitte prüfen Sie Ihre Zu- oder Absage" in beginn.message
    assert beginn.metadata["termin"] is True
    [ende] = [h for h in _hinweise(vorsitz, NotificationType.FACTION_MEETING_UPDATED) if "neues Ende" in h.message]
    assert "Bitte prüfen" not in ende.message and ende.metadata["termin"] is False
