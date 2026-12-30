# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mail bei der Anmeldung an einem neuen Gerät und „Das war ich nicht“ (Issue #1885): Bekannte Browser und die erste
Anmeldung melden nichts, der Link sperrt erst auf Knopfdruck und nur bis zum nächsten Passwortwechsel.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any, cast
from urllib.parse import urlsplit

import pytest
from django.core import mail, signing
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts import known_device, neues_geraet, security_notifications
from apps.accounts.models import SecurityNotification, User, UserSession, WebAuthnCredential
from apps.accounts.services import SessionService

from .test_login_2fa import current_code, enable_2fa

pytestmark = pytest.mark.django_db

PASSWORT = "Sicheres-Passwort-2026!"
NEUES_PASSWORT = "Noch-sichereres-Passwort-2027!"
ADRESSE = "person@example.org"

Rueckrufe = Callable[..., Any]


@pytest.fixture(autouse=True)
def _vorher() -> Iterator[None]:
    cache.clear()
    mail.outbox.clear()
    yield
    cache.clear()


def _konto(email: str = ADRESSE, **angaben: Any) -> User:
    """Konto, das schon einmal angemeldet war."""
    user = User.objects.create_user(email=email, password=PASSWORT, **angaben)  # type: ignore[no-untyped-call]
    User.objects.filter(pk=user.pk).update(last_login=timezone.now() - timedelta(days=30))
    return cast(User, user)


@pytest.fixture
def konto() -> User:
    return _konto()


@pytest.fixture
def anmelden(django_capture_on_commit_callbacks: Rueckrufe) -> Callable[..., Client]:
    def _anmelden(client: Client | None = None, email: str = ADRESSE, passwort: str = PASSWORT, ip: int = 7) -> Client:
        client = client or Client()
        with django_capture_on_commit_callbacks(execute=True):
            antwort = client.post(
                reverse("accounts:login"), {"email": email, "password": passwort}, REMOTE_ADDR=f"198.51.100.{ip}"
            )
        assert antwort.status_code == 302
        return client

    return _anmelden


def _hinweise(user: User) -> list[SecurityNotification]:
    return list(SecurityNotification.objects.filter(user=user, notification_type="new_login"))


def _link(nummer: int = -1) -> str:
    treffer = re.search(r"https?://[^/]+(/accounts/nicht-ich/[^\s\"<)]+)", str(mail.outbox[nummer].body))
    assert treffer, "Link in der Textfassung"
    return treffer.group(1)


