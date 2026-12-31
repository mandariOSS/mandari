# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kennzahlen zu Anträgen und Anfragen (Issue #1769): Zählung je Monat, Bestand, Dauer mit Median und 90. Perzentil,
Fristquote, Mindestfallzahl, Aufschlüsselung, Wartegründe, Filter, Rechte und CSV.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.session.models import (
    SessionApplication,
    SessionApplicationProgress,
    SessionAuditLog,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
    SessionUser,
)
from apps.session.services import antragskennzahlen as kennzahlen
from apps.session.services.antragskennzahlen import OHNE_AMT, Auswahl

from .test_geschaeftsgang import person

pytestmark = pytest.mark.django_db

#: Abgeschlossenes Jahr: Die Werte hängen nicht vom Tag des Laufs ab
JAHR = 2025


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


def amt(tenant: SessionTenant, name: str, ueber: SessionOrganization | None = None) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name=name, organization_type="department", parent=ueber)


def vorgang(tenant: SessionTenant, eingang: date, tage: int | None = None, **felder: Any) -> SessionApplication:
    """Vorgang mit Eingang an einem Tag; mit ``tage`` nach so vielen Tagen beantwortet."""
    status = felder.pop("status", "in_review" if tage is None else "answered")
    neu = SessionApplication.objects.create(
        tenant=tenant,
        title="Beleuchtung",
        application_type=felder.pop("art", "inquiry"),
        submitter_name="Ortsrat",
        submitter_email="ortsrat@example.org",
        **felder,
    )
    SessionApplication.objects.filter(pk=neu.pk).update(
        submitted_at=timezone.make_aware(datetime(eingang.year, eingang.month, eingang.day, 12)),
        status=status,
        completed_on=eingang + timedelta(days=tage) if tage is not None else None,
    )
    neu.refresh_from_db()
    return neu


def auswerten(tenant: SessionTenant, **filter_: Any) -> kennzahlen.Kennzahlen:
    return kennzahlen.auswerten(tenant.pk, Auswahl(JAHR, **filter_))


def test_eingaenge_und_bestand_je_monat(tenant: SessionTenant) -> None:
    vorgang(tenant, date(JAHR - 1, 12, 20), 30)  # endet am 19.01.
    vorgang(tenant, date(JAHR, 1, 31), 28)  # endet am 28.02.: am Monatsende nicht mehr offen
    vorgang(tenant, date(JAHR, 3, 1), art="motion")
    vorgang(tenant, date(JAHR, 3, 31), 1, art="urgent")
    vorgang(tenant, date(JAHR + 1, 1, 1))  # Folgejahr: zählt heute als offen, nicht im Jahr

    zahlen = auswerten(tenant)
    monate = {monat.erster.month: monat for monat in zahlen.monate}
    assert len(monate) == 12
    assert [(monate[m].anfragen, monate[m].antraege, monate[m].offen) for m in (1, 2, 3, 4)] == [
        (1, 0, 1),
        (0, 0, 0),
        (0, 2, 2),
        (0, 0, 1),
    ]
    assert (zahlen.eingaenge, zahlen.offen, zahlen.dauer.anzahl) == (3, 2, 3)


def test_eingang_zaehlt_in_ortszeit(tenant: SessionTenant) -> None:
    """Der 1. Januar um 00:30 Uhr liegt in UTC im Vorjahr."""
    neu = vorgang(tenant, date(JAHR, 6, 1))
    SessionApplication.objects.filter(pk=neu.pk).update(submitted_at=timezone.make_aware(datetime(JAHR, 1, 1, 0, 30)))
    assert auswerten(tenant).monate[0].anfragen == 1


def test_dauer_mit_median_und_neunzigstem_perzentil(tenant: SessionTenant) -> None:
    for tage in (1, 2, 3, 4, 5, 6, 7, 8, 9, 100):
        vorgang(tenant, date(JAHR, 2, 1), tage, response_due=date(JAHR, 2, 9))
    vorgang(tenant, date(JAHR, 2, 1), 50, status="withdrawn")
    dauer = auswerten(tenant).dauer
    # Bis zum 9. Februar fertig: acht von zehn; Zurückgezogenes zählt nicht
    assert (dauer.anzahl, dauer.median, dauer.p90, dauer.fristgerecht) == (10, 6, 9, 80)


def test_dauer_erst_ab_mindestfallzahl(tenant: SessionTenant) -> None:
    for tage in range(1, 5):
        vorgang(tenant, date(JAHR, 2, 1), tage, response_due=date(JAHR, 3, 1))
    dauer = auswerten(tenant).dauer
    assert (dauer.anzahl, dauer.median, dauer.p90, dauer.fristgerecht) == (4, None, None, None)
    vorgang(tenant, date(JAHR, 2, 1), 5)
    dauer = auswerten(tenant).dauer
    # Fünf abgeschlossen, aber nur vier mit Frist
    assert (dauer.median, dauer.fristgerecht) == (3, None)


