# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``insight.benachrichtigung`` (Issue #529): Mails des Bürgerportals aus Ereignissen.

Schalter ``INSIGHT_NOTIFICATION_SUBSCRIPTION``: ``aus`` wie bisher (Mail aus der Anfrage), ``schatten`` (Mail aus der
Anfrage, Ereignis mit Vermerk, das Abonnement vergleicht nur), ``aktiv`` (nur das Ereignis, die Mail aus dem
Abonnement). Ratsfragen, Insight-Abo, Beschluss-Abo und Umsetzungsstand; das Kontaktformular als Auftrag ohne
Ereignis. Die Nutzlast nennt nur Kennungen: nie Name, Adresse oder Text der Bürgerinnen und Bürger.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import OperationalError
from django.db.models import Max
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from prometheus_client import REGISTRY

from apps.common.mail.ereignisse import AdresseUnlesbarError
from apps.events import registry
from apps.events.dispatch import deliver_batch, ensure_subscription
from apps.events.models import Event
from apps.events.registry import Subscriber, get
from apps.session.models import SessionAgendaItem, SessionMeeting, SessionOrganization, SessionTenant
from apps.tresor import dienst
from apps.tresor.models import Personenschluessel
from insight_core import subscribers
from insight_core.models import (
    ContactRequest,
    DecisionSubscription,
    InsightSubscriber,
    OParlBody,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
    PublicQuestion,
    VorgangAbo,
)
from insight_core.services import (
    abos,
    benachrichtigung,
    benachrichtigung_abonnement,
    decision_tracking,
    kontakt,
    question_service,
    vorgang_abo,
)

pytestmark = pytest.mark.django_db

RIS = "https://ris.abonnement.example/oparl"
FRAGENDE = "frieda@example.org"
RATSMITGLIED = "anna@example.org"
MODERATION = "moderation@example.org"
FORMULAR = {
    "questioner_name": "Frieda Fragend",
    "questioner_email": FRAGENDE,
    "subject": "Radweg Hauptstraße",
    "question_text": "Wann kommt der Radweg an der Hauptstraße? Die Baustelle steht seit Monaten still.",
    "topic": "verkehr",
    "privacy_accepted": "on",
}


@pytest.fixture
def leeres_register(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Subscriber]]:
    """Eigenes Register: Was ein Test registriert, bleibt nicht für andere stehen."""
    eintraege: dict[str, Subscriber] = {}
    monkeypatch.setattr(registry, "_REGISTRY", eintraege)
    yield eintraege


@pytest.fixture(autouse=True)
def _ratsfragen_an(settings: Any) -> None:
    settings.INSIGHT_QUESTIONS_ENABLED = True
    settings.INSIGHT_MODERATION_EMAILS = [MODERATION]


@pytest.fixture
def welt() -> dict[str, Any]:
    source = OParlSource.objects.create(name="Abo-RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(
        external_id=f"{RIS}/body/1", source=source, name="Abostadt", slug="abostadt", is_listed=True
    )
    fraktion = OParlOrganization.objects.create(
        external_id=f"{RIS}/organization/1", body=body, name="Fraktion Mitte", organization_type="Fraktion"
    )
    anna = OParlPerson.objects.create(
        external_id=f"{RIS}/person/1", body=body, name="Anna Rat", family_name="Rat", email=RATSMITGLIED
    )
    OParlMembership.objects.create(external_id=f"{RIS}/membership/1", person=anna, organization=fraktion)
    return {"source": source, "body": body, "anna": anna}


@pytest.fixture
def client(welt: dict[str, Any]) -> Client:
    client = Client()
    client.get(f"/insight/kommune/{welt['body'].id}/")
    return client


def _frage(welt: dict[str, Any], **felder: Any) -> PublicQuestion:
    return PublicQuestion.objects.create(
        body=welt["body"],
        recipient=welt["anna"],
        questioner_name="Frieda Fragend",
        questioner_email=FRAGENDE,
        subject="Radweg",
        question_text="Wann kommt der Radweg?",
        **felder,
    )


def _abonnement(settings: Any, modus: str = "aktiv", *, anlegen: bool = True) -> Subscriber:
    settings.INSIGHT_NOTIFICATION_SUBSCRIPTION = modus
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


