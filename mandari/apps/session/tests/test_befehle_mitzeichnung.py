# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitzeichnung als Befehle (Issue #1589, ``apps/session/befehle/mitzeichnung.py``).

Mitzeichnen und Zurückweisen einer Station, Mitzeichnungsregeln und Amts-Zuordnungen über beide Wege: die
Oberfläche (Arbeitsvorrat, Einstellungen) und die gemeinsame Schnittstelle. Dazu die Ablehnungen (Recht fehlt,
fremder Mandant, Vertrag) und die fachlichen Regeln (Amt, Reihenfolge, Kommentar, keine selbst verschaffte
Zuständigkeit). Vertretung und Vier-Augen-Prinzip prüft ``test_vier_augen_vertretung.py`` über dieselben Befehle.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from django.core import mail
from django.core.cache import cache

from apps.common.feldverschluesselung import pks_wo
from apps.session.befehle import mitzeichnung as mz
from apps.session.models import (
    SessionAuditLog,
    SessionCosignature,
    SessionCosignatureRule,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from hub.commands.problems import CONTRACT_VIOLATED

from .befehle_hilfen import api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (mz.MITZEICHNEN, mz.mitzeichnen),
    (mz.ZURUECKWEISEN, mz.zurueckweisen),
    (mz.REGEL_ANLEGEN, mz.regel_anlegen),
    (mz.REGEL_LOESCHEN, mz.regel_loeschen),
    (mz.AMT_ZUORDNEN, mz.amt_zuordnen),
    (mz.AMT_ENTFERNEN, mz.amt_entfernen),
]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@dataclass
class Welt:
    tenant: SessionTenant
    fremd: SessionTenant
    kaemmerei: SessionOrganization
    bauamt: SessionOrganization
    paper: SessionPaper
    erste: SessionCosignature
    zweite: SessionCosignature
    kaemmerin: Any
    sachbearbeitung: Any

    def url(self, pfad: str) -> str:
        return f"/session/{self.tenant.slug}{pfad}"


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    kaemmerei = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
    bauamt = SessionOrganization.objects.create(tenant=tenant, name="Bauamt", organization_type="department")
    sachbearbeitung = konto(tenant, can_edit_papers=True)
    paper = SessionPaper.objects.create(
        tenant=tenant, name="Radweg", status="review", has_financial_impact=True, created_by=sachbearbeitung[1]
    )
    erste = SessionCosignature.objects.create(paper=paper, department=kaemmerei, order=1)
    zweite = SessionCosignature.objects.create(paper=paper, department=bauamt, order=2)
    kaemmerin = konto(tenant, can_view_papers=True)
    kaemmerin[1].departments.add(kaemmerei)
    return Welt(tenant, fremd, kaemmerei, bauamt, paper, erste, zweite, kaemmerin, sachbearbeitung)


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(welt: Welt, name: str) -> None:
    pruefe_ablehnungen(welt.tenant, welt.fremd, name, is_admin=True)


# =============================================================================
# Mitzeichnen und Zurückweisen
# =============================================================================


def test_mitzeichnen_ueber_beide_wege(welt: Welt) -> None:
    antwort, meldungen = formular(welt.kaemmerin[0], welt.url(f"/cosignatures/{welt.erste.pk}/sign/"))
    assert antwort["Location"] == welt.url(f"/papers/{welt.paper.pk}/")
    welt.erste.refresh_from_db()
    assert (welt.erste.status, welt.erste.decided_by_id) == ("signed", welt.kaemmerin[1].pk)
    assert meldungen == [f"Mitzeichnung Kämmerei für {welt.paper.display_reference} erteilt."]
    eintrag = SessionAuditLog.objects.get(object_id=welt.paper.pk, action="cosign")
    assert (eintrag.changes["mitzeichnung"], eintrag.changes["weg"]) == ("Kämmerei", "oberflaeche")

    bauamt, person = konto(welt.tenant, can_view_papers=True)
    person.departments.add(welt.bauamt)
    antwort = api(bauamt, welt.tenant, mz.MITZEICHNEN, {"cosignature": str(welt.zweite.pk), "comment": "Passt."})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"status": "signed", "paper": str(welt.paper.pk)}
    welt.zweite.refresh_from_db()
    assert welt.zweite.comment == "Passt."


