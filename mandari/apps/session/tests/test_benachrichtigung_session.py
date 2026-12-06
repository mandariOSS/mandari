# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``session.benachrichtigung`` (Issue #529): Mails des Vorlagen-Freigabelaufs aus Ereignissen.

Schalter ``SESSION_NOTIFICATION_SUBSCRIPTION``: ``aus`` wie bisher (Mail nach dem Festschreiben aus der Anfrage),
``schatten`` (Mail aus der Anfrage, Ereignis mit Vermerk, das Abonnement vergleicht nur), ``aktiv`` (nur das
Ereignis, die Mail aus dem Abonnement). Die Nutzlast nennt nur Kennungen, nie Anmerkung, Titel oder Adressen.
"""

from __future__ import annotations

import smtplib
import uuid
from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import patch

import pytest
from django.core import mail
from django.db import OperationalError
from django.db.models import Max
from django.test import Client
from prometheus_client import REGISTRY

from apps.common.mail import ereignisse
from apps.common.tests.factories import UserFactory
from apps.events import registry
from apps.events.dispatch import deliver_batch, ensure_subscription
from apps.events.models import Event, Subscription, SubscriptionState
from apps.events.registry import Subscriber, get
from apps.session import subscribers
from apps.session.models import (
    SessionCosignature,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import benachrichtigung, benachrichtigung_abonnement, paper_mail

pytestmark = pytest.mark.django_db

ALLE_RECHTE = [feld.name for feld in SessionRole._meta.concrete_fields if feld.name.startswith("can_")]
ANMERKUNG = "Bitte die Kosten neu berechnen"


@pytest.fixture
def leeres_register(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Subscriber]]:
    """Eigenes Register: Was ein Test registriert, bleibt nicht für andere stehen."""
    eintraege: dict[str, Subscriber] = {}
    monkeypatch.setattr(registry, "_REGISTRY", eintraege)
    yield eintraege


def _nutzer(tenant: SessionTenant, *rechte: str) -> SessionUser:
    flags = {feld: feld[4:] in rechte for feld in ALLE_RECHTE}
    role = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **flags)
    session_user = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    session_user.roles.add(role)
    return session_user


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Abonnement", slug="abonnement")


@pytest.fixture
def ersteller(tenant: SessionTenant) -> SessionUser:
    return _nutzer(tenant, "view_papers", "create_papers", "edit_papers")


@pytest.fixture
def freigabe(tenant: SessionTenant) -> SessionUser:
    return _nutzer(tenant, "view_papers", "approve_papers")


@pytest.fixture
def vorlage(tenant: SessionTenant, ersteller: SessionUser) -> SessionPaper:
    return SessionPaper.objects.create(
        tenant=tenant, name="Neubau Kita", main_text="Sachverhalt", has_financial_impact=False, created_by=ersteller
    )


def _abonnement(settings: Any, modus: str = "aktiv", *, anlegen: bool = True) -> Subscriber:
    settings.SESSION_NOTIFICATION_SUBSCRIPTION = modus
    assert subscribers.register_benachrichtigung()
    spec = get(benachrichtigung_abonnement.NAME)
    if anlegen:
        ensure_subscription(spec)
    return spec


def _zustellen(spec: Subscriber) -> int:
    hoechste = Event.objects.aggregate(hoechste=Max("seq"))["hoechste"] or 0
    for event in Event.objects.filter(seq__isnull=True).order_by("id"):
        hoechste += 1
        Event.objects.filter(pk=event.pk).update(seq=hoechste)
    return deliver_batch(spec).delivered


def _ereignisse(typ: str) -> list[Event]:
    return list(Event.objects.filter(type=typ).order_by("id"))


def _an(person: SessionUser) -> list[Any]:
    return [m for m in mail.outbox if person.user.email in m.to]


def _zaehler(typ: str, ergebnis: str) -> float:
    labels = {"subscription": benachrichtigung.NAME, "type": typ, "result": ergebnis}
    return REGISTRY.get_sample_value("mandari_mail_subscription_total", labels) or 0.0


def _vorlegen(vorlage: SessionPaper, person: SessionUser, ausloeser: Any) -> None:
    vorlage.status = "review"
    vorlage.save(update_fields=["status"])
    with ausloeser(execute=True):
        paper_mail.vorgelegt(vorlage.tenant, vorlage, person)


def _zurueckweisen(vorlage: SessionPaper, ausloeser: Any, station: Any = None) -> None:
    vorlage.status = "draft"
    vorlage.rejection_note = ANMERKUNG  # Freigabelauf und Mitzeichnung schreiben die Anmerkung an die Vorlage
    vorlage.save(update_fields=["status", "rejection_note"])
    with ausloeser(execute=True):
        paper_mail.zurueckgewiesen(vorlage.tenant, vorlage, ANMERKUNG, station=station)


# -- aus: wie bisher -----------------------------------------------------------------------------------------------


def test_ohne_schalter_wie_bisher_aus_der_anfrage_ohne_ereignis(
    settings: Any,
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    settings.SESSION_NOTIFICATION_SUBSCRIPTION = "aus"
    mail.outbox.clear()
    _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)
    _zurueckweisen(vorlage, django_capture_on_commit_callbacks)

    assert len(_an(freigabe)) == 1
    assert ANMERKUNG in _an(ersteller)[0].body
    assert not Event.objects.filter(type__in=benachrichtigung_abonnement.TYPES).exists()


def test_ohne_schalter_nicht_registriert(settings: Any, leeres_register: dict[str, Subscriber]) -> None:
    settings.SESSION_NOTIFICATION_SUBSCRIPTION = "aus"
    assert subscribers.register_benachrichtigung() is False
    assert benachrichtigung_abonnement.NAME not in leeres_register


# -- aktiv: Ereignis, Mail aus dem Abonnement ----------------------------------------------------------------------


def test_vorgelegt_wird_ereignis_und_erst_das_abonnement_versendet(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    spec = _abonnement(settings)
    mail.outbox.clear()
    _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)

    assert mail.outbox == []
    (ereignis,) = _ereignisse(benachrichtigung.VORGELEGT)
    assert ereignis.payload == {"paper": str(vorlage.pk)}
    assert ereignis.actor_ref == f"user:{ersteller.user_id}"
    assert ereignis.aggregate_type == "Paper"
    assert ereignis.tenant_ref == f"session:{vorlage.tenant_id}"

    assert _zustellen(spec) == 1
    (nachricht,) = _an(freigabe)
    assert "Neubau Kita" in nachricht.body
    assert _an(ersteller) == [], "nie an die vorlegende Person"


def test_zurueckgewiesen_wird_ereignis_ohne_anmerkung_und_erst_das_abonnement_versendet(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    spec = _abonnement(settings)
    mail.outbox.clear()
    _zurueckweisen(vorlage, django_capture_on_commit_callbacks)

    assert mail.outbox == []
    (ereignis,) = _ereignisse(benachrichtigung.ZURUECKGEWIESEN)
    assert ereignis.payload == {"paper": str(vorlage.pk)}
    assert ANMERKUNG not in str(ereignis.payload)

    assert _zustellen(spec) == 1
    (nachricht,) = _an(ersteller)
    assert "in der Prüfung zurückgewiesen" in nachricht.body
    assert f"Anmerkung: {ANMERKUNG}" in nachricht.body


def test_zurueckgewiesen_an_der_station_liest_anmerkung_und_stelle_der_station(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    tenant: SessionTenant,
    vorlage: SessionPaper,
    ersteller: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    amt = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
    station = SessionCosignature.objects.create(
        paper=vorlage, department=amt, order=1, status="rejected", comment=ANMERKUNG
    )
    spec = _abonnement(settings)
    mail.outbox.clear()
    _zurueckweisen(vorlage, django_capture_on_commit_callbacks, station=station)

    (ereignis,) = _ereignisse(benachrichtigung.ZURUECKGEWIESEN)
    assert ereignis.payload == {"paper": str(vorlage.pk), "cosignature": str(station.pk), "department": str(amt.pk)}
    assert _zustellen(spec) == 1
    (nachricht,) = _an(ersteller)
    assert "in der Mitzeichnung (Kämmerei) zurückgewiesen" in nachricht.body
    assert f"Anmerkung: {ANMERKUNG}" in nachricht.body


def test_zurueckgewiesen_ohne_station_mehr_liest_anmerkung_der_vorlage_und_das_amt_aus_dem_ereignis(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    tenant: SessionTenant,
    vorlage: SessionPaper,
    ersteller: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Erneut vorgelegt, bevor der Worker zustellt: Die Kette ist neu aufgebaut, die Mail entfällt trotzdem nicht."""
    amt = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
    station = SessionCosignature.objects.create(
        paper=vorlage, department=amt, order=1, status="rejected", comment=ANMERKUNG
    )
    spec = _abonnement(settings)
    _zurueckweisen(vorlage, django_capture_on_commit_callbacks, station=station)
    station.delete()
    mail.outbox.clear()

    assert _zustellen(spec) == 1
    (nachricht,) = _an(ersteller)
    assert "in der Mitzeichnung (Kämmerei) zurückgewiesen" in nachricht.body
    assert f"Anmerkung: {ANMERKUNG}" in nachricht.body


