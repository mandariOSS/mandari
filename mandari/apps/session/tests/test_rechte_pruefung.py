# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zentrale Prüfung ``darf()`` und Listenfilter je Objektart (Issue #773, ADR „Rechte mit Geltungsbereich“).

- Äquivalenz: Ohne Geltungsbereiche ergeben Listenfilter und Einzelprüfungen genau die bisherigen Regeln aus
  ``visibility.py`` und ``file_service.file_visible`` (Referenz unten, Stand vor der Umstellung) – für jede Kombination
  der Sicht- und NÖ-Rechte, jede Standardrolle und einen Bestand mit allen Ö/NÖ-Lagen. Ohne Schalter kostet der
  Zugriff keine Abfrage.
- Abnahme aus #773: „Sachbearbeitung“ für das Bauamt wirkt auf Vorlagen, die das Bauamt oder ein Sachgebiet darunter
  federführend bearbeitet, nicht auf (nichtöffentliche) Vorlagen des Hauptamts; „Sitzungsdienst“ für eine
  Körperschaft wirkt nur auf deren Gremien.
- Sieht nicht, was er nicht darf: ohne Schalter, abgelaufen, NÖ-Recht ohne Grundrecht im Bereich, bisherige
  Rechtenamen und nicht umgestellte Prüfstellen unverändert, Liste der Vorlagen in der Oberfläche.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Collection
from datetime import timedelta
from typing import Any, cast

import pytest
from django.db import connection
from django.db.models import Q
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionAgendaItem,
    SessionApplication,
    SessionBody,
    SessionCircularResolution,
    SessionConsultation,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.permissions import SessionPermissionChecker
from apps.session.rechte import kern, zuweisungen
from apps.session.rechte.bereiche import AMT, GREMIUM, KOERPERSCHAFT, bereich
from apps.session.rechte.pruefung import Zugriff, darf, geltungsbereiche, zugriff_fuer
from apps.session.services import file_service
from apps.session.visibility import (
    agenda_item_q,
    agenda_item_visible,
    circular_q,
    file_q,
    meeting_q,
    meeting_visible,
    paper_q,
    paper_visible,
)

pytestmark = pytest.mark.django_db

SICHTRECHTE = (
    "view_meetings",
    "view_non_public_meetings",
    "view_papers",
    "view_non_public_papers",
    "view_applications",
)
ALLE_HAEKCHEN = [f.name for f in SessionRole._meta.concrete_fields if f.name.startswith("can_")]


# =============================================================================
# Referenz: die Regeln vor der Umstellung (visibility.py, file_service.file_visible)
# =============================================================================


def _ref_meeting_q(permissions: Collection[str]) -> Q:
    return Q() if "view_non_public_meetings" in permissions else Q(is_public=True)


def _ref_agenda_item_q(permissions: Collection[str]) -> Q:
    return Q() if "view_non_public_meetings" in permissions else Q(is_public=True, meeting__is_public=True)


def _ref_paper_q(permissions: Collection[str]) -> Q:
    return Q() if "view_non_public_papers" in permissions else Q(is_public=True)


def _ref_file_q(permissions: Collection[str]) -> Q:
    parts: list[Q] = []
    if "view_papers" in permissions:
        at_paper = Q(paper__isnull=False)
        orphan = Q(paper__isnull=True, agenda_item__isnull=True, meeting__isnull=True, application__isnull=True)
        if "view_non_public_papers" not in permissions:
            at_paper &= Q(is_public=True, paper__is_public=True)
            orphan &= Q(is_public=True)
        parts += [at_paper, orphan]
    if "view_meetings" in permissions:
        at_item = Q(paper__isnull=True, agenda_item__isnull=False)
        at_meeting = Q(paper__isnull=True, agenda_item__isnull=True, meeting__isnull=False)
        if "view_non_public_meetings" not in permissions:
            at_item &= Q(is_public=True, agenda_item__is_public=True, agenda_item__meeting__is_public=True)
            at_meeting &= Q(is_public=True, meeting__is_public=True)
        parts += [at_item, at_meeting]
    if "view_applications" in permissions:
        parts.append(Q(paper__isnull=True, agenda_item__isnull=True, meeting__isnull=True, application__isnull=False))
    if not parts:
        return Q(pk__in=[])
    result = parts[0]
    for part in parts[1:]:
        result |= part
    return result