def test_zurueckweisen_ueber_beide_wege(welt: Welt, django_capture_on_commit_callbacks: Any) -> None:
    _, meldungen = formular(welt.kaemmerin[0], welt.url(f"/cosignatures/{welt.erste.pk}/reject/"), {"comment": " "})
    assert meldungen == [mz.KOMMENTAR_FEHLT]

    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        antwort = api(
            welt.kaemmerin[0], welt.tenant, mz.ZURUECKWEISEN, {"cosignature": str(welt.erste.pk), "comment": "Kosten?"}
        )
    assert antwort.status_code == 201, antwort.content
    welt.paper.refresh_from_db()
    assert welt.paper.status == "draft"
    assert [nachricht.to for nachricht in mail.outbox] == [[welt.sachbearbeitung[0].email]]

    # Danach ist die Vorlage nicht mehr in Prüfung
    _, meldungen = formular(welt.kaemmerin[0], welt.url(f"/cosignatures/{welt.erste.pk}/reject/"), {"comment": "x"})
    assert meldungen == [mz.NICHT_IN_PRUEFUNG]


def test_reihenfolge_und_zustaendigkeit(welt: Welt) -> None:
    bauamt, person = konto(welt.tenant, can_view_papers=True)
    person.departments.add(welt.bauamt)
    antwort = api(bauamt, welt.tenant, mz.MITZEICHNEN, {"cosignature": str(welt.zweite.pk)})
    assert antwort.status_code == 409 and antwort.json()["detail"] == mz.NICHT_DRAN

    antwort = api(bauamt, welt.tenant, mz.MITZEICHNEN, {"cosignature": str(welt.erste.pk)})
    assert antwort.status_code == 403
    assert antwort.json()["detail"] == "Sie sind dem Amt „Kämmerei“ nicht zugeordnet."


def test_station_einer_noe_vorlage_oder_eines_anderen_mandanten(welt: Welt) -> None:
    SessionPaper.objects.filter(pk=welt.paper.pk).update(is_public=False)
    antwort = api(welt.kaemmerin[0], welt.tenant, mz.MITZEICHNEN, {"cosignature": str(welt.erste.pk)})
    assert antwort.status_code == 404 and antwort.json()["detail"] == mz.UNBEKANNT

    fremdes_amt = SessionOrganization.objects.create(tenant=welt.fremd, name="Amt", organization_type="department")
    fremde = SessionCosignature.objects.create(
        paper=SessionPaper.objects.create(tenant=welt.fremd, name="Fremd", status="review"),
        department=fremdes_amt,
        order=1,
    )
    admin, _ = konto(welt.tenant, is_admin=True)
    antwort = api(admin, welt.tenant, mz.MITZEICHNEN, {"cosignature": str(fremde.pk)})
    assert antwort.status_code == 404


# =============================================================================
# Regeln und Amts-Zuordnungen
# =============================================================================


def test_regel_anlegen_und_loeschen_ueber_beide_wege(welt: Welt) -> None:
    verwaltung, _ = konto(welt.tenant, can_manage_settings=True)
    antwort, meldungen = formular(
        verwaltung,
        welt.url("/settings/cosign/rule/"),
        {"department": str(welt.kaemmerei.pk), "paper_type": "proposal", "order": "5", "only_financial": "1"},
    )
    assert antwort["Location"] == welt.url("/settings/cosign/")
    assert meldungen == ["Mitzeichnungsregel für Kämmerei angelegt."]
    regel = SessionCosignatureRule.objects.get(tenant=welt.tenant)
    assert (regel.paper_type, regel.order, regel.only_financial) == ("proposal", 5, True)

    antwort = api(verwaltung, welt.tenant, mz.REGEL_LOESCHEN, {"rule": str(regel.pk)})
    assert antwort.status_code == 201
    assert not SessionCosignatureRule.objects.exists()
    assert SessionAuditLog.objects.filter(object_id=regel.pk, action="delete").exists()

    antwort = api(verwaltung, welt.tenant, mz.REGEL_ANLEGEN, {"department": str(welt.bauamt.pk)})
    assert antwort.status_code == 201, antwort.content
    regel = SessionCosignatureRule.objects.get(pk=antwort.json()["aggregate_id"])
    _, meldungen = formular(
        verwaltung, welt.url("/settings/cosign/rule/"), {"action": "delete", "rule_id": str(regel.pk)}
    )
    assert meldungen == ["Mitzeichnungsregel gelöscht."]
    _, meldungen = formular(verwaltung, welt.url("/settings/cosign/rule/"), {"action": "delete", "rule_id": "kaputt"})
    assert meldungen == [mz.REGEL_UNBEKANNT]


