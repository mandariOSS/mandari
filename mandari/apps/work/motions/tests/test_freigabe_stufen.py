# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kommentieren und Bearbeiten über Organisationsgrenzen (Issue #582, Teil 2; ADR 2026-12-03, Nachtrag 05.12.2026).

Fraktion A teilt ein Dokument mit Fraktion B, Fraktion C bekommt nichts. Geprüft werden die Stufen samt Deckel durch die
Rolle in B und Status-Sperre, die Befehle (Speichern, Live-Sichern, Kommentieren, Erledigen) mit Prüfprotokoll in beiden
Organisationen, die Kommentare, die Mitglieder von B sehen, die Ende-zu-Ende-Verschlüsselung der Eigentümerin, der
Editor in beiden Erscheinungsbildern, die Live-Bearbeitung (Entzug, Herabstufung und Ablauf wirken sofort) und eine
Sicherheitsmatrix der neuen Fälle: andere Organisation ohne Freigabe, abgelaufen, widerrufen, Person ausgetreten.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import uuid
from dataclasses import dataclass
from typing import Any, cast

import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.tenants.models import Membership, PartyGroup
from apps.work.befehle.antrag_details import KOMMENTAR_EXTERN
from apps.work.e2e import dienste as e2e_dienste
from apps.work.faction.models import FactionAuditLog
from apps.work.motions.consumers import DocumentCollaborationConsumer
from apps.work.motions.models import Motion, MotionComment, MotionRevision, OrganizationShare, content_fingerprint
from apps.work.notifications.models import Notification

pytestmark = pytest.mark.django_db

TEILEN = ["motions.view", "motions.view_drafts", "motions.create", "motions.edit", "motions.share", "motions.comment"]
BEARBEITEN = ["motions.view", "motions.comment", "motions.edit"]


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
    bearbeiter_b: Membership
    kommentierer_b: Membership
    leser_b: Membership
    alles_b: Membership
    gast_b: Membership
    mitglied_c: Membership
    dokument: Motion


def _dokument(org: Any, autor: Membership, titel: str = "Radweg", **extra: Any) -> Motion:
    motion = Motion.objects.create(organization=org, author=autor, title=titel, visibility="shared", **extra)
    cast(Any, motion).set_content_encrypted(f"<p>Text {titel}</p>")
    motion.save()
    return motion


@pytest.fixture
def welt() -> Welt:
    return baue_welt()


def baue_welt() -> Welt:
    """Fraktionen A, B, C derselben Partei, Personen mit abgestuften Rechten, ein geteiltes Dokument von A."""
    partei = PartyGroup.objects.create(name="Partei X", slug="partei-x")
    a = cast(Any, OrganizationFactory)(name="Fraktion Alpha Rat", slug="alpha-rat", party_group=partei)
    b = cast(Any, OrganizationFactory)(name="Fraktion Beta Kreistag", slug="beta-kreistag", party_group=partei)
    c = cast(Any, OrganizationFactory)(name="Fraktion Gamma Rat", slug="gamma-rat", party_group=partei)
    autor = _mitglied(a, *TEILEN)
    return Welt(
        a=a,
        b=b,
        c=c,
        autor=autor,
        vorsitz_a=_mitglied(a, *TEILEN, "motions.edit_all", "guests.manage"),
        bearbeiter_b=_mitglied(b, *BEARBEITEN),
        kommentierer_b=_mitglied(b, "motions.view", "motions.comment"),
        leser_b=_mitglied(b, "motions.view"),
        alles_b=_mitglied(b, *TEILEN, "motions.edit_all", "motions.delete", "guests.manage"),
        gast_b=_mitglied(b, gast=True),
        mitglied_c=_mitglied(c, *TEILEN),
        dokument=_dokument(a, autor),
    )


