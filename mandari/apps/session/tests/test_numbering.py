# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nummernkreise (Issue #150): Vorlagen- und Drucksachennummern werden klar, eindeutig und
unveränderlich vergeben – nach der Praxis von Bezirksversammlungen (22-0593, 22-0593.1) ebenso wie nach
NRW-Mustern (V/0599/2026, AN/1492/2026).
"""

from __future__ import annotations

import importlib
from datetime import date
from typing import Any, cast

import pytest
from django.apps import apps as django_apps
from django.test import Client
from django.utils import timezone

from apps.common.feldverschluesselung import filtern
from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionApplication,
    SessionLegislativeTerm,
    SessionNumberCounter,
    SessionNumberRange,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import numbering_service
from apps.session.services.application_service import convert_to_paper
from apps.session.services.numbering_service import NumberingError

pytestmark = pytest.mark.django_db


def jahr() -> int:
    """Das laufende Jahr, bei jedem Aufruf neu: nicht beim Import rechnen (test_testdaten_ohne_importdatum.py)."""
    return timezone.localdate().year


def _tenant(slug: str = "nord") -> SessionTenant:
    return SessionTenant.objects.create(name=f"Bezirk {slug}", slug=slug)


def _paper(tenant: SessionTenant, **kwargs: Any) -> SessionPaper:
    kwargs.setdefault("name", "Vorlage")
    return SessionPaper.objects.create(tenant=tenant, **kwargs)


def _stadtstaat(tenant: SessionTenant, wp: int | None = 22) -> None:
    SessionLegislativeTerm.objects.create(tenant=tenant, name="22. Wahlperiode", number=wp, start_date=date(2024, 6, 9))
    numbering_service.apply_preset(tenant, "stadtstaat_bezirk")


class TestVergabe:
    def test_neuer_mandant_hat_standardkreis_und_zaehlt_fortlaufend(self) -> None:
        tenant = _tenant()
        assert tenant.number_ranges.filter(is_active=True).count() == 1
        eins, zwei = _paper(tenant), _paper(tenant)
        assert (eins.reference, zwei.reference) == (f"V/{jahr()}/0001", f"V/{jahr()}/0002")
        assert eins.reference_assigned_at is not None

    def test_mandanten_zaehlen_unabhaengig(self) -> None:
        a, b = _tenant("bezirk-nord"), _tenant("bezirk-sued")
        _stadtstaat(a)
        _stadtstaat(b)
        assert [_paper(a).reference for _ in range(2)] == ["22-0001", "22-0002"]
        assert _paper(b).reference == "22-0001"

    def test_stadtstaat_unternummern(self) -> None:
        tenant = _tenant()
        _stadtstaat(tenant)
        antrag = _paper(tenant, paper_type="motion")
        empfehlung = _paper(tenant, parent_paper=antrag, relation_type="recommendation", paper_type="recommendation")
        antwort = _paper(tenant, parent_paper=antrag, relation_type="answer", paper_type="answer")
        assert (antrag.reference, empfehlung.reference, antwort.reference) == ("22-0001", "22-0001.1", "22-0001.2")
        # Unternummern verbrauchen keine Hauptnummer
        assert _paper(tenant).reference == "22-0002"
        assert tenant.reference_label == "Drucksache"

    def test_ohne_nummer_der_wahlperiode_klarer_fehler(self) -> None:
        tenant = _tenant()
        _stadtstaat(tenant, wp=None)
        with pytest.raises(NumberingError, match="Wahlperiode"):
            _paper(tenant)
        assert not SessionPaper.objects.filter(tenant=tenant).exists()
        # Kein verbrannter Zähler: Transaktion wurde komplett zurückgerollt
        assert not SessionNumberCounter.objects.filter(number_range__tenant=tenant, value__gt=0).exists()

    def test_vergabe_bei_freigabe(self) -> None:
        tenant = _tenant()
        tenant.number_ranges.update(assign_on="release")
        entwurf = _paper(tenant)
        assert entwurf.reference == "" and entwurf.display_reference == "Nummer folgt"
        _paper(tenant)  # zweiter Entwurf ohne Nummer: kein Konflikt mit der Eindeutigkeit
        entwurf.status = "approved"
        entwurf.save()
        entwurf.refresh_from_db()
        assert entwurf.reference == f"V/{jahr()}/0001"

    def test_vergebene_nummer_bleibt(self) -> None:
        tenant = _tenant()
        paper = _paper(tenant)
        numbering_service.apply_preset(tenant, "gemeinde")
        paper.name = "Geändert"
        paper.save()
        paper.refresh_from_db()
        assert paper.reference == f"V/{jahr()}/0001"

    def test_altbestand_wird_uebersprungen(self) -> None:
        tenant = _tenant()
        _paper(tenant, reference=f"V/{jahr()}/0001")  # von Hand übernommen
        assert _paper(tenant).reference == f"V/{jahr()}/0002"

    def test_verwaltung_und_politik_getrennt(self) -> None:
        tenant = _tenant()
        numbering_service.apply_preset(tenant, "nrw_verwaltung_politik")
        assert _paper(tenant, paper_type="proposal").reference == f"0001/{jahr()}"
        assert _paper(tenant, paper_type="motion").reference == f"AN/0001/{jahr()}"
        assert _paper(tenant, paper_type="inquiry").reference == f"AN/0002/{jahr()}"

    def test_praefix_je_art_mit_fortschreibung(self) -> None:
        tenant = _tenant()
        numbering_service.apply_preset(tenant, "nrw_praefix_je_art")
        vorlage = _paper(tenant, paper_type="proposal")
        erg = _paper(tenant, parent_paper=vorlage, relation_type="supplement")
        assert (vorlage.reference, erg.reference) == (f"V/0001/{jahr()}", f"V/0001/{jahr()}/1")

    def test_preset_erneut_behaelt_zaehler(self) -> None:
        tenant = _tenant()
        _stadtstaat(tenant)
        _paper(tenant)
        numbering_service.apply_preset(tenant, "standard")
        numbering_service.apply_preset(tenant, "stadtstaat_bezirk")
        assert _paper(tenant).reference == "22-0002"
        assert SessionNumberRange.objects.filter(tenant=tenant, is_active=True).count() == 1


class TestNummerJeAmt:
    """Platzhalter {amt}: eigener Zähler je federführendem Amt (Umfang von Issue #150)."""

    @staticmethod
    def _amt(tenant: SessionTenant, name: str, kurz: str) -> SessionOrganization:
        return SessionOrganization.objects.create(
            tenant=tenant, name=name, short_name=kurz, organization_type="department"
        )

    @staticmethod
    def _kreis(tenant: SessionTenant, muster: str = "{amt}/{jahr}/{lfd:3}") -> SessionNumberRange:
        kreis = SessionNumberRange.objects.get(tenant=tenant)
        kreis.pattern = muster
        kreis.save()
        return kreis

    def test_jedes_amt_zaehlt_fuer_sich(self) -> None:
        tenant = _tenant()
        kreis = self._kreis(tenant)
        jugend, bau = self._amt(tenant, "Jugendamt", "51"), self._amt(tenant, "Bauamt", "60")
        refs = [_paper(tenant, lead_department=amt).reference for amt in (jugend, bau, jugend, bau, bau)]
        assert refs == [
            f"{kurz}/{jahr()}/{lfd}"
            for kurz, lfd in (("51", "001"), ("60", "001"), ("51", "002"), ("60", "002"), ("60", "003"))
        ]
        assert sorted(kreis.counters.values_list("scope", "value")) == [
            (f"{jahr()}|amt:51", 2),
            (f"{jahr()}|amt:60", 3),
        ]

    def test_gremium_und_amt_mit_gleichem_kurznamen_teilen_keinen_zaehler(self) -> None:
        tenant = _tenant()
        amt = self._amt(tenant, "Hauptamt", "HA")
        ausschuss = SessionOrganization.objects.create(
            tenant=tenant, name="Hauptausschuss", short_name="HA", organization_type="committee"
        )
        self._kreis(tenant, "{amt}-{gremium}-{jahr}-{lfd}")
        assert _paper(tenant, lead_department=amt, main_organization=ausschuss).reference == f"HA-HA-{jahr()}-1"
        assert SessionNumberCounter.objects.get().scope == f"{jahr()}|HA|amt:HA"

    @pytest.mark.parametrize("kurz", [None, "", "  "])
    def test_ohne_amt_mit_kurzname_klarer_fehler_und_keine_nummer_verbraucht(self, kurz: str | None) -> None:
        tenant = _tenant()
        kreis = self._kreis(tenant)
        amt = self._amt(tenant, "Jugendamt", kurz) if kurz is not None else None
        with pytest.raises(NumberingError, match="federführendes Amt mit Kurzname"):
            _paper(tenant, lead_department=amt)
        assert not kreis.counters.exists()
        assert numbering_service.preview(kreis) == f"AMT/{jahr()}/001"

    def test_umwandlung_uebernimmt_das_amt_des_antrags(self) -> None:
        tenant = _tenant()
        self._kreis(tenant)
        amt = self._amt(tenant, "Jugendamt", "51")
        antrag = SessionApplication.objects.create(tenant=tenant, title="Spielplatz", lead_department=amt)
        vorlage, neu = convert_to_paper(antrag)
        assert neu and vorlage.lead_department == amt and vorlage.reference == f"51/{jahr()}/001"
        with pytest.raises(NumberingError, match="federführendes Amt mit Kurzname"):
            convert_to_paper(SessionApplication.objects.create(tenant=tenant, title="Ohne Amt"))

    @pytest.mark.parametrize(("muster", "was"), [("{amt}/{jahr}/{lfd:3}", "Die Nummer"), ("{lfd}/{amt}", "Der Zähler")])
    def test_zu_langer_kurzname_nennt_den_grund(self, muster: str, was: str) -> None:
        tenant = _tenant()
        kreis = self._kreis(tenant, muster)
        SessionNumberRange.objects.filter(pk=kreis.pk).update(reset="yearly" if "jahr" in muster else "never")
        # 95 Zeichen passen in den Zählerbereich, aber nicht in die Nummer; maskiert wächst der Schlüssel
        amt = self._amt(tenant, "Jugendamt", "J" * 95 if was == "Die Nummer" else "|" * 60)
        with pytest.raises(NumberingError, match=f"{was}.* Zeichen lang"):
            _paper(tenant, lead_department=amt)
        assert not kreis.counters.exists()
        kreis.refresh_from_db()
        assert "Zeichen lang" in numbering_service.preview(kreis, SessionPaper(tenant=tenant, lead_department=amt))

    def test_grenzen_wie_die_felder(self) -> None:
        assert SessionPaper._meta.get_field("reference").max_length == numbering_service.MAX_NUMMER
        assert SessionNumberCounter._meta.get_field("scope").max_length == numbering_service.MAX_SCOPE

    def test_trennzeichen_in_kurznamen_mischen_keine_zaehler(self) -> None:
        tenant = _tenant()
        self._kreis(tenant, "{gremium}/{amt}/{jahr}/{lfd}")

        def nummer(gremium: str, amt: str) -> str:
            ausschuss = SessionOrganization.objects.create(
                tenant=tenant, name=gremium, short_name=gremium, organization_type="committee"
            )
            return _paper(tenant, main_organization=ausschuss, lead_department=self._amt(tenant, amt, amt)).reference

        assert nummer("R|amt:A", "B").endswith("/1")
        assert nummer("R", "A|amt:B").endswith("/1")

    def test_startwert_nennt_den_grund(self) -> None:
        kreis = self._kreis(_tenant())
        with pytest.raises(NumberingError, match="zählt je Amt"):
            numbering_service.set_next_number(kreis, 50)

    def test_muster_gueltig(self) -> None:
        assert numbering_service.validate_pattern("{prefix}/{amt}/{jahr}/{lfd:3}", "yearly") == []


class TestStartwertUndMuster:
    def test_startwert_nur_aufwaerts(self) -> None:
        tenant = _tenant()
        _stadtstaat(tenant)
        rng = tenant.number_ranges.get(is_active=True)
        numbering_service.set_next_number(rng, 2615)
        assert numbering_service.preview(rng) == "22-2615"
        assert _paper(tenant).reference == "22-2615"
        with pytest.raises(NumberingError, match="nur höher"):
            numbering_service.set_next_number(rng, 100)

    @pytest.mark.parametrize(
        ("muster", "reset", "ok"),
        [
            ("{wp}-{lfd:4}", "term", True),
            ("V/{lfd:4}/{jahr}", "yearly", True),
            ("{lfd:4}", "yearly", False),  # Jahr fehlt → gleiche Nummern jedes Jahr
            ("{jahr}/{lfd}", "term", False),  # Wahlperiode fehlt
            ("V/{jahr}", "yearly", False),  # keine laufende Nummer
            ("{wp}-{nummer}", "term", False),  # unbekannter Platzhalter
        ],
    )
    def test_muster_pruefung(self, muster: str, reset: str, ok: bool) -> None:
        assert (numbering_service.validate_pattern(muster, reset) == []) is ok

    def test_bestand_aus_migration(self) -> None:
        """Die Migration setzt die Zähler auf die höchste V/<Jahr>/nnnn-Nummer – nahtloses Weiterzählen."""
        tenant = _tenant()
        tenant.number_ranges.all().delete()
        SessionPaper.objects.bulk_create(
            [
                SessionPaper(tenant=tenant, reference=f"V/{jahr()}/0009", name="Neun"),
                SessionPaper(tenant=tenant, reference=f"V/{jahr() - 1}/0042", name="Vorjahr"),
                SessionPaper(tenant=tenant, reference=f"V/{jahr()}/sonder", name="Freitext"),
            ]
        )
        migration = importlib.import_module("apps.session.migrations.0026_nummernkreise")
        migration.bestand_uebernehmen(django_apps, None)
        assert _paper(tenant).reference == f"V/{jahr()}/0010"


def _client(tenant: SessionTenant, *, admin: bool = False, **perms: bool) -> Client:
    role = SessionRole.objects.create(tenant=tenant, name=f"r{SessionRole.objects.count()}", is_admin=admin, **perms)
    user = cast(Any, UserFactory)()
    su = SessionUser.objects.create(user=user, tenant=tenant)
    su.roles.add(role)
    client = Client()
    client.force_login(user)
    return client


class TestOberflaeche:
    def test_anlegen_ohne_nummernfeld_vergibt_automatisch(self) -> None:
        tenant = _tenant()
        _stadtstaat(tenant)
        client = _client(tenant, can_view_papers=True, can_create_papers=True)
        antwort = client.get(f"/session/{tenant.slug}/papers/create/")
        assert antwort.status_code == 200 and 'name="reference"' not in antwort.content.decode()
        antwort = client.post(
            f"/session/{tenant.slug}/papers/create/", {"name": "Radweg", "paper_type": "motion", "is_public": "on"}
        )
        assert antwort.status_code == 302
        assert filtern(SessionPaper.objects, tenant=tenant, name="Radweg").get().reference == "22-0001"

    def test_doppelte_handnummer_ist_formularfehler_statt_500(self) -> None:
        tenant = _tenant()
        _paper(tenant, reference="ALT/1")
        client = _client(tenant, admin=True)
        antwort = client.post(
            f"/session/{tenant.slug}/papers/create/",
            {"reference": "ALT/1", "name": "Doppelt", "paper_type": "proposal", "is_public": "on"},
        )
        assert antwort.status_code == 200
        assert "bereits vergeben" in antwort.content.decode()

    def test_unternummer_ueber_detailseite(self) -> None:
        tenant = _tenant()
        _stadtstaat(tenant)
        antrag = _paper(tenant, paper_type="motion")
        client = _client(tenant, can_view_papers=True, can_create_papers=True, can_edit_papers=True)
        seite = client.get(f"/session/{tenant.slug}/papers/{antrag.id}/").content.decode()
        assert "Drucksache 22-0001" in seite and "Neue Unternummer" in seite
        antwort = client.post(f"/session/{tenant.slug}/papers/{antrag.id}/unternummer/", {"relation_type": "answer"})
        assert antwort.status_code == 302
        kind = SessionPaper.objects.get(parent_paper=antrag)
        assert (kind.reference, kind.paper_type) == ("22-0001.1", "answer")

    def test_antrag_umwandeln_nutzt_nummernkreis(self) -> None:
        tenant = _tenant()
        numbering_service.apply_preset(tenant, "nrw_verwaltung_politik")
        antrag = SessionApplication.objects.create(
            tenant=tenant, title="Mehr Bänke", application_type="motion", submitter_name="Fraktion"
        )
        client = _client(tenant, can_process_applications=True, can_create_papers=True, can_view_papers=True)
        antwort = client.post(f"/session/{tenant.slug}/applications/{antrag.id}/convert/", {})
        assert antwort.status_code == 302
        assert SessionPaper.objects.get(source_application=antrag).reference == f"AN/0001/{jahr()}"

    def test_umwandeln_uebernimmt_titel_und_vorlagenart_aus_dem_formular(self) -> None:
        """Titel und Vorlagenart im Umwandlungsformular wurden bisher stillschweigend verworfen."""
        tenant = _tenant()
        numbering_service.apply_preset(tenant, "nrw_verwaltung_politik")
        anfrage = SessionApplication.objects.create(
            tenant=tenant, title="Anfrage: Radwege", application_type="inquiry", submitter_name="Fraktion"
        )
        antrag = SessionApplication.objects.create(
            tenant=tenant, title="Antrag: Bänke", application_type="motion", submitter_name="Fraktion"
        )
        client = _client(tenant, can_process_applications=True, can_create_papers=True, can_view_papers=True)
        # Die Vorlagenart ist nach der Antragsart vorausgewählt
        formular = client.get(f"/session/{tenant.slug}/applications/{anfrage.id}/convert/").content.decode()
        assert '<option value="inquiry" selected>' in formular

        antwort = client.post(
            f"/session/{tenant.slug}/applications/{antrag.id}/convert/",
            {"name": "Sitzbänke in der Innenstadt", "paper_type": "proposal"},
        )
        assert antwort.status_code == 302
        vorlage = SessionPaper.objects.get(source_application=antrag)
        # Als Verwaltungsvorlage kommt die Nummer aus dem Verwaltungskreis, nicht aus AN/…
        assert (vorlage.name, vorlage.paper_type, vorlage.reference) == (
            "Sitzbänke in der Innenstadt",
            "proposal",
            f"0001/{jahr()}",
        )

    def test_einstellungen_preset_und_startwert(self) -> None:
        tenant = _tenant()
        SessionLegislativeTerm.objects.create(tenant=tenant, name="WP", number=22, start_date=date(2024, 6, 9))
        client = _client(tenant, admin=True)
        url = f"/session/{tenant.slug}/settings/numbering/"
        assert client.get(url).status_code == 200
        client.post(url + "save/", {"action": "preset", "preset": "stadtstaat_bezirk"})
        rng = tenant.number_ranges.get(is_active=True)
        client.post(url + "save/", {"action": "next", "range_id": str(rng.id), "next_number": "2615"})
        seite = client.get(url).content.decode()
        assert "22-2615" in seite
        # Muster eines Kreises mit vergebenen Nummern bleibt
        _paper(tenant)
        client.post(
            url + "save/",
            {"action": "range", "range_id": str(rng.id), "name": "X", "pattern": "{lfd}/{jahr}", "reset": "yearly"},
        )
        rng.refresh_from_db()
        assert rng.pattern == "{wp}-{lfd:4}"
