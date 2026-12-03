# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente und Ordner mit anderen Organisationen teilen (Issue #582, ADR 2026-12-03).

Fraktion A (Partei X, Landesverband) teilt mit Fraktion B (Partei X, Bundespartei). Fraktion C gehört zu Partei Y.
Geprüft werden die Zugriffsregel (``access_level`` und ``shared_with`` stimmen überein), das Verzeichnis (nur dieselbe
Partei, nie eine Liste), die Befehle mit Prüfprotokoll und Benachrichtigung, die Seiten in beiden Erscheinungsbildern
und der Schlüssel (Inhalte bleiben unter dem Schlüssel von A).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import dataclass
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.common.encryption import DecryptionError, TenantEncryption
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.tenants.models import Membership, PartyGroup
from apps.work.befehle.organisationsfreigaben import NICHT_IM_VERZEICHNIS
from apps.work.faction.models import FactionAuditLog
from apps.work.motions import organisationsfreigaben as dienst
from apps.work.motions.models import DocumentFolder, Motion, MotionDocument, OrganizationShare
from apps.work.notifications.models import Notification

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
TEILEN = ["motions.view", "motions.view_drafts", "motions.create", "motions.edit", "motions.share", "motions.comment"]


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


def _mitglied(org: Any, *rechte: str, gast: bool = False) -> Membership:
    user: Any = cast(Any, UserFactory)()
    if gast:
        return Membership.objects.create(user=user, organization=org, is_guest=True)
    rolle = cast(Any, RoleFactory)(organization=org, permissions=list(rechte))
    return cast(Membership, cast(Any, MembershipFactory)(user=user, organization=org, roles=[rolle]))


@dataclass
class Welt:
    a: Any
    b: Any
    c: Any
    autor: Membership
    vorsitz_a: Membership
    leser_b: Membership
    ohne_recht_b: Membership
    gast_b: Membership
    verwalter_b: Membership
    alles_b: Membership
    mitglied_c: Membership
    ordner: DocumentFolder
    unterordner: DocumentFolder
    dokumente: dict[str, Motion]


def _dokument(w_org: Any, autor: Membership, titel: str, sichtbarkeit: str, ordner: Any = None, **extra: Any) -> Motion:
    motion = Motion.objects.create(
        organization=w_org, author=autor, title=titel, visibility=sichtbarkeit, folder=ordner, **extra
    )
    motion.set_content_encrypted(f"<p>Text {titel}</p>")  # type: ignore[attr-defined]
    motion.save()
    return motion


@pytest.fixture
def welt(tmp_path: Any) -> Any:
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        partei_x = PartyGroup.objects.create(name="Partei X", slug="partei-x")
        land_x = PartyGroup.objects.create(name="Partei X NRW", slug="partei-x-nrw", parent=partei_x)
        partei_y = PartyGroup.objects.create(name="Partei Y", slug="partei-y")
        a = cast(Any, OrganizationFactory)(name="Fraktion Alpha Rat", slug="alpha-rat", party_group=land_x)
        b = cast(Any, OrganizationFactory)(name="Fraktion Beta Kreistag", slug="beta-kreistag", party_group=partei_x)
        c = cast(Any, OrganizationFactory)(name="Fraktion Gamma Rat", slug="gamma-rat", party_group=partei_y)
        autor = _mitglied(a, *TEILEN)
        vorsitz_a = _mitglied(a, *TEILEN, "motions.edit_all", "guests.manage")
        ordner = DocumentFolder.objects.create(organization=a, name="Koalition", created_by=autor)
        unterordner = DocumentFolder.objects.create(organization=a, name="Haushalt", parent=ordner, created_by=autor)
        dokumente = {
            "direkt": _dokument(a, autor, "Radweg", "shared"),
            "privat_direkt": _dokument(a, autor, "Notiz", "shared"),
            "org_im_ordner": _dokument(
                a, vorsitz_a, "Haushaltsrede", "organization", unterordner, status="internal_review"
            ),
            "privat_im_ordner": _dokument(a, autor, "Entwurf privat", "private", ordner),
            "geteilt_eigen": _dokument(a, autor, "Antrag Kita", "shared", ordner),
            "geteilt_fremd": _dokument(a, vorsitz_a, "Vorsitz intern", "shared", ordner),
            "papierkorb": _dokument(a, vorsitz_a, "Gelöscht", "organization", ordner, status="deleted"),
            "nicht_geteilt": _dokument(a, autor, "Unbeteiligt", "organization"),
        }
        welt = Welt(
            a=a,
            b=b,
            c=c,
            autor=autor,
            vorsitz_a=vorsitz_a,
            leser_b=_mitglied(b, "motions.view"),
            ohne_recht_b=_mitglied(b, "dashboard.view"),
            gast_b=_mitglied(b, gast=True),
            verwalter_b=_mitglied(b, "motions.view", "guests.manage"),
            alles_b=_mitglied(b, *TEILEN, "motions.edit_all", "motions.delete", "guests.manage"),
            mitglied_c=_mitglied(c, *TEILEN),
            ordner=ordner,
            unterordner=unterordner,
            dokumente=dokumente,
        )
        yield welt


