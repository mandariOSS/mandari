# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandatsrechte verwalten (Issue #761): Nachweis von Beginn und Ende (``services.mandatsrechte``), Befehle
(``befehle.mandatsrechte``) und die Seiten dazu. Welche Rechte gelten, prüft ``test_mandatsrechte_regel.py``.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.events.models import Event
from apps.session.befehle import mandatsrechte as befehle
from apps.session.models import (
    SessionAuditLog,
    SessionBody,
    SessionMandateAccess,
    SessionMandateGrant,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionUser,
)
from apps.session.rechte import mandat
from apps.session.services import mandatsrechte, privacy_service
from hub.commands import Command, CommandError, get_dispatcher

from ._mandat import Bestand, stadt
from .test_befehle_benutzer import _api, _client, konto

pytestmark = pytest.mark.django_db

NOE: dict[str, Any] = {"can_view_non_public_meetings": True, "can_view_non_public_papers": True}
#: Prüfprotokoll in der Reihenfolge der Einträge
REIHENFOLGE = ("created_at", "seq")
OHNE_NOE: dict[str, Any] = {"can_view_non_public_meetings": False, "can_view_non_public_papers": False}


def heute() -> date:
    return timezone.localdate()


@pytest.fixture
def b() -> Bestand:
    return stadt()


@pytest.fixture
def leitung(b: Bestand) -> SessionUser:
    """Verwaltet Benutzer und Einstellungen und sieht Nichtöffentliches."""
    return konto(b.tenant, can_manage_users=True, can_manage_settings=True, can_manage_organizations=True, **NOE)


def _nachweise(person: SessionPerson) -> list[tuple[str, bool]]:
    """Funktion und „läuft noch“ je Nachweis, älteste zuerst."""
    return [
        (nachweis.role, nachweis.ended_at is None)
        for nachweis in SessionMandateGrant.objects.filter(person=person).order_by("started_at", "pk")
    ]


def _protokoll(person: SessionPerson) -> list[str]:
    eintraege = SessionAuditLog.objects.filter(object_id=str(person.pk), action="permissions_changed").order_by(
        *REIHENFOLGE
    )
    return [e.changes["mandatsrecht"] for e in eintraege if "mandatsrecht" in (e.changes or {})]


def _ausfuehren(person: SessionUser, name: str, inhalt: dict[str, Any]) -> Any:
    return get_dispatcher().dispatch(
        Command(
            name=name,
            body=inhalt,
            tenant_ref=f"session:{person.tenant_id}",
            actor_ref=f"user:{person.user_id}",
            idempotency_key=str(uuid.uuid4()),
        )
    )


# =============================================================================
# Beginn und Ende
# =============================================================================


def test_beginn_und_ende_stehen_genau_einmal_im_protokoll(b: Bestand) -> None:
    person = b.person(bau="member")
    assert _nachweise(person) == [("member", True)]
    assert mandatsrechte.abgleichen(person.pk) == 0, "Ein zweiter Abgleich ändert nichts"

    besetzung = SessionOrganizationMembership.objects.get(person=person)
    besetzung.role = "chair"
    besetzung.save()
    besetzung.end_date = heute() - timedelta(days=1)
    besetzung.save()

    assert _nachweise(person) == [("chair", False)]
    assert _protokoll(person) == ["begonnen", "geändert", "abgelaufen"]
    eintrag = SessionAuditLog.objects.filter(object_id=str(person.pk), action="permissions_changed").latest(
        *REIHENFOLGE
    )
    assert eintrag.changes["gremium"] == "bau"
    assert eintrag.changes["bis"] == (heute() - timedelta(days=1)).isoformat()


def test_ohne_konto_kein_nachweis_und_beim_verknuepfen_beginnt_er(b: Bestand) -> None:
    person = SessionPerson.objects.create(tenant=b.tenant, given_name="Ada", family_name="Ohne")
    b.besetzen(person, "bau")
    assert _nachweise(person) == []

    person.account = cast(Any, UserFactory)()
    person.save()
    assert _nachweise(person) == [("member", True)]

    person.account = None
    person.save()
    assert _nachweise(person) == [("member", False)]
    assert _protokoll(person) == ["begonnen", "beendet"]


