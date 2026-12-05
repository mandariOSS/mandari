# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Körperschaften als Befehle (Issue #756, #1589, ``apps/session/befehle/koerperschaften.py``).

Beide Wege laufen durch dieselbe Fachfunktion: die Seite unter Einstellungen → Körperschaften (Formular, Meldungen) und
die gemeinsame Schnittstelle ``POST /api/mandari/v1/session/<mandant>/befehle/session.body.<befehl>/v1``. Geprüft
werden Anlegen mit Vorlage, Ändern nur der genannten Felder, Standard festlegen, die Regeln des Formulars (422
``unzulaessig`` mit dem Satz der Seite), Rechte, Mandantentrennung und der Schutz gegen doppelt abgeschickte Formulare.
Die bisherigen Seitentests stehen in ``test_koerperschaften_oberflaeche.py`` und ``test_landesrecht_vorlagen.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache

from apps.common.api.idempotency import FORM_FIELD
from apps.common.feldverschluesselung import filtern
from apps.session.befehle import koerperschaften as k
from apps.session.models import SessionAuditLog, SessionBody, SessionOrganization, SessionTenant
from apps.session.services import body_service

from .befehle_hilfen import api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

RECHTE = {"can_manage_settings": True}


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Samtgemeinde Muster", slug="sg-muster")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


@pytest.fixture
def standard(tenant: SessionTenant) -> SessionBody:
    return body_service.default_body(tenant)


@pytest.fixture
def mitglied(tenant: SessionTenant, standard: SessionBody) -> SessionBody:
    return SessionBody.objects.create(
        tenant=tenant, name="Gemeinde Musterdorf", short_name="MD", slug="musterdorf", parent=standard
    )


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> Any:
    return konto(tenant, **RECHTE)[0]


def url(tenant: SessionTenant, pfad: str = "") -> str:
    return f"/session/{tenant.slug}/settings/koerperschaften/{pfad}"


def regelverstoss(antwort: Any, feld: str, satz: str) -> None:
    assert antwort.status_code == 422, antwort.content
    problem = antwort.json()
    assert problem["type"].endswith("/unzulaessig")
    assert {"pointer": f"/{feld}", "detail": satz} in problem["errors"]


@pytest.mark.parametrize(
    ("name", "fachfunktion"), [(k.ANLEGEN, k.anlegen), (k.AENDERN, k.aendern), (k.STANDARD, k.standard_festlegen)]
)
def test_oberflaeche_und_schnittstelle_rufen_dieselbe_fachfunktion(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [k.ANLEGEN, k.AENDERN, k.STANDARD])
def test_ablehnungen(tenant: SessionTenant, fremd: SessionTenant, name: str) -> None:
    pruefe_ablehnungen(tenant, fremd, name, **RECHTE)


# =============================================================================
# Anlegen
# =============================================================================


def test_anlegen_ueber_die_schnittstelle(tenant: SessionTenant, standard: SessionBody, verwaltung: Any) -> None:
    antwort = api(
        verwaltung,
        tenant,
        k.ANLEGEN,
        {"name": "Gemeinde Beispielhausen", "short_name": "BH", "body_type": "gemeinde", "parent": str(standard.pk)},
    )

    assert antwort.status_code == 201, antwort.content
    neu = SessionBody.objects.get(pk=antwort.json()["reference"])
    # Ohne Kurzkennung aus dem Kurznamen gebildet; aktiv, nicht Standard
    assert (neu.tenant, neu.slug, neu.parent, neu.is_active, neu.is_default) == (tenant, "bh", standard, True, False)
    assert antwort.json()["data"] == {"hinweise": []}
    assert SessionAuditLog.objects.filter(tenant=tenant, model_name="SessionBody", object_id=neu.pk).exists()


