# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dateien in Session verschlüsselt (Issue #1695, Entscheidung 4): Verschlüsselt wird der Inhalt (``SessionFileBlob``),
Anlagen und Fassungen lesen über ihn; Sitzungsmappen und vorab hochgeladene Anlagen der Einreichung haben eigene
verschlüsselte Dateien.

Geprüft wird: Im Speicher liegt nirgends Klartext (auch nicht im Dateinamen), jede Auslieferung liefert Klartext
(Download, OParl, Fassungen, Mappe als PDF und ZIP), Deduplizierung über den Klartext, der Bestand lässt sich hin und
zurück umstellen (samt Anlagen aus der Zeit vor der Versionierung), und die Migration geht erst ohne Datenschlüssel
zurück.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from apps.accounts.models import User
from apps.common.dateiverschluesselung import MAGIE, VerschluesselteDatei
from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionAgendaItem,
    SessionFile,
    SessionFileBlob,
    SessionMeeting,
    SessionMeetingPackage,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionSubmissionUpload,
    SessionTenant,
    SessionUser,
)
from apps.session.services import file_version_service
from apps.session.services import meeting_package_service as mappen

pytestmark = pytest.mark.django_db

ALLE_RECHTE = {f.name[4:] for f in SessionRole._meta.get_fields() if f.name.startswith("can_")}
GEHEIM = b"Vertrauliches Gutachten zur Haushaltslage"


# =============================================================================
# Hilfsfunktionen und Testwelt
# =============================================================================


@pytest.fixture
def media(settings: Any, tmp_path: Path) -> Path:
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


@pytest.fixture
def tenant(media: Path) -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt", oparl_public_since=timezone.now())


@pytest.fixture
def vorlage(tenant: SessionTenant) -> SessionPaper:
    # Im Entwurf: Ab der Freigabe lassen sich Anlagen nicht mehr ändern (OParl zeigt sie erst nach _freigeben)
    return SessionPaper.objects.create(tenant=tenant, name="Haushalt 2027", is_public=True)


def _freigeben(vorlage: SessionPaper) -> None:
    """Vorlage freigeben, damit ihre öffentlichen Anlagen über OParl abrufbar sind."""
    SessionPaper.objects.filter(pk=vorlage.pk).update(status="approved")


@pytest.fixture
def sachbearbeitung(tenant: SessionTenant) -> Client:
    rechte = {"view_papers", "create_papers", "edit_papers", "view_non_public_papers", "view_meetings"}
    rolle = SessionRole.objects.create(
        tenant=tenant, name="sachbearbeitung", **{f"can_{recht}": recht in rechte for recht in ALLE_RECHTE}
    )
    konto = cast(User, UserFactory(email="sachbearbeitung@example.org"))  # type: ignore[no-untyped-call]
    SessionUser.objects.create(user=konto, tenant=tenant).roles.add(rolle)
    client = Client()
    client.force_login(konto)
    return client


def _abrufen(client: Client, url: str) -> tuple[int, bytes]:
    antwort = cast(Any, client.get(url))
    if antwort.streaming:
        return antwort.status_code, b"".join(cast(Iterator[bytes], antwort.streaming_content))
    return antwort.status_code, bytes(antwort.content)


def _hochladen(client: Client, tenant: SessionTenant, vorlage: SessionPaper, name: str, daten: bytes) -> SessionFile:
    antwort = client.post(
        f"/session/{tenant.slug}/files/upload/",
        {
            "target_type": "paper",
            "target_id": str(vorlage.pk),
            "is_public": "on",
            "files": SimpleUploadedFile(name, daten),
        },
    )
    assert antwort.status_code == 302
    kennungen = pks_wo(SessionFile.objects.filter(tenant=tenant), "name", lambda wert: wert == name)
    return SessionFile.objects.filter(pk__in=kennungen).latest("created_at")


def _speicher(media: Path) -> dict[str, bytes]:
    """Alle Dateien im Speicher: relativer Name → Inhalt."""
    return {pfad.relative_to(media).as_posix(): pfad.read_bytes() for pfad in media.rglob("*") if pfad.is_file()}