def _ereignis(typ: str) -> Event:
    (ereignis,) = Event.objects.filter(type=typ)
    return ereignis


def _an(adresse: str) -> list[Any]:
    return [m for m in mail.outbox if adresse in m.to]


def _text(nachricht: Any) -> str:
    teile = [nachricht.body, *(inhalt for inhalt, _art in getattr(nachricht, "alternatives", []))]
    return "\n".join(str(teil) for teil in teile)


def _zaehler(typ: str, ergebnis: str) -> float:
    labels = {"subscription": benachrichtigung.NAME, "type": typ, "result": ergebnis}
    return REGISTRY.get_sample_value("mandari_mail_subscription_total", labels) or 0.0


def _ohne_buergerdaten(ereignis: Event) -> None:
    text = json.dumps(ereignis.payload)
    for verboten in (FRAGENDE, "Frieda", RATSMITGLIED, "Radweg", "abo@example.org"):
        assert verboten not in text


# -- aus: wie bisher ---------------------------------------------------------------------------------------------


def test_ohne_schalter_wie_bisher_aus_der_anfrage_ohne_ereignis(
    settings: Any, leeres_register: dict[str, Subscriber], client: Client, welt: dict[str, Any]
) -> None:
    settings.INSIGHT_NOTIFICATION_SUBSCRIPTION = "aus"
    assert subscribers.register_benachrichtigung() is False
    mail.outbox.clear()

    assert client.post(f"/insight/personen/{welt['anna'].id}/frage-stellen/", FORMULAR).status_code == 302
    assert len(_an(FRAGENDE)) == 1
    assert not Event.objects.filter(type__in=benachrichtigung_abonnement.TYPES).exists()


# -- aktiv: Ratsfragen ---------------------------------------------------------------------------------------------


def test_frage_einreichen_wird_ereignis_und_erst_das_abonnement_versendet(
    settings: Any, leeres_register: dict[str, Subscriber], client: Client, welt: dict[str, Any]
) -> None:
    spec = _abonnement(settings)
    mail.outbox.clear()

    assert client.post(f"/insight/personen/{welt['anna'].id}/frage-stellen/", FORMULAR).status_code == 302
    frage = PublicQuestion.objects.get(questioner_email=FRAGENDE)
    assert mail.outbox == []
    ereignis = _ereignis(benachrichtigung.FRAGE_EINGEREICHT)
    assert ereignis.payload == {"question": str(frage.pk)}
    assert ereignis.tenant_ref == f"source:{welt['source'].pk}"
    assert ereignis.body_id == welt["body"].pk
    _ohne_buergerdaten(ereignis)

    assert _zustellen(spec) == 1
    (bitte,) = _an(FRAGENDE)
    # Der Link aus dem Abonnement ist gültig: Bestätigen schickt die Frage in die Moderation
    treffer = re.search(r"/insight/fragen/verifizieren/([^/\s\"]+)/", _text(bitte))
    assert treffer is not None
    assert client.post(treffer.group(0)).status_code == 200
    frage.refresh_from_db()
    assert frage.status == "pending"
    assert _an(MODERATION) == []

    _ohne_buergerdaten(_ereignis(benachrichtigung.FRAGE_BESTAETIGT))
    assert _zustellen(spec) == 1
    assert len(_an(MODERATION)) == 1


def test_freischalten_erinnern_und_antworten_ueber_das_abonnement(
    settings: Any, leeres_register: dict[str, Subscriber], client: Client, welt: dict[str, Any]
) -> None:
    spec = _abonnement(settings)
    frage = _frage(welt, status="pending")
    mail.outbox.clear()

    assert question_service.publish_question(frage)
    assert mail.outbox == []
    assert _zustellen(spec) == 1
    assert len(_an(RATSMITGLIED)) == 1
    assert len(_an(FRAGENDE)) == 1

    # Erinnerung aus dem Admin: den Zeitpunkt vermerkt erst der Versand
    assert question_service.erinnern(frage)
    frage.refresh_from_db()
    assert frage.reminder_sent_at is None
    assert _zustellen(spec) == 1
    assert len(_an(RATSMITGLIED)) == 2
    frage.refresh_from_db()
    assert frage.reminder_sent_at is not None

    antwort = client.post(f"/insight/fragen/antworten/{frage.answer_token}/", {"answer_text": "Im Frühjahr. " * 5})
    assert antwort.status_code == 200
    assert _an(MODERATION) == []
    assert _zustellen(spec) == 1
    assert len(_an(MODERATION)) == 1

    frage.refresh_from_db()
    assert question_service.publish_answer(frage)
    assert len(_an(FRAGENDE)) == 1
    assert _zustellen(spec) == 1
    assert len(_an(FRAGENDE)) == 2
    for typ in benachrichtigung_abonnement.TYPES:
        for ereignis in Event.objects.filter(type=typ):
            _ohne_buergerdaten(ereignis)