def test_anlegen_mit_vorlage_auf_beiden_wegen(tenant: SessionTenant, standard: SessionBody, verwaltung: Any) -> None:
    antwort = api(
        verwaltung,
        tenant,
        k.ANLEGEN,
        {"name": "Gemeinde Musterdorf", "parent": str(standard.pk), "template": "ni_mitgliedsgemeinde"},
    )
    assert antwort.status_code == 201, antwort.content
    neu = SessionBody.objects.get(pk=antwort.json()["reference"])
    assert SessionOrganization.objects.filter(tenant=tenant, body=neu).exists()
    assert any("Gremien aus der Vorlage" in hinweis for hinweis in antwort.json()["data"]["hinweise"])

    seite, meldungen = formular(
        verwaltung,
        url(tenant, "neu/"),
        {"name": "Gemeinde Beispielhausen", "short_name": "BH", "is_active": "on", "template": "ni_mitgliedsgemeinde"},
    )
    assert seite.status_code == 302
    zweite = filtern(SessionBody.objects, tenant=tenant, name="Gemeinde Beispielhausen").get()
    assert SessionOrganization.objects.filter(tenant=tenant, body=zweite).exists()
    assert meldungen[0] == "Körperschaft „Gemeinde Beispielhausen“ wurde angelegt."
    assert any("Gremien aus der Vorlage" in meldung for meldung in meldungen[1:])


def test_anlegen_regeln_wie_auf_der_seite(
    tenant: SessionTenant, fremd: SessionTenant, mitglied: SessionBody, verwaltung: Any
) -> None:
    doppelt = api(verwaltung, tenant, k.ANLEGEN, {"name": "Doppelt", "slug": "musterdorf"})
    regelverstoss(doppelt, "slug", "Diese Kurzkennung ist im Mandanten schon vergeben.")

    fremde = body_service.default_body(fremd)
    untergeschoben = api(verwaltung, tenant, k.ANLEGEN, {"name": "Untergeschoben", "parent": str(fremde.pk)})
    assert untergeschoben.status_code == 422, untergeschoben.content
    assert untergeschoben.json()["errors"][0]["pointer"] == "/parent"

    vorlage = api(verwaltung, tenant, k.ANLEGEN, {"name": "Ohne Vorlage", "template": "gibt_es_nicht"})
    assert vorlage.status_code == 422, vorlage.content
    assert vorlage.json()["errors"][0]["pointer"] == "/template"

    schluessel = api(verwaltung, tenant, k.ANLEGEN, {"name": "Falscher Schlüssel", "ags": "1234"})
    regelverstoss(schluessel, "ags", "2, 3, 5 oder 8 Ziffern.")
    assert not filtern(SessionBody.objects, name__in=["Doppelt", "Untergeschoben", "Ohne Vorlage"]).exists()


def test_doppelt_abgeschicktes_formular_legt_einmal_an(tenant: SessionTenant, verwaltung: Any) -> None:
    daten = {"name": "Gemeinde Einmal", "is_active": "on", FORM_FIELD: str(uuid.uuid4())}
    erste, _ = formular(verwaltung, url(tenant, "neu/"), daten)
    zweite, meldungen = formular(verwaltung, url(tenant, "neu/"), daten)

    assert (erste.status_code, zweite.status_code) == (302, 302)
    assert filtern(SessionBody.objects, tenant=tenant, name="Gemeinde Einmal").count() == 1
    assert meldungen == ["Körperschaft „Gemeinde Einmal“ wurde angelegt."]


# =============================================================================
# Ändern
# =============================================================================


def test_aendern_nur_die_genannten_felder(tenant: SessionTenant, mitglied: SessionBody, verwaltung: Any) -> None:
    antwort = api(verwaltung, tenant, k.AENDERN, {"body": str(mitglied.pk), "short_name": "MDF"})

    assert antwort.status_code == 201, antwort.content
    mitglied.refresh_from_db()
    assert (mitglied.name, mitglied.short_name, mitglied.slug) == ("Gemeinde Musterdorf", "MDF", "musterdorf")
    assert mitglied.parent is not None and mitglied.is_active