def _roh(feld: Any) -> bytes:
    with feld.storage.open(str(feld.name), "rb") as datei:
        return bytes(datei.read())


def _pdf(text: str) -> bytes:
    puffer = io.BytesIO()
    dokument = canvas.Canvas(puffer)
    dokument.drawString(72, 400, text)
    dokument.showPage()
    dokument.save()
    return puffer.getvalue()


# =============================================================================
# Upload, Download, Deduplizierung
# =============================================================================


def test_upload_liegt_nur_verschluesselt_im_speicher(
    tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client, media: Path
) -> None:
    anlage = _hochladen(sachbearbeitung, tenant, vorlage, "Gutachten Müller.txt", GEHEIM)

    inhalt = SessionFileBlob.objects.get(tenant=tenant)
    assert inhalt.file_schluessel and anlage.file.name == inhalt.file.name
    assert inhalt.sha256 == hashlib.sha256(GEHEIM).hexdigest() and inhalt.size == len(GEHEIM)
    # Nirgends Klartext, auch nicht im Namen: Der Speichername ist zufällig, nur die Endung bleibt
    speicher = _speicher(media)
    assert speicher and all(daten.startswith(MAGIE) and GEHEIM not in daten for daten in speicher.values())
    assert not any("Gutachten" in name or "ller" in name for name in speicher)
    assert str(inhalt.file.name).endswith(".txt")


def test_download_und_oparl_liefern_klartext(
    tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client
) -> None:
    anlage = _hochladen(sachbearbeitung, tenant, vorlage, "gutachten.txt", GEHEIM)
    _freigeben(vorlage)
    assert _abrufen(sachbearbeitung, f"/session/{tenant.slug}/files/{anlage.pk}/download/") == (200, GEHEIM)
    assert _abrufen(Client(), f"/session/{tenant.slug}/api/oparl/file/{anlage.pk}/download/") == (200, GEHEIM)

    geladen = SessionFile.objects.get(pk=anlage.pk)
    assert geladen.file.size == len(GEHEIM)
    with geladen.file.open("rb") as datei:
        assert datei.read() == GEHEIM


def test_unlesbare_datei_ist_404(tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client) -> None:
    anlage = _hochladen(sachbearbeitung, tenant, vorlage, "gutachten.txt", GEHEIM)
    _freigeben(vorlage)
    inhalt = SessionFileBlob.objects.get(tenant=tenant)
    # Im Speicher durch Klartext ersetzt: Der Datenschlüssel passt nicht mehr, ausgeliefert wird nichts
    speicher = inhalt.file.storage
    speicher.delete(str(inhalt.file.name))
    speicher.save(str(inhalt.file.name), ContentFile(b"untergeschoben"))
    assert _abrufen(sachbearbeitung, f"/session/{tenant.slug}/files/{anlage.pk}/download/")[0] == 404
    assert _abrufen(Client(), f"/session/{tenant.slug}/api/oparl/file/{anlage.pk}/download/")[0] == 404


def test_gleicher_inhalt_liegt_einmal_im_speicher(
    tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client, media: Path
) -> None:
    erste = _hochladen(sachbearbeitung, tenant, vorlage, "a.txt", GEHEIM)
    zweite = _hochladen(sachbearbeitung, tenant, vorlage, "b.txt", GEHEIM)
    assert SessionFileBlob.objects.filter(tenant=tenant).count() == 1
    assert erste.file.name == zweite.file.name and len(_speicher(media)) == 1