def test_bestand_ohne_datum_verfaelscht_nichts(tenant: SessionTenant) -> None:
    """Vor #1769 abgeschlossen: Umgewandeltes endet mit der Vorlage, der Rest fehlt bei Dauer und Bestand."""
    vorgang(tenant, date(JAHR, 1, 10), status="rejected")
    umgewandelt = vorgang(tenant, date(JAHR, 1, 10), status="converted")
    vorlage = SessionPaper.objects.create(tenant=tenant, name="Vorlage", source_application=umgewandelt)
    SessionPaper.objects.filter(pk=vorlage.pk).update(created_at=timezone.make_aware(datetime(JAHR, 2, 9, 12)))
    zahlen = auswerten(tenant)
    assert (zahlen.eingaenge, zahlen.offen, zahlen.ohne_datum, zahlen.dauer.anzahl) == (2, 0, 1, 1)
    assert [monat.offen for monat in zahlen.monate[:3]] == [1, 0, 0]


def test_alter_und_ueberfaellige_der_offenen(tenant: SessionTenant) -> None:
    heute = timezone.localdate()
    for tage in (0, 28, 29, 91, 92, 182, 183, 365, 366):
        vorgang(tenant, heute - timedelta(days=tage), response_due=heute - timedelta(days=1 if tage > 91 else 0))
    zahlen = auswerten(tenant)
    assert [anzahl for _, anzahl in zahlen.alter] == [2, 2, 2, 2, 1]
    assert (zahlen.offen, zahlen.ueberfaellig) == (9, 5)


def test_kleine_aemter_stehen_zusammen(tenant: SessionTenant) -> None:
    tiefbau, kaemmerei, recht = (amt(tenant, name) for name in ("Tiefbauamt", "Kämmerei", "Rechtsamt"))
    for _ in range(5):
        vorgang(tenant, date(JAHR, 5, 1), 10, lead_department=tiefbau)
    for einheit, anzahl in ((kaemmerei, 4), (recht, 1)):
        for _ in range(anzahl):
            vorgang(tenant, date(JAHR, 5, 1), 20, lead_department=einheit)
    vorgang(tenant, date(JAHR, 5, 1))

    zeilen = kennzahlen.aufschluesseln(tenant.pk, Auswahl(JAHR), "amt")
    assert [(z.name, z.eingaenge, z.dauer.median) for z in zeilen] == [
        ("Tiefbauamt", 5, 10),
        (OHNE_AMT, 1, None),
        ("Ämter mit weniger als 5 Vorgängen (2)", 5, 20),
    ]


def test_dezernat_fasst_seine_aemter_zusammen(tenant: SessionTenant) -> None:
    dezernat = amt(tenant, "Dezernat IV")
    tiefbau, planung = amt(tenant, "Tiefbauamt", dezernat), amt(tenant, "Planungsamt", dezernat)
    for einheit in (dezernat, tiefbau, tiefbau, planung, planung):
        vorgang(tenant, date(JAHR, 5, 1), lead_department=einheit)
    zeilen = kennzahlen.aufschluesseln(tenant.pk, Auswahl(JAHR), "dezernat")
    assert [(z.name, z.eingaenge) for z in zeilen] == [("Dezernat IV", 5)]
    assert auswerten(tenant, amt=dezernat).eingaenge == 5
    assert auswerten(tenant, amt=tiefbau).eingaenge == 2


def test_nach_gremium_und_art(tenant: SessionTenant, org: Any) -> None:
    ortsrat = SessionOrganization.objects.create(tenant=tenant, name="Ortsrat", organization_type="local_council")
    for _ in range(5):
        vorgang(tenant, date(JAHR, 5, 1), origin_organization=ortsrat)
        vorgang(tenant, date(JAHR, 5, 1), submitting_organization=org, art="motion")
    nach_gremium = kennzahlen.aufschluesseln(tenant.pk, Auswahl(JAHR), "gremium")
    assert {z.name: z.eingaenge for z in nach_gremium} == {"Ortsrat": 5, org.name: 5}
    nach_art = kennzahlen.aufschluesseln(tenant.pk, Auswahl(JAHR, gremium=ortsrat), "art")
    assert [(z.name, z.eingaenge) for z in nach_art] == [("Anfrage", 5)]


def test_wartegruende_zaehlen_vorgaenge_und_tage(tenant: SessionTenant) -> None:
    def meldung(antrag: SessionApplication, grund: str, seit: datetime, tage: int) -> None:
        neu = SessionApplicationProgress.objects.create(application=antrag, waiting_reason=grund)
        beginn = timezone.make_aware(seit)
        SessionApplicationProgress.objects.filter(pk=neu.pk).update(
            created_at=beginn, ended_at=beginn + timedelta(days=tage)
        )

    antraege = [vorgang(tenant, date(JAHR, 1, 5)) for _ in range(5)]
    for tage, antrag in zip((2, 4, 6, 8, 10), antraege, strict=True):
        meldung(antrag, "legal", datetime(JAHR, 2, 1), tage)
    meldung(antraege[0], "budget", datetime(JAHR, 3, 1), 5)
    meldung(antraege[0], "budget", datetime(JAHR, 4, 1), 5)  # derselbe Vorgang zählt einmal
    meldung(antraege[1], "external", datetime(JAHR - 1, 3, 1), 5)  # anderes Jahr
    assert [(g.name, g.vorgaenge, g.tage) for g in auswerten(tenant).wartegruende] == [
        ("Rechtsprüfung", 5, 6),
        ("Haushalt und Finanzierung", 1, None),
    ]