def test_pausierte_ratsfragen_versenden_auch_aus_dem_abonnement_nichts(
    settings: Any, leeres_register: dict[str, Subscriber], welt: dict[str, Any]
) -> None:
    spec = _abonnement(settings)
    frage = _frage(welt, status="pending")
    assert question_service.publish_question(frage)
    settings.INSIGHT_QUESTIONS_ENABLED = False
    vorher = _zaehler(benachrichtigung.FRAGE_FREIGESCHALTET, "entfallen")
    mail.outbox.clear()

    assert _zustellen(spec) == 1
    assert mail.outbox == []
    assert _zaehler(benachrichtigung.FRAGE_FREIGESCHALTET, "entfallen") == vorher + 1


def test_wiederholter_auftrag_stellt_denselben_gueltigen_bestaetigungslink_aus(
    settings: Any, leeres_register: dict[str, Subscriber], client: Client, welt: dict[str, Any]
) -> None:
    """Gespeichert ist nur der Hash: Eine Wiederholung (Postausgang nimmt die Mail nur einmal an) bricht den Link nicht."""
    _abonnement(settings)
    frage = _frage(welt, status="unverified")
    mail.outbox.clear()

    for _ in range(2):
        benachrichtigung_abonnement.benachrichtigung_versenden.call(
            benachrichtigung.FRAGE_EINGEREICHT, "e1", {"question": str(frage.pk)}, ""
        )
    links = [re.search(r"/insight/fragen/verifizieren/([^/\s\"]+)/", _text(m)) for m in _an(FRAGENDE)]
    assert len(links) == 2 and all(links)
    assert links[0].group(0) == links[1].group(0)  # type: ignore[union-attr]
    assert client.post(links[0].group(0)).status_code == 200  # type: ignore[union-attr]
    frage.refresh_from_db()
    assert frage.status == "pending"


# -- Umschalten ohne Doppel und ohne Lücke ----------------------------------------------------------------------------


def test_schatten_versendet_aus_der_anfrage_und_das_abonnement_vergleicht_nur(
    settings: Any, leeres_register: dict[str, Subscriber], client: Client, welt: dict[str, Any]
) -> None:
    spec = _abonnement(settings, "schatten")
    vorher = _zaehler(benachrichtigung.FRAGE_EINGEREICHT, "gleich")
    mail.outbox.clear()

    assert client.post(f"/insight/personen/{welt['anna'].id}/frage-stellen/", FORMULAR).status_code == 302
    assert len(_an(FRAGENDE)) == 1
    ereignis = _ereignis(benachrichtigung.FRAGE_EINGEREICHT)
    assert ereignis.payload["sent_in_request"] is True

    settings.INSIGHT_NOTIFICATION_SUBSCRIPTION = "aktiv"
    assert _zustellen(spec) == 1
    assert len(_an(FRAGENDE)) == 1
    assert _zaehler(benachrichtigung.FRAGE_EINGEREICHT, "gleich") == vorher + 1


def test_schatten_mit_unlesbarer_adresse_zaehlt_nur_und_haelt_die_zustellung_nicht_an(
    settings: Any, leeres_register: dict[str, Subscriber], beschluss: SessionAgendaItem
) -> None:
    spec = _abonnement(settings, "schatten")
    wartend, _ = decision_tracking.abo_eintragen(beschluss, "wartend@example.org")
    decision_tracking.send_confirmation(wartend)  # Schatten: Mail aus der Anfrage, Ereignis mit Vermerk
    Personenschluessel.objects.filter(pk=wartend.personenschluessel).delete()
    dienst.cache_leeren()
    vorher = _zaehler(benachrichtigung.BESCHLUSS_ABO_BESTAETIGUNG, "unlesbar")

    assert _zustellen(spec) == 1
    assert _zaehler(benachrichtigung.BESCHLUSS_ABO_BESTAETIGUNG, "unlesbar") == vorher + 1