def _api(membership: Membership, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(membership.user)
    return client.post(
        f"/api/mandari/v1/work/{membership.organization.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _teilen(w: Welt, **inhalt: Any) -> Any:
    return _api(w.autor, "work.organization_share.create", inhalt)


def _geteilt(w: Welt) -> None:
    """Das Dokument „direkt“ und den Ordner „Koalition“ mit B teilen (über den Befehl)."""
    assert _teilen(w, document=str(w.dokumente["direkt"].pk), organization=str(w.b.pk)).status_code in (200, 201)
    assert _teilen(w, folder=str(w.ordner.pk), organization=str(w.b.pk)).status_code in (200, 201)


# =============================================================================
# Verzeichnis: nur dieselbe Partei, nie eine Liste
# =============================================================================


def test_verzeichnis_nur_dieselbe_partei(welt: Welt) -> None:
    assert dienst.verzeichnis(welt.a, "Fraktion") == [welt.b]
    assert dienst.verzeichnis(welt.a, "Gamma") == []
    assert dienst.im_verzeichnis(welt.a, welt.b)
    assert not dienst.im_verzeichnis(welt.a, welt.c)


def test_verzeichnis_ohne_kurze_suche(welt: Welt) -> None:
    """Unter drei Zeichen gibt es keine Treffer, also keine Liste aller Organisationen der Partei."""
    assert dienst.verzeichnis(welt.a, "") == []
    assert dienst.verzeichnis(welt.a, "Fr") == []


def test_verzeichnis_begrenzt(welt: Welt) -> None:
    for nummer in range(dienst.VERZEICHNIS_TREFFER + 3):
        cast(Any, OrganizationFactory)(name=f"Fraktion Delta {nummer}", party_group=welt.b.party_group)
    assert len(dienst.verzeichnis(welt.a, "Delta")) == dienst.VERZEICHNIS_TREFFER


def test_verzeichnis_ohne_partei_leer(welt: Welt) -> None:
    ohne = cast(Any, OrganizationFactory)(name="Fraktion ohne Partei", slug="ohne-partei")
    assert dienst.verzeichnis(ohne, "Fraktion") == []


def _haken(seite: str) -> str:
    """Das Eingabeelement des Hakens „In der Suche der Partei auffindbar“."""
    return (
        "<input"
        + seite.split('name="discoverable"', 1)[0].rsplit("<input", 1)[1]
        + seite.split('name="discoverable"', 1)[1].split(">", 1)[0]
    )


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_aus_der_parteisuche_austragen(welt: Welt, neu: bool) -> None:
    """Entscheidung 03.12.2026: Eine Organisation kann sich aus der Suche ihrer Partei austragen (Befehl, Protokoll)."""
    welt.b.work_new_design = neu
    welt.b.settings = {"andere": {"bleibt": 1}}
    welt.b.save()
    verwaltung_b = _mitglied(welt.b, "organization.view", "organization.edit")
    client = Client()
    client.force_login(verwaltung_b.user)
    adresse = reverse("work:organization", kwargs={"org_slug": welt.b.slug})
    seite = client.get(adresse).content.decode()
    assert 'data-testid="parteisuche"' in seite and "checked" in _haken(seite)
    # Haken weg und speichern: über die Seite, also über den Befehl
    assert client.post(adresse, {"action": "update_discoverability"}).status_code == 302
    welt.b.refresh_from_db()
    assert not dienst.in_parteisuche(welt.b)
    # Andere Einstellungen bleiben stehen
    assert welt.b.settings == {"andere": {"bleibt": 1}, dienst.IN_PARTEISUCHE: False}
    assert "checked" not in _haken(client.get(adresse).content.decode())
    eintrag = FactionAuditLog.objects.filter(organization=welt.b, model_name="Organization").latest("created_at")
    assert eintrag.changes.get("auffindbar") is False
    # Nicht mehr in der Suche, die Kennung wird abgelehnt (ohne Auskunft über die Partei), der Kurzname erreicht sie
    assert dienst.verzeichnis(welt.a, "Fraktion") == []
    abgelehnt = _teilen(welt, document=str(welt.dokumente["direkt"].pk), organization=str(welt.b.pk))
    assert abgelehnt.status_code == 422 and abgelehnt.json()["detail"] == NICHT_IM_VERZEICHNIS
    assert _teilen(welt, document=str(welt.dokumente["direkt"].pk), short_name=welt.b.slug).status_code in (200, 201)
    # Wieder eintragen
    assert _api(verwaltung_b, "work.organization.update_discoverability", {"discoverable": True}).status_code in (
        200,
        201,
    )
    welt.b.refresh_from_db()
    assert dienst.verzeichnis(welt.a, "Fraktion") == [welt.b]


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_austragen_nur_mit_bearbeitungsrecht(welt: Welt, neu: bool) -> None:
    welt.b.work_new_design = neu
    welt.b.save()
    nur_sehen = _mitglied(welt.b, "organization.view")
    antwort = _api(nur_sehen, "work.organization.update_discoverability", {"discoverable": False})
    assert antwort.status_code == 403
    # Die Seite zeigt nur den Stand, ein Absenden ändert nichts
    client = Client()
    client.force_login(nur_sehen.user)
    adresse = reverse("work:organization", kwargs={"org_slug": welt.b.slug})
    seite = client.get(adresse).content.decode()
    assert "In der Suche der Partei auffindbar." in seite and 'name="discoverable"' not in seite
    client.post(adresse, {"action": "update_discoverability"})
    welt.b.refresh_from_db()
    assert dienst.in_parteisuche(welt.b)


def test_kennung_ausserhalb_der_partei_abgelehnt(welt: Welt) -> None:
    antwort = _teilen(welt, document=str(welt.dokumente["direkt"].pk), organization=str(welt.c.pk))
    assert antwort.status_code == 422
    assert not OrganizationShare.objects.exists()


def test_kurzname_erreicht_andere_partei(welt: Welt) -> None:
    antwort = _teilen(welt, document=str(welt.dokumente["direkt"].pk), short_name="gamma-rat")
    assert antwort.status_code in (200, 201), antwort.content
    assert OrganizationShare.objects.get().recipient == welt.c


def test_unbekannter_kurzname(welt: Welt) -> None:
    antwort = _teilen(welt, document=str(welt.dokumente["direkt"].pk), short_name="gibt-es-nicht")
    assert antwort.status_code == 422
    antwort = _teilen(welt, document=str(welt.dokumente["direkt"].pk), short_name="alpha-rat")
    assert antwort.status_code == 422  # nie an sich selbst


# =============================================================================
# Zugriffsregel
# =============================================================================


def test_zugriff_ueber_freigaben(welt: Welt) -> None:
    _geteilt(welt)
    d = welt.dokumente
    soll = {
        "direkt": "view",
        "privat_direkt": "none",  # nicht geteilt
        "org_im_ordner": "view",  # organisationsweit, im Unterordner
        "privat_im_ordner": "none",  # privat heißt privat
        "geteilt_eigen": "view",  # geteilt, Autor:in hat den Ordner geteilt
        "geteilt_fremd": "none",  # gezielt geteilt von jemand anderem
        "papierkorb": "none",
        "nicht_geteilt": "none",
    }
    for name, stufe in soll.items():
        assert d[name].access_level(welt.leser_b) == stufe, name
    for person in (welt.ohne_recht_b, welt.gast_b, welt.mitglied_c):
        assert all(d[name].access_level(person) == "none" for name in soll), person


def test_liste_stimmt_mit_der_regel_ueberein(welt: Welt) -> None:
    _geteilt(welt)
    for person in (welt.leser_b, welt.ohne_recht_b, welt.gast_b, welt.verwalter_b, welt.mitglied_c, welt.alles_b):
        liste = set(Motion.shared_with(person).values_list("id", flat=True))
        regel = {m.id for m in welt.dokumente.values() if m.access_level(person) != "none"}
        assert liste == regel, person


def test_externe_verwalten_nie(welt: Welt) -> None:
    """Auch „Alle Anträge bearbeiten“ in B gibt an Dokumenten von A nichts als Lesen."""
    _geteilt(welt)
    motion = welt.dokumente["direkt"]
    person = welt.alles_b
    assert motion.access_level(person) == "view"
    assert not motion.can_edit(person)
    assert not motion.can_comment(person)
    assert not motion.can_manage(person)
    assert not motion.can_delete(person)
    assert not motion.can_share(person)


def test_ablauf_wirkt_sofort(welt: Welt) -> None:
    _geteilt(welt)
    OrganizationShare.objects.update(expires_at=timezone.now() - dt.timedelta(minutes=1))
    assert welt.dokumente["direkt"].access_level(welt.leser_b) == "none"
    assert not Motion.shared_with(welt.leser_b).exists()


def test_herunterladen_nach_schalter(welt: Welt) -> None:
    _geteilt(welt)
    motion = welt.dokumente["direkt"]
    assert motion.can_download(welt.leser_b)
    OrganizationShare.objects.filter(motion=motion).update(allow_download=False)
    assert not motion.can_download(welt.leser_b)


def test_gesperrte_eigentuemerin(welt: Welt) -> None:
    _geteilt(welt)
    welt.a.is_active = False
    welt.a.save()
    assert welt.dokumente["direkt"].access_level(welt.leser_b) == "none"


def test_nichtoeffentliche_vorgaenge_nie(welt: Welt) -> None:
    geschuetzt = DocumentFolder.non_public_folder(welt.a)
    with pytest.raises(ValueError):
        OrganizationShare.objects.create(organization=welt.a, folder=geschuetzt, recipient=welt.b)
    antwort = _api(
        welt.vorsitz_a, "work.organization_share.create", {"folder": str(geschuetzt.pk), "organization": str(welt.b.pk)}
    )
    assert antwort.status_code in (403, 404)


# =============================================================================
# Befehle, Prüfprotokoll, Benachrichtigung
# =============================================================================


def test_privates_dokument_nur_mit_bestaetigung(welt: Welt) -> None:
    motion = _dokument(welt.a, welt.autor, "Privat", "private")
    assert _teilen(welt, document=str(motion.pk), organization=str(welt.b.pk)).status_code == 422
    motion.refresh_from_db()
    assert motion.visibility == "private" and not OrganizationShare.objects.exists()
    antwort = _teilen(welt, document=str(motion.pk), organization=str(welt.b.pk), make_shared=True)
    assert antwort.status_code in (200, 201)
    motion.refresh_from_db()
    assert motion.visibility == "shared"
    assert motion.access_level(welt.leser_b) == "view"


def test_entwuerfe_anderer_nicht_ueber_ordner(welt: Welt) -> None:
    """Eine Ordner-Freigabe gibt Entwürfe nur nach außen, wenn die freigebende Person sie selbst schreibt."""
    fremd = _dokument(welt.a, welt.vorsitz_a, "Entwurf Vorsitz", "organization", welt.ordner, status="draft")
    eigen = _dokument(welt.a, welt.autor, "Entwurf eigen", "organization", welt.ordner, status="draft")
    _geteilt(welt)
    assert fremd.access_level(welt.leser_b) == "none"
    assert eigen.access_level(welt.leser_b) == "view"
    liste = set(Motion.shared_with(welt.leser_b).values_list("id", flat=True))
    assert eigen.pk in liste and fremd.pk not in liste


def test_verschieben_in_geteilten_ordner_braucht_freigaberecht(welt: Welt) -> None:
    _geteilt(welt)
    bearbeiter = _mitglied(welt.a, "motions.view", "motions.view_drafts", "motions.edit", "motions.edit_all")
    motion = _dokument(welt.a, welt.autor, "Außerhalb", "organization")
    assert motion.can_edit(bearbeiter) and not motion.can_share(bearbeiter)
    assert motion.guest_folder_move_denied(welt.unterordner, bearbeiter)
    antwort = _api(
        bearbeiter, "work.document.move_selection", {"documents": [str(motion.pk)], "folder": str(welt.unterordner.pk)}
    )
    assert antwort.status_code in (200, 201) and antwort.json()["data"]["moved"] == 0
    neuer_ordner = DocumentFolder.objects.create(organization=welt.a, name="Neu", created_by=welt.autor)
    _dokument(welt.a, welt.vorsitz_a, "Im neuen Ordner", "organization", neuer_ordner)
    assert neuer_ordner.guest_move_denied(welt.ordner, bearbeiter)


def test_erneut_teilen_ohne_datum_hebt_ablauf_auf(welt: Welt) -> None:
    _geteilt(welt)
    OrganizationShare.objects.update(expires_at=timezone.now() - dt.timedelta(days=1))
    client = Client()
    client.force_login(welt.autor.user)
    motion = welt.dokumente["direkt"]
    adresse = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": motion.pk})
    client.post(adresse, {"aktion": "anlegen", "organization": str(welt.b.pk), "expires_on": "", "allow_download": "1"})
    assert OrganizationShare.objects.get(motion=motion).expires_at is None
    assert motion.access_level(welt.leser_b) == "view"


def test_keine_ip_ueber_die_mandantengrenze(welt: Welt) -> None:
    client = Client(REMOTE_ADDR="203.0.113.7", HTTP_USER_AGENT="Testbrowser")
    client.force_login(welt.autor.user)
    motion = welt.dokumente["direkt"]
    adresse = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": motion.pk})
    client.post(adresse, {"aktion": "anlegen", "organization": str(welt.b.pk), "allow_download": "1"})
    spiegel = FactionAuditLog.objects.get(organization=welt.b, model_name="OrganizationShare")
    assert spiegel.ip_address is None and spiegel.user_agent == ""


def test_mengengrenze(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    assert _teilen(welt, document=str(welt.dokumente["direkt"].pk), organization=str(welt.b.pk)).status_code in (
        200,
        201,
    )
    assert _teilen(welt, folder=str(welt.ordner.pk), organization=str(welt.b.pk)).status_code == 422


def test_protokoll_und_benachrichtigung(welt: Welt) -> None:
    _teilen(welt, document=str(welt.dokumente["direkt"].pk), organization=str(welt.b.pk))
    eintraege_a = FactionAuditLog.objects.filter(organization=welt.a, model_name="OrganizationShare")
    eintraege_b = FactionAuditLog.objects.filter(organization=welt.b, model_name="OrganizationShare")
    assert eintraege_a.filter(action="create").count() == 1
    assert eintraege_b.filter(action="create").count() == 1
    # Ohne Titel in der Hash-Kette
    assert all(
        "Radweg" not in e.object_repr and "Radweg" not in json.dumps(e.changes) for e in [*eintraege_a, *eintraege_b]
    )
    empfaenger = set(Notification.objects.values_list("recipient_id", flat=True))
    # Nur wer Freigaben verwaltet (Dokumente teilen und Gäste verwalten), nicht „Gäste verwalten“ allein
    assert empfaenger == {welt.alles_b.id}


def test_erneut_teilen_aendert(welt: Welt) -> None:
    motion = welt.dokumente["direkt"]
    _teilen(welt, document=str(motion.pk), organization=str(welt.b.pk))
    bis = (timezone.localdate() + dt.timedelta(days=30)).isoformat()
    antwort = _teilen(welt, document=str(motion.pk), organization=str(welt.b.pk), expires_on=bis, allow_download=False)
    assert antwort.status_code in (200, 201)
    freigabe = OrganizationShare.objects.get()
    assert freigabe.expires_at is not None and not freigabe.allow_download
    assert Notification.objects.count() == 1  # nur beim ersten Teilen


def test_ablauf_in_der_vergangenheit(welt: Welt) -> None:
    gestern = (timezone.localdate() - dt.timedelta(days=1)).isoformat()
    antwort = _teilen(welt, document=str(welt.dokumente["direkt"].pk), organization=str(welt.b.pk), expires_on=gestern)
    assert antwort.status_code == 422


def test_ohne_freigaberecht(welt: Welt) -> None:
    fremd = welt.dokumente["geteilt_fremd"]  # vom Vorsitz, die Autorin des anderen darf es nicht teilen
    antwort = _teilen(welt, document=str(fremd.pk), organization=str(welt.b.pk))
    assert antwort.status_code in (403, 404)


def test_entziehen(welt: Welt) -> None:
    _geteilt(welt)
    freigabe = OrganizationShare.objects.get(motion=welt.dokumente["direkt"])
    assert _api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}).status_code in (200, 201)
    assert welt.dokumente["direkt"].access_level(welt.leser_b) == "none"
    assert FactionAuditLog.objects.filter(organization=welt.b, action="delete").exists()


def test_gaeste_verwalten_allein_reicht_nicht(welt: Welt) -> None:
    """Entscheidung 03.12.2026: Teilen nach außen ist ein Dokumentrecht; „Gäste verwalten“ allein entzieht nichts."""
    _geteilt(welt)
    freigabe = OrganizationShare.objects.get(motion=welt.dokumente["direkt"])
    nur_gaeste = _mitglied(welt.a, "motions.view", "guests.manage")
    assert _api(nur_gaeste, "work.organization_share.revoke", {"share": str(freigabe.pk)}).status_code == 403
    assert not dienst.verwaltet(nur_gaeste)
    # Mit beiden Rechten entzieht der Vorsitz auch die Freigabe der Autorin
    assert dienst.verwaltet(welt.vorsitz_a)
    assert _api(welt.vorsitz_a, "work.organization_share.revoke", {"share": str(freigabe.pk)}).status_code in (200, 201)
    assert not OrganizationShare.objects.filter(pk=freigabe.pk).exists()
    # Den Reiter „Von uns geteilt“ sieht nur, wer verwaltet
    client = Client()
    client.force_login(nur_gaeste.user)
    seite = client.get(reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.a.slug}) + "?reiter=ausgang")
    assert seite.status_code == 200 and seite.context["reiter"] == "eingang"