def test_deaktivieren_und_anonymisieren_beenden(b: Bestand) -> None:
    person = b.person(bau="member")
    person.is_active = False
    person.save()
    assert _nachweise(person) == [("member", False)]

    person = b.person(bau="member")
    assert "Verknüpfung mit dem Konto" in privacy_service._anonymize_person(person)
    assert _nachweise(person) == [("member", False)]
    assert person.mandate_grants.get().account_id is None


def test_vertretung_und_gast_haben_keinen_laufenden_nachweis(b: Bestand) -> None:
    ordentlich = b.person(bau="member")
    person = b.person()
    b.besetzen(person, "bau", substitute_for=ordentlich)
    b.besetzen(person, "umwelt", "guest")
    assert _nachweise(person) == []


def test_taeglicher_lauf_erkennt_termine_und_ist_wiederholbar(b: Bestand) -> None:
    """Ein Datum, das von selbst eintritt, löst kein Signal aus."""
    person = b.person()
    b.besetzen(person, "bau", start_date=heute() + timedelta(days=3), end_date=heute() + timedelta(days=10))
    assert _nachweise(person) == []

    beginn, ende = heute() + timedelta(days=3), heute() + timedelta(days=11)
    assert mandatsrechte.alle_abgleichen(tag=beginn) == {"geaendert": 1, "fehler": 0}
    assert mandatsrechte.alle_abgleichen(tag=beginn) == {"geaendert": 0, "fehler": 0}
    assert mandatsrechte.alle_abgleichen(tag=ende, tenant_slug=b.tenant.slug) == {"geaendert": 1, "fehler": 0}
    assert _protokoll(person) == ["begonnen", "abgelaufen"]


def test_befehl_laeuft_ueber_alle_mandanten(b: Bestand) -> None:
    person = b.person(bau="member")
    SessionMandateGrant.objects.filter(person=person).delete()
    call_command("session_mandatsrechte")
    assert _nachweise(person) == [("member", True)]