def _api(membership: Membership, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(membership.user)
    return client.post(
        f"/api/mandari/v1/work/{membership.organization.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _ok(antwort: Any) -> bool:
    return antwort.status_code in (200, 201)


def _teilen(w: Welt, stufe: str, empfaengerin: Any = None, **inhalt: Any) -> OrganizationShare:
    """Das Dokument über den Befehl mit B (oder ``empfaengerin``) in der Stufe ``stufe`` teilen."""
    ziel = empfaengerin if empfaengerin is not None else w.b
    antwort = _api(
        w.autor,
        "work.organization_share.create",
        {"document": str(w.dokument.pk), "short_name": ziel.slug, "level": stufe, **inhalt},
    )
    assert _ok(antwort), antwort.content
    return OrganizationShare.objects.get(motion=w.dokument, recipient=ziel)


def _client(membership: Membership) -> Client:
    client = Client()
    client.force_login(membership.user)
    return client


def _editor(membership: Membership, motion: Motion) -> str:
    return reverse("work:document_editor", kwargs={"org_slug": membership.organization.slug, "motion_id": motion.pk})


def _inhalt(motion: Motion) -> str:
    motion.refresh_from_db()
    return str(cast(Any, motion).get_content_decrypted())


def _speichern(membership: Membership, motion: Motion, html: str, **extra: Any) -> Any:
    alt = _inhalt(motion)
    return _api(
        membership,
        "work.document.save",
        {"document": str(motion.pk), "content": html, "base_content_hash": content_fingerprint(alt), **extra},
    )


def _kommentar(membership: Membership, motion: Motion, text: str = "Bitte prüfen", **extra: Any) -> Any:
    return _api(membership, "work.comment.create", {"document": str(motion.pk), "content": text, **extra})


# =============================================================================
# Stufen, Rollen-Deckel, Status-Sperre
# =============================================================================


@pytest.mark.parametrize(
    ("stufe", "erwartet"),
    [
        # Freigabe-Stufe -> (bearbeiter_b, kommentierer_b, leser_b)
        ("view", ("view", "view", "view")),
        ("comment", ("comment", "comment", "view")),
        ("edit", ("edit", "comment", "view")),
    ],
)
def test_stufe_gedeckelt_durch_die_rolle(welt: Welt, stufe: str, erwartet: tuple[str, str, str]) -> None:
    """Eine Freigabe gibt niemandem in B mehr, als die eigene Rolle dort für Dokumente erlaubt (Entscheidung 4)."""
    _teilen(welt, stufe)
    motion = welt.dokument
    personen = (welt.bearbeiter_b, welt.kommentierer_b, welt.leser_b)
    assert tuple(motion.access_level(p) for p in personen) == erwartet
    # Gäste von B und andere Organisationen erreichen nichts
    assert motion.access_level(welt.gast_b) == "none"
    assert motion.access_level(welt.mitglied_c) == "none"
    # Die Liste „Mit uns geteilt“ folgt derselben Regel
    for person in (*personen, welt.gast_b, welt.mitglied_c):
        assert (motion.pk in set(Motion.shared_with(person).values_list("id", flat=True))) == (
            motion.access_level(person) != "none"
        )


def test_weitestgehende_freigabe_gilt(welt: Welt) -> None:
    """Dokument- und Ordnerfreigabe an dieselbe Organisation: die höhere Stufe."""
    from apps.work.motions.models import DocumentFolder

    ordner = DocumentFolder.objects.create(organization=welt.a, name="Koalition", created_by=welt.autor)
    welt.dokument.folder = ordner
    welt.dokument.save()
    _teilen(welt, "comment")
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"folder": str(ordner.pk), "short_name": welt.b.slug, "level": "edit"},
    )
    assert _ok(antwort), antwort.content
    assert welt.dokument.access_level(welt.bearbeiter_b) == "edit"


def test_status_sperre_ohne_ausnahme_fuer_externe(welt: Welt) -> None:
    """„Alle Anträge bearbeiten“ in B hebt die Status-Sperre an Dokumenten von A nicht auf."""
    _teilen(welt, "edit")
    motion = welt.dokument
    motion.status = "submitted"
    # Organisationsweit, damit der Vorsitz von A das Dokument überhaupt sieht
    motion.visibility = "organization"
    motion.save()
    assert motion.is_status_locked
    assert motion.access_level(welt.alles_b) == "comment"
    assert motion.access_level(welt.alles_b, status_lock=False) == "edit"
    # In A behält der Vorsitz mit „Alle Anträge bearbeiten“ die Schreibstufe
    assert motion.access_level(welt.vorsitz_a) in ("edit", "admin")
    assert _speichern(welt.alles_b, motion, "<p>Nach der Einreichung</p>").status_code == 403
    assert _inhalt(motion) == "<p>Text Radweg</p>"


def test_externe_verwalten_auch_mit_bearbeiten_nie(welt: Welt) -> None:
    _teilen(welt, "edit")
    motion = welt.dokument
    person = welt.alles_b
    assert motion.access_level(person) == "edit"
    assert motion.can_comment(person)
    assert not motion.can_edit(person)
    assert not motion.can_manage(person)
    assert not motion.can_delete(person)
    assert not motion.can_share(person)
    # Status, Papierkorb und Freigaben bleiben bei A: B erreicht das Dokument über diese Befehle gar nicht
    assert _api(
        person, "work.document.change_status", {"document": str(motion.pk), "status": "review"}
    ).status_code in (
        403,
        404,
    )
    assert _api(person, "work.document.trash", {"document": str(motion.pk)}).status_code in (403, 404)
    assert _api(
        person, "work.document.share", {"document": str(motion.pk), "visibility": "organization"}
    ).status_code in (403, 404)
    motion.refresh_from_db()
    assert motion.status == "draft" and motion.visibility == "shared"


# =============================================================================
# Befehle: anlegen, ändern, Protokoll, Benachrichtigung
# =============================================================================


def test_teilen_mit_stufe_protokoll_und_benachrichtigung(welt: Welt) -> None:
    freigabe = _teilen(welt, "comment")
    assert freigabe.level == "comment"
    for org in (welt.a, welt.b):
        eintrag = FactionAuditLog.objects.get(organization=org, model_name="OrganizationShare", action="create")
        assert eintrag.changes.get("stufe") == "comment"
    nachricht = Notification.objects.get(recipient=welt.alles_b)
    assert "Stufe: Kommentieren" in nachricht.message


