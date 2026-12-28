# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail bei Neuem zu einem Vorgang (Issue #2025, ``services/vorgang_abo.py``): Eintragen mit Bestätigung, höchstens eine
Mail am Tag mit allem Neuen, Abmelden mit Löschen der Adresse, alles hinter ``INSIGHT_VORGANG_MAILS_ENABLED``.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common import mail as mailversand
from apps.common.mail.outbox import VERWORFEN_VOR_VERSAND
from apps.common.models import MailOutbox
from apps.events.task_runner import run_pending
from insight_core import schedules
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlPaper,
    OParlSource,
    VorgangAbo,
)
from insight_core.services import vorgang_abo

pytestmark = pytest.mark.django_db

RIS = "https://ris.beispielstadt.example/oparl/"
ADRESSE = "erika@example.org"


@pytest.fixture(autouse=True)
def _eingeschaltet(settings: Any) -> None:
    settings.INSIGHT_VORGANG_MAILS_ENABLED = True
    cache.clear()


@pytest.fixture
def kommune() -> OParlBody:
    quelle = OParlSource.objects.create(name="Beispielstadt", url=RIS + "system")
    return OParlBody.objects.create(
        external_id=RIS + "body/1", source=quelle, name="Beispielstadt", slug="beispielstadt", is_listed=True
    )


def _vorgang(kommune: OParlBody, nummer: int, name: str) -> OParlPaper:
    return OParlPaper.objects.create(
        external_id=f"{RIS}paper/{nummer}",
        body=kommune,
        reference=f"A/{nummer}/2026",
        name=name,
        paper_type="Antrag",
        date=date(2026, 3, 1),
    )


@pytest.fixture
def brunnen(kommune: OParlBody) -> OParlPaper:
    return _vorgang(kommune, 1, "Mehr Trinkbrunnen für die Innenstadt")


@pytest.fixture
def radweg(kommune: OParlBody) -> OParlPaper:
    return _vorgang(kommune, 2, "Radweg an der Uferstraße")


def _beraten(paper: OParlPaper, wann: datetime, ergebnis: str | None = None) -> OParlMeeting:
    nummer = OParlMeeting.objects.count() + 1
    sitzung = OParlMeeting.objects.create(
        external_id=f"{RIS}meeting/{nummer}", body=paper.body, name="Bauausschuss", start=wann
    )
    punkt = OParlAgendaItem.objects.create(
        external_id=f"{RIS}agenda/{nummer}", meeting=sitzung, number="5", name=paper.name, public=True, result=ergebnis
    )
    OParlConsultation.objects.create(
        external_id=f"{RIS}consultation/{nummer}",
        body=paper.body,
        paper=paper,
        meeting_external_id=sitzung.external_id,
        agenda_item_external_id=punkt.external_id,
    )
    return sitzung


def _dokument(paper: OParlPaper, name: str, wann: date | None = None) -> OParlFile:
    return OParlFile.objects.create(
        external_id=f"{RIS}file/{OParlFile.objects.count() + 1}",
        body=paper.body,
        paper=paper,
        name=name,
        file_date=wann,
    )


def _abo(paper: OParlPaper, adresse: str = ADRESSE) -> VorgangAbo:
    abo, _ = vorgang_abo.eintragen(paper, adresse)
    vorgang_abo.bestaetigen(abo, paper)
    return abo


def _eintragen(paper: OParlPaper, **daten: str) -> Any:
    werte = {"email": ADRESSE, "privacy": "on", **daten}
    return Client().post(reverse("insight_core:insight:vorgang_abo_eintragen", args=[paper.pk]), werte)


def _link(name: str, abo: VorgangAbo) -> str:
    return reverse(f"insight_core:insight:{name}", args=[abo.token])