def test_aktiv_ohne_angelegtes_abonnement_versendet_die_anfrage_selbst(
    settings: Any, leeres_register: dict[str, Subscriber], welt: dict[str, Any]
) -> None:
    spec = _abonnement(settings, anlegen=False)
    frage = _frage(welt, status="pending")
    mail.outbox.clear()

    assert question_service.publish_question(frage)
    assert len(_an(RATSMITGLIED)) == 1
    assert _ereignis(benachrichtigung.FRAGE_FREIGESCHALTET).payload["sent_in_request"] is True
    ensure_subscription(spec)
    _zustellen(spec)
    assert len(_an(RATSMITGLIED)) == 1


# -- Insight-Abo und Beschluss-Abos ---------------------------------------------------------------------------------


def test_abo_bestaetigung_wird_ereignis_und_erst_das_abonnement_versendet(
    settings: Any, leeres_register: dict[str, Subscriber], welt: dict[str, Any]
) -> None:
    spec = _abonnement(settings)
    abonnent = InsightSubscriber.objects.create(email="abo@example.org", body=welt["body"])
    mail.outbox.clear()

    abos.bestaetigung_anfordern(abonnent)
    assert mail.outbox == []
    ereignis = _ereignis(benachrichtigung.ABO_BESTAETIGUNG)
    assert ereignis.payload == {"subscriber": str(abonnent.pk)}
    _ohne_buergerdaten(ereignis)

    assert _zustellen(spec) == 1
    (bitte,) = _an("abo@example.org")
    assert f"/insight/abo/bestaetigen/{abonnent.token}/" in _text(bitte)


def test_vorgangs_abo_bestaetigung_wird_ereignis_und_erst_das_abonnement_versendet(
    settings: Any, leeres_register: dict[str, Subscriber], welt: dict[str, Any]
) -> None:
    """E-Mail bei Neuem zu einem Vorgang (#2025); wer inzwischen bestätigt hat, bekommt keine zweite Bitte."""
    settings.INSIGHT_VORGANG_MAILS_ENABLED = True
    spec = _abonnement(settings)
    vorgang = OParlPaper.objects.create(external_id="vorgang-abo", body=welt["body"], name="Radweg", reference="V/7")
    abo, _ = vorgang_abo.eintragen(vorgang, "abo@example.org")
    mail.outbox.clear()

    vorgang_abo.bestaetigung_anfordern(abo, vorgang)
    assert mail.outbox == []
    ereignis = _ereignis(benachrichtigung.VORGANG_ABO_BESTAETIGUNG)
    assert ereignis.payload == {"paper_subscription": str(abo.pk)}
    _ohne_buergerdaten(ereignis)

    assert _zustellen(spec) == 1
    (bitte,) = _an("abo@example.org")
    assert f"/insight/vorgaenge/abo/bestaetigen/{abo.token}/" in _text(bitte)

    VorgangAbo.objects.filter(pk=abo.pk).update(confirmed=True)
    assert vorgang_abo.bestaetigung_laden({"paper_subscription": str(abo.pk)}, "") is None


@pytest.fixture
def beschluss(welt: dict[str, Any]) -> SessionAgendaItem:
    tenant = SessionTenant.objects.create(
        name="Abostadt Verwaltung", slug="abostadt", insight_publish=True, implementation_publish=True
    )
    tenant.oparl_body = welt["body"]
    tenant.save(update_fields=["oparl_body"])
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant,
        name="Bauausschuss",
        organization=gremium,
        start=timezone.now() - timedelta(days=3),
        is_public=True,
    )
    return SessionAgendaItem.objects.create(
        meeting=sitzung,
        number="1",
        order=1,
        name="Radweg beschlossen",
        vote_result="approved",
        implementation_public=True,
        implementation_status="open",
    )