def test_unlesbare_adresse_einer_freigabe_wiederholt_den_auftrag_statt_still_auszulassen(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    freigabe: SessionUser,
) -> None:
    """Tresor gerade nicht erreichbar: Der Auftrag scheitert und wird wiederholt, niemand fällt still heraus."""
    vorlage.status = "review"
    vorlage.save(update_fields=["status"])
    _abonnement(settings)
    mail.outbox.clear()
    with patch.object(paper_mail, "approver_emails", wraps=paper_mail.approver_emails) as aufruf:
        benachrichtigung_abonnement.benachrichtigung_versenden.call(
            benachrichtigung.VORGELEGT, "e1", {"paper": str(vorlage.pk)}, ""
        )
    assert aufruf.call_args.kwargs["streng"] is True
    assert len(_an(freigabe)) == 1

    with (
        patch.object(ereignisse, "lesbar", side_effect=ereignisse.AdresseUnlesbarError("Tresor")),
        pytest.raises(ereignisse.AdresseUnlesbarError),
    ):
        benachrichtigung_abonnement.benachrichtigung_versenden.call(
            benachrichtigung.VORGELEGT, "e2", {"paper": str(vorlage.pk)}, ""
        )
    assert len(_an(freigabe)) == 1


def test_vorgelegt_entfaellt_wenn_die_vorlage_nicht_mehr_in_der_pruefung_ist(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    spec = _abonnement(settings)
    _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)
    SessionPaper.objects.filter(pk=vorlage.pk).update(status="draft")
    vorher = _zaehler(benachrichtigung.VORGELEGT, "entfallen")
    mail.outbox.clear()

    assert _zustellen(spec) == 1
    assert mail.outbox == []
    assert _zaehler(benachrichtigung.VORGELEGT, "entfallen") == vorher + 1


