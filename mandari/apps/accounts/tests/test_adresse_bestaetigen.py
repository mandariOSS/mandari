# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail-Adresse nachträglich bestätigen (Issue #1923): Hinweis nach der Anmeldung, Mail mit Link, Seite hinter dem Link.

Der Kern: Bestätigt wird nur das Konto, mit dem die Person angemeldet ist, und nur mit dem Link aus dessen Postfach.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core import mail as django_mail
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from apps.accounts import adressbestaetigung, views_adresse
from apps.accounts.models import EmailVerificationToken, User
from apps.accounts.oidc import reauth
from apps.accounts.views import mail_basis

pytestmark = pytest.mark.django_db

PASSWORT = "Sicheres-Passwort-2026!"
ADRESSE = "person@example.org"
SEITE = "/accounts/adresse-bestaetigen/"


@pytest.fixture(autouse=True)
def _einstellungen(settings: Any) -> Iterator[None]:
    settings.TWO_FACTOR_ENFORCEMENT = False
    cache.clear()
    yield
    cache.clear()


def konto(email: str = ADRESSE, **angaben: Any) -> User:
    """Konto mit unbestätigter Adresse, wenn nicht anders verlangt."""
    return cast(User, User.objects.create_user(email=email, password=PASSWORT, **angaben))  # type: ignore[no-untyped-call]


def anmelden(client: Client, email: str = ADRESSE, **angaben: Any) -> Any:
    return client.post(reverse("accounts:login"), {"email": email, "password": PASSWORT, **angaben})


def link_aus_der_mail(nummer: int = -1) -> str:
    nachricht = django_mail.outbox[nummer]
    treffer = re.search(r"https?://[^/\s]+(/accounts/adresse-bestaetigen/\S+)", str(nachricht.body))
    assert treffer, nachricht.body
    return treffer.group(1)


def anmeldung_altern(client: Client) -> None:
    """Die Anmeldung dieser Sitzung liegt länger zurück, als die Seite hinter dem Link gelten lässt."""
    sitzung = client.session
    sitzung[reauth.LOGIN_TIME_KEY] = int(time.time()) - views_adresse.FRISCH_SEKUNDEN - 60
    sitzung.save()


def mail_anfordern(client: Client) -> str:
    antwort = client.post(SEITE)
    assert antwort.status_code == 302
    assert antwort["Location"] == f"{SEITE}?stand=gesendet"
    return link_aus_der_mail()


def token_aus_der_mail(client: Client) -> str:
    """Mail anfordern und nur das Token aus ihrem Link liefern."""
    return mail_anfordern(client).rstrip("/").rsplit("/", 1)[-1]


def mitglied_anmelden(org: Any, make_member: Any, client: Client) -> User:
    """Mitglied von ``org`` mit unbestätigter Adresse, angemeldet."""
    mitglied = make_member(org, ["dashboard.view"], email="mitglied@example.org")
    mitglied.user.set_password(PASSWORT)
    mitglied.user.email_verified = False
    mitglied.user.save()
    anmelden(client, "mitglied@example.org")
    return cast(User, mitglied.user)


def bestaetigt(user: User) -> bool:
    user.refresh_from_db()
    return bool(user.email_verified)


def meldungen(antwort: Any) -> list[dict[str, str]]:
    treffer = re.search(r'id="django-messages">(.*?)</script>', antwort.content.decode(), re.S)
    assert treffer, "die Seite trägt keine Meldungen"
    return cast("list[dict[str, str]]", json.loads(treffer.group(1)))


