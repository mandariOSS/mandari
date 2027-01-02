# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fraktionssitzung aus Work an den Sitzungsdienst melden (Issue #152): Schritt und Dialog auf der Seite der Sitzung,
Befehl ``session.faction_meeting.submit`` und Abfrage ``session.faction_meeting.report_state``.

Geprüft wird der ganze Weg (bestätigen, melden, ändern, entscheiden), wer melden darf, dass nur bestätigte Anwesende
gemeldet werden, und dass der Schritt ohne Verbindung oder ohne Abrechnung von Fraktionssitzungen fehlt.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from apps.session.models import (
    SessionAPIToken,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionTenant,
)
from apps.session.services import fraktionsmeldung
from apps.tenants.models import Organization
from apps.work.faction import sitzungsdienst
from apps.work.faction.models import FactionAttendance, FactionMeeting
from apps.work.motions.ris_submission import connect_with_token
from hub.abfragen import abfragen
from hub.commands import Command, CommandError, dispatch

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")


@dataclass
class Welt:
    org: Organization
    tenant: SessionTenant
    token: SessionAPIToken
    fraktion: SessionOrganization
    meeting: FactionMeeting
    vorsitz: Any
    rat: Any
    referentin: Any
    personen: dict[Any, SessionPerson]

    @property
    def seite(self) -> str:
        return reverse("work:faction_detail", kwargs={"org_slug": self.org.slug, "meeting_id": self.meeting.pk})

    @property
    def aktion(self) -> str:
        return reverse("work:faction_action", kwargs={"org_slug": self.org.slug, "meeting_id": self.meeting.pk})

    def bestaetigen(self) -> None:
        FactionMeeting.objects.filter(pk=self.meeting.pk).update(attendance_confirmed_at=timezone.now())
        self.meeting.refresh_from_db()

    def formular(self, *mitglieder: Any, **mehr: str) -> dict[str, Any]:
        return {
            "action": "report_attendance",
            "beginn": "18:04",
            "ende": "20:10",
            "art": "gesamt",
            "teilnehmende": [str(m.user_id) for m in mitglieder],
            **mehr,
        }

    def befehl(self, akteur: Any, *konten: Any, **mehr: Any) -> Any:
        inhalt = {
            "submitting_organization": str(self.org.pk),
            "meeting": str(self.meeting.pk),
            "beginn": "18:00",
            "ende": "20:00",
            "teilnehmende": [{"account": str(konto)} for konto in konten],
            **mehr,
        }
        return dispatch(
            Command(
                name=fraktionsmeldung_befehl(),
                version=1,
                body=inhalt,
                tenant_ref=f"session:{self.tenant.pk}",
                actor_ref=f"user:{akteur.user_id}",
                idempotency_key=uuid.uuid4().hex,
            )
        )

    @property
    def meldung(self) -> SessionFraktionssitzung:
        return SessionFraktionssitzung.objects.get(tenant=self.tenant)


def fraktionsmeldung_befehl() -> str:
    return sitzungsdienst.MELDEN