class TestMeldung:
    def test_neuer_browser(self, konto: User, anmelden: Callable[..., Client]) -> None:
        anmelden()
        [hinweis] = _hinweise(konto)
        assert (hinweis.ip_address, hinweis.email_sent) == ("198.51.100.7", True)
        [nachricht] = mail.outbox
        assert nachricht.to == [ADRESSE]
        assert nachricht.subject == "Sicherheitshinweis: Anmeldung an einem neuen Gerät"
        assert "198.51.100.7" in nachricht.body and "Das war ich nicht" in nachricht.body
        # Der Weg zum Abstellen steht dabei
        assert reverse("accounts:security_keys") in nachricht.body

    def test_bekannter_browser_nicht(self, konto: User, anmelden: Callable[..., Client]) -> None:
        client = anmelden()
        client.post(reverse("accounts:logout"))
        cache.clear()
        anmelden(client, ip=99)
        assert len(_hinweise(konto)) == len(mail.outbox) == 1

    def test_erste_anmeldung_nicht(self, anmelden: Callable[..., Client]) -> None:
        user = _konto("neu@example.org")
        User.objects.filter(pk=user.pk).update(last_login=None)
        anmelden(email="neu@example.org")
        assert not _hinweise(user) and not mail.outbox

    def test_demo_zugang_nicht(self, anmelden: Callable[..., Client], settings: Any) -> None:
        settings.TWO_FACTOR_EXEMPT_EMAIL_DOMAINS = ["demo.mandari.de"]
        user = _konto("rat@demo.mandari.de")
        anmelden(email=user.email)
        assert not _hinweise(user) and not mail.outbox

    def test_dasselbe_geraet_ohne_cookie_einmal_am_tag(self, konto: User, anmelden: Callable[..., Client]) -> None:
        anmelden()
        anmelden()
        assert len(mail.outbox) == 1
        anmelden(ip=8)
        assert len(mail.outbox) == 2

    def test_zweiter_browser_hinter_derselben_adresse(self, konto: User, anmelden: Callable[..., Client]) -> None:
        """Im Büronetz teilen sich alle Rechner eine IP-Adresse, oft auch das Betriebssystem."""
        for kennung in (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
        ):
            anmelden(Client(HTTP_USER_AGENT=kennung))
        assert len(_hinweise(konto)) == 2

    def test_erst_nach_dem_zweiten_faktor(
        self, konto: User, anmelden: Callable[..., Client], django_capture_on_commit_callbacks: Rueckrufe
    ) -> None:
        geheimnis = enable_2fa(konto)
        mail.outbox.clear()
        client = anmelden()
        assert not _hinweise(konto)
        with django_capture_on_commit_callbacks(execute=True):
            client.post(reverse("accounts:login_2fa"), {"code": current_code(geheimnis)})
        assert len(_hinweise(konto)) == 1

    def test_zwei_konten_in_einem_browser(self, konto: User, anmelden: Callable[..., Client]) -> None:
        zweites = _konto("zweites@example.org")
        client = Client()
        for _runde in range(2):
            for user in (konto, zweites):
                anmelden(client, email=user.email)
                client.post(reverse("accounts:logout"))
                cache.clear()
        assert len(_hinweise(konto)) == len(_hinweise(zweites)) == 1

    def test_cookie_merkt_sich_hoechstens_fuenf_konten(self, rf: Any) -> None:
        cookies: dict[str, str] = {}
        for nummer in range(7):
            anfrage = rf.get("/accounts/login/")
            anfrage.COOKIES = dict(cookies)
            antwort = known_device.remember(anfrage, _leere_antwort(), f"k{nummer}@example.org")
            cookies = {known_device.COOKIE_NAME: antwort.cookies[known_device.COOKIE_NAME].value}
        anfrage = rf.get("/accounts/login/")
        anfrage.COOKIES = cookies
        bekannt = [n for n in range(7) if known_device.device_id(anfrage, f"k{n}@example.org")]
        assert bekannt == [2, 3, 4, 5, 6]

    def test_fehler_haelt_die_anmeldung_nicht_auf(
        self, konto: User, anmelden: Callable[..., Client], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def kaputt(*_a: Any, **_k: Any) -> None:
            raise RuntimeError("Cache nicht erreichbar")

        with monkeypatch.context() as gestoert:
            gestoert.setattr(cache, "add", kaputt)
            assert "_auth_user_id" in anmelden().session
        monkeypatch.setattr(security_notifications, "notify", kaputt)
        assert "_auth_user_id" in anmelden(ip=8).session


def _leere_antwort() -> Any:
    from django.http import HttpResponse

    return HttpResponse()


class TestAbstellen:
    def test_schalter(self, konto: User, anmelden: Callable[..., Client]) -> None:
        client = Client()
        client.force_login(konto)
        seite = reverse("accounts:security_keys")
        assert re.search(r'name="an"[^>]*\schecked', client.get(seite).content.decode())
        antwort = client.post(reverse("accounts:mail_neues_geraet"), {"next": seite})
        assert antwort["Location"] == seite
        assert not re.search(r'name="an"[^>]*\schecked', client.get(seite).content.decode())

        anmelden()
        assert not mail.outbox
        # Der Hinweis auf der Sicherheitsseite bleibt
        assert len(_hinweise(konto)) == 1

        client.post(reverse("accounts:mail_neues_geraet"), {"an": "on"})
        konto.refresh_from_db()
        assert neues_geraet.mail_eingeschaltet(konto)

    def test_nur_angemeldet_und_kein_fremdes_ziel(self, konto: User) -> None:
        adresse = reverse("accounts:mail_neues_geraet")
        assert reverse("accounts:login") in Client().post(adresse)["Location"]
        client = Client()
        client.force_login(konto)
        assert client.post(adresse, {"next": "https://boese.example/"})["Location"] == reverse("accounts:security_keys")

    def test_work_sicherheitsseite(self, org: Any, make_member: Any) -> None:
        mitglied = make_member(org, permissions=["dashboard.view"])
        client = Client()
        client.force_login(mitglied.user)
        html = client.get(reverse("work:security", kwargs={"org_slug": org.slug})).content.decode()
        assert 'data-testid="mail-neues-geraet"' in html and "mit Ihrem Konto" in html


class TestNichtIch:
    def test_aufruf_aendert_nichts(self, konto: User, anmelden: Callable[..., Client]) -> None:
        fremd = anmelden()
        seite = Client().get(_link())
        assert seite.status_code == 200
        assert "198.51.100.7" in seite.content.decode()
        konto.refresh_from_db()
        assert konto.check_password(PASSWORT)
        assert UserSession.objects.filter(user=konto).count() == 1
        assert fremd.get(reverse("accounts:security_keys")).status_code == 200

    def test_sperrt_und_fuehrt_zum_neuen_passwort(self, konto: User, anmelden: Callable[..., Client]) -> None:
        fremd = anmelden()
        client = Client()
        antwort = client.post(_link(), follow=True)
        assert "Neues Passwort" in antwort.content.decode()

        konto.refresh_from_db()
        assert not konto.check_password(PASSWORT) and konto.has_usable_password()
        assert fremd.get(reverse("accounts:security_keys")).status_code == 302
        assert not UserSession.objects.filter(user=konto).exists()

        formular = antwort.redirect_chain[-1][0]
        client.post(formular, {"new_password1": NEUES_PASSWORT, "new_password2": NEUES_PASSWORT})
        konto.refresh_from_db()
        assert konto.check_password(NEUES_PASSWORT)
        # Der Browser gilt danach als bekannt
        vorher = len(_hinweise(konto))
        anmelden(client, passwort=NEUES_PASSWORT, ip=50)
        assert len(_hinweise(konto)) == vorher

    def test_im_eigenen_angemeldeten_browser(self, konto: User, anmelden: Callable[..., Client]) -> None:
        client = anmelden()
        antwort = client.post(_link(), follow=True)
        assert antwort.status_code == 200 and "Neues Passwort" in antwort.content.decode()
        assert "_auth_user_id" not in client.session

    def test_link_gilt_nur_bis_zum_neuen_passwort(self, konto: User, anmelden: Callable[..., Client]) -> None:
        anmelden()
        link = _link()
        konto.set_password(NEUES_PASSWORT)
        konto.save()
        for antwort in (Client().get(link), Client().post(link)):
            assert antwort.status_code == 410
            assert "nicht mehr gültig" in antwort.content.decode()
        konto.refresh_from_db()
        assert konto.check_password(NEUES_PASSWORT)

    def test_link_an_die_alte_adresse_gilt_nicht_mehr(self, konto: User, anmelden: Callable[..., Client]) -> None:
        anmelden()
        link = _link()
        konto.email = "neue-adresse@example.org"
        konto.save()
        assert Client().post(link).status_code == 410
        konto.refresh_from_db()
        assert konto.check_password(PASSWORT)

    def test_alles_oder_nichts(
        self, konto: User, anmelden: Callable[..., Client], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Enden die Sitzungen nicht, bleibt auch das Passwort: Sonst gälte der Link nicht mehr, der Fremde bliebe."""
        anmelden()
        link = _link()

        def kaputt(*_a: Any, **_k: Any) -> None:
            raise RuntimeError("Widerruf gescheitert")

        with monkeypatch.context() as gestoert:
            gestoert.setattr(SessionService, "end_sessions_after_security_event", kaputt)
            assert Client(raise_request_exception=False).post(link).status_code == 500
        konto.refresh_from_db()
        assert konto.check_password(PASSWORT)

        assert Client().post(link).status_code == 302
        konto.refresh_from_db()
        assert not konto.check_password(PASSWORT)

    def test_abgelaufen_veraendert_oder_unbekannt(
        self, konto: User, anmelden: Callable[..., Client], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        anmelden()
        link = _link()
        assert Client().post(link.rstrip("/")[:-1] + "x/").status_code == 410
        fremder_zweck = signing.dumps({"hinweis": str(_hinweise(konto)[0].pk), "stand": "x"}, salt="anders")
        assert Client().post(reverse("accounts:nicht_ich", args=[fremder_zweck])).status_code == 410
        monkeypatch.setattr(neues_geraet, "GUELTIG_TAGE", -1)
        assert Client().post(link).status_code == 410
        konto.refresh_from_db()
        assert konto.check_password(PASSWORT)

    def test_gesperrtes_konto(self, konto: User, anmelden: Callable[..., Client]) -> None:
        anmelden()
        User.objects.filter(pk=konto.pk).update(is_active=False)
        assert Client().get(_link()).status_code == 410

    def test_neuer_passkey_meldet_nicht_mehr_allein_an(self, konto: User, anmelden: Callable[..., Client]) -> None:
        anmelden()
        WebAuthnCredential.objects.filter(pk=_passkey(konto, "alt").pk).update(
            created_at=timezone.now() - timedelta(days=3)
        )
        assert "Seit dieser Anmeldung" not in Client().get(_link()).content.decode()
        _passkey(konto, "neu")
        assert "Seit dieser Anmeldung" in Client().get(_link()).content.decode()

        Client().post(_link())

        # Beide bleiben als zweiter Schritt: Wer nur das Postfach hat, wird so keinen Faktor los
        assert dict(WebAuthnCredential.objects.values_list("name", "standalone_login")) == {"alt": True, "neu": False}

    def test_konto_ohne_passwort(self, konto: User, anmelden: Callable[..., Client]) -> None:
        anmelden()
        konto.set_unusable_password()
        konto.save()
        hinweis = _hinweise(konto)[0]
        antwort = Client().post(urlsplit(neues_geraet.link(hinweis)).path)
        assert antwort.status_code == 200
        assert "kein Passwort" in antwort.content.decode()
        konto.refresh_from_db()
        assert not konto.has_usable_password()
        assert not UserSession.objects.filter(user=konto).exists()


def _passkey(user: User, name: str) -> WebAuthnCredential:
    return WebAuthnCredential.objects.create(
        user=user, name=name, credential_id=cast(Any, name.encode()), public_key=b"x", standalone_login=True
    )