def test_teilen_allein_entzieht_nur_eigenes(welt: Welt) -> None:
    """Mit „Dokumente teilen“ ohne Verwalten entzieht man nur Freigaben, die man am Dokument selbst teilen darf."""
    fremd = welt.dokumente["geteilt_fremd"]  # vom Vorsitz
    antwort = _api(
        welt.vorsitz_a, "work.organization_share.create", {"document": str(fremd.pk), "organization": str(welt.b.pk)}
    )
    assert antwort.status_code in (200, 201), antwort.content
    freigabe = OrganizationShare.objects.get(motion=fremd)
    assert not dienst.verwaltet(welt.autor)
    assert _api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}).status_code == 403
    assert OrganizationShare.objects.filter(pk=freigabe.pk).exists()


def test_entziehen_nur_eigene_organisation(welt: Welt) -> None:
    _geteilt(welt)
    freigabe = OrganizationShare.objects.get(motion=welt.dokumente["direkt"])
    # B entzieht nicht über revoke (fremder Mandant), sondern entfernt über decline
    assert _api(welt.alles_b, "work.organization_share.revoke", {"share": str(freigabe.pk)}).status_code == 404


def test_empfaengerin_entfernt(welt: Welt) -> None:
    _geteilt(welt)
    freigabe = OrganizationShare.objects.get(motion=welt.dokumente["direkt"])
    assert _api(welt.leser_b, "work.organization_share.decline", {"share": str(freigabe.pk)}).status_code == 403
    # „Gäste verwalten“ allein reicht nicht (Teilen nach außen ist ein Dokumentrecht)
    assert _api(welt.verwalter_b, "work.organization_share.decline", {"share": str(freigabe.pk)}).status_code == 403
    assert _api(welt.alles_b, "work.organization_share.decline", {"share": str(freigabe.pk)}).status_code in (
        200,
        201,
    )
    assert not OrganizationShare.objects.filter(pk=freigabe.pk).exists()
    eintrag = FactionAuditLog.objects.filter(organization=welt.a, action="delete").latest("created_at")
    assert eintrag.changes.get("entfernt_von") == "empfangende Organisation"


