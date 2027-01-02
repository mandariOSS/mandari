# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konten für Mandatstragende (Issue #1899): einladen (einzeln und gesammelt), annehmen, zurückziehen, lösen.

Geprüft wird auf beiden Wegen, über die Seiten und über ``POST /api/mandari/v1/session/<mandant>/befehle/…``, dazu
die Regeln: Verknüpft wird nur über die Einladung, der zweite Faktor steht vor der Verknüpfung, und ein Mandatskonto
bekommt keinen Zugang zum Sitzungsdienst.
"""

from __future__ import annotations

import importlib
import re
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core import mail, signing
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.accounts.two_factor_policy import two_factor_reasons
from apps.common.tests.factories import UserFactory
from apps.session import befehle, konten
from apps.session.befehle import mandatskonten as b
from apps.session.models import (
    SessionAuditLog,
    SessionInvitation,
    SessionMandateInvitation,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionTenant,
    SessionUser,
)
from apps.session.services import mandatskonten, privacy_service
from apps.session.tests._befehle import mit_token
from apps.session.tests.test_befehle_benutzer import _api, _client, konto
from apps.session.visibility import personen_des_kontos
from insight_core.models import OParlBody, OParlPerson, OParlSource

pytestmark = pytest.mark.django_db

PASSWORT = "Sehr-Langes-Passwort-2026!"
ADRESSE = "ada@rat.example.org"
NOE = {"can_view_non_public_meetings": True, "can_view_non_public_papers": True}


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _zweiter_faktor_gilt(settings: Any) -> None:
    """Wie in Produktion: Die Plattform setzt den zweiten Faktor durch."""
    settings.TWO_FACTOR_ENFORCEMENT = True


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> SessionUser:
    return _verwaltung(tenant)


@pytest.fixture
def ada(tenant: SessionTenant) -> SessionPerson:
    return _mandat(tenant, "Ada", "Lovelace", ADRESSE)


def _verwaltung(tenant: SessionTenant, **rechte: bool) -> SessionUser:
    """Verwaltungskonto mit eingerichtetem zweiten Faktor (sonst leitet die Richtlinie jede Seite um)."""
    zugang = konto(tenant, can_manage_users=True, **cast(Any, rechte or NOE))
    enable_2fa(zugang.user)
    return zugang


def _mandat(
    tenant: SessionTenant, vorname: str, nachname: str, email: str = "", rolle: str = "member"
) -> SessionPerson:
    """Person mit laufender Mitgliedschaft im Rat."""
    person = SessionPerson.objects.create(tenant=tenant, given_name=vorname, family_name=nachname, email=email)
    rat, _neu = SessionOrganization.objects.get_or_create(tenant=tenant, name="Rat")
    SessionOrganizationMembership.objects.create(
        organization=rat, person=person, role=rolle, start_date=timezone.localdate() - timedelta(days=30)
    )
    return person


def _einladen(verwaltung: SessionUser, *personen: SessionPerson) -> Any:
    return _api(
        _client(verwaltung), verwaltung.tenant, b.EINLADEN, {"persons": [str(person.pk) for person in personen]}
    )


def _link() -> str:
    """Pfad des Links aus der letzten Mail, wie ihn die eingeladene Person öffnet."""
    treffer = re.search(r"https?://[^/\s]+(/session/invite/mandat/[^/\s\"<]+/)", str(mail.outbox[-1].body))
    assert treffer is not None and "hilfe" not in treffer[1]
    return treffer[1]


def _eingeladen(verwaltung: SessionUser, person: SessionPerson) -> str:
    antwort = _einladen(verwaltung, person)
    assert antwort.status_code == 201, antwort.content
    return _link()


def _konto(email: str = ADRESSE, *, faktor: bool = True) -> User:
    user = cast(User, UserFactory(email=email))  # type: ignore[no-untyped-call]
    if faktor:
        enable_2fa(user)
    return user


def _eintraege(person: SessionPerson) -> list[dict[str, Any]]:
    """Protokolleinträge der Person zum Mandatskonto, älteste zuerst."""
    return [
        eintrag.changes
        for eintrag in SessionAuditLog.objects.filter(object_id=person.pk).order_by("created_at")
        if "mandatskonto" in (eintrag.changes or {})
    ]


def _meldungen(antwort: Any) -> list[str]:
    return [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


class TestEinladen:
    def test_einzeln_ueber_die_schnittstelle(self, verwaltung: SessionUser, ada: SessionPerson) -> None:
        antwort = _einladen(verwaltung, ada)

        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"invited": [str(ada.pk)], "not_sent": [], "skipped": []}
        # Die Quittung nennt keine Adresse
        assert ADRESSE not in antwort.content.decode()
        einladung = SessionMandateInvitation.objects.get(person=ada)
        assert (einladung.email, einladung.invited_by_id) == (ADRESSE, verwaltung.pk)
        assert einladung.expires_at - einladung.sent_at == timedelta(days=mandatskonten.GUELTIG_TAGE)
        assert mail.outbox[0].to == [ADRESSE]
        assert mandatskonten.hilfe_url() in str(mail.outbox[0].body)
        (eintrag,) = _eintraege(ada)
        assert (eintrag["mandatskonto"], eintrag["einladung"]) == ("eingeladen", ADRESSE)
        # Eine Einladung allein verknüpft noch nichts
        ada.refresh_from_db()
        assert ada.account is None

    def test_gesammelt_ueber_die_seite(
        self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson
    ) -> None:
        grace = _mandat(tenant, "Grace", "Hopper", "grace@rat.example.org")
        ohne = _mandat(tenant, "Ohne", "Adresse")
        doppelt = [_mandat(tenant, vorname, "Doppelt", "paar@rat.example.org") for vorname in ("Eins", "Zwei")]

        antwort = _client(verwaltung).post(
            f"/session/{tenant.slug}/settings/mandatskonten/",
            {"persons": [str(person.pk) for person in (ada, grace, ohne, *doppelt)]},
        )

        assert antwort.status_code == 302
        assert sorted(nachricht.to[0] for nachricht in mail.outbox) == [ADRESSE, "grace@rat.example.org"]
        meldungen = _meldungen(antwort)
        assert "2 Einladungen sind versendet." in meldungen
        assert "Ohne Adresse ist nicht eingeladen. Für die Person ist keine E-Mail-Adresse hinterlegt." in meldungen
        assert sum(mandatskonten.HINDERNISSE["adresse_mehrfach"] in meldung for meldung in meldungen) == 2
        assert SessionMandateInvitation.objects.count() == 2

    def test_erneut_senden_macht_den_alten_link_ungueltig(self, verwaltung: SessionUser, ada: SessionPerson) -> None:
        alt = _eingeladen(verwaltung, ada)
        neu = _eingeladen(verwaltung, ada)

        assert alt != neu
        assert SessionMandateInvitation.objects.count() == 1
        assert Client().get(alt).status_code == 404
        assert Client().get(neu).status_code == 200
        assert [eintrag["mandatskonto"] for eintrag in _eintraege(ada)] == ["eingeladen", "erneut eingeladen"]

    def test_niemand_einladbar(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        ohne = _mandat(tenant, "Ohne", "Adresse")
        auch = _mandat(tenant, "Auch", "Ohne")

        einzeln, mehrere = _einladen(verwaltung, ohne), _einladen(verwaltung, ohne, auch)

        assert (einzeln.status_code, mehrere.status_code) == (422, 422)
        assert einzeln.json()["detail"] == mandatskonten.HINDERNISSE["ohne_adresse"]
        assert mehrere.json()["detail"] == b.NIEMAND
        assert mail.outbox == []

    def test_versandfehler_steht_in_der_quittung(
        self, verwaltung: SessionUser, ada: SessionPerson, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def kaputt(**_: Any) -> bool:
            raise OSError("Mailserver nicht erreichbar")

        monkeypatch.setattr("apps.common.mail.send_template", kaputt)
        antwort = _einladen(verwaltung, ada)

        assert antwort.status_code == 201
        assert antwort.json()["data"]["not_sent"] == [str(ada.pk)]
        # Die Einladung bleibt offen und lässt sich erneut senden
        assert mandatskonten.zeile(ada).stand == mandatskonten.EINGELADEN

    def test_rechte(self, tenant: SessionTenant, ada: SessionPerson) -> None:
        leser = konto(tenant, can_view_meetings=True)
        ohne_noe = _verwaltung(tenant, can_view_meetings=True)

        ohne_recht, ausweitung = _einladen(leser, ada), _einladen(ohne_noe, ada)

        assert (ohne_recht.status_code, ausweitung.status_code) == (403, 403)
        assert ohne_recht.json()["detail"] == befehle.KEIN_RECHT
        assert ausweitung.json()["detail"] == b.OHNE_NOE
        assert not SessionMandateInvitation.objects.exists()
        # Die Seite bietet es dann auch nicht an und sagt, warum
        seite = _client(ohne_noe).get(f"/session/{tenant.slug}/settings/mandatskonten/").content.decode()
        assert b.OHNE_NOE in seite
        assert "Ausgewählte einladen" not in seite

    def test_person_eines_anderen_mandanten(self, verwaltung: SessionUser, fremd: SessionTenant) -> None:
        fremde = _mandat(fremd, "Fremde", "Person", "fremd@rat.example.org")

        antwort = _einladen(verwaltung, fremde)
        weitere = [
            _api(_client(verwaltung), verwaltung.tenant, befehl, {"person": str(fremde.pk)})
            for befehl in (b.ZURUECKZIEHEN, b.LOESEN)
        ]

        assert [antwort.status_code, *(a.status_code for a in weitere)] == [404, 404, 404]
        assert not SessionMandateInvitation.objects.exists()

    def test_keine_anwendung_laedt_ein(
        self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson
    ) -> None:
        antwort, _app = mit_token(verwaltung, tenant, b.EINLADEN, {"persons": [str(ada.pk)]})

        assert antwort.status_code == 403
        assert not SessionMandateInvitation.objects.exists()


class TestAnnehmen:
    def test_neues_konto_vom_link_bis_zur_verknuepfung(
        self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson
    ) -> None:
        link = _eingeladen(verwaltung, ada)
        browser = Client()

        # 1. Konto anlegen, die Adresse ist durch den Link bestätigt
        assert browser.get(link).context["schritt"] == "konto"
        angelegt = browser.post(
            link, {"first_name": "Ada", "last_name": "L.", "password": PASSWORT, "password_confirm": PASSWORT}
        )
        assert (angelegt.status_code, angelegt["Location"]) == (302, link)
        user = User.objects.mit_email(ADRESSE).get()
        assert user.email_verified

        # 2. Ohne zweiten Faktor wird nichts verknüpft, auch nicht am Formular vorbei
        seite = browser.get(link)
        assert seite.context["schritt"] == "zweiter_faktor"
        assert f"next={link}" in seite.context["faktor_url"].replace("%2F", "/")
        assert browser.post(link).status_code == 409
        ada.refresh_from_db()
        assert ada.account is None

        # 3. Verknüpfen
        enable_2fa(user)
        assert browser.get(link).context["schritt"] == "verknuepfen"
        assert browser.post(link).status_code == 302
        ada.refresh_from_db()
        assert ada.account == user and ada.account_linked_at is not None
        assert browser.get(link).context["schritt"] == "fertig"
        einladung = SessionMandateInvitation.objects.get(person=ada)
        assert einladung.accepted_at is not None and einladung.accepted_by == user
        eintrag = _eintraege(ada)[-1]
        assert (eintrag["mandatskonto"], eintrag["adresse"]) == ("verknüpft", ADRESSE)
        assert eintrag["eingeladen_von"] == verwaltung.user.email

        # Kein Zugang zum Sitzungsdienst, aber dauerhaft die Pflicht zum zweiten Faktor
        assert not SessionUser.objects.filter(user=user).exists()
        assert browser.get(f"/session/{tenant.slug}/").status_code in (302, 403, 404)
        assert two_factor_reasons(user) == ["Mandat Stadt Musterstadt"]

    def test_vorhandenes_konto_meldet_sich_zuerst_an(self, verwaltung: SessionUser, ada: SessionPerson) -> None:
        link = _eingeladen(verwaltung, ada)
        user = _konto()
        browser = Client()

        assert browser.get(link).context["schritt"] == "anmelden"
        # Über das Formular entsteht kein zweites Konto, und niemand übernimmt das vorhandene
        browser.post(link, {"password": PASSWORT, "password_confirm": PASSWORT})
        assert User.objects.mit_email(ADRESSE).count() == 1
        assert "_auth_user_id" not in browser.session

        browser.force_login(user)
        assert browser.post(link).status_code == 302
        ada.refresh_from_db()
        assert ada.account == user

    def test_anderes_konto_und_schwaches_passwort(self, verwaltung: SessionUser, ada: SessionPerson) -> None:
        link = _eingeladen(verwaltung, ada)
        andere = _client(_konto("andere@example.org"))

        assert andere.get(link).context["schritt"] == "anderes_konto"
        assert andere.post(link).status_code == 409
        schwach = Client().post(link, {"password": "1234", "password_confirm": "1234"})
        assert schwach.status_code == 422 and schwach.context["meldungen"]
        ungleich = Client().post(link, {"password": PASSWORT, "password_confirm": "anders"})
        assert ungleich.context["meldungen"] == ["Die Passwörter stimmen nicht überein."]
        assert not User.objects.mit_email(ADRESSE).exists()
        ada.refresh_from_db()
        assert ada.account is None

    @pytest.mark.parametrize("grund", ["abgelaufen", "adresse", "inaktiv", "zurueckgezogen", "einladende", "mandant"])
    def test_link_gilt_nicht_mehr(self, verwaltung: SessionUser, ada: SessionPerson, grund: str) -> None:
        link = _eingeladen(verwaltung, ada)
        browser = _client(_konto())
        if grund == "abgelaufen":
            SessionMandateInvitation.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        elif grund == "adresse":
            ada.email = "neu@rat.example.org"
            ada.save()
        elif grund == "inaktiv":
            SessionPerson.objects.filter(pk=ada.pk).update(is_active=False)
        elif grund == "zurueckgezogen":
            antwort = _api(_client(verwaltung), verwaltung.tenant, b.ZURUECKZIEHEN, {"person": str(ada.pk)})
            assert antwort.status_code == 201, antwort.content
        elif grund == "einladende":
            SessionUser.objects.filter(pk=verwaltung.pk).update(is_active=False)
        else:
            SessionTenant.objects.update(is_active=False)

        assert browser.get(link).status_code == 404
        assert browser.post(link).status_code == 404
        ada.refresh_from_db()
        assert ada.account is None

    def test_ueber_die_schnittstelle(self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson) -> None:
        token = _eingeladen(verwaltung, ada).rstrip("/").rsplit("/", 1)[-1]
        ohne_faktor = _konto(faktor=False)

        fehlt = _api(_client(ohne_faktor), tenant, b.ANNEHMEN, {"token": token})
        falsch = _api(_client(_konto("andere@example.org")), tenant, b.ANNEHMEN, {"token": token})
        enable_2fa(ohne_faktor)
        geht = _api(_client(ohne_faktor), tenant, b.ANNEHMEN, {"token": token})
        nochmal = _api(_client(ohne_faktor), tenant, b.ANNEHMEN, {"token": token})

        assert (fehlt.status_code, fehlt.json()["detail"]) == (409, b.ZWEITER_FAKTOR)
        assert (falsch.status_code, geht.status_code, nochmal.status_code) == (403, 201, 404)
        assert geht.json()["aggregate_id"] == str(ada.pk)

    def test_gefaelschter_link_gilt_nicht(self, verwaltung: SessionUser, ada: SessionPerson) -> None:
        """Signatur, Kennung und Zeitpunkt des Versands müssen passen; gespeichert ist vom Link nichts."""
        token = _eingeladen(verwaltung, ada).rstrip("/").rsplit("/", 1)[-1]
        einladung = mandatskonten.einladung_zum_token(token)
        assert einladung is not None and einladung.person_id == ada.pk
        kennung, stempel, signatur = token[:32], token[32:52], token[52:]

        def signiert(inhalt: str, salz: str = mandatskonten.SALZ) -> str:
            return inhalt + signing.Signer(salt=salz).signature(inhalt)

        assert signiert(kennung + stempel) == token
        falsche = [
            kennung + stempel,
            kennung + stempel + ("A" if signatur[0] != "A" else "B") + signatur[1:],
            signiert(kennung + stempel, "anderer-zweck"),
            signiert(uuid.uuid4().hex + stempel),
            signiert(kennung + "20260101000000000000"),
            signiert("kurz"),
            signiert("z" * 32 + stempel),
            "",
            "x" * 5000,
            None,
        ]
        assert [mandatskonten.einladung_zum_token(roh) for roh in falsche] == [None] * len(falsche)

    def test_token_gilt_nur_im_eigenen_mandanten(
        self, fremd: SessionTenant, verwaltung: SessionUser, ada: SessionPerson
    ) -> None:
        token = _eingeladen(verwaltung, ada).rstrip("/").rsplit("/", 1)[-1]

        assert _api(_client(_konto()), fremd, b.ANNEHMEN, {"token": token}).status_code == 404
        ada.refresh_from_db()
        assert ada.account is None

    def test_ein_konto_je_mandant_eine_person_aber_mehrere_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: SessionUser, ada: SessionPerson
    ) -> None:
        user = _konto()
        browser = _client(user)
        assert browser.post(_eingeladen(verwaltung, ada)).status_code == 302
        # Zweites Mandat in einem anderen Mandanten: dasselbe Konto
        dort = _mandat(fremd, "Ada", "Lovelace", ADRESSE)
        assert browser.post(_eingeladen(_verwaltung(fremd), dort)).status_code == 302
        # Zweite Person im selben Mandanten: nicht
        SessionPerson.objects.filter(pk=ada.pk).update(is_active=False)
        zweite = _mandat(tenant, "Zweite", "Person", ADRESSE)
        antwort = browser.post(_eingeladen(verwaltung, zweite))

        assert antwort.status_code == 409
        assert antwort.context["meldungen"] == [b.SCHON_VERKNUEPFT]
        assert {person.tenant for person in SessionPerson.objects.filter(account=user)} == {tenant, fremd}
        assert two_factor_reasons(user) == ["Mandat Stadt Fremdstadt"]


class TestVerknuepfung:
    @pytest.fixture
    def verknuepft(self, ada: SessionPerson) -> User:
        user = _konto()
        SessionPerson.objects.filter(pk=ada.pk).update(account=user, account_linked_at=timezone.now())
        ada.refresh_from_db()
        return user

    def test_gleiche_adresse_allein_verknuepft_nichts(self, tenant: SessionTenant, ada: SessionPerson) -> None:
        user = _konto()

        assert not mandatskonten.mandate(user).exists()
        assert two_factor_reasons(user) == []
        assert not konten.zugang(user)
        assert mandatskonten.zeile(ada).stand == mandatskonten.OFFEN

    def test_loesen(self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson, verknuepft: User) -> None:
        assert two_factor_reasons(verknuepft) == ["Mandat Stadt Musterstadt"]

        antwort = _client(verwaltung).post(f"/session/{tenant.slug}/settings/mandatskonten/{ada.pk}/loesen/")
        nochmal = _api(_client(verwaltung), tenant, b.LOESEN, {"person": str(ada.pk)})

        assert _meldungen(antwort) == ["Die Verknüpfung mit dem Konto ist gelöst."]
        assert (nochmal.status_code, nochmal.json()["detail"]) == (409, b.NICHT_VERKNUEPFT)
        ada.refresh_from_db()
        assert (ada.account, ada.account_linked_at) == (None, None)
        assert User.objects.filter(pk=verknuepft.pk, is_active=True).exists()
        assert two_factor_reasons(verknuepft) == []
        eintrag = _eintraege(ada)[-1]
        assert (eintrag["mandatskonto"], eintrag["konto"]) == ("Verknüpfung gelöst", str(verknuepft.pk))
        # Danach lässt sich die Person neu einladen
        assert _einladen(verwaltung, ada).status_code == 201

    def test_zurueckziehen_ueber_die_seite(
        self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson
    ) -> None:
        _eingeladen(verwaltung, ada)
        adresse = f"/session/{tenant.slug}/settings/mandatskonten/{ada.pk}/zurueckziehen/"

        erste, zweite = _client(verwaltung).post(adresse), _client(verwaltung).post(adresse)

        assert _meldungen(erste) == ["Die Einladung ist zurückgezogen."]
        assert _meldungen(zweite) == [b.KEINE_EINLADUNG]
        assert not SessionMandateInvitation.objects.exists()
        assert _eintraege(ada)[-1]["mandatskonto"] == "Einladung zurückgezogen"

    def test_schon_verknuepfte_person_wird_nicht_eingeladen(
        self, verwaltung: SessionUser, ada: SessionPerson, verknuepft: User
    ) -> None:
        antwort = _einladen(verwaltung, ada)
        assert antwort.status_code == 422
        assert antwort.json()["detail"] == mandatskonten.HINDERNISSE["verknuepft"]

    def test_verknuepftes_konto_schraenkt_auch_ohne_gleiche_adresse_ein(
        self, tenant: SessionTenant, ada: SessionPerson, verknuepft: User
    ) -> None:
        """Mitwirkungsverbot und Gäste (``visibility``): Das Konto ist die Person, auch wenn ihre Adresse sich ändert."""
        zugang = SessionUser.objects.create(user=verknuepft, tenant=tenant)
        ada.email = "privat@example.org"
        ada.save()

        assert personen_des_kontos(zugang, SessionPerson.objects.filter(tenant=tenant)) == {ada.pk}

    def test_offene_einladung_haelt_ein_verwaistes_konto(self, verwaltung: SessionUser, ada: SessionPerson) -> None:
        assert not konten.offene_einladung(ADRESSE, timezone.now())
        _eingeladen(verwaltung, ada)
        assert konten.offene_einladung(ADRESSE, timezone.now())
        assert not SessionInvitation.objects.exists()

    def test_auskunft_und_loeschlauf(
        self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson, verknuepft: User
    ) -> None:
        SessionMandateInvitation.objects.create(
            tenant=tenant,
            person=ada,
            email=ADRESSE,
            invited_by=verwaltung,
            sent_at=timezone.now(),
            expires_at=timezone.now(),
            accepted_at=timezone.now(),
            accepted_by=verknuepft,
        )

        auskunft = privacy_service.subject_access_export(tenant, ada)["mandatskonto"]
        assert auskunft["konto"] == ADRESSE
        assert [einladung["adresse"] for einladung in auskunft["einladungen"]] == [ADRESSE]

        assert "Verknüpfung mit dem Konto" in privacy_service._anonymize_person(ada)
        ada.refresh_from_db()
        assert ada.account is None
        assert not SessionMandateInvitation.objects.exists()
        assert User.objects.filter(pk=verknuepft.pk).exists()


class TestBestand:
    def test_bisherige_zuordnung_wird_uebernommen(self, tenant: SessionTenant, fremd: SessionTenant) -> None:
        """Migration 0097: ``SessionUser.oparl_person`` wird zur Verknüpfung, aber nur im selben Mandanten und nie doppelt."""
        from django.apps import apps

        quelle = OParlSource.objects.create(name="RIS", url="https://ris.example.org/system")
        kommune = OParlBody.objects.create(external_id="https://ris.example.org/body/1", source=quelle, name="Stadt")
        oparl = OParlPerson.objects.create(external_id="https://ris.example.org/person/1", body=kommune, name="Ada")
        ada = SessionPerson.objects.create(
            tenant=tenant, given_name="Ada", family_name="Lovelace", email=ADRESSE, oparl_person=oparl
        )
        user = _konto("dienstlich@example.org")
        SessionUser.objects.create(user=user, tenant=tenant, oparl_person=oparl)
        SessionUser.objects.create(user=user, tenant=fremd, oparl_person=oparl)
        SessionUser.objects.create(user=_konto("zweites@example.org"), tenant=tenant, oparl_person=oparl)

        bestand = importlib.import_module("apps.session.migrations.0097_mandatskonten_bestand")
        bestand.uebernehmen(apps, None)
        bestand.uebernehmen(apps, None)

        ada.refresh_from_db()
        assert ada.account == user and ada.account_linked_at is not None
        assert SessionPerson.objects.filter(account__isnull=False).count() == 1


class TestSeiten:
    def test_liste_nach_stand(self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson) -> None:
        eingeladen = _mandat(tenant, "Ein", "Geladen", "ein@rat.example.org")
        ohne = _mandat(tenant, "Ohne", "Adresse")
        verknuepft = _mandat(tenant, "Ver", "Knüpft", "ver@rat.example.org")
        SessionPerson.objects.filter(pk=verknuepft.pk).update(account=_konto("ver@rat.example.org"))
        gast = _mandat(tenant, "Gast", "Person", "gast@rat.example.org", rolle="guest")
        SessionPerson.objects.create(tenant=tenant, given_name="Kein", family_name="Mandat", email="kein@example.org")
        _eingeladen(verwaltung, eingeladen)

        antwort = _client(verwaltung).get(f"/session/{tenant.slug}/settings/mandatskonten/")

        uebersicht = antwort.context["konten"]
        assert [z.person for z in uebersicht.ohne_konto] == [ada]
        assert [z.person for z in uebersicht.eingeladen] == [eingeladen]
        assert [z.person for z in uebersicht.nicht_einladbar] == [ohne]
        assert [z.person for z in uebersicht.verknuepft] == [verknuepft]
        assert gast not in [z.person for z in uebersicht.zeilen]
        html = antwort.content.decode()
        for bereich in ("mandat-ohne-konto", "mandat-eingeladen", "mandat-fehlt", "mandat-verknuepft"):
            assert f'data-testid="{bereich}"' in html

    def test_leerer_mandant_und_ohne_recht(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        adresse = f"/session/{tenant.slug}/settings/mandatskonten/"
        assert 'data-testid="mandatskonten-leer"' in _client(verwaltung).get(adresse).content.decode()
        assert _client(konto(tenant, can_view_meetings=True)).get(adresse).status_code == 403

    def test_ohne_auswahl(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        antwort = _client(verwaltung).post(f"/session/{tenant.slug}/settings/mandatskonten/", {})
        assert _meldungen(antwort) == ["Bitte mindestens eine Person auswählen."]

    def test_karte_auf_der_seite_der_person(
        self, tenant: SessionTenant, verwaltung: SessionUser, ada: SessionPerson
    ) -> None:
        leser = konto(tenant, can_view_meetings=True, can_manage_organizations=True)
        adresse = reverse("session:person_detail", kwargs={"tenant_slug": tenant.slug, "person_id": ada.pk})

        assert "Mandatskonto" in _client(verwaltung).get(adresse).content.decode()
        assert "Mandatskonto" not in _client(leser).get(adresse).content.decode()
        # Von dort eingeladen, geht es dorthin zurück
        antwort = _client(verwaltung).post(
            f"/session/{tenant.slug}/settings/mandatskonten/", {"persons": str(ada.pk), "next": adresse}
        )
        assert antwort["Location"] == adresse

    def test_einrichtungshilfe_ohne_anmeldung(self) -> None:
        antwort = Client().get(reverse("session:mandate_help"))
        assert antwort.status_code == 200
        assert "Authenticator" in antwort.content.decode()

    def test_unbekannter_link(self) -> None:
        antwort = Client().get(reverse("session:mandate_accept", kwargs={"token": uuid.uuid4().hex}))
        assert antwort.status_code == 404
        assert "Dieser Link gilt nicht mehr" in antwort.content.decode()