def test_beschluss_abo_bestaetigung_wird_ereignis_und_erst_das_abonnement_versendet(
    settings: Any, leeres_register: dict[str, Subscriber], beschluss: SessionAgendaItem
) -> None:
    spec = _abonnement(settings)
    abo, aktiv = decision_tracking.abo_eintragen(beschluss, "abo@example.org")
    assert not aktiv
    mail.outbox.clear()

    assert decision_tracking.send_confirmation(abo)
    assert mail.outbox == []
    ereignis = _ereignis(benachrichtigung.BESCHLUSS_ABO_BESTAETIGUNG)
    assert ereignis.payload == {"decision_subscription": str(abo.pk)}
    assert ereignis.tenant_ref == f"session:{beschluss.meeting.tenant_id}"
    _ohne_buergerdaten(ereignis)

    assert _zustellen(spec) == 1
    (bitte,) = _an("abo@example.org")
    assert f"/insight/beschluesse/abo/bestaetigen/{abo.token}/" in _text(bitte)


def test_beschluss_abo_bestaetigung_entfaellt_wenn_der_beschluss_nicht_mehr_oeffentlich_ist(
    settings: Any, leeres_register: dict[str, Subscriber], beschluss: SessionAgendaItem
) -> None:
    spec = _abonnement(settings)
    abo, _ = decision_tracking.abo_eintragen(beschluss, "abo@example.org")
    decision_tracking.send_confirmation(abo)
    SessionAgendaItem.objects.filter(pk=beschluss.pk).update(implementation_public=False)
    vorher = _zaehler(benachrichtigung.BESCHLUSS_ABO_BESTAETIGUNG, "entfallen")
    mail.outbox.clear()

    assert _zustellen(spec) == 1
    assert mail.outbox == []
    assert _zaehler(benachrichtigung.BESCHLUSS_ABO_BESTAETIGUNG, "entfallen") == vorher + 1


def test_neuer_umsetzungsstand_wird_ereignis_und_erst_das_abonnement_versendet(
    settings: Any, leeres_register: dict[str, Subscriber], beschluss: SessionAgendaItem
) -> None:
    spec = _abonnement(settings)
    abo, _ = decision_tracking.abo_eintragen(beschluss, "abo@example.org")
    decision_tracking.abo_bestaetigen(abo)
    mail.outbox.clear()

    beschluss.implementation_status = "in_progress"
    beschluss.save()  # Signal: neuer Stand
    assert mail.outbox == []
    ereignis = _ereignis(benachrichtigung.BESCHLUSS_STAND)
    assert ereignis.payload == {"agenda_item": str(beschluss.pk), "status_changed": True}
    _ohne_buergerdaten(ereignis)

    assert _zustellen(spec) == 1
    (nachricht,) = _an("abo@example.org")
    assert "In Umsetzung" in nachricht.subject


def test_unlesbare_adresse_wiederholt_den_auftrag_statt_still_auszulassen(
    settings: Any, leeres_register: dict[str, Subscriber], beschluss: SessionAgendaItem
) -> None:
    """Tresor gerade nicht erreichbar: Der Auftrag scheitert und wird wiederholt, es geht nichts verloren."""
    abo, _ = decision_tracking.abo_eintragen(beschluss, "abo@example.org")
    decision_tracking.abo_bestaetigen(abo)
    wartend, _ = decision_tracking.abo_eintragen(beschluss, "wartend@example.org")
    kennungen = [k for k in DecisionSubscription.objects.values_list("personenschluessel", flat=True) if k is not None]
    Personenschluessel.objects.filter(pk__in=kennungen).delete()
    dienst.cache_leeren()
    mail.outbox.clear()

    nutzlast = {"agenda_item": str(beschluss.pk), "status_changed": True}
    with pytest.raises(AdresseUnlesbarError):
        benachrichtigung_abonnement.benachrichtigung_versenden.call(
            benachrichtigung.BESCHLUSS_STAND, "e1", nutzlast, ""
        )
    with pytest.raises(AdresseUnlesbarError):
        benachrichtigung_abonnement.benachrichtigung_versenden.call(
            benachrichtigung.BESCHLUSS_ABO_BESTAETIGUNG, "e2", {"decision_subscription": str(wartend.pk)}, ""
        )
    assert mail.outbox == []


# -- Kontaktformular: Auftrag ohne Ereignis -----------------------------------------------------------------------


def _kontakt(client: Client) -> Any:
    daten = {"name": "Erika Muster", "email": "erika@example.org", "subject": "demo", "message": "Gibt es eine Demo?"}
    return client.post("/api/contact/", json.dumps(daten), content_type="application/json")


