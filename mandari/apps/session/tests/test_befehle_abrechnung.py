# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsgeld und Monatspauschalen abrechnen als Befehle (Issue #1589, ``apps/session/befehle/abrechnung.py``).

Beide Wege laufen durch dieselbe Fachfunktion:

- **Oberfläche:** Die Views lesen Zeitraum bzw. Monat und rufen ``ausfuehren``; Meldungen kommen aus der Quittung, die
  Dateien (SEPA, CSV) baut die View danach mit einer Lesefunktion.
- **Schnittstelle:** ``POST /api/mandari/v1/session/<mandant>/befehle/session.allowance.<befehl>/v1`` bzw.
  ``session.monthly_allowance.<befehl>``.

Dazu Vier-Augen-Prinzip, Rechte, Mandantentrennung, Fehler im Inhalt und die Ereignisse ``session.allowance.approved``
und ``session.payment.exported``. Die übrigen Fälle der Oberfläche (Abgleich mit Absage und Anwesenheit, ungültige
Eingaben, Vertretung, Kontoänderung) prüfen die bisherigen Tests, etwa ``test_auswertung_korrekturen.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.common.api.idempotency import FORM_FIELD
from apps.common.feldverschluesselung import aktualisieren_oder_anlegen, filtern, pks_wo
from apps.common.tests.factories import UserFactory
from apps.events.models import Event
from apps.session import befehle
from apps.session.befehle import abrechnung as a
from apps.session.models import (
    SessionAllowance,
    SessionAttendance,
    SessionAuditLog,
    SessionMeeting,
    SessionMonthlyAllowance,
    SessionMonthlyRate,
    SessionOrganization,
    SessionPerson,
    SessionPersonMonthlyRate,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import allowance_service
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
IBAN = "DE89370400440532013000"
IBAN_KASSE = "DE02120300000000202051"


def heute() -> date:
    """Heute, bei jedem Aufruf neu: nicht beim Import rechnen (test_testdaten_ohne_importdatum.py)."""
    return timezone.localdate()


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def konto(tenant: SessionTenant, **rechte: bool) -> tuple[User, SessionUser]:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user, session_user


@dataclass
class Kasse:
    tenant: SessionTenant
    rat: SessionOrganization
    lauf: tuple[User, SessionUser]
    pruefung: tuple[User, SessionUser]
    tag: date

    @property
    def zeitraum(self) -> dict[str, str]:
        """Zeitraum wie im Formular der Oberfläche."""
        return {"from": (self.tag - timedelta(days=3)).isoformat(), "to": (self.tag + timedelta(days=3)).isoformat()}

    @property
    def inhalt(self) -> dict[str, str]:
        """Derselbe Zeitraum als Inhalt eines Befehls."""
        return {"period_start": self.zeitraum["from"], "period_end": self.zeitraum["to"]}

    def anwesend(self, name: str, *, iban: str = IBAN) -> SessionAttendance:
        sitzung = SessionMeeting.objects.filter(tenant=self.tenant).first() or SessionMeeting.objects.create(
            tenant=self.tenant,
            name="Ratssitzung",
            organization=self.rat,
            start=datetime.combine(self.tag, time(18), tzinfo=BERLIN),
        )
        person = SessionPerson.objects.create(tenant=self.tenant, given_name="P", family_name=name)
        if iban:
            cast(Any, person).set_bank_iban_encrypted(iban)
            person.save()
        return SessionAttendance.objects.create(meeting=sitzung, person=person, status="present")

    def pauschale(self, name: str, *, iban: str = IBAN) -> SessionPersonMonthlyRate:
        rate = aktualisieren_oder_anlegen(
            SessionMonthlyRate.objects,
            "name",
            "Fraktionsvorsitz",
            tenant=self.tenant,
            defaults={"amount": Decimal("150.00")},
        )[0]
        person = SessionPerson.objects.create(tenant=self.tenant, given_name="P", family_name=name)
        if iban:
            cast(Any, person).set_bank_iban_encrypted(iban)
            person.save()
        return SessionPersonMonthlyRate.objects.create(person=person, rate=rate)


@pytest.fixture
def kasse() -> Kasse:
    tenant = SessionTenant.objects.create(
        name="Stadt Musterstadt",
        slug="musterstadt",
        settings={"allowances": {"debtor_name": "Stadtkasse", "debtor_iban": IBAN_KASSE}},
    )
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", allowance_amount=Decimal("35.00"))
    return Kasse(
        tenant=tenant,
        rat=rat,
        lauf=konto(tenant, can_manage_allowances=True),
        pruefung=konto(tenant, can_manage_allowances=True),
        tag=heute() - timedelta(days=10),
    )


def monat() -> dict[str, int]:
    """Der laufende Monat als Inhalt der Monatsbefehle, bei jedem Aufruf neu (siehe ``heute``)."""
    tag = heute()
    return {"year": tag.year, "month": tag.month}


def _formular(
    user: User, tenant: SessionTenant, name: str, daten: dict[str, Any], **kwargs: Any
) -> tuple[Any, list[str]]:
    """Formular abschicken, je Aufruf mit eigener Sitzung: Die Meldungen sind die dieser Anfrage."""
    client = Client()
    client.force_login(user)
    response = client.post(reverse(f"session:{name}", kwargs={"tenant_slug": tenant.slug, **kwargs}), daten)
    return response, [str(meldung) for meldung in get_messages(response.wsgi_request)]


def _abruf(user: User, tenant: SessionTenant, name: str, daten: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.get(reverse(f"session:{name}", kwargs={"tenant_slug": tenant.slug}), daten)


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _eintrag(tenant: SessionTenant, aktion: str) -> SessionAuditLog:
    return SessionAuditLog.objects.filter(tenant=tenant, model_name="SessionTenant", action=aktion).latest("seq")


ALLE = [
    (a.LAUF, a.abrechnungslauf),
    (a.GENEHMIGEN, a.genehmigen),
    (a.STORNIEREN, a.stornieren),
    (a.SEPA_EXPORT, a.sepa_export),
    (a.CSV_EXPORT, a.csv_export),
    (a.JAHR_CSV_EXPORT, a.jahr_csv_export),
    (a.MONATSLAUF, a.monatslauf),
    (a.MONAT_GENEHMIGEN, a.monat_genehmigen),
    (a.MONAT_STORNIEREN, a.monat_stornieren),
    (a.MONAT_SEPA_EXPORT, a.monat_sepa_export),
    (a.MONAT_CSV_EXPORT, a.monat_csv_export),
]


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Oberfläche
# =============================================================================


class TestOberflaeche:
    def test_lauf_genehmigung_und_sepa_export(self, kasse: Kasse) -> None:
        kasse.anwesend("Amsel")
        kasse.anwesend("Buchfink", iban="")
        lauf, pruefung = kasse.lauf[0], kasse.pruefung[0]

        antwort, meldungen = _formular(lauf, kasse.tenant, "allowance_generate", kasse.zeitraum)
        assert antwort.status_code == 302 and kasse.zeitraum["from"] in antwort["Location"]
        assert meldungen == [
            "Abrechnungslauf: 2 Position(en) über 70.00 EUR erzeugt (0 bereits abgerechnet, 0 ohne Satz)."
        ]
        eintrag = _eintrag(kasse.tenant, "create")
        assert eintrag.user_id == kasse.lauf[1].pk
        assert eintrag.changes["weg"] == "oberflaeche"
        assert eintrag.changes["abrechnungslauf"]["erzeugt"] == 2

        # Vier-Augen-Prinzip: Wer den Lauf erzeugt hat, genehmigt nicht selbst
        _, meldungen = _formular(lauf, kasse.tenant, "allowance_approve", kasse.zeitraum)
        assert meldungen == [
            "2 Position(en) nicht genehmigt — Vier-Augen-Prinzip: Sie haben den Abrechnungslauf selbst erzeugt oder "
            "das Empfängerkonto geändert."
        ]
        _, meldungen = _formular(pruefung, kasse.tenant, "allowance_approve", kasse.zeitraum)
        assert meldungen == ["2 Position(en) genehmigt."]
        assert set(SessionAllowance.objects.values_list("status", flat=True)) == {"approved"}

        antwort, meldungen = _formular(pruefung, kasse.tenant, "allowance_export_sepa", kasse.zeitraum)
        referenz = f"SG-{heute().year}-0001"
        assert antwort.status_code == 200 and antwort["Content-Type"] == "application/xml"
        assert antwort["Content-Disposition"] == f'attachment; filename="{referenz}-pain001.xml"'
        datei = antwort.content.decode()
        assert f"<MsgId>{referenz}</MsgId>" in datei and IBAN in datei and "<NbOfTxs>1</NbOfTxs>" in datei
        assert meldungen == ["Ohne IBAN übersprungen (Positionen bleiben genehmigt): P Buchfink"]
        bezahlt = SessionAllowance.objects.get(
            attendance__person__in=filtern(SessionPerson.objects, family_name="Amsel")
        )
        offen = SessionAllowance.objects.get(
            attendance__person__in=filtern(SessionPerson.objects, family_name="Buchfink")
        )
        assert (bezahlt.status, bezahlt.export_reference) == ("transferred", referenz)
        assert (offen.status, offen.export_reference) == ("approved", "")
        export = _eintrag(kasse.tenant, "download").changes
        assert export["sitzungsgeld_export"]["referenz"] == referenz
        assert export["sitzungsgeld_export"]["ohne_iban"] == ["P Buchfink"]
        assert export["weg"] == "oberflaeche"

        # Ein zweiter Export findet nur noch die Position ohne IBAN: nichts gekennzeichnet, keine Referenz verbraucht
        antwort, meldungen = _formular(pruefung, kasse.tenant, "allowance_export_sepa", kasse.zeitraum)
        assert antwort.status_code == 302
        assert meldungen == ["SEPA-Export nicht möglich — für keine der Personen ist eine IBAN hinterlegt: P Buchfink"]
        assert SessionAuditLog.objects.filter(tenant=kasse.tenant, action="download").count() == 1

    def test_doppelt_abgeschickt_wirkt_einmal(self, kasse: Kasse) -> None:
        kasse.anwesend("Amsel")
        daten = {**kasse.zeitraum, FORM_FIELD: str(uuid.uuid4())}
        _, erste = _formular(kasse.lauf[0], kasse.tenant, "allowance_generate", daten)
        _, zweite = _formular(kasse.lauf[0], kasse.tenant, "allowance_generate", daten)
        assert (
            erste
            == zweite
            == ["Abrechnungslauf: 1 Position(en) über 35.00 EUR erzeugt (0 bereits abgerechnet, 0 ohne Satz)."]
        )
        assert (
            SessionAuditLog.objects.filter(tenant=kasse.tenant, model_name="SessionTenant", action="create").count()
            == 1
        )

    def test_ohne_auftraggeberkonto_kein_export(self, kasse: Kasse) -> None:
        kasse.tenant.settings = {}
        kasse.tenant.save()
        _, meldungen = _formular(kasse.pruefung[0], kasse.tenant, "allowance_export_sepa", kasse.zeitraum)
        assert meldungen == [allowance_service.debtor_problem({})]

    def test_stornieren(self, kasse: Kasse) -> None:
        anwesenheit = kasse.anwesend("Amsel")
        allowance_service.generate_allowances(kasse.tenant, kasse.tag, kasse.tag, created_by=kasse.lauf[1])
        position = SessionAllowance.objects.get(attendance=anwesenheit)

        antwort, meldungen = _formular(
            kasse.lauf[0], kasse.tenant, "allowance_cancel", kasse.zeitraum, allowance_id=position.pk
        )
        assert antwort.status_code == 302 and kasse.zeitraum["from"] in antwort["Location"]
        assert meldungen == [f"Position für {anwesenheit.person.display_name} ({kasse.tag:%d.%m.%Y}) storniert."]
        position.refresh_from_db()
        assert position.status == "cancelled" and position.notes == allowance_service.MANUAL_CANCEL_NOTE
        storniert = SessionAuditLog.objects.get(
            tenant=kasse.tenant, action="allowance_cancelled", object_id=position.pk
        )
        assert storniert.user_id == kasse.lauf[1].pk

        _, meldungen = _formular(kasse.lauf[0], kasse.tenant, "allowance_cancel", {}, allowance_id=position.pk)
        assert meldungen == [a.POSITION_NICHT_STORNIERBAR]

    def test_csv_und_jahresuebersicht(self, kasse: Kasse) -> None:
        kasse.anwesend("Amsel")
        allowance_service.generate_allowances(kasse.tenant, kasse.tag, kasse.tag, created_by=kasse.lauf[1])
        antwort = _abruf(kasse.lauf[0], kasse.tenant, "allowance_export_csv", kasse.zeitraum)
        assert antwort.status_code == 200 and "Amsel" in antwort.content.decode("utf-8-sig")
        eintrag = _eintrag(kasse.tenant, "download")
        assert eintrag.changes == {
            "sitzungsgeld_export": {
                "format": "csv",
                "zeitraum": f"{kasse.zeitraum['from']} bis {kasse.zeitraum['to']}",
                "positionen": 1,
            },
            "weg": "oberflaeche",
        }

        antwort = _abruf(kasse.lauf[0], kasse.tenant, "allowance_year", {"year": str(kasse.tag.year), "format": "csv"})
        assert antwort.status_code == 200 and "Amsel" in antwort.content.decode("utf-8-sig")
        assert _eintrag(kasse.tenant, "download").changes == {
            "sitzungsgeld_export": {"format": "jahresuebersicht-csv", "jahr": kasse.tag.year},
            "weg": "oberflaeche",
        }

    def test_monatspauschalen(self, kasse: Kasse) -> None:
        kasse.pauschale("Amsel")
        kasse.pauschale("Buchfink", iban="")
        lauf, pruefung = kasse.lauf[0], kasse.pruefung[0]
        zurueck = f"?year={heute().year}&month={heute().month}"

        antwort, meldungen = _formular(lauf, kasse.tenant, "monthly_generate", monat())
        assert antwort["Location"].endswith(zurueck)
        assert meldungen == [f"Monatslauf {heute():%m/%Y}: 2 Posten erzeugt, 0 bereits vorhanden."]
        assert _eintrag(kasse.tenant, "create").changes == {
            "monatslauf": f"{heute():%m/%Y}",
            "neu": 2,
            "weg": "oberflaeche",
        }

        _, meldungen = _formular(lauf, kasse.tenant, "monthly_approve", monat())
        assert meldungen[0].startswith("2 Posten nicht genehmigt: Wer den Monatslauf erzeugt")
        _, meldungen = _formular(pruefung, kasse.tenant, "monthly_approve", monat())
        assert meldungen == [f"2 Posten für {heute():%m/%Y} genehmigt."]
        assert _eintrag(kasse.tenant, "approve").changes == {
            "monat": f"{heute():%m/%Y}",
            "genehmigt": 2,
            "weg": "oberflaeche",
        }

        antwort, _ = _formular(pruefung, kasse.tenant, "monthly_export_csv", monat())
        assert antwort.status_code == 200 and "Buchfink" in antwort.content.decode("utf-8-sig")
        assert _eintrag(kasse.tenant, "download").changes["export"] == "monatspauschalen_csv"

        antwort, meldungen = _formular(pruefung, kasse.tenant, "monthly_export_sepa", monat())
        referenz = f"SG-{heute().year}-0001"
        assert antwort.status_code == 200
        assert antwort["Content-Disposition"] == f'attachment; filename="pauschalen-{heute():%Y-%m}-{referenz}.xml"'
        assert "Monatspauschale" in antwort.content.decode()
        assert meldungen == [
            "Ohne IBAN übersprungen: P Buchfink",
            f"SEPA-Datei {referenz} erstellt (1 Überweisungen) — Posten gelten als übergeben, bis die Zahlung bestätigt ist.",
        ]
        assert _eintrag(kasse.tenant, "download").changes["referenz"] == referenz

        offen = SessionMonthlyAllowance.objects.get(person__in=filtern(SessionPerson.objects, family_name="Buchfink"))
        _, meldungen = _formular(pruefung, kasse.tenant, "monthly_cancel", {"allowance_id": str(offen.pk), **monat()})
        assert meldungen == [f"Posten „Fraktionsvorsitz“ für {offen.person.display_name} ({heute():%m/%Y}) storniert."]
        bezahlt = SessionMonthlyAllowance.objects.get(person__in=filtern(SessionPerson.objects, family_name="Amsel"))
        _, meldungen = _formular(pruefung, kasse.tenant, "monthly_cancel", {"allowance_id": str(bezahlt.pk), **monat()})
        assert meldungen == [a.POSTEN_NICHT_STORNIERBAR]
        assert SessionMonthlyAllowance.objects.get(pk=bezahlt.pk).status == "transferred"


# =============================================================================
# Schnittstelle
# =============================================================================


class TestSchnittstelle:
    def test_lauf_genehmigung_stornierung_und_exporte(self, kasse: Kasse) -> None:
        kasse.anwesend("Amsel")
        kasse.anwesend("Buchfink", iban="")
        lauf, pruefung = kasse.lauf[0], kasse.pruefung[0]

        antwort = api(lauf, kasse.tenant, a.LAUF, {**kasse.inhalt, "organization": str(kasse.rat.pk)})
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {
            "erzeugt": 2,
            "wieder_aufgenommen": 0,
            "storniert": 0,
            "summe": "70.00",
            "uebersprungen_vorhanden": 0,
            "uebersprungen_satz_null": 0,
            "uebersprungen_grenze": 0,
            "ohne_sitzungsende": 0,
            "uebersprungen_zu_hoch": 0,
            "profil_nicht_lesbar": 0,
            "zu_hoch": [],
        }
        # Mit der Browser-Sitzung gilt der Weg als Oberfläche; Anwendungen mit Access-Token prüft test_befehle_textbausteine
        assert _eintrag(kasse.tenant, "create").user_id == kasse.lauf[1].pk

        gesperrt = api(lauf, kasse.tenant, a.GENEHMIGEN, kasse.inhalt)
        assert gesperrt.json()["data"] == {
            "genehmigt": 0,
            "vier_augen_gesperrt": 2,
            "nachweis_fehlt": 0,
            "storniert": 0,
        }
        genehmigt = api(pruefung, kasse.tenant, a.GENEHMIGEN, kasse.inhalt)
        assert genehmigt.status_code == 201 and genehmigt.json()["data"]["genehmigt"] == 2

        csv = api(pruefung, kasse.tenant, a.CSV_EXPORT, {**kasse.inhalt, "status": "approved"})
        assert csv.status_code == 201 and csv.json()["data"] == {"positionen": 2}

        export = api(pruefung, kasse.tenant, a.SEPA_EXPORT, kasse.inhalt)
        assert export.status_code == 201, export.content
        buchfink = SessionPerson.objects.get(
            pk__in=pks_wo(SessionPerson.objects.filter(), "family_name", lambda w: w == ("Buchfink"))
        )
        assert export.json()["data"] == {
            "referenz": f"SG-{heute().year}-0001",
            "transaktionen": 1,
            "positionen": 1,
            "summe": "35.00",
            "ohne_iban": [str(buchfink.pk)],
            "storniert": 0,
        }
        # Keine Namen und keine Bankdaten in der Quittung
        assert "Buchfink" not in export.content.decode() and IBAN not in export.content.decode()
        nichts = api(pruefung, kasse.tenant, a.SEPA_EXPORT, kasse.inhalt)
        assert nichts.json()["data"]["referenz"] == "" and nichts.json()["data"]["ohne_iban"] == [str(buchfink.pk)]

        offen = SessionAllowance.objects.get(attendance__person=buchfink)
        assert api(pruefung, kasse.tenant, a.STORNIEREN, {"allowance": str(offen.pk)}).status_code == 201
        assert SessionAllowance.objects.get(pk=offen.pk).status == "cancelled"
        bezahlt = SessionAllowance.objects.get(status="transferred")
        abgelehnt = api(pruefung, kasse.tenant, a.STORNIEREN, {"allowance": str(bezahlt.pk)})
        assert abgelehnt.status_code == 409 and abgelehnt.json()["detail"] == a.POSITION_NICHT_STORNIERBAR

        jahr = api(pruefung, kasse.tenant, a.JAHR_CSV_EXPORT, {"year": heute().year})
        assert jahr.status_code == 201 and jahr.json()["data"] == {"jahr": heute().year}

    def test_monatspauschalen(self, kasse: Kasse) -> None:
        kasse.pauschale("Amsel")
        lauf, pruefung = kasse.lauf[0], kasse.pruefung[0]

        antwort = api(lauf, kasse.tenant, a.MONATSLAUF, monat())
        assert antwort.status_code == 201 and antwort.json()["data"] == {"erzeugt": 1, "vorhanden": 0}
        assert api(lauf, kasse.tenant, a.MONATSLAUF, monat()).json()["data"] == {"erzeugt": 0, "vorhanden": 1}
        genehmigt = api(pruefung, kasse.tenant, a.MONAT_GENEHMIGEN, monat())
        assert genehmigt.json()["data"] == {"genehmigt": 1, "vier_augen_gesperrt": 0}
        assert api(pruefung, kasse.tenant, a.MONAT_CSV_EXPORT, monat()).json()["data"] == {"positionen": 1}

        export = api(pruefung, kasse.tenant, a.MONAT_SEPA_EXPORT, monat())
        assert export.status_code == 201
        assert export.json()["data"]["referenz"] == f"SG-{heute().year}-0001"
        posten = SessionMonthlyAllowance.objects.get()
        assert (posten.status, posten.export_reference) == ("transferred", f"SG-{heute().year}-0001")
        # Die Lesefunktion baut dieselbe Datei aus den gekennzeichneten Posten
        datei = allowance_service.exported_sepa_xml(kasse.tenant, posten.export_reference, kind="pauschale")
        assert IBAN in datei.decode() and "Monatspauschale" in datei.decode()

        abgelehnt = api(pruefung, kasse.tenant, a.MONAT_STORNIEREN, {"monthly_allowance": str(posten.pk)})
        assert abgelehnt.status_code == 409 and abgelehnt.json()["detail"] == a.POSTEN_NICHT_STORNIERBAR

    def test_ohne_auftraggeberkonto_409(self, kasse: Kasse) -> None:
        kasse.tenant.settings = {"allowances": {"debtor_iban": "DE00 1234"}}
        kasse.tenant.save()
        for befehl, inhalt in ((a.SEPA_EXPORT, kasse.inhalt), (a.MONAT_SEPA_EXPORT, monat())):
            antwort = api(kasse.pruefung[0], kasse.tenant, befehl, inhalt)
            assert antwort.status_code == 409, befehl
            assert antwort.json()["detail"].startswith("SEPA-Export nicht möglich — IBAN oder BIC")


# =============================================================================
# Ablehnungen
# =============================================================================


def _inhalte(kasse: Kasse) -> dict[str, dict[str, Any]]:
    """Gültiger Inhalt je Befehl."""
    return {
        a.LAUF: kasse.inhalt,
        a.GENEHMIGEN: kasse.inhalt,
        a.STORNIEREN: {"allowance": str(uuid.uuid4())},
        a.SEPA_EXPORT: kasse.inhalt,
        a.CSV_EXPORT: kasse.inhalt,
        a.JAHR_CSV_EXPORT: {"year": heute().year},
        a.MONATSLAUF: monat(),
        a.MONAT_GENEHMIGEN: monat(),
        a.MONAT_STORNIEREN: {"monthly_allowance": str(uuid.uuid4())},
        a.MONAT_SEPA_EXPORT: monat(),
        a.MONAT_CSV_EXPORT: monat(),
    }


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ohne_recht_403(kasse: Kasse, name: str) -> None:
    kasse.anwesend("Amsel")
    leser = konto(kasse.tenant, can_view_meetings=True)[0]
    antwort = api(leser, kasse.tenant, name, _inhalte(kasse)[name])
    assert antwort.status_code == 403, antwort.content
    assert not SessionAllowance.objects.exists() and not SessionMonthlyAllowance.objects.exists()
    assert not SessionAuditLog.objects.filter(tenant=kasse.tenant, model_name="SessionTenant").exists()


def test_objekte_anderer_mandanten_404(kasse: Kasse) -> None:
    anwesenheit = kasse.anwesend("Amsel")
    position = SessionAllowance.objects.create(attendance=anwesenheit, amount=Decimal("35.00"))
    zuordnung = kasse.pauschale("Buchfink")
    posten = SessionMonthlyAllowance.objects.create(
        tenant=kasse.tenant, person=zuordnung.person, rate=zuordnung.rate, period=heute().replace(day=1), amount=1
    )
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    fremde_kasse = konto(fremd, can_manage_allowances=True)[0]

    assert api(fremde_kasse, fremd, a.STORNIEREN, {"allowance": str(position.pk)}).status_code == 404
    assert api(fremde_kasse, fremd, a.MONAT_STORNIEREN, {"monthly_allowance": str(posten.pk)}).status_code == 404
    for befehl in (a.LAUF, a.GENEHMIGEN, a.SEPA_EXPORT):
        antwort = api(fremde_kasse, fremd, befehl, {**kasse.inhalt, "organization": str(kasse.rat.pk)})
        assert antwort.status_code == 404 and antwort.json()["detail"] == a.GREMIUM_UNBEKANNT, befehl
    position.refresh_from_db()
    posten.refresh_from_db()
    assert position.status == "pending" and posten.status == "pending"


def test_ungueltiger_inhalt_422(kasse: Kasse) -> None:
    kasse.anwesend("Amsel")
    rueckwaerts = {"period_start": kasse.inhalt["period_end"], "period_end": kasse.inhalt["period_start"]}
    for befehl, meldung in ((a.LAUF, a.ZEITRAUM_LAUF), (a.GENEHMIGEN, a.ZEITRAUM_GENEHMIGUNG)):
        antwort = api(kasse.lauf[0], kasse.tenant, befehl, rueckwaerts)
        assert antwort.status_code == 422 and antwort.json()["detail"] == meldung
        assert antwort.json()["errors"][0]["pointer"] == "/period_end"

    for befehl, inhalt in (
        (a.MONATSLAUF, {"year": heute().year, "month": 13}),
        (a.MONATSLAUF, {"year": 1999, "month": 1}),
        (a.CSV_EXPORT, {**kasse.inhalt, "status": "irgendwas"}),
        (a.LAUF, {"period_start": "gestern", "period_end": kasse.inhalt["period_end"]}),
        (a.STORNIEREN, {"allowance": "keine-kennung"}),
    ):
        antwort = api(kasse.lauf[0], kasse.tenant, befehl, inhalt)
        assert antwort.status_code == 422, (befehl, inhalt)
    assert not SessionAllowance.objects.exists() and not SessionMonthlyAllowance.objects.exists()


def test_oberflaeche_meldet_ungueltige_eingaben_wie_bisher(kasse: Kasse) -> None:
    rueckwaerts = {"from": kasse.zeitraum["to"], "to": kasse.zeitraum["from"]}
    _, meldungen = _formular(kasse.lauf[0], kasse.tenant, "allowance_generate", rueckwaerts)
    assert meldungen == ["Ungültiger Zeitraum für den Abrechnungslauf."]
    _, meldungen = _formular(kasse.lauf[0], kasse.tenant, "monthly_generate", {"year": "2025", "month": "13"})
    assert meldungen[0].startswith("Ungültiger Abrechnungsmonat")
    leser = konto(kasse.tenant, can_view_meetings=True)[0]
    antwort, _ = _formular(leser, kasse.tenant, "allowance_generate", kasse.zeitraum)
    assert antwort.status_code == 403


# =============================================================================
# Ereignisse
# =============================================================================


def test_ereignisse_genehmigt_und_exportiert(kasse: Kasse) -> None:
    kasse.tenant.hub_events = "aktiv"
    kasse.tenant.save()
    anwesenheit = kasse.anwesend("Amsel")
    zuordnung = kasse.pauschale("Buchfink")
    api(kasse.lauf[0], kasse.tenant, a.LAUF, kasse.inhalt)
    api(kasse.lauf[0], kasse.tenant, a.MONATSLAUF, monat())
    api(kasse.pruefung[0], kasse.tenant, a.GENEHMIGEN, kasse.inhalt)
    api(kasse.pruefung[0], kasse.tenant, a.MONAT_GENEHMIGEN, monat())

    position = SessionAllowance.objects.get()
    posten = SessionMonthlyAllowance.objects.get()
    genehmigt = {e.aggregate_id: e for e in Event.objects.filter(type=a.GENEHMIGT)}
    assert set(genehmigt) == {position.pk, posten.pk}
    assert genehmigt[position.pk].payload == {
        "allowance": str(position.pk),
        "person": str(anwesenheit.person_id),
        "kind": "meeting",
        "meeting": str(anwesenheit.meeting_id),
        "position_kind": "sitzungsgeld",
    }
    assert genehmigt[posten.pk].payload == {
        "allowance": str(posten.pk),
        "person": str(zuordnung.person_id),
        "kind": "monthly",
    }
    assert {e.visibility for e in genehmigt.values()} == {"personenbezogen"}
    assert {e.tenant_ref for e in genehmigt.values()} == {f"session:{kasse.tenant.pk}"}
    assert {e.actor_ref for e in genehmigt.values()} == {f"user:{kasse.pruefung[0].pk}"}

    api(kasse.pruefung[0], kasse.tenant, a.SEPA_EXPORT, kasse.inhalt)
    api(kasse.pruefung[0], kasse.tenant, a.MONAT_SEPA_EXPORT, monat())
    exportiert = sorted(Event.objects.filter(type=a.EXPORTIERT), key=lambda e: e.payload["reference"])
    assert [e.payload for e in exportiert] == [
        {"reference": f"SG-{heute().year}-0001", "kind": "sitzungsgeld", "allowances": [str(position.pk)]},
        {"reference": f"SG-{heute().year}-0002", "kind": "pauschale", "allowances": [str(posten.pk)]},
    ]
    assert exportiert[0].aggregate_type == "Export" and exportiert[0].aggregate_id != exportiert[1].aggregate_id


def test_ohne_schalter_keine_ereignisse(kasse: Kasse, settings: Any) -> None:
    settings.SESSION_EVENTS = "aus"
    kasse.anwesend("Amsel")
    api(kasse.lauf[0], kasse.tenant, a.LAUF, kasse.inhalt)
    api(kasse.pruefung[0], kasse.tenant, a.GENEHMIGEN, kasse.inhalt)
    api(kasse.pruefung[0], kasse.tenant, a.SEPA_EXPORT, kasse.inhalt)
    assert SessionAllowance.objects.get().status == "transferred"
    assert not Event.objects.filter(type__in=(a.GENEHMIGT, a.EXPORTIERT)).exists()
