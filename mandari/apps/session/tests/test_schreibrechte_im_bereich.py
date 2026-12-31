# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schreibrechte mit Geltungsbereich (Issue #773): Wer ein Recht nur für ein Amt, ein Gremium oder eine Körperschaft hat,
bearbeitet Vorlagen, Sitzungen, Umläufe und Anträge genau dort – über die Oberfläche wie über die Schnittstelle. Kein
Weg führt ein Objekt aus dem eigenen Bereich hinaus oder ein fremdes hinein. Ohne Zuweisung bleibt alles, wie es war.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from django.apps import apps as django_apps
from django.core.cache import cache
from django.test import Client
from django.urls import get_resolver, reverse
from django.utils import timezone

from apps.common.echtzeit import themen
from apps.common.tests.factories import UserFactory
from apps.session import echtzeit
from apps.session.befehle import (
    BEFEHLSRECHTE,
    Kontext,
    abstimmungen,
    antraege,
    beratungsfolge,
    beschluesse,
    mitzeichnung,
    niederschriften,
    sitzungen,
    tagesordnung,
    vorlagen,
)
from apps.session.models import (
    SessionAgendaItem,
    SessionApplication,
    SessionApplicationStation,
    SessionCircularResolution,
    SessionCosignature,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionProtocol,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.permissions import AM_OBJEKT, LISTE, SessionMixin
from apps.session.rechte import katalog, zuweisungen
from apps.session.rechte.pruefung import _BEZUGSWEGE, BEREICHSARTEN, BEZUGSARTEN, zugriff_fuer
from apps.session.rechte.rollen import rolle_mit_recht_q
from apps.session.services import paper_mail
from apps.session.services.staff_recipients import StaffRecipients
from apps.session.tests.test_befehle_zuweisungen import api
from apps.session.tests.test_rechte_pruefung import aufbau_anlegen
from apps.session.tests.test_rechte_rollenmatrix import _rolle
from hub.commands import CommandError

pytestmark = pytest.mark.django_db

SACHBEARBEITUNG = (
    "vorlage.sehen",
    "vorlage.noe_sehen",
    "vorlage.anlegen",
    "vorlage.bearbeiten",
    "vorlage.terminieren",
    "antrag.sehen",
    "antrag.eingang_bearbeiten",
)
SITZUNGSDIENST = (
    "sitzung.sehen",
    "sitzung.noe_sehen",
    "sitzung.anlegen",
    "sitzung.bearbeiten",
    "sitzung.laden",
    "sitzung.leiten",
    "sitzung.anwesenheit_fuehren",
    "tagesordnung.bearbeiten",
    "niederschrift.sehen",
    "niederschrift.anlegen",
    "niederschrift.bearbeiten",
    "beschluss.sehen",
    "beschluss.umsetzung_bearbeiten",
    "umlauf.sehen",
    "umlauf.anlegen",
    "umlauf.stimmen_erfassen",
)


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Samtgemeinde", slug="samtgemeinde")


@pytest.fixture
def a(tenant: SessionTenant) -> dict[str, Any]:
    return aufbau_anlegen(tenant)


def _person(tenant: SessionTenant, rechte: tuple[str, ...], art: str, kennung: Any, *ueberall: str) -> SessionUser:
    """Konto mit ``rechte`` nur im genannten Bereich und ``ueberall`` im ganzen Mandanten."""
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    konto.roles.add(_rolle(tenant, "uebersicht.sehen", *ueberall))
    zuweisungen.zuweisen(konto, _rolle(tenant, *rechte), bereich_art=art, bereich_kennung=kennung)
    return SessionUser.objects.get(pk=konto.pk)


@pytest.fixture
def bauamt(tenant: SessionTenant, a: dict[str, Any]) -> SessionUser:
    return _person(tenant, SACHBEARBEITUNG, "amt", a["bauamt"].pk)


@pytest.fixture
def mitglied(tenant: SessionTenant, a: dict[str, Any]) -> SessionUser:
    """Sitzungsdienst nur für die Mitgliedsgemeinde."""
    return _person(tenant, SITZUNGSDIENST, "koerperschaft", a["mg"].pk)


def _seite(konto: SessionUser, name: str, **kennungen: Any) -> Any:
    client = Client()
    client.force_login(konto.user)
    return client.get(reverse(f"session:{name}", kwargs={"tenant_slug": konto.tenant.slug, **kennungen}))


def _senden(konto: SessionUser, name: str, daten: dict[str, Any], **kennungen: Any) -> Any:
    client = Client()
    client.force_login(konto.user)
    return client.post(reverse(f"session:{name}", kwargs={"tenant_slug": konto.tenant.slug, **kennungen}), daten)


def _befehl(konto: SessionUser, befehl: str, **inhalt: Any) -> Any:
    """Antwort der Schnittstelle; ein ausgeführter Befehl (201) zählt hier wie eine geöffnete Seite (200)."""
    antwort = api(konto, konto.tenant, befehl, inhalt)
    assert antwort.status_code != 422, antwort.content.decode()  # der Inhalt ist nie der Grund einer Ablehnung
    if antwort.status_code == 201:
        antwort.status_code = 200
    return antwort


# =============================================================================
# Vorlagen: Sachbearbeitung eines Amts
# =============================================================================


class TestVorlagen:
    def test_aendern_nur_im_amt_und_seinen_sachgebieten(self, a: dict[str, Any], bauamt: SessionUser) -> None:
        for name in ("v_bau_oe", "v_sach_noe"):
            assert _befehl(bauamt, vorlagen.AENDERN, paper=str(a[name].pk), deadline="2027-02-01").status_code == 200
        fremd = _befehl(bauamt, vorlagen.AENDERN, paper=str(a["v_haupt_oe"].pk), deadline="2027-02-01")
        assert fremd.status_code in (403, 404)
        a["v_haupt_oe"].refresh_from_db()
        assert a["v_haupt_oe"].deadline is None

    def test_mit_leserecht_ueberall_bleibt_fremdes_nur_lesbar(self, tenant: SessionTenant, a: dict[str, Any]) -> None:
        konto = _person(tenant, SACHBEARBEITUNG, "amt", a["bauamt"].pk, "vorlage.sehen")
        eigene, fremde = (_seite(konto, "paper_detail", paper_id=a[n].pk) for n in ("v_bau_oe", "v_haupt_oe"))
        bearbeiten = [reverse("session:paper_edit", args=[tenant.slug, a[n].pk]) for n in ("v_bau_oe", "v_haupt_oe")]
        assert eigene.status_code == fremde.status_code == 200
        assert bearbeiten[0] in eigene.content.decode() and bearbeiten[1] not in fremde.content.decode()
        assert _seite(konto, "paper_edit", paper_id=a["v_bau_oe"].pk).status_code == 200
        assert _seite(konto, "paper_edit", paper_id=a["v_haupt_oe"].pk).status_code == 403
        assert _befehl(konto, vorlagen.AENDERN, paper=str(a["v_haupt_oe"].pk), name="Neu").status_code == 403

    def test_keine_vorlage_verlaesst_das_amt(self, a: dict[str, Any], bauamt: SessionUser) -> None:
        antwort = _befehl(
            bauamt, vorlagen.AENDERN, paper=str(a["v_bau_oe"].pk), lead_department=str(a["hauptamt"].pk), name="Weg"
        )
        assert antwort.status_code == 403 and "Damit läge der Vorgang außerhalb" in antwort.json()["detail"]
        a["v_bau_oe"].refresh_from_db()
        assert a["v_bau_oe"].lead_department_id == a["bauamt"].pk and a["v_bau_oe"].name == "BAUAMT-OE"
        # Innerhalb des Bereichs darf sie wandern
        assert (
            _befehl(
                bauamt, vorlagen.AENDERN, paper=str(a["v_bau_oe"].pk), lead_department=str(a["sachgebiet"].pk)
            ).status_code
            == 200
        )

    def test_anlegen_nur_unter_eigener_federfuehrung(self, a: dict[str, Any], bauamt: SessionUser) -> None:
        inhalt = {"name": "Kreisel", "paper_type": "proposal", "body": str(a["sg"].pk)}
        vorher = SessionPaper.objects.count()
        for amt in ({"lead_department": str(a["hauptamt"].pk)}, {}):
            assert _befehl(bauamt, vorlagen.ANLEGEN, **inhalt, **amt).status_code == 403
        assert SessionPaper.objects.count() == vorher
        assert _befehl(bauamt, vorlagen.ANLEGEN, **inhalt, lead_department=str(a["bauamt"].pk)).status_code == 200

    def test_formular_bietet_nur_eigene_aemter(self, a: dict[str, Any], bauamt: SessionUser) -> None:
        seite = _seite(bauamt, "paper_create")
        assert seite.status_code == 200
        assert {o.pk for o in seite.context["form"].fields["lead_department"].queryset} == {
            a["bauamt"].pk,
            a["sachgebiet"].pk,
        }

    def test_bearbeiten_bietet_nur_eigene_aemter(
        self, tenant: SessionTenant, a: dict[str, Any], bauamt: SessionUser
    ) -> None:
        eigene = {a["bauamt"].pk, a["sachgebiet"].pk}
        form = _seite(bauamt, "paper_edit", paper_id=a["v_bau_oe"].pk).context["form"]
        assert {o.pk for o in form.fields["lead_department"].queryset} == eigene
        # Antrag: Das Amt hält ihn im Bereich, bis ein eigenes Gremium es tut
        konto = _person(tenant, (*SACHBEARBEITUNG, "antrag.zuweisen"), "amt", a["bauamt"].pk)
        antrag = SessionApplication.objects.create(tenant=tenant, title="Bank", lead_department=a["bauamt"])
        form = _seite(konto, "application_process", application_id=antrag.pk).context["form"]
        assert {o.pk for o in form.fields["lead_department"].queryset} == eigene
        assert a["sg_rat"] in form.fields["target_organization"].queryset

    def test_liste_und_navigation(self, a: dict[str, Any], bauamt: SessionUser) -> None:
        text = _seite(bauamt, "papers").content.decode()
        assert "BAUAMT-OE" in text and "SACHGEBIET-NOE" in text and "HAUPTAMT" not in text
        assert reverse("session:paper_create", args=[bauamt.tenant.slug]) in text
        # Auswertungen über alle Ämter und Gremien nur mit dem Recht im ganzen Mandanten
        assert reverse("session:report_applications", args=[bauamt.tenant.slug]) not in text
        assert _seite(bauamt, "report_applications").status_code == 403

    def test_beratungsfolge_haengt_am_amt_der_vorlage(self, a: dict[str, Any], bauamt: SessionUser) -> None:
        gremium = str(a["sg_ausschuss"].pk)
        for name, erwartet in (("v_bau_oe", 200), ("v_haupt_noe", None)):
            antwort = _befehl(
                bauamt, beratungsfolge.ANLEGEN, paper=str(a[name].pk), organization=gremium, role="decision"
            )
            assert antwort.status_code == erwartet if erwartet else antwort.status_code in (403, 404)
        assert a["v_bau_oe"].consultations.count() == 1 and not a["v_haupt_noe"].consultations.exists()

    def test_anlagen_folgen_ihrer_vorlage(self, tenant: SessionTenant, a: dict[str, Any]) -> None:
        konto = _person(tenant, SACHBEARBEITUNG, "amt", a["bauamt"].pk, "vorlage.sehen", "vorlage.noe_sehen")
        for datei, erwartet in (("f_sach_noe", 302), ("f_haupt_noe", 403)):
            antwort = _senden(konto, "file_update", {"name": "Neu", "stufe": "nichtoeffentlich"}, file_id=a[datei].pk)
            assert antwort.status_code == erwartet, datei
        a["f_haupt_noe"].refresh_from_db()
        assert a["f_haupt_noe"].name != "Neu"


# =============================================================================
# Sitzungen: Sitzungsdienst einer Mitgliedsgemeinde
# =============================================================================


def _sitzung(gremium: Any, **mehr: Any) -> dict[str, Any]:
    start = (timezone.now() + timedelta(days=30)).replace(microsecond=0)
    return {"name": "Neue Sitzung", "organization": str(gremium.pk), "start": start.isoformat(), **mehr}


class TestSitzungen:
    def test_nur_die_eigenen_gremien(self, a: dict[str, Any], mitglied: SessionUser) -> None:
        assert _befehl(mitglied, sitzungen.AENDERN, meeting=str(a["mg_oe"].pk), name="Neu").status_code == 200
        assert _befehl(mitglied, sitzungen.AENDERN, meeting=str(a["sg_oe"].pk), name="Neu").status_code in (403, 404)
        assert _seite(mitglied, "meeting_edit", meeting_id=a["mg_oe"].pk).status_code == 200
        assert _seite(mitglied, "meeting_edit", meeting_id=a["sg_oe"].pk).status_code in (403, 404)

    def test_anlegen_und_verlegen(self, a: dict[str, Any], mitglied: SessionUser) -> None:
        assert _befehl(mitglied, sitzungen.ANLEGEN, **_sitzung(a["mg_rat"])).status_code == 200
        assert _befehl(mitglied, sitzungen.ANLEGEN, **_sitzung(a["sg_rat"])).status_code == 403
        verlegt = _befehl(mitglied, sitzungen.AENDERN, meeting=str(a["mg_oe"].pk), organization=str(a["sg_rat"].pk))
        assert verlegt.status_code == 403
        a["mg_oe"].refresh_from_db()
        assert a["mg_oe"].organization_id == a["mg_rat"].pk
        # Der Name ist verschlüsselt (#1695): im Speicher verglichen
        assert [m.name for m in SessionMeeting.objects.all()].count("Neue Sitzung") == 1

    def test_gemeinsame_sitzung_nur_mit_eigenen_gremien(self, a: dict[str, Any], mitglied: SessionUser) -> None:
        """Ein eigenes Gremium öffnet nicht den Weg in ein fremdes."""
        for gremium, erwartet in ((a["mg_ausschuss"], 200), (a["sg_rat"], 403)):
            antwort = _befehl(
                mitglied, sitzungen.ANLEGEN, **_sitzung(a["mg_rat"], joint_organizations=[str(gremium.pk)])
            )
            assert antwort.status_code == erwartet, gremium.name
        dazu = _befehl(
            mitglied, sitzungen.AENDERN, meeting=str(a["mg_oe"].pk), joint_organizations=[str(a["sg_rat"].pk)]
        )
        assert dazu.status_code == 403 and not a["mg_oe"].joint_organizations.exists()

    def test_terminserie_nur_fuer_eigene_gremien(self, tenant: SessionTenant, a: dict[str, Any]) -> None:
        konto = _person(tenant, ("sitzung.sehen", "sitzung.planen"), "koerperschaft", a["mg"].pk)
        heute = timezone.localdate()
        serie = {
            "rhythm": "monthly_1",
            "weekday": 1,
            "time": "18:00",
            "date_from": (heute + timedelta(days=1)).isoformat(),
            "date_to": (heute + timedelta(days=90)).isoformat(),
        }
        assert {o.pk for o in _seite(konto, "meeting_plan").context["organizations"]} == {
            a["mg_rat"].pk,
            a["mg_ausschuss"].pk,
        }
        vorher = SessionMeeting.objects.filter(organization=a["sg_rat"]).count()
        assert _befehl(konto, sitzungen.SERIE, organization=str(a["sg_rat"].pk), **serie).status_code == 403
        assert SessionMeeting.objects.filter(organization=a["sg_rat"]).count() == vorher
        assert _befehl(konto, sitzungen.SERIE, organization=str(a["mg_rat"].pk), **serie).status_code == 200

    def test_formular_und_kalender_bieten_nur_eigene_gremien(self, a: dict[str, Any], mitglied: SessionUser) -> None:
        eigene = {a["mg_rat"].pk, a["mg_ausschuss"].pk}
        form = _seite(mitglied, "meeting_create").context["form"]
        assert {o.pk for o in form.fields["organization"].queryset} == eigene
        assert {o.pk for o in form.fields["joint_organizations"].queryset} == eigene

    def test_gemeinsame_sitzung_mit_einem_fremden_gremium_bearbeiten(
        self, tenant: SessionTenant, a: dict[str, Any]
    ) -> None:
        """Das fremde Gremium bleibt beteiligt und wählbar, ein weiteres fremdes kommt nicht dazu."""
        weiteres = SessionOrganization.objects.create(
            tenant=tenant, body=a["mg"], name="Kulturausschuss", organization_type="committee"
        )
        konto = _person(tenant, SITZUNGSDIENST, "gremium", a["mg_rat"].pk)
        a["mg_oe"].joint_organizations.add(a["mg_ausschuss"])
        form = _seite(konto, "meeting_edit", meeting_id=a["mg_oe"].pk).context["form"]
        assert {o.pk for o in form.fields["organization"].queryset} == {a["mg_rat"].pk}
        assert {o.pk for o in form.fields["joint_organizations"].queryset} == {a["mg_rat"].pk, a["mg_ausschuss"].pk}
        beide, dazu = [str(a["mg_ausschuss"].pk)], str(weiteres.pk)
        kennung = str(a["mg_oe"].pk)
        assert _befehl(konto, sitzungen.AENDERN, meeting=kennung, joint_organizations=beide).status_code == 200
        assert _befehl(konto, sitzungen.AENDERN, meeting=kennung, joint_organizations=[*beide, dazu]).status_code == 403

    def test_tagesordnung_cockpit_und_niederschrift(self, a: dict[str, Any], mitglied: SessionUser) -> None:
        for name, erlaubt in (("mg_oe", True), ("sg_oe", False)):
            sitzung = a[name]
            for seite in ("meeting_cockpit", "meeting_invitation", "meeting_invitation_status"):
                status = _seite(mitglied, seite, meeting_id=sitzung.pk).status_code
                assert (status == 200) if erlaubt else status in (403, 404), (name, seite)
            for befehl, inhalt in (
                (tagesordnung.ANLEGEN, {"name": "Radweg", "is_public": True}),
                (niederschriften.ANLEGEN, {}),
            ):
                status = _befehl(mitglied, befehl, meeting=str(sitzung.pk), **inhalt).status_code
                assert (status == 200) if erlaubt else status in (403, 404), (name, befehl)
        assert [t.name for t in SessionAgendaItem.objects.all()].count("Radweg") == 1
        assert list(SessionProtocol.objects.values_list("meeting", flat=True)) == [a["mg_oe"].pk]
        assert _seite(mitglied, "meeting_protocol_edit", meeting_id=a["mg_oe"].pk).status_code == 200

    def test_top_einer_fremden_sitzung(self, tenant: SessionTenant, a: dict[str, Any]) -> None:
        """Mit dem Leserecht überall sichtbar, ändern lässt er sich trotzdem nur im eigenen Bereich."""
        konto = _person(tenant, SITZUNGSDIENST, "koerperschaft", a["mg"].pk, "sitzung.sehen", "sitzung.noe_sehen")
        for top, erwartet in ((a["top_mg_noe"], 200), (a["top_sg_noe"], 403)):
            assert _seite(konto, "agenda_item_edit", item_id=top.pk).status_code == erwartet
            antwort = _befehl(konto, tagesordnung.ABSETZEN, agendaitem=str(top.pk))
            assert antwort.status_code == erwartet, top.name
        assert _senden(konto, "agenda_item_delete", {}, item_id=a["top_sg_noe"].pk).status_code == 403
        assert SessionAgendaItem.objects.filter(pk=a["top_sg_noe"].pk, is_withdrawn=False).exists()

    def test_beschlussregister_und_kontrolle(self, tenant: SessionTenant, a: dict[str, Any]) -> None:
        konto = _person(
            tenant, SITZUNGSDIENST, "koerperschaft", a["mg"].pk, "sitzung.sehen", "sitzung.noe_sehen", "beschluss.sehen"
        )
        SessionAgendaItem.objects.filter(pk__in=[a["top_mg_noe"].pk, a["top_sg_noe"].pk]).update(vote_result="approved")
        eintraege = {i.pk: i for i in _seite(konto, "resolutions").context["items"]}
        assert eintraege[a["top_mg_noe"].pk].can_track and not eintraege[a["top_sg_noe"].pk].can_track
        for top, erwartet in ((a["top_mg_noe"], 200), (a["top_sg_noe"], 403)):
            antwort = _befehl(konto, beschluesse.BESCHLUSSKONTROLLE, agenda_item=str(top.pk), status="in_progress")
            assert antwort.status_code == erwartet, antwort.content

    def test_beschlussregister_zeigt_nur_den_bereich(self, a: dict[str, Any], mitglied: SessionUser) -> None:
        SessionAgendaItem.objects.filter(pk__in=[a["top_mg_noe"].pk, a["top_sg_noe"].pk]).update(vote_result="approved")
        assert [i.pk for i in _seite(mitglied, "resolutions").context["items"]] == [a["top_mg_noe"].pk]
        csv = _seite(mitglied, "resolutions_export_csv").content.decode()
        assert "TOP-MG-NOE" in csv and "TOP-SG-NOE" not in csv

    def test_umlauf(self, tenant: SessionTenant, a: dict[str, Any], mitglied: SessionUser) -> None:
        for gremium, erwartet in ((a["mg_rat"], 200), (a["sg_rat"], 403)):
            antwort = _befehl(
                mitglied,
                abstimmungen.UMLAUF_STARTEN,
                title="Umlauf",
                resolution_text="Der Rat beschließt.",
                organization=str(gremium.pk),
                deadline=(timezone.localdate() + timedelta(days=14)).isoformat(),
                is_public=True,
            )
            assert antwort.status_code == erwartet, antwort.content
        fremd = SessionCircularResolution.objects.create(
            tenant=tenant,
            organization=a["sg_rat"],
            title="Fremd",
            resolution_text="x",
            deadline=timezone.localdate() + timedelta(days=7),
            is_public=True,
        )
        seite = _seite(mitglied, "circulars")
        assert [u.organization_id for u in seite.context["circulars"]] == [a["mg_rat"].pk]
        assert {o.pk for o in seite.context["organizations"]} == {a["mg_rat"].pk, a["mg_ausschuss"].pk}
        assert _seite(mitglied, "circular_detail", circular_id=fremd.pk).status_code in (403, 404)


# =============================================================================
# Stationen: Mitzeichnung und Geschäftsgang
# =============================================================================


class TestStationen:
    def test_mitzeichnen_gilt_am_amt_der_station(self, tenant: SessionTenant, a: dict[str, Any]) -> None:
        konto = _person(tenant, ("vorlage.sehen", "vorlage.mitzeichnen"), "amt", a["hauptamt"].pk)
        zuweisungen.zuweisen(
            konto, _rolle(tenant, "vorlage.sehen"), bereich_art="amt", bereich_kennung=a["hauptamt"].pk, zustaendig=True
        )
        konto = SessionUser.objects.get(pk=konto.pk)
        vorlage = SessionPaper.objects.create(
            tenant=tenant, name="Kreisel", lead_department=a["bauamt"], status="review", reference="K-1"
        )
        eigene = SessionCosignature.objects.create(paper=vorlage, department=a["hauptamt"], order=1)
        fremde = SessionCosignature.objects.create(paper=vorlage, department=a["fachbereich"], order=2)
        # Lesen darf das Amt die Vorlage, an der es eine Station hat, bearbeiten nicht
        assert _seite(konto, "paper_detail", paper_id=vorlage.pk).status_code == 200
        assert [s.pk for s in _seite(konto, "my_cosignatures").context["cosignatures"]] == [eigene.pk]
        assert _befehl(konto, mitzeichnung.MITZEICHNEN, cosignature=str(fremde.pk)).status_code == 403
        assert _befehl(konto, mitzeichnung.MITZEICHNEN, cosignature=str(eigene.pk)).status_code == 200
        assert _befehl(konto, vorlagen.AENDERN, paper=str(vorlage.pk), name="x").status_code == 403

    def test_antrag_lesen_an_der_station_bearbeiten_nur_federfuehrend(
        self, tenant: SessionTenant, a: dict[str, Any], bauamt: SessionUser
    ) -> None:
        def antrag(titel: str, amt: str) -> SessionApplication:
            return SessionApplication.objects.create(tenant=tenant, title=titel, lead_department=a[amt])

        eigener, beteiligt, fremder = (
            antrag("Eigen", "bauamt"),
            antrag("Station", "hauptamt"),
            antrag("Fremd", "hauptamt"),
        )
        SessionApplicationStation.objects.create(application=beteiligt, department=a["bauamt"])
        seite = _seite(bauamt, "applications")
        assert {x.pk for x in seite.context["applications"]} == {eigener.pk, beteiligt.pk}
        for objekt, lesen in ((eigener, 200), (beteiligt, 200), (fremder, 403)):
            assert _seite(bauamt, "application_detail", application_id=objekt.pk).status_code in (
                (lesen,) if lesen == 200 else (403, 404)
            )
        for objekt, erwartet in ((eigener, {200}), (beteiligt, {403}), (fremder, {403, 404})):
            antwort = _befehl(bauamt, antraege.BEARBEITEN, application=str(objekt.pk), processing_notes="Vermerk")
            assert antwort.status_code in erwartet, (objekt.title, antwort.content)

    def test_antrag_in_eine_vorlage_umwandeln(
        self, tenant: SessionTenant, a: dict[str, Any], bauamt: SessionUser
    ) -> None:
        """Das Recht am Antrag öffnet den Weg; ob die neue Vorlage im Bereich liegt, entscheidet der Befehl."""

        def antrag(amt: str) -> SessionApplication:
            return SessionApplication.objects.create(
                tenant=tenant,
                title="Radweg",
                status="accepted",
                lead_department=a[amt],
                target_organization=a["sg_rat"],
            )

        eigener, fremder = antrag("bauamt"), antrag("hauptamt")
        assert _seite(bauamt, "application_convert", application_id=eigener.pk).status_code == 200
        assert _befehl(bauamt, antraege.UMWANDELN, application=str(fremder.pk)).status_code in (403, 404)
        antwort = _befehl(bauamt, antraege.UMWANDELN, application=str(eigener.pk))
        assert antwort.status_code == 200, antwort.content.decode()
        assert SessionPaper.objects.get(pk=antwort.json()["reference"]).lead_department_id == a["bauamt"].pk


# =============================================================================
# Startseite und Suche
# =============================================================================


class TestStartUndSuche:
    def test_start_zeigt_den_eigenen_bereich(self, a: dict[str, Any], bauamt: SessionUser) -> None:
        kontext = _seite(bauamt, "dashboard").context
        assert {v.pk for v in kontext["recent_papers"]} == {a["v_bau_oe"].pk, a["v_sach_noe"].pk}
        assert kontext["can_view_papers"] and not kontext["can_view_meetings"]
        assert "without_content_tiles" not in kontext

    def test_suche_findet_nur_im_bereich(
        self, tenant: SessionTenant, a: dict[str, Any], bauamt: SessionUser, mitglied: SessionUser
    ) -> None:
        for amt in ("bauamt", "hauptamt"):
            SessionApplication.objects.create(tenant=tenant, title=f"Suchwort {amt}", lead_department=a[amt])
        for name in ("mg_oe", "sg_oe"):
            SessionProtocol.objects.create(meeting=a[name], content=f"<p>Suchwort {name}</p>")

        def treffer(konto: SessionUser, wort: str) -> dict[str, list[Any]]:
            client = Client()
            client.force_login(konto.user)
            url = reverse("session:search", args=[tenant.slug])
            return cast(dict[str, list[Any]], client.get(url, {"q": wort}).context["results"])

        assert [x.title for x in treffer(bauamt, "Suchwort")["applications"]] == ["Suchwort bauamt"]
        assert [x.pk for x in treffer(bauamt, "-OE")["papers"]] == [a["v_bau_oe"].pk]
        assert [x.meeting_id for x in treffer(mitglied, "Suchwort")["protocols"]] == [a["mg_oe"].pk]
        assert "papers" not in treffer(mitglied, "-OE") and "meetings" not in treffer(bauamt, "-OE")


# =============================================================================
# Zeitraum, Schalter, Bestand
# =============================================================================


def test_zuweisung_fuer_den_ganzen_mandanten_auf_zeit(tenant: SessionTenant, a: dict[str, Any]) -> None:
    """Vertretung für zwei Wochen: im Zeitraum wie eine Rolle, danach nichts mehr."""
    heute = timezone.localdate()
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    rolle = _rolle(tenant, "vorlage.sehen", "vorlage.bearbeiten")
    zuweisung = zuweisungen.zuweisen(konto, rolle, gueltig_von=heute, gueltig_bis=heute + timedelta(days=14))
    assert _befehl(konto, vorlagen.AENDERN, paper=str(a["v_haupt_oe"].pk), name="Neu").status_code == 200
    type(zuweisung).objects.filter(pk=zuweisung.pk).update(
        valid_from=heute - timedelta(days=9), valid_until=heute - timedelta(days=1)
    )
    konto = SessionUser.objects.get(pk=konto.pk)
    assert _befehl(konto, vorlagen.AENDERN, paper=str(a["v_haupt_oe"].pk), name="Neuer").status_code == 403


def test_ohne_schalter_gelten_zuweisungen_nicht(tenant: SessionTenant, a: dict[str, Any], bauamt: SessionUser) -> None:
    tenant.scoped_permissions_enabled = False
    tenant.save(update_fields=["scoped_permissions_enabled"])
    konto = SessionUser.objects.get(pk=bauamt.pk)
    assert _befehl(konto, vorlagen.AENDERN, paper=str(a["v_bau_oe"].pk), name="Neu").status_code == 403
    assert _seite(konto, "papers").status_code == 403


def test_verwaltung_des_mandanten_bleibt_ohne_bereich(a: dict[str, Any], mitglied: SessionUser, bauamt: Any) -> None:
    """Befehle ohne ``im_bereich`` verlangen ihr Recht im ganzen Mandanten."""
    assert _befehl(bauamt, mitzeichnung.REGEL_ANLEGEN, department=str(a["bauamt"].pk)).status_code == 403
    assert _seite(mitglied, "reports").status_code == 403


def test_befehl_ohne_geprueftes_objekt_ist_abgelehnt(a: dict[str, Any], bauamt: SessionUser) -> None:
    """Vergisst eine Fachfunktion ihr Objekt, bleibt der Weg zu: kein stilles Recht im ganzen Mandanten."""
    recht = "vorlage.bearbeiten"
    kontext = Kontext(cast(Any, None), bauamt.tenant, bauamt, zugriff_fuer(bauamt), frozenset({recht}))
    with pytest.raises(CommandError):
        kontext.abschliessen()
    kontext.bezug(a["mg_oe"])  # eine Sitzung sagt nichts über das Recht an Vorlagen
    with pytest.raises(CommandError):
        kontext.abschliessen()
    kontext.bezug(a["v_bau_oe"])
    kontext.abschliessen()
    with pytest.raises(CommandError):
        kontext.bezug(a["v_haupt_oe"])


def test_zweitfaktor_und_freigabe_zaehlen_die_zuweisung(tenant: SessionTenant, a: dict[str, Any]) -> None:
    konto = _person(tenant, ("vorlage.sehen", "vorlage.freigeben"), "amt", a["bauamt"].pk)

    def getroffen() -> bool:
        return SessionUser.objects.filter(rolle_mit_recht_q("vorlage.freigeben"), pk=konto.pk).exists()

    assert getroffen()
    konto.role_assignments.update(valid_until=timezone.localdate() - timedelta(days=1))
    assert not getroffen()


def test_ein_recht_einer_objektart_oeffnet_keine_andere(tenant: SessionTenant, a: dict[str, Any]) -> None:
    """Sitzungen eines Gremiums bearbeiten heißt nicht, seine Vorlagen zu bearbeiten – und umgekehrt."""
    konto = _person(tenant, SITZUNGSDIENST, "koerperschaft", a["mg"].pk, "vorlage.sehen")
    vorlage = SessionPaper.objects.create(tenant=tenant, name="Kita", body=a["mg"], reference="M-1")
    zugriff = zugriff_fuer(konto)
    assert "sitzung.bearbeiten" in zugriff.an(a["mg_oe"]) and "vorlage.bearbeiten" not in zugriff.an(vorlage)
    assert "sitzung.bearbeiten" not in zugriff.an(a["sg_oe"])
    assert _befehl(konto, vorlagen.AENDERN, paper=str(vorlage.pk), name="x").status_code == 403


# =============================================================================
# Benachrichtigungen
# =============================================================================


def test_freigabe_mail_nur_an_wer_diese_vorlage_freigeben_darf(tenant: SessionTenant, a: dict[str, Any]) -> None:
    rechte = ("vorlage.sehen", "vorlage.noe_sehen", "vorlage.freigeben")
    bau, haupt = (_person(tenant, rechte, "amt", a[amt].pk) for amt in ("bauamt", "hauptamt"))
    adressen = set(paper_mail.approver_emails(tenant, a["v_sach_noe"], None))
    assert bau.user.email in adressen and haupt.user.email not in adressen


def test_dienst_mails_nur_an_wer_die_sitzung_betreut(
    tenant: SessionTenant, a: dict[str, Any], mitglied: SessionUser
) -> None:
    empfaenger = StaffRecipients(tenant, "sitzung.laden")
    assert mitglied.user.email in empfaenger.for_meeting(a["mg_oe"])
    assert mitglied.user.email not in empfaenger.for_meeting(a["sg_oe"])
    # Ohne Bezug auf ein Objekt nur, wer das Recht im ganzen Mandanten hat
    assert mitglied.user.email not in empfaenger.emails()


# =============================================================================
# Vollständigkeit: Jede Seite und jeder Befehl sagt, wie er mit Geltungsbereichen umgeht
# =============================================================================

#: Bleiben beim Recht im ganzen Mandanten, mit Grund
NUR_GANZER_MANDANT: dict[str, str] = {
    "ReportsView": "Auswertung über alle Gremien",
    "ReportCsvExportView": "Auswertung über alle Gremien",
    "ApplicationReportView": "Auswertung über alle Ämter",
    "ApplicationReportCsvView": "Auswertung über alle Ämter",
}
_ABLAGE = "Akten, Ordner und Aktenplan führt die Registratur für den ganzen Mandanten"
BEFEHLE_NUR_GANZER_MANDANT: dict[str, str] = dict.fromkeys(
    (
        "session.file.classify",
        "session.record.create",
        "session.record.delete",
        "session.record.transfer",
        "session.record.update",
        "session.record.upload",
    ),
    _ABLAGE,
)


def test_live_hinweise_nur_im_bereich(a: dict[str, Any], mitglied: SessionUser, bauamt: SessionUser) -> None:
    """Geöffnete Sitzungen und Vorlagen aktualisieren sich auch mit einem Recht nur für ein Gremium oder Amt."""
    sitzung, vorlage = echtzeit.gremiensitzung, echtzeit.vorlage
    eigene = {sitzung(a["mg_oe"].pk), sitzung(a["mg_noe"].pk)}
    fremde = {sitzung(a["sg_oe"].pk), sitzung(a["sg_noe"].pk), vorlage(a["v_bau_oe"].pk)}
    assert themen.erlaubte(mitglied.user, [*eigene, *fremde]) == eigene

    eigene = {vorlage(a["v_bau_oe"].pk), vorlage(a["v_sach_noe"].pk)}
    fremde = {vorlage(a["v_haupt_oe"].pk), vorlage(a["v_haupt_noe"].pk), sitzung(a["mg_oe"].pk)}
    assert themen.erlaubte(bauamt.user, [*eigene, *fremde]) == eigene


def _kennung(recht: str) -> str:
    return recht if recht in katalog.KATALOG else katalog.LEITRECHTE.get(recht, recht)


def _mit_bereich(rechte: Any) -> bool:
    return any(_kennung(recht).split(".", 1)[0] in BEREICHSARTEN for recht in rechte)


def test_jede_seite_mit_bereichsrecht_ist_eingeordnet() -> None:
    def seiten(muster: Any) -> Iterator[type]:
        for eintrag in muster:
            if hasattr(eintrag, "url_patterns"):
                yield from seiten(eintrag.url_patterns)
            elif (klasse := getattr(eintrag.callback, "view_class", None)) and issubclass(klasse, SessionMixin):
                yield klasse

    offen, gefunden = [], set()
    for klasse in set(seiten(get_resolver().url_patterns)):
        rechte = getattr(klasse, "permission_required", None) or ()
        if not _mit_bereich([rechte] if isinstance(rechte, str) else rechte):
            continue
        if klasse.__name__ in NUR_GANZER_MANDANT:
            gefunden.add(klasse.__name__)
            assert not klasse.im_bereich  # type: ignore[attr-defined]
        elif getattr(klasse, "im_bereich", "") not in (AM_OBJEKT, LISTE):
            offen.append(klasse.__name__)
    assert not offen, f"im_bereich setzen oder in NUR_GANZER_MANDANT begründen: {sorted(offen)}"
    assert gefunden == set(NUR_GANZER_MANDANT)


def test_jeder_befehl_mit_bereichsrecht_ist_eingeordnet() -> None:
    mit_bereichsrecht = {name for name, regel in BEFEHLSRECHTE.items() if _mit_bereich(regel.rechte)}
    ohne = {name for name in mit_bereichsrecht if not BEFEHLSRECHTE[name].im_bereich}
    assert ohne == set(BEFEHLE_NUR_GANZER_MANDANT), "im_bereich=True setzen oder hier begründen"
    assert not {name for name, regel in BEFEHLSRECHTE.items() if regel.im_bereich} - mit_bereichsrecht


def test_bezugswege_fuehren_zu_feldern_der_modelle() -> None:
    for name, feld in _BEZUGSWEGE.items():
        ziel = django_apps.get_model("session", name)._meta.get_field(feld).related_model.__name__
        assert ziel in BEZUGSARTEN or ziel in _BEZUGSWEGE, (name, feld, ziel)
    assert {art for arten in BEZUGSARTEN.values() for art in arten} <= set(BEREICHSARTEN)


def test_rollen_der_vorgabe_bleiben_unveraendert(tenant: SessionTenant, a: dict[str, Any]) -> None:
    """Ohne Zuweisung gilt an jedem Objekt genau die Rechtemenge der Rollen, auch bei eingeschaltetem Schalter."""
    for rolle in cast(dict[str, SessionRole], a["rollen"]).values():
        konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
        konto.roles.add(rolle)
        zugriff = zugriff_fuer(SessionUser.objects.get(pk=konto.pk))
        for objekt in (a["v_bau_oe"], a["mg_noe"], a["top_sg_noe"]):
            assert set(zugriff.an(objekt)) == set(zugriff) == set(zugriff.irgendwo_menge), rolle.name
