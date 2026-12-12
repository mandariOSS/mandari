# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nummernkreise als Befehle (Issue #1589, ``apps/session/befehle/nummernkreise.py``).

Bezeichnung, Kreis anlegen und ändern, Voreinstellung übernehmen und weiterzählen über beide Wege: die
Einstellungsseite und die gemeinsame Schnittstelle. Dazu die Ablehnungen (Recht fehlt, fremder Mandant, Vertrag) und
die fachlichen Regeln (Muster, vergebene Nummern, nur aufwärts). Die Vergabe selbst prüft ``test_numbering.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache

from apps.common.feldverschluesselung import filtern, pks_wo
from apps.session.befehle import nummernkreise as nk
from apps.session.models import SessionAuditLog, SessionNumberCounter, SessionNumberRange, SessionTenant
from apps.session.services import numbering_service

from .befehle_hilfen import api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (nk.BEZEICHNUNG, nk.bezeichnung),
    (nk.KREIS_ANLEGEN, nk.kreis_anlegen),
    (nk.KREIS_AENDERN, nk.kreis_aendern),
    (nk.VORLAGE_UEBERNEHMEN, nk.vorlage_uebernehmen),
    (nk.WEITERZAEHLEN, nk.weiterzaehlen),
]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> Any:
    return konto(tenant, can_manage_settings=True)[0]


def speichern(user: Any, tenant: SessionTenant, **daten: Any) -> list[str]:
    antwort, meldungen = formular(user, f"/session/{tenant.slug}/settings/numbering/save/", daten)
    assert antwort["Location"] == f"/session/{tenant.slug}/settings/numbering/"
    return meldungen


def kreis(tenant: SessionTenant, **felder: Any) -> SessionNumberRange:
    werte = {"name": "Drucksachen", "pattern": "{jj}-{lfd:4}", "reset": "yearly", **felder}
    return SessionNumberRange.objects.create(tenant=tenant, **werte)


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(tenant: SessionTenant, fremd: SessionTenant, name: str) -> None:
    pruefe_ablehnungen(tenant, fremd, name, is_admin=True)


def test_bezeichnung_ueber_beide_wege(tenant: SessionTenant, verwaltung: Any) -> None:
    assert speichern(verwaltung, tenant, action="label", reference_label=" Drucksache ") == [
        "Bezeichnung gespeichert: Drucksache."
    ]
    tenant.refresh_from_db()
    assert tenant.reference_label == "Drucksache"
    assert speichern(verwaltung, tenant, action="label", reference_label="  ") == [nk.BEZEICHNUNG_FEHLT]

    antwort = api(verwaltung, tenant, nk.BEZEICHNUNG, {"reference_label": "Vorlage"})
    assert antwort.status_code == 201
    tenant.refresh_from_db()
    assert tenant.reference_label == "Vorlage"
    assert (
        SessionAuditLog.objects.filter(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(tenant=tenant),
                "changes",
                lambda w: isinstance(w, dict) and ("reference_label") in w,
            )
        ).count()
        == 2
    )


def test_kreis_anlegen_und_aendern_ueber_beide_wege(tenant: SessionTenant, verwaltung: Any) -> None:
    meldungen = speichern(
        verwaltung,
        tenant,
        action="range",
        name="Mitteilungen",
        pattern="M/{jahr}/{lfd:3}",
        reset="yearly",
        paper_types=["report", "unbekannt"],
        is_active="on",
    )
    rng = filtern(SessionNumberRange.objects, tenant=tenant, name="Mitteilungen").get()
    assert meldungen == [f"Nummernkreis „Mitteilungen“ gespeichert – nächste Nummer {numbering_service.preview(rng)}."]
    assert (rng.paper_types, rng.is_active, rng.sub_pattern) == (["report"], True, "{parent}.{sub}")

    antwort = api(verwaltung, tenant, nk.KREIS_AENDERN, {"range": str(rng.pk), "assign_on": "release"})
    assert antwort.status_code == 201, antwort.content
    rng.refresh_from_db()
    assert (rng.assign_on, rng.pattern, rng.name) == ("release", "M/{jahr}/{lfd:3}", "Mitteilungen")

    antwort = api(verwaltung, tenant, nk.KREIS_ANLEGEN, {"name": "Anträge", "pattern": "A-{lfd}", "reset": "never"})
    assert antwort.status_code == 201, antwort.content
    assert SessionNumberRange.objects.get(pk=antwort.json()["aggregate_id"]).name == "Anträge"


def test_regeln_der_kreise(tenant: SessionTenant, fremd: SessionTenant, verwaltung: Any) -> None:
    antwort = api(verwaltung, tenant, nk.KREIS_ANLEGEN, {"name": "X", "pattern": "{jahr}", "reset": "yearly"})
    assert antwort.status_code == 422 and antwort.json()["type"].endswith("/unzulaessig")
    assert "{lfd}" in antwort.json()["detail"]
    assert speichern(verwaltung, tenant, action="range", pattern="{lfd}", reset="kaputt") == [nk.ZAEHLER_UNGUELTIG]

    rng = kreis(tenant)
    SessionNumberCounter.objects.create(number_range=rng, scope="2026", value=12)
    antwort = api(verwaltung, tenant, nk.KREIS_AENDERN, {"range": str(rng.pk), "pattern": "{jahr}-{lfd:5}"})
    assert antwort.status_code == 409 and antwort.json()["detail"] == nk.SCHON_VERGEBEN

    fremder = kreis(fremd)
    antwort = api(verwaltung, tenant, nk.KREIS_AENDERN, {"range": str(fremder.pk), "is_active": False})
    assert antwort.status_code == 404
    fremder.refresh_from_db()
    assert fremder.is_active is True


def test_voreinstellung_ueber_beide_wege(tenant: SessionTenant, verwaltung: Any) -> None:
    schluessel = next(iter(numbering_service.PRESETS))
    assert speichern(verwaltung, tenant, action="preset", preset=schluessel) == [
        f"Preset „{numbering_service.PRESETS[schluessel].label}“ übernommen."
    ]
    assert speichern(verwaltung, tenant, action="preset", preset="gibt_es_nicht") == [nk.PRESET_UNBEKANNT]
    antwort = api(verwaltung, tenant, nk.VORLAGE_UEBERNEHMEN, {"preset": "gemeinde"})
    assert antwort.status_code == 201
    tenant.refresh_from_db()
    assert tenant.reference_label == numbering_service.PRESETS["gemeinde"].reference_label


def test_weiterzaehlen_ueber_beide_wege(tenant: SessionTenant, verwaltung: Any) -> None:
    rng = kreis(tenant)
    meldungen = speichern(verwaltung, tenant, action="next", range_id=str(rng.pk), next_number="2615")
    assert meldungen == [f"Nächste Nummer im Kreis „Drucksachen“: {numbering_service.preview(rng)}."]
    assert "2615" in numbering_service.preview(rng)
    assert speichern(verwaltung, tenant, action="next", range_id=str(rng.pk), next_number="x") == [nk.GANZE_ZAHL]

    antwort = api(verwaltung, tenant, nk.WEITERZAEHLEN, {"range": str(rng.pk), "next_number": 100})
    assert antwort.status_code == 422
    assert (
        antwort.json()["detail"] == "Bis 2614 ist bereits vergeben – die nächste Nummer kann nur höher gesetzt werden."
    )
    antwort = api(verwaltung, tenant, nk.WEITERZAEHLEN, {"range": str(rng.pk), "next_number": 3000})
    assert antwort.status_code == 201
    assert "3000" in numbering_service.preview(rng)
