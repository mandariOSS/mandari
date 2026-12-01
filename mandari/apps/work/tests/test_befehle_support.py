# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Support-Tickets als Befehle (Issue #1590): anlegen, antworten, schließen, wieder öffnen.

Jeder Befehl aus ``apps/work/befehle/support.py`` läuft auf beiden Wegen: aus den Seiten des Supports und über
``POST /api/mandari/v1/work/<organisation>/befehle/work.support_ticket….``. Geprüft werden Wirkung, Meldungen und
Weiterleitungen wie bisher, Anlagen, verschlüsselte Texte, das Prüfprotokoll mit dem Weg, Rechte und
Mandantentrennung.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle
from apps.work.befehle import support
from apps.work.support.models import SupportTicket, SupportTicketAttachment, SupportTicketMessage

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db

RECHTE = ["support.view", "support.create"]
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="mitglied@example.org")


@pytest.fixture
def ticket(org: Any, mitglied: Any) -> SupportTicket:
    neues = SupportTicket(organization=org, subject="Export bricht ab", created_by=mitglied, status="waiting")
    cast(Any, neues).set_description_encrypted("Beim Export erscheint ein Fehler.")
    neues.save()
    return neues


def _detail(user: Any, org: Any, ticket: SupportTicket, **daten: Any) -> Any:
    url = reverse("work:support_detail", kwargs={"org_slug": org.slug, "ticket_id": ticket.pk})
    return angemeldet(user).post(url, daten)


class TestOberflaeche:
    def test_anlegen_mit_anlagen_und_protokoll(self, org: Any, mitglied: Any) -> None:
        antwort = angemeldet(mitglied.user).post(
            reverse("work:support_create", kwargs={"org_slug": org.slug}),
            {
                "subject": " Export bricht ab ",
                "description": "Beim Export als PDF erscheint ein Fehler.",
                "category": "bug",
                "priority": "high",
                "attachments": [
                    SimpleUploadedFile("fehler.pdf", PDF, content_type="application/pdf"),
                    SimpleUploadedFile("programm.exe", b"MZ", content_type="application/octet-stream"),
                    SimpleUploadedFile("leer.pdf", b"", content_type="application/pdf"),
                ],
            },
        )

        neues = SupportTicket.objects.get(organization=org)
        assert antwort.status_code == 302
        assert antwort["Location"] == reverse(
            "work:support_detail", kwargs={"org_slug": org.slug, "ticket_id": neues.pk}
        )
        assert meldungen(antwort) == ["Ihr Support-Ticket wurde erstellt."]
        assert (neues.subject, neues.category, neues.priority, neues.created_by) == (
            "Export bricht ab",
            "bug",
            "high",
            mitglied,
        )
        assert cast(Any, neues).get_description_decrypted() == "Beim Export als PDF erscheint ein Fehler."
        # Ungeeignete Anlagen (Dateityp, leer) fallen wie bisher weg, das Ticket bleibt
        assert list(SupportTicketAttachment.objects.filter(ticket=neues).values_list("filename", flat=True)) == [
            "fehler.pdf"
        ]
        assert protokoll(org, neues, "create").changes == {"kategorie": "bug", "anlagen": 1, "weg": "oberflaeche"}

    def test_anlegen_ohne_beschreibung(self, org: Any, mitglied: Any) -> None:
        antwort = angemeldet(mitglied.user).post(
            reverse("work:support_create", kwargs={"org_slug": org.slug}), {"subject": "Nur Betreff"}
        )
        assert antwort["Location"] == reverse("work:support_create", kwargs={"org_slug": org.slug})
        assert meldungen(antwort) == [support.PFLICHTFELDER]
        assert not SupportTicket.objects.exists()

    def test_antworten_schliessen_wieder_oeffnen(self, org: Any, mitglied: Any, ticket: SupportTicket) -> None:
        anlage = SimpleUploadedFile("screenshot.pdf", PDF, content_type="application/pdf")
        geantwortet = _detail(
            mitglied.user,
            org,
            ticket,
            action="reply",
            content="Tritt nur bei langen Dokumenten auf.",
            attachments=anlage,
        )
        assert meldungen(geantwortet) == ["Ihre Nachricht wurde gesendet."]
        ticket.refresh_from_db()
        assert ticket.status == "open" and ticket.last_customer_reply_at is not None
        nachricht = SupportTicketMessage.objects.get(ticket=ticket)
        assert cast(Any, nachricht).get_content_decrypted() == "Tritt nur bei langen Dokumenten auf."
        assert SupportTicketAttachment.objects.get(message=nachricht).filename == "screenshot.pdf"

        leer = _detail(mitglied.user, org, ticket, action="reply", content="  ")
        assert meldungen(leer) == [support.NACHRICHT_FEHLT]

        noch_offen = _detail(mitglied.user, org, ticket, action="reopen")
        assert meldungen(noch_offen) == []
        geschlossen = _detail(mitglied.user, org, ticket, action="close")
        assert meldungen(geschlossen) == ["Das Ticket wurde geschlossen."]
        ticket.refresh_from_db()
        assert ticket.status == "closed" and ticket.closed_at is not None
        offen = _detail(mitglied.user, org, ticket, action="reopen")
        assert meldungen(offen) == ["Das Ticket wurde wieder geöffnet."]
        ticket.refresh_from_db()
        assert ticket.status == "open"
        assert ticket.closed_at is None
        assert {e.changes["status"] for e in _eintraege(org, ticket, "status")} == {"closed", "open"}

    def test_fremdes_ticket_bleibt_verschlossen(self, org: Any, ticket: SupportTicket, make_member: Any) -> None:
        andere = make_member(org, RECHTE, email="andere@example.org")
        antwort = _detail(andere.user, org, ticket, action="close")
        assert meldungen(antwort) == ["Sie haben keinen Zugriff auf dieses Ticket."]
        ticket.refresh_from_db()
        assert ticket.status == "waiting"

    def test_formular_traegt_den_idempotenzschluessel(self, org: Any, mitglied: Any) -> None:
        seite = angemeldet(mitglied.user).get(reverse("work:support_create", kwargs={"org_slug": org.slug}))
        assert 'name="idempotency_key"' in seite.content.decode()