# -- Umschalten ohne Doppel und ohne Lücke --------------------------------------------------------------------------


def test_schatten_versendet_aus_der_anfrage_und_das_abonnement_vergleicht_nur(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    spec = _abonnement(settings, "schatten")
    vorher = _zaehler(benachrichtigung.VORGELEGT, "gleich")
    mail.outbox.clear()
    _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)

    assert len(_an(freigabe)) == 1
    (ereignis,) = _ereignisse(benachrichtigung.VORGELEGT)
    assert ereignis.payload == {"paper": str(vorlage.pk), "sent_in_request": True}

    # Auch wenn der Worker inzwischen auf aktiv steht: Was die Anfrage versendet hat, versendet er nicht noch einmal
    settings.SESSION_NOTIFICATION_SUBSCRIPTION = "aktiv"
    assert _zustellen(spec) == 1
    assert len(_an(freigabe)) == 1
    assert _zaehler(benachrichtigung.VORGELEGT, "gleich") == vorher + 1


def test_was_die_anfrage_mit_aktiv_meldet_versendet_das_abonnement_auch_im_schatten(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Worker noch auf ``schatten``, Anwendung schon auf ``aktiv``: Die Mail geht genau einmal raus."""
    spec = _abonnement(settings, "schatten")
    settings.SESSION_NOTIFICATION_SUBSCRIPTION = "aktiv"
    mail.outbox.clear()
    _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)
    assert mail.outbox == []

    assert _zustellen(spec) == 1
    assert len(_an(freigabe)) == 1


def test_aktiv_ohne_angelegtes_abonnement_versendet_die_anfrage_selbst(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Anwendung auf ``aktiv``, Worker hat das Abonnement noch nicht angelegt: keine verlorene Mail."""
    spec = _abonnement(settings, anlegen=False)
    assert not Subscription.objects.filter(name=benachrichtigung.NAME).exists()
    mail.outbox.clear()
    _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)

    assert len(_an(freigabe)) == 1
    (ereignis,) = _ereignisse(benachrichtigung.VORGELEGT)
    assert ereignis.payload["sent_in_request"] is True

    # Legt der Worker das Abonnement später an, beginnt es am Ende des Journals: kein zweiter Versand
    ensure_subscription(spec)
    _zustellen(spec)
    assert len(_an(freigabe)) == 1


