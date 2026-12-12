"""
Bürgerdaten in Insight (Issue #1696): Kontaktanfragen und Beschluss-Abos sind mit einem Schlüssel je Datensatz im
Tresor verschlüsselt. Wird der Datensatz gelöscht, wird sein Schlüssel vernichtet; eine Sicherung von vorher gibt
dann nichts mehr preis.
"""

from __future__ import annotations

import io
import uuid
from datetime import timedelta
from typing import Any, cast

import pytest
from django.contrib import admin
from django.core.management import call_command
from django.db import models
from django.db.models.functions import Cast
from django.test import RequestFactory, override_settings
from django.utils import timezone

from apps.common.feldverschluesselung import PRAEFIX, PersonenschluesselFeld, Unlesbar, entschluesseln
from apps.session.models import SessionAgendaItem, SessionMeeting, SessionOrganization, SessionTenant
from apps.tresor import dienst
from apps.tresor.models import Personenschluessel, Vernichtung
from insight_core.models import ContactRequest, DecisionSubscription, abo_email_index
from insight_core.services import decision_tracking

pytestmark = pytest.mark.django_db


def _roh(model: type[models.Model], pk: Any, feld: str) -> str:
    return str(
        model._base_manager.filter(pk=pk)
        .annotate(_roh=Cast(feld, output_field=models.TextField()))
        .values_list("_roh", flat=True)
        .get()
    )


@pytest.fixture
def punkt() -> SessionAgendaItem:
    tenant = SessionTenant.objects.create(name="Bezirk Nord", slug="nord-abo")
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Rat", organization=gremium, start=timezone.now() - timedelta(days=1)
    )
    return SessionAgendaItem.objects.create(meeting=sitzung, number="1", order=1, name="Radweg")


def _anfrage() -> ContactRequest:
    return ContactRequest.objects.create(
        name="Frieda Bürger",
        email="frieda@example.org",
        organization_name="Bürgerverein",
        subject="sonstiges",
        message="Bitte melden Sie sich bei mir.",
        ip_address="192.0.2.7",
        user_agent="Testbrowser",
    )


def test_kontaktanfrage_nur_als_geheimtext(django_capture_on_commit_callbacks: Any) -> None:
    anfrage = _anfrage()
    felder = ("name", "email", "organization_name", "message", "ip_address", "user_agent")
    sicherung = {feld: _roh(ContactRequest, anfrage.pk, feld) for feld in felder}
    for feld, roh in sicherung.items():
        assert roh.startswith(PRAEFIX), feld
    assert "Frieda" not in sicherung["name"] and "192.0.2.7" not in sicherung["ip_address"]
    geladen = ContactRequest.objects.get(pk=anfrage.pk)
    assert (geladen.name, geladen.email, geladen.ip_address) == ("Frieda Bürger", "frieda@example.org", "192.0.2.7")
    kennung = geladen.personenschluessel
    assert kennung is not None

    with django_capture_on_commit_callbacks(execute=True):
        geladen.delete()

    assert not Personenschluessel.objects.filter(pk=kennung).exists()
    assert Vernichtung.objects.get(pk=kennung).anlass == Vernichtung.Anlass.BUERGERDATEN_GELOESCHT
    dienst.cache_leeren()
    for feld, roh in sicherung.items():
        assert entschluesseln(f"insight_core.ContactRequest.{feld}", roh) == "", feld


def test_abo_ueber_den_index_der_adresse(punkt: SessionAgendaItem, django_capture_on_commit_callbacks: Any) -> None:
    abo, aktiv = decision_tracking.abo_eintragen(punkt, "Buerger@Example.org")
    assert not aktiv
    roh = _roh(DecisionSubscription, abo.pk, "email")
    assert roh.startswith(PRAEFIX) and "example" not in roh.lower()
    assert abo.email_index == abo_email_index("buerger@example.org")

    decision_tracking.abo_bestaetigen(abo)
    zweites, aktiv = decision_tracking.abo_eintragen(punkt, " buerger@example.org ")
    assert zweites.pk == abo.pk and aktiv
    assert DecisionSubscription.objects.get(pk=abo.pk).email == "Buerger@Example.org"

    kennung = DecisionSubscription.objects.get(pk=abo.pk).personenschluessel
    with django_capture_on_commit_callbacks(execute=True):
        punkt.delete()  # Kaskade: das Abo geht mit, sein Schlüssel wird vernichtet
    assert Vernichtung.objects.get(pk=kennung).anlass == Vernichtung.Anlass.BUERGERDATEN_GELOESCHT


def test_abo_aus_der_zeit_davor_wird_gefunden_und_nachgetragen(punkt: SessionAgendaItem) -> None:
    """Bestand im Klartext ohne Index (vor ``inhalte_verschluesseln``)."""
    with override_settings(FELDVERSCHLUESSELUNG=False):
        alt = DecisionSubscription.objects.create(agenda_item=punkt, email="alt@example.org")
    DecisionSubscription.objects.filter(pk=alt.pk).update(email_index=None)

    gefunden, _ = decision_tracking.abo_eintragen(punkt, "ALT@example.org")
    assert gefunden.pk == alt.pk

    ausgabe = io.StringIO()
    call_command("inhalte_verschluesseln", "--feld", "insight_core.DecisionSubscription.email", stdout=ausgabe)
    assert "Beschluss-Abos ohne Index: 1, nachgetragen: 1" in ausgabe.getvalue()
    danach = DecisionSubscription.objects.get(pk=alt.pk)
    assert danach.email_index == abo_email_index("alt@example.org")
    assert _roh(DecisionSubscription, alt.pk, "email").startswith(PRAEFIX)
    assert danach.email == "alt@example.org"