def _eintraege(org: Any, objekt: Any, aktion: str) -> Any:
    from apps.work.faction.models import FactionAuditLog

    return FactionAuditLog.objects.filter(organization=org, object_id=objekt.pk, action=aktion)


class TestSchnittstelle:
    def test_anlegen_und_status(self, org: Any, mitglied: Any) -> None:
        angelegt = api(mitglied.user, org, support.ANLEGEN, {"subject": "Frage", "description": "Wie exportiere ich?"})
        assert angelegt.status_code == 201, angelegt.content
        neues = SupportTicket.objects.get(pk=angelegt.json()["aggregate_id"])
        assert (neues.category, neues.priority, neues.status) == ("question", "normal", "open")
        kennung = {"support_ticket": str(neues.pk)}

        assert api(mitglied.user, org, support.SCHLIESSEN, kennung).json()["data"] == {"status": "closed"}
        assert api(mitglied.user, org, support.WIEDER_OEFFNEN, kennung).json()["data"] == {
            "status": "open",
            "reopened": True,
        }
        assert api(mitglied.user, org, support.WIEDER_OEFFNEN, kennung).json()["data"] == {
            "status": "open",
            "reopened": False,
        }

    def test_antworten_mit_token_und_anlage_ohne_datei(self, org: Any, mitglied: Any, ticket: SupportTicket) -> None:
        antwort, anwendung = mit_token(
            mitglied.user, org, support.ANTWORTEN, {"support_ticket": str(ticket.pk), "content": "Aus der App"}
        )
        assert antwort.status_code == 201, antwort.content
        nachricht = SupportTicketMessage.objects.get(pk=antwort.json()["data"]["message"])
        eintrag = protokoll(org, nachricht, "create")
        assert (eintrag.changes["weg"], eintrag.changes["anwendung"]) == ("schnittstelle", anwendung)

        mit_anlage = api(
            mitglied.user,
            org,
            support.ANTWORTEN,
            {
                "support_ticket": str(ticket.pk),
                "content": "Mit Datei",
                "attachments": [{"name": "a.pdf", "size": 10, "sha256": "b" * 64}],
            },
        )
        assert mit_anlage.status_code == 422
        assert mit_anlage.json()["errors"] == [{"pointer": "/attachments/0", "detail": "Datei fehlt"}]


class TestAblehnungen:
    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        lesend = make_member(org, ["support.view"], email="lesend@example.org")
        antwort = api(lesend.user, org, support.ANLEGEN, {"subject": "S", "description": "D"})
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT

    def test_fremdes_ticket_404(self, org: Any, ticket: SupportTicket, make_member: Any) -> None:
        andere = make_member(org, RECHTE, email="andere@example.org")
        antwort = api(andere.user, org, support.SCHLIESSEN, {"support_ticket": str(ticket.pk)})
        assert antwort.status_code == 404 and antwort.json()["detail"] == support.UNBEKANNT

    def test_andere_organisation(self, ticket: SupportTicket, make_member: Any) -> None:
        fremd = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremdes_mitglied = make_member(fremd, RECHTE)
        assert (
            api(fremdes_mitglied.user, fremd, support.SCHLIESSEN, {"support_ticket": str(ticket.pk)}).status_code == 404
        )
        ohne_zugang = api(
            fremdes_mitglied.user, ticket.organization, support.SCHLIESSEN, {"support_ticket": str(ticket.pk)}
        )
        assert ohne_zugang.status_code == 403 and ohne_zugang.json()["detail"] == befehle.KEIN_ZUGANG

    def test_ungueltiger_inhalt_422(self, org: Any, mitglied: Any) -> None:
        falsch = api(mitglied.user, org, support.ANLEGEN, {"subject": "S", "description": "D", "category": "lob"})
        assert falsch.status_code == 422
        leer = api(mitglied.user, org, support.ANLEGEN, {"subject": "S", "description": "  "})
        assert leer.status_code == 422 and leer.json()["detail"] == support.PFLICHTFELDER
        assert not SupportTicket.objects.exists()


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (support.ANLEGEN, support.anlegen),
        (support.ANTWORTEN, support.antworten),
        (support.SCHLIESSEN, support.schliessen),
        (support.WIEDER_OEFFNEN, support.wieder_oeffnen),
    ],
)
def test_ein_weg_je_befehl(name: str, fachfunktion: Any) -> None:
    assert ist_freigegebene_fachfunktion(name, fachfunktion)
