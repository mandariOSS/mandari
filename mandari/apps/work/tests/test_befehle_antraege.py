# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anträge und Anfragen der Fraktion als Befehle (Issue #1590): ``apps/work/befehle/antraege.py``, ``antrag_details.py``,
``antrag_freigaben.py`` und ``dokument_einstellungen.py``.

Jeder Befehl läuft hier auf beiden Wegen durch dieselbe Fachfunktion: aus der Oberfläche (die bisherigen Views unter
``/work/<organisation>/documents/…`` und ``/organization/documents/…``) und über die gemeinsame Schnittstelle
``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der Browser-Sitzung. Dazu je Befehl die
Ablehnungen: Recht fehlt (403), Objekt einer anderen Organisation (404), ungültiger Inhalt (422). Einzelne Regeln
(Konflikte beim Speichern, Gast-Freigaben beim Wechsel auf „Privat“, Gäste, Access-Token, Prüfprotokoll) stehen am
Ende. Das Verhalten der Oberfläche prüfen weiter die Tests in ``apps/work/motions/tests``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.feldverschluesselung import filtern, pks_wo
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, UserFactory
from apps.tenants.models import Topic
from apps.work import befehle
from apps.work.befehle import antraege, antrag_details, antrag_freigaben
from apps.work.befehle import dokument_einstellungen as einstellungen
from apps.work.faction.models import FactionAuditLog
from apps.work.motions.models import (
    DocumentFolder,
    FolderGuestShare,
    Motion,
    MotionApproval,
    MotionChecklistItem,
    MotionComment,
    MotionRevision,
    MotionShare,
    MotionTemplate,
    MotionType,
    OrganizationLetterhead,
    content_fingerprint,
)
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

ALLE_RECHTE = [
    "motions.view",
    "motions.view_drafts",
    "motions.create",
    "motions.edit",
    "motions.edit_all",
    "motions.delete",
    "motions.share",
    "motions.comment",
    "organization.edit",
    "guests.manage",
]
DOKUMENTRECHTE = ["motions.view", "motions.view_drafts", "motions.create", "motions.edit", "motions.comment"]
ALT = "<p>Bisheriger Text</p>"
FRUEHER = "<p>Frühere Fassung</p>"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@dataclass
class Welt:
    """Eine Organisation mit je einem Objekt jeder Art, die die Befehle ändern."""

    org: Any
    vorstand: Any
    mitglied: Any
    gast: Any
    dokument: Motion
    zweites: Motion
    geloescht: Motion
    ordner: DocumentFolder
    ordner2: DocumentFolder
    thema: Any
    typ: MotionType
    vorlage: MotionTemplate
    briefkopf: OrganizationLetterhead
    punkt: MotionChecklistItem
    kommentar: MotionComment
    anfrage: MotionApproval
    freigabe: MotionShare
    ordnerfreigabe: FolderGuestShare
    fassung: MotionRevision
    extra: dict[str, Any] = field(default_factory=dict)

    def k(self, name: str) -> str:
        """Kennung eines Objekts der Welt als Text."""
        return str(getattr(self, name).pk)


def _welt(org: Any, make_member: Any) -> Welt:
    vorstand = make_member(org, ALLE_RECHTE, email="vorstand@example.org")
    mitglied = make_member(org, DOKUMENTRECHTE, email="mitglied@example.org")
    gast: Any = MembershipFactory(  # type: ignore[no-untyped-call]
        user=UserFactory(email="gast@example.org"),  # type: ignore[no-untyped-call]
        organization=org,
        is_guest=True,
    )
    dokument = Motion.objects.create(organization=org, author=vorstand, title="Radweg", visibility="organization")
    dokument.set_content_encrypted(ALT)  # type: ignore[attr-defined]
    dokument.save()
    zweites = Motion.objects.create(organization=org, author=vorstand, title="Haushalt", visibility="organization")
    geloescht = Motion.objects.create(
        organization=org,
        author=vorstand,
        title="Alt",
        visibility="organization",
        status="deleted",
        deleted_at=timezone.now(),
    )
    ordner = DocumentFolder.objects.create(organization=org, name="Ablage", created_by=vorstand)
    ordner2 = DocumentFolder.objects.create(organization=org, name="Leer", created_by=vorstand)
    fassung = MotionRevision(motion=dokument, version=1, changed_by=vorstand)
    fassung.set_content_encrypted(FRUEHER)  # type: ignore[attr-defined]
    fassung.save()
    return Welt(
        org=org,
        vorstand=vorstand,
        mitglied=mitglied,
        gast=gast,
        dokument=dokument,
        zweites=zweites,
        geloescht=geloescht,
        ordner=ordner,
        ordner2=ordner2,
        thema=Topic.objects.create(organization=org, name="Verkehr"),
        typ=MotionType.objects.create(organization=org, name="Antrag", slug="antrag"),
        vorlage=MotionTemplate.objects.create(organization=org, name="Ratsantrag"),
        briefkopf=OrganizationLetterhead.objects.create(organization=org, name="Fraktion", kind="generated"),
        punkt=MotionChecklistItem.objects.create(motion=dokument, title="Begründung", position=0),
        kommentar=MotionComment.objects.create(motion=dokument, author=vorstand, content="Bitte prüfen"),
        anfrage=MotionApproval.objects.create(motion=dokument, approver=mitglied, approval_type="chair"),
        freigabe=MotionShare.objects.create(
            motion=dokument, scope="user", user=gast.user, level="view", created_by=vorstand.user
        ),
        ordnerfreigabe=FolderGuestShare.objects.create(
            folder=ordner, user=gast.user, level="view", created_by=vorstand.user
        ),
        fassung=fassung,
    )


