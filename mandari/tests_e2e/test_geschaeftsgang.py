# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geschäftsgang einer Anfrage im Browser (Issue #1769): Frist einstellen, Stellungnahme anfordern und abgeben, Zwischenstand
melden, antworten; dazu, was die Fraktion davon in mandari Work sieht.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import SessionAPIToken, SessionApplication, SessionOrganization, SessionTenant
from apps.work.motions import ris_submission
from apps.work.motions.models import Motion
from tests_e2e.conftest import ADMIN_PASSWORD, BrowserProblems

from .test_vertraulich import RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)


def _amt(tenant: SessionTenant, name: str, ueber: SessionOrganization | None = None) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name=name, organization_type="department", parent=ueber)


def test_anfrage_vom_eingang_bis_zur_antwort(
    page: Any,
    goto: Any,
    login: Any,
    session_user: tuple[Any, str],
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    tenant: SessionTenant = session_user[0].tenant
    dezernat = _amt(tenant, "Dezernat IV Planen und Bauen")
    tiefbau, kaemmerei = _amt(tenant, "Tiefbauamt", dezernat), _amt(tenant, "Kämmerei")
    ortsrat = SessionOrganization.objects.create(tenant=tenant, name="Ortsrat Nord", organization_type="local_council")
    leitung = _konto(tenant, "Hedy", "Lamarr", "view_applications", "process_applications", "manage_settings")
    kasse = _konto(tenant, "Emmy", "Noether", "view_applications")
    kasse.departments.add(kaemmerei)
    page.set_viewport_size(RECHNER)
    login(leitung.user.email, DEFAULT_PASSWORD)

    # Frist und Umfang der Rückmeldung
    goto(f"/session/{tenant.slug}/settings/antwortfristen/")
    formular = page.get_by_test_id("antwortfrist-festlegen")
    formular.get_by_label("Art").select_option(label="Anfrage")
    formular.get_by_label("Einreichendes Gremium").select_option("local_council")
    formular.get_by_role("spinbutton", name="Frist").fill("6")
    formular.get_by_label("Rechtsgrundlage").fill("§ 14 Abs. 2 Geschäftsordnung")
    formular.get_by_role("button", name="Speichern").click()
    expect(page.get_by_test_id("antwortfristen").get_by_text("6 Wochen")).to_be_visible()
    _bilder(page, screenshot, dark_mode, axe, "antraege-einstellungen")

    anfrage = SessionApplication.objects.create(
        tenant=tenant,
        title="Beleuchtung am Radweg entlang der Ems",
        application_type="inquiry",
        justification="Zwischen Schleuse und Sportplatz ist der Weg ab dem Nachmittag dunkel.",
        resolution_proposal="Wann wird der Radweg beleuchtet?",
        submitter_name="Ortsrat Nord",
        submitter_email="ortsrat@example.org",
    )

    # Federführung und einreichendes Gremium: Daraus folgt die Frist
    goto(f"/session/{tenant.slug}/applications/{anfrage.pk}/")
    page.get_by_role("link", name="Federführendes Amt festlegen").click()
    _bilder(page, screenshot, dark_mode, axe, "antrag-zustaendigkeit")
    page.get_by_label("Einreichendes Gremium").select_option(label="Ortsrat Nord")
    page.get_by_label("Federführendes Amt").select_option(value=str(tiefbau.pk))
    page.get_by_test_id("antrag-bearbeiten").get_by_role("button", name="Speichern").click()
    bearbeitung = page.get_by_test_id("antrag-bearbeitung")
    expect(bearbeitung.get_by_text("Tiefbauamt (Dezernat IV Planen und Bauen)")).to_be_visible()
    expect(bearbeitung.get_by_test_id("antwortfrist")).to_contain_text("6 Wochen nach § 14 Abs. 2 Geschäftsordnung")
    assert ortsrat.originated_applications.count() == 1

    # Stellungnahme anfordern
    bearbeitung.get_by_role("button", name="Stellungnahme anfordern").click()
    page.get_by_role("checkbox", name="Kämmerei").check()
    page.get_by_label("Frage (intern)").fill("Sind Mittel aus dem Radwegeprogramm frei?")
    screenshot("antrag-anfordern")
    page.get_by_role("button", name="Anfordern", exact=True).click()
    expect(page.get_by_test_id("liegt-bei")).to_have_text("Kämmerei")

    # Zwischenstand
    page.get_by_role("button", name="Zwischenstand melden").click()
    page.get_by_label("Was wird gerade geklärt?").fill("Die Leuchten sind ausgewählt, die Finanzierung wird geprüft.")
    page.get_by_label("Wartet auf").select_option(label="Haushalt und Finanzierung")
    page.get_by_label("Antwort voraussichtlich am").fill((timezone.localdate() + timedelta(days=21)).isoformat())
    page.get_by_role("button", name="Melden", exact=True).click()
    expect(page.get_by_test_id("zwischenstand")).to_contain_text("die Finanzierung wird geprüft")
    _bilder(page, screenshot, dark_mode, axe, "antrag-bearbeitung")

    # Die Kämmerei findet die Anfrage bei sich und nimmt Stellung
    page.context.clear_cookies()
    login(kasse.user.email, DEFAULT_PASSWORD)
    goto(f"/session/{tenant.slug}/applications/mine/")
    expect(page.get_by_text("Beleuchtung am Radweg entlang der Ems").first).to_be_visible()
    _bilder(page, screenshot, dark_mode, axe, "antraege-meine-aemter")
    page.get_by_role("link", name="Beleuchtung am Radweg entlang der Ems").first.click()
    page.get_by_role("button", name="Stellung nehmen").click()
    page.get_by_label("Stellungnahme (intern)").fill("Haushaltsrest aus 2026 reicht.")
    page.get_by_label("Ergebnis für die Einreichenden").fill("Die Mittel stehen bereit.")
    screenshot("antrag-stellung-nehmen")
    page.get_by_role("button", name="Stellungnahme abgeben").click()
    expect(page.get_by_test_id("stationen").get_by_text("Die Mittel stehen bereit.")).to_be_visible()

    # Antwort
    page.context.clear_cookies()
    login(leitung.user.email, DEFAULT_PASSWORD)
    goto(f"/session/{tenant.slug}/applications/{anfrage.pk}/")
    page.get_by_role("button", name="Antwort erteilen").click()
    page.get_by_label("Antwort", exact=True).fill("Die Beleuchtung wird im Herbst 2027 gebaut.")
    screenshot("antrag-antworten")
    page.get_by_role("button", name="Antwort speichern").click()
    expect(page.get_by_test_id("antwort")).to_contain_text("im Herbst 2027")
    _bilder(page, screenshot, dark_mode, axe, "antrag-beantwortet")
    anfrage.refresh_from_db()
    assert anfrage.status == "answered"
    problems.assert_clean("Geschäftsgang")


def test_fraktion_sieht_bearbeitung_und_antwort(
    page: Any,
    goto: Any,
    login: Any,
    session_user: tuple[Any, str],
    admin: Any,
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    from apps.session.models import SessionApplicationProgress, SessionApplicationStation

    tenant: SessionTenant = session_user[0].tenant
    mitglied = admin
    organisation = mitglied.organization
    _token, roh = SessionAPIToken.create_token(tenant, "Fraktion", can_submit_applications=True)
    ris_submission.connect_with_token(organisation, roh, mitglied)
    dokument = Motion.objects.create(
        organization=organisation,
        author=mitglied,
        title="Beleuchtung am Radweg entlang der Ems",
        visibility="organization",
        status="approved",
    )
    cast(Any, dokument).set_content_encrypted(
        "<h2>Beschlussvorschlag</h2><p>Wann wird der Radweg beleuchtet?</p><h2>Begründung</h2><p>Der Weg ist dunkel.</p>"
    )
    dokument.save()
    anfrage = cast(
        SessionApplication, ris_submission.submit_motion(dokument, mitglied, ris_submission.build_prefill(dokument))
    )
    jetzt, heute = timezone.now(), timezone.localdate()
    tiefbau, kaemmerei, recht = (_amt(tenant, name) for name in ("Tiefbauamt", "Kämmerei", "Rechtsamt"))
    anfrage.status, anfrage.lead_department, anfrage.lead_assigned_at = "in_review", tiefbau, jetzt
    anfrage.response_due, anfrage.expected_on = heute + timedelta(days=30), heute + timedelta(days=21)
    anfrage.save()
    SessionApplicationStation.objects.create(
        application=anfrage,
        department=kaemmerei,
        status="given",
        started_at=jetzt,
        completed_at=jetzt,
        opinion="Haushaltsrest reicht.",
        result="Die Mittel stehen bereit.",
    )
    SessionApplicationStation.objects.create(application=anfrage, department=recht, order=2, started_at=jetzt)
    SessionApplicationProgress.objects.create(
        application=anfrage,
        department=tiefbau,
        message="Die Leuchten sind ausgewählt. Offen ist, ob der Artenschutz Auflagen macht.",
        waiting_reason="legal",
    )

    page.set_viewport_size(RECHNER)
    login(mitglied.user.email, ADMIN_PASSWORD)
    adresse = f"/work/{organisation.slug}/documents/{dokument.pk}/submit-ris/"
    goto(adresse)
    stand = page.get_by_test_id("bearbeitung-verwaltung")
    expect(stand.get_by_test_id("liegt-bei")).to_have_text("Rechtsamt")
    expect(stand.get_by_text("Die Mittel stehen bereit.")).to_be_visible()
    expect(page.get_by_text("Haushaltsrest reicht.")).to_have_count(0)
    _bilder(page, screenshot, dark_mode, axe, "work-bearbeitung-verwaltung")

    anfrage.status, anfrage.answer_text = "answered", "Die Beleuchtung wird im Herbst 2027 gebaut."
    anfrage.save()
    goto(adresse)
    expect(page.get_by_test_id("antwort-verwaltung")).to_contain_text("im Herbst 2027")
    _bilder(page, screenshot, dark_mode, axe, "work-antwort-verwaltung")
    problems.assert_clean("Rückmeldung in Work")