def test_privat_beendet_freigaben(welt: Welt) -> None:
    _geteilt(welt)
    motion = welt.dokumente["direkt"]
    antwort = _api(welt.autor, "work.document.share", {"document": str(motion.pk), "visibility": "private"})
    assert antwort.status_code in (200, 201), antwort.content
    assert not OrganizationShare.objects.filter(motion=motion).exists()
    motion.refresh_from_db()
    motion.visibility = "shared"
    motion.save()
    assert motion.access_level(welt.leser_b) == "none"  # lebt nicht wieder auf


# =============================================================================
# Seiten
# =============================================================================


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_seiten_der_empfaengerin(welt: Welt, neu: bool) -> None:
    welt.b.work_new_design = neu
    welt.b.save()
    _geteilt(welt)
    client = Client()
    client.force_login(welt.verwalter_b.user)
    seite = client.get(reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug}))
    assert seite.status_code == 200
    text = seite.content.decode()
    assert "Radweg" in text and "Koalition" in text and "Fraktion Alpha Rat" in text
    assert "Vorsitz intern" not in text
    ordner = client.get(
        reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug}) + f"?ordner={welt.ordner.pk}"
    )
    assert ordner.status_code == 200
    assert "Antrag Kita" in ordner.content.decode() and "Entwurf privat" not in ordner.content.decode()
    dokument = client.get(
        reverse("work:geteiltes_dokument", kwargs={"org_slug": welt.b.slug, "motion_id": welt.dokumente["direkt"].pk})
    )
    assert dokument.status_code == 200
    assert "Text Radweg" in dokument.content.decode()
    ausgang = client.get(reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug}) + "?reiter=ausgang")
    # „Gäste verwalten“ allein: kein Ausgang, kein Entfernen
    assert ausgang.status_code == 200 and ausgang.context["reiter"] == "eingang"
    assert 'value="entfernen"' not in ausgang.content.decode()
    client.force_login(welt.alles_b.user)
    assert (
        'value="entfernen"'
        in client.get(reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug})).content.decode()
    )
    ausgang = client.get(reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug}) + "?reiter=ausgang")
    assert ausgang.status_code == 200 and ausgang.context["reiter"] == "ausgang"