class TestEintragen:
    def test_ablauf_mit_bestaetigung(self, brunnen: OParlPaper) -> None:
        _dokument(brunnen, "Antragstext", timezone.localdate())
        seite = Client().get(f"/insight/vorgaenge/{brunnen.pk}/").content.decode()
        assert 'id="mail-abo"' in seite and 'href="#mail-abo"' in seite

        antwort = _eintragen(brunnen, email=" Erika@Example.org ")
        assert "Bitte noch bestätigen" in antwort.content.decode()
        abo = VorgangAbo.objects.get()
        assert abo.email == ADRESSE and not abo.confirmed
        assert len(mail.outbox) == 1 and mail.outbox[0].to == [ADRESSE]
        assert _link("vorgang_abo_bestaetigen", abo) in mail.outbox[0].body
        assert "Mehr Trinkbrunnen für die Innenstadt" in mail.outbox[0].body

        # Der Aufruf allein (Vorschau, Mail-Scanner) schaltet nichts ein
        client = Client()
        assert "Ja, E-Mails schicken" in client.get(_link("vorgang_abo_bestaetigen", abo)).content.decode()
        abo.refresh_from_db()
        assert not abo.confirmed
        bestaetigt = client.post(_link("vorgang_abo_bestaetigen", abo))
        assert "Eingeschaltet" in bestaetigt.content.decode() and bestaetigt["Cache-Control"] == "no-store"
        abo.refresh_from_db()
        assert abo.confirmed and abo.confirmed_at
        assert len(abo.gemeldet) == 1, "Das vorhandene Dokument ist keine Neuigkeit"
        assert vorgang_abo.versenden() == 0

    def test_adresse_liegt_nur_verschluesselt(self, brunnen: OParlPaper) -> None:
        _eintragen(brunnen)
        with connection.cursor() as cursor:
            cursor.execute("SELECT email, email_index FROM insight_vorgang_abo")
            roh = str(cursor.fetchone())
        assert ADRESSE not in roh and "erika" not in roh.lower()

    def test_schon_eingetragen_verraet_nichts(self, brunnen: OParlPaper) -> None:
        _abo(brunnen)
        antwort = _eintragen(brunnen)
        assert "Bitte noch bestätigen" in antwort.content.decode()
        assert VorgangAbo.objects.count() == 1 and not mail.outbox

    @pytest.mark.parametrize("daten", [{"email": "keine-adresse"}, {"privacy": ""}])
    def test_ohne_adresse_oder_zustimmung_nichts(self, brunnen: OParlPaper, daten: dict[str, str]) -> None:
        antwort = _eintragen(brunnen, **daten)
        assert antwort.status_code == 400 and "Nicht eingetragen" in antwort.content.decode()
        assert not VorgangAbo.objects.exists() and not mail.outbox

    def test_ausgeschaltet(self, settings: Any, brunnen: OParlPaper) -> None:
        abo = _abo(brunnen)
        settings.INSIGHT_VORGANG_MAILS_ENABLED = False
        assert _eintragen(brunnen).status_code == 404
        assert 'id="mail-abo"' not in Client().get(f"/insight/vorgaenge/{brunnen.pk}/").content.decode()
        _dokument(brunnen, "Stellungnahme", timezone.localdate())
        assert vorgang_abo.versenden() == 0 and not mail.outbox
        # Abmelden geht trotzdem
        Client().post(_link("vorgang_abo_abmelden", abo))
        assert not VorgangAbo.objects.exists()