def test_fremder_mandant_zaehlt_nie(tenant: SessionTenant) -> None:
    fremd = SessionTenant.objects.create(name="Andere Stadt", slug="andere-stadt")
    vorgang(fremd, date(JAHR, 5, 1), lead_department=amt(fremd, "Fremdes Amt"))
    assert auswerten(tenant).leer
    assert kennzahlen.aufschluesseln(tenant.pk, Auswahl(JAHR), "amt") == []


# =============================================================================
# Seite und Export
# =============================================================================


def _holen(wer: SessionUser, name: str, **parameter: Any) -> Any:
    client = Client()
    client.force_login(wer.user)
    return client.get(reverse(f"session:{name}", kwargs={"tenant_slug": wer.tenant.slug}), parameter)


@pytest.fixture
def leserin(tenant: SessionTenant) -> SessionUser:
    return person(tenant, "bericht@example.org", can_view_applications=True)


def test_seite_zeigt_zahlen_und_nennt_keine_personen(tenant: SessionTenant, leserin: SessionUser) -> None:
    tiefbau = amt(tenant, "Tiefbauamt")
    for tage in range(10, 16):
        vorgang(tenant, date(JAHR, 4, 1), tage, lead_department=tiefbau, received_by=leserin)
    antwort = _holen(leserin, "report_applications", year=JAHR)
    inhalt = antwort.content.decode()
    assert antwort.status_code == 200
    assert "Tiefbauamt" in inhalt and "9 von 10 bis" in inhalt
    assert "ortsrat@example.org" not in inhalt and "Beleuchtung" not in inhalt


@pytest.mark.parametrize("nach", ["amt", "dezernat", "gremium", "art", "quatsch"])
def test_seite_fuer_jede_gliederung_auch_leer(tenant: SessionTenant, leserin: SessionUser, nach: str) -> None:
    assert _holen(leserin, "report_applications", by=nach, department="kein-uuid").status_code == 200
    vorgang(tenant, timezone.localdate())
    assert _holen(leserin, "report_applications", by=nach, type="quatsch", year="x").status_code == 200


def test_filter_nimmt_keine_fremde_einheit(tenant: SessionTenant, leserin: SessionUser) -> None:
    fremd = SessionTenant.objects.create(name="Andere Stadt", slug="andere-stadt")
    antwort = _holen(leserin, "report_applications", department=str(amt(fremd, "Fremdes Amt").pk))
    assert antwort.context["auswahl"].amt is None and "Fremdes Amt" not in antwort.content.decode()


def test_csv_je_monat_und_nach_amt(tenant: SessionTenant, leserin: SessionUser) -> None:
    formel = amt(tenant, "=Tiefbauamt")
    for _ in range(5):
        vorgang(tenant, date(JAHR, 4, 1), 10, lead_department=formel)
    monate = _holen(leserin, "report_applications_csv", year=JAHR, report="months").content.decode("utf-8-sig")
    assert f"04.{JAHR};5;0;5;0;5;10;10;" in monate
    aemter = _holen(leserin, "report_applications_csv", year=JAHR, by="amt").content.decode("utf-8-sig")
    assert aemter.splitlines()[0].startswith("Amt;Eingänge;Offen;")
    assert "'=Tiefbauamt;5;0;0;5;10;10;" in aemter
    eintrag = SessionAuditLog.objects.filter(tenant=tenant, action="download").latest("created_at")
    assert eintrag.changes["export"] == "bericht_antraege_amt_csv"


def test_nur_mit_recht_auf_antraege(tenant: SessionTenant) -> None:
    ohne = person(tenant, "ohne@example.org", can_view_applications=False, can_view_meetings=True)
    for name in ("report_applications", "report_applications_csv"):
        assert _holen(ohne, name).status_code == 403


def test_leitstelle_nennt_je_mandant_dieselben_zahlen(tenant: SessionTenant) -> None:
    andere = SessionTenant.objects.create(name="Andere Stadt", slug="andere-stadt")
    for tage in range(1, 7):
        vorgang(tenant, date(JAHR, 4, 1), tage)
    vorgang(andere, date(JAHR, 4, 1))
    zeilen = kennzahlen.je_mandant([tenant.pk, andere.pk], JAHR)
    assert (zeilen[tenant.pk].eingaenge, zeilen[tenant.pk].dauer.median) == (6, 4)
    assert (zeilen[andere.pk].eingaenge, zeilen[andere.pk].offen, zeilen[andere.pk].dauer.median) == (1, 1, None)
