# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stufe „vertraulich“ in der zentralen Prüfung (Issue #774, ``rechte.kreis``, ``rechte.pruefung``, ``visibility.Sicht``).

- Abnahme: Vertrauliches sieht nur der benannte Kreis, nie wer allein allgemeine NÖ-Rechte hat, auch nicht die
  Administration; die Benennung ersetzt nicht das Grundrecht.
- Kreis über Person, Rolle, Amt und Gremium nach dem heutigen Tag; TOPs auch über Vorlage und Oberpunkt.
- Listenfilter und Prüfung geladener Objekte liefern für jede Person dasselbe.
- Dienste, bloße Rechtenamen und Vertretungen sehen nichts Vertrauliches.
"""

from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, cast

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionAgendaItem,
    SessionConfidentialAccess,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionRole,
    SessionRoleAssignment,
    SessionTenant,
    SessionUser,
)
from apps.session.rechte.pruefung import Zugriff, darf, zugriff_fuer
from apps.session.visibility import Sicht, sicht_fuer_dienst, sicht_fuer_person

pytestmark = pytest.mark.django_db

ALLE_HAEKCHEN = [f.name for f in SessionRole._meta.concrete_fields if f.name.startswith("can_")]
SICHT = ("view_meetings", "view_non_public_meetings", "view_papers", "view_non_public_papers")
GRUND = ("view_meetings", "view_papers")


def _rolle(tenant: SessionTenant, *rechte: str, **felder: Any) -> SessionRole:
    haekchen = {name: name[4:] in rechte for name in ALLE_HAEKCHEN}
    return SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **haekchen, **felder)


def _konto(tenant: SessionTenant, *rechte: str) -> SessionUser:
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    konto.roles.add(_rolle(tenant, *rechte))
    return konto


def _zugriff(konto: SessionUser, tag: date | None = None) -> Zugriff:
    frisch = SessionUser.objects.select_related("tenant", "user").prefetch_related("roles").get(pk=konto.pk)
    return zugriff_fuer(frisch, tag=tag)


@dataclass
class Bestand:
    """Sitzungen, TOPs, Vorlagen und Anlagen in allen Lagen, dazu die Namen der vertraulichen."""

    tenant: SessionTenant
    gremium: SessionOrganization
    vorlagen: dict[str, SessionPaper] = field(default_factory=dict)
    tops: dict[str, SessionAgendaItem] = field(default_factory=dict)
    dateien: dict[str, SessionFile] = field(default_factory=dict)

    def benennen(self, objekt: Any, **wer: Any) -> None:
        name = {"SessionPaper": "paper", "SessionAgendaItem": "agenda_item", "SessionFile": "file"}
        SessionConfidentialAccess.objects.create(tenant=self.tenant, **{name[type(objekt).__name__]: objekt}, **wer)


@pytest.fixture
def bestand() -> Bestand:
    tenant = SessionTenant.objects.create(name="Stadt Vertraulich", slug="stadt-vertraulich")
    b = Bestand(tenant=tenant, gremium=SessionOrganization.objects.create(tenant=tenant, name="Rat"))
    start = timezone.now() + timedelta(days=3)

    for name, stufe in (("oe", {"is_public": True}), ("noe", {"is_public": False}), ("vertr", {})):
        werte = stufe or {"is_public": False, "is_confidential": True}
        b.vorlagen[name] = SessionPaper.objects.create(
            tenant=tenant, reference=f"V/{name}", name=name, status="approved", **werte
        )
    for sitzung_oe in (True, False):
        s = "oe" if sitzung_oe else "noe"
        sitzung = SessionMeeting.objects.create(
            tenant=tenant, name=s, organization=b.gremium, start=start, is_public=sitzung_oe
        )

        def top(name: str, *, sitzung: SessionMeeting = sitzung, prefix: str = s, **werte: Any) -> SessionAgendaItem:
            punkt = SessionAgendaItem.objects.create(
                meeting=sitzung, number=str(len(b.tops)), order=len(b.tops), name=name, **werte
            )
            b.tops[f"{prefix}-{name}"] = punkt
            return punkt

        top("oe", is_public=True)
        top("noe", is_public=False)
        eigen = top("vertr", is_public=False, is_confidential=True)
        top("vertr-unter", is_public=False, parent=eigen)
        vorlage = top("vorlage", is_public=False, paper=b.vorlagen["vertr"])
        top("vorlage-unter", is_public=False, parent=vorlage)
        b.dateien[f"{s}-sitzung-vertr"] = _datei(b, meeting=sitzung, is_public=False, is_confidential=True)
    for name, ziel in [*b.vorlagen.items(), *b.tops.items()]:
        feld = "paper" if isinstance(ziel, SessionPaper) else "agenda_item"
        b.dateien[f"{name}-oe"] = _datei(b, is_public=True, **{feld: ziel})
        b.dateien[f"{name}-noe"] = _datei(b, is_public=False, **{feld: ziel})
        b.dateien[f"{name}-vertr"] = _datei(b, is_public=False, is_confidential=True, **{feld: ziel})
    b.dateien["ohne-vertr"] = _datei(b, is_public=False, is_confidential=True)
    return b


def _datei(b: Bestand, **werte: Any) -> SessionFile:
    return SessionFile.objects.create(tenant=b.tenant, name=f"{uuid.uuid4().hex[:6]}.pdf", **werte)


def _sichtbar(b: Bestand, zugriff: Zugriff) -> dict[str, set[str]]:
    """Was die Listen zeigen; prüft dabei, dass die Einzelprüfung am geladenen Objekt dasselbe sagt."""
    ergebnis = {}
    for art, objekte, liste, einzeln in (
        ("vorlagen", b.vorlagen, SessionPaper.objects.filter(zugriff.vorlage_q()), zugriff.sieht_vorlage),
        ("tops", b.tops, SessionAgendaItem.objects.filter(zugriff.top_q()), zugriff.sieht_top),
        ("dateien", b.dateien, SessionFile.objects.filter(zugriff.anlage_q()), zugriff.sieht_anlage),
    ):
        pks = set(liste.values_list("pk", flat=True))
        namen = {name for name, objekt in objekte.items() if objekt.pk in pks}
        frisch = {name: type(objekt)._default_manager.get(pk=objekt.pk) for name, objekt in objekte.items()}
        assert namen == {name for name, objekt in frisch.items() if einzeln(objekt)}, art
        ergebnis[art] = namen
    return ergebnis


def _vertraulich(namen: set[str]) -> set[str]:
    return {name for name in namen if "vertr" in name or "vorlage" in name}


# =============================================================================
# Abnahme
# =============================================================================


@pytest.mark.parametrize("rechte", [k for n in range(5) for k in itertools.combinations(SICHT, n)])
def test_allgemeine_rechte_reichen_nie(bestand: Bestand, rechte: tuple[str, ...]) -> None:
    for zugriff in (Zugriff(rechte), _zugriff(_konto(bestand.tenant, *rechte))):
        for namen in _sichtbar(bestand, zugriff).values():
            assert _vertraulich(namen) == set()


def test_auch_die_administration_sieht_nichts_ohne_benennung(bestand: Bestand) -> None:
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=bestand.tenant)
    konto.roles.add(_rolle(bestand.tenant, is_admin=True))
    for namen in _sichtbar(bestand, _zugriff(konto)).values():
        assert _vertraulich(namen) == set()


def test_nicht_vertrauliches_bleibt_wie_es_ist(bestand: Bestand) -> None:
    alles = _sichtbar(bestand, _zugriff(_konto(bestand.tenant, *SICHT)))
    assert alles["vorlagen"] == {"oe", "noe"}
    assert alles["tops"] == {"oe-oe", "oe-noe", "noe-oe", "noe-noe"}
    ohne_noe = _sichtbar(bestand, _zugriff(_konto(bestand.tenant, *GRUND)))
    assert ohne_noe["vorlagen"] == {"oe"} and ohne_noe["tops"] == {"oe-oe"}
    assert ohne_noe["dateien"] == {"oe-oe", "oe-oe-oe"}


@pytest.mark.parametrize("rechte", [GRUND, SICHT])
def test_vorlage_im_kreis(bestand: Bestand, rechte: tuple[str, ...]) -> None:
    """Die Benennung für die Vorlage öffnet Vorlage, Anlagen und ihre TOPs – in sichtbaren Sitzungen."""
    konto = _konto(bestand.tenant, *rechte)
    bestand.benennen(bestand.vorlagen["vertr"], session_user=konto)
    sichtbar = _sichtbar(bestand, _zugriff(konto))
    assert _vertraulich(sichtbar["vorlagen"]) == {"vertr"}
    erwartet = {"oe-vorlage", "oe-vorlage-unter"}
    if rechte is SICHT:
        erwartet |= {"noe-vorlage", "noe-vorlage-unter"}
    assert _vertraulich(sichtbar["tops"]) == erwartet
    # Die vertrauliche Anlage an der Vorlage und am TOP hat ihren eigenen Kreis
    assert _vertraulich(sichtbar["dateien"]) == {
        f"{name}-{lage}" for name in {"vertr", *erwartet} for lage in ("oe", "noe")
    }


def test_top_im_kreis_oeffnet_die_vorlage_nicht(bestand: Bestand) -> None:
    konto = _konto(bestand.tenant, *GRUND)
    bestand.benennen(bestand.tops["oe-vertr"], session_user=konto)
    bestand.benennen(bestand.tops["oe-vorlage"], session_user=konto)
    # Ohne das Recht auf die nichtöffentliche Sitzung bleibt auch der benannte TOP dort verborgen
    bestand.benennen(bestand.tops["noe-vertr"], session_user=konto)
    sichtbar = _sichtbar(bestand, _zugriff(konto))
    assert _vertraulich(sichtbar["tops"]) == {"oe-vertr", "oe-vertr-unter", "oe-vorlage", "oe-vorlage-unter"}
    assert _vertraulich(sichtbar["vorlagen"]) == set()


def test_anlage_im_kreis_braucht_das_bezugsobjekt(bestand: Bestand) -> None:
    konto = _konto(bestand.tenant, *GRUND)
    vertraulich = {name: datei for name, datei in bestand.dateien.items() if datei.is_confidential}
    for datei in vertraulich.values():
        bestand.benennen(datei, session_user=konto)
    sichtbar = _sichtbar(bestand, _zugriff(konto))["dateien"] & set(vertraulich)
    assert sichtbar == {"oe-vertr", "oe-oe-vertr", "oe-sitzung-vertr", "ohne-vertr"}


def test_ohne_grundrecht_hilft_die_benennung_nicht(bestand: Bestand) -> None:
    konto = _konto(bestand.tenant)
    vorlage = bestand.vorlagen["vertr"]
    bestand.benennen(vorlage, session_user=konto)
    bestand.benennen(bestand.tops["oe-vertr"], session_user=konto)
    zugriff = _zugriff(konto)
    assert not darf(zugriff, "vorlage.sehen", vorlage)
    assert not darf(zugriff, "vorlage.noe_sehen", vorlage)
    assert not darf(zugriff, "sitzung.noe_sehen", bestand.tops["oe-vertr"])


def test_schreiben_nur_im_kreis(bestand: Bestand) -> None:
    vorlage = bestand.vorlagen["vertr"]
    konto = _konto(bestand.tenant, *SICHT, "edit_papers", "approve_papers")
    assert not darf(_zugriff(konto), "vorlage.bearbeiten", vorlage)
    assert not darf(_zugriff(konto), "vorlage.freigeben", vorlage)
    bestand.benennen(vorlage, session_user=konto)
    assert darf(_zugriff(konto), "vorlage.bearbeiten", vorlage)
    assert darf(_zugriff(konto), "vorlage.noe_sehen", vorlage)


# =============================================================================
# Wer im Kreis steht
# =============================================================================


def test_rolle(bestand: Bestand) -> None:
    vorlage = bestand.vorlagen["vertr"]
    rolle = _rolle(bestand.tenant, *GRUND)
    konto, andere = _konto(bestand.tenant, *SICHT), _konto(bestand.tenant, *SICHT)
    bestand.benennen(vorlage, role=rolle)
    assert not _zugriff(konto).sieht_vorlage(vorlage)
    konto.roles.add(rolle)
    assert _zugriff(konto).sieht_vorlage(vorlage) and not _zugriff(andere).sieht_vorlage(vorlage)


def test_rolle_befristet_nur_mandantenweit_und_am_tag(bestand: Bestand) -> None:
    vorlage = bestand.vorlagen["vertr"]
    tenant = bestand.tenant
    rolle = _rolle(tenant, *GRUND)
    konto = _konto(tenant, *SICHT)
    heute = timezone.localdate()
    bestand.benennen(vorlage, role=rolle)
    SessionRoleAssignment.objects.create(tenant=tenant, user=konto, role=rolle, valid_until=heute)
    assert not _zugriff(konto).sieht_vorlage(vorlage)  # Schalter aus: befristete Zuweisungen wirken nicht
    tenant.scoped_permissions_enabled = True
    tenant.save()
    assert _zugriff(konto).sieht_vorlage(vorlage)
    assert not _zugriff(konto, heute + timedelta(days=1)).sieht_vorlage(vorlage)
    SessionRoleAssignment.objects.filter(user=konto, valid_until=heute).delete()
    SessionRoleAssignment.objects.create(
        tenant=tenant, user=konto, role=rolle, scope_type="gremium", scope_id=bestand.gremium.pk
    )
    assert not _zugriff(konto).sieht_vorlage(vorlage)


def test_amt_ohne_untergeordnete(bestand: Bestand) -> None:
    vorlage = bestand.vorlagen["vertr"]
    amt = SessionOrganization.objects.create(tenant=bestand.tenant, name="Rechtsamt", organization_type="department")
    konto = _konto(bestand.tenant, *SICHT)
    bestand.benennen(vorlage, organization=amt)
    assert not _zugriff(konto).sieht_vorlage(vorlage)
    konto.departments.add(amt)
    assert _zugriff(konto).sieht_vorlage(vorlage)


def test_gremium_nur_mit_laufender_besetzung_und_konto(bestand: Bestand) -> None:
    vorlage = bestand.vorlagen["vertr"]
    konto = _konto(bestand.tenant, *SICHT)
    bestand.benennen(vorlage, organization=bestand.gremium)
    person = SessionPerson.objects.create(tenant=bestand.tenant, given_name="Ada", family_name="Rat")
    heute = timezone.localdate()
    besetzung = SessionOrganizationMembership.objects.create(
        organization=bestand.gremium, person=person, start_date=heute - timedelta(days=30), end_date=heute
    )
    assert not _zugriff(konto).sieht_vorlage(vorlage)  # nicht verknüpft
    person.account = konto.user
    person.save()
    assert _zugriff(konto).sieht_vorlage(vorlage)
    assert not _zugriff(konto, heute + timedelta(days=1)).sieht_vorlage(vorlage)
    besetzung.end_date = None
    besetzung.save()
    person.is_active = False
    person.save()
    assert not _zugriff(konto).sieht_vorlage(vorlage)


def test_kein_kreis_aus_einem_anderen_mandanten(bestand: Bestand) -> None:
    """Dasselbe Konto in zwei Mandanten: Die Benennung gilt nur im eigenen."""
    fremd = SessionTenant.objects.create(name="Nachbarstadt", slug="nachbarstadt")
    konto = _konto(bestand.tenant, *SICHT)
    dort = SessionUser.objects.create(user=konto.user, tenant=fremd)
    SessionConfidentialAccess.objects.create(tenant=fremd, paper=bestand.vorlagen["vertr"], session_user=dort)
    assert not _zugriff(konto).sieht_vorlage(bestand.vorlagen["vertr"])


# =============================================================================
# Sicht der Schnittstelle
# =============================================================================


def _sicht(b: Bestand, sicht: Sicht) -> dict[str, set[str]]:
    ergebnis = {}
    for art, objekte, liste, einzeln in (
        ("vorlagen", b.vorlagen, SessionPaper.objects.filter(sicht.vorlage_noe_q()), sicht.vorlage_noe),
        ("tops", b.tops, SessionAgendaItem.objects.filter(sicht.top_noe_q()), sicht.top_noe),
    ):
        pks = set(liste.values_list("pk", flat=True))
        namen = {name for name, objekt in objekte.items() if objekt.pk in pks}
        frisch = {name: type(objekt)._default_manager.get(pk=objekt.pk) for name, objekt in objekte.items()}
        assert namen == {name for name, objekt in frisch.items() if einzeln(objekt)}, art
        ergebnis[art] = namen
    # Anlagen: Die Liste enthält zusätzlich die öffentlichen, deshalb zählen hier nur die nichtöffentlichen
    pks = set(SessionFile.objects.filter(sicht.file_q()).values_list("pk", flat=True))
    dateien = {n: SessionFile.objects.get(pk=d.pk) for n, d in b.dateien.items() if not d.is_public}
    namen = {name for name, datei in dateien.items() if datei.pk in pks}
    assert namen == {name for name, datei in dateien.items() if sicht.anlage_noe(datei)}
    return {**ergebnis, "dateien": namen}


def test_sicht_dienst_sieht_nichts_vertrauliches(bestand: Bestand) -> None:
    for sicht in (sicht_fuer_dienst(), sicht_fuer_person(_konto(bestand.tenant, *SICHT))):
        for namen in _sicht(bestand, sicht).values():
            assert namen and _vertraulich(namen) == set()


def test_sicht_person_im_kreis(bestand: Bestand) -> None:
    konto = _konto(bestand.tenant, *GRUND)
    bestand.benennen(bestand.vorlagen["vertr"], session_user=konto)
    bestand.benennen(bestand.dateien["oe-vertr"], session_user=konto)
    konto = SessionUser.objects.select_related("tenant", "user").get(pk=konto.pk)
    gezeigt = _sicht(bestand, sicht_fuer_person(konto))
    assert gezeigt["vorlagen"] == {"vertr"}
    assert gezeigt["tops"] == {"oe-vorlage", "oe-vorlage-unter"}
    assert gezeigt["dateien"] == {"vertr-noe", "oe-vertr", "oe-vorlage-noe", "oe-vorlage-unter-noe"}


# =============================================================================
# Bestand, Datenbankregeln, Kosten
# =============================================================================


def test_neuer_top_folgt_vorlage_und_oberpunkt(bestand: Bestand) -> None:
    for name in ("oe-vertr-unter", "oe-vorlage", "oe-vorlage-unter"):
        assert bestand.tops[name].is_confidential and not bestand.tops[name].is_public


@pytest.mark.parametrize("name", ["vorlagen", "tops", "dateien"])
def test_vertraulich_ist_nie_oeffentlich(bestand: Bestand, name: str) -> None:
    objekt = next(o for o in getattr(bestand, name).values() if o.is_confidential)
    with pytest.raises(IntegrityError), transaction.atomic():
        type(objekt)._default_manager.filter(pk=objekt.pk).update(is_public=True)


def test_je_zeile_ein_objekt_und_ein_empfaenger(bestand: Bestand) -> None:
    konto = _konto(bestand.tenant)
    for werte in (
        {"paper": bestand.vorlagen["vertr"]},
        {"session_user": konto},
        {"paper": bestand.vorlagen["vertr"], "agenda_item": bestand.tops["oe-vertr"], "session_user": konto},
        {"paper": bestand.vorlagen["vertr"], "organization": bestand.gremium, "session_user": konto},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            SessionConfidentialAccess.objects.create(tenant=bestand.tenant, **werte)


def test_listenfilter_liest_den_kreis_bei_jeder_abfrage(bestand: Bestand) -> None:
    """Die übersetzte Unterabfrage merkt sich das SQL, nicht das Ergebnis: Benennen und Entziehen wirken sofort."""
    konto = _konto(bestand.tenant, *SICHT)
    filter_q = _zugriff(konto).vorlage_q()
    vorlage = bestand.vorlagen["vertr"]
    assert not SessionPaper.objects.filter(filter_q, pk=vorlage.pk).exists()
    bestand.benennen(vorlage, session_user=konto)
    assert SessionPaper.objects.filter(filter_q, pk=vorlage.pk).exists()
    SessionConfidentialAccess.objects.all().delete()
    assert not SessionPaper.objects.filter(filter_q, pk=vorlage.pk).exists()


def test_ohne_vertrauliches_keine_zusaetzliche_abfrage(bestand: Bestand) -> None:
    zugriff = _zugriff(_konto(bestand.tenant, *SICHT))
    objekte = [bestand.vorlagen["noe"], bestand.tops["oe-noe"], bestand.dateien["noe-noe"]]
    with CaptureQueriesContext(connection) as abfragen:
        assert all(zugriff.sieht(objekt) for objekt in objekte)
    assert len(abfragen) == 0
    with CaptureQueriesContext(connection) as abfragen:
        for name in ("vertr", "vertr", "vertr"):
            assert not zugriff.sieht_vorlage(bestand.vorlagen[name])
        assert not zugriff.sieht_top(bestand.tops["oe-vertr"])
    assert len(abfragen) == 1  # der Kreis der Person, einmal