def test_stufe_aendern_und_ohne_angabe_behalten(welt: Welt) -> None:
    freigabe = _teilen(welt, "edit")
    # Ablauf ändern, ohne Stufe: Die Stufe bleibt
    bis = (timezone.localdate() + dt.timedelta(days=30)).isoformat()
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "expires_on": bis},
    )
    assert _ok(antwort), antwort.content
    freigabe.refresh_from_db()
    assert freigabe.level == "edit" and freigabe.expires_at is not None
    # Herabstufen
    assert _teilen(welt, "view").level == "view"
    for org in (welt.a, welt.b):
        eintraege = FactionAuditLog.objects.filter(organization=org, model_name="OrganizationShare", action="update")
        assert any(e.changes.get("stufe") == "view" for e in eintraege), org
    assert welt.dokument.access_level(welt.bearbeiter_b) == "view"
    assert Notification.objects.count() == 1  # nur beim ersten Teilen


@pytest.mark.parametrize("stufe", ["admin", "none", "lesen"])
def test_unbekannte_stufe(welt: Welt, stufe: str) -> None:
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "level": stufe},
    )
    assert antwort.status_code in (400, 422)
    assert not OrganizationShare.objects.exists()


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_teilen_seite_mit_stufen(welt: Welt, neu: bool) -> None:
    welt.a.work_new_design = neu
    welt.a.save()
    client = _client(welt.autor)
    adresse = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": welt.dokument.pk})
    seite = client.get(adresse).content.decode()
    assert 'data-testid="stufe-waehlen"' in seite and "Kommentieren" in seite and "Bearbeiten" in seite
    antwort = client.post(
        adresse, {"aktion": "anlegen", "organization": str(welt.b.pk), "level": "edit", "allow_download": "1"}
    )
    assert antwort.status_code == 302
    freigabe = OrganizationShare.objects.get()
    assert freigabe.level == "edit"
    seite = client.get(adresse).content.decode()
    assert 'data-testid="stufe-aendern"' in seite
    client.post(adresse, {"aktion": "stufe", "share": str(freigabe.pk), "level": "comment"})
    freigabe.refresh_from_db()
    assert freigabe.level == "comment"
    # Eine fremde Kennung ändert nichts
    client.post(adresse, {"aktion": "stufe", "share": str(uuid.uuid4()), "level": "view"})
    freigabe.refresh_from_db()
    assert freigabe.level == "comment"


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_teilen_seite_nennt_ende_zu_ende(welt: Welt, neu: bool) -> None:
    welt.a.work_new_design = neu
    welt.a.save()
    e2e_dienste.setze_aktiv(welt.a, True)
    adresse = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": welt.dokument.pk})
    assert "nicht Ende-zu-Ende verschlüsselt und so gekennzeichnet" in _client(welt.autor).get(adresse).content.decode()


# =============================================================================
# Speichern und Live-Sichern
# =============================================================================


def test_bearbeiten_speichert_titel_und_text(welt: Welt) -> None:
    _teilen(welt, "edit")
    motion = welt.dokument
    zusammenfassung = motion.summary
    antwort = _speichern(welt.bearbeiter_b, motion, "<p>Neu aus B</p>", title="Radweg neu", summary="Von B")
    assert _ok(antwort), antwort.content
    assert _inhalt(motion) == "<p>Neu aus B</p>"
    assert motion.title == "Radweg neu"
    # Zusammenfassung, Dokumenttyp und Briefpapier gehören der Eigentümerin
    assert motion.summary == zusammenfassung
    fassung = MotionRevision.objects.get(motion=motion)
    assert fassung.changed_by == welt.bearbeiter_b
    # Der Inhalt bleibt unter dem Schlüssel von A
    assert motion.organization_id == welt.a.pk


@pytest.mark.parametrize("stufe", ["view", "comment"])
def test_ohne_bearbeiten_kein_speichern(welt: Welt, stufe: str) -> None:
    _teilen(welt, stufe)
    assert _speichern(welt.bearbeiter_b, welt.dokument, "<p>Versuch</p>").status_code == 403
    assert _inhalt(welt.dokument) == "<p>Text Radweg</p>"


def test_rolle_ohne_bearbeiten_speichert_nicht(welt: Welt) -> None:
    _teilen(welt, "edit")
    assert _speichern(welt.kommentierer_b, welt.dokument, "<p>Versuch</p>").status_code == 403
    assert _inhalt(welt.dokument) == "<p>Text Radweg</p>"


def test_live_sichern_und_herabstufen(welt: Welt) -> None:
    freigabe = _teilen(welt, "edit")
    motion = welt.dokument
    zustand = base64.b64encode(b"zustand-aus-b").decode("ascii")
    antwort = _api(
        welt.bearbeiter_b,
        "work.document.save_live",
        {"document": str(motion.pk), "state": zustand, "content": "<p>Live aus B</p>"},
    )
    assert _ok(antwort), antwort.content
    assert _inhalt(motion) == "<p>Live aus B</p>"
    assert motion.get_yjs_state() == b"zustand-aus-b"
    # Herabgestuft: das nächste Sichern scheitert
    freigabe.level = "comment"
    freigabe.save()
    antwort = _api(
        welt.bearbeiter_b, "work.document.save_live", {"document": str(motion.pk), "content": "<p>Danach</p>"}
    )
    assert antwort.status_code == 403
    # Abgelaufen: das Dokument ist für B nicht mehr da
    OrganizationShare.objects.filter(pk=freigabe.pk).update(level="edit", expires_at=timezone.now())
    antwort = _api(
        welt.bearbeiter_b, "work.document.save_live", {"document": str(motion.pk), "content": "<p>Danach</p>"}
    )
    assert antwort.status_code == 404
    assert _inhalt(motion) == "<p>Live aus B</p>"