def test_regel_mit_amt_eines_anderen_mandanten(welt: Welt) -> None:
    verwaltung, _ = konto(welt.tenant, can_manage_settings=True)
    fremdes_amt = SessionOrganization.objects.create(tenant=welt.fremd, name="Amt", organization_type="department")
    antwort = api(verwaltung, welt.tenant, mz.REGEL_ANLEGEN, {"department": str(fremdes_amt.pk)})
    assert antwort.status_code == 422 and antwort.json()["detail"] == mz.AMT_FEHLT
    _, meldungen = formular(verwaltung, welt.url("/settings/cosign/rule/"), {"department": ""})
    assert meldungen == [mz.AMT_FEHLT]


def test_regel_nur_mit_bekannter_vorlagenart(welt: Welt) -> None:
    """Die Regel speichert einen Schlüssel der festen Vorlagenarten, keinen freien Text (#1695): Der Vertrag des
    Befehls lässt nur diese zu, das Modell hat dieselben Auswahlwerte (``VORLAGENARTEN``)."""
    verwaltung, _ = konto(welt.tenant, can_manage_settings=True)
    inhalt = {"department": str(welt.bauamt.pk), "paper_type": "Personalsache Meier"}
    antwort = api(verwaltung, welt.tenant, mz.REGEL_ANLEGEN, inhalt)
    assert antwort.status_code == 422 and antwort.json()["detail"] == CONTRACT_VIOLATED
    assert not SessionCosignatureRule.objects.exists()

    antwort = api(verwaltung, welt.tenant, mz.REGEL_ANLEGEN, {**inhalt, "paper_type": "motion"})
    assert antwort.status_code == 201, antwort.content
    regel = SessionCosignatureRule.objects.get(pk=antwort.json()["aggregate_id"])
    assert (regel.paper_type, regel.get_paper_type_label()) == ("motion", "Antrag")


def test_amt_zuordnen_und_entfernen_ueber_beide_wege(welt: Welt) -> None:
    benutzerverwaltung, _ = konto(welt.tenant, can_manage_users=True)
    person = welt.sachbearbeitung[1]
    _, meldungen = formular(
        benutzerverwaltung,
        welt.url("/settings/cosign/assignment/"),
        {"session_user": str(person.pk), "department": str(welt.bauamt.pk)},
    )
    assert meldungen == [f"{person.user.email} wurde dem Amt „Bauamt“ zugeordnet."]
    assert person.departments.filter(pk=welt.bauamt.pk).exists()

    inhalt = {"session_user": str(person.pk), "department": str(welt.bauamt.pk)}
    antwort = api(benutzerverwaltung, welt.tenant, mz.AMT_ENTFERNEN, inhalt)
    assert antwort.status_code == 201
    assert not person.departments.filter(pk=welt.bauamt.pk).exists()
    eintraege = SessionAuditLog.objects.filter(
        pk__in=pks_wo(
            SessionAuditLog.objects.filter(object_id=person.pk), "changes", lambda w: (w or {}).get("amt") == ("Bauamt")
        )
    )
    assert sorted(eintrag.changes["zuordnung"] for eintrag in eintraege) == ["entfernt", "zugeordnet"]


def test_keine_selbst_verschaffte_zustaendigkeit(welt: Welt) -> None:
    benutzerverwaltung, ich = konto(welt.tenant, can_manage_users=True)
    inhalt = {"session_user": str(ich.pk), "department": str(welt.kaemmerei.pk)}
    antwort = api(benutzerverwaltung, welt.tenant, mz.AMT_ZUORDNEN, inhalt)
    assert antwort.status_code == 403 and antwort.json()["detail"] == mz.SELBST_ZUORDNEN
    _, meldungen = formular(benutzerverwaltung, welt.url("/settings/cosign/assignment/"), {"session_user": "x"})
    assert meldungen == [mz.AUSWAHL_FEHLT]