def _ref_file_visible(permissions: Collection[str], f: SessionFile) -> bool:
    if f.paper is not None:
        base, np, parent_public = "view_papers", "view_non_public_papers", f.paper.is_public
    elif f.agenda_item is not None:
        base, np = "view_meetings", "view_non_public_meetings"
        parent_public = f.agenda_item.is_public and f.agenda_item.meeting.is_public
    elif f.meeting is not None:
        base, np, parent_public = "view_meetings", "view_non_public_meetings", f.meeting.is_public
    elif f.application_id:
        base, np, parent_public = "view_applications", "view_applications", False
    else:
        base, np, parent_public = "view_papers", "view_non_public_papers", True
    if base not in permissions:
        return False
    if not f.is_public or not parent_public:
        return np in permissions
    return True


# =============================================================================
# Bestand
# =============================================================================


def _konto(tenant: SessionTenant, *rollen: SessionRole) -> SessionUser:
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    if rollen:
        konto.roles.add(*rollen)
    return konto


def _frisch(konto: SessionUser) -> SessionUser:
    return SessionUser.objects.select_related("tenant").prefetch_related("roles").get(pk=konto.pk)


def _rolle(tenant: SessionTenant, *rechte: str) -> SessionRole:
    flags = {name: name[4:] in rechte for name in ALLE_HAEKCHEN}
    return SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **flags)


def _datei(tenant: SessionTenant, *, public: bool, **ziel: Any) -> SessionFile:
    return SessionFile.objects.create(
        tenant=tenant, name=f"anlage-{uuid.uuid4().hex[:6]}.pdf", is_public=public, **ziel
    )


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Samtgemeinde Prüfung", slug="sg-pruefung")


@pytest.fixture
def bestand(tenant: SessionTenant) -> dict[str, list[Any]]:
    """Sitzungen, TOPs, Vorlagen und Anlagen in allen Ö/NÖ-Lagen."""
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    start = timezone.now() + timedelta(days=3)
    sitzungen = [
        SessionMeeting.objects.create(tenant=tenant, name=f"S{oe}", organization=gremium, start=start, is_public=oe)
        for oe in (True, False)
    ]
    tops = [
        SessionAgendaItem.objects.create(meeting=s, number=str(i), order=i, name=f"T{i}", is_public=oe)
        for s in sitzungen
        for i, oe in enumerate((True, False), start=1)
    ]
    vorlagen = [
        SessionPaper.objects.create(tenant=tenant, reference=f"V/{i}", name=f"V{i}", is_public=oe)
        for i, oe in enumerate((True, False))
    ]
    antrag = SessionApplication.objects.create(
        tenant=tenant,
        title="A",
        justification="x",
        resolution_proposal="y",
        submitter_name="N",
        submitter_email="n@x.de",
    )
    dateien = [_datei(tenant, public=oe, paper=v) for v in vorlagen for oe in (True, False)]
    dateien += [_datei(tenant, public=oe, agenda_item=t) for t in tops for oe in (True, False)]
    dateien += [_datei(tenant, public=oe, meeting=s) for s in sitzungen for oe in (True, False)]
    dateien += [_datei(tenant, public=oe) for oe in (True, False)]
    dateien += [_datei(tenant, public=oe, application=antrag) for oe in (True, False)]
    return {"sitzungen": sitzungen, "tops": tops, "vorlagen": vorlagen, "dateien": dateien}


def _pks(qs: Any) -> set[Any]:
    return set(qs.values_list("pk", flat=True))


# =============================================================================
# Äquivalenz ohne Geltungsbereiche
# =============================================================================