# =============================================================================
# Kommentare
# =============================================================================


def test_kommentieren_mit_protokoll_in_beiden_organisationen(welt: Welt) -> None:
    _teilen(welt, "comment")
    antwort = _kommentar(welt.kommentierer_b, welt.dokument)
    assert _ok(antwort), antwort.content
    kommentar = MotionComment.objects.get(motion=welt.dokument)
    assert kommentar.author == welt.kommentierer_b
    assert FactionAuditLog.objects.filter(organization=welt.b, model_name="MotionComment", action="create").exists()
    spiegel = FactionAuditLog.objects.get(organization=welt.a, model_name="MotionComment", action="create")
    assert spiegel.object_repr == KOMMENTAR_EXTERN
    assert spiegel.changes.get("organisation") == welt.b.name
    assert spiegel.ip_address is None and spiegel.user_agent == ""
    # Ohne Inhalt im Protokoll
    assert "Bitte prüfen" not in json.dumps(spiegel.changes)
    # Lesen allein: kein Kommentar
    assert _kommentar(welt.leser_b, welt.dokument).status_code == 403


def test_lesen_kommentiert_nicht(welt: Welt) -> None:
    _teilen(welt, "view")
    assert _kommentar(welt.kommentierer_b, welt.dokument).status_code == 403
    assert not MotionComment.objects.exists()


def test_ende_zu_ende_der_eigentuemerin(welt: Welt) -> None:
    """
    Verschlüsselt A Kommentare Ende-zu-Ende, kommentieren Mitglieder von B im Klartext (ADR 2026-12-02, Nachtrag
    05.12. zum ADR 2026-12-03): Sie gehören nicht zur Gruppe von A, sehen deren verschlüsselte Kommentare nicht, und
    die Gruppe von A schreibt weiter nur verschlüsselt. Die Zusage für Kommentare von A bleibt unverändert.
    """
    _teilen(welt, "comment")
    e2e_dienste.setze_aktiv(welt.a, True)
    motion = welt.dokument
    assert motion.comments_end_to_end()
    assert motion.can_comment(welt.kommentierer_b)
    assert _ok(_kommentar(welt.kommentierer_b, motion, "Klartext aus B"))
    kommentar = MotionComment.objects.get(motion=motion)
    assert kommentar.e2e_inhalt is None and kommentar.content == "Klartext aus B"
    # Die Gruppe von A schreibt keinen Klartext, auch nicht als Antwort auf B
    antwort = _kommentar(welt.autor, motion, "Antwort im Klartext", parent=str(kommentar.pk))
    assert antwort.status_code == 409
    assert MotionComment.objects.count() == 1


def test_externe_sehen_nur_ihren_teil_der_kommentare(welt: Welt) -> None:
    motion = welt.dokument
    vorher = MotionComment.objects.create(motion=motion, author=welt.autor, content="Interne Vorgeschichte")
    MotionComment.objects.filter(pk=vorher.pk).update(created_at=timezone.now() - dt.timedelta(days=1))
    _teilen(welt, "comment")
    _teilen(welt, "comment", empfaengerin=welt.c)
    nachher = MotionComment.objects.create(motion=motion, author=welt.autor, content="Für B sichtbar")
    von_c = MotionComment.objects.create(motion=motion, author=welt.mitglied_c, content="Von C")
    verschluesselt = MotionComment.objects.create(
        motion=motion, author=welt.autor, content="", e2e_inhalt={"chiffrat": "x"}
    )
    sichtbar = set(motion.comments_for(welt.kommentierer_b).values_list("id", flat=True))
    assert sichtbar == {nachher.pk}
    assert set(motion.comments_for(welt.mitglied_c).values_list("id", flat=True)) == {nachher.pk, von_c.pk}
    # Mitglieder von A sehen alles
    assert set(motion.comments_for(welt.autor).values_list("id", flat=True)) == {
        vorher.pk,
        nachher.pk,
        von_c.pk,
        verschluesselt.pk,
    }
    # Antworten nur auf Sichtbares
    assert _kommentar(welt.kommentierer_b, motion, parent=str(von_c.pk)).status_code == 422
    assert _kommentar(welt.kommentierer_b, motion, parent=str(vorher.pk)).status_code == 422
    assert _ok(_kommentar(welt.kommentierer_b, motion, parent=str(nachher.pk)))