@pytest.mark.parametrize("modus", ["aus", "aktiv"])
def test_kontaktformular_versendet_team_und_bestaetigung_genau_einmal(settings: Any, modus: str) -> None:
    """Mit ``aktiv`` als Auftrag (im Test sofort ausgeführt), sonst aus der Anfrage; das Ergebnis ist dasselbe."""
    settings.INSIGHT_NOTIFICATION_SUBSCRIPTION = modus
    mail.outbox.clear()

    assert _kontakt(Client()).status_code == 201
    anfrage = ContactRequest.objects.get()
    assert len(_an(kontakt.TEAM)) == 1
    assert len(_an("erika@example.org")) == 1
    assert anfrage.notification_sent and anfrage.confirmation_sent
    assert not Event.objects.exists()


def test_kontaktformular_mit_aktiv_reiht_nur_die_kennung_ein(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.INSIGHT_NOTIFICATION_SUBSCRIPTION = "aktiv"
    eingereiht: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        "apps.events.tasks_backend.enqueue_once",
        lambda auftrag, schluessel, *args: eingereiht.append((schluessel, *args)),
    )
    mail.outbox.clear()

    assert _kontakt(Client()).status_code == 201
    anfrage = ContactRequest.objects.get()
    assert eingereiht == [(f"kontakt:{anfrage.pk}", str(anfrage.pk), True)]
    assert mail.outbox == []


# -- Nacharbeit zur Prüfung (#1818) -------------------------------------------------------------------------------

#: Versand ohne Postausgang im Test; scheitert er, verhält sich der Mail-Dienst wie bei einem Fehler im Postausgang
POSTAUSGANG = "apps.common.mail.delivery.deliver"


def _bezug(fall: str, welt: dict[str, Any], beschluss: SessionAgendaItem) -> tuple[str, dict[str, Any]]:
    """Ereignistyp und Nutzlast eines Auftrags, der eine Mail versendet."""
    if fall == "ratsfrage":
        frage = _frage(welt, status="unverified")
        return benachrichtigung.FRAGE_EINGEREICHT, {"question": str(frage.pk)}
    if fall == "abo":
        abonnent, _ = abos.eintragen("abo@example.org", welt["body"], abos.Wunsch(stichwort="Radweg"))
        return benachrichtigung.ABO_BESTAETIGUNG, {"subscriber": str(abonnent.pk)}
    abo, _ = decision_tracking.abo_eintragen(beschluss, "abo@example.org")
    if fall == "beschluss_abo":
        return benachrichtigung.BESCHLUSS_ABO_BESTAETIGUNG, {"decision_subscription": str(abo.pk)}
    decision_tracking.abo_bestaetigen(abo)
    return benachrichtigung.BESCHLUSS_STAND, {"agenda_item": str(beschluss.pk), "status_changed": True}


@pytest.mark.parametrize("fall", ["ratsfrage", "abo", "beschluss_abo", "beschluss_stand"])
def test_versandfehler_im_auftrag_wiederholt_den_auftrag_statt_die_mail_zu_verlieren(
    settings: Any,
    leeres_register: dict[str, Subscriber],
    welt: dict[str, Any],
    beschluss: SessionAgendaItem,
    fall: str,
) -> None:
    """
    Scheitert das Anlegen im Postausgang, endet der Auftrag mit dem Fehler (der Runner wiederholt ihn), statt als
    erledigt zu gelten. Seine Transaktion nimmt alles zurück, auch den neu ausgestellten Link einer Ratsfrage.
    """
    _abonnement(settings)
    typ, nutzlast = _bezug(fall, welt, beschluss)
    vorher = dict(PublicQuestion.objects.values_list("pk", "verification_token"))
    mail.outbox.clear()

    with patch(POSTAUSGANG, side_effect=OperationalError("Postausgang")), pytest.raises(OperationalError):
        benachrichtigung_abonnement.benachrichtigung_versenden.call(typ, "e1", nutzlast, "")
    assert dict(PublicQuestion.objects.values_list("pk", "verification_token")) == vorher
    assert mail.outbox == []

    # Die Wiederholung versendet
    assert benachrichtigung_abonnement.benachrichtigung_versenden.call(typ, "e1", nutzlast, "")
    assert len(mail.outbox) == 1