class TestAequivalenz:
    @pytest.mark.parametrize("rechte", [frozenset(k) for n in range(6) for k in itertools.combinations(SICHTRECHTE, n)])
    def test_listen_und_einzelpruefungen_wie_bisher(
        self, tenant: SessionTenant, bestand: dict[str, list[Any]], rechte: frozenset[str]
    ) -> None:
        zugriff = Zugriff(rechte)
        for als in (rechte, zugriff):
            assert _pks(SessionMeeting.objects.filter(meeting_q(als))) == _pks(
                SessionMeeting.objects.filter(_ref_meeting_q(rechte))
            )
            assert _pks(SessionAgendaItem.objects.filter(agenda_item_q(als))) == _pks(
                SessionAgendaItem.objects.filter(_ref_agenda_item_q(rechte))
            )
            assert _pks(SessionPaper.objects.filter(paper_q(als))) == _pks(
                SessionPaper.objects.filter(_ref_paper_q(rechte))
            )
            assert _pks(SessionFile.objects.filter(file_q(als))) == _pks(
                SessionFile.objects.filter(_ref_file_q(rechte))
            )
        for sitzung in bestand["sitzungen"]:
            assert (
                meeting_visible(zugriff, sitzung)
                == SessionMeeting.objects.filter(_ref_meeting_q(rechte), pk=sitzung.pk).exists()
            )
        for top in bestand["tops"]:
            assert (
                agenda_item_visible(zugriff, top)
                == SessionAgendaItem.objects.filter(_ref_agenda_item_q(rechte), pk=top.pk).exists()
            )
        for vorlage in bestand["vorlagen"]:
            assert paper_visible(zugriff, vorlage) == (vorlage.is_public or "view_non_public_papers" in rechte)
        for datei in bestand["dateien"]:
            assert file_service.file_visible(rechte, datei) == _ref_file_visible(rechte, datei)
            assert file_service.file_visible(zugriff, datei) == _ref_file_visible(rechte, datei)

    def test_ohne_schalter_gleiche_bedingungen_und_abfrage_nur_fuer_das_mandat(
        self, tenant: SessionTenant, bestand: dict[str, list[Any]]
    ) -> None:
        rollen = SessionRole.create_default_roles(tenant)
        nach_mandat_gefragt: set[str] = set()
        for rolle in rollen.values():
            konto = _frisch(_konto(tenant, rolle))
            namen = SessionPermissionChecker(konto).permissions
            with CaptureQueriesContext(connection) as abfragen:
                zugriff = zugriff_fuer(konto, rechtenamen=namen)
                bedingungen = [zugriff.sitzung_q(), zugriff.top_q(), zugriff.vorlage_q(), zugriff.anlage_q()]
            assert len(abfragen) <= 1, rolle.name
            if abfragen:
                nach_mandat_gefragt.add(rolle.name)
            assert set(zugriff) == namen, rolle.name
            for modell, bedingung, referenz in (
                (SessionMeeting, bedingungen[0], _ref_meeting_q(namen)),
                (SessionAgendaItem, bedingungen[1], _ref_agenda_item_q(namen)),
                (SessionPaper, bedingungen[2], _ref_paper_q(namen)),
            ):
                assert _pks(modell.objects.filter(bedingung)) == _pks(modell.objects.filter(referenz)), rolle.name
            assert _pks(SessionFile.objects.filter(bedingungen[3])) == _pks(
                SessionFile.objects.filter(_ref_file_q(namen))
            ), rolle.name
        # Nur wer in einem Bereich nichts ändern darf und dort Nichtöffentliches nicht über die Rolle sieht, kann es aus
        # dem Mandat sehen (Issue #761); alle anderen kosten keine Abfrage
        assert nach_mandat_gefragt == {"Datenschutz", "Kämmerei", "Lesezugriff", "Revision"}

    def test_jedes_haekchen_einzeln(self, tenant: SessionTenant, bestand: dict[str, list[Any]]) -> None:
        for name in ALLE_HAEKCHEN:
            rechte = {name[4:]}
            zugriff = Zugriff(rechte)
            assert _pks(SessionPaper.objects.filter(zugriff.vorlage_q())) == _pks(
                SessionPaper.objects.filter(_ref_paper_q(rechte))
            ), name
            assert _pks(SessionFile.objects.filter(zugriff.anlage_q())) == _pks(
                SessionFile.objects.filter(_ref_file_q(rechte))
            ), name