def test_admin_sucht_im_speicher() -> None:
    gesucht = _anfrage()
    ContactRequest.objects.create(name="Jemand anders", email="x@example.org", subject="demo", message="Hallo")
    model_admin = admin.site._registry[ContactRequest]

    treffer, _ = model_admin.get_search_results(RequestFactory().get("/"), ContactRequest.objects.all(), "bürgerverein")

    assert list(treffer) == [gesucht]
    assert "name" not in model_admin.get_sortable_by(RequestFactory().get("/"))


def test_admin_sucht_jedes_wort_in_irgendeinem_feld() -> None:
    """Wie die Suche von Django: Wörter mit UND, je Wort die Felder mit ODER; Anführungszeichen halten zusammen."""
    gesucht = _anfrage()  # Name „Frieda Bürger“, Organisation „Bürgerverein“
    ContactRequest.objects.create(name="Frieda Anders", email="x@example.org", subject="demo", message="Hallo")
    model_admin = admin.site._registry[ContactRequest]

    def suche(begriff: str) -> list[ContactRequest]:
        treffer, _ = model_admin.get_search_results(RequestFactory().get("/"), ContactRequest.objects.all(), begriff)
        return list(treffer)

    assert suche("Frieda Bürgerverein") == [gesucht]
    assert suche("bürgerverein FRIEDA") == [gesucht]
    assert suche('"Frieda Bürger"') == [gesucht]
    assert suche("Frieda Kegelclub") == []


def test_admin_findet_anfrage_ueber_die_adresse() -> None:
    gesucht = _anfrage()
    ContactRequest.objects.create(name="Jemand anders", email="x@example.org", subject="demo", message="Hallo")
    model_admin = admin.site._registry[ContactRequest]

    def suche(begriff: str) -> list[ContactRequest]:
        treffer, _ = model_admin.get_search_results(RequestFactory().get("/"), ContactRequest.objects.all(), begriff)
        return list(treffer)

    assert suche("FRIEDA@example") == [gesucht]
    # Weder der Geheimtext noch ein Stück davon ist ein Treffer
    assert suche(PRAEFIX) == []
    assert suche("") == list(ContactRequest.objects.all())


def test_merkliste_im_admin_ueber_die_adresse_des_kontos() -> None:
    from apps.common.tests.factories import UserFactory
    from insight_core.models import Bookmark

    frieda = cast(Any, UserFactory)(email="frieda.merkt@example.org")
    anderer = cast(Any, UserFactory)(email="jemand@example.org")
    gesucht = Bookmark.objects.create(user=frieda, entity_type="paper", entity_id=uuid.uuid4())
    andere = Bookmark.objects.create(user=anderer, entity_type="paper", entity_id=uuid.uuid4())
    model_admin = admin.site._registry[Bookmark]

    def suche(begriff: str) -> set[Any]:
        treffer, _ = model_admin.get_search_results(RequestFactory().get("/"), Bookmark.objects.all(), begriff)
        return {eintrag.pk for eintrag in treffer}

    assert suche("Frieda.Merkt") == {gesucht.pk}
    # Die Suche der Datenbank im Klartext (Kennung des Elements) bleibt
    assert suche(str(andere.entity_id)) == {andere.pk}
    assert suche(PRAEFIX) == set()


def test_jeder_inhaber_eines_personenschluessels_ist_dem_tresor_bekannt() -> None:
    """Sonst vernichtete ``tresor_abgleich`` seine Schlüssel als verwaist, und beim Löschen bliebe der Schlüssel."""
    from django.apps import apps

    inhaber = {
        modell._meta.label
        for modell in apps.get_models()
        if any(isinstance(feld, PersonenschluesselFeld) for feld in modell._meta.concrete_fields)
    }
    assert inhaber == set(dienst.INHABER)


@pytest.mark.parametrize(
    ("weitergeleitet", "erwartet"),
    [
        ("192.0.2.7, 10.0.0.1", "192.0.2.7"),
        ("2001:db8::1", "2001:db8::1"),
        ("keine-ip-adresse", None),
        (" , 192.0.2.1", None),
    ],
)
def test_nur_gueltige_ip_adressen(weitergeleitet: str, erwartet: str | None) -> None:
    """Die Spalte nimmt jetzt jeden Text an; der Rückweg wandelt sie wieder in ``inet``, das nur Adressen kennt."""
    from insight_core.api import _get_client_ip

    ip_ermitteln: Any = _get_client_ip  # ohne Typangaben in insight_core.api
    assert ip_ermitteln(RequestFactory().get("/", HTTP_X_FORWARDED_FOR=weitergeleitet)) == erwartet


def test_unlesbare_adresse_behaelt_ihren_index(punkt: SessionAgendaItem) -> None:
    """Fehlt der Schlüssel nur vorübergehend (ohne Vernichtung), überschreibt ein Speichern weder Adresse noch Index."""
    abo, _ = decision_tracking.abo_eintragen(punkt, "a@example.org")
    kennung = DecisionSubscription.objects.get(pk=abo.pk).personenschluessel
    roh = _roh(DecisionSubscription, abo.pk, "email")
    Personenschluessel.objects.filter(pk=kennung).delete()
    dienst.cache_leeren()

    geladen = DecisionSubscription.objects.get(pk=abo.pk)
    assert isinstance(geladen.email, Unlesbar)
    geladen.save()

    danach = DecisionSubscription._base_manager.get(pk=abo.pk)
    assert danach.email_index == abo_email_index("a@example.org")
    assert _roh(DecisionSubscription, abo.pk, "email") == roh
