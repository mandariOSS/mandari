# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Knöpfe ohne Recht ausblenden (Issue #951, Entscheidung 07.12.2026): ``apps.work.wege`` und ``{% weg_frei %}``.

Knöpfe und Links der Bausteine, deren Ziel-View die Person abweist, fehlen; mit Recht sind sie da. Die Views prüfen
die Rechte weiter selbst.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import reverse

from apps.common.tests.factories import MembershipFactory, OrganizationFactory, UserFactory
from apps.work.wege import ziel_erlaubt

pytestmark = pytest.mark.django_db


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def _anfrage(membership: Any, org: Any) -> SimpleNamespace:
    return SimpleNamespace(membership=membership, organization=org)


def test_ziel_mit_und_ohne_recht(org: Any, make_member: Any) -> None:
    lesen = make_member(org, ["tasks.view"], email="lesen@example.org")
    anlegen = make_member(org, ["tasks.view", "tasks.create"], email="anlegen@example.org")
    neu = _url("task_create", org)
    assert ziel_erlaubt(_anfrage(lesen, org), neu) is False
    assert ziel_erlaubt(_anfrage(anlegen, org), neu) is True
    # Parameter und Anker ändern nichts am Ziel
    assert ziel_erlaubt(_anfrage(lesen, org), f"{neu}?status=todo#oben") is False
    assert ziel_erlaubt(_anfrage(lesen, org), _url("tasks", org)) is True


def test_eines_von_mehreren_rechten_genuegt(org: Any, make_member: Any) -> None:
    from apps.work.e2e import dienste

    recht = sorted(dienste.RECHTE_GRUPPE)[0]
    mit = make_member(org, [recht], email="mit@example.org")
    ohne = make_member(org, ["dashboard.view"], email="ohne@example.org")
    ziel = _url("e2e_status", org)
    assert ziel_erlaubt(_anfrage(mit, org), ziel) is True
    assert ziel_erlaubt(_anfrage(ohne, org), ziel) is False


def test_gaeste_nur_freigegebene_views(org: Any) -> None:
    gast: Any = MembershipFactory(  # type: ignore[no-untyped-call]
        user=UserFactory(email="gast@example.org"),  # type: ignore[no-untyped-call]
        organization=org,
        is_guest=True,
    )
    assert ziel_erlaubt(_anfrage(gast, org), _url("tasks", org)) is False
    freigegeben = _url("document_comment", org, motion_id="00000000-0000-0000-0000-000000000000")
    assert ziel_erlaubt(_anfrage(gast, org), freigegeben) is True


def test_adressart_wird_je_organisation_einmal_aufgeloest(org: Any, make_member: Any) -> None:
    """Zeilen einer Liste unterscheiden sich nur in der Kennung; die Antwort hängt an Rolle und Organisation."""
    from uuid import uuid4

    from apps.work import wege

    lesen = make_member(org, ["tasks.view"], email="lesen@example.org")
    bearbeiten = make_member(org, ["tasks.view", "motions.view"], email="dok@example.org")
    andere = OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion")  # type: ignore[no-untyped-call]
    wege._aufgeloest.cache_clear()
    for _ in range(5):
        ziel = _url("document_editor", org, motion_id=uuid4())
        assert ziel_erlaubt(_anfrage(lesen, org), ziel) is False
        assert ziel_erlaubt(_anfrage(bearbeiten, org), ziel) is True
        assert ziel_erlaubt(_anfrage(lesen, org), _url("document_editor", andere, motion_id=uuid4())) is True
    assert wege._aufgeloest.cache_info().misses == 2


@pytest.mark.parametrize(
    "slug", ["fraktion-12345678-1234-1234-1234-123456789abc", "12345678-1234-1234-1234-123456789abc"]
)
def test_kurzname_der_organisation_mit_kennung(make_member: Any, slug: str) -> None:
    from uuid import uuid4

    org = OrganizationFactory(name="Fraktion mit Kennung", slug=slug)  # type: ignore[no-untyped-call]
    lesen = make_member(org, ["tasks.view"], email="lesen@example.org")
    assert ziel_erlaubt(_anfrage(lesen, org), _url("document_editor", org, motion_id=uuid4())) is False
    assert ziel_erlaubt(_anfrage(lesen, org), _url("task_create", org)) is False
    assert ziel_erlaubt(_anfrage(lesen, org), _url("tasks", org)) is True


@pytest.mark.parametrize(
    "adresse",
    ["", None, "#abschnitt", "https://example.org/work/x/tasks/new/", "mailto:info@example.org", "/hilfe/", "relativ/"],
)
def test_fremde_und_leere_ziele_bleiben(org: Any, make_member: Any, adresse: Any) -> None:
    lesen = make_member(org, ["tasks.view"], email="lesen@example.org")
    assert ziel_erlaubt(_anfrage(lesen, org), adresse) is True


