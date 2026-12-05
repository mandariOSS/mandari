# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eingang per Weiterleitung für „Anfrage beantworten“ (Issue #1488, Schritt 5): Adresse je Organisation, nur echte
Weiterleitungen von Mitgliedern, kein KI-Aufruf beim Eingang, bereinigt gespeichert, nur die weiterleitende Person
sieht die Anfrage, Löschen nach dem Entwurf, auf Wunsch und nach 30 Tagen. Das Postfach ist ein Ersatz im Speicher;
es geht nichts ins Netz.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from email.message import EmailMessage
from io import StringIO
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common.ki_anbieter import KiEndpunkt
from apps.work.befehle import ris as ris_befehle
from apps.work.organization.export_service import dsgvo_export_service
from apps.work.ris import anfragen, eingang, fragen
from apps.work.ris.models import AnfrageEingang, EingegangeneAnfrage
from insight_ai.tests.musterstadt import FakeSuche, baue_musterstadt

pytestmark = pytest.mark.django_db

ADRESSE = "anfragen@mandari.example"
KENNUNG = uuid.UUID("0123456789abcdef0123456789abcdef")
PRUEFER = "mail.mandari.example"


@pytest.fixture(autouse=True)
def _postfach(settings: Any) -> None:
    settings.WORK_ANFRAGEN_ADRESSE = ADRESSE
    settings.WORK_ANFRAGEN_IMAP_HOST = "imap.mandari.example"
    settings.WORK_ANFRAGEN_IMAP_BENUTZER = "anfragen"
    settings.WORK_ANFRAGEN_IMAP_PASSWORT = "geheim"
    settings.WORK_ANFRAGEN_PRUEFER = PRUEFER
    cache.clear()