@pytest.fixture
def welt(org: Organization, make_member: Any) -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    fraktion = SessionOrganization.objects.create(tenant=tenant, name="Fraktion Muster", organization_type="faction")
    SessionEntschaedigungsregel.objects.create(
        tenant=tenant, art="sitzungsgeld", anlass="fraktion", betrag=Decimal("25"), gueltig_ab=date(2020, 1, 1)
    )
    vorsitz = make_member(org, [], email="vera@example.org", is_admin=True)
    rat = make_member(org, ["faction.view_public", "protocols.view_public"], email="martin@example.org")
    referentin = make_member(org, ["faction.view_public"], email="rita@example.org")
    personen = {}
    for mitglied, vorname, nachname in ((vorsitz, "Vera", "Beispiel"), (rat, "Martin", "Muster")):
        person = SessionPerson.objects.create(
            tenant=tenant, given_name=vorname, family_name=nachname, account=mitglied.user
        )
        SessionOrganizationMembership.objects.create(organization=fraktion, person=person, role="member")
        personen[mitglied.pk] = person
    for mitglied, vorname, nachname in (
        (vorsitz, "Vera", "Beispiel"),
        (rat, "Martin", "Muster"),
        (referentin, "Rita", "Referentin"),
    ):
        konto = mitglied.user
        konto.first_name, konto.last_name, konto.email_verified = vorname, nachname, True
        konto.save(update_fields=["first_name", "last_name", "email_verified"])
    token, roh = SessionAPIToken.create_token(tenant, "Fraktion Muster", can_submit_applications=True)
    connect_with_token(org, roh, vorsitz)

    gestern = timezone.localdate() - timedelta(days=1)
    start = datetime(gestern.year, gestern.month, gestern.day, 18, 0, tzinfo=BERLIN)
    meeting = FactionMeeting.objects.create(
        organization=org,
        title="Geheimer Titel der Sitzung",
        start=start,
        started_at=start + timedelta(minutes=4),
        end=start + timedelta(hours=2, minutes=10),
        status="completed",
        created_by=vorsitz,
    )
    FactionAttendance.objects.create(meeting=meeting, membership=vorsitz, status="present")
    FactionAttendance.objects.create(
        meeting=meeting, membership=rat, status="present", checked_out_at=start + timedelta(hours=1, minutes=30)
    )
    FactionAttendance.objects.create(meeting=meeting, membership=referentin, status="present")
    FactionAttendance.objects.create(meeting=meeting, is_guest=True, guest_name="Gustav Gast", status="present")
    return Welt(org, tenant, token, fraktion, meeting, vorsitz, rat, referentin, personen)


def test_schritt_erst_nach_der_bestaetigung_und_nur_fuer_den_vorstand(welt: Welt, client_for: Any) -> None:
    vorsitz, rat = client_for(welt.vorsitz.user), client_for(welt.rat.user)
    assert "fs-melden" not in vorsitz.get(welt.seite).content.decode()

    welt.bestaetigen()
    html = vorsitz.get(welt.seite).content.decode()
    assert 'id="fs-melden"' in html
    assert "Teilnahme an den Sitzungsdienst melden" in html  # Infoleiste: nächster Schritt
    assert 'name="beginn" value="18:04"' in html and 'name="ende" value="20:10"' in html
    # Früher ausgecheckt: vorbelegt; Konto ohne Person bei der Verwaltung: genannt, aber nicht wählbar
    assert f'name="abgang-{welt.rat.user_id}" value="19:30"' in html
    assert f'value="{welt.referentin.user_id}"' not in html
    assert "kein Mandatskonto kennt: Rita Referentin." in html
    assert "fs-melden" not in rat.get(welt.seite).content.decode()


def test_melden_aendern_und_entscheidung(welt: Welt, client_for: Any) -> None:
    welt.bestaetigen()
    client = client_for(welt.vorsitz.user)
    antwort = client.post(welt.aktion, welt.formular(welt.vorsitz, welt.rat, **{f"abgang-{welt.rat.user_id}": "19:30"}))
    assert antwort.status_code == 302
    assert [str(m) for m in get_messages(antwort.wsgi_request)] == ["Teilnahme an Stadt Musterstadt gemeldet."]

    meldung = welt.meldung
    assert (meldung.status, meldung.quelle, meldung.fraktion_id) == ("gemeldet", "work", welt.fraktion.pk)
    assert meldung.datum == timezone.localtime(welt.meeting.start).date()
    assert (f"{meldung.beginn:%H:%M}", f"{meldung.ende:%H:%M}", meldung.bezeichnung) == ("18:04", "20:10", "")
    zeiten = {t.person_id: t.abgang and f"{t.abgang:%H:%M}" for t in meldung.teilnahmen.all()}
    assert zeiten == {welt.personen[welt.vorsitz.pk].pk: None, welt.personen[welt.rat.pk].pk: "19:30"}
    html = client.get(welt.seite).content.decode()
    assert "An den Sitzungsdienst gemeldet" in html and "Meldung ändern" in html

    # Zweite Meldung ändert die erste
    client.post(welt.aktion, welt.formular(welt.vorsitz, art="arbeitskreis", bezeichnung="AK Verkehr"))
    meldung = welt.meldung
    assert (meldung.art, meldung.bezeichnung, meldung.teilnahmen.count()) == ("arbeitskreis", "AK Verkehr", 1)

    # Nach der Entscheidung steht sie fest, die Begründung liest der Vorstand hier
    meldung.status, meldung.anmerkung, meldung.entschieden_am = (
        "abgelehnt",
        "Keine Sitzung im Sinne der Satzung",
        timezone.now(),
    )
    meldung.save()
    html = client.get(welt.seite).content.decode()
    assert "Vom Sitzungsdienst abgelehnt" in html and "Keine Sitzung im Sinne der Satzung" in html
    assert "fs-melden" not in html
    antwort = client.post(welt.aktion, welt.formular(welt.vorsitz, welt.rat))
    assert fraktionsmeldung.SCHON_ENTSCHIEDEN in [str(m) for m in get_messages(antwort.wsgi_request)]
    assert welt.meldung.teilnahmen.count() == 1