class TestHinweisNachDerAnmeldung:
    def test_anmeldung_mit_unbestaetigter_adresse_merkt_den_hinweis(self, client: Client) -> None:
        konto()
        anmelden(client)
        assert client.session.get(adressbestaetigung.HINWEIS_SESSION_KEY) is True

    def test_bestaetigtes_konto_bekommt_keinen_hinweis(self, client: Client) -> None:
        konto(email_verified=True)
        anmelden(client)
        assert adressbestaetigung.HINWEIS_SESSION_KEY not in client.session

    def test_erste_seite_zeigt_den_hinweis_einmal_mit_ziel(self, org: Any, make_member: Any, client: Client) -> None:
        mitglied_anmelden(org, make_member, client)
        start = reverse("work:dashboard", kwargs={"org_slug": org.slug})

        hinweise = [m for m in meldungen(client.get(start)) if m.get("link")]

        assert len(hinweise) == 1
        assert hinweise[0]["titel"] == "E-Mail-Adresse noch nicht bestätigt"
        assert hinweise[0]["tags"] == "warning"
        assert hinweise[0]["link"].startswith(f"{SEITE}?next=")
        # Der zweite Aufruf weist nicht noch einmal darauf hin
        assert "noch nicht bestätigt" not in client.get(start).content.decode()

    def test_teilaktualisierung_verbraucht_den_hinweis_nicht(self, org: Any, make_member: Any, client: Client) -> None:
        """Eine HTMX-Anfrage übernimmt nur einen Ausschnitt der Seite: Die Meldung käme dort nie an."""
        mitglied_anmelden(org, make_member, client)
        start = reverse("work:dashboard", kwargs={"org_slug": org.slug})

        client.get(start, headers={"HX-Request": "true"})

        assert adressbestaetigung.HINWEIS_SESSION_KEY in client.session
        assert len([m for m in meldungen(client.get(start)) if m.get("link")]) == 1

    def test_inzwischen_bestaetigt_entfaellt_der_hinweis(self, org: Any, make_member: Any, client: Client) -> None:
        user = mitglied_anmelden(org, make_member, client)
        User.objects.filter(pk=user.pk).update(email_verified=True)

        seite = client.get(reverse("work:dashboard", kwargs={"org_slug": org.slug})).content.decode()

        assert "noch nicht bestätigt" not in seite
        assert adressbestaetigung.HINWEIS_SESSION_KEY not in client.session


