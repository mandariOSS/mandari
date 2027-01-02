# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle der Website-Verbindung (Issue #1961): ``work.website.connect``, ``.check`` und ``.disconnect``.

Verbinden prüft Domain und Schlüssel bei der Website (``GET /me``) und speichert den Schlüssel verschlüsselt; die
Quittung nennt ihn nie. Verbinden und Trennen nur mit „Website-Verbindung verwalten“ und nur die Person selbst.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.work.befehle import ausfuehren_fuer
from apps.work.befehle import website as befehle
from apps.work.faction.models import FactionAuditLog
from apps.work.tests.befehlshilfen import mit_token
from apps.work.website import dienste
from apps.work.website.models import Website

from . import fake

pytestmark = pytest.mark.django_db


def _verbinden(person: Any, org: Any, **inhalt: Any) -> Any:
    return ausfuehren_fuer(
        person.user, org, befehle.VERBINDEN, {"address": fake.DOMAIN, "key": fake.SCHLUESSEL, **inhalt}
    )


def test_verbinden_speichert_angaben_und_verschluesselten_schluessel(
    org: Any, admin: Any, seite: fake.FakeWebsite
) -> None:
    ergebnis = _verbinden(admin, org)
    assert ergebnis.ok, ergebnis.meldung
    website = Website.objects.get(pk=ergebnis.quittung.reference)
    assert (website.domain, website.api_url, website.mcp_url) == (fake.DOMAIN, fake.API, fake.MCP)
    assert website.name == "Fraktion Beispiel"
    assert website.get_key() == fake.SCHLUESSEL
    assert fake.SCHLUESSEL.encode() not in bytes(website.key_encrypted or b"")
    assert website.stufen()["posts"] == "publish"
    assert website.sprachen == ["de", "en"]
    assert website.connected_by == admin
    assert fake.SCHLUESSEL not in str(ergebnis.quittung.to_dict())
    eintrag = FactionAuditLog.objects.get(organization=org, object_id=website.pk)
    assert fake.SCHLUESSEL not in str(eintrag.changes) and fake.DOMAIN not in eintrag.object_repr


def test_dieselbe_domain_ersetzt_den_schluessel(org: Any, admin: Any, seite: fake.FakeWebsite) -> None:
    erste = _verbinden(admin, org)
    seite.schluessel = "vapi_ZweiterSchluessel0123456789abcd"
    zweite = _verbinden(admin, org, address=f"https://{fake.DOMAIN}/", key=seite.schluessel)
    assert zweite.ok, zweite.meldung
    assert zweite.quittung.reference == erste.quittung.reference
    assert Website.objects.filter(organization=org).count() == 1
    assert Website.objects.get().get_key() == seite.schluessel


def test_schluesselwechsel_ohne_adresse_nutzt_gespeicherte_schnittstelle(
    org: Any, admin: Any, seite: fake.FakeWebsite, monkeypatch: pytest.MonkeyPatch
) -> None:
    website = Website.objects.get(pk=_verbinden(admin, org).quittung.reference)
    website.api_url = f"https://{fake.DOMAIN}/eigene/api"
    website.save()
    gesehen: list[str] = []

    def verbinden(organization: Any, membership: Any, adresse: str, schluessel: str, *, website: Any) -> Any:
        gesehen.append(adresse)
        return website

    monkeypatch.setattr(dienste, "verbinden", verbinden)
    ergebnis = ausfuehren_fuer(
        admin.user, org, befehle.VERBINDEN, {"website": str(website.pk), "key": seite.schluessel}
    )
    assert ergebnis.ok, ergebnis.meldung
    assert gesehen == [f"https://{fake.DOMAIN}/eigene/api"]


@pytest.mark.parametrize(
    ("inhalt", "feld"),
    [
        ({"address": "http://fraktion.example"}, "address"),
        ({"address": "dienst.intern.example"}, "address"),
        ({"key": "vapi_FalscherSchluessel0123456789"}, "key"),
        ({"key": "kurz"}, "key"),
    ],
)
def test_fehler_am_feld(org: Any, admin: Any, seite: fake.FakeWebsite, inhalt: dict[str, str], feld: str) -> None:
    ergebnis = _verbinden(admin, org, **inhalt)
    assert not ergebnis.ok
    assert feld in ergebnis.feldfehler
    assert not Website.objects.exists()


def test_schluessel_einer_anderen_website(org: Any, admin: Any, seite: fake.FakeWebsite) -> None:
    eigene = seite.me
    seite.me = lambda: {**eigene(), "site": {"name": "Andere", "domain": "andere.example"}}  # type: ignore[method-assign]
    ergebnis = _verbinden(admin, org)
    assert not ergebnis.ok
    assert ergebnis.feldfehler["key"] == ["Der Schlüssel gehört zu einer anderen Website als der angegebenen Domain."]


def test_nicht_erreichbar_ist_503(org: Any, admin: Any, seite: fake.FakeWebsite) -> None:
    seite.ausfall = True
    ergebnis = _verbinden(admin, org)
    assert not ergebnis.ok and ergebnis.problem.status == 503


def test_ohne_recht_kein_befehl(org: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    ergebnis = _verbinden(personal, org)
    assert not ergebnis.ok and ergebnis.problem.status == 403
    assert not Website.objects.exists()


def test_nicht_ueber_ein_access_token(org: Any, admin: Any, seite: fake.FakeWebsite) -> None:
    antwort, _client = mit_token(admin.user, org, befehle.VERBINDEN, {"address": fake.DOMAIN, "key": fake.SCHLUESSEL})
    assert antwort.status_code == 403, antwort.content
    assert antwort.json()["detail"] == befehle.NUR_PERSON
    assert not Website.objects.exists()


def test_pruefen_erneuert_stufen(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    seite.stufen["posts"] = "draft"
    ergebnis = ausfuehren_fuer(personal.user, org, befehle.PRUEFEN, {"website": str(website.pk)})
    assert ergebnis.ok, ergebnis.meldung
    website.refresh_from_db()
    assert website.stufen()["posts"] == "draft"
    assert website.checked_at is not None


def test_pruefen_mit_widerrufenem_schluessel(org: Any, website: Any, personal: Any, seite: fake.FakeWebsite) -> None:
    seite.schluessel = "vapi_Neu0123456789abcdefghijk"
    ergebnis = ausfuehren_fuer(personal.user, org, befehle.PRUEFEN, {"website": str(website.pk)})
    assert not ergebnis.ok
    assert ergebnis.meldung == "Die Website hat den Schlüssel abgelehnt (unbekannt, widerrufen oder abgelaufen)."


def test_trennen(org: Any, website: Any, admin: Any) -> None:
    ergebnis = ausfuehren_fuer(admin.user, org, befehle.TRENNEN, {"website": str(website.pk)})
    assert ergebnis.ok, ergebnis.meldung
    assert ergebnis.quittung is not None and ergebnis.quittung.reference == str(website.pk)
    assert not Website.objects.exists()


def test_fremde_organisation(org: Any, website: Any, make_member: Any) -> None:
    from apps.common.tests import factories

    andere = factories.OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion")  # type: ignore[no-untyped-call]
    fremd = make_member(andere, is_admin=True)
    ergebnis = ausfuehren_fuer(fremd.user, andere, befehle.TRENNEN, {"website": str(website.pk)})
    assert not ergebnis.ok and ergebnis.problem is not None and ergebnis.problem.status in (404, 422)
    assert Website.objects.filter(organization=org).exists()