def test_nur_bestaetigte_anwesende(welt: Welt, make_member: Any) -> None:
    abwesend = make_member(welt.org, ["faction.view_public"], email="nina@example.org")
    with pytest.raises(CommandError) as fehler:
        welt.befehl(welt.vorsitz, welt.vorsitz.user_id)
    assert (fehler.value.problem.status, fehler.value.problem.kind) == (409, "nicht-bestaetigt")

    welt.bestaetigen()
    with pytest.raises(CommandError) as fehler:
        welt.befehl(welt.vorsitz, welt.vorsitz.user_id, abwesend.user_id)
    assert fehler.value.problem.detail == fraktionsmeldung.NICHT_BESTAETIGT
    assert not SessionFraktionssitzung.objects.exists()

    quittung = welt.befehl(welt.vorsitz, welt.vorsitz.user_id, welt.referentin.user_id)
    assert quittung.data["teilnehmende"] == 1
    assert quittung.data["ohne_zuordnung"] == [str(welt.referentin.user_id)]
    with pytest.raises(CommandError) as fehler:
        welt.befehl(welt.vorsitz, welt.referentin.user_id)
    assert fehler.value.problem.detail == fraktionsmeldung.NIEMAND_BEKANNT


def test_wer_melden_darf(welt: Welt, make_member: Any) -> None:
    welt.bestaetigen()
    fremd = Organization.objects.create(name="Andere Fraktion", slug="andere-fraktion")
    fremder_vorsitz = make_member(fremd, [], email="fremd@example.org", is_admin=True)
    for akteur, status in ((welt.rat, 403), (fremder_vorsitz, 404)):
        with pytest.raises(CommandError) as fehler:
            welt.befehl(akteur, welt.vorsitz.user_id)
        assert fehler.value.problem.status == status
    # Eigene Organisation ohne Verbindung zur Verwaltung
    with pytest.raises(CommandError) as fehler:
        welt.befehl(fremder_vorsitz, welt.vorsitz.user_id, submitting_organization=str(fremd.pk))
    assert (fehler.value.problem.status, fehler.value.problem.detail) == (403, fraktionsmeldung.NICHT_VERBUNDEN)
    assert not SessionFraktionssitzung.objects.exists()


def test_fraktion_waehlen_wenn_mehrere_passen(welt: Welt) -> None:
    welt.bestaetigen()
    gruppe = SessionOrganization.objects.create(tenant=welt.tenant, name="Gruppe Mitte", organization_type="group")
    fremde = SessionOrganization.objects.create(tenant=welt.tenant, name="Fraktion Nord", organization_type="faction")
    SessionOrganizationMembership.objects.create(
        organization=gruppe, person=welt.personen[welt.vorsitz.pk], role="member"
    )
    with pytest.raises(CommandError) as fehler:
        welt.befehl(welt.vorsitz, welt.vorsitz.user_id, welt.rat.user_id)
    assert fehler.value.problem.detail == fraktionsmeldung.FRAKTION_WAEHLEN
    with pytest.raises(CommandError) as fehler:
        welt.befehl(welt.vorsitz, welt.vorsitz.user_id, faction=str(fremde.pk))
    assert fehler.value.problem.detail == fraktionsmeldung.FRAKTION_UNBEKANNT
    welt.befehl(welt.vorsitz, welt.vorsitz.user_id, welt.rat.user_id, faction=str(gruppe.pk))
    assert welt.meldung.fraktion_id == gruppe.pk