def test_fremde_sehen_404(welt: Welt) -> None:
    _geteilt(welt)
    client = Client()
    client.force_login(welt.mitglied_c.user)
    for motion in (welt.dokumente["direkt"], welt.dokumente["nicht_geteilt"]):
        adresse = reverse("work:geteiltes_dokument", kwargs={"org_slug": welt.c.slug, "motion_id": motion.pk})
        assert client.get(adresse).status_code == 404
    client.force_login(welt.leser_b.user)
    nicht = welt.dokumente["nicht_geteilt"]
    assert (
        client.get(
            reverse("work:geteiltes_dokument", kwargs={"org_slug": welt.b.slug, "motion_id": nicht.pk})
        ).status_code
        == 404
    )
    # Über die Adressen von A gibt es für B nichts
    assert client.get(
        reverse("work:document_editor", kwargs={"org_slug": welt.a.slug, "motion_id": welt.dokumente["direkt"].pk})
    ).status_code in (302, 403, 404)


def test_anhang_und_export(welt: Welt, tmp_path: Any) -> None:
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        _geteilt(welt)
        motion = welt.dokumente["direkt"]
        anhang = MotionDocument.objects.create(
            motion=motion,
            file=SimpleUploadedFile("anlage.pdf", PDF, content_type="application/pdf"),
            filename="anlage.pdf",
            mime_type="application/pdf",
            file_size=len(PDF),
            uploaded_by=welt.autor,
        )
        client = Client()
        client.force_login(welt.leser_b.user)
        adresse = reverse(
            "work:geteilter_anhang", kwargs={"org_slug": welt.b.slug, "motion_id": motion.pk, "document_id": anhang.pk}
        )
        assert client.get(adresse).status_code == 200
        assert FactionAuditLog.objects.filter(organization=welt.a, action="external_download").exists()
        OrganizationShare.objects.filter(motion=motion).update(allow_download=False)
        assert client.get(adresse).status_code == 403
        export = reverse("work:geteiltes_dokument_export", kwargs={"org_slug": welt.b.slug, "motion_id": motion.pk})
        assert client.get(export + "?format=md").status_code == 403


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_seite_teilen_der_eigentuemerin(welt: Welt, neu: bool) -> None:
    welt.a.work_new_design = neu
    welt.a.save()
    client = Client()
    client.force_login(welt.autor.user)
    motion = welt.dokumente["direkt"]
    adresse = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": motion.pk})
    seite = client.get(adresse + "?q=Fraktion")
    assert seite.status_code == 200
    text = seite.content.decode()
    assert "Fraktion Beta Kreistag" in text and "Fraktion Gamma Rat" not in text
    antwort = client.post(adresse, {"aktion": "anlegen", "organization": str(welt.b.pk), "allow_download": "1"})
    assert antwort.status_code == 302
    freigabe = OrganizationShare.objects.get()
    assert freigabe.recipient == welt.b and freigabe.created_by == welt.autor
    assert "Fraktion Beta Kreistag" in client.get(adresse).content.decode()
    client.post(adresse, {"aktion": "entziehen", "share": str(freigabe.pk)})
    assert not OrganizationShare.objects.exists()
    ordner = reverse("work:folder_organisationen", kwargs={"org_slug": welt.a.slug, "folder_id": welt.ordner.pk})
    assert client.get(ordner).status_code == 200


# =============================================================================
# Schlüssel: Inhalte bleiben unter dem Schlüssel von A
# =============================================================================


def test_inhalt_bleibt_unter_dem_schluessel_der_eigentuemerin(welt: Welt) -> None:
    _geteilt(welt)
    motion = Motion.objects.get(pk=welt.dokumente["direkt"].pk)
    assert motion.access_level(welt.leser_b) == "view"
    roh = Motion.objects.filter(pk=motion.pk).values_list("content_encrypted", flat=True).get()
    assert motion.content == "<p>Text Radweg</p>"
    with pytest.raises(DecryptionError):
        TenantEncryption(welt.b).decrypt(bytes(roh))