# =============================================================================
# Geltungsbereiche (Schalter an)
# =============================================================================


@pytest.fixture
def aufbau(tenant: SessionTenant) -> dict[str, Any]:
    """Samtgemeinde mit Mitgliedsgemeinde, Gremien beider, Ämterbaum und Unterlagen in beiden."""
    return aufbau_anlegen(tenant)


def aufbau_anlegen(tenant: SessionTenant) -> dict[str, Any]:
    """Bestand für Geltungsbereiche (Schalter an); auch für die Tests der umgestellten Seiten."""
    tenant.scoped_permissions_enabled = True
    tenant.save(update_fields=["scoped_permissions_enabled"])
    sg = SessionBody.objects.get(tenant=tenant, is_default=True)
    mg = SessionBody.objects.create(tenant=tenant, name="Gemeinde Mitglied", slug="mitglied", parent=sg)
    org = SessionOrganization.objects
    a: dict[str, Any] = {
        "sg": sg,
        "mg": mg,
        "sg_rat": org.create(tenant=tenant, body=sg, name="Samtgemeinderat", organization_type="council"),
        "sg_ausschuss": org.create(tenant=tenant, body=sg, name="Bauausschuss", organization_type="committee"),
        "mg_rat": org.create(tenant=tenant, body=mg, name="Gemeinderat", organization_type="council"),
        "mg_ausschuss": org.create(tenant=tenant, body=mg, name="Ortsausschuss", organization_type="committee"),
        "fachbereich": (fb := org.create(tenant=tenant, name="Fachbereich 2", organization_type="department")),
        "bauamt": (bau := org.create(tenant=tenant, name="Bauamt", organization_type="department", parent=fb)),
        "sachgebiet": org.create(tenant=tenant, name="Sachgebiet Hochbau", organization_type="department", parent=bau),
        "hauptamt": org.create(tenant=tenant, name="Hauptamt", organization_type="department"),
    }
    start = timezone.now() + timedelta(days=5)

    def sitzung(name: str, gremium: str, *, oe: bool) -> SessionMeeting:
        return SessionMeeting.objects.create(
            tenant=tenant, name=name, organization=a[gremium], start=start, is_public=oe
        )

    a["mg_noe"] = sitzung("MG-NOE", "mg_rat", oe=False)
    a["mg_oe"] = sitzung("MG-OE", "mg_rat", oe=True)
    a["sg_noe"] = sitzung("SG-NOE", "sg_rat", oe=False)
    a["sg_oe"] = sitzung("SG-OE", "sg_rat", oe=True)
    a["gemeinsam_noe"] = sitzung("GEMEINSAM-NOE", "mg_ausschuss", oe=False)
    a["gemeinsam_noe"].joint_organizations.add(a["mg_rat"])
    a["ausschuss_noe"] = sitzung("AUSSCHUSS-NOE", "mg_ausschuss", oe=False)
    a["top_sg_noe"] = SessionAgendaItem.objects.create(
        meeting=a["sg_oe"], number="9", order=9, name="TOP-SG-NOE", is_public=False
    )
    a["top_mg_noe"] = SessionAgendaItem.objects.create(
        meeting=a["mg_oe"], number="9", order=9, name="TOP-MG-NOE", is_public=False
    )

    def vorlage(name: str, amt: str, *, oe: bool, body: SessionBody | None = None) -> SessionPaper:
        return SessionPaper.objects.create(
            tenant=tenant, reference=name, name=name, is_public=oe, lead_department=a[amt], body=body or sg
        )

    a["v_sach_noe"] = vorlage("SACHGEBIET-NOE", "sachgebiet", oe=False)
    a["v_bau_oe"] = vorlage("BAUAMT-OE", "bauamt", oe=True)
    a["v_haupt_noe"] = vorlage("HAUPTAMT-NOE", "hauptamt", oe=False)
    a["v_haupt_oe"] = vorlage("HAUPTAMT-OE", "hauptamt", oe=True)
    a["f_sach_noe"] = _datei(tenant, public=False, paper=a["v_sach_noe"])
    a["f_haupt_noe"] = _datei(tenant, public=False, paper=a["v_haupt_noe"])
    a["f_haupt_oe"] = _datei(tenant, public=True, paper=a["v_haupt_oe"])
    a["rollen"] = SessionRole.create_default_roles(tenant)
    return a