@pytest.mark.parametrize(("modus", "anzahl"), [("aus", 0), ("schatten", 1), ("aktiv", 1)])
def test_ereignis_nach_dem_schalter(b: Bestand, modus: str, anzahl: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.session.hub_events.mode", lambda tenant: modus)
    person = b.person(bau="member")
    ereignisse = Event.objects.filter(type=mandatsrechte.MANDATE_CHANGED)
    assert ereignisse.count() == anzahl
    if anzahl:
        nutzlast = ereignisse.get().payload
        assert nutzlast["change"] == "granted"
        assert nutzlast["person"] == str(person.pk)
        assert nutzlast["organization"] == str(b.gremien["bau"].pk)
        assert "Ada" not in str(nutzlast)


def test_mandant_loeschen_geht_mit_nachweisen(b: Bestand) -> None:
    b.person(bau="member")
    b.tenant.delete()
    assert not SessionMandateGrant.objects.exists()


# =============================================================================
# Regeln je Körperschaft
# =============================================================================


def _regeln(b: Bestand, **werte: Any) -> dict[str, Any]:
    body = SessionBody.objects.get(tenant=b.tenant, is_default=True)
    return {"body": str(body.pk), **werte}


def test_regeln_ersetzen_alles_und_wirken_sofort(b: Bestand, leitung: SessionUser) -> None:
    person = b.person(rat="member")
    bau, umwelt = (str(b.gremien[name].pk) for name in ("bau", "umwelt"))
    _ausfuehren(
        leitung,
        befehle.REGELN,
        _regeln(b, committees="agenda", grace_days=0, exceptions=[{"organization": bau, "access": "documents"}]),
    )
    rechte = mandat.fuer_person(SessionPerson.objects.get(pk=person.pk))
    assert bau in rechte.unterlagen_gremien and umwelt in rechte.tagesordnung_gremien

    # Der nächste Stand nennt die Ausnahme nicht mehr: Sie entfällt, leer gilt wieder die Vorgabe
    _ausfuehren(leitung, befehle.REGELN, _regeln(b, committees="", exceptions=[]))
    body = SessionBody.objects.get(tenant=b.tenant, is_default=True)
    b.gremien["bau"].refresh_from_db()
    assert (body.mandate_committees, body.mandate_grace_days, b.gremien["bau"].mandate_access) == ("", None, "")


@pytest.mark.parametrize("gremium", ["amt", "fraktion", "bau2"])
def test_ausnahme_nur_fuer_gremien_dieser_koerperschaft(b: Bestand, leitung: SessionUser, gremium: str) -> None:
    ausnahme = {"organization": str(b.gremien[gremium].pk), "access": "documents"}
    with pytest.raises(CommandError) as fehler:
        _ausfuehren(leitung, befehle.REGELN, _regeln(b, exceptions=[ausnahme]))
    assert fehler.value.problem.detail == befehle.GREMIUM_UNBEKANNT


@pytest.mark.parametrize("name", [befehle.REGELN, befehle.ANWENDUNGEN, befehle.ZUWEISEN])
def test_oeffnen_nur_wer_selbst_alles_sieht(b: Bestand, name: str) -> None:
    ohne = konto(b.tenant, can_manage_users=True, can_manage_settings=True, **OHNE_NOE)
    person = b.person()
    inhalt = {
        befehle.REGELN: _regeln(b, committees="documents"),
        befehle.ANWENDUNGEN: {"active": True},
        befehle.ZUWEISEN: _einsicht(b, person),
    }[name]
    with pytest.raises(CommandError) as fehler:
        _ausfuehren(ohne, name, inhalt)
    assert fehler.value.problem.status == 403


def test_anwendungen_sperren_darf_auch_wer_nicht_alles_sieht(b: Bestand, leitung: SessionUser) -> None:
    _ausfuehren(leitung, befehle.ANWENDUNGEN, {"active": True})
    b.tenant.refresh_from_db()
    assert b.tenant.mandate_api_access is True
    ohne = konto(b.tenant, can_manage_settings=True, **OHNE_NOE)
    _ausfuehren(ohne, befehle.ANWENDUNGEN, {"active": False})
    b.tenant.refresh_from_db()
    assert b.tenant.mandate_api_access is False


# =============================================================================
# Zugewiesene Einsicht
# =============================================================================


def _einsicht(b: Bestand, person: SessionPerson, *gremien: str, **werte: Any) -> dict[str, Any]:
    return {
        "person": str(person.pk),
        "organizations": [str(b.gremien[name].pk) for name in gremien or ("bau",)],
        "valid_from": heute().isoformat(),
        "valid_until": (heute() + timedelta(days=30)).isoformat(),
        "obligation_date": (heute() - timedelta(days=2)).isoformat(),
        "obligation_evidence": "Niederschrift 4/2026",
        **werte,
    }


def test_einsicht_zuweisen_und_aufheben(b: Bestand, leitung: SessionUser) -> None:
    person = b.person()
    ergebnis = _ausfuehren(leitung, befehle.ZUWEISEN, _einsicht(b, person, "bau", "umwelt"))
    einsicht = SessionMandateAccess.objects.get(person=person)
    assert ergebnis.aggregate_id == einsicht.pk
    assert _protokoll(person) == ["begonnen", "begonnen"]
    eintraege = SessionAuditLog.objects.filter(object_id=str(person.pk), action="permissions_changed")
    zugewiesen = next(e.changes for e in eintraege if "zugewiesene_einsicht" in e.changes)
    assert zugewiesen["gremien"] == ["bau", "umwelt"]
    assert "Niederschrift" not in str(zugewiesen), "Der Nachweis steht nur verschlüsselt an der Einsicht"

    rechte = mandat.fuer_person(SessionPerson.objects.get(pk=person.pk))
    assert rechte.unterlagen_gremien == {str(b.gremien[name].pk) for name in ("bau", "umwelt")}

    _ausfuehren(leitung, befehle.AUFHEBEN, {"access": str(einsicht.pk)})
    assert not mandat.fuer_person(SessionPerson.objects.get(pk=person.pk))
    assert _protokoll(person)[2:] == ["beendet", "beendet"]
    _ausfuehren(leitung, befehle.AUFHEBEN, {"access": str(einsicht.pk)})
    assert len(_protokoll(person)) == 4


@pytest.mark.parametrize(
    ("tage", "meldung"),
    [
        ({"valid_until": -1}, befehle.ENDE_VOR_BEGINN),
        ({"valid_from": -1, "valid_until": -1}, befehle.ENDE_VERGANGEN),
        ({"valid_until": 6 * 366}, befehle.ZU_LANG),
        ({"obligation_date": 1}, befehle.VERPFLICHTUNG_ZUKUNFT),
        ({"valid_from": -5, "obligation_date": -2}, befehle.VERPFLICHTUNG_SPAETER),
    ],
)
def test_zeitraum_und_verpflichtung(b: Bestand, leitung: SessionUser, tage: dict[str, int], meldung: str) -> None:
    werte = {feld: (heute() + timedelta(days=abstand)).isoformat() for feld, abstand in tage.items()}
    with pytest.raises(CommandError) as fehler:
        _ausfuehren(leitung, befehle.ZUWEISEN, _einsicht(b, b.person(), **werte))
    assert fehler.value.problem.detail == meldung


def test_auskunft_und_anonymisierung_der_einsicht(b: Bestand, leitung: SessionUser) -> None:
    person = b.person(bau="member")
    _ausfuehren(leitung, befehle.ZUWEISEN, _einsicht(b, person, "umwelt"))
    auskunft = privacy_service.subject_access_export(b.tenant, person)["mandatsrechte"]
    assert [(z["gremium"], z["grundlage"]) for z in auskunft["zeitraeume"]] == [
        ("bau", "Mitglied"),
        ("umwelt", "Ausdrückliche Zuweisung"),
    ]
    assert auskunft["zugewiesene_einsichten"][0]["nachweis"] == "Niederschrift 4/2026"

    assert "Zugewiesene Einsicht" in privacy_service._anonymize_person(person)
    assert not person.mandate_accesses.exists()
    assert not person.mandate_grants.filter(ended_at=None).exists()


def test_einsicht_nie_fuer_fraktion_oder_amt(b: Bestand, leitung: SessionUser) -> None:
    with pytest.raises(CommandError) as fehler:
        _ausfuehren(leitung, befehle.ZUWEISEN, _einsicht(b, b.person(), "bau", "fraktion"))
    assert fehler.value.problem.detail == befehle.GREMIEN_UNBEKANNT


def test_schnittstelle_verlangt_das_recht(b: Bestand, leitung: SessionUser) -> None:
    person = b.person()
    ohne = konto(b.tenant, **NOE)
    assert _api(_client(ohne), b.tenant, befehle.ZUWEISEN, _einsicht(b, person)).status_code == 403
    assert _api(_client(leitung), b.tenant, befehle.ZUWEISEN, _einsicht(b, person)).status_code == 201


# =============================================================================
# Seiten
# =============================================================================


def _adresse(b: Bestand, name: str, **werte: Any) -> str:
    return reverse(f"session:{name}", kwargs={"tenant_slug": b.tenant.slug, **werte})


def test_seite_mandatsrechte_speichert_regeln_und_ausnahmen(b: Bestand, leitung: SessionUser) -> None:
    client = _client(leitung)
    ziel = _adresse(b, "settings_mandate_rules")
    seite = client.get(ziel).content.decode()
    assert "Vorgabe für Niedersachsen" in seite
    assert "Vorgabe (Tagesordnung und Unterlagen)" in seite
    assert f"ausnahme-{b.gremien['bau'].pk}" in seite
    for ohne in ("rat", "amt", "fraktion", "bau2"):
        assert f"ausnahme-{b.gremien[ohne].pk}" not in seite, ohne

    antwort = client.post(
        ziel,
        {
            "committees": "agenda",
            "advisory_non_public": "nein",
            "grace_days": "30",
            f"ausnahme-{b.gremien['bau'].pk}": "none",
            f"ausnahme-{b.gremien['umwelt'].pk}": "",
        },
    )
    assert antwort.status_code == 302
    body = SessionBody.objects.get(tenant=b.tenant, is_default=True)
    assert (body.mandate_committees, body.mandate_advisory_non_public, body.mandate_faction_chair) == (
        "agenda",
        False,
        None,
    )
    assert body.mandate_grace_days == 30
    b.gremien["bau"].refresh_from_db()
    assert b.gremien["bau"].mandate_access == "none"
    assert '<details class="mt-2" open>' in client.get(ziel).content.decode()


def test_seite_je_koerperschaft(b: Bestand, leitung: SessionUser) -> None:
    client = _client(leitung)
    ziel = _adresse(b, "settings_mandate_rules") + "?koerperschaft=gemeinde"
    seite = client.get(ziel).content.decode()
    assert f"ausnahme-{b.gremien['bau2'].pk}" in seite and f"ausnahme-{b.gremien['bau'].pk}" not in seite
    antwort = client.post(ziel, {"committees": "documents"})
    assert antwort["Location"].endswith("?koerperschaft=gemeinde")
    werte = dict(SessionBody.objects.filter(tenant=b.tenant).values_list("slug", "mandate_committees"))
    assert werte.pop("gemeinde") == "documents" and set(werte.values()) == {""}


def test_seite_ohne_einblick_nur_zum_lesen(b: Bestand) -> None:
    client = _client(konto(b.tenant, can_manage_settings=True, **OHNE_NOE))
    ziel = _adresse(b, "settings_mandate_rules")
    seite = client.get(ziel).content.decode()
    assert befehle.OHNE_NOE in seite and '<fieldset class="min-w-0 space-y-4" disabled>' in seite
    antwort = client.post(ziel, {"committees": "documents"})
    assert antwort.status_code == 200 and befehle.OHNE_NOE in antwort.content.decode()
    assert not SessionBody.objects.exclude(mandate_committees="").exists()


def test_seite_anwendungen(b: Bestand, leitung: SessionUser) -> None:
    client = _client(leitung)
    ziel = _adresse(b, "settings_mandate_rules")
    client.post(ziel, {"anwendungen": "1"})
    b.tenant.refresh_from_db()
    assert b.tenant.mandate_api_access is True
    assert "Sperren" in client.get(ziel).content.decode()


def test_seite_der_person_zeigt_rechte_und_einsicht(b: Bestand, leitung: SessionUser) -> None:
    person = b.person(bau="chair")
    b.besetzen(person, "umwelt", substitute_for=b.person(umwelt="member"))
    _ausfuehren(leitung, befehle.ZUWEISEN, _einsicht(b, person, "jugend"))
    client = _client(leitung)
    seite = client.get(_adresse(b, "person_detail", person_id=person.pk)).content.decode()
    abschnitt = seite[seite.index('data-testid="person-mandatsrechte"') :]
    abschnitt = abschnitt[: abschnitt.index("</section>")]
    assert "Niederschrift unterzeichnen" in abschnitt
    # Mehrere Körperschaften: Die Körperschaft steht hinter dem Gremium, sonst hieße jeder „Rat“ gleich
    stadt = b.tenant.bodies.get(is_default=True).name
    assert f"Nur im Vertretungsfall:</span> umwelt ({stadt})" in abschnitt
    assert "Niederschrift 4/2026" in abschnitt and abschnitt.count("jugend") == 1
    assert "Gilt, sobald ein Mandatskonto verknüpft ist." not in abschnitt

    # Ohne „Benutzer verwalten“ steht davon nichts auf der Seite
    ohne = _client(konto(b.tenant, can_manage_organizations=True, **NOE))
    seite = ohne.get(_adresse(b, "person_detail", person_id=person.pk)).content.decode()
    assert "Rechte aus dem Mandat" not in seite and "Niederschrift 4/2026" not in seite


def test_einsicht_ueber_die_seite(b: Bestand, leitung: SessionUser) -> None:
    person = b.person()
    client = _client(leitung)
    ziel = _adresse(b, "person_access", person_id=person.pk)
    seite = client.get(ziel).content.decode()
    assert f'value="{b.gremien["bau"].pk}"' in seite and f'value="{b.gremien["amt"].pk}"' not in seite

    antwort = client.post(ziel, {**_einsicht(b, person), "organizations": []})
    assert antwort.status_code == 200 and "Bitte mindestens ein Gremium auswählen." in antwort.content.decode()
    zu_lang = {**_einsicht(b, person), "valid_until": date(heute().year + 7, 1, 1).isoformat()}
    seite = client.post(ziel, zu_lang).content.decode()
    assert befehle.ZU_LANG in seite and "Niederschrift 4/2026" in seite, "Eingaben bleiben stehen"

    antwort = client.post(ziel, _einsicht(b, person))
    assert antwort.status_code == 302, antwort.content.decode()[:500]
    einsicht = SessionMandateAccess.objects.get(person=person)
    antwort = client.post(ziel, {"access": str(einsicht.pk)})
    assert [str(m) for m in get_messages(antwort.wsgi_request)][-1] == "Die Einsicht ist aufgehoben."
    einsicht.refresh_from_db()
    assert einsicht.revoked_at is not None


@pytest.mark.parametrize("kennung", ["kein-uuid", "0b1f6a52-6f0c-4d0e-9a53-6a4b7c1d2e3f"])
def test_aufheben_nur_eigene_einsicht_der_person(b: Bestand, leitung: SessionUser, kennung: str) -> None:
    ziel = _adresse(b, "person_access", person_id=b.person().pk)
    assert _client(leitung).post(ziel, {"access": kennung}).status_code == 404


# =============================================================================
# „Betrifft Ortschaft“ an der Vorlage
# =============================================================================


def test_betrifft_ortschaft_im_formular_und_auf_der_seite(b: Bestand) -> None:
    schreibt = konto(b.tenant, can_view_papers=True, can_create_papers=True, can_edit_papers=True, **NOE)
    client = _client(schreibt)
    vorlage = b.vorlagen["bau"]
    vorlage.status = "draft"
    vorlage.save()
    ziel = _adresse(b, "paper_edit", paper_id=vorlage.pk)
    seite = client.get(ziel).content.decode()
    assert 'data-testid="betrifft-ortschaft"' in seite
    antwort = client.post(
        ziel,
        {
            "name": vorlage.name,
            "paper_type": vorlage.paper_type,
            "status": vorlage.status,
            "has_financial_impact": "False",
            "local_councils": [str(b.gremien["ortsrat"].pk)],
        },
    )
    assert antwort.status_code == 302, antwort.context["form"].errors
    assert list(SessionPaper.objects.get(pk=vorlage.pk).local_councils.all()) == [b.gremien["ortsrat"]]
    seite = client.get(_adresse(b, "paper_detail", paper_id=vorlage.pk)).content.decode()
    assert "Betrifft Ortschaft" in seite


def test_ohne_ortsraete_kein_feld(b: Bestand) -> None:
    b.gremien["ortsrat"].is_active = False
    b.gremien["ortsrat"].save()
    client = _client(konto(b.tenant, can_view_papers=True, can_create_papers=True, can_edit_papers=True, **NOE))
    assert "Betrifft Ortschaft" not in client.get(_adresse(b, "paper_create")).content.decode()