def test_externe_erledigen_nur_eigene_kommentare(welt: Welt) -> None:
    # Organisationsweit, damit der Vorsitz von A das Dokument sieht
    welt.dokument.visibility = "organization"
    welt.dokument.save()
    _teilen(welt, "edit")
    _teilen(welt, "comment", empfaengerin=welt.c)
    motion = welt.dokument
    von_a = MotionComment.objects.create(motion=motion, author=welt.autor, content="Von A")
    von_c = MotionComment.objects.create(motion=motion, author=welt.mitglied_c, content="Von C")
    assert _ok(_kommentar(welt.alles_b, motion, "Von B"))
    von_b = MotionComment.objects.get(author=welt.alles_b)
    # „Alle Anträge bearbeiten“ in B gilt nicht für Kommentare an Dokumenten von A
    assert _api(welt.alles_b, "work.comment.resolve", {"comment": str(von_a.pk)}).status_code == 403
    # Kommentare von C kennt B nicht
    assert _api(welt.alles_b, "work.comment.resolve", {"comment": str(von_c.pk)}).status_code == 404
    assert _ok(_api(welt.alles_b, "work.comment.resolve", {"comment": str(von_b.pk)}))
    von_a.refresh_from_db()
    von_b.refresh_from_db()
    assert not von_a.is_resolved and von_b.is_resolved
    spiegel = FactionAuditLog.objects.filter(organization=welt.a, model_name="MotionComment", action="update")
    assert any(eintrag.object_repr == KOMMENTAR_EXTERN for eintrag in spiegel)
    # Der Vorsitz von A erledigt auch Kommentare von B
    assert _ok(_api(welt.vorsitz_a, "work.comment.resolve", {"comment": str(von_b.pk)}))


def test_benachrichtigung_nur_ueber_sichtbare_kommentare(welt: Welt) -> None:
    """Wer in B kommentiert hat, erfährt nichts über Kommentare von C."""
    _teilen(welt, "comment")
    _teilen(welt, "comment", empfaengerin=welt.c)
    motion = welt.dokument
    assert _ok(_kommentar(welt.kommentierer_b, motion, "Erster aus B"))
    Notification.objects.all().delete()
    assert _ok(_kommentar(welt.mitglied_c, motion, "Aus C"))
    assert not Notification.objects.filter(recipient=welt.kommentierer_b).exists()
    assert _ok(_kommentar(welt.autor, motion, "Aus A"))
    nachricht = Notification.objects.filter(recipient=welt.kommentierer_b).first()
    if nachricht is not None:
        # Der Link führt in den eigenen Arbeitsbereich
        assert f"/work/{welt.b.slug}/" in nachricht.link


# =============================================================================
# Editor in beiden Erscheinungsbildern
# =============================================================================


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
@pytest.mark.parametrize("stufe", ["comment", "edit"])
def test_editor_fuer_externe(welt: Welt, neu: bool, stufe: str) -> None:
    welt.b.work_new_design = neu
    welt.b.save()
    _teilen(welt, stufe)
    MotionComment.objects.create(motion=welt.dokument, author=welt.autor, content="Hinweis aus A")
    seite = _client(welt.bearbeiter_b).get(_editor(welt.bearbeiter_b, welt.dokument))
    assert seite.status_code == 200, seite.status_code
    text = seite.content.decode()
    assert "Text Radweg" in text and "Hinweis aus A" in text
    assert seite.context["ist_extern"] and seite.context["access_level"] == stufe
    assert seite.context["can_edit"] == (stufe == "edit")
    assert seite.context["can_comment"]
    # Keine Verwaltung: weder Freigaben noch Versionen, Anhänge oder Aufgaben
    assert not seite.context["can_share"] and not seite.context["can_delete"]
    assert list(seite.context["revisions"]) == [] and list(seite.context["documents"]) == []
    assert "Mit Organisationen teilen" not in text


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_editor_nennt_ende_zu_ende(welt: Welt, neu: bool) -> None:
    """B erfährt im Editor, dass eigene Kommentare nicht verschlüsselt sind; A sieht sie so gekennzeichnet."""
    welt.a.work_new_design = neu
    welt.a.save()
    welt.b.work_new_design = neu
    welt.b.save()
    _teilen(welt, "comment")
    e2e_dienste.setze_aktiv(welt.a, True)
    verschluesselt = MotionComment.objects.create(
        motion=welt.dokument, author=welt.autor, content="", e2e_inhalt={"chiffrat": "x"}
    )
    seite = _client(welt.kommentierer_b).get(_editor(welt.kommentierer_b, welt.dokument))
    assert seite.status_code == 200
    assert 'data-testid="kommentar-unverschluesselt"' in seite.content.decode()
    assert seite.context["can_comment"]
    assert verschluesselt not in list(seite.context["comments"])
    assert _ok(
        _kommentar(welt.kommentierer_b, welt.dokument, "Anmerkung aus B", mark=str(uuid.uuid4()), selected_text="Text")
    )
    seite = _client(welt.autor).get(_editor(welt.autor, welt.dokument))
    text = seite.content.decode()
    assert "nicht Ende-zu-Ende verschlüsselt" in text


@pytest.mark.parametrize("neu", [False, True], ids=["bisher", "neu"])
def test_eigentuemerin_sieht_kennzeichen_extern(welt: Welt, neu: bool) -> None:
    welt.a.work_new_design = neu
    welt.a.save()
    _teilen(welt, "comment")
    assert _ok(_kommentar(welt.kommentierer_b, welt.dokument, "Anmerkung aus B"))
    seite = _client(welt.autor).get(_editor(welt.autor, welt.dokument))
    assert seite.status_code == 200
    text = seite.content.decode()
    assert "Anmerkung aus B" in text and f"Extern · {welt.b.name}" in text