def test_direkt_gespeicherte_anlage_geht_ueber_den_inhalt(tenant: SessionTenant, vorlage: SessionPaper) -> None:
    """``SessionFile(file=…)`` und ``file.save()`` (Protokoll-PDF, Antragsfassung, Lastdaten) legen den Inhalt ab."""
    anlage = SessionFile.objects.create(
        tenant=tenant, paper=vorlage, name="Protokoll.txt", file=SimpleUploadedFile("protokoll.txt", GEHEIM)
    )
    inhalt = SessionFileBlob.objects.get(tenant=tenant)
    assert anlage.file.name == inhalt.file.name and _roh(inhalt.file).startswith(MAGIE)
    assert SessionFile.objects.get(pk=anlage.pk).file.read() == GEHEIM

    zweite = SessionFile(tenant=tenant, paper=vorlage, name="Kopie.txt")
    zweite.file.save("kopie.txt", ContentFile(GEHEIM))
    assert zweite.file.name == anlage.file.name and SessionFileBlob.objects.filter(tenant=tenant).count() == 1

    fassung = file_version_service.ensure_current_version(SessionFile.objects.get(pk=anlage.pk))
    assert fassung is not None and fassung.blob_id == inhalt.pk


def test_inhalt_bleibt_solange_eine_anlage_ihn_nennt(
    tenant: SessionTenant,
    vorlage: SessionPaper,
    sachbearbeitung: Client,
    media: Path,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Eine Anlage ohne Fassung (``SessionFile(file=…)``) hält ihren Inhalt samt Datenschlüssel; mit ihr geht er."""
    ohne_fassung = SessionFile.objects.create(
        tenant=tenant, paper=vorlage, name="Niederschrift.txt", file=SimpleUploadedFile("n.txt", GEHEIM)
    )
    mit_fassung = _hochladen(sachbearbeitung, tenant, vorlage, "kopie.txt", GEHEIM)
    assert mit_fassung.file.name == ohne_fassung.file.name

    with django_capture_on_commit_callbacks(execute=True):
        assert sachbearbeitung.post(f"/session/{tenant.slug}/files/{mit_fassung.pk}/delete/").status_code == 302
    assert not SessionFile.objects.filter(pk=mit_fassung.pk).exists()
    assert SessionFileBlob.objects.get(tenant=tenant).file_schluessel, "Inhalt samt Schlüssel weggeräumt"
    assert SessionFile.objects.get(pk=ohne_fassung.pk).file.read() == GEHEIM

    with django_capture_on_commit_callbacks(execute=True):
        assert sachbearbeitung.post(f"/session/{tenant.slug}/files/{ohne_fassung.pk}/delete/").status_code == 302
    assert not SessionFileBlob.objects.filter(tenant=tenant).exists() and _speicher(media) == {}


def test_verschluesselte_datei_ohne_inhalt_wird_nie_als_klartext_ausgeliefert(
    tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client
) -> None:
    anlage = _hochladen(sachbearbeitung, tenant, vorlage, "gutachten.txt", GEHEIM)
    _freigeben(vorlage)
    # Der Inhalt nennt die Datei nicht mehr (Datenschlüssel nicht erreichbar): kein Geheimtext als „Altbestand“
    SessionFileBlob.objects.filter(tenant=tenant).update(file="session/files/anderswo.txt")
    assert _abrufen(sachbearbeitung, f"/session/{tenant.slug}/files/{anlage.pk}/download/")[0] == 404
    assert _abrufen(Client(), f"/session/{tenant.slug}/api/oparl/file/{anlage.pk}/download/")[0] == 404


def test_geheilter_inhalt_nimmt_alle_anlagen_mit(
    tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client
) -> None:
    """Fehlt die Datei eines Inhalts (etwa nach einer Rücksicherung), heilt ein neuer Upload ihn für alle Anlagen."""
    erste = _hochladen(sachbearbeitung, tenant, vorlage, "a.txt", GEHEIM)
    zweite = SessionFile.objects.create(
        tenant=tenant, paper=vorlage, name="b.txt", file=SimpleUploadedFile("b.txt", GEHEIM)
    )
    inhalt = SessionFileBlob.objects.get(tenant=tenant)
    alt = str(inhalt.file.name)
    assert zweite.file.name == alt
    inhalt.file.storage.delete(alt)

    dritte = _hochladen(sachbearbeitung, tenant, vorlage, "c.txt", GEHEIM)
    inhalt.refresh_from_db()
    assert str(inhalt.file.name) != alt and inhalt.file_schluessel
    for anlage in (erste, zweite, dritte):
        assert SessionFile.objects.get(pk=anlage.pk).file.read() == GEHEIM


# =============================================================================
# Fassungen
# =============================================================================


def test_fassungen_ersetzen_und_wiederherstellen(
    tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client
) -> None:
    anlage = _hochladen(sachbearbeitung, tenant, vorlage, "gutachten.txt", b"Fassung eins")
    antwort = sachbearbeitung.post(
        f"/session/{tenant.slug}/files/{anlage.pk}/replace/", {"file": SimpleUploadedFile("g2.txt", b"Fassung zwei")}
    )
    assert antwort.status_code == 302
    basis = f"/session/{tenant.slug}/files/{anlage.pk}"
    assert _abrufen(sachbearbeitung, f"{basis}/download/") == (200, b"Fassung zwei")
    assert _abrufen(sachbearbeitung, f"{basis}/fassungen/1/") == (200, b"Fassung eins")
    assert all(_roh(inhalt.file).startswith(MAGIE) for inhalt in SessionFileBlob.objects.filter(tenant=tenant))

    anlage.refresh_from_db()
    erste = SessionFileBlob.objects.get(tenant=tenant, sha256=hashlib.sha256(b"Fassung eins").hexdigest())
    file_version_service.restore_content(
        anlage, erste, user=None, name="gutachten.txt", mime_type="text/plain", note="zurück"
    )
    assert SessionFile.objects.get(pk=anlage.pk).file.read() == b"Fassung eins"
    handle = file_version_service.open_blob(erste)
    assert handle is not None
    with handle:
        assert handle.read() == b"Fassung eins"


def test_datenschutz_loeschung_entfernt_datei_und_schluessel(
    tenant: SessionTenant,
    vorlage: SessionPaper,
    sachbearbeitung: Client,
    media: Path,
    django_capture_on_commit_callbacks: Any,
) -> None:
    anlage = _hochladen(sachbearbeitung, tenant, vorlage, "gutachten.txt", b"Fassung eins")
    sachbearbeitung.post(
        f"/session/{tenant.slug}/files/{anlage.pk}/replace/", {"file": SimpleUploadedFile("g2.txt", b"Fassung zwei")}
    )
    alt = SessionFileBlob.objects.get(tenant=tenant, sha256=hashlib.sha256(b"Fassung eins").hexdigest())
    name = str(alt.file.name)
    with django_capture_on_commit_callbacks(execute=True):
        file_version_service.purge_content(alt, user=None, reason="Personenbezug")
    alt.refresh_from_db()
    assert not alt.file and alt.file_schluessel is None and name not in _speicher(media)


# =============================================================================
# Sitzungsmappe als PDF und ZIP
# =============================================================================


def test_sitzungsmappe_liegt_verschluesselt_und_wird_entschluesselt_ausgeliefert(
    tenant: SessionTenant, vorlage: SessionPaper
) -> None:
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Hauptausschuss")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant,
        name="Sitzung",
        organization=gremium,
        start=timezone.now() + timedelta(days=3),
        is_public=True,
    )
    SessionAgendaItem.objects.create(meeting=sitzung, number="1", name="Haushalt", order=1, paper=vorlage)
    plan = _pdf("PLANINHALT")
    SessionFile.objects.create(
        tenant=tenant,
        paper=vorlage,
        name="Plan.pdf",
        mime_type="application/pdf",
        file=SimpleUploadedFile("p.pdf", plan),
    )
    _freigeben(vorlage)

    mappe, _ = mappen.request_package(sitzung, SessionMeetingPackage.VARIANT_PUBLIC, None)
    mappen.process_requested()
    mappe.refresh_from_db()
    assert mappe.status == SessionMeetingPackage.STATUS_READY, mappe.error
    assert mappe.pdf_file_schluessel and mappe.zip_file_schluessel
    assert _roh(mappe.pdf_file).startswith(MAGIE) and _roh(mappe.zip_file).startswith(MAGIE)

    # Gelesen über das Feld: das Gesamt-PDF mit der Anlage, das ZIP mit der Anlage im Klartext
    with cast(VerschluesselteDatei, mappe.pdf_file).lesen() as datei:
        assert datei.size == mappe.pdf_size
        text = "".join(seite.extract_text() or "" for seite in PdfReader(datei).pages)
    assert "PLANINHALT" in text
    with cast(VerschluesselteDatei, mappe.zip_file).lesen() as datei, zipfile.ZipFile(datei) as archiv:
        assert plan in [archiv.read(eintrag) for eintrag in archiv.namelist()]

    rechte = {"view_meetings", "view_papers"}
    rolle = SessionRole.objects.create(
        tenant=tenant, name="leser", **{f"can_{recht}": recht in rechte for recht in ALLE_RECHTE}
    )
    konto = cast(User, UserFactory(email="leser@example.org"))  # type: ignore[no-untyped-call]
    SessionUser.objects.create(user=konto, tenant=tenant).roles.add(rolle)
    leser = Client()
    leser.force_login(konto)
    basis = f"/session/{tenant.slug}/meetings/{sitzung.pk}/mappe/{mappe.pk}"
    status, pdf = _abrufen(leser, f"{basis}/pdf/")
    assert status == 200 and pdf.startswith(b"%PDF") and len(pdf) == mappe.pdf_size
    status, paket = _abrufen(leser, f"{basis}/zip/")
    assert status == 200 and zipfile.ZipFile(io.BytesIO(paket)).testzip() is None


# =============================================================================
# Einreichung: vorab hochgeladene Anlagen
# =============================================================================


def test_einreichungs_upload_verschluesselt_und_uebernommen(tenant: SessionTenant, vorlage: SessionPaper) -> None:
    upload = SessionSubmissionUpload(
        tenant=tenant,
        name="Antrag Anlage.pdf",
        mime_type="application/pdf",
        size=len(GEHEIM),
        sha256=hashlib.sha256(GEHEIM).hexdigest(),
        expires_at=timezone.now() + timedelta(days=1),
    )
    upload.file.save("0123abcd.pdf", SimpleUploadedFile("x.pdf", GEHEIM), save=False)
    upload.save()
    geladen = SessionSubmissionUpload.objects.get(pk=upload.pk)
    assert geladen.file_schluessel and _roh(geladen.file).startswith(MAGIE) and GEHEIM not in _roh(geladen.file)
    assert geladen.file.size == len(GEHEIM)

    # Wie beim Einreichen (submission.submit): Der geöffnete Upload wird Anlage, der Inhalt bleibt Klartext-gleich
    anlage = SessionFile(tenant=tenant, paper=vorlage, name="Antrag Anlage.pdf", mime_type="application/pdf")
    with geladen.file.open("rb") as handle:
        file_version_service.attach_upload(anlage, cast(Any, handle), user=None)
    inhalt = SessionFileBlob.objects.get(tenant=tenant)
    assert inhalt.sha256 == geladen.sha256 and inhalt.size == len(GEHEIM)
    assert SessionFile.objects.get(pk=anlage.pk).file.read() == GEHEIM


# =============================================================================
# Bestand umstellen, hin und zurück, und Rückweg der Migration
# =============================================================================


def _altbestand(tenant: SessionTenant, vorlage: SessionPaper) -> tuple[SessionFile, SessionFile, SessionMeetingPackage]:
    """Stand vor der Umstellung: Klartext im Speicher, ohne Datenschlüssel, eine Anlage noch ohne Inhaltseintrag."""
    speicher = SessionFile._meta.get_field("file").storage
    # Anlage aus der Zeit vor der Versionierung: Datei ohne Inhalt
    alt_name = speicher.save("session/files/2025/01/Gutachten Müller.txt", ContentFile(GEHEIM))
    ohne = SessionFile.objects.create(tenant=tenant, paper=vorlage, name="Gutachten Müller.txt")
    SessionFile.objects.filter(pk=ohne.pk).update(file=alt_name, size=len(GEHEIM))
    # Anlage mit Inhalt, beide im Klartext (vor der Migration abgelegt)
    zweiter = speicher.save("session/files/2025/02/plan.txt", ContentFile(b"Plan im Klartext"))
    inhalt = SessionFileBlob.objects.create(
        tenant=tenant, sha256=hashlib.sha256(b"Plan im Klartext").hexdigest(), size=16, file=zweiter
    )
    mit = SessionFile.objects.create(tenant=tenant, paper=vorlage, name="plan.txt")
    SessionFile.objects.filter(pk=mit.pk).update(file=inhalt.file.name, size=16)
    file_version_service.ensure_current_version(SessionFile.objects.get(pk=mit.pk))
    # Sitzungsmappe im Klartext
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    sitzung = SessionMeeting.objects.create(tenant=tenant, name="Rat", organization=gremium, start=timezone.now())
    mappe = SessionMeetingPackage.objects.create(tenant=tenant, meeting=sitzung, variant="public", version=1)
    pdf_name = speicher.save("session/files/mappen/2025/01/sitzungsmappe.pdf", ContentFile(b"%PDF Mappe"))
    SessionMeetingPackage.objects.filter(pk=mappe.pk).update(pdf_file=pdf_name)
    return ohne, mit, mappe


def test_bestand_wird_erfasst_verschluesselt_und_zurueckgestellt(
    tenant: SessionTenant, vorlage: SessionPaper, media: Path
) -> None:
    ohne, mit, mappe = _altbestand(tenant, vorlage)

    ausgabe = io.StringIO()
    call_command("dateien_verschluesseln", "--dry-run", stdout=ausgabe)
    assert "session.SessionFile.file: 1 ohne Eintrag" in ausgabe.getvalue()
    assert "2 Klartext" in ausgabe.getvalue()  # Inhalt der zweiten Anlage und das PDF der Mappe

    call_command("dateien_verschluesseln", stdout=io.StringIO())
    # Die erste Anlage ist erfasst, alle Inhalte verschlüsselt, die Anlagen zeigen auf die neuen Namen
    assert SessionFileBlob.objects.filter(tenant=tenant).count() == 2
    for anlage, erwartet in ((ohne, GEHEIM), (mit, b"Plan im Klartext")):
        geladen = SessionFile.objects.get(pk=anlage.pk)
        inhalt = SessionFileBlob.objects.get(tenant=tenant, file=geladen.file.name)
        assert inhalt.file_schluessel and geladen.file.read() == erwartet
    assert SessionMeetingPackage.objects.get(pk=mappe.pk).pdf_file.read() == b"%PDF Mappe"
    speicher = _speicher(media)
    assert speicher and all(daten.startswith(MAGIE) for daten in speicher.values())
    assert not any("Gutachten" in name for name in speicher)

    with override_settings(FELDVERSCHLUESSELUNG=False):
        call_command("dateien_verschluesseln", "--rueckwaerts", stdout=io.StringIO())
    for anlage, erwartet in ((ohne, GEHEIM), (mit, b"Plan im Klartext")):
        geladen = SessionFile.objects.get(pk=anlage.pk)
        # Rückweg: Klartext im Speicher, ein älterer Programmstand läse die Datei der Anlage direkt
        assert _roh(geladen.file) == erwartet and geladen.file.read() == erwartet
    assert not SessionFileBlob.objects.filter(file_schluessel__isnull=False).exists()


def test_rueckweg_der_migration_erst_ohne_datenschluessel(
    tenant: SessionTenant, vorlage: SessionPaper, sachbearbeitung: Client
) -> None:
    from django.apps import apps as django_apps
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader

    _hochladen(sachbearbeitung, tenant, vorlage, "gutachten.txt", GEHEIM)
    migrationen = MigrationLoader(connection).disk_migrations
    (name,) = [n for (app, n) in migrationen if app == "session" and n.endswith("_verschluesselte_dateien")]
    sperre: Any = migrationen[("session", name)].operations[-1]

    with pytest.raises(RuntimeError, match=r"SessionFileBlob\.file: Dateien noch verschlüsselt"):
        sperre.reverse_code(django_apps, None)
    with override_settings(FELDVERSCHLUESSELUNG=False):
        call_command("dateien_verschluesseln", "--rueckwaerts", stdout=io.StringIO())
    sperre.reverse_code(django_apps, None)
