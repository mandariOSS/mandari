# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Support-Tickets an das Ticketsystem des Betreibers übergeben (Issue #1952).

Geprüft werden die Adressen der Provisioning-API v2 (Schlüssel, Schalter ``WORK_SUPPORT_HELPDESK``, Liste mit Verlauf
und Anlagen, Übergabe genau einmal, Sicherheitsprotokoll), die Sperre der Befehle für übergebene Tickets, der Hinweis
in Work und der Zähler der Verwaltung.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from apps.accounts.models import SecurityAuditLog
from apps.work.admin import support_ticket_badge
from apps.work.befehle import support as befehle
from apps.work.support.models import SupportTicket, SupportTicketAttachment, SupportTicketMessage

from .befehlshilfen import angemeldet, api, meldungen

pytestmark = pytest.mark.django_db

KEY = "test-provisioning-v2-schluessel"
LISTE = "/api/provisioning/v2/support-tickets/"
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def _einstellungen(settings: Any) -> Iterator[None]:
    settings.PROVISIONING_V2_API_KEY = KEY
    settings.PROVISIONING_V2_ALLOWED_NETWORKS = []
    settings.WORK_SUPPORT_HELPDESK = "aktiv"
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def erp() -> Client:
    return Client(HTTP_AUTHORIZATION=f"Bearer {KEY}")


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    mitglied = make_member(org, ["support.view", "support.create"], email="fraktion@example.org")
    mitglied.user.first_name, mitglied.user.last_name = "Ana", "Beispiel"
    mitglied.user.save(update_fields=["first_name", "last_name"])
    return mitglied


def _ticket(org: Any, mitglied: Any, *, status: str = "open", betreff: str = "Export bricht ab") -> SupportTicket:
    neues = SupportTicket(
        organization=org, subject=betreff, created_by=mitglied, status=status, category="bug", priority="high"
    )
    cast(Any, neues).set_description_encrypted("Beim Export erscheint ein Fehler.")
    neues.save()
    return neues


@pytest.fixture
def ticket(org: Any, mitglied: Any) -> SupportTicket:
    return _ticket(org, mitglied)


def _uebergeben(erp: Client, ticket: SupportTicket, nummer: int = 42) -> Any:
    return erp.put(f"{LISTE}{ticket.pk}", data=json.dumps({"helpdesk_ref": nummer}), content_type="application/json")


class TestZugang:
    def test_ohne_schluessel_401(self, ticket: SupportTicket) -> None:
        assert Client().get(LISTE).status_code == 401

    def test_ohne_api_schluessel_unsichtbar(self, settings: Any, erp: Client) -> None:
        settings.PROVISIONING_V2_API_KEY = ""
        assert erp.get(LISTE).status_code == 404

    def test_schalter_aus_404_disabled(self, settings: Any, erp: Client, ticket: SupportTicket) -> None:
        settings.WORK_SUPPORT_HELPDESK = "aus"
        for antwort in (erp.get(LISTE), erp.get(f"{LISTE}{ticket.pk}"), _uebergeben(erp, ticket)):
            assert antwort.status_code == 404
            assert antwort.json() == {"error": "disabled"}
        ticket.refresh_from_db()
        assert ticket.helpdesk_ref is None