def test_beendete_mitgliedschaft_zaehlt_nicht(welt: Welt) -> None:
    welt.bestaetigen()
    SessionOrganizationMembership.objects.filter(organization=welt.fraktion).update(
        end_date=timezone.localdate() - timedelta(days=30)
    )
    with pytest.raises(CommandError) as fehler:
        welt.befehl(welt.vorsitz, welt.vorsitz.user_id)
    assert fehler.value.problem.detail == fraktionsmeldung.KEINE_FRAKTION


@pytest.mark.parametrize("grund", ["ohne_regel", "token", "abgelaufen", "nur_gremien"])
def test_ohne_abrechnung_oder_verbindung_kein_schritt(welt: Welt, client_for: Any, grund: str) -> None:
    welt.bestaetigen()
    regeln = SessionEntschaedigungsregel.objects.filter(tenant=welt.tenant)
    if grund == "ohne_regel":
        regeln.delete()
    elif grund == "abgelaufen":
        # Galt bis zum Tag vor der Sitzung
        regeln.update(gueltig_bis=timezone.localdate(welt.meeting.start) - timedelta(days=1))
    elif grund == "nur_gremien":
        regeln.update(anlass="gremium")
    else:
        welt.token.is_active = False
        welt.token.save()
    client = client_for(welt.vorsitz.user)
    html = client.get(welt.seite).content.decode()
    assert "fs-pr-schritte" in html
    assert "fs-melden" not in html and "fs-pr-meldung" not in html
    client.post(welt.aktion, welt.formular(welt.vorsitz))
    assert not SessionFraktionssitzung.objects.exists()


def test_standardsitzungsgeld_der_fraktion_genuegt(welt: Welt) -> None:
    SessionEntschaedigungsregel.objects.all().delete()
    tag = timezone.localdate(welt.meeting.start)
    assert not fraktionsmeldung.nimmt_an(welt.tenant, tag)
    SessionOrganization.objects.filter(pk=welt.fraktion.pk).update(allowance_amount=Decimal("20"))
    assert fraktionsmeldung.nimmt_an(welt.tenant, tag)


def test_regel_zaehlt_am_tag_der_sitzung(welt: Welt) -> None:
    """Die Regel endete am Tag der Sitzung: Wer erst danach meldet, wird trotzdem angenommen und abgerechnet."""
    welt.bestaetigen()
    tag = timezone.localdate(welt.meeting.start)
    SessionEntschaedigungsregel.objects.filter(tenant=welt.tenant).update(gueltig_bis=tag)
    assert not fraktionsmeldung.nimmt_an(welt.tenant, tag + timedelta(days=1))
    welt.befehl(welt.vorsitz, welt.vorsitz.user_id)
    assert welt.meldung.datum == tag