class TestVersand:
    def test_eine_mail_mit_allem_neuen(self, brunnen: OParlPaper, radweg: OParlPaper) -> None:
        jetzt = timezone.now()
        abos = [_abo(brunnen), _abo(radweg)]
        _abo(radweg, "max@example.org")
        _beraten(brunnen, jetzt + timedelta(days=10))
        _beraten(radweg, jetzt - timedelta(days=1), "einstimmig beschlossen")
        _dokument(radweg, "Stellungnahme", timezone.localdate())

        assert vorgang_abo.versenden() == 2
        eine = next(m for m in mail.outbox if m.to == [ADRESSE])
        assert eine.subject == "Neues zu 2 Vorgängen"
        assert "Mehr Trinkbrunnen" in eine.body and "Radweg an der Uferstraße" in eine.body
        assert "steht auf der Tagesordnung" in eine.body and "einstimmig beschlossen" in eine.body
        assert "Stellungnahme" in eine.body
        assert all(_link("vorgang_abo_abmelden", abo) in eine.body for abo in abos)
        assert eine.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        andere = next(m for m in mail.outbox if m.to == ["max@example.org"])
        assert andere.subject == "Neues zu „Radweg an der Uferstraße“" and "Trinkbrunnen" not in andere.body

        # Alles gemeldet: kein zweites Mal
        assert vorgang_abo.versenden(jetzt + timedelta(days=1)) == 0

    def test_ergebnis_nach_dem_termin_ist_neu(self, brunnen: OParlPaper) -> None:
        jetzt = timezone.now()
        sitzung = _beraten(brunnen, jetzt + timedelta(days=3))
        _abo(brunnen)
        assert vorgang_abo.versenden() == 0, "Der Termin war bei der Bestätigung schon bekannt"
        OParlMeeting.objects.filter(pk=sitzung.pk).update(start=jetzt - timedelta(hours=5))
        OParlAgendaItem.objects.filter(meeting=sitzung).update(result="abgelehnt")
        assert vorgang_abo.versenden() == 1
        assert "abgelehnt" in mail.outbox[0].body

    def test_hoechstens_eine_mail_am_tag_und_nichts_geht_verloren(
        self, brunnen: OParlPaper, radweg: OParlPaper
    ) -> None:
        _abo(brunnen)
        _abo(radweg)
        _dokument(brunnen, "Stellungnahme", timezone.localdate())
        assert vorgang_abo.versenden() == 1
        _dokument(radweg, "Lageplan", timezone.localdate())
        assert vorgang_abo.versenden() == 0
        assert vorgang_abo.versenden(timezone.now() + timedelta(days=1)) == 1
        assert "Lageplan" in mail.outbox[1].body and "Stellungnahme" not in mail.outbox[1].body

    def test_alter_bestand_ist_keine_neuigkeit(self, brunnen: OParlPaper) -> None:
        _abo(brunnen)
        _dokument(brunnen, "Lageplan", timezone.localdate() - timedelta(days=vorgang_abo.NEU_TAGE + 5))
        assert vorgang_abo.versenden() == 0

    def test_unbestaetigt_zurueckgenommen_und_archiv_bleiben_still(
        self, brunnen: OParlPaper, radweg: OParlPaper
    ) -> None:
        vorgang_abo.eintragen(brunnen, ADRESSE)
        _abo(radweg)
        for paper in (brunnen, radweg):
            _dokument(paper, "Stellungnahme", timezone.localdate())
        with patch("insight_core.publication.body_state", return_value=object()):
            assert vorgang_abo.versenden() == 0
        OParlPaper.objects.filter(pk=radweg.pk).update(deleted=True)
        assert vorgang_abo.versenden() == 0 and not mail.outbox

    def test_ein_fehler_haelt_die_uebrigen_nicht_auf(self, brunnen: OParlPaper) -> None:
        _abo(brunnen)
        _abo(brunnen, "max@example.org")
        _dokument(brunnen, "Stellungnahme", timezone.localdate())
        aufrufe: list[Any] = []

        def senden(**angaben: Any) -> bool:
            aufrufe.append(angaben["to"])
            if len(aufrufe) == 1:
                raise OSError("Mailserver weg")
            return mailversand.send(**angaben)

        with patch("insight_core.services.vorgang_abo.mail", SimpleNamespace(send=senden)):
            assert vorgang_abo.versenden() == 1
        # Die gescheiterte kommt beim nächsten Lauf
        assert vorgang_abo.versenden() == 1
        assert {m.to[0] for m in mail.outbox} == {ADRESSE, "max@example.org"}

    def test_tagesgrenze_gilt_nach_einer_abmeldung_weiter(self, brunnen: OParlPaper, radweg: OParlPaper) -> None:
        abo = _abo(brunnen)
        _abo(radweg)
        _dokument(brunnen, "Stellungnahme", timezone.localdate())
        assert vorgang_abo.versenden() == 1
        vorgang_abo.beenden(abo)
        _dokument(radweg, "Gutachten", timezone.localdate())
        assert vorgang_abo.versenden() == 0
        assert vorgang_abo.versenden(timezone.now() + timedelta(days=1)) == 1

    def test_postausgang_verwirft_mails_an_abgemeldete(
        self, settings: Any, brunnen: OParlPaper, radweg: OParlPaper
    ) -> None:
        settings.TASKS = {
            **settings.TASKS,
            "default": {**settings.TASKS["default"], "BACKEND": "apps.events.tasks_backend.JournalBackend"},
        }
        settings.MAIL_QUEUE = [vorgang_abo.KIND]
        _abo(brunnen)
        _abo(radweg)
        bleibt = _abo(brunnen, "max@example.org")
        for paper in (brunnen, radweg):
            _dokument(paper, "Stellungnahme", timezone.localdate())
        assert vorgang_abo.versenden() == 2 and not mail.outbox
        VorgangAbo.objects.exclude(pk=bleibt.pk).delete()
        run_pending()
        assert [m.to for m in mail.outbox] == [["max@example.org"]]
        assert MailOutbox.objects.filter(error_code=VERWORFEN_VOR_VERSAND).count() == 1

    def test_viele_ereignisse_werden_begrenzt(self, brunnen: OParlPaper) -> None:
        _abo(brunnen)
        for n in range(vorgang_abo.JE_VORGANG + 2):
            _dokument(brunnen, f"Anlage {n}", timezone.localdate())
        assert vorgang_abo.versenden() == 1
        assert mail.outbox[0].body.count("Neues Dokument zum Vorgang") == vorgang_abo.JE_VORGANG
        assert "2 weitere Neuigkeiten" in mail.outbox[0].body