class TestMailAnfordern:
    def test_seite_nur_mit_anmeldung(self, client: Client) -> None:
        antwort = client.get(SEITE)
        assert antwort.status_code == 302
        assert antwort["Location"].startswith(reverse("accounts:login"))

    def test_seite_zeigt_den_stand_und_den_knopf(self, client: Client) -> None:
        client.force_login(konto())
        seite = client.get(SEITE).content.decode()
        assert ADRESSE in seite
        assert "Bestätigungsmail senden" in seite
        assert "Später" in seite

    def test_knopf_schickt_den_link_an_die_eigene_adresse(self, client: Client) -> None:
        client.force_login(konto())

        link = mail_anfordern(client)

        [nachricht] = django_mail.outbox
        assert nachricht.to == [ADRESSE]
        assert "bestätige deine E-Mail-Adresse" in nachricht.subject
        assert "48 Stunden" in str(nachricht.body)
        assert re.fullmatch(r"/accounts/adresse-bestaetigen/[\w-]{20,}/", link)
        assert "Wir haben dir eine E-Mail geschickt" in client.get(f"{SEITE}?stand=gesendet").content.decode()

    def test_gespeichert_ist_nur_der_hash_des_links(self, client: Client) -> None:
        client.force_login(konto())
        link = mail_anfordern(client)
        beleg = EmailVerificationToken.objects.get()
        assert beleg.token not in link
        assert beleg.email == ADRESSE

    def test_ziel_bleibt_ueber_den_knopf_erhalten(self, client: Client) -> None:
        client.force_login(konto())
        antwort = client.post(SEITE, {"next": "/insight/"})
        assert antwort["Location"] == f"{SEITE}?stand=gesendet&next=%2Finsight%2F"
        assert 'href="/insight/"' in client.get(antwort["Location"]).content.decode()

    def test_fremdes_ziel_wird_verworfen(self, client: Client) -> None:
        client.force_login(konto())
        antwort = client.post(SEITE, {"next": "https://boese.example/"})
        assert antwort["Location"] == f"{SEITE}?stand=gesendet"

    def test_bestaetigtes_konto_bekommt_keine_mail(self, client: Client) -> None:
        client.force_login(konto(email_verified=True))
        antwort = client.post(SEITE)
        assert antwort["Location"] == SEITE
        assert not django_mail.outbox
        assert "ist bestätigt" in client.get(SEITE).content.decode()

    def test_mails_je_adresse_sind_begrenzt(self, client: Client) -> None:
        client.force_login(konto())
        for _ in range(adressbestaetigung.MAILS_PER_ADDRESS_PER_HOUR):
            assert client.post(SEITE)["Location"] == f"{SEITE}?stand=gesendet"

        antwort = client.post(SEITE)

        assert antwort["Location"] == f"{SEITE}?stand=gedrosselt"
        assert len(django_mail.outbox) == adressbestaetigung.MAILS_PER_ADDRESS_PER_HOUR
        assert "zu viele E-Mails" in client.get(antwort["Location"]).content.decode()

    def test_mails_je_konto_und_tag_sind_begrenzt(self, client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(adressbestaetigung, "MAILS_PER_ADDRESS_PER_HOUR", 100)
        client.force_login(konto())
        for _ in range(adressbestaetigung.MAILS_PER_ACCOUNT_PER_DAY):
            assert client.post(SEITE)["Location"] == f"{SEITE}?stand=gesendet"

        assert client.post(SEITE)["Location"] == f"{SEITE}?stand=gedrosselt"
        assert len(django_mail.outbox) == adressbestaetigung.MAILS_PER_ACCOUNT_PER_DAY

    def test_abgewiesen_an_der_tagesgrenze_belegt_keine_plaetze_der_stunde(self, client: Client) -> None:
        """Sonst füllten abgewiesene Klicks die Stunde, und nach Ablauf des Tages bliebe der Versand gedrosselt."""
        user = konto()
        client.force_login(user)
        tag = views_adresse._tageszaehler(user)
        cache.set(tag, adressbestaetigung.MAILS_PER_ACCOUNT_PER_DAY, 60)
        for _ in range(adressbestaetigung.MAILS_PER_ADDRESS_PER_HOUR + 1):
            assert client.post(SEITE)["Location"] == f"{SEITE}?stand=gedrosselt"

        cache.delete(tag)

        assert client.post(SEITE)["Location"] == f"{SEITE}?stand=gesendet"

    def test_gescheiterter_versand_steht_auf_der_seite(self, client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
        def kaputt(**_angaben: Any) -> bool:
            raise OSError("Mail-Dienst nicht erreichbar")

        monkeypatch.setattr("apps.common.mail.send", kaputt)
        client.force_login(konto())

        antwort = client.post(SEITE)

        assert antwort["Location"] == f"{SEITE}?stand=fehlgeschlagen"
        seite = client.get(antwort["Location"]).content.decode()
        assert "ließ sich gerade nicht verschicken" in seite
        assert "Wir haben dir eine E-Mail geschickt" not in seite

    def test_link_zeigt_auf_die_installation_nicht_auf_den_host_der_anfrage(
        self, client: Client, settings: Any
    ) -> None:
        """Wer die Anfrage unter einem selbst gewählten Namen stellt, bringt diesen Namen nicht in die Mail."""
        settings.SITE_URL = "https://mandari.example"
        settings.ALLOWED_HOSTS = ["testserver", ".mandari.example"]
        client.force_login(konto())

        client.post(SEITE, HTTP_HOST="testserver:8443")

        text = str(django_mail.outbox[-1].body)
        assert "https://mandari.example/accounts/adresse-bestaetigen/" in text
        assert "testserver" not in text

    def test_anfordern_raeumt_verbrauchte_und_abgelaufene_belege_weg(self, client: Client) -> None:
        user = konto()
        alt = EmailVerificationToken.create_for_user(user)
        EmailVerificationToken.objects.filter(pk=alt.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        verbraucht = EmailVerificationToken.create_for_user(user)
        EmailVerificationToken.objects.filter(pk=verbraucht.pk).update(verified_at=timezone.now())
        offen = EmailVerificationToken.create_for_user(user)
        client.force_login(user)

        mail_anfordern(client)

        geblieben = set(EmailVerificationToken.objects.values_list("pk", flat=True))
        assert alt.pk not in geblieben
        assert verbraucht.pk not in geblieben
        assert offen.pk in geblieben, "ein noch gültiger Link aus einer früheren Mail gilt weiter"
        assert len(geblieben) == 2

    def test_gesperrtes_konto_bekommt_im_auftrag_keine_mail(self) -> None:
        user = konto(is_active=False)
        assert adressbestaetigung.link_senden.call(str(user.pk), "http://testserver") is False
        assert not django_mail.outbox


class TestLinkEinloesen:
    def test_aufruf_allein_bestaetigt_nichts(self, client: Client) -> None:
        """Link-Prüfer in Mailprogrammen rufen den Link vorab auf."""
        user = konto()
        client.force_login(user)
        link = mail_anfordern(client)

        antwort = client.get(link)

        assert antwort.status_code == 200
        assert antwort["Referrer-Policy"] == "same-origin"
        assert "Adresse bestätigen" in antwort.content.decode()
        assert not bestaetigt(user)

    def test_knopf_bestaetigt_die_adresse(self, client: Client) -> None:
        user = konto()
        client.force_login(user)
        link = mail_anfordern(client)

        antwort = client.post(link)

        assert antwort["Location"] == SEITE
        assert bestaetigt(user)
        seite = client.get(SEITE).content.decode()
        assert "ist bestätigt" in seite
        assert reverse("accounts:security_keys") in seite
        assert not EmailVerificationToken.objects.exists(), "der eingelöste Beleg nennt die Adresse und wird gelöscht"

    def test_seite_nennt_das_konto_das_bestaetigt_wird(self, client: Client) -> None:
        client.force_login(konto(first_name="Ada", last_name="Beispiel"))
        assert "für das Konto von Ada Beispiel" in client.get(mail_anfordern(client)).content.decode()

    def test_offene_sitzung_allein_bestaetigt_nicht(self, client: Client) -> None:
        """
        Gemeinsam genutzter Rechner: Jemand lässt die Sitzung eines Kontos mit fremder Adresse offen, die Inhaberin des
        Postfachs öffnet dort den Link. Ohne frische Anmeldung bestätigt der Knopf nichts.
        """
        user = konto()
        client.force_login(user)
        link = mail_anfordern(client)
        anmeldung_altern(client)
        erneut = f"{reverse('accounts:login')}?{urlencode({'erneut': '1', 'next': link})}"

        seite = client.get(link).content.decode()
        knopf = client.post(link)

        assert "meldest du dich kurz erneut an" in seite
        assert "Adresse bestätigen</" not in seite
        assert knopf["Location"] == erneut
        assert not bestaetigt(user)
        # Die Anmeldeseite steht trotz offener Sitzung da; nach der Anmeldung bestätigt der Knopf
        assert client.get(erneut).status_code == 200
        assert anmelden(client, next=link)["Location"] == link
        client.post(link)
        assert bestaetigt(user)

    def test_zweiter_klick_nach_dem_bestaetigen_zeigt_den_stand(self, client: Client) -> None:
        user = konto()
        client.force_login(user)
        erster = mail_anfordern(client)
        zweiter = mail_anfordern(client)
        client.post(erster)

        # Der eingelöste Link und der zweite, noch offene: beide führen zum Stand statt zu „nicht mehr gültig“
        assert client.get(erster)["Location"] == SEITE
        assert client.get(zweiter)["Location"] == SEITE
        assert bestaetigt(user)

    def test_link_einer_selbstregistrierung_gilt_hier_nicht(self, client: Client) -> None:
        """Belege sind an ihren Zweck gebunden: Der Link der Selbstregistrierung gilt nur auf deren Seite."""
        user = konto()
        beleg = EmailVerificationToken.create_for_user(user)
        client.force_login(user)

        antwort = client.post(reverse("accounts:adresse_bestaetigen_link", kwargs={"token": beleg.token_for_link()}))

        assert antwort.status_code == 410
        assert not bestaetigt(user)

    def test_link_gilt_nicht_auf_der_seite_der_selbstregistrierung(self, org: Any, client: Client) -> None:
        """Dort gäbe es keine Prüfung der frischen Anmeldung, und der Link träte einer Organisation bei."""
        user = konto()
        client.force_login(user)
        token = token_aus_der_mail(client)

        antwort = client.post(reverse("accounts:self_register_confirm", kwargs={"org_slug": org.slug, "token": token}))

        assert antwort.status_code == 404
        assert not bestaetigt(user)
        assert EmailVerificationToken.objects.get().verified_at is None, "der Beleg ist nicht verbraucht"

    def test_adresse_zwischen_pruefen_und_einloesen_geaendert(self, client: Client) -> None:
        """Ändert die Administration die Adresse genau dazwischen, bestätigt der Beleg für die alte die neue nicht."""
        user = konto()
        client.force_login(user)
        beleg = adressbestaetigung.finden(token_aus_der_mail(client))
        assert beleg is not None
        inzwischen = User.objects.get(pk=user.pk)  # eigenes Objekt: ``beleg.user`` kennt noch die alte Adresse
        inzwischen.email = "neu@example.org"
        inzwischen.save()

        assert not adressbestaetigung.bestaetigen(beleg, user)

        assert not bestaetigt(user)
        assert EmailVerificationToken.objects.filter(pk=beleg.pk).exists(), "nichts eingelöst"

    def test_link_gilt_einmal(self, client: Client) -> None:
        user = konto()
        client.force_login(user)
        link = mail_anfordern(client)
        client.post(link)
        User.objects.filter(pk=user.pk).update(email_verified=False)

        antwort = client.post(link)

        assert antwort.status_code == 410
        assert "gilt nicht mehr" in antwort.content.decode()
        assert not bestaetigt(user)

    def test_link_laeuft_ab(self, client: Client) -> None:
        user = konto()
        client.force_login(user)
        link = mail_anfordern(client)
        EmailVerificationToken.objects.update(expires_at=timezone.now() - timedelta(minutes=1))

        assert client.get(link).status_code == 410
        assert client.post(link).status_code == 410
        assert not bestaetigt(user)

    def test_ohne_anmeldung_fuehrt_der_link_zur_anmeldung_und_zurueck(self, client: Client) -> None:
        """Der Link beweist das Postfach, nicht das Konto: Er meldet nie an und bestätigt nichts allein."""
        user = konto()
        client.force_login(user)
        link = mail_anfordern(client)
        client.logout()

        seite = client.get(link)
        knopf = client.post(link)

        assert "Melde dich mit dem Konto zu dieser Adresse an" in seite.content.decode()
        assert knopf["Location"] == f"{reverse('accounts:login')}?{urlencode({'next': link})}"
        assert not bestaetigt(user)
        # Nach der Anmeldung geht es zurück zum Link, dort bestätigt der Knopf
        assert anmelden(client, next=link)["Location"] == link
        client.post(link)
        assert bestaetigt(user)

    def test_fremd_angelegtes_konto_bestaetigt_die_inhaberin_des_postfachs_nicht(self, client: Client) -> None:
        """
        Jemand legt ein Konto mit einer fremden Adresse an und fordert die Mail an. Die Inhaberin des Postfachs hat den
        Link, aber nicht das Passwort: Mit ihrem eigenen Konto angemeldet, bestätigt sie das fremde nicht.
        """
        fremd = konto()
        client.force_login(fremd)
        link = mail_anfordern(client)
        client.logout()
        client.force_login(konto("inhaberin@example.org"))

        seite = client.get(link)
        antwort = client.post(link)

        assert "mit einem anderen Konto angemeldet" in seite.content.decode()
        assert "Mit dem richtigen Konto anmelden" in seite.content.decode()
        assert antwort.status_code == 403
        assert not bestaetigt(fremd)
        assert EmailVerificationToken.objects.get().verified_at is None, "der Link bleibt für das richtige Konto gültig"

    def test_link_gilt_nicht_fuer_eine_inzwischen_andere_adresse(self, client: Client) -> None:
        user = konto()
        client.force_login(user)
        link = mail_anfordern(client)
        user.email = "neu@example.org"
        user.save()

        assert client.post(link).status_code == 410
        assert not bestaetigt(user)

    def test_kaputter_link(self, client: Client) -> None:
        client.force_login(konto())
        assert client.get(f"{SEITE}kein-gueltiger-link/").status_code == 410


class TestBasisDerLinks:
    """``mail_basis``: Links in Mails zeigen nie auf einen Namen, den die anfragende Person gewählt hat."""

    @pytest.fixture(autouse=True)
    def _installation(self, settings: Any) -> None:
        settings.SITE_URL = "https://mandari.example/"
        settings.ALLOWED_HOSTS = [".mandari.example", "ratsinfo.stadt.example"]
        settings.PORTAL_HOSTS = {"ratsinfo.stadt.example": "stadt"}

    @pytest.mark.parametrize("host", ["mandari.example", "angreifer.mandari.example", "mandari.example:8443"])
    def test_sonst_immer_die_adresse_der_installation(self, host: str) -> None:
        assert mail_basis(RequestFactory().get("/", HTTP_HOST=host)) == "https://mandari.example"

    def test_eigener_host_eines_portals_bleibt(self) -> None:
        anfrage = RequestFactory().get("/", HTTP_HOST="Ratsinfo.Stadt.example", secure=True)
        assert mail_basis(anfrage) == "https://Ratsinfo.Stadt.example"


class TestEinstiege:
    def test_schluesselseite_fuehrt_zur_bestaetigung(self, client: Client) -> None:
        client.force_login(konto())
        seite = client.get(reverse("accounts:security_keys")).content.decode()
        assert "Bestätige zuerst deine E-Mail-Adresse" in seite
        assert f'href="{SEITE}?next=' in seite
        assert "Passwort vergessen" not in seite

    @pytest.mark.parametrize("neues_design", [False, True])
    def test_work_sicherheit_bietet_die_bestaetigung_nur_solange_sie_fehlt(
        self, org: Any, make_member: Any, client_for: Any, neues_design: bool
    ) -> None:
        org.work_new_design = neues_design
        org.save(update_fields=["work_new_design"])
        mitglied = make_member(org, ["dashboard.view"], email="mitglied@example.org")
        User.objects.filter(pk=mitglied.user.pk).update(email_verified=False)
        adresse = reverse("work:security", kwargs={"org_slug": org.slug})
        browser = client_for(mitglied.user)

        assert f'href="{SEITE}?next=' in browser.get(adresse).content.decode()

        User.objects.filter(pk=mitglied.user.pk).update(email_verified=True)
        assert SEITE not in browser.get(adresse).content.decode()
