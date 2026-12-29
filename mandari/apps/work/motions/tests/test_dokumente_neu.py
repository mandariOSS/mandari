# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente (Issue #951, Teilpaket 1): Liste, Neues Dokument, Import, Papierkorb, Freigaben und Einreichen aus
work/motions/neu/. Geprüft wird hier:

- Aktionen und Formulare der Seiten samt Pflichtangaben.
- Rechte: Antwortcode je Rolle.
- Bausteine statt Hand-Markup: keine Kartenrahmen, keine eigene Überlagerung, Felder über c-form.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.tenants.models import AdministrationContact, Topic
from apps.work.motions.models import (
    DocumentFolder,
    FolderGuestShare,
    Motion,
    MotionApproval,
    MotionDocument,
    MotionShare,
    MotionType,
)

pytestmark = pytest.mark.django_db

RECHTE = ["dashboard.view", "motions.view", "motions.create", "motions.edit", "motions.delete"]
EINREICHEN = [*RECHTE, "motions.submit_to_ris", "motions.approve"]
NEU = "work/motions/neu/"
VORLAGEN = Path(settings.BASE_DIR) / "templates" / "work" / "motions" / "neu"
INHALT = "<h2>Beschlussvorschlag</h2><p>Die Verwaltung plant einen Radweg.</p><h2>Begründung</h2><p>Sicherheit.</p>"


