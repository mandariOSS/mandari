# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eingang per Weiterleitung für „Anfrage beantworten“ (Issue #1488, Schritt 5): Adresse je Organisation, nur
Weiterleitungen von Mitgliedern, kein KI-Aufruf beim Eingang, nur die weiterleitende Person sieht die Anfrage, Löschen
nach dem Entwurf, auf Wunsch und nach 30 Tagen. Das Postfach ist ein Ersatz im Speicher; es geht nichts ins Netz.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from email.message import EmailMessage
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common.ki_anbieter import KiEndpunkt
from apps.work.befehle import ris as ris_befehle
from apps.work.ris import eingang, fragen
from apps.work.ris.models import AnfrageEingang, EingegangeneAnfrage
from insight_ai.tests.musterstadt import FakeSuche, baue_musterstadt

pytestmark = pytest.mark.django_db

ADRESSE = "anfragen@mandari.example"


@pytest.fixture(autouse=True)
def _postfach(settings: Any) -> None:
    settings.WORK_ANFRAGEN_ADRESSE = ADRESSE
    settings.WORK_ANFRAGEN_IMAP_HOST = "imap.mandari.example"
    settings.WORK_ANFRAGEN_IMAP_BENUTZER = "anfragen"
    settings.WORK_ANFRAGEN_IMAP_PASSWORT = "geheim"


