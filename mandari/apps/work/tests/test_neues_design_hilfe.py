# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hilfe und Support (Issue #951, Teilpaket 4): Tickets, Ticket, Neues Ticket.

Geprüft werden die Seiten, das Nachladen der Nachrichten (SupportTicketMessagesPartialView), die Hinweise des Rahmens
auf der Ticketseite, Rechte und die Bausteine.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.work.support.models import SupportTicket, SupportTicketAttachment, SupportTicketMessage

pytestmark = pytest.mark.django_db

VORLAGEN = Path(settings.BASE_DIR) / "templates" / "work" / "support" / "neu"
RECHTE = ["dashboard.view", "support.view", "support.create"]


@pytest.fixture(autouse=True)
def _medien(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def person(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="vera@example.org")


def _ticket(org: Any, person: Any, betreff: str, status: str = "open", **kwargs: Any) -> SupportTicket:
    ticket = SupportTicket(organization=org, subject=betreff, status=status, created_by=person, **kwargs)
    ticket.set_description_encrypted("Seit gestern fehlt die Sitzung.\nZweite Zeile.")  # type: ignore[attr-defined]
    ticket.save()
    return ticket


@pytest.fixture
def ticket(org: Any, person: Any) -> SupportTicket:
    ticket = _ticket(org, person, "Kalender & Feed", status="waiting", priority="urgent", category="bug")
    stab: Any = UserFactory(email="stab@example.org", is_staff=True)  # type: ignore[no-untyped-call]
    antwort = SupportTicketMessage(ticket=ticket, author_staff=stab)
    antwort.set_content_encrypted("Ist der Ausschuss ausgewählt?")  # type: ignore[attr-defined]
    antwort.save()
    eigene = SupportTicketMessage(ticket=ticket, author_membership=person)
    eigene.set_content_encrypted("Ja.")  # type: ignore[attr-defined]
    eigene.save()
    SupportTicketAttachment.objects.create(
        ticket=ticket,
        file=SimpleUploadedFile("bild.png", b"x"),
        filename="bild.png",
        mime_type="image/png",
        file_size=1,
    )
    SupportTicketAttachment.objects.create(
        ticket=ticket,
        message=eigene,
        file=SimpleUploadedFile("log.txt", b"x"),
        filename="log.txt",
        mime_type="text/plain",
        file_size=1,
    )
    return ticket


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def test_ticketliste(org: Any, person: Any, ticket: SupportTicket, client_for: Any) -> None:
    _ticket(org, person, "Frage", status="closed")
    client = client_for(person.user)
    html = client.get(_url("support", org)).content.decode()
    assert "Kalender &amp; Feed" in html and "Dringend" in html and "Wartet auf Antwort" in html
    assert re.search(r'<select[^>]*name="status"', html)
    assert 'href="mailto:support@mandari.de"' in html
    geschlossen = client.get(_url("support", org), {"status": "closed"}).content.decode()
    assert "Frage" in geschlossen and "Kalender &amp; Feed" not in geschlossen
    leer = client.get(_url("support", org), {"status": "escalated"}).content.decode()
    assert "Keine Tickets mit diesem Status." in leer


def test_neues_ticket(org: Any, person: Any, client_for: Any) -> None:
    html = client_for(person.user).get(_url("support_create", org)).content.decode()
    assert 'x-data="ticketForm"' in html and 'enctype="multipart/form-data"' in html
    assert "Ticket erstellen" in html


def test_ticket_offen_und_geschlossen(org: Any, person: Any, ticket: SupportTicket, client_for: Any) -> None:
    client = client_for(person.user)
    html = client.get(_url("support_detail", org, ticket_id=ticket.id)).content.decode()
    assert "Ist der Ausschuss ausgewählt?" in html and "Kalender &amp; Feed" in html
    assert 'x-data="ticketVerlauf"' in html
    assert "bild.png" in html and "log.txt" in html

    ticket.status = "closed"
    ticket.save(update_fields=["status"])
    geschlossen = client.get(_url("support_detail", org, ticket_id=ticket.id)).content.decode()
    assert 'data-testid="ticket-geschlossen"' in geschlossen


def test_ticketseite_zeigt_hinweise_des_rahmens_nicht_die_nachrichten(
    org: Any, person: Any, ticket: SupportTicket, client_for: Any
) -> None:
    client = client_for(person.user)
    antwort = client.post(_url("support_detail", org, ticket_id=ticket.id), {"action": "reply", "content": "Danke"})
    assert antwort.status_code == 302
    html = client.get(_url("support_detail", org, ticket_id=ticket.id)).content.decode()
    hinweise = json.loads(re.search(r'id="django-messages">(.*?)</script>', html, re.S).group(1))  # type: ignore[union-attr]
    assert [h["message"] for h in hinweise] == ["Ihre Nachricht wurde gesendet."]


def test_nachladen_der_nachrichten(org: Any, person: Any, ticket: SupportTicket, client_for: Any) -> None:
    client = client_for(person.user)
    url = _url("support_messages_partial", org, ticket_id=ticket.id)
    antwort = client.get(url, {"count": 0})
    assert antwort.status_code == 200 and antwort["X-Message-Count"] == "2"
    html = antwort.content.decode()
    assert 'data-testid="ticket-nachrichten"' in html and "log.txt" in html
    assert client.get(url, {"count": 2}).status_code == 204


def test_rechte_je_rolle(org: Any, person: Any, ticket: SupportTicket, make_member: Any, client_for: Any) -> None:
    fremd = make_member(org, RECHTE, email="fremd@example.org")
    ohne = make_member(org, ["dashboard.view"], email="ohne@example.org")
    konto = UserFactory(email="gast@example.org")  # type: ignore[no-untyped-call]
    gast: Any = MembershipFactory(user=konto, organization=org, is_guest=True)  # type: ignore[no-untyped-call]
    seiten = (_url("support", org), _url("support_create", org), _url("support_detail", org, ticket_id=ticket.id))
    for mitglied, erwartet in (
        (person, (200, 200, 200)),
        (fremd, (200, 200, 302)),
        (ohne, (403, 403, 403)),
        (gast, (302, 302, 302)),
    ):
        client = client_for(mitglied.user)
        assert tuple(client.get(url).status_code for url in seiten) == erwartet, mitglied.user.email


def test_vorlagen_ohne_kaesten_chips_und_inline_skript() -> None:
    for datei in sorted(VORLAGEN.glob("*.html")):
        text = datei.read_text(encoding="utf-8")
        assert "rounded-xl" not in text and "rounded-full text-xs" not in text and ' style="' not in text, datei.name
        assert "<script" not in text and "shadow" not in text, datei.name
    for seite in ("liste.html", "neu.html", "ticket.html"):
        text = (VORLAGEN / seite).read_text(encoding="utf-8")
        assert "<c-rahmen.kopfband" in text, seite
    assert '<c-form.datei name="attachments"' in (VORLAGEN / "neu.html").read_text(encoding="utf-8")
    assert '<c-form.datei name="attachments"' in (VORLAGEN / "ticket.html").read_text(encoding="utf-8")