class TestAbmelden:
    def test_erst_der_klick_beendet_und_loescht(self, brunnen: OParlPaper, radweg: OParlPaper) -> None:
        abo, anderes = _abo(brunnen), _abo(radweg)
        client = Client()
        assert "Trinkbrunnen" in client.get(_link("vorgang_abo_abmelden", abo)).content.decode()
        assert VorgangAbo.objects.count() == 2
        assert "Abbestellt" in client.post(_link("vorgang_abo_abmelden", abo)).content.decode()
        assert list(VorgangAbo.objects.all()) == [anderes]
        assert "Schon abgemeldet" in client.get(_link("vorgang_abo_abmelden", abo)).content.decode()

    def test_ein_klick_im_mailprogramm_beendet_alle_dieser_adresse(
        self, brunnen: OParlPaper, radweg: OParlPaper
    ) -> None:
        """Auch wenn das Abo, um das es in der Mail geht, schon einzeln beendet ist."""
        abo = _abo(brunnen)
        _abo(radweg)
        fremd = _abo(radweg, "max@example.org")
        _dokument(brunnen, "Stellungnahme", timezone.localdate())
        vorgang_abo.versenden()
        alle = mail.outbox[0].extra_headers["List-Unsubscribe"].strip("<>")
        assert alle in mail.outbox[0].body

        Client().post(_link("vorgang_abo_abmelden", abo))
        assert VorgangAbo.objects.count() == 2
        streng = Client(enforce_csrf_checks=True)
        assert "zu keinem Vorgang mehr" in streng.get(alle).content.decode()
        assert streng.post(alle, {"List-Unsubscribe": "One-Click"}).status_code == 200
        assert list(VorgangAbo.objects.all()) == [fremd]
        for link in (alle, alle.replace("/alle/", "/alle/x")):
            assert "Schon abgemeldet" in streng.post(link).content.decode()
        assert list(VorgangAbo.objects.all()) == [fremd]

    def test_zeitplan_loescht_unbestaetigte(self, settings: Any, brunnen: OParlPaper, radweg: OParlPaper) -> None:
        settings.INSIGHT_VORGANG_MAILS_ENABLED = False
        alt, _ = vorgang_abo.eintragen(brunnen, ADRESSE)
        neu, _ = vorgang_abo.eintragen(radweg, ADRESSE)
        bestaetigt = _abo(brunnen, "max@example.org")
        lange_her = timezone.now() - timedelta(days=vorgang_abo.UNBESTAETIGT_TAGE + 1)
        VorgangAbo.objects.filter(pk__in=[alt.pk, bestaetigt.pk]).update(created_at=lange_her)
        schedules.vorgang_abos_versenden.func()
        assert set(VorgangAbo.objects.all()) == {neu, bestaetigt}
        assert "Link nicht mehr gültig" in Client().get(_link("vorgang_abo_bestaetigen", alt)).content.decode()