def test_lesen_fuehrt_zur_leseansicht_und_zurueck(welt: Welt) -> None:
    freigabe = _teilen(welt, "view")
    client = _client(welt.bearbeiter_b)
    lesen = reverse("work:geteiltes_dokument", kwargs={"org_slug": welt.b.slug, "motion_id": welt.dokument.pk})
    antwort = client.get(_editor(welt.bearbeiter_b, welt.dokument))
    assert antwort.status_code == 302 and antwort["Location"] == lesen
    assert client.get(lesen).status_code == 200
    freigabe.level = "comment"
    freigabe.save()
    antwort = client.get(lesen)
    assert antwort.status_code == 302 and antwort["Location"] == _editor(welt.bearbeiter_b, welt.dokument)


def test_editor_speichert_ueber_den_befehl(welt: Welt) -> None:
    _teilen(welt, "edit")
    client = _client(welt.bearbeiter_b)
    adresse = _editor(welt.bearbeiter_b, welt.dokument)
    antwort = client.post(
        adresse,
        {
            "action": "save",
            "title": "Aus dem Editor",
            "content": "<p>Aus dem Editor von B</p>",
            "base_content_hash": content_fingerprint("<p>Text Radweg</p>"),
        },
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert antwort.status_code == 200, antwort.content
    assert _inhalt(welt.dokument) == "<p>Aus dem Editor von B</p>"
    # Nur Speichern: kein Papierkorb, keine Angaben
    antwort = client.post(adresse, {"action": "delete"}, headers={"X-Requested-With": "XMLHttpRequest"})
    assert antwort.status_code == 403
    welt.dokument.refresh_from_db()
    assert welt.dokument.status != "deleted"


# =============================================================================
# Sicherheitsmatrix: andere Organisation ohne Freigabe, abgelaufen, widerrufen, Person ausgetreten
# =============================================================================

ZUSTAENDE = ["ohne_freigabe", "abgelaufen", "widerrufen", "ausgetreten", "gast_der_empfaengerin", "andere_organisation"]
AKTIONEN = [
    "editor_ansehen",
    "leseansicht",
    "editor_speichern",
    "speichern",
    "live_sichern",
    "kommentieren",
    "erledigen",
]


def _zustand(w: Welt, zustand: str) -> Membership:
    """Stellt den Zustand her und gibt die Person zurück, die es versucht."""
    if zustand == "ohne_freigabe":
        return w.bearbeiter_b
    freigabe = _teilen(w, "edit")
    if zustand == "abgelaufen":
        OrganizationShare.objects.filter(pk=freigabe.pk).update(expires_at=timezone.now() - dt.timedelta(minutes=1))
    elif zustand == "widerrufen":
        assert _ok(_api(w.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}))
    elif zustand == "ausgetreten":
        w.bearbeiter_b.is_active = False
        w.bearbeiter_b.save()
    elif zustand == "gast_der_empfaengerin":
        return w.gast_b
    elif zustand == "andere_organisation":
        return w.mitglied_c
    return w.bearbeiter_b


def _stand(motion: Motion) -> tuple[Any, ...]:
    motion.refresh_from_db()
    return (
        motion.title,
        str(cast(Any, motion).get_content_decrypted()),
        motion.get_yjs_state(),
        MotionComment.objects.filter(motion=motion).count(),
        MotionComment.objects.filter(motion=motion, is_resolved=True).count(),
        MotionRevision.objects.filter(motion=motion).count(),
    )