def _zugewiesen(tenant: SessionTenant, rolle: SessionRole, art: str, kennung: Any, *rollen: SessionRole) -> Zugriff:
    konto = _konto(tenant, *rollen)
    zuweisungen.zuweisen(konto, rolle, bereich_art=art, bereich_kennung=kennung)
    return zugriff_fuer(_frisch(konto))


class TestAbnahme:
    def test_sachbearbeitung_fuer_das_bauamt(self, tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
        z = _zugewiesen(tenant, aufbau["rollen"]["clerk"], AMT, aufbau["bauamt"].pk)
        # Wirkt auf Vorlagen des Bauamts und eines Sachgebiets darunter, auch nichtöffentliche
        assert darf(z, "vorlage.bearbeiten", aufbau["v_sach_noe"])
        assert darf(z, "vorlage.sehen", aufbau["v_sach_noe"])
        assert darf(z, "vorlage.noe_sehen", aufbau["v_sach_noe"])
        assert darf(z, "vorlage.bearbeiten", aufbau["v_bau_oe"])
        # … nicht auf Vorlagen des Hauptamts, öffentlich oder nicht
        for v in ("v_haupt_noe", "v_haupt_oe"):
            assert not darf(z, "vorlage.sehen", aufbau[v]), v
            assert not darf(z, "vorlage.bearbeiten", aufbau[v]), v
        assert not darf(z, "vorlage.noe_sehen", aufbau["v_haupt_noe"])
        # Listen: nur Vorlagen und Anlagen im Bereich
        assert _pks(SessionPaper.objects.visible_to(z)) == {aufbau["v_sach_noe"].pk, aufbau["v_bau_oe"].pk}
        assert _pks(SessionFile.objects.visible_to(z)) == {aufbau["f_sach_noe"].pk}
        assert file_service.file_visible(z, aufbau["f_sach_noe"])
        assert not file_service.file_visible(z, aufbau["f_haupt_noe"])
        assert not file_service.file_visible(z, aufbau["f_haupt_oe"])
        # Ohne Objekt: das Recht gilt irgendwo, aber nicht mandantenweit
        assert darf(z, "vorlage.bearbeiten") and not z.mandantenweit("vorlage.bearbeiten")
        assert not darf(z, "sitzung.bearbeiten")

    def test_sachbearbeitung_mit_lesezugriff_im_ganzen_mandanten(
        self, tenant: SessionTenant, aufbau: dict[str, Any]
    ) -> None:
        rollen = aufbau["rollen"]
        z = _zugewiesen(tenant, rollen["clerk"], AMT, aufbau["bauamt"].pk, rollen["viewer"])
        # Lesezugriff mandantenweit: alle öffentlichen Vorlagen; nichtöffentlich nur die des Bauamts
        assert _pks(SessionPaper.objects.visible_to(z)) == {
            aufbau["v_sach_noe"].pk,
            aufbau["v_bau_oe"].pk,
            aufbau["v_haupt_oe"].pk,
        }
        assert darf(z, "vorlage.sehen", aufbau["v_haupt_oe"])
        assert not darf(z, "vorlage.sehen", aufbau["v_haupt_noe"])
        assert not darf(z, "vorlage.bearbeiten", aufbau["v_haupt_oe"])
        assert _pks(SessionFile.objects.filter(paper__isnull=False).visible_to(z)) == {
            aufbau["f_sach_noe"].pk,
            aufbau["f_haupt_oe"].pk,
        }

    def test_sitzungsdienst_fuer_eine_koerperschaft(self, tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
        z = _zugewiesen(tenant, aufbau["rollen"]["clerk"], KOERPERSCHAFT, aufbau["mg"].pk)
        # Wirkt nur auf die Gremien der Mitgliedsgemeinde (gemeinsame Sitzung: beteiligt)
        for s in ("mg_noe", "mg_oe", "gemeinsam_noe", "ausschuss_noe"):
            assert darf(z, "sitzung.bearbeiten", aufbau[s]), s
            assert darf(z, "sitzung.sehen", aufbau[s]), s
        for s in ("sg_noe", "sg_oe"):
            assert not darf(z, "sitzung.bearbeiten", aufbau[s]), s
            assert not darf(z, "sitzung.sehen", aufbau[s]), s
        assert darf(z, "sitzung.noe_sehen", aufbau["top_mg_noe"])
        assert not darf(z, "sitzung.noe_sehen", aufbau["top_sg_noe"])
        assert _pks(SessionMeeting.objects.visible_to(z)) == {
            aufbau["mg_noe"].pk,
            aufbau["mg_oe"].pk,
            aufbau["gemeinsam_noe"].pk,
            aufbau["ausschuss_noe"].pk,
        }
        assert aufbau["top_mg_noe"].pk in _pks(SessionAgendaItem.objects.visible_to(z))
        assert aufbau["top_sg_noe"].pk not in _pks(SessionAgendaItem.objects.visible_to(z))

    def test_gemeinsame_sitzung_ueber_das_beteiligte_gremium(
        self, tenant: SessionTenant, aufbau: dict[str, Any]
    ) -> None:
        z = _zugewiesen(tenant, aufbau["rollen"]["clerk"], GREMIUM, aufbau["mg_rat"].pk)
        # Beteiligt an der gemeinsamen Sitzung, nicht an der eigenen Sitzung des Ausschusses
        assert darf(z, "sitzung.noe_sehen", aufbau["gemeinsam_noe"])
        assert not darf(z, "sitzung.sehen", aufbau["ausschuss_noe"])
        assert _pks(SessionMeeting.objects.visible_to(z)) == {
            aufbau["mg_noe"].pk,
            aufbau["mg_oe"].pk,
            aufbau["gemeinsam_noe"].pk,
        }

    def test_geltungsbereiche_der_objekte(self, aufbau: dict[str, Any]) -> None:
        v = aufbau["v_sach_noe"]
        SessionConsultation.objects.create(paper=v, organization=aufbau["mg_rat"])
        lesen = {b.kennung for b in geltungsbereiche(v, lesen=True)}
        schreiben = {b.kennung for b in geltungsbereiche(v)}
        assert lesen == {str(aufbau["sg"].pk), str(aufbau["sachgebiet"].pk), str(aufbau["mg_rat"].pk)}
        # Die Beratungsfolge gibt nur Leserechte
        assert schreiben == {str(aufbau["sg"].pk), str(aufbau["sachgebiet"].pk)}
        assert {b.kennung for b in geltungsbereiche(aufbau["gemeinsam_noe"])} == {
            str(aufbau["mg_ausschuss"].pk),
            str(aufbau["mg_rat"].pk),
        }


class TestSiehtNicht:
    def test_ohne_schalter_wirken_bereiche_nicht(self, tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
        konto = _konto(tenant)
        zuweisungen.zuweisen(konto, aufbau["rollen"]["clerk"], bereich_art=AMT, bereich_kennung=aufbau["bauamt"].pk)
        tenant.scoped_permissions_enabled = False
        tenant.save(update_fields=["scoped_permissions_enabled"])
        z = zugriff_fuer(_frisch(konto))
        assert not darf(z, "vorlage.sehen", aufbau["v_sach_noe"])
        assert not darf(z, "vorlage.bearbeiten")
        assert _pks(SessionPaper.objects.visible_to(z)) == {aufbau["v_bau_oe"].pk, aufbau["v_haupt_oe"].pk}

    def test_abgelaufen_und_kuenftig(self, tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
        konto = _konto(tenant, aufbau["rollen"]["viewer"])
        clerk, bau = aufbau["rollen"]["clerk"], aufbau["bauamt"].pk
        zuweisungen.zuweisen(
            konto, clerk, bereich_art=AMT, bereich_kennung=bau, gueltig_bis=timezone.localdate() - timedelta(days=1)
        )
        zuweisungen.zuweisen(
            konto, clerk, bereich_art=AMT, bereich_kennung=bau, gueltig_von=timezone.localdate() + timedelta(days=1)
        )
        z = zugriff_fuer(_frisch(konto))
        assert not darf(z, "vorlage.noe_sehen", aufbau["v_sach_noe"])
        assert aufbau["v_sach_noe"].pk not in _pks(SessionPaper.objects.visible_to(z))

    def test_noe_recht_ohne_grundrecht_im_bereich(self, tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
        nur_noe = _rolle(tenant, "view_non_public_papers", "view_non_public_meetings")
        z = _zugewiesen(tenant, nur_noe, AMT, aufbau["bauamt"].pk)
        assert not z.vorlage_aemter
        assert not darf(z, "vorlage.noe_sehen", aufbau["v_sach_noe"])
        assert aufbau["v_sach_noe"].pk not in _pks(SessionPaper.objects.visible_to(z))
        z = _zugewiesen(tenant, nur_noe, KOERPERSCHAFT, aufbau["mg"].pk)
        assert not z.sitzung_gremien
        assert aufbau["mg_noe"].pk not in _pks(SessionMeeting.objects.visible_to(z))

    def test_bisherige_namen_und_alte_pruefstellen_unveraendert(
        self, tenant: SessionTenant, aufbau: dict[str, Any]
    ) -> None:
        rollen = aufbau["rollen"]
        z = _zugewiesen(tenant, rollen["clerk"], AMT, aufbau["bauamt"].pk, rollen["viewer"])
        assert "view_non_public_papers" not in z
        assert set(z) == SessionPermissionChecker(z.session_user).permissions
        # Eine Prüfstelle, die die Menge kopiert, fällt auf die bisherige Regel zurück: nichts Nichtöffentliches
        assert _pks(SessionPaper.objects.visible_to(set(z))) == {aufbau["v_bau_oe"].pk, aufbau["v_haupt_oe"].pk}
        assert not paper_visible(frozenset(z), aufbau["v_sach_noe"])

    def test_vorlagenliste_der_oberflaeche(self, tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
        rollen = aufbau["rollen"]
        konto = _konto(tenant, rollen["viewer"])
        zuweisungen.zuweisen(konto, rollen["clerk"], bereich_art=AMT, bereich_kennung=aufbau["bauamt"].pk)
        client = Client()
        client.force_login(konto.user)
        seite = client.get(f"/session/{tenant.slug}/papers/")
        assert seite.status_code == 200
        inhalt = seite.content.decode()
        assert "SACHGEBIET-NOE" in inhalt and "HAUPTAMT-OE" in inhalt
        assert "HAUPTAMT-NOE" not in inhalt
        # Detailseite: Vorlage des Hauptamts nicht erreichbar, die des Sachgebiets schon
        assert client.get(f"/session/{tenant.slug}/papers/{aufbau['v_haupt_noe'].pk}/").status_code == 404
        assert client.get(f"/session/{tenant.slug}/papers/{aufbau['v_sach_noe'].pk}/").status_code == 200

    def test_unbekanntes_recht_ist_ein_fehler(self, aufbau: dict[str, Any]) -> None:
        with pytest.raises(ValueError, match="Unbekanntes Recht"):
            darf(Zugriff({"view_papers"}), "vorlage.lesen", aufbau["v_bau_oe"])
        with pytest.raises(ValueError):
            darf(Zugriff({"view_papers"}), "vorlage.noe_sehen", aufbau["mg_oe"])


class TestBefundeDerPruefung:
    """Befunde der unabhängigen Prüfung von #1748: nicht mehr Rechte als laut ADR."""

    def test_beratungsfolge_gibt_in_der_oberflaeche_keine_rechte(
        self, tenant: SessionTenant, aufbau: dict[str, Any]
    ) -> None:
        # Bearbeiten und Freigeben mandantenweit, NÖ-Sicht nur für den Gemeinderat der Mitgliedsgemeinde
        rollen = aufbau["rollen"]
        bearbeiten = _rolle(tenant, "view_papers", "edit_papers", "approve_papers")
        z = _zugewiesen(tenant, rollen["clerk"], GREMIUM, aufbau["mg_rat"].pk, bearbeiten)
        personal = aufbau["v_haupt_noe"]
        SessionConsultation.objects.create(paper=personal, organization=aufbau["mg_rat"])
        # Die lesende Sicht der Schnittstelle kennt die Beratungsfolge …
        assert z.vorlage_gremien == {str(aufbau["mg_rat"].pk)}
        # … Listen, Einzelprüfung und Schreibwege der Oberfläche nicht
        assert personal.pk not in _pks(SessionPaper.objects.visible_to(z))
        assert not paper_visible(z, personal)
        assert not darf(z, "vorlage.sehen", personal)
        assert not darf(z, "vorlage.bearbeiten", personal)
        assert not darf(z, "vorlage.freigeben", personal)

    def test_umlaufverfahren_nur_im_bereich(self, tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
        def umlauf(gremium: str) -> SessionCircularResolution:
            return SessionCircularResolution.objects.create(
                tenant=tenant,
                organization=aufbau[gremium],
                title=f"UMLAUF-{gremium}",
                resolution_text="x",
                deadline=timezone.localdate(),
                is_public=False,
            )

        mg, sg = umlauf("mg_rat"), umlauf("sg_rat")
        z = _zugewiesen(tenant, aufbau["rollen"]["clerk"], GREMIUM, aufbau["mg_rat"].pk)
        assert _pks(SessionCircularResolution.objects.filter(circular_q(z))) == {mg.pk}
        assert darf(z, "umlauf.sehen", mg) and not darf(z, "umlauf.sehen", sg)
        # Ohne Geltungsbereich wie bisher: nichtöffentliche Umläufe nur mit dem NÖ-Recht für Sitzungen
        assert not _pks(SessionCircularResolution.objects.filter(circular_q({"view_meetings"})))
        assert _pks(SessionCircularResolution.objects.filter(circular_q({"view_non_public_meetings"}))) == {
            mg.pk,
            sg.pk,
        }

    def test_unbekannter_typ_mit_oeffentlichkeit_ist_ein_fehler(self) -> None:
        class Fremd:
            is_public = False

        with pytest.raises(ValueError, match="keine Regel"):
            darf(Zugriff({"view_meetings"}), "sitzung.sehen", Fremd())

    def test_noe_der_niederschrift_braucht_das_eigene_recht(self, aufbau: dict[str, Any]) -> None:
        kontext = kern.Zugriffskontext(mandantenweit=frozenset({"sitzung.sehen", "sitzung.noe_sehen"}))
        z = Zugriff(kontext=kontext)
        assert darf(z, "sitzung.noe_sehen", aufbau["mg_noe"])
        assert not darf(z, "niederschrift.noe_sehen", aufbau["mg_noe"])

    def test_recht_wirkt_nur_in_passenden_bereichsarten(self, aufbau: dict[str, Any]) -> None:
        gremium = frozenset({bereich(GREMIUM, aufbau["mg_rat"].pk)})
        kontext = kern.Zugriffskontext(bereiche={"sitzungsgeld.erfassen": gremium, "sitzung.bearbeiten": gremium})
        z = Zugriff(kontext=kontext)
        assert darf(z, "sitzung.bearbeiten", aufbau["mg_oe"])
        assert not darf(z, "sitzungsgeld.erfassen", aufbau["mg_oe"])
        assert not darf(z, "sitzungsgeld.erfassen")