class TestListe:
    def test_offene_mit_verlauf_und_anlagen(self, org: Any, mitglied: Any, erp: Client) -> None:
        org.provisioning_ref = "BS-00007"
        org.save(update_fields=["provisioning_ref"])
        ticket = _ticket(org, mitglied)
        nachricht = SupportTicketMessage(ticket=ticket, author_membership=mitglied)
        cast(Any, nachricht).set_content_encrypted("Noch ein Hinweis.")
        nachricht.save()
        SupportTicketAttachment.objects.create(
            ticket=ticket,
            message=nachricht,
            file=SimpleUploadedFile("fehler.pdf", PDF, content_type="application/pdf"),
            filename="fehler.pdf",
            mime_type="application/pdf",
            file_size=len(PDF),
        )
        _ticket(org, mitglied, status="closed", betreff="Erledigt")
        _ticket(org, mitglied, status="resolved", betreff="Gelöst")

        antwort = erp.get(LISTE)

        assert antwort.status_code == 200
        daten = antwort.json()
        assert daten["count"] == daten["pending"] == 1
        [eintrag] = daten["tickets"]
        assert eintrag["id"] == str(ticket.pk)
        assert eintrag["subject"] == "Export bricht ab"
        assert eintrag["description"] == "Beim Export erscheint ein Fehler."
        assert (eintrag["category"], eintrag["priority"], eintrag["status"]) == ("bug", "high", "open")
        assert eintrag["organization"] == {"ref": "BS-00007", "slug": org.slug, "name": org.name}
        assert eintrag["requester"] == {"name": "Ana Beispiel", "email": "fraktion@example.org"}
        [verlauf] = eintrag["messages"]
        assert verlauf["from"] == "customer"
        assert verlauf["text"] == "Noch ein Hinweis."
        assert verlauf["internal"] is False
        [anlage] = eintrag["attachments"]
        assert anlage["filename"] == "fehler.pdf"
        assert anlage["message"] == str(nachricht.pk)
        assert eintrag["helpdesk_ref"] is None

        datei = erp.get(f"{LISTE}{ticket.pk}/attachments/{anlage['id']}")
        assert datei.status_code == 200
        assert b"".join(cast(Any, datei).streaming_content) == PDF

    def test_anlage_nur_zum_eigenen_ticket(self, org: Any, mitglied: Any, erp: Client) -> None:
        erstes, zweites = _ticket(org, mitglied), _ticket(org, mitglied, betreff="Zweites")
        anlage = SupportTicketAttachment.objects.create(
            ticket=erstes,
            file=SimpleUploadedFile("a.pdf", PDF, content_type="application/pdf"),
            filename="a.pdf",
            mime_type="application/pdf",
            file_size=len(PDF),
        )
        assert erp.get(f"{LISTE}{zweites.pk}/attachments/{anlage.pk}").status_code == 404
        assert erp.get(f"{LISTE}kein-ticket/attachments/{anlage.pk}").status_code == 404

    def test_aelteste_zuerst_und_grenze(self, org: Any, mitglied: Any, erp: Client) -> None:
        tickets = [_ticket(org, mitglied, betreff=f"Ticket {nummer}") for nummer in range(3)]

        daten = erp.get(LISTE, {"limit": 2}).json()

        assert [eintrag["id"] for eintrag in daten["tickets"]] == [str(ticket.pk) for ticket in tickets[:2]]
        assert daten["pending"] == 3
        assert erp.get(LISTE, {"limit": "viele"}).status_code == 400


class TestUebergabe:
    def test_genau_einmal_mit_protokoll(self, erp: Client, ticket: SupportTicket) -> None:
        erste = _uebergeben(erp, ticket)

        assert erste.status_code == 200
        assert erste.json()["changed"] is True
        ticket.refresh_from_db()
        assert ticket.helpdesk_ref == 42
        assert ticket.helpdesk_uebergeben_am is not None
        [eintrag] = SecurityAuditLog.objects.filter(event="betrieb")
        assert eintrag.details == {
            "aktion": "support_uebergabe",
            "ticket": str(ticket.pk),
            "organisation": str(ticket.organization_id),
            "helpdesk_ref": 42,
        }
        # Wiederholung ändert nichts, danach erscheint das Ticket nicht mehr in der Liste
        zweite = _uebergeben(erp, ticket)
        assert zweite.status_code == 200
        assert zweite.json()["changed"] is False
        assert SecurityAuditLog.objects.filter(event="betrieb").count() == 1
        assert erp.get(LISTE).json()["tickets"] == []

    def test_andere_nummer_409(self, erp: Client, ticket: SupportTicket) -> None:
        _uebergeben(erp, ticket)

        antwort = _uebergeben(erp, ticket, 43)

        assert antwort.status_code == 409
        assert antwort.json()["error"] == "ref_conflict"
        ticket.refresh_from_db()
        assert ticket.helpdesk_ref == 42

    def test_neue_nachricht_seit_dem_abruf_409(self, erp: Client, ticket: SupportTicket, mitglied: Any) -> None:
        gesehen = len(erp.get(LISTE).json()["tickets"][0]["messages"])
        nachricht = SupportTicketMessage(ticket=ticket, author_membership=mitglied)
        cast(Any, nachricht).set_content_encrypted("Noch eine Frage.")
        nachricht.save()

        def melden(anzahl: int) -> Any:
            koerper = {"helpdesk_ref": 42, "messages_seen": anzahl}
            return erp.put(f"{LISTE}{ticket.pk}", data=json.dumps(koerper), content_type="application/json")

        antwort = melden(gesehen)
        assert antwort.status_code == 409
        assert antwort.json()["error"] == "messages_changed"
        ticket.refresh_from_db()
        assert ticket.helpdesk_ref is None
        assert not SecurityAuditLog.objects.filter(event="betrieb").exists()
        # mit dem neuen Stand klappt es; danach zählt die Anzahl nicht mehr (Wiederholung)
        assert melden(gesehen + 1).json()["changed"] is True
        assert melden(0).status_code == 200

    @pytest.mark.parametrize(
        "koerper",
        [
            {},
            {"helpdesk_ref": "42"},
            {"helpdesk_ref": 0},
            {"helpdesk_ref": True},
            {"helpdesk_ref": 2**31},
            {"helpdesk_ref": 1, "x": 1},
            {"helpdesk_ref": 1, "messages_seen": -1},
            {"helpdesk_ref": 1, "messages_seen": "2"},
        ],
    )
    def test_ungueltige_eingabe_400(self, erp: Client, ticket: SupportTicket, koerper: dict[str, Any]) -> None:
        antwort = erp.put(f"{LISTE}{ticket.pk}", data=json.dumps(koerper), content_type="application/json")

        assert antwort.status_code == 400
        assert antwort.json()["error"] == "validation"

    def test_kaputtes_json_und_unbekanntes_ticket(self, erp: Client, ticket: SupportTicket) -> None:
        kaputt = erp.put(f"{LISTE}{ticket.pk}", data="{", content_type="application/json")
        assert kaputt.status_code == 400
        assert (
            erp.put(
                f"{LISTE}00000000-0000-0000-0000-000000000000",
                data=json.dumps({"helpdesk_ref": 1}),
                content_type="application/json",
            ).status_code
            == 404
        )