@pytest.mark.parametrize("aktion", AKTIONEN)
@pytest.mark.parametrize("zustand", ZUSTAENDE)
def test_sicherheitsmatrix_organisationsgrenze(welt: Welt, zustand: str, aktion: str) -> None:
    motion = welt.dokument
    eigener = MotionComment.objects.create(motion=motion, author=welt.autor, content="Von A")
    person = _zustand(welt, zustand)
    vorher = _stand(motion)
    client = _client(person)
    org = person.organization.slug
    if aktion == "editor_ansehen":
        antwort = client.get(_editor(person, motion))
    elif aktion == "leseansicht":
        antwort = client.get(reverse("work:geteiltes_dokument", kwargs={"org_slug": org, "motion_id": motion.pk}))
    elif aktion == "editor_speichern":
        antwort = client.post(
            _editor(person, motion),
            {"action": "save", "title": "Fremd", "content": "<p>Fremd</p>", "force": "1"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
    elif aktion == "speichern":
        antwort = _speichern(person, motion, "<p>Fremd</p>", title="Fremd", force=True)
    elif aktion == "live_sichern":
        antwort = _api(
            person,
            "work.document.save_live",
            {"document": str(motion.pk), "state": base64.b64encode(b"x").decode(), "content": "<p>Fremd</p>"},
        )
    elif aktion == "kommentieren":
        antwort = _kommentar(person, motion)
    else:
        antwort = _api(person, "work.comment.resolve", {"comment": str(eigener.pk)})
    if aktion in ("editor_ansehen", "leseansicht"):
        # Seiten dürfen weiterleiten (Gäste in ihren Bereich, ohne aktive Mitgliedschaft zur Auswahl), nie zum Dokument
        assert antwort.status_code in (302, 403, 404)
        if antwort.status_code == 302:
            assert str(motion.pk) not in antwort["Location"]
    else:
        assert antwort.status_code in (403, 404), (antwort.status_code, antwort.content[:300])
    if antwort.status_code == 200:
        pytest.fail("Zugriff trotz fehlender Freigabe")
    assert "Text Radweg" not in antwort.content.decode(errors="ignore")
    assert _stand(motion) == vorher


# =============================================================================
# Live-Bearbeitung: Entzug, Herabstufung und Ablauf wirken sofort
# =============================================================================


def _communicator(user: Any, motion: Motion) -> WebsocketCommunicator:
    communicator = WebsocketCommunicator(DocumentCollaborationConsumer.as_asgi(), f"/ws/documents/{motion.id}/")
    communicator.scope["user"] = user
    communicator.scope["url_route"] = {"kwargs": {"document_id": str(motion.id)}}
    return communicator


async def _verbinden(user: Any, motion: Motion, stufe: str) -> WebsocketCommunicator:
    communicator = _communicator(user, motion)
    connected, _ = await communicator.connect()
    assert connected
    begruessung = await communicator.receive_json_from()
    assert begruessung["type"] == "connected"
    assert begruessung["user"]["access_level"] == stufe
    assert (await communicator.receive_json_from())["type"] == "yjs_state"
    return communicator


def _yjs_save(html: str) -> dict[str, str]:
    return {"type": "yjs_save", "data": base64.b64encode(b"zustand").decode("ascii"), "html": html}


async def _wird_getrennt(communicator: WebsocketCommunicator) -> None:
    assert await communicator.receive_json_from(timeout=5) == {"type": "reload", "reason": "access_revoked"}
    assert await communicator.receive_output(timeout=5) == {"type": "websocket.close", "code": 4403}
    await communicator.send_json_to(_yjs_save("<p>Nach dem Entzug</p>"))
    assert await communicator.receive_nothing(timeout=0.3)


@pytest.mark.django_db(transaction=True)
def test_live_bearbeitung_von_aussen_und_entzug(welt: Welt) -> None:
    freigabe = _teilen(welt, "edit")
    motion = welt.dokument

    async def lauf() -> None:
        autorin = await _verbinden(welt.autor.user, motion, "edit")
        extern = await _verbinden(welt.bearbeiter_b.user, motion, "edit")
        await extern.send_json_to(_yjs_save("<p>Live aus B</p>"))
        assert (await extern.receive_json_from(timeout=5))["type"] == "yjs_saved"

        await database_sync_to_async(
            lambda: _api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)})
        )()

        await _wird_getrennt(extern)
        assert await autorin.receive_nothing(timeout=0.5)
        await extern.disconnect()
        await autorin.disconnect()

    asyncio.run(lauf())
    assert _inhalt(motion) == "<p>Live aus B</p>"


@pytest.mark.django_db(transaction=True)
def test_live_bearbeitung_herabgestuft(welt: Welt) -> None:
    _teilen(welt, "edit")
    motion = welt.dokument

    async def lauf() -> None:
        extern = await _verbinden(welt.bearbeiter_b.user, motion, "edit")
        await database_sync_to_async(lambda: _teilen(welt, "comment"))()
        assert await extern.receive_json_from(timeout=5) == {"type": "reload", "reason": "access_changed"}
        await extern.send_json_to(_yjs_save("<p>Nach der Herabstufung</p>"))
        assert await extern.receive_nothing(timeout=0.5)
        await extern.disconnect()

    asyncio.run(lauf())
    assert _inhalt(motion) == "<p>Text Radweg</p>"


@pytest.mark.django_db(transaction=True)
def test_live_bearbeitung_endet_mit_dem_ablauf(welt: Welt) -> None:
    """Der Ablauf braucht keine Benachrichtigung: Die Verbindung kennt den Zeitpunkt und prüft danach sofort nach."""
    freigabe = _teilen(welt, "edit")
    OrganizationShare.objects.filter(pk=freigabe.pk).update(expires_at=timezone.now() + dt.timedelta(seconds=1.5))
    motion = welt.dokument

    async def lauf() -> None:
        extern = await _verbinden(welt.bearbeiter_b.user, motion, "edit")
        await asyncio.sleep(2)
        await extern.send_json_to(_yjs_save("<p>Nach dem Ablauf</p>"))
        await _wird_getrennt(extern)
        await extern.disconnect()

    asyncio.run(lauf())
    assert _inhalt(motion) == "<p>Text Radweg</p>"


@pytest.mark.django_db(transaction=True)
def test_live_ohne_freigabe_keine_verbindung(welt: Welt) -> None:
    _teilen(welt, "edit")
    motion = welt.dokument

    async def lauf() -> None:
        for user in (welt.gast_b.user, welt.mitglied_c.user):
            communicator = _communicator(user, motion)
            connected, _ = await communicator.connect()
            assert not connected
            await communicator.disconnect()

    asyncio.run(lauf())


# =============================================================================
# Befunde der Prüfung vor dem Pull Request
# =============================================================================


