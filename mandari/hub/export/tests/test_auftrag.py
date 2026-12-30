# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auftrag des Gesamtexports (Issue #1795): einer je Mandant, verschlüsselt abgelegt, nie Klartext auf der Platte, nach
der Frist gelöscht; dazu OpenPGP mit GnuPG.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from apps.common.dateiverschluesselung import MAGIE
from apps.common.tests.factories import MembershipFactory, OrganizationFactory
from apps.session.models import SessionGesamtexport, SessionPaper, SessionTenant
from apps.work.faction.models import FactionAuditLog
from apps.work.motions.models import Motion
from apps.work.organization.models import Gesamtexport
from hub.export import auftrag as auftraege
from hub.export import openpgp
from hub.export.modell import Exportauftrag
from hub.export.schedules import gesamtexporte_aufraeumen

#: Fabriken ohne Typangaben
neue_mitgliedschaft: Any = MembershipFactory
neue_organisation: Any = OrganizationFactory
pytestmark = pytest.mark.django_db
Status = Exportauftrag.Status
MARKE = "Unverwechselbarer Antragstitel"


@pytest.fixture(autouse=True)
def _ablage(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def organisation() -> Any:
    organisation = neue_organisation(name="Fraktion Süd", slug="sued")
    Motion.objects.create(
        organization=organisation,
        author=neue_mitgliedschaft(organization=organisation),
        title=MARKE,
        visibility="organization",
    )
    return organisation


def _anlegen(organisation: Any, **angaben: Any) -> Any:
    return auftraege.anlegen(Gesamtexport, organisation, **angaben)


def _paket(export: Any) -> bytes:
    antwort = auftraege.ausliefern(export)
    return b"".join(antwort.streaming_content)  # type: ignore[arg-type]


def test_geloeschte_organisation_nimmt_das_paket_mit(
    organisation: Any, django_capture_on_commit_callbacks: Any
) -> None:
    export = _anlegen(organisation)
    auftraege.erzeugen(export)
    pfad = Path(export.file.path)
    assert pfad.is_file()
    with django_capture_on_commit_callbacks(execute=True):
        organisation.delete()
    assert not pfad.exists()


def test_erzeugen_ablegen_ausliefern(organisation: Any) -> None:
    export = _anlegen(organisation)
    assert auftraege.erzeugen(export) is True
    assert (export.status, export.progress) == (Status.FERTIG, 100)
    assert export.abrufbar
    assert export.expires_at - export.completed_at == pytest.approx(timedelta(days=7), abs=timedelta(seconds=5))
    daten = _paket(export)
    assert len(daten) == export.size
    assert hashlib.sha256(daten).hexdigest() == export.sha256
    with zipfile.ZipFile(io.BytesIO(daten)) as archiv:
        assert any(MARKE.encode() in archiv.read(name) for name in archiv.namelist())
    export.refresh_from_db()
    assert export.downloads == 1
    assert export.downloaded_at is not None
    assert export.records > 0
    assert export.errors == 0
    antwort = auftraege.ausliefern(export)
    assert antwort["Content-Disposition"].startswith('attachment; filename="mandari-export-fraktion-sud-')
    assert antwort["Cache-Control"] == "private, no-store"
    # Ein zweiter Lauf desselben Auftrags ändert nichts
    assert auftraege.erzeugen(export) is False


def test_nie_klartext_auf_der_platte(organisation: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Alles, was der Export schreibt (Zwischendatei und Ablage), ist verschlüsselt, auch die Namen im Archiv."""
    geschrieben: list[bytes] = []
    echt = tempfile.SpooledTemporaryFile

    class Mitschrift:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._datei: Any = echt(*args, **kwargs)

        def write(self, daten: bytes) -> int:
            geschrieben.append(bytes(daten))
            return int(self._datei.write(daten))

        def __getattr__(self, name: str) -> Any:
            return getattr(self._datei, name)

        def __iter__(self) -> Any:
            return iter(self._datei)

    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", Mitschrift)
    monkeypatch.setattr("hub.export.zipstrom.KOMPRIMIERT", frozenset({"json", "html", "txt", "zip"}))
    export = _anlegen(organisation)
    auftraege.erzeugen(export)
    abgelegt = [pfad.read_bytes() for pfad in Path(tmp_path).rglob("*") if pfad.is_file()]
    assert len(abgelegt) == 1
    assert abgelegt[0].startswith(MAGIE)
    alles = b"".join(geschrieben) + abgelegt[0]
    assert geschrieben
    for klartext in (MARKE.encode(), b"Motion.json", b"bagit.txt", b"PK\x03\x04"):
        assert klartext not in alles
    # Gegenprobe: Unkomprimiert steht all das im Paket
    paket = _paket(export)
    assert all(klartext in paket for klartext in (MARKE.encode(), b"Motion.json", b"bagit.txt", b"PK\x03\x04"))


def test_nur_einer_je_mandant(organisation: Any) -> None:
    export = _anlegen(organisation)
    with pytest.raises(auftraege.ExportLaeuftError):
        _anlegen(organisation)
    # Andere Organisationen stört das nicht
    _anlegen(neue_organisation())
    # Mit derselben Kennung (Kundenportal) ist der Aufruf wiederholbar
    assert _anlegen(organisation, id=export.pk).pk == export.pk
    with pytest.raises(auftraege.ExportLaeuftError):
        _anlegen(neue_organisation(), id=export.pk)
    auftraege.erzeugen(export)
    assert _anlegen(organisation, id=uuid.uuid4()).pk != export.pk


def test_abgebrochener_export_sperrt_nicht(organisation: Any) -> None:
    export = _anlegen(organisation)
    Gesamtexport.objects.filter(pk=export.pk).update(
        status=Status.LAEUFT, started_at=timezone.now() - auftraege.VERALTET - timedelta(minutes=1)
    )
    _anlegen(organisation)
    export.refresh_from_db()
    assert export.status == Status.FEHLGESCHLAGEN


def test_zwei_laeufe_zugleich(organisation: Any) -> None:
    export = _anlegen(organisation)
    Gesamtexport.objects.filter(pk=export.pk).update(status=Status.LAEUFT, started_at=timezone.now())
    with pytest.raises(auftraege.ExportBesetztError):
        auftraege.erzeugen(export)
    # Der nächste Versuch desselben Auftrags übernimmt
    assert auftraege.erzeugen(export, versuch=2) is True


def test_nach_der_frist_geloescht(organisation: Any, tmp_path: Any, django_capture_on_commit_callbacks: Any) -> None:
    export = _anlegen(organisation)
    auftraege.erzeugen(export)
    with django_capture_on_commit_callbacks(execute=True):
        assert gesamtexporte_aufraeumen.call() == 0
    Gesamtexport.objects.filter(pk=export.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
    export.refresh_from_db()
    assert not export.abrufbar
    with django_capture_on_commit_callbacks(execute=True):
        assert gesamtexporte_aufraeumen.call() == 1
    export.refresh_from_db()
    assert (export.status, str(export.file), export.file_schluessel) == (Status.ABGELAUFEN, "", None)
    assert not [pfad for pfad in Path(tmp_path).rglob("*") if pfad.is_file()]


def test_waehrend_des_laufs_geloescht_laesst_nichts_zurueck(
    organisation: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    export = _anlegen(organisation)
    monkeypatch.setattr(
        Gesamtexport,
        "melden",
        lambda self: Gesamtexport.objects.filter(pk=self.pk, progress__gte=95).update(status=Status.GELOESCHT),
    )
    assert auftraege.erzeugen(export) is False
    assert not [pfad for pfad in Path(tmp_path).rglob("*") if pfad.is_file()]


def test_scheitern_nach_dem_letzten_versuch(organisation: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    export = _anlegen(organisation)

    def kaputt(self: Any) -> Any:
        raise RuntimeError("kaputt")

    monkeypatch.setattr("hub.export.lauf.Lauf.paketdaten", kaputt)
    with pytest.raises(RuntimeError):
        auftraege.erzeugen(export)
    auftraege.gescheitert(export)
    assert export.status == Status.FEHLGESCHLAGEN
    _anlegen(organisation)


def test_session_mandant() -> None:
    mandant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    SessionPaper.objects.create(tenant=mandant, name=MARKE)
    export: Any = auftraege.anlegen(SessionGesamtexport, mandant, includes_audit_log=False)
    auftraege.erzeugen(export)
    with zipfile.ZipFile(io.BytesIO(_paket(export))) as archiv:
        namen = {name.split("/", 1)[1] for name in archiv.namelist()}
    assert "data/session/SessionPaper.json" in namen
    assert "data/session/SessionAuditLog.json" not in namen


def test_eintraege_im_pruefprotokoll(organisation: Any) -> None:
    export = _anlegen(organisation)
    auftraege.erzeugen(export)
    _paket(export)
    eintraege = FactionAuditLog.objects.filter(organization=organisation, object_id=export.pk).order_by("created_at")
    assert [eintrag.action for eintrag in eintraege] == ["full_export", "full_export_download"]


# --- OpenPGP -------------------------------------------------------------------------------------------------------


@pytest.fixture
def gpg() -> Iterator[Any]:
    """Frisches Schlüsselpaar in einem eigenen Schlüsselbund."""
    programm = shutil.which("gpg")
    if programm is None:
        pytest.skip("GnuPG ist nicht installiert")
    # Kurzer Pfad: Der Socket des Agenten liegt darin und darf höchstens 108 Zeichen lang sein
    heim = tempfile.mkdtemp(prefix="gpg-")
    ort = heim if os.name == "posix" else "/" + heim.replace(":", "").replace("\\", "/")

    def rufen(*angaben: str, eingabe: bytes = b"") -> bytes:
        befehl = [programm, "--homedir", ort, "--batch", "--no-tty", "--quiet", "--passphrase", ""]
        befehl += ["--pinentry-mode", "loopback", *angaben]
        return subprocess.run(befehl, input=eingabe, capture_output=True, check=True, timeout=120).stdout  # noqa: S603

    try:
        rufen("--quick-generate-key", "Archiv <archiv@example.org>", "rsa2048", "default", "1y")
        rufen(
            "--quick-add-key",
            rufen("--with-colons", "--list-keys").decode().split("fpr:::::::::")[1][:40],
            "rsa2048",
            "encr",
            "1y",
        )
    except subprocess.CalledProcessError as fehler:
        pytest.skip(f"GnuPG legt hier keinen Schlüssel an: {fehler.stderr.decode(errors='replace')[:200]}")
    yield rufen
    if agent := shutil.which("gpgconf"):
        subprocess.run([agent, "--homedir", ort, "--kill", "all"], check=False, timeout=60)  # noqa: S603
    shutil.rmtree(heim, ignore_errors=True)


def test_openpgp_paket_oeffnet_nur_der_schluessel(organisation: Any, gpg: Any) -> None:
    schluessel = gpg("--armor", "--export", "archiv@example.org").decode()
    export = _anlegen(organisation, schluessel=schluessel)
    assert len(export.openpgp_fingerprint) == 40
    auftraege.erzeugen(export)
    paket = _paket(export)
    assert not paket.startswith(b"PK")
    with zipfile.ZipFile(io.BytesIO(gpg("--decrypt", eingabe=paket))) as archiv:
        assert archiv.testzip() is None
        assert any(MARKE.encode() in archiv.read(name) for name in archiv.namelist())
    assert auftraege.dateiname(export).endswith(".zip.gpg")


def test_openpgp_schluessel_pruefen(gpg: Any) -> None:
    schluessel = gpg("--armor", "--export", "archiv@example.org").decode()
    geprueft = openpgp.pruefen(schluessel)
    assert geprueft.inhaber == "Archiv <archiv@example.org>"
    for falsch, meldung in (
        ("Hallo", "kein öffentlicher OpenPGP-Schlüssel"),
        (gpg("--armor", "--export-secret-keys", "archiv@example.org").decode(), "privater Schlüssel"),
        ("x" * (openpgp.SCHLUESSEL_MAX + 1), "zu groß"),
    ):
        with pytest.raises(openpgp.OpenPGPError, match=meldung):
            openpgp.pruefen(falsch)