def test_andere_organisation_und_ohne_mitgliedschaft(org: Any, make_member: Any) -> None:
    lesen = make_member(org, ["tasks.view"], email="lesen@example.org")
    andere = OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion")  # type: ignore[no-untyped-call]
    # Dort entscheidet die View (Zugriffsgrenze der Organisation), nicht die Rolle hier
    assert ziel_erlaubt(_anfrage(lesen, org), _url("task_create", andere)) is True
    assert ziel_erlaubt(SimpleNamespace(membership=None, organization=org), _url("task_create", org)) is True


def _zeichne(text: str, membership: Any, org: Any, **kontext: Any) -> str:
    anfrage = RequestFactory().get("/")
    anfrage.membership, anfrage.organization = membership, org  # type: ignore[attr-defined]
    return Template("{% load work_wege %}" + text).render(Context({"request": anfrage, **kontext}))


def test_tag_prueft_alle_ziele(org: Any, make_member: Any) -> None:
    lesen = make_member(org, ["tasks.view"], email="lesen@example.org")
    ziel = _url("task_create", org)
    vorlage = "{% weg_frei ziel as frei %}{{ frei }}"
    assert _zeichne(vorlage, lesen, org, ziel=ziel) == "False"
    assert _zeichne("{% weg_frei ziel immer=1 as frei %}{{ frei }}", lesen, org, ziel=ziel) == "True"
    # Mehrere Ziele: alle müssen erlaubt sein
    zwei = "{% weg_frei a b as frei %}{{ frei }}"
    assert _zeichne(zwei, lesen, org, a=_url("tasks", org), b=ziel) == "False"
    assert _zeichne(zwei, lesen, org, a=_url("tasks", org), b="") == "True"


def test_seite_ohne_recht_kein_knopf_mit_recht_knopf(org: Any, make_member: Any, client_for: Any) -> None:
    lesen = make_member(org, ["tasks.view"], email="lesen@example.org")
    anlegen = make_member(org, ["tasks.view", "tasks.create"], email="anlegen@example.org")
    ziel = f'href="{_url("task_create", org)}"'
    ohne = client_for(lesen.user).get(_url("tasks", org)).content.decode()
    mit = client_for(anlegen.user).get(_url("tasks", org)).content.decode()
    assert 'data-rahmen="neu"' in ohne and ziel not in ohne
    assert ziel in mit


def test_knopf_mit_bestaetigtem_post(org: Any, make_member: Any, client_for: Any) -> None:
    """``c-ui.button data-post`` (bestätigter POST): „Wiederherstellen“ im Papierkorb nur mit ``motions.edit``."""
    from django.utils import timezone

    from apps.work.motions.models import Motion

    lesen = make_member(org, ["motions.view"], email="lesen@example.org")
    bearbeiten = make_member(org, ["motions.view", "motions.edit"], email="bearbeiten@example.org")
    seiten = {}
    for mitglied in (lesen, bearbeiten):
        motion = Motion.objects.create(
            organization=org, author=mitglied, title="Alter Antrag", status="deleted", deleted_at=timezone.now()
        )
        seite = client_for(mitglied.user).get(_url("document_trash", org)).content.decode()
        ziel = f'data-post="{_url("document_restore", org, motion_id=motion.id)}"'
        seiten[mitglied.pk] = ("Alter Antrag" in seite, ziel in seite)
    assert seiten[lesen.pk] == (True, False)
    assert seiten[bearbeiten.pk] == (True, True)


def test_navigation_nur_bereiche_mit_recht(org: Any, make_member: Any) -> None:
    """Seitenleiste, Leiste unten und „Mehr“ zeigen nur Bereiche, deren Seite die Person öffnen darf."""
    from apps.work.rahmen import navigation

    aufgaben = make_member(org, ["dashboard.view", "tasks.view"], email="aufgaben@example.org")
    dokumente = make_member(org, ["dashboard.view", "tasks.view", "motions.view"], email="dok@example.org")
    ohne = navigation(org, aufgaben, "tasks")
    mit = navigation(org, dokumente, "tasks")
    schluessel = {b["key"] for b in ohne["bereiche"]}
    assert {"start", "aufgaben"} <= schluessel and "dokumente" not in schluessel
    assert "dokumente" not in {b["key"] for b in ohne["mehr"] + ohne["leiste_unten"]}
    assert "dokumente" in {b["key"] for b in mit["bereiche"]}
    assert ohne["start_url"] == mit["start_url"]
    # Brotkrumen auf Seiten ohne Recht bleiben Text; die Reiterleiste behält ihren Namen
    krume = next(k for k in navigation(org, aufgaben, "document_trash")["brotkrumen"] if k["label"] == "Dokumente")
    assert krume["url"] == "" and navigation(org, aufgaben, "document_trash")["reiter_label"] == "Dokumente"
    krume = next(k for k in navigation(org, dokumente, "document_trash")["brotkrumen"] if k["label"] == "Dokumente")
    assert krume["url"] == _url("documents", org)