def test_versandfehler_aus_der_anfrage_bleiben_im_protokoll(welt: dict[str, Any], beschluss: SessionAgendaItem) -> None:
    """Ohne Idempotenzschlüssel (aus der Anfrage) wie bisher: ``False`` statt einer Ausnahme."""
    frage = _frage(welt, status="unverified")
    abonnent, _ = abos.eintragen("abo@example.org", welt["body"], abos.Wunsch(stichwort="Radweg"))
    abo, _ = decision_tracking.abo_eintragen(beschluss, "beschluss@example.org")
    with patch(POSTAUSGANG, side_effect=OperationalError("Postausgang")):
        assert question_service.send_verification_email(frage) is False
        assert abos.bestaetigung_senden(abonnent) is False
        assert decision_tracking.bestaetigung_senden(abo) is False


def test_versandfehler_im_kontaktauftrag_wiederholt_ihn(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.INSIGHT_NOTIFICATION_SUBSCRIPTION = "aktiv"
    monkeypatch.setattr("apps.events.tasks_backend.enqueue_once", lambda *args: None)
    assert _kontakt(Client()).status_code == 201
    anfrage = ContactRequest.objects.get()
    mail.outbox.clear()
    with patch(POSTAUSGANG, side_effect=OperationalError("Postausgang")), pytest.raises(OperationalError):
        kontakt.kontakt_mails_versenden.call(str(anfrage.pk), True)
    anfrage.refresh_from_db()
    assert not anfrage.notification_sent and not anfrage.confirmation_sent

    assert kontakt.kontakt_mails_versenden.call(str(anfrage.pk), True)
    anfrage.refresh_from_db()
    assert anfrage.notification_sent and anfrage.confirmation_sent
    assert len(mail.outbox) == 2


def test_erinnerung_entfaellt_wenn_der_taegliche_lauf_vor_dem_auftrag_erinnert(
    settings: Any, leeres_register: dict[str, Subscriber], welt: dict[str, Any]
) -> None:
    """Täglicher Lauf zwischen Anforderung und Auftrag: genau eine Erinnerung, nicht zwei."""
    spec = _abonnement(settings)
    frage = _frage(welt, status="pending")
    assert question_service.publish_question(frage)
    _zustellen(spec)
    PublicQuestion.objects.filter(pk=frage.pk).update(published_at=timezone.now() - timedelta(days=20))
    frage.refresh_from_db()
    mail.outbox.clear()

    assert question_service.erinnern(frage)
    assert "reminder_sent_at" not in _ereignis(benachrichtigung.ERINNERUNG).payload
    assert question_service.send_due_reminders() == 1
    assert len(_an(RATSMITGLIED)) == 1
    assert _zustellen(spec) == 1
    assert len(_an(RATSMITGLIED)) == 1, "keine zweite Erinnerung aus dem Auftrag"

    # Fordert die Moderation danach erneut an, geht sie raus: Das Ereignis nennt die letzte Erinnerung
    frage.refresh_from_db()
    assert question_service.erinnern(frage)
    zuletzt = Event.objects.filter(type=benachrichtigung.ERINNERUNG).order_by("id").last()
    assert zuletzt is not None
    assert parse_datetime(zuletzt.payload["reminder_sent_at"]) == frage.reminder_sent_at
    assert _zustellen(spec) == 1
    assert len(_an(RATSMITGLIED)) == 2


def test_admin_meldet_die_erinnerung_als_angefordert(
    settings: Any, leeres_register: dict[str, Subscriber], welt: dict[str, Any]
) -> None:
    """Mit dem Abonnement geht die Mail erst aus dem Worker: Der Admin meldet sie angefordert, nicht gesendet."""
    _abonnement(settings)
    frage = _frage(welt, status="pending")
    assert question_service.publish_question(frage)
    nutzer = get_user_model()(email="admin@example.org", is_staff=True, is_superuser=True, is_active=True)
    nutzer.set_password("geheim-123")
    nutzer.save()
    admin = Client()
    admin.force_login(nutzer)

    url = reverse("admin:insight_core_publicquestion_changelist")
    antwort = admin.post(url, {"action": "send_reminders", "_selected_action": [str(frage.pk)]}, follow=True)
    assert "Erinnerung an 1 Ratsmitglied(er) angefordert" in antwort.content.decode()