def test_ordnerfreigabe_gibt_hoechstens_was_die_freigebende_person_darf(welt: Welt) -> None:
    """Wie bei Gästen (_folder_share_level): „Bearbeiten“ am Ordner gibt an fremden Dokumenten nicht mehr."""
    from apps.work.motions.models import DocumentFolder

    ordner = DocumentFolder.objects.create(organization=welt.a, name="Koalition", created_by=welt.autor)
    # Kein Entwurf: Entwürfe anderer gehen über einen Ordner ohnehin nicht nach außen
    fremd = _dokument(welt.a, welt.vorsitz_a, "Vom Vorsitz", status="internal_review")
    fremd.visibility = "organization"
    fremd.folder = ordner
    fremd.save()
    eigen = welt.dokument
    eigen.folder = ordner
    eigen.save()
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"folder": str(ordner.pk), "short_name": welt.b.slug, "level": "edit"},
    )
    assert _ok(antwort), antwort.content
    eigene_stufe = fremd.access_level(welt.autor, status_lock=False)
    assert eigene_stufe not in ("edit", "admin")
    assert eigen.access_level(welt.bearbeiter_b) == "edit"
    # Höchstens die eigene Stufe, auch „keine“ (sieht sie es nicht, gibt der Ordner daran nichts)
    assert fremd.access_level(welt.bearbeiter_b) == eigene_stufe
    # Ist die freigebende Person kein Mitglied mehr, gilt die Ordner-Freigabe nur noch zum Lesen
    welt.autor.is_active = False
    welt.autor.save()
    assert eigen.access_level(welt.bearbeiter_b) == "view"


def test_vorschlaege_von_a_lehnt_b_nicht_ueber_alle_bearbeiten_ab(welt: Welt) -> None:
    _teilen(welt, "comment")
    vorschlag = MotionComment.objects.create(
        motion=welt.dokument,
        author=welt.autor,
        content="Vorschlag",
        mark_id=uuid.uuid4(),
        selected_text="Text",
        vorschlag="Neuer Text",
    )
    antwort = _api(welt.alles_b, "work.comment.resolve", {"comment": str(vorschlag.pk), "decision": "reject"})
    assert antwort.status_code == 403
    vorschlag.refresh_from_db()
    assert not vorschlag.is_resolved and vorschlag.vorschlag_angenommen is None


def test_nach_herabstufung_keine_kommentare_mehr(welt: Welt) -> None:
    freigabe = _teilen(welt, "comment")
    motion = welt.dokument
    assert _ok(_kommentar(welt.kommentierer_b, motion, "Aus B"))
    eigener = MotionComment.objects.get(author=welt.kommentierer_b)
    freigabe.level = "view"
    freigabe.save()
    assert not motion.comments_for(welt.kommentierer_b).exists()
    Notification.objects.all().delete()
    assert _ok(_kommentar(welt.autor, motion, "Weiter in A"))
    assert not Notification.objects.filter(recipient=welt.kommentierer_b).exists()
    # Auch der eigene Kommentar lässt sich mit Lesen nicht mehr erledigen
    assert _api(welt.kommentierer_b, "work.comment.resolve", {"comment": str(eigener.pk)}).status_code == 404


def test_antworten_unter_unsichtbaren_kommentaren_bleiben_unsichtbar(welt: Welt) -> None:
    _teilen(welt, "comment")
    _teilen(welt, "comment", empfaengerin=welt.c)
    motion = welt.dokument
    von_c = MotionComment.objects.create(motion=motion, author=welt.mitglied_c, content="Von C")
    antwort_a = MotionComment.objects.create(motion=motion, author=welt.autor, content="A an C", parent=von_c)
    verschluesselt = MotionComment.objects.create(
        motion=motion, author=welt.autor, content="", e2e_inhalt={"chiffrat": "x"}
    )
    gast_a = _mitglied(welt.a, gast=True)
    antwort_gast = MotionComment.objects.create(
        motion=motion, author=gast_a, content="Gast unter Verschlüsseltem", parent=verschluesselt
    )
    sichtbar_b = set(motion.comments_for(welt.kommentierer_b).values_list("id", flat=True))
    assert not sichtbar_b & {von_c.pk, antwort_a.pk, verschluesselt.pk, antwort_gast.pk}
    assert antwort_a.pk in set(motion.comments_for(welt.mitglied_c).values_list("id", flat=True))
    # Keine Antwort unter eine Antwort, die B nicht sieht
    assert _kommentar(welt.kommentierer_b, motion, parent=str(antwort_a.pk)).status_code == 422


def test_gruppe_von_a_schreibt_auch_ueber_b_keinen_klartext(welt: Welt) -> None:
    """Wer in A zur Ende-zu-Ende-Gruppe gehört, kommentiert auch über eine Mitgliedschaft in B nur verschlüsselt."""
    _teilen(welt, "comment")
    e2e_dienste.setze_aktiv(welt.a, True)
    doppelt = cast(Any, MembershipFactory)(
        user=welt.autor.user,
        organization=welt.b,
        roles=[cast(Any, RoleFactory)(organization=welt.b, permissions=BEARBEITEN)],
    )
    antwort = _kommentar(doppelt, welt.dokument, "Klartext über B")
    assert antwort.status_code == 409
    assert not MotionComment.objects.exists()