@pytest.fixture(autouse=True)
def _medien(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def autorin(org: Any, make_member: Any) -> Any:
    return make_member(org, EINREICHEN, email="autorin@example.org")


@pytest.fixture
def leserin(org: Any, make_member: Any) -> Any:
    """Darf Dokumente sehen, aber nicht bearbeiten oder anlegen."""
    return make_member(org, ["dashboard.view", "motions.view"], email="leserin@example.org")


@pytest.fixture
def gast(org: Any) -> Any:
    konto = UserFactory(email="gast@example.org")  # type: ignore[no-untyped-call]
    return MembershipFactory(user=konto, organization=org, is_guest=True)  # type: ignore[no-untyped-call]


@pytest.fixture
def ordner(org: Any, autorin: Any) -> DocumentFolder:
    return DocumentFolder.objects.create(organization=org, name="Haushalt", created_by=autorin, color="teal")


@pytest.fixture
def bestand(org: Any, autorin: Any, leserin: Any, ordner: DocumentFolder) -> dict[str, Any]:
    """Liste mit allem, was eine Zeile zeigen kann: Ordner, Unterordner, Änderungsantrag, Themen, Frist, Freigaben."""
    unterordner = DocumentFolder.objects.create(
        organization=org, name="Anträge 2026", parent=ordner, created_by=autorin
    )
    thema = Topic.objects.create(organization=org, name="Verkehr", color="blue")
    antrag = Motion.objects.create(
        organization=org,
        author=autorin,
        responsible=autorin,
        title="Antrag Spielplatz & Bolzplatz",
        visibility="organization",
        folder=ordner,
        status="internal_review",
        due_date=timezone.localdate() - timedelta(days=2),
    )
    antrag.topics.add(thema)
    MotionApproval.objects.create(motion=antrag, approver=leserin, approval_type="chair")
    aenderung = Motion.objects.create(
        organization=org,
        author=autorin,
        title="Änderung zum Spielplatz",
        visibility="organization",
        parent_motion=antrag,
    )
    entwurf = Motion.objects.create(organization=org, author=autorin, title="Anfrage Radweg", folder=unterordner)
    geloescht = Motion.objects.create(
        organization=org, author=autorin, title="Alter Entwurf", visibility="organization"
    )
    geloescht.status = "deleted"
    geloescht.deleted_at = timezone.now()
    geloescht.save(update_fields=["status", "deleted_at"])
    return {"antrag": antrag, "aenderung": aenderung, "entwurf": entwurf, "geloescht": geloescht, "thema": thema}


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def _vorlagen(antwort: Any) -> set[str]:
    return {t.name for t in antwort.templates if t.name}


def _html(client: Any, adresse: str) -> str:
    antwort = client.get(adresse)
    assert antwort.status_code == 200, adresse
    assert any(n.startswith(NEU) for n in _vorlagen(antwort)), adresse
    return str(antwort.content.decode())


# ---------------------------------------------------------------------------
# Aktionen und Formulare
# ---------------------------------------------------------------------------


def test_liste_mit_allen_aktionen(
    org: Any, autorin: Any, bestand: dict[str, Any], ordner: DocumentFolder, client_for: Any
) -> None:
    client = client_for(autorin.user)
    html = _html(client, _url("documents", org))
    # Wie in einem Cloud-Speicher (Issue #1820): Verschieben, Papierkorb und Teilen aus Menü und Auswahl
    for aufruf in (
        "openFolderCreate",
        "openFolderEdit",
        "setViewMode",
        "toggleFolderPanel",
        "verschiebenOeffnen",
        "verschiebenAusfuehren",
        "inDenPapierkorb",
    ):
        assert aufruf in html, aufruf
    _html(client, f"{_url('documents', org)}?ordner={ordner.id}&status=internal_review&q=Spiel")


def test_neues_dokument_auch_als_aenderungsantrag(
    org: Any, autorin: Any, bestand: dict[str, Any], ordner: DocumentFolder, client_for: Any
) -> None:
    client = client_for(autorin.user)
    _html(client, _url("document_create", org))
    html = _html(client, f"{_url('document_create', org)}?ordner={ordner.id}&bezug={bestand['antrag'].id}")
    for feld in ("title", "summary", "template", "folder", "parent_motion"):
        assert f'name="{feld}"' in html, feld


def test_import_papierkorb_und_freigaben(
    org: Any, autorin: Any, gast: Any, bestand: dict[str, Any], ordner: DocumentFolder, client_for: Any
) -> None:
    client = client_for(autorin.user)
    assert 'type="file"' in _html(client, _url("document_import", org))
    papierkorb = _html(client, _url("document_trash", org))
    geloescht = bestand["geloescht"].id
    assert f'data-post="{_url("document_restore", org, motion_id=geloescht)}"' in papierkorb
    assert f'data-post="{_url("document_permanent_delete", org, motion_id=geloescht)}"' in papierkorb
    assert f'data-post="{_url("document_empty_trash", org)}"' in papierkorb

    FolderGuestShare.objects.create(folder=ordner, user=gast.user, level="comment", created_by=autorin.user)
    MotionShare.objects.create(
        motion=bestand["aenderung"], scope="user", user=gast.user, level="view", created_by=autorin.user
    )
    gast_client = client_for(gast.user)
    freigaben = _html(gast_client, _url("guest_documents", org))
    assert "Haushalt" in freigaben and "Änderung zum Spielplatz" in freigaben
    assert "Antrag Spielplatz" in _html(gast_client, f"{_url('guest_documents', org)}?ordner={ordner.id}&sort=name")


@pytest.fixture
def antrag(org: Any, autorin: Any) -> Motion:
    motion = Motion.objects.create(
        organization=org, author=autorin, title="Radweg Hauptstraße", visibility="organization", status="approved"
    )
    motion.set_content_encrypted(INHALT)  # type: ignore[attr-defined]
    motion.save()
    MotionDocument.objects.create(
        motion=motion,
        file=SimpleUploadedFile("lageplan.pdf", b"%PDF-1.4 Lageplan"),
        filename="Lageplan.pdf",
        mime_type="application/pdf",
        file_size=17,
    )
    return motion


def test_einreichen_session_und_email(org: Any, autorin: Any, antrag: Motion, client_for: Any) -> None:
    client = client_for(autorin.user)
    url = _url("document_submit_ris", org, motion_id=antrag.id)
    html = _html(client, url)  # ohne Verbindung: Formular für mandari Session
    for feld in ("title", "application_type", "resolution_proposal", "justification", "confirm", "is_urgent"):
        assert f'name="{feld}"' in html, feld

    AdministrationContact.objects.create(organization=org, label="Ratsbüro", email="ratsbuero@stadt.example", order=0)
    html = _html(client, url)  # mit Kontakten: Einreichung per E-Mail
    assert 'name="channel" value="email"' in html
    for feld in ("contacts", "subject", "message", "confirm"):
        assert f'name="{feld}"' in html, feld

    with mock.patch("apps.work.motions.export_service.motion_export_service.export_to_pdf", return_value=b"%PDF-1.4"):
        antwort = client.post(
            url,
            {
                "channel": "email",
                "contacts": [str(AdministrationContact.objects.get().pk)],
                "subject": "Antrag: Radweg",
                "message": "",
                "confirm": "on",
            },
        )
    assert antwort.status_code == 302
    assert "Ratsbüro" in _html(client, url)  # Stand der Einreichung per E-Mail


# ---------------------------------------------------------------------------
# Rechte
# ---------------------------------------------------------------------------

#: Antwortcode je Seite für Autorin, Leserin und Gast
CODES = {
    "documents": (200, 200, 302),
    "document_create": (200, 403, 302),
    "document_import": (200, 403, 302),
    "document_trash": (200, 200, 302),
    "guest_documents": (200, 200, 200),
    "document_submit_ris": (200, 403, 302),
}
SEITEN = ("documents", "document_create", "document_import", "document_trash", "guest_documents")


@pytest.mark.parametrize("seite", CODES)
def test_rechte_je_rolle(
    org: Any, autorin: Any, leserin: Any, gast: Any, antrag: Motion, seite: str, client_for: Any
) -> None:
    kwargs = {"motion_id": antrag.id} if seite == "document_submit_ris" else {}
    url = _url(seite, org, **kwargs)
    codes = tuple(client_for(person.user).get(url).status_code for person in (autorin, leserin, gast))
    assert codes == CODES[seite]


def test_leserin_sieht_keine_anlegen_aktionen(org: Any, leserin: Any, bestand: dict[str, Any], client_for: Any) -> None:
    html = client_for(leserin.user).get(_url("documents", org)).content.decode()
    assert 'openFolderCreate()"' not in html and "openFolderEdit(" not in html
    assert "Antrag Spielplatz &amp; Bolzplatz" in html  # einfach maskiert


# ---------------------------------------------------------------------------
# Inhalt der Liste
# ---------------------------------------------------------------------------


def test_liste_zeigt_stand_ordner_und_zeilenangaben(
    org: Any, autorin: Any, bestand: dict[str, Any], ordner: DocumentFolder, client_for: Any
) -> None:
    antwort = client_for(autorin.user).get(_url("documents", org))
    html = antwort.content.decode()
    assert antwort.status_code == 200
    assert "work/motions/neu/liste.html" in _vorlagen(antwort)
    assert 'data-testid="dokumente-kopf"' in html and "Dokumente</a>:" in html  # Stand als Satz im Kopfband
    assert "Haushalt" in html and "Anträge 2026" in html
    assert "Änderungsantrag zu „Antrag Spielplatz" in html
    assert "Interne Absprache" in html and "überfällig" in html
    assert "Verkehr" in html and "Freigaben 0 von 1" in html
    assert 'x-data="documentManager"' in html and 'id="document-manager-config"' in html
    assert 'data-testid="dokumente-tabelle"' in html and 'data-testid="dokumente-kacheln"' in html


def test_satz_im_kopf_filtert_und_zaehlt_in_einer_abfrage(org: Any, autorin: Any, client_for: Any) -> None:
    """Jede Zahl im Satz führt in die gefilterte Liste (Issue #1492); gezählt wird je Status in einer Abfrage."""
    from apps.work.motions.views import list as liste

    heute = timezone.localdate()
    for status, frist in (
        ("draft", None),
        ("draft", heute - timedelta(days=2)),
        ("submitted", None),
        ("adopted", heute - timedelta(days=2)),
    ):
        Motion.objects.create(
            organization=org, author=autorin, title=f"Dokument {status}", status=status, due_date=frist
        )

    stand = liste._stand_nach_status(Motion.visible_to(autorin), heute)  # type: ignore[no-untyped-call]
    # Überfällig zählt nur, was nicht abgeschlossen ist
    assert stand == {"total": 4, "draft": 2, "submitted": 1, "completed": 1, "in_consultation": 0, "overdue": 1}

    html = client_for(autorin.user).get(_url("documents", org)).content.decode()
    kopf = html[
        html.index('data-testid="dokumente-kopf"') : html.index(
            "</section>", html.index('data-testid="dokumente-kopf"')
        )
    ]
    adresse = _url("documents", org)
    assert f'<a href="{adresse}"' in kopf and ">4 Dokumente</a>" in kopf
    assert f'<a href="{adresse}?status=draft"' in kopf and ">2 Entwürfe</a>" in kopf
    assert f'<a href="{adresse}?status=completed&amp;status=adopted"' in kopf and ">1 erledigt</a>" in kopf
    assert "Überfällig: 1." in kopf
    # Der Link filtert wirklich: nur die beiden Entwürfe stehen in der Tabelle
    gefiltert = client_for(autorin.user).get(adresse, {"status": "draft"}).content.decode()
    assert gefiltert.count("Dokument draft") >= 2 and "Dokument submitted" not in gefiltert


def test_zeilen_mit_typsymbol_kuerzel_und_heute(org: Any, autorin: Any, client_for: Any) -> None:
    """Zeilen zum Überfliegen (Issue #1492): Symbol des Dokumenttyps, Kürzel der Federführung, „heute“ statt Datum."""
    typ = MotionType.objects.create(organization=org, name="Rede", slug="rede", icon="mic")
    Motion.objects.create(
        organization=org, author=autorin, responsible=autorin, title="Redeentwurf Haushalt", document_type=typ
    )
    ohne_typ = Motion.objects.create(organization=org, author=autorin, title="Alte Anfrage", motion_type="inquiry")

    html = client_for(autorin.user).get(_url("documents", org)).content.decode()
    tabelle = html[html.index('data-testid="dokumente-tabelle"') : html.index('data-testid="dokumente-kacheln"')]

    assert '<i data-lucide="mic" class="absolute left-0 top-0.5 w-4 h-4' in tabelle
    # Ohne eigenen Typ ein Symbol, das der Symbolsatz kennt (die früheren Namen gibt es dort nicht mehr)
    assert ohne_typ.get_type_icon() == "circle-question-mark" and 'data-lucide="circle-question-mark"' in tabelle
    assert f'aria-hidden="true">{autorin.user.get_initials()}</span>{autorin.user.get_display_name()}</span>' in tabelle
    assert ">heute</time>" in tabelle


def test_leere_liste_und_filter_ohne_treffer(org: Any, autorin: Any, client_for: Any) -> None:
    client = client_for(autorin.user)
    assert "Noch keine Dokumente." in client.get(_url("documents", org)).content.decode()
    assert "Keine Dokumente für diese Auswahl." in client.get(_url("documents", org), {"q": "nichts"}).content.decode()


# ---------------------------------------------------------------------------
# Bausteine statt Hand-Markup
# ---------------------------------------------------------------------------


def _quelle(name: str) -> str:
    return (VORLAGEN / name).read_text(encoding="utf-8")


def test_neue_vorlagen_ohne_kartenrahmen_ueberlagerung_und_style() -> None:
    for datei in sorted(VORLAGEN.glob("*.html")):
        text = datei.read_text(encoding="utf-8")
        assert "rounded-xl border" not in text and "shadow-xs" not in text, datei.name
        assert "fixed inset-0" not in text, datei.name  # Dialoge über c-ui.alpine-modal
        assert ' style="' not in text, datei.name
        assert "uppercase" not in text, datei.name
        assert len(text.splitlines()) <= 300, datei.name


def test_seiten_nutzen_die_gemeinsamen_bausteine() -> None:
    for seite in ("liste.html", "neu.html", "import.html", "papierkorb.html", "freigaben.html", "einreichen.html"):
        text = _quelle(seite)
        assert "<c-rahmen.kopfband" in text and "dicht" in text, seite
    assert "<c-ui.alpine-modal" in _quelle("_ordner_dialog.html")
    assert "<c-liste.seiten" in _quelle("liste.html") and "<c-liste.seiten" in _quelle("papierkorb.html")
    # Ablagefläche über den gemeinsamen Baustein, gesteuert von documentImport (Ziehen, Ref, Dateiliste)
    assert '<c-form.datei name="import_files"' in _quelle("import.html") and 'type="file"' not in _quelle("import.html")
    for formular in ("neu.html", "_einreichen_formular.html", "_einreichen_email.html"):
        text = _quelle(formular)
        assert "<c-form.field" in text and '<input type="text"' not in text, formular
        assert "<textarea" not in text, formular
