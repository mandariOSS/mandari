# SPDX-License-Identifier: AGPL-3.0-or-later
"""Anwesenheits- und Unterschriftenliste einer Sitzung als PDF (Issue #1902)."""

from __future__ import annotations

from datetime import time

import pytest
from django.urls import reverse

from apps.session.models import SessionAttendance, SessionOrganizationMembership, SessionTenant
from apps.session.services import anwesenheitsliste

from ._niederschrift import Welt, client, pdf_text, person, welt
from .befehle_hilfen import angemeldet, konto

pytestmark = pytest.mark.django_db


@pytest.fixture
def w() -> Welt:
    """Besetzung: Vorsitz, Mitglied, beratend, Stellvertretung; dazu ein Gast ohne Sitz und Absagen."""
    w = welt("liste", status="draft")
    SessionAttendance.objects.filter(meeting=w.sitzung).delete()
    SessionOrganizationMembership.objects.filter(organization=w.sitzung.organization).delete()
    zorn, amsel, buche, eule = (person(w.tenant, name) for name in ("Zorn", "Amsel", "Buche", "Eule"))
    for wer, rolle, stimme, fuer in (
        (zorn, "chair", True, None),
        (amsel, "member", True, None),
        (buche, "advisor", False, None),
        (eule, "member", True, amsel),
    ):
        SessionOrganizationMembership.objects.create(
            organization=w.sitzung.organization,
            person=wer,
            role=rolle,
            has_voting_rights=stimme,
            substitute_for=fuer,
        )
    for wer, status, felder in (
        (amsel, "declined", {}),
        (zorn, "present", {"arrival_time": time(17, 55), "departure_time": time(19, 40)}),
        (buche, "present", {"participation_mode": SessionAttendance.PARTICIPATION_REMOTE}),
        (person(w.tenant, "Gast"), "invited", {"role": "guest", "has_voting_rights": False}),
    ):
        SessionAttendance.objects.create(meeting=w.sitzung, person=wer, status=status, **felder)
    return w


def test_gruppen_aus_besetzung_und_erfasster_anwesenheit(w: Welt) -> None:
    gruppen = {gruppe.titel: gruppe for gruppe in anwesenheitsliste.gruppen(w.sitzung)}

    vorsitz, absage = gruppen["Mitglieder"].zeilen
    assert (vorsitz.name, vorsitz.funktion) == ("P Zorn", "Vorsitzende/r")
    assert (vorsitz.kommen, vorsitz.gehen) == (time(17, 55), time(19, 40))
    assert (absage.name, absage.funktion, absage.vermerk) == ("P Amsel", "", "hat abgesagt")
    assert [zeile.zugeschaltet for zeile in gruppen["Beratend"].zeilen] == [True]
    assert [zeile.funktion for zeile in gruppen["Stellvertretungen"].zeilen] == ["für P Amsel"]
    weitere = gruppen["Weitere Teilnehmende"]
    assert ([zeile.name for zeile in weitere.zeilen], len(weitere.frei)) == (["P Gast"], anwesenheitsliste.FREIE_ZEILEN)


def test_pdf_nennt_alle_mit_kopf_der_tabelle(w: Welt) -> None:
    text = " ".join(pdf_text(anwesenheitsliste.als_pdf(w.sitzung)).split())

    for angabe in (
        "Anwesenheitsliste",
        "Unterschrift",
        "Kommen",
        "17:55",
        "19:40",
        "P Gast",
        "für P Amsel",
        "zugeschaltet",
    ):
        assert angabe in text


def test_liste_wiederholt_den_kopf_auf_jeder_seite(w: Welt) -> None:
    for nummer in range(40):
        SessionOrganizationMembership.objects.create(
            organization=w.sitzung.organization, person=person(w.tenant, f"M{nummer:02}"), role="member"
        )

    text = pdf_text(anwesenheitsliste.als_pdf(w.sitzung))

    # Vier Tabellen, die der Mitglieder über mehrere Seiten
    assert text.count("Unterschrift") > 4


def test_abruf_nur_mit_recht_auf_die_anwesenheit(w: Welt) -> None:
    adresse = reverse("session:attendance_list_pdf", kwargs={"tenant_slug": w.tenant.slug, "meeting_id": w.sitzung.pk})
    fuehrt, _ = konto(w.tenant, can_view_meetings=True, can_manage_attendance=True)

    antwort = angemeldet(fuehrt).get(adresse)
    assert (antwort.status_code, antwort["Content-Type"]) == (200, "application/pdf")
    seite = angemeldet(fuehrt).get(
        reverse("session:meeting_detail", kwargs={"tenant_slug": w.tenant.slug, "meeting_id": w.sitzung.pk})
    )
    assert adresse in seite.content.decode()

    assert client(w.leser).get(adresse).status_code == 403
    fremd = SessionTenant.objects.create(name="Fremd", slug="fremd-liste")
    anderer, _ = konto(fremd, can_view_meetings=True, can_manage_attendance=True)
    assert angemeldet(anderer).get(adresse.replace(w.tenant.slug, fremd.slug)).status_code == 404