@pytest.fixture
def welt(org: Any, make_member: Any) -> Welt:
    return _welt(org, make_member)


def _api(user: Any, org: Any, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    client = Client()
    if user is not None:
        client.force_login(user)
    return client.post(
        f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4()), **kopf},
    )


def _url(w: Welt, name: str, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": w.org.slug, **kwargs})


#: Verschlüsselter Kommentar (Issue #1697): Kennung und Megolm-Chiffrat aus dem Browser
E2E_KOMMENTAR = "6d1e2f3a-4b5c-4d6e-8f70-81a2b3c4d5e6"
E2E_CHIFFRAT = '{"algorithm":"m.megolm.v1.aes-sha2","ciphertext":"AwgAEnA","session_id":"hOUL2nDj"}'


def _e2e_an(welt: Any, wert: Any) -> Any:
    """Die Organisation verschlüsselt Kommentare Ende-zu-Ende (Voraussetzung des verschlüsselten Befehls)."""
    from apps.work.e2e import dienste

    dienste.setze_aktiv(welt.org, True)
    return wert


@dataclass(frozen=True)
class Fall:
    """Ein Befehl mit Inhalt für die Schnittstelle, Formular der Oberfläche und Prüfung der Wirkung."""

    befehl: str
    inhalt: Callable[[Welt], dict[str, Any]]
    #: (Adresse, Formulardaten) der bisherigen View
    formular: Callable[[Welt], tuple[str, dict[str, Any]]]
    wirkung: Callable[[Welt], bool]
    #: Antwort der Oberfläche bei Erfolg
    status: int = 200
    #: Wer sendet (Attribut der Welt)
    person: str = "vorstand"
    #: Der Befehl nennt Objekte der Organisation (Prüfung mit Objekten einer anderen)
    mit_objekt: bool = True

    @property
    def id(self) -> str:
        return self.befehl


def _neu(modell: Any, **filter: Any) -> Callable[[Welt], bool]:
    # filtern(): verschlüsselte Felder (#1695) werden nach dem Laden verglichen
    return lambda w: filtern(modell.objects, **filter).exists()


def _weg(name: str) -> Callable[[Welt], bool]:
    return lambda w: not type(getattr(w, name)).objects.filter(pk=getattr(w, name).pk).exists()


def _dokument(w: Welt) -> Motion:
    return Motion.objects.get(pk=w.dokument.pk)


def _protokolliert(w: Welt, angabe: str) -> bool:
    """Steht zum Dokument ein Eintrag mit dieser Angabe im Prüfprotokoll?"""
    eintraege = FactionAuditLog.objects.filter(organization=w.org, object_id=w.dokument.pk)
    return any(angabe in eintrag.changes for eintrag in eintraege)


FAELLE = [
    # --- Dokumente ---------------------------------------------------------------------------------------------
    Fall(
        antraege.ANLEGEN,
        lambda w: {"title": "Neuer Antrag", "folder": w.k("ordner")},
        lambda w: (_url(w, "document_create"), {"title": "Neuer Antrag", "folder": w.k("ordner")}),
        lambda w: Motion.objects.filter(
            folder=w.ordner,
            author=w.vorstand,
            pk__in=pks_wo(
                Motion.objects.filter(folder=w.ordner, author=w.vorstand), "title", lambda w: w == "Neuer Antrag"
            ),
        ).exists(),
        status=302,
    ),
    Fall(
        antraege.SPEICHERN,
        lambda w: {"document": w.k("dokument"), "title": "Neuer Titel", "content": "<p>Neu</p>"},
        lambda w: (
            _url(w, "document_editor", motion_id=w.dokument.pk),
            {"action": "save", "title": "Neuer Titel", "content": "<p>Neu</p>"},
        ),
        lambda w: _dokument(w).title == "Neuer Titel"
        and cast(Any, _dokument(w)).get_content_decrypted() == "<p>Neu</p>",
    ),
    Fall(
        antraege.STATUS_AENDERN,
        lambda w: {"document": w.k("dokument"), "status": "internal_review"},
        lambda w: (_url(w, "document_status", motion_id=w.dokument.pk), {"status": "internal_review"}),
        lambda w: _dokument(w).status == "internal_review",
    ),
    Fall(
        antraege.IN_DEN_PAPIERKORB,
        lambda w: {"document": w.k("dokument")},
        lambda w: (_url(w, "document_editor", motion_id=w.dokument.pk), {"action": "delete"}),
        lambda w: _dokument(w).status == "deleted",
    ),
    Fall(
        antraege.WIEDERHERSTELLEN,
        lambda w: {"document": w.k("geloescht")},
        lambda w: (_url(w, "document_restore", motion_id=w.geloescht.pk), {}),
        lambda w: Motion.objects.get(pk=w.geloescht.pk).status == "draft",
    ),
    Fall(
        antraege.ENDGUELTIG_LOESCHEN,
        lambda w: {"document": w.k("geloescht")},
        lambda w: (_url(w, "document_permanent_delete", motion_id=w.geloescht.pk), {}),
        _weg("geloescht"),
    ),
    Fall(
        antraege.PAPIERKORB_LEEREN,
        lambda w: {},
        lambda w: (_url(w, "document_empty_trash"), {}),
        _weg("geloescht"),
        mit_objekt=False,
    ),
    Fall(
        antraege.FASSUNG_WIEDERHERSTELLEN,
        lambda w: {"document": w.k("dokument"), "revision": w.k("fassung")},
        lambda w: (_url(w, "document_revision_restore", motion_id=w.dokument.pk, revision_id=w.fassung.pk), {}),
        lambda w: cast(Any, _dokument(w)).get_content_decrypted() == FRUEHER and w.dokument.revisions.count() == 3,
    ),
    # --- Angaben am Dokument -----------------------------------------------------------------------------------
    Fall(
        antrag_details.FEDERFUEHRUNG,
        lambda w: {"document": w.k("dokument"), "responsible": w.k("mitglied")},
        lambda w: (
            _url(w, "document_meta", motion_id=w.dokument.pk),
            {"action": "set_responsible", "responsible": w.k("mitglied")},
        ),
        lambda w: _dokument(w).responsible_id == w.mitglied.pk,
    ),
    Fall(
        antrag_details.MITARBEIT,
        lambda w: {"document": w.k("dokument"), "contributors": [w.k("mitglied")]},
        lambda w: (
            _url(w, "document_meta", motion_id=w.dokument.pk),
            {"action": "set_contributors", "contributors": [w.k("mitglied")]},
        ),
        lambda w: list(_dokument(w).contributors.values_list("pk", flat=True)) == [w.mitglied.pk],
    ),
    Fall(
        antrag_details.THEMEN,
        lambda w: {"document": w.k("dokument"), "topics": [w.k("thema")]},
        lambda w: (
            _url(w, "document_meta", motion_id=w.dokument.pk),
            {"action": "set_topics", "topics": [w.k("thema")]},
        ),
        lambda w: list(_dokument(w).topics.values_list("pk", flat=True)) == [w.thema.pk],
    ),
    Fall(
        antrag_details.VERSCHIEBEN,
        lambda w: {"document": w.k("dokument"), "folder": w.k("ordner")},
        lambda w: (
            _url(w, "document_meta", motion_id=w.dokument.pk),
            {"action": "set_folder", "folder": w.k("ordner")},
        ),
        lambda w: _dokument(w).folder_id == w.ordner.pk,
    ),
    Fall(
        antrag_freigaben.AUSWAHL_VERSCHIEBEN,
        lambda w: {"documents": [w.k("dokument"), w.k("zweites")], "folder": w.k("ordner")},
        lambda w: (
            _url(w, "document_move_to_folder"),
            {"folder": w.k("ordner"), "motion_ids": [w.k("dokument"), w.k("zweites")]},
        ),
        lambda w: Motion.objects.filter(folder=w.ordner).count() == 2,
    ),
    Fall(
        antrag_details.FRIST,
        lambda w: {"document": w.k("dokument"), "due_date": "2027-01-15"},
        lambda w: (
            _url(w, "document_meta", motion_id=w.dokument.pk),
            {"action": "set_due_date", "due_date": "2027-01-15"},
        ),
        lambda w: _dokument(w).due_date == date(2027, 1, 15),
    ),
    Fall(
        antrag_details.BEZUGSANTRAG,
        lambda w: {"document": w.k("dokument"), "parent_document": w.k("zweites")},
        lambda w: (
            _url(w, "document_meta", motion_id=w.dokument.pk),
            {"action": "set_parent", "parent_motion": w.k("zweites")},
        ),
        lambda w: _dokument(w).parent_motion_id == w.zweites.pk,
    ),
    Fall(
        antrag_details.BEZUGSSITZUNG,
        lambda w: {"document": w.k("dokument"), "meeting": None},
        lambda w: (
            _url(w, "document_meta", motion_id=w.dokument.pk),
            {"action": "set_reference_meeting", "meeting": ""},
        ),
        # Ohne RIS-Bestand: entfernen; sichtbar am Eintrag im Prüfprotokoll
        lambda w: _dokument(w).related_meeting_id is None and _protokolliert(w, "bezugssitzung"),
    ),
    Fall(
        antrag_details.PUNKT_ANLEGEN,
        lambda w: {"document": w.k("dokument"), "title": "Deckung prüfen"},
        lambda w: (
            _url(w, "document_checklist", motion_id=w.dokument.pk),
            {"action": "add", "title": "Deckung prüfen"},
        ),
        lambda w: filtern(w.dokument.checklist_items, title="Deckung prüfen", position=1).exists(),
    ),
    Fall(
        antrag_details.PUNKT_UMSCHALTEN,
        lambda w: {"document": w.k("dokument"), "item": w.k("punkt")},
        lambda w: (
            _url(w, "document_checklist", motion_id=w.dokument.pk),
            {"action": "toggle", "item_id": w.k("punkt")},
        ),
        lambda w: MotionChecklistItem.objects.get(pk=w.punkt.pk).completed_by_id == w.vorstand.pk,
    ),
    Fall(
        antrag_details.PUNKT_LOESCHEN,
        lambda w: {"document": w.k("dokument"), "item": w.k("punkt")},
        lambda w: (
            _url(w, "document_checklist", motion_id=w.dokument.pk),
            {"action": "delete", "item_id": w.k("punkt")},
        ),
        _weg("punkt"),
    ),
    Fall(
        antrag_details.KOMMENTIEREN,
        lambda w: {"document": w.k("dokument"), "content": "Zahlen ergänzen"},
        lambda w: (_url(w, "document_comment", motion_id=w.dokument.pk), {"content": "Zahlen ergänzen"}),
        _neu(MotionComment, content="Zahlen ergänzen"),
    ),
    Fall(
        antrag_details.VERSCHLUESSELT_KOMMENTIEREN,
        lambda w: _e2e_an(w, {"document": w.k("dokument"), "comment": E2E_KOMMENTAR, "ciphertext": E2E_CHIFFRAT}),
        lambda w: _e2e_an(
            w,
            (
                _url(w, "document_comment", motion_id=w.dokument.pk),
                {"e2e": "1", "comment": E2E_KOMMENTAR, "ciphertext": E2E_CHIFFRAT},
            ),
        ),
        lambda w: MotionComment.objects.filter(pk=E2E_KOMMENTAR, content="").exclude(e2e_inhalt=None).exists(),
    ),
    Fall(
        antrag_details.KOMMENTAR_ERLEDIGEN,
        lambda w: {"comment": w.k("kommentar")},
        lambda w: (
            _url(w, "document_comment_resolve", motion_id=w.dokument.pk, comment_id=w.kommentar.pk),
            {},
        ),
        lambda w: MotionComment.objects.get(pk=w.kommentar.pk).is_resolved,
    ),
    Fall(
        antrag_details.FREIGABE_ANFRAGEN,
        lambda w: {"document": w.k("dokument"), "approver": w.k("mitglied"), "approval_type": "council"},
        lambda w: (
            _url(w, "document_approval_request", motion_id=w.dokument.pk),
            {"approver": w.k("mitglied"), "approval_type": "council"},
        ),
        _neu(MotionApproval, approval_type="council"),
    ),
    Fall(
        antrag_details.FREIGABE_ENTSCHEIDEN,
        lambda w: {"approval": w.k("anfrage"), "decision": "approve", "comment": "Einverstanden"},
        lambda w: (
            _url(w, "document_approval_decide", motion_id=w.dokument.pk, approval_id=w.anfrage.pk),
            {"decision": "approve", "comment": "Einverstanden"},
        ),
        lambda w: MotionApproval.objects.get(pk=w.anfrage.pk).approved is True,
        person="mitglied",
    ),
    # --- Freigaben und Ordner ----------------------------------------------------------------------------------
    Fall(
        antrag_freigaben.TEILEN,
        lambda w: {
            "document": w.k("dokument"),
            "visibility": "shared",
            "email": "MITGLIED@example.org",
            "level": "comment",
        },
        lambda w: (
            _url(w, "document_share_update", motion_id=w.dokument.pk),
            {"visibility": "shared", "add_user_email": "MITGLIED@example.org", "level": "comment"},
        ),
        lambda w: _dokument(w).visibility == "shared"
        and MotionShare.objects.filter(motion=w.dokument, user=w.mitglied.user, level="comment").exists(),
        status=204,
    ),
    Fall(
        antrag_freigaben.FREIGABE_ENTZIEHEN,
        lambda w: {"share": w.k("freigabe")},
        lambda w: (_url(w, "document_share_remove", share_id=w.freigabe.pk), {}),
        _weg("freigabe"),
        status=204,
    ),
    Fall(
        antrag_freigaben.FREIGABE_AENDERN,
        lambda w: {"share": w.k("freigabe"), "allow_download": False},
        lambda w: (_url(w, "document_share_download", share_id=w.freigabe.pk), {"allow_download": "0"}),
        lambda w: MotionShare.objects.get(pk=w.freigabe.pk).allow_download is False,
        status=204,
    ),
    Fall(
        antrag_freigaben.ORDNER_ANLEGEN,
        lambda w: {"name": "Anfragen", "parent": w.k("ordner"), "color": "green"},
        lambda w: (_url(w, "document_folder_create"), {"name": "Anfragen", "parent": w.k("ordner"), "color": "green"}),
        _neu(DocumentFolder, name="Anfragen", color="green"),
        status=302,
    ),
    Fall(
        antrag_freigaben.ORDNER_AENDERN,
        lambda w: {"folder": w.k("ordner2"), "name": "Umbenannt", "parent": w.k("ordner")},
        lambda w: (
            _url(w, "document_folder_update", folder_id=w.ordner2.pk),
            {"name": "Umbenannt", "parent": w.k("ordner")},
        ),
        lambda w: DocumentFolder.objects.filter(
            pk__in=pks_wo(
                DocumentFolder.objects.filter(pk=w.ordner2.pk, parent=w.ordner), "name", lambda w: w == ("Umbenannt")
            )
        ).exists(),
        status=302,
    ),
    Fall(
        antrag_freigaben.ORDNER_KI_QUELLE,
        lambda w: {"folder": w.k("ordner2"), "source": True},
        lambda w: (
            _url(w, "document_folder_update", folder_id=w.ordner2.pk),
            {"name": "Leer", "ki_quelle_angezeigt": "1", "ki_quelle": "on"},
        ),
        lambda w: DocumentFolder.objects.filter(pk=w.ordner2.pk, ki_quelle=True).exists(),
        status=302,
    ),
    Fall(
        antrag_freigaben.ORDNER_LOESCHEN,
        lambda w: {"folder": w.k("ordner2")},
        lambda w: (_url(w, "document_folder_delete", folder_id=w.ordner2.pk), {}),
        _weg("ordner2"),
        status=302,
    ),
    Fall(
        antrag_freigaben.ORDNERFREIGABE_SPEICHERN,
        lambda w: {"folder": w.k("ordner"), "email": "gast@example.org", "level": "comment"},
        lambda w: (
            _url(w, "document_folder_share", folder_id=w.ordner.pk),
            {"email": "gast@example.org", "level": "comment"},
        ),
        lambda w: FolderGuestShare.objects.get(pk=w.ordnerfreigabe.pk).level == "comment",
    ),
    Fall(
        antrag_freigaben.ORDNERFREIGABE_ENTZIEHEN,
        lambda w: {"share": w.k("ordnerfreigabe")},
        lambda w: (_url(w, "document_folder_share_remove", share_id=w.ordnerfreigabe.pk), {}),
        _weg("ordnerfreigabe"),
    ),
    Fall(
        antrag_freigaben.ORDNERFREIGABE_AENDERN,
        lambda w: {"share": w.k("ordnerfreigabe"), "allow_download": False},
        lambda w: (
            _url(w, "document_folder_share_download", share_id=w.ordnerfreigabe.pk),
            {"allow_download": "0"},
        ),
        lambda w: FolderGuestShare.objects.get(pk=w.ordnerfreigabe.pk).allow_download is False,
        status=204,
    ),
    # --- Einstellungen -----------------------------------------------------------------------------------------
    Fall(
        einstellungen.TYP_ANLEGEN,
        lambda w: {"name": "Anfrage", "slug": "anfrage", "is_default": True, "default_checklist": ["Frist"]},
        lambda w: (
            _url(w, "document_type_create"),
            {"name": "Anfrage", "slug": "anfrage", "is_default": "on", "default_checklist": "Frist"},
        ),
        _neu(MotionType, slug="anfrage", is_default=True, default_checklist=["Frist"]),
        status=302,
        mit_objekt=False,
    ),
    Fall(
        einstellungen.TYP_AENDERN,
        lambda w: {"document_type": w.k("typ"), "name": "Ratsantrag", "slug": "antrag"},
        lambda w: (_url(w, "document_type_edit", type_id=w.typ.pk), {"name": "Ratsantrag", "slug": "antrag"}),
        _neu(MotionType, name="Ratsantrag", slug="antrag"),
        status=302,
    ),
    Fall(
        einstellungen.TYP_LOESCHEN,
        lambda w: {"document_type": w.k("typ")},
        lambda w: (_url(w, "document_type_delete", type_id=w.typ.pk), {}),
        _weg("typ"),
        status=302,
    ),
    Fall(
        einstellungen.VORLAGE_ANLEGEN,
        lambda w: {"name": "Anfrage an die Verwaltung", "content_template": "<p>Wir fragen:</p>", "is_active": True},
        lambda w: (
            _url(w, "document_template_create"),
            {"name": "Anfrage an die Verwaltung", "content_template": "<p>Wir fragen:</p>", "is_active": "on"},
        ),
        _neu(MotionTemplate, name="Anfrage an die Verwaltung", content_template="<p>Wir fragen:</p>"),
        status=302,
        mit_objekt=False,
    ),
    Fall(
        einstellungen.VORLAGE_AENDERN,
        lambda w: {"template": w.k("vorlage"), "name": "Antrag an den Rat", "letterhead": w.k("briefkopf")},
        lambda w: (
            _url(w, "document_template_edit", template_id=w.vorlage.pk),
            {"name": "Antrag an den Rat", "letterhead": w.k("briefkopf"), "is_active": "on"},
        ),
        lambda w: MotionTemplate.objects.filter(
            pk__in=pks_wo(
                MotionTemplate.objects.filter(pk=w.vorlage.pk, letterhead=w.briefkopf),
                "name",
                lambda w: w == ("Antrag an den Rat"),
            )
        ).exists(),
        status=302,
    ),
    Fall(
        einstellungen.VORLAGE_LOESCHEN,
        lambda w: {"template": w.k("vorlage")},
        lambda w: (_url(w, "document_template_delete", template_id=w.vorlage.pk), {}),
        _weg("vorlage"),
        status=302,
    ),
    Fall(
        einstellungen.BRIEFKOPF_ANLEGEN,
        lambda w: {"name": "Kopf", "kind": "generated", "sender_line": "Fraktion · Rathaus"},
        lambda w: (
            _url(w, "document_letterhead_create"),
            {"name": "Kopf", "kind": "generated", "sender_line": "Fraktion · Rathaus"},
        ),
        _neu(OrganizationLetterhead, name="Kopf", kind="generated", sender_line="Fraktion · Rathaus"),
        status=302,
        mit_objekt=False,
    ),
    Fall(
        einstellungen.BRIEFKOPF_AENDERN,
        lambda w: {"letterhead": w.k("briefkopf"), "name": "Fraktion neu", "footer_text": "www.example.org"},
        lambda w: (
            _url(w, "document_letterhead_edit", letterhead_id=w.briefkopf.pk),
            {"name": "Fraktion neu", "kind": "generated", "footer_text": "www.example.org"},
        ),
        _neu(OrganizationLetterhead, name="Fraktion neu", footer_text="www.example.org"),
        status=302,
    ),
    Fall(
        einstellungen.BRIEFKOPF_LOESCHEN,
        lambda w: {"letterhead": w.k("briefkopf")},
        lambda w: (_url(w, "document_letterhead_delete", letterhead_id=w.briefkopf.pk), {}),
        _weg("briefkopf"),
        status=302,
    ),
]

#: Alle Befehle dieses Bereichs; jeder hat genau einen Fall
BEFEHLE = sorted(fall.befehl for fall in FAELLE)


def test_jeder_befehl_hat_einen_fall_und_ist_freigegeben() -> None:
    module = {
        f"apps.work.befehle.{m}" for m in ("antraege", "antrag_details", "antrag_freigaben", "dokument_einstellungen")
    }
    eigene = {name for (name, _version), handler in get_dispatcher().handlers.items() if handler.__module__ in module}
    assert set(BEFEHLE) == eigene
    assert len(BEFEHLE) == len(set(BEFEHLE)) == 43
    assert all(get_dispatcher().exposure(name, 1) == befehle.FREIGABE for name in BEFEHLE)


@pytest.mark.parametrize("fall", FAELLE, ids=lambda fall: fall.id)
def test_oberflaeche(welt: Welt, client_for: Any, fall: Fall) -> None:
    adresse, daten = fall.formular(welt)
    antwort = client_for(getattr(welt, fall.person).user).post(adresse, daten, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
    assert antwort.status_code == fall.status, antwort.content[:500]
    assert fall.wirkung(welt)


@pytest.mark.parametrize("fall", FAELLE, ids=lambda fall: fall.id)
def test_schnittstelle(welt: Welt, fall: Fall) -> None:
    antwort = _api(getattr(welt, fall.person).user, welt.org, fall.befehl, fall.inhalt(welt))
    assert antwort.status_code == 201, antwort.content
    assert fall.wirkung(welt)


@pytest.mark.parametrize("fall", FAELLE, ids=lambda fall: fall.id)
def test_ohne_recht_403(welt: Welt, make_member: Any, fall: Fall) -> None:
    ohne = make_member(welt.org, ["dashboard.view"])
    antwort = _api(ohne.user, welt.org, fall.befehl, fall.inhalt(welt))
    assert antwort.status_code == 403, antwort.content
    assert antwort.json()["detail"] == befehle.KEIN_RECHT
    assert not fall.wirkung(welt)


@pytest.mark.parametrize("fall", [fall for fall in FAELLE if fall.mit_objekt], ids=lambda fall: fall.id)
def test_objekt_einer_anderen_organisation_404(welt: Welt, make_member: Any, fall: Fall) -> None:
    fremd = OrganizationFactory(name="Fraktion B", slug="fraktion-b")  # type: ignore[no-untyped-call]
    admin_b = make_member(fremd, ALLE_RECHTE)
    antwort = _api(admin_b.user, fremd, fall.befehl, fall.inhalt(welt))
    assert antwort.status_code == 404, antwort.content
    assert not fall.wirkung(welt)


@pytest.mark.parametrize("fall", FAELLE, ids=lambda fall: fall.id)
def test_ungueltiger_inhalt_422(welt: Welt, fall: Fall) -> None:
    antwort = _api(welt.vorstand.user, welt.org, fall.befehl, {**fall.inhalt(welt), "unbekannt": 1})
    assert antwort.status_code == 422, antwort.content
    assert not fall.wirkung(welt)


def test_ohne_mitgliedschaft_403(welt: Welt, make_member: Any) -> None:
    aussen = make_member(OrganizationFactory(), ALLE_RECHTE)  # type: ignore[no-untyped-call]
    antwort = _api(
        aussen.user, welt.org, antraege.STATUS_AENDERN, {"document": welt.k("dokument"), "status": "archived"}
    )
    assert antwort.status_code == 403
    assert antwort.json()["detail"] == befehle.KEIN_ZUGANG


# =============================================================================
# Regeln
# =============================================================================


def test_fachliche_regeln_als_ganzer_satz(welt: Welt) -> None:
    leer = _api(welt.vorstand.user, welt.org, antraege.ANLEGEN, {"title": "   "})
    assert leer.status_code == 422 and leer.json()["detail"] == antraege.TITEL_FEHLT

    unmoeglich = _api(
        welt.vorstand.user, welt.org, antraege.STATUS_AENDERN, {"document": welt.k("dokument"), "status": "submitted"}
    )
    assert unmoeglich.status_code == 422
    assert unmoeglich.json()["detail"] == "Ungültiger Statusübergang von „Entwurf“ zu „Eingereicht“."

    doppelt = _api(welt.vorstand.user, welt.org, einstellungen.TYP_ANLEGEN, {"name": "Zweiter", "slug": "antrag"})
    assert doppelt.status_code == 422 and doppelt.json()["detail"] == einstellungen.KURZNAME_VERGEBEN

    Motion.objects.filter(pk=welt.dokument.pk).update(letterhead=welt.briefkopf)
    benutzt = _api(welt.vorstand.user, welt.org, einstellungen.BRIEFKOPF_LOESCHEN, {"letterhead": welt.k("briefkopf")})
    assert benutzt.status_code == 409 and "wird noch verwendet" in benutzt.json()["detail"]

    MotionApproval.objects.filter(pk=welt.anfrage.pk).update(approved=True)
    entschieden = _api(
        welt.mitglied.user,
        welt.org,
        antrag_details.FREIGABE_ENTSCHEIDEN,
        {"approval": welt.k("anfrage"), "decision": "reject"},
    )
    assert entschieden.status_code == 422 and entschieden.json()["detail"] == antrag_details.SCHON_ENTSCHIEDEN


def test_oberflaeche_zeigt_den_satz_der_regel(welt: Welt, client_for: Any) -> None:
    antwort = client_for(welt.vorstand.user).post(
        _url(welt, "document_status", motion_id=welt.dokument.pk),
        {"status": "submitted"},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert antwort.status_code == 400
    assert antwort.json()["error"] == "Ungültiger Statusübergang von „Entwurf“ zu „Eingereicht“."


def test_fremdes_privates_dokument_nicht_bearbeitbar(welt: Welt) -> None:
    Motion.objects.filter(pk=welt.dokument.pk).update(visibility="private")
    antwort = _api(
        welt.mitglied.user, welt.org, antraege.STATUS_AENDERN, {"document": welt.k("dokument"), "status": "archived"}
    )
    assert antwort.status_code == 403
    assert _dokument(welt).status == "draft"


def test_speichern_mit_ueberholtem_stand_409(welt: Welt) -> None:
    antwort = _api(
        welt.vorstand.user,
        welt.org,
        antraege.SPEICHERN,
        {"document": welt.k("dokument"), "content": "<p>Neu</p>", "base_content_hash": "veraltet"},
    )
    assert antwort.status_code == 409
    assert antwort.json()["content_hash"] == content_fingerprint(ALT)
    assert cast(Any, _dokument(welt)).get_content_decrypted() == ALT

    angenommen = _api(
        welt.vorstand.user,
        welt.org,
        antraege.SPEICHERN,
        {"document": welt.k("dokument"), "content": "<p>Neu</p>", "base_content_hash": content_fingerprint(ALT)},
    )
    assert angenommen.status_code == 201, angenommen.content
    assert angenommen.json()["data"]["content_hash"] == content_fingerprint("<p>Neu</p>")
    # Der bisherige Text bleibt als Fassung, gespeichert wird nur die Positivliste
    assert welt.dokument.revisions.count() == 2

    meta = _api(
        welt.vorstand.user,
        welt.org,
        antraege.SPEICHERN,
        {"document": welt.k("dokument"), "title": "X", "meta_version": 7},
    )
    assert meta.status_code == 409 and meta.json()["meta_version"] == 0


def test_privat_mit_gast_freigaben_braucht_die_wahl(welt: Welt) -> None:
    privat = {"document": welt.k("dokument"), "visibility": "private"}
    antwort = _api(welt.vorstand.user, welt.org, antrag_freigaben.TEILEN, privat)
    assert antwort.status_code == 409
    assert antwort.json()["guests"] == [welt.gast.user.get_display_name()]
    assert _dokument(welt).visibility == "organization"

    beenden = _api(welt.vorstand.user, welt.org, antrag_freigaben.TEILEN, {**privat, "guest_shares": "revoke"})
    assert beenden.status_code == 201, beenden.content
    assert _dokument(welt).visibility == "private"
    assert not MotionShare.objects.filter(pk=welt.freigabe.pk).exists()


def test_teilen_mit_unbekannter_adresse(welt: Welt, client_for: Any) -> None:
    inhalt = {"document": welt.k("dokument"), "visibility": "shared", "email": "niemand@example.org"}
    antwort = _api(welt.vorstand.user, welt.org, antrag_freigaben.TEILEN, inhalt)
    assert antwort.status_code == 422 and antwort.json()["detail"] == antrag_freigaben.KEIN_MITGLIED
    # Die Oberfläche nennt wie bisher die Adresse
    formular = client_for(welt.vorstand.user).post(
        _url(welt, "document_share_update", motion_id=welt.dokument.pk),
        {"visibility": "shared", "add_user_email": "niemand@example.org"},
    )
    assert formular.status_code == 400
    assert formular.json()["error"] == "'niemand@example.org' ist kein Mitglied bzw. Gast dieser Organisation."


def test_gast_speichert_und_kommentiert_mit_freigabe(welt: Welt) -> None:
    MotionShare.objects.filter(pk=welt.freigabe.pk).update(level="edit")
    gespeichert = _api(
        welt.gast.user,
        welt.org,
        antraege.SPEICHERN,
        {"document": welt.k("dokument"), "content": "<p>Vom Gast</p>", "summary": "bleibt nicht"},
    )
    assert gespeichert.status_code == 201, gespeichert.content
    dokument = _dokument(welt)
    # Gäste ändern nur Titel und Text (Issue #76)
    assert cast(Any, dokument).get_content_decrypted() == "<p>Vom Gast</p>" and dokument.summary == ""

    kommentar = _api(
        welt.gast.user, welt.org, antrag_details.KOMMENTIEREN, {"document": welt.k("dokument"), "content": "Gast"}
    )
    assert kommentar.status_code == 201, kommentar.content

    papierkorb = _api(welt.gast.user, welt.org, antraege.IN_DEN_PAPIERKORB, {"document": welt.k("dokument")})
    assert papierkorb.status_code == 403
    assert _dokument(welt).status == "draft"


def test_aenderungsvorschlag_und_entscheidung(welt: Welt) -> None:
    vorschlag = _api(
        welt.vorstand.user,
        welt.org,
        antrag_details.KOMMENTIEREN,
        {"document": welt.k("dokument"), "selected_text": "Bisheriger", "suggestion": "Neuer"},
    )
    assert vorschlag.status_code == 201, vorschlag.content
    kommentar = MotionComment.objects.get(pk=vorschlag.json()["reference"])
    assert kommentar.vorschlag == "Neuer" and kommentar.mark_id is not None
    assert kommentar.content == "Änderungsvorschlag: „Bisheriger“ ersetzen durch „Neuer“"

    angenommen = _api(
        welt.vorstand.user,
        welt.org,
        antrag_details.KOMMENTAR_ERLEDIGEN,
        {"comment": str(kommentar.pk), "decision": "accept"},
    )
    assert angenommen.status_code == 201 and angenommen.json()["data"]["suggestion_accepted"] is True
    noch_einmal = _api(
        welt.vorstand.user,
        welt.org,
        antrag_details.KOMMENTAR_ERLEDIGEN,
        {"comment": str(kommentar.pk), "decision": "reject"},
    )
    assert noch_einmal.json()["data"]["already_decided"] is True
    kommentar.refresh_from_db()
    assert kommentar.vorschlag_angenommen is True


def test_access_token_und_pruefprotokoll(welt: Welt) -> None:
    app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
    with h.eingeschaltet():
        enable_2fa(welt.vorstand.user)
        token = h.access_token(app, welt.vorstand.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
        antwort = _api(
            None,
            welt.org,
            antraege.STATUS_AENDERN,
            {"document": welt.k("dokument"), "status": "internal_review"},
            Authorization=f"Bearer {token}",
        )
    assert antwort.status_code == 201, antwort.content
    eintrag = FactionAuditLog.objects.get(organization=welt.org, object_id=welt.dokument.pk, action="status")
    assert eintrag.membership_id == welt.vorstand.pk
    # Dokumente stehen ohne Titel im Protokoll
    assert eintrag.object_repr == antraege.DOKUMENT
    assert (eintrag.changes["status"], eintrag.changes["vorher"]) == ("internal_review", "draft")
    assert (eintrag.changes["weg"], eintrag.changes["anwendung"]) == ("schnittstelle", app.client_id)


def test_oberflaeche_im_pruefprotokoll(welt: Welt, client_for: Any) -> None:
    client_for(welt.vorstand.user).post(_url(welt, "document_folder_create"), {"name": "Neu"})
    ordner = DocumentFolder.objects.get(pk__in=pks_wo(DocumentFolder.objects.filter(), "name", lambda w: w == ("Neu")))
    eintrag = FactionAuditLog.objects.get(organization=welt.org, object_id=ordner.pk, action="create")
    assert eintrag.changes == {"weg": "oberflaeche"}


def test_papierkorb_leeren_nur_was_die_person_loeschen_darf(welt: Welt) -> None:
    fremdes = Motion.objects.create(
        organization=welt.org, author=welt.mitglied, title="Fremd", visibility="organization", status="deleted"
    )
    antwort = _api(welt.mitglied.user, welt.org, antraege.PAPIERKORB_LEEREN, {})
    assert antwort.status_code == 201 and antwort.json()["data"] == {"count": 1}
    assert not Motion.objects.filter(pk=fremdes.pk).exists()
    assert Motion.objects.filter(pk=welt.geloescht.pk).exists()