class TestWork:
    def test_befehle_lehnen_uebergebenes_ticket_ab(self, org: Any, mitglied: Any, ticket: SupportTicket) -> None:
        ticket.helpdesk_ref = 42
        ticket.save(update_fields=["helpdesk_ref"])

        for befehl, inhalt in (
            (befehle.ANTWORTEN, {"content": "Noch etwas"}),
            (befehle.SCHLIESSEN, {}),
            (befehle.WIEDER_OEFFNEN, {}),
        ):
            antwort = api(mitglied.user, org, befehl, {"support_ticket": str(ticket.pk), **inhalt})
            assert antwort.status_code == 422, befehl
        ticket.refresh_from_db()
        assert ticket.status == "open"
        assert not ticket.messages.exists()

    def test_seite_zeigt_hinweis_statt_antwort(self, org: Any, mitglied: Any, ticket: SupportTicket) -> None:
        ticket.helpdesk_ref = 42
        ticket.save(update_fields=["helpdesk_ref"])
        url = reverse("work:support_detail", kwargs={"org_slug": org.slug, "ticket_id": ticket.pk})

        seite = angemeldet(mitglied.user).get(url)

        inhalt = seite.content.decode()
        assert 'data-testid="ticket-helpdesk"' in inhalt
        assert "unter der Nummer 0042" in inhalt  # wie der Helpdesk sie zeigt
        assert "fraktion@example.org" in inhalt
        assert 'data-testid="ticket-antwort"' not in inhalt
        assert 'value="close"' not in inhalt

        antwort = angemeldet(mitglied.user).post(url, {"action": "reply", "content": "Noch etwas"})
        assert befehle.UEBERGEBEN in meldungen(antwort)

    def test_neues_ticket_nennt_mailweg(self, org: Any, mitglied: Any) -> None:
        url = reverse("work:support_create", kwargs={"org_slug": org.slug})

        assert 'data-testid="ticket-helpdesk-hinweis"' in angemeldet(mitglied.user).get(url).content.decode()

    def test_ohne_schalter_kein_hinweis(self, settings: Any, org: Any, mitglied: Any) -> None:
        settings.WORK_SUPPORT_HELPDESK = "aus"
        url = reverse("work:support_create", kwargs={"org_slug": org.slug})

        assert 'data-testid="ticket-helpdesk-hinweis"' not in angemeldet(mitglied.user).get(url).content.decode()


class TestVerwaltung:
    def test_zaehler_ohne_uebergebene(self, org: Any, mitglied: Any) -> None:
        _ticket(org, mitglied)
        uebergeben = _ticket(org, mitglied, betreff="Übergeben")
        uebergeben.helpdesk_ref = 7
        uebergeben.save(update_fields=["helpdesk_ref"])

        assert cast(Any, support_ticket_badge)(None) == "1"