def test_aktiv_mit_pausiertem_abonnement_versendet_die_anfrage_selbst(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Im Admin pausiert: Die Mail käme erst nach dem Fortsetzen, also versendet die Anfrage wie im Schatten."""
    _abonnement(settings)
    Subscription.objects.filter(name=benachrichtigung.NAME).update(state=SubscriptionState.PAUSIERT)
    mail.outbox.clear()
    _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)

    assert len(_an(freigabe)) == 1
    (ereignis,) = _ereignisse(benachrichtigung.VORGELEGT)
    assert ereignis.payload["sent_in_request"] is True


def test_aktiv_ohne_schreibbares_ereignis_versendet_die_anfrage_selbst(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Ein Ereignis kostet nie eine Mail: Scheitert das Schreiben (etwa ein Schemafehler), versendet die Anfrage."""
    _abonnement(settings)
    mail.outbox.clear()
    with patch("apps.events.publish", side_effect=RuntimeError("Schema")):
        _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)

    assert len(_an(freigabe)) == 1
    assert _ereignisse(benachrichtigung.VORGELEGT) == []


# -- über die Befehle -------------------------------------------------------------------------------------------------


def test_zurueckweisen_im_freigabelauf_speichert_die_anmerkung_an_der_vorlage(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    tenant: SessionTenant,
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    spec = _abonnement(settings)
    einreichen, pruefen = Client(), Client()
    einreichen.force_login(ersteller.user)
    pruefen.force_login(freigabe.user)
    basis = f"/session/{tenant.slug}/papers/{vorlage.id}/workflow"
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        einreichen.post(f"{basis}/submit/")
        pruefen.post(f"{basis}/reject/", {"comment": ANMERKUNG})

    vorlage.refresh_from_db()
    assert vorlage.status == "draft"
    assert vorlage.rejection_note == ANMERKUNG
    assert mail.outbox == []
    assert [e.type for e in Event.objects.filter(type__in=benachrichtigung_abonnement.TYPES).order_by("id")] == [
        benachrichtigung.VORGELEGT,
        benachrichtigung.ZURUECKGEWIESEN,
    ]

    assert _zustellen(spec) == 2
    # Die Vorlage ist schon wieder im Entwurf: Die Bitte um Freigabe entfällt, die Zurückweisung geht raus
    assert _an(freigabe) == []
    assert f"Anmerkung: {ANMERKUNG}" in _an(ersteller)[0].body


# -- Nacharbeit zur Prüfung (#1818) -------------------------------------------------------------------------------


def test_aktiv_mit_fehler_bei_der_abonnementpruefung_versendet_die_anfrage_selbst(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Scheitert schon die Prüfung des Abonnements (etwa eine Sperre), bleibt die Transaktion nutzbar: Rückfall."""
    _abonnement(settings)
    mail.outbox.clear()
    with patch.object(ereignisse, "angelegt", side_effect=OperationalError("Sperre: Zeitüberschreitung")):
        _vorlegen(vorlage, ersteller, django_capture_on_commit_callbacks)

    assert len(_an(freigabe)) == 1
    assert _ereignisse(benachrichtigung.VORGELEGT) == []
    vorlage.refresh_from_db()
    assert vorlage.status == "review"


def test_versandfehler_im_auftrag_wiederholt_den_auftrag_statt_die_mail_zu_verlieren(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    freigabe: SessionUser,
) -> None:
    """Aus dem Abonnement geht ein Versandfehler an den Runner (Wiederholung), aus der Anfrage nur ins Protokoll."""
    vorlage.status = "review"
    vorlage.save(update_fields=["status"])
    nutzlast = {"paper": str(vorlage.pk)}
    _abonnement(settings)
    mail.outbox.clear()

    with patch("apps.common.mail.send", side_effect=OperationalError("Postausgang")), pytest.raises(OperationalError):
        benachrichtigung_abonnement.benachrichtigung_versenden.call(benachrichtigung.VORGELEGT, "e1", nutzlast, "")
    abgelehnt = smtplib.SMTPRecipientsRefused({freigabe.user.email: (451, b"spaeter")})
    with (
        patch("apps.common.mail.delivery.deliver", side_effect=abgelehnt),
        pytest.raises(ereignisse.VersandGescheitertError) as fehler,
    ):
        benachrichtigung_abonnement.benachrichtigung_versenden.call(benachrichtigung.VORGELEGT, "e2", nutzlast, "")
    assert freigabe.user.email not in str(fehler.value), "der Runner protokolliert den Fehler: ohne Adressen"
    assert fehler.value.__suppress_context__
    assert mail.outbox == []

    # Aus der Anfrage (ohne Idempotenzschlüssel) wie bisher: nur protokolliert
    with patch("apps.common.mail.send", side_effect=OperationalError("Postausgang")):
        paper_mail.notify_approvers(vorlage.tenant, vorlage, None)
    # Die Wiederholung versendet
    benachrichtigung_abonnement.benachrichtigung_versenden.call(benachrichtigung.VORGELEGT, "e3", nutzlast, "")
    assert len(_an(freigabe)) == 1


def test_vorgelegt_nimmt_die_uebergebene_person_aus_nicht_den_ausloeser(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    tenant: SessionTenant,
    vorlage: SessionPaper,
    freigabe: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Die vorlegende Person steht in der Hülle: auch ohne Anfrage (direkter Aufruf) keine eigene Bitte um Freigabe."""
    zweite = _nutzer(tenant, "view_papers", "approve_papers")
    spec = _abonnement(settings)
    mail.outbox.clear()
    _vorlegen(vorlage, freigabe, django_capture_on_commit_callbacks)
    (ereignis,) = _ereignisse(benachrichtigung.VORGELEGT)
    assert ereignis.actor_ref == f"user:{freigabe.user_id}"
    assert ereignis.payload == {"paper": str(vorlage.pk)}, "die Nutzlast nennt keine Person"
    assert _zustellen(spec) == 1
    assert _an(freigabe) == []
    assert len(_an(zweite)) == 1

    # Ohne vorlegende Person nimmt der Versand niemanden aus, wie aus der Anfrage
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        paper_mail.vorgelegt(tenant, vorlage, None)
    assert _ereignisse(benachrichtigung.VORGELEGT)[-1].actor_ref is None
    assert _zustellen(spec) == 1
    assert len(_an(freigabe)) == 1
    assert len(_an(zweite)) == 1


@pytest.mark.parametrize("fall", ["zugang_deaktiviert", "konto_deaktiviert", "ohne_sichtrecht"])
def test_zurueckweisung_nur_an_die_erstellende_person_mit_zugang_und_sichtrecht_beim_versand(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    vorlage: SessionPaper,
    ersteller: SessionUser,
    django_capture_on_commit_callbacks: Any,
    fall: str,
) -> None:
    """Titel und Anmerkung stehen in der Mail: Entfällt Zugang oder Sichtrecht vor dem Versand, geht sie nicht raus."""
    spec = _abonnement(settings)
    _zurueckweisen(vorlage, django_capture_on_commit_callbacks)
    if fall == "zugang_deaktiviert":
        SessionUser.objects.filter(pk=ersteller.pk).update(is_active=False)
    elif fall == "konto_deaktiviert":
        type(ersteller.user).objects.filter(pk=ersteller.user_id).update(is_active=False)
    else:  # nichtöffentlich geworden, die erstellende Person darf nichtöffentliche Vorlagen nicht sehen
        SessionPaper.objects.filter(pk=vorlage.pk).update(is_public=False)
    mail.outbox.clear()

    assert _zustellen(spec) == 1
    assert _an(ersteller) == []


def test_zurueckweisung_nichtoeffentlich_an_die_erstellende_person_mit_sichtrecht(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    tenant: SessionTenant,
    django_capture_on_commit_callbacks: Any,
) -> None:
    ersteller = _nutzer(tenant, "view_papers", "create_papers", "view_non_public_papers")
    vorlage = SessionPaper.objects.create(
        tenant=tenant,
        name="Grundstück",
        main_text="Sachverhalt",
        has_financial_impact=False,
        created_by=ersteller,
        is_public=False,
    )
    spec = _abonnement(settings)
    _zurueckweisen(vorlage, django_capture_on_commit_callbacks)
    mail.outbox.clear()

    assert _zustellen(spec) == 1
    assert len(_an(ersteller)) == 1


def test_anmerkung_einer_spaeteren_zurueckweisung_nie_unter_der_frueheren_stelle(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    tenant: SessionTenant,
    vorlage: SessionPaper,
    ersteller: SessionUser,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """
    Zurückweisung A an der Station, erneut vorgelegt (Station gelöscht), Zurückweisung B im Freigabelauf, erst dann
    stellt der Worker zu: Die Mail zu A nennt das Amt aus A ohne die Anmerkung aus B, die Mail zu B die Anmerkung aus B.
    """
    amt = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
    station = SessionCosignature.objects.create(
        paper=vorlage, department=amt, order=1, status="rejected", comment=ANMERKUNG
    )
    spec = _abonnement(settings)
    _zurueckweisen(vorlage, django_capture_on_commit_callbacks, station=station)
    station.delete()
    spaeter = "Bitte zuerst den Rechtsweg klären"
    vorlage.rejection_note = spaeter
    vorlage.save(update_fields=["rejection_note"])
    with django_capture_on_commit_callbacks(execute=True):
        paper_mail.zurueckgewiesen(tenant, vorlage, spaeter)
    mail.outbox.clear()

    assert _zustellen(spec) == 2
    (erste,) = [m for m in _an(ersteller) if "Mitzeichnung" in m.body]
    (zweite,) = [m for m in _an(ersteller) if "in der Prüfung" in m.body]
    assert "in der Mitzeichnung (Kämmerei) zurückgewiesen" in erste.body
    assert "Anmerkung:" not in erste.body
    assert f"Anmerkung: {spaeter}" in zweite.body
    assert benachrichtigung_abonnement.spaeter_zurueckgewiesen(vorlage, "kein-ereignis") is False