def test_gleichzeitige_erste_meldung_aendert_dieselbe(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zwei Anfragen sehen noch keine Meldung: Die zweite scheitert nicht an der gemeinsamen Kennung."""
    welt.bestaetigen()
    welt.befehl(welt.vorsitz, welt.vorsitz.user_id, welt.rat.user_id)
    gesperrt = fraktionsmeldung._gesperrt
    aufrufe: list[Any] = []

    def erst_nichts(*argumente: Any) -> Any:
        aufrufe.append(argumente)
        return None if len(aufrufe) == 1 else gesperrt(*argumente)

    monkeypatch.setattr(fraktionsmeldung, "_gesperrt", erst_nichts)
    welt.befehl(welt.vorsitz, welt.vorsitz.user_id, beginn="18:30")
    assert len(aufrufe) == 2
    assert (f"{welt.meldung.beginn:%H:%M}", welt.meldung.teilnahmen.count()) == ("18:30", 1)

    # Hat der Sitzungsdienst inzwischen entschieden, gilt das auch hier
    SessionFraktionssitzung.objects.update(status="anerkannt")
    aufrufe.clear()
    with pytest.raises(CommandError) as fehler:
        welt.befehl(welt.vorsitz, welt.vorsitz.user_id, beginn="18:45")
    assert fehler.value.problem.detail == fraktionsmeldung.SCHON_ENTSCHIEDEN


def test_stand_bleibt_sichtbar_wenn_die_verwaltung_nicht_mehr_abrechnet(welt: Welt, client_for: Any) -> None:
    welt.bestaetigen()
    welt.befehl(welt.vorsitz, welt.vorsitz.user_id)
    SessionEntschaedigungsregel.objects.all().delete()
    html = client_for(welt.vorsitz.user).get(welt.seite).content.decode()
    assert "An den Sitzungsdienst gemeldet" in html
    assert "fs-melden" not in html, "Ändern lehnte die Verwaltung ab"


def test_frueher_gegangen_bleibt_fuer_spaeter_gewaehlte_vorbelegt(welt: Welt, client_for: Any) -> None:
    welt.bestaetigen()
    client = client_for(welt.vorsitz.user)
    welt.befehl(welt.vorsitz, welt.vorsitz.user_id)
    assert f'name="abgang-{welt.rat.user_id}" value="19:30"' in client.get(welt.seite).content.decode()
    # Gemeldet ohne Abgang: So steht es auch im Dialog
    welt.befehl(welt.vorsitz, welt.vorsitz.user_id, welt.rat.user_id)
    assert f'name="abgang-{welt.rat.user_id}" value=""' in client.get(welt.seite).content.decode()


def test_vorstand_ohne_protokollrechte_kann_melden(welt: Welt, make_member: Any, client_for: Any) -> None:
    """Wer bestätigen darf, aber weder verwaltet noch protokolliert, sieht die Schritte nicht, die Meldung schon."""
    stellvertretung = make_member(welt.org, ["faction.view_public"], email="stellv@example.org")
    # Rolle aus der Grundausstattung, von der Fraktion auf das Nötigste beschnitten
    rolle = next(rolle for rolle in welt.org.roles.all() if str(rolle.name) == "Stellv. Vorsitz")
    rolle.permissions.clear()
    stellvertretung.roles.add(rolle)
    welt.bestaetigen()
    FactionMeeting.objects.filter(pk=welt.meeting.pk).update(protocol_status="approved", protocol_approved=True)
    html = client_for(stellvertretung.user).get(welt.seite).content.decode()
    assert "fs-pr-schritte" not in html
    assert 'data-testid="fs-pr-meldung"' in html and 'id="fs-melden"' in html


def test_abfrage_nennt_weder_titel_noch_namen(welt: Welt) -> None:
    welt.bestaetigen()
    daten = abfragen(
        "work.factionmeeting.confirmed_attendance",
        {"meeting": str(welt.meeting.pk)},
        mandant=f"org:{welt.org.pk}",
        akteur=f"user:{welt.vorsitz.user_id}",
    )
    assert set(daten) == {"date", "start", "end", "meeting_type", "accounts"}
    assert set(daten["accounts"]) == {str(m.user_id) for m in (welt.vorsitz, welt.rat, welt.referentin)}
    assert "Geheimer" not in str(daten) and "Gustav" not in str(daten)


@pytest.mark.parametrize(
    ("name", "art"),
    [
        ("Fraktionssitzung", ("gesamt", "")),
        ("Vorstandssitzung", ("vorstand", "")),
        ("AK Verkehr", ("arbeitskreis", "AK Verkehr")),
        ("Arbeitskreis Umwelt", ("arbeitskreis", "Arbeitskreis Umwelt")),
    ],
)
def test_art_aus_der_sitzungsart(name: str, art: tuple[str, str]) -> None:
    assert cast(Any, sitzungsdienst)._art(name) == art