def test_aendern_ueber_die_seite(
    tenant: SessionTenant, standard: SessionBody, mitglied: SessionBody, verwaltung: Any
) -> None:
    daten = {"name": "Gemeinde Musterdorf", "short_name": "MD", "slug": "", "parent": str(standard.pk)}
    antwort, meldungen = formular(
        verwaltung, url(tenant, f"{mitglied.pk}/"), {**daten, "ags": "03451001", "is_active": "on"}
    )

    assert antwort.status_code == 302
    mitglied.refresh_from_db()
    # Geleerte Kurzkennung bleibt (Filteradressen gelten weiter)
    assert (mitglied.slug, mitglied.ags, mitglied.parent) == ("musterdorf", "03451001", standard)
    assert meldungen == ["Körperschaft „Gemeinde Musterdorf“ wurde gespeichert."]

    fehler, _ = formular(verwaltung, url(tenant, f"{standard.pk}/"), {"name": standard.name, "slug": standard.slug})
    assert fehler.status_code == 200
    assert "nicht deaktivieren" in fehler.content.decode()
    standard.refresh_from_db()
    assert standard.is_active


def test_aendern_regeln_wie_auf_der_seite(
    tenant: SessionTenant, standard: SessionBody, mitglied: SessionBody, verwaltung: Any
) -> None:
    aus = api(verwaltung, tenant, k.AENDERN, {"body": str(standard.pk), "is_active": False})
    regelverstoss(aus, "is_active", "Die Standardkörperschaft lässt sich nicht deaktivieren.")

    kreis = api(verwaltung, tenant, k.AENDERN, {"body": str(standard.pk), "parent": str(mitglied.pk)})
    regelverstoss(kreis, "parent", "Die Körperschaft stünde damit über sich selbst.")

    selbst = api(verwaltung, tenant, k.AENDERN, {"body": str(mitglied.pk), "parent": str(mitglied.pk)})
    assert selbst.status_code == 422, selbst.content

    standard.refresh_from_db()
    assert standard.is_active and standard.parent is None


def test_fremde_koerperschaft_ist_unbekannt(tenant: SessionTenant, fremd: SessionTenant, verwaltung: Any) -> None:
    fremde = body_service.default_body(fremd)
    for name, inhalt in (
        (k.AENDERN, {"body": str(fremde.pk), "name": "Gekapert"}),
        (k.STANDARD, {"body": str(fremde.pk)}),
    ):
        antwort = api(verwaltung, tenant, name, inhalt)
        assert antwort.status_code == 404, antwort.content
        assert antwort.json()["detail"] == k.UNBEKANNT
    fremde.refresh_from_db()
    assert fremde.name != "Gekapert" and fremde.is_default


# =============================================================================
# Standard festlegen
# =============================================================================


def test_standard_festlegen_auf_beiden_wegen(
    tenant: SessionTenant, standard: SessionBody, mitglied: SessionBody, verwaltung: Any
) -> None:
    SessionBody.objects.filter(pk=mitglied.pk).update(is_active=False)

    antwort = api(verwaltung, tenant, k.STANDARD, {"body": str(mitglied.pk)})

    assert antwort.status_code == 201, antwort.content
    mitglied.refresh_from_db()
    standard.refresh_from_db()
    # Die neue Standardkörperschaft ist aktiv, die bisherige verliert das Kennzeichen
    assert (mitglied.is_default, mitglied.is_active, standard.is_default) == (True, True, False)

    seite, meldungen = formular(verwaltung, url(tenant, f"{standard.pk}/standard/"))
    assert seite.status_code == 302
    standard.refresh_from_db()
    assert standard.is_default
    assert meldungen == ["„Samtgemeinde Muster“ ist jetzt die Standardkörperschaft."]


def test_ohne_recht_keine_aenderung_ueber_die_seite(tenant: SessionTenant, mitglied: SessionBody) -> None:
    ohne, _ = konto(tenant, can_view_meetings=True)
    antwort, _ = formular(ohne, url(tenant, f"{mitglied.pk}/standard/"))
    assert antwort.status_code == 403
    mitglied.refresh_from_db()
    assert not mitglied.is_default