@pytest.fixture
def neu(org: Any, settings: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Organisation im neuen Rahmen mit freigegebener KI: Ohne sie zeigt „Anfrage beantworten“ kein Formular."""
    settings.KI_ERLAUBTE_HOSTS = ["ki.example.org"]
    endpunkt = KiEndpunkt(
        anbieter="eigener",
        anzeigename="Test",
        verarbeitungsort="EU",
        base_url="https://ki.example.org/v1",
        api_key="test",
        modell="modell",
    )
    monkeypatch.setattr(fragen, "endpunkt", lambda organization, stufe="mittel": endpunkt)
    monkeypatch.setattr("insight_core.services.search_service.get_search_service", lambda: FakeSuche())
    org.body = baue_musterstadt().body
    org.work_new_design = True
    org.ai_enabled = True
    org.save(update_fields=["body", "work_new_design", "ai_enabled"])
    return org


@pytest.fixture
def mitglied(neu: Any, make_member: Any) -> Any:
    return make_member(neu, ["ris.view"], email="mitglied@example.org")


@pytest.fixture
def briefkasten(neu: Any) -> Any:
    return AnfrageEingang.objects.create(organization=neu, kennung="0123456789abcdef0123")


def mail(an: str, von: str = "mitglied@example.org", *, nachricht_id: str = "<1@mail.example>") -> EmailMessage:
    nachricht = EmailMessage()
    nachricht["From"] = f"Mitglied <{von}>"
    nachricht["To"] = an
    nachricht["Subject"] = "WG: Frage zum Radweg"
    nachricht["Message-ID"] = nachricht_id
    nachricht.set_content(
        "---------- Weitergeleitete Nachricht ---------\n"
        "Von: Max Muster <max@example.org>\n"
        "Datum: Mo., 30. Nov. 2026\n"
        "Betreff: Radweg\n\n"
        "Was wurde zum Radweg an der Musterstraße beschlossen? Rufen Sie mich an: 0251 1234567.\n"
    )
    return nachricht


class Postfach:
    """IMAP-Ersatz: liefert die Nachrichten und merkt sich gelöschte."""

    def __init__(self, *nachrichten: EmailMessage) -> None:
        self.nachrichten = {str(i + 1).encode(): n.as_bytes() for i, n in enumerate(nachrichten)}
        self.geloescht: list[bytes] = []

    def select(self, ordner: str) -> Any:
        return "OK", [b"1"]

    def uid(self, befehl: str, *argumente: Any) -> Any:
        if befehl == "SEARCH":
            return "OK", [b" ".join(self.nachrichten)]
        if befehl == "FETCH":
            return "OK", [(b"1 (RFC822 {1}", self.nachrichten[argumente[0]]), b")"]
        if befehl == "STORE":
            self.geloescht.append(argumente[0])
            return "OK", [b""]
        raise AssertionError(befehl)

    def expunge(self) -> Any:
        return "OK", [b""]


def test_adresse_und_kennung(briefkasten: Any) -> None:
    assert eingang.adresse(briefkasten) == "anfragen+0123456789abcdef0123@mandari.example"
    assert eingang.kennung_aus("Anfragen+0123456789ABCDEF0123@Mandari.Example") == "0123456789abcdef0123"
    assert eingang.kennung_aus("anfragen@mandari.example") is None
    assert eingang.kennung_aus("andere+0123456789abcdef0123@mandari.example") is None
    assert eingang.kennung_aus("anfragen+0123456789abcdef0123@fremd.example") is None


def test_abruf_nimmt_nur_weiterleitungen_von_mitgliedern_an(
    neu: Any, mitglied: Any, briefkasten: Any, make_member: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.work.notifications.models import Notification

    ki = []
    monkeypatch.setattr("insight_ai.services.chat_service.process_chat_message", lambda *a, **k: ki.append(a))
    gast = make_member(neu, ["ris.view"], email="gast@example.org")
    gast.is_guest = True
    gast.save(update_fields=["is_guest"])
    ziel = eingang.adresse(briefkasten)
    postfach = Postfach(
        mail(ziel),
        mail(ziel, nachricht_id="<1@mail.example>"),  # dieselbe Nachricht noch einmal
        mail(ziel, von="fremd@example.org", nachricht_id="<2@mail.example>"),
        mail(ziel, von="gast@example.org", nachricht_id="<3@mail.example>"),
        mail("anfragen+ffffffffffffffffffff@mandari.example", nachricht_id="<4@mail.example>"),
    )

    bericht = eingang.abholen(verbindung=postfach)

    assert bericht.angenommen == 1
    assert bericht.abgelehnt == {"schon vorhanden": 1, "kein Mitglied": 2, "unbekannte Adresse": 1}
    # Im Postfach bleibt nichts liegen, und beim Eingang fragt niemand den KI-Dienst
    assert len(postfach.geloescht) == 5 and ki == []
    [anfrage] = EingegangeneAnfrage.objects.all()
    assert anfrage.weitergeleitet_von == mitglied and anfrage.get_betreff_decrypted() == "Frage zum Radweg"
    assert "0251 1234567" in anfrage.get_text_decrypted()  # gespeichert wie empfangen, verschlüsselt
    hinweis = Notification.objects.get(recipient=mitglied)
    assert f"?eingang={anfrage.pk}" in hinweis.link

    # Ausgeschaltet nimmt der Eingang nichts mehr an
    briefkasten.aktiv = False
    briefkasten.save(update_fields=["aktiv"])
    aus = eingang.abholen(verbindung=Postfach(mail(ziel, nachricht_id="<5@mail.example>")))
    assert aus.angenommen == 0 and aus.abgelehnt == {"unbekannte Adresse": 1}


def test_uebernehmen_nur_fuer_die_weiterleitende_person_und_ohne_kontaktdaten(
    neu: Any, mitglied: Any, briefkasten: Any, make_member: Any, client_for: Any
) -> None:
    eingang.abholen(verbindung=Postfach(mail(eingang.adresse(briefkasten))))
    anfrage = EingegangeneAnfrage.objects.get()
    seite = reverse("work:ris_anfrage", kwargs={"org_slug": neu.slug})

    html = client_for(mitglied.user).get(seite, {"eingang": str(anfrage.pk)}).content.decode()
    feld = html[html.index('id="anfrage-text"') : html.index("</textarea>")]
    assert "Was wurde zum Radweg" in feld and "[entfernt]" in feld
    assert "0251 1234567" not in feld and "max@example.org" not in feld and "Weitergeleitete Nachricht" not in feld
    assert f'name="eingang" value="{anfrage.pk}"' in html and 'data-testid="anfrage-eingegangen"' in html

    andere = make_member(neu, ["ris.view"], email="andere@example.org")
    fremd = client_for(andere.user).get(seite, {"eingang": str(anfrage.pk)}).content.decode()
    assert "Was wurde zum Radweg" not in fremd and "Frage zum Radweg" not in fremd


def test_verwerfen_und_aufraeumen(
    neu: Any, mitglied: Any, briefkasten: Any, make_member: Any, client_for: Any, settings: Any
) -> None:
    eingang.abholen(
        verbindung=Postfach(
            mail(eingang.adresse(briefkasten)), mail(eingang.adresse(briefkasten), nachricht_id="<9@x>")
        )
    )
    erste, zweite = EingegangeneAnfrage.objects.order_by("eingegangen_am")
    verwerfen = reverse("work:ris_anfrage_eingang_verwerfen", kwargs={"org_slug": neu.slug})

    andere = make_member(neu, ["ris.view"], email="andere@example.org")
    client_for(andere.user).post(verwerfen, {"eingang": str(erste.pk)})
    assert EingegangeneAnfrage.objects.filter(pk=erste.pk).exists()
    client_for(mitglied.user).post(verwerfen, {"eingang": str(erste.pk)})
    assert not EingegangeneAnfrage.objects.filter(pk=erste.pk).exists()

    EingegangeneAnfrage.objects.filter(pk=zweite.pk).update(eingegangen_am=timezone.now() - timedelta(days=31))
    # Ohne Postfach räumt der Zeitplan nur auf (und geht nicht ins Netz)
    settings.WORK_ANFRAGEN_IMAP_HOST = ""
    ausgabe = StringIO()
    call_command("anfragen_abholen", stdout=ausgabe)
    assert "gelöscht (alt): 1" in ausgabe.getvalue()
    assert not EingegangeneAnfrage.objects.exists()


def test_eingang_einschalten_und_erneuern_nur_mit_verwaltungsrecht(
    neu: Any, mitglied: Any, make_member: Any, client_for: Any, settings: Any
) -> None:
    verwaltung = make_member(neu, ["ris.view", "organization.edit"], email="verwaltung@example.org")
    seite = reverse("work:ris_anfrage", kwargs={"org_slug": neu.slug})
    knopf = reverse("work:ris_anfrage_eingang", kwargs={"org_slug": neu.slug})
    assert 'data-testid="anfrage-eingang-verwalten"' in client_for(verwaltung.user).get(seite).content.decode()
    assert 'data-testid="anfrage-eingang-verwalten"' not in client_for(mitglied.user).get(seite).content.decode()

    client_for(mitglied.user).post(knopf, {"aktiv": "1"})
    assert not AnfrageEingang.objects.exists()
    client_for(verwaltung.user).post(knopf, {"aktiv": "1"})
    vorher = AnfrageEingang.objects.get(organization=neu)
    assert vorher.aktiv and eingang.adresse(vorher) in client_for(mitglied.user).get(seite).content.decode()
    client_for(verwaltung.user).post(knopf, {"aktiv": "1", "erneuern": "1"})
    assert AnfrageEingang.objects.get(organization=neu).kennung != vorher.kennung

    # Über die Schnittstelle dasselbe; ohne eingerichtetes Postfach der Installation 422
    settings.WORK_ANFRAGEN_IMAP_HOST = ""
    client = Client()
    client.force_login(verwaltung.user)
    antwort = client.post(
        f"/api/mandari/v1/work/{neu.slug}/befehle/{ris_befehle.EINGANG_EINSTELLEN}/v1",
        data=json.dumps({"active": False}),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert antwort.status_code == 422 and antwort.json()["detail"] == ris_befehle.KEIN_EINGANG