@pytest.fixture
def neu(org: Any, settings: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Organisation im neuen Rahmen mit Kommune und freigegebener KI: Ohne beides zeigt die Seite kein Formular."""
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
    return AnfrageEingang.objects.create(organization=neu, kennung=KENNUNG)


TEXT = (
    "---------- Weitergeleitete Nachricht ---------\n"
    "Von: Max Muster <max@example.org>\n"
    "Datum: Mo., 30. Nov. 2026\n"
    "Betreff: Radweg\n\n"
    "Was wurde zum Radweg an der Musterstraße 12 beschlossen? Rufen Sie mich an: 0251 1234567.\n"
    "> zitierte frühere Nachricht\n"
    "-- \n"
    "Max Muster, Beispielweg 3, 48143 Münster\n"
)


def mail(
    an: str,
    von: str = "mitglied@example.org",
    *,
    nachricht_id: str = "<1@mail.example>",
    echt: bool = True,
    html: bool = False,
    kopf: str = "To",
) -> EmailMessage:
    nachricht = EmailMessage()
    nachricht["From"] = f'"Mitglied, Fraktion" <{von}>'
    nachricht[kopf] = an
    nachricht["Subject"] = "WG: Frage zum Radweg"
    nachricht["Message-ID"] = nachricht_id
    if echt:
        domain = von.rpartition("@")[2]
        nachricht["Authentication-Results"] = f"{PRUEFER}; dkim=pass header.d={domain}; spf=pass"
    else:
        # Eine Kopfzeile eines fremden Servers zählt nicht
        nachricht["Authentication-Results"] = "boese.example; dmarc=pass"
    if html:
        nachricht.set_content("<p>" + TEXT.replace("\n", "<br>") + "</p>", subtype="html")
    else:
        nachricht.set_content(TEXT)
    return nachricht


class Postfach:
    """IMAP-Ersatz: liefert Größe und Inhalt der Nachrichten und merkt sich gelöschte."""

    def __init__(self, *nachrichten: EmailMessage | bytes) -> None:
        self.nachrichten = {
            str(i + 1).encode(): n if isinstance(n, bytes) else n.as_bytes() for i, n in enumerate(nachrichten)
        }
        self.geloescht: list[bytes] = []

    def select(self, ordner: str) -> Any:
        return "OK", [b"1"]

    def uid(self, befehl: str, *argumente: Any) -> Any:
        if befehl == "SEARCH":
            offen = [uid for uid in self.nachrichten if uid not in self.geloescht]
            return "OK", [b" ".join(offen)]
        if befehl == "FETCH" and argumente[1] == "(RFC822.SIZE)":
            groesse = len(self.nachrichten[argumente[0]])
            return "OK", [argumente[0] + b" (UID " + argumente[0] + b" RFC822.SIZE " + str(groesse).encode() + b")"]
        if befehl == "FETCH":
            return "OK", [(b"1 (RFC822 {1}", self.nachrichten[argumente[0]]), b")"]
        if befehl == "STORE":
            self.geloescht.append(argumente[0])
            return "OK", [b""]
        raise AssertionError(befehl)

    def expunge(self) -> Any:
        return "OK", [b""]


def test_adresse_und_kennung(briefkasten: Any) -> None:
    assert eingang.adresse(briefkasten) == f"anfragen+{KENNUNG.hex}@mandari.example"
    assert eingang.kennung_aus(f"Anfragen+{KENNUNG.hex.upper()}@Mandari.Example") == KENNUNG
    assert eingang.kennung_aus("anfragen@mandari.example") is None
    assert eingang.kennung_aus(f"andere+{KENNUNG.hex}@mandari.example") is None
    assert eingang.kennung_aus(f"anfragen+{KENNUNG.hex}@fremd.example") is None
    assert eingang.kennung_aus(f"anfragen+{KENNUNG.hex[:20]}@mandari.example") is None
    # Kennung und Prüfsumme sind UUIDs: kein neues Klartext-Inhaltsfeld (#1695)
    assert isinstance(eingang.neue_kennung(), uuid.UUID)


def test_abruf_nimmt_nur_echte_weiterleitungen_von_mitgliedern_an(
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
        mail(f"Fraktion, Eingang <{ziel}>, andere@example.org"),
        mail(ziel, nachricht_id="<1@mail.example>"),  # dieselbe Nachricht noch einmal
        mail(ziel, von="fremd@example.org", nachricht_id="<2@mail.example>"),
        mail(ziel, von="gast@example.org", nachricht_id="<3@mail.example>"),
        mail("anfragen+ffffffffffffffffffff@mandari.example", nachricht_id="<4@mail.example>"),
        mail(ziel, nachricht_id="<5@mail.example>", echt=False),  # gefälschter Absender
        b"From: mitglied@example.org\r\nTo: " + ziel.encode() + b"\r\n\r\n" + b"x" * (eingang.MAX_GROESSE + 1),
    )

    bericht = eingang.abholen(verbindung=postfach)

    assert bericht.angenommen == 1
    assert bericht.abgelehnt == {
        "schon vorhanden": 1,
        "kein Mitglied": 2,
        "unbekannte Adresse": 1,
        "nicht bestätigt": 1,
        "zu groß": 1,
    }
    # Im Postfach bleibt nichts liegen, und beim Eingang fragt niemand den KI-Dienst
    assert len(postfach.geloescht) == 7 and ki == []
    [anfrage] = EingegangeneAnfrage.objects.all()
    assert anfrage.weitergeleitet_von == mitglied and cast(Any, anfrage).get_betreff_decrypted() == "Frage zum Radweg"
    # Gespeichert wird nur bereinigter Text: ohne Kopfzeilen, Zitat, Signatur, Telefonnummer und Hausnummer
    text = cast(Any, anfrage).get_text_decrypted()
    assert "Was wurde zum Radweg" in text and "[entfernt]" in text
    for weg in ("0251 1234567", "max@example.org", "Weitergeleitete", "zitierte", "Beispielweg", "Musterstraße 12"):
        assert weg not in text
    hinweis = Notification.objects.get(recipient=mitglied)
    assert f"?eingang={anfrage.pk}" in hinweis.link

    # Ausgeschaltet nimmt der Eingang nichts mehr an
    briefkasten.aktiv = False
    briefkasten.save(update_fields=["aktiv"])
    aus = eingang.abholen(verbindung=Postfach(mail(ziel, nachricht_id="<6@mail.example>")))
    assert aus.angenommen == 0 and aus.abgelehnt == {"unbekannte Adresse": 1}


def test_html_und_unteradresse_nur_im_delivered_to(neu: Any, mitglied: Any, briefkasten: Any) -> None:
    bericht = eingang.abholen(verbindung=Postfach(mail(eingang.adresse(briefkasten), html=True, kopf="Delivered-To")))
    assert bericht.angenommen == 1
    assert "Was wurde zum Radweg" in cast(Any, EingegangeneAnfrage.objects.get()).get_text_decrypted()


def test_fehler_mitten_im_abruf_verliert_nichts(
    neu: Any, mitglied: Any, briefkasten: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ziel = eingang.adresse(briefkasten)
    postfach = Postfach(mail(ziel), mail(ziel, nachricht_id="<2@mail.example>"))
    echt_verarbeiten = eingang.verarbeiten
    aufrufe = []

    def einmal_kaputt(nachricht: Any, bericht: Any, **kwargs: Any) -> None:
        aufrufe.append(1)
        if len(aufrufe) == 1:
            raise RuntimeError("Datenbank kurz weg")
        echt_verarbeiten(nachricht, bericht, **kwargs)

    monkeypatch.setattr(eingang, "verarbeiten", einmal_kaputt)
    erster = eingang.abholen(verbindung=postfach)
    assert erster.angenommen == 1 and erster.abgelehnt == {"später erneut": 1}
    assert postfach.geloescht == [b"2"]
    zweiter = eingang.abholen(verbindung=postfach)
    assert zweiter.angenommen == 1 and EingegangeneAnfrage.objects.count() == 2


def gelesen(*koepfe: str) -> EmailMessage:
    """Nachricht so, wie der Abruf sie liest (``email.policy.default``), mit genau diesen Kopfzeilen."""
    import email
    import email.policy

    roh = "\r\n".join([*koepfe, "To: x@mandari.example", "", "Text"]).encode()
    return email.message_from_bytes(roh, policy=email.policy.default)


def test_absender_nur_eindeutig_und_vom_eigenen_server_bestaetigt() -> None:
    gut = f"Authentication-Results: {PRUEFER}; dmarc=pass (p=reject) header.from=example.org"
    nachricht = gelesen('From: "Mitglied, Fraktion" <Mitglied@Example.org>', gut)
    assert eingang._absender(nachricht) == "mitglied@example.org"
    assert eingang.echt(nachricht, "mitglied@example.org")
    # Mehrdeutige Absender liest ein Mailserver womöglich anders als Work: keiner
    for kopf in (
        "From: <mitglied@example.org>@boese.example",
        "From: mitglied@example.org, x@boese.example",
        "From: Gruppe: mitglied@example.org;",
    ):
        assert eingang._absender(gelesen(kopf)) == "", kopf
    assert eingang._absender(gelesen("From: mitglied@example.org", "From: x@boese.example")) == ""
    # DMARC zählt nur für die Domain des Absenders, nur in der obersten Kopfzeile des eigenen Servers, und weder ein
    # Kommentar noch ein Semikolon in Anführungszeichen schleust ein Ergebnis ein
    for koepfe in (
        (f"Authentication-Results: {PRUEFER}; dmarc=pass header.from=boese.example",),
        (f"Authentication-Results: {PRUEFER}; dmarc=fail header.from=example.org", gut),
        (
            f"Authentication-Results: {PRUEFER}; dmarc=fail (dmarc=pass header.from=example.org) header.from=example.org",
        ),
        (f'Authentication-Results: {PRUEFER}; spf=pass smtp.mailfrom="x;dmarc=pass header.from=example.org"',),
        (f"Authentication-Results: {PRUEFER}; dkim=pass header.d=org",),
        ("Authentication-Results: boese.example; dmarc=pass header.from=example.org",),
    ):
        assert not eingang.echt(gelesen("From: mitglied@example.org", *koepfe), "mitglied@example.org"), koepfe
    # Eine fremde Kopfzeile darüber stört nicht; DKIM der Absenderdomain oder einer übergeordneten genügt
    assert eingang.echt(
        gelesen(
            "Authentication-Results: boese.example; dmarc=fail",
            f"Authentication-Results: {PRUEFER}; dkim=pass header.d=example.org",
        ),
        "mitglied@kreis.example.org",
    )


def test_bereinigen_behaelt_die_weitergeleitete_anfrage() -> None:
    # Apple Mail: Die weitergeleitete Nachricht steht zitiert unter „Anfang der weitergeleiteten Nachricht:“
    apple = (
        "Bitte beantworten.\n\nVon meinem iPhone gesendet\n\nAnfang der weitergeleiteten Nachricht:\n\n"
        "> Von: Max Muster <max@example.org>\n> Betreff: Radweg\n>\n> Wann wird der Radweg gebaut?\n"
        ">> ältere Nachricht\n> --\n> Max Muster, Telefon 0251 1234567"
    )
    text = eingang.bereinigen(apple)
    assert "Wann wird der Radweg gebaut?" in text and "Bitte beantworten." in text
    for weg in ("max@example.org", "Betreff", "ältere Nachricht", "Max Muster", "0251"):
        assert weg not in text, weg
    # Eigene Signatur über der Weiterleitung: Sie fällt weg, die weitergeleitete Anfrage nicht
    gmail = (
        "Siehe unten.\n--\nMia Mitglied, Fraktion\n\n---------- Forwarded message ---------\nFrom: Max <max@example.org>\n\n"
        "Wann wird der Radweg gebaut?\n> zitiert\n--\nMax Muster"
    )
    text = eingang.bereinigen(gmail)
    assert "Siehe unten." in text and "Wann wird der Radweg gebaut?" in text
    for weg in ("Mia Mitglied", "max@example.org", "zitiert", "Max Muster"):
        assert weg not in text, weg


def test_ohne_groesse_oder_inhalt_bleibt_die_nachricht_liegen(neu: Any, mitglied: Any, briefkasten: Any) -> None:
    class Stumm(Postfach):
        def uid(self, befehl: str, *argumente: Any) -> Any:
            if befehl == "FETCH":
                return "OK", [None]
            return super().uid(befehl, *argumente)

    postfach = Stumm(mail(eingang.adresse(briefkasten)))
    for _ in range(eingang.MAX_VERSUCHE - 1):
        assert eingang.abholen(verbindung=postfach).abgelehnt == {"später erneut": 1}
        assert postfach.geloescht == []
    # Nach dem letzten Versuch gilt sie als unlesbar und wird gelöscht
    assert eingang.abholen(verbindung=postfach).abgelehnt == {"unlesbar": 1}
    assert postfach.geloescht == [b"1"]


def test_uebernehmen_nur_fuer_die_weiterleitende_person(
    neu: Any, mitglied: Any, briefkasten: Any, make_member: Any, client_for: Any
) -> None:
    eingang.abholen(verbindung=Postfach(mail(eingang.adresse(briefkasten))))
    anfrage = EingegangeneAnfrage.objects.get()
    seite = reverse("work:ris_anfrage", kwargs={"org_slug": neu.slug})

    html = client_for(mitglied.user).get(seite, {"eingang": str(anfrage.pk)}).content.decode()
    feld = html[html.index('id="anfrage-text"') : html.index("</textarea>")]
    assert "Rufen Sie mich an" in feld and "[entfernt]" in feld and "0251 1234567" not in feld
    assert f'name="eingang" value="{anfrage.pk}"' in html and 'data-testid="anfrage-eingegangen"' in html

    andere = make_member(neu, ["ris.view"], email="andere@example.org")
    fremd = client_for(andere.user).get(seite, {"eingang": str(anfrage.pk)}).content.decode()
    feld = fremd[fremd.index('id="anfrage-text"') : fremd.index("</textarea>")]
    assert "Rufen Sie mich an" not in feld and "Frage zum Radweg" not in fremd


def test_nach_dem_entwurf_geloescht_bei_hinweis_nicht(
    neu: Any, mitglied: Any, briefkasten: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    eingang.abholen(verbindung=Postfach(mail(eingang.adresse(briefkasten))))
    anfrage = EingegangeneAnfrage.objects.get()
    seite = reverse("work:ris_anfrage", kwargs={"org_slug": neu.slug})
    daten = {"anfrage": "Was wurde zum Radweg beschlossen?", "eingang": str(anfrage.pk)}

    monkeypatch.setattr(anfragen, "entwerfen", lambda *a, **k: anfragen.Entwurf(anfrage="x", hinweis="Zu kurz."))
    client_for(mitglied.user).post(seite, daten)
    assert EingegangeneAnfrage.objects.filter(pk=anfrage.pk).exists()

    entwurf = anfragen.Entwurf(anfrage="x")
    entwurf.absaetze = [anfragen.Absatz(html="Text", text="Text", text_belegt="Text")]  # type: ignore[arg-type]
    monkeypatch.setattr(anfragen, "entwerfen", lambda *a, **k: entwurf)
    client_for(mitglied.user).post(seite, daten)
    assert not EingegangeneAnfrage.objects.filter(pk=anfrage.pk).exists()


def test_verwerfen_und_aufraeumen(
    neu: Any, mitglied: Any, briefkasten: Any, make_member: Any, client_for: Any, settings: Any
) -> None:
    ziel = eingang.adresse(briefkasten)
    eingang.abholen(verbindung=Postfach(mail(ziel), mail(ziel, nachricht_id="<9@x>")))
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


def test_datenauskunft_zeigt_nur_eigene_weitergeleitete_anfragen(
    neu: Any, mitglied: Any, briefkasten: Any, make_member: Any
) -> None:
    eingang.abholen(verbindung=Postfach(mail(eingang.adresse(briefkasten))))
    andere = make_member(neu, ["ris.view"], email="andere@example.org")

    def auskunft(person: Any) -> dict[str, Any]:
        daten = dsgvo_export_service.collect_user_data(user=person.user, membership=person, organization=neu)
        json.dumps(daten, default=str)
        return cast("dict[str, Any]", daten)

    [eintrag] = auskunft(mitglied)["account_extras"]["forwarded_inquiries"]
    assert eintrag["subject"] and "Was wurde zum Radweg" in eintrag["text"] and eintrag["received_at"]
    assert auskunft(andere)["account_extras"]["forwarded_inquiries"] == []

    html = render_to_string(
        "work/profile/export/dsgvo_export.html",
        {
            "data": dsgvo_export_service.pdf_data(auskunft(mitglied)),
            "user": mitglied.user,
            "organization": neu,
            "export_date": timezone.now(),
        },
    )
    assert "Weitergeleitete Anfragen" in html and "Was wurde zum Radweg" in html


def test_eingang_ein_aus_und_erneuern_nur_mit_verwaltungsrecht(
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
    client_for(verwaltung.user).post(knopf, {"aktiv": "0"})
    assert not AnfrageEingang.objects.get(organization=neu).aktiv

    # Über die Schnittstelle dasselbe; ohne eingerichtetes Postfach der Installation 422
    settings.WORK_ANFRAGEN_PRUEFER = ""
    client = Client()
    client.force_login(verwaltung.user)
    antwort = client.post(
        f"/api/mandari/v1/work/{neu.slug}/befehle/{ris_befehle.EINGANG_EINSTELLEN}/v1",
        data=json.dumps({"active": False}),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert antwort.status_code == 422 and antwort.json()["detail"] == ris_befehle.KEIN_EINGANG


def test_postfachadresse_mit_pluszeichen(briefkasten: Any, settings: Any) -> None:
    # Getrennt wird am letzten Pluszeichen: Die Adresse des Postfachs darf selbst eins enthalten
    settings.WORK_ANFRAGEN_ADRESSE = "anfragen+work@mandari.example"
    ziel = eingang.adresse(briefkasten)
    assert ziel == f"anfragen+work+{KENNUNG.hex}@mandari.example"
    assert eingang.kennung_aus(ziel) == KENNUNG
    assert eingang.kennung_aus(f"anfragen+{KENNUNG.hex}@mandari.example") is None
    assert eingang.kennung_aus("anfragen+work@mandari.example") is None


def test_ohne_message_id_zaehlen_betreff_und_ganzer_text(neu: Any, mitglied: Any, briefkasten: Any) -> None:
    ziel = eingang.adresse(briefkasten)
    anfang = "Bitte um Auskunft zum Radweg an der Musterstraße. " * 12

    def ohne_kennung(betreff: str, frage: str) -> EmailMessage:
        nachricht = mail(ziel)
        del nachricht["Message-ID"]
        nachricht.replace_header("Subject", betreff)
        nachricht.set_content(anfang + frage)
        return nachricht

    bericht = eingang.abholen(
        verbindung=Postfach(
            ohne_kennung("Radweg", "Wann wird gebaut?"),
            ohne_kennung("Radweg", "Was kostet er?"),  # gleicher Anfang, andere Frage
            ohne_kennung("Parken", "Wann wird gebaut?"),  # gleicher Text, anderer Betreff
            ohne_kennung("Radweg", "Wann wird gebaut?"),  # dieselbe Nachricht noch einmal
        )
    )
    assert bericht.angenommen == 3 and bericht.abgelehnt == {"schon vorhanden": 1}


def test_abgelaufene_anfragen_zeigt_die_seite_nicht_mehr(
    neu: Any, mitglied: Any, briefkasten: Any, client_for: Any
) -> None:
    eingang.abholen(verbindung=Postfach(mail(eingang.adresse(briefkasten))))
    anfrage = EingegangeneAnfrage.objects.get()
    EingegangeneAnfrage.objects.filter(pk=anfrage.pk).update(
        eingegangen_am=timezone.now() - timedelta(days=eingang.AUFBEWAHRUNG_TAGE, minutes=1)
    )
    # Noch nicht gelöscht (das macht der nächste Lauf des Zeitplans), aber weder sichtbar noch zu übernehmen
    assert eingang.offene(mitglied) == [] and eingang.zum_uebernehmen(mitglied, str(anfrage.pk)) is None
    seite = reverse("work:ris_anfrage", kwargs={"org_slug": neu.slug})
    html = client_for(mitglied.user).get(seite, {"eingang": str(anfrage.pk)}).content.decode()
    assert "Frage zum Radweg" not in html and 'id="anfrage-eingang-id"' not in html
    assert eingang.aufraeumen() == 1


def test_nicht_entschluesselbare_anfrage_bricht_weder_seite_noch_auskunft_ab(
    neu: Any, mitglied: Any, briefkasten: Any, client_for: Any
) -> None:
    eingang.abholen(verbindung=Postfach(mail(eingang.adresse(briefkasten))))
    anfrage = EingegangeneAnfrage.objects.get()
    EingegangeneAnfrage.objects.filter(pk=anfrage.pk).update(betreff_encrypted=b"kaputt", text_encrypted=b"kaputt")

    [eintrag] = eingang.offene(mitglied)
    assert eintrag.betreff == "Betreff nicht lesbar"
    assert eingang.zum_uebernehmen(mitglied, str(anfrage.pk)) is None
    seite = reverse("work:ris_anfrage", kwargs={"org_slug": neu.slug})
    antwort = client_for(mitglied.user).get(seite, {"eingang": str(anfrage.pk)})
    assert antwort.status_code == 200 and "Betreff nicht lesbar" in antwort.content.decode()

    daten = dsgvo_export_service.collect_user_data(user=mitglied.user, membership=mitglied, organization=neu)
    [export] = daten["account_extras"]["forwarded_inquiries"]
    assert export["subject"] == export["text"] == "[Inhalt konnte nicht entschlüsselt werden]"


def test_nach_dem_entwurf_per_htmx_verschwindet_die_anfrage_aus_der_liste(
    neu: Any, mitglied: Any, briefkasten: Any, client_for: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ziel = eingang.adresse(briefkasten)
    eingang.abholen(verbindung=Postfach(mail(ziel), mail(ziel, nachricht_id="<2@mail.example>")))
    erste, zweite = EingegangeneAnfrage.objects.order_by("eingegangen_am")
    seite = reverse("work:ris_anfrage", kwargs={"org_slug": neu.slug})
    entwurf = anfragen.Entwurf(anfrage="x")
    entwurf.absaetze = [anfragen.Absatz(html="Text", text="Text", text_belegt="Text")]  # type: ignore[arg-type]
    monkeypatch.setattr(anfragen, "entwerfen", lambda *a, **k: entwurf)
    daten = {"anfrage": "Was wurde zum Radweg beschlossen?", "eingang": str(erste.pk)}

    html = client_for(mitglied.user).post(seite, daten, headers={"HX-Request": "true"}).content.decode()
    # Außer der Reihe: Kennung und Hinweis im Formular weg, die Liste ohne die gelöschte Anfrage
    assert '<div id="anfrage-eingang-id" hx-swap-oob="delete">' in html
    assert '<div id="anfrage-aus-eingang" hx-swap-oob="delete">' in html
    liste = html[html.index('id="anfrage-eingegangen-liste" hx-swap-oob="true"') :]
    assert f'value="{zweite.pk}"' in liste and f'value="{erste.pk}"' not in liste

    # Mit Hinweis statt Entwurf bleibt alles stehen, und ohne HTMX kommt die ganze Seite ohne Austausch
    monkeypatch.setattr(anfragen, "entwerfen", lambda *a, **k: anfragen.Entwurf(anfrage="x", hinweis="Zu kurz."))
    hinweis = {"anfrage": "x", "eingang": str(zweite.pk)}
    assert (
        "hx-swap-oob"
        not in client_for(mitglied.user).post(seite, hinweis, headers={"HX-Request": "true"}).content.decode()
    )
    monkeypatch.setattr(anfragen, "entwerfen", lambda *a, **k: entwurf)
    ganz = client_for(mitglied.user).post(seite, hinweis).content.decode()
    assert "hx-swap-oob" not in ganz and not EingegangeneAnfrage.objects.exists()
