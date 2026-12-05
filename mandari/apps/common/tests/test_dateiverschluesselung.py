# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verschlüsselte Dateien einer Organisation (Issue #1695, Schritt 3): Umschlag je Datei.

Im Speicher liegt nur Geheimtext, die Anwendung liest Klartext (auch Altbestand), der Bestand lässt sich hin und zurück
umstellen, und der Schlüsselwechsel lässt die Dateien lesbar, ohne sie neu zu schreiben.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, cast

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from apps.common import dateiverschluesselung
from apps.common.dateiverschluesselung import MAGIE, MAGIE_V1
from apps.common.feldverschluesselung import cache_leeren
from apps.common.key_rotation import KeyRotation
from apps.common.tests import factories
from apps.work.files import attachment_response
from apps.work.tasks.models import Task, TaskAttachment

pytestmark = pytest.mark.django_db

fabrik: Any = factories
INHALT = b"%PDF-1.7 geheimer Inhalt der Anlage"


@pytest.fixture(autouse=True)
def _speicher(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def anhang() -> TaskAttachment:
    org = fabrik.OrganizationFactory()
    aufgabe = Task.objects.create(organization=org, title="Haushalt")
    return TaskAttachment.objects.create(
        task=aufgabe,
        file=SimpleUploadedFile("anlage.pdf", INHALT, content_type="application/pdf"),
        filename="anlage.pdf",
        mime_type="application/pdf",
        file_size=len(INHALT),
    )


def _roh(anhang: TaskAttachment) -> bytes:
    with anhang.file.storage.open(str(anhang.file.name), "rb") as datei:
        return bytes(datei.read())


def test_im_speicher_liegt_nur_geheimtext(anhang: TaskAttachment) -> None:
    geladen = TaskAttachment.objects.get(pk=anhang.pk)
    roh = _roh(geladen)
    assert roh.startswith(MAGIE)
    assert b"geheimer" not in roh
    assert geladen.file_schluessel  # eingepackter Datenschlüssel in der Datenbank


def test_lesen_liefert_klartext(anhang: TaskAttachment) -> None:
    geladen = TaskAttachment.objects.get(pk=anhang.pk)
    with geladen.file.open("rb") as datei:
        assert datei.read() == INHALT
    assert TaskAttachment.objects.get(pk=anhang.pk).file.read() == INHALT
    antwort = attachment_response(TaskAttachment.objects.get(pk=anhang.pk).file, "anlage.pdf")
    assert b"".join(cast(Any, antwort).streaming_content) == INHALT


def test_altbestand_im_klartext_bleibt_lesbar(anhang: TaskAttachment) -> None:
    storage = anhang.file.storage
    name = storage.save("tasks/attachments/alt.pdf", ContentFile(INHALT))
    TaskAttachment.objects.filter(pk=anhang.pk).update(file=name, file_schluessel=None)
    assert TaskAttachment.objects.get(pk=anhang.pk).file.read() == INHALT


def test_bestand_hin_und_zurueck(anhang: TaskAttachment) -> None:
    storage = anhang.file.storage
    alt = storage.save("tasks/attachments/alt.pdf", ContentFile(INHALT))
    TaskAttachment.objects.filter(pk=anhang.pk).update(file=alt, file_schluessel=None)

    ausgabe = io.StringIO()
    call_command("dateien_verschluesseln", "--dry-run", "--feld", "work.TaskAttachment.file", stdout=ausgabe)
    assert "1 Klartext" in ausgabe.getvalue() and storage.exists(alt)

    call_command("dateien_verschluesseln", "--feld", "work.TaskAttachment.file", stdout=io.StringIO())
    geladen = TaskAttachment.objects.get(pk=anhang.pk)
    assert geladen.file.name != alt and not storage.exists(alt)
    assert _roh(geladen).startswith(MAGIE)
    assert geladen.file.read() == INHALT

    with pytest.raises(CommandError):
        call_command("dateien_verschluesseln", "--rueckwaerts", stdout=io.StringIO())
    with override_settings(FELDVERSCHLUESSELUNG=False):
        call_command(
            "dateien_verschluesseln", "--rueckwaerts", "--feld", "work.TaskAttachment.file", stdout=io.StringIO()
        )
    zurueck = TaskAttachment.objects.get(pk=anhang.pk)
    assert _roh(zurueck) == INHALT and not zurueck.file_schluessel
    assert zurueck.file.read() == INHALT


def test_rueckweg_der_migration_erst_ohne_datenschluessel(anhang: TaskAttachment) -> None:
    """Zurück löschte die Spalten mit den Datenschlüsseln; die Dateien im Speicher wären nicht mehr lesbar."""
    from django.apps import apps as django_apps
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader

    migrationen = MigrationLoader(connection).disk_migrations
    (name,) = [n for (app, n) in migrationen if app == "work" and n.endswith("_verschluesselte_dateien")]
    sperre: Any = migrationen[("work", name)].operations[-1]

    with pytest.raises(RuntimeError, match=r"TaskAttachment\.file: Dateien noch verschlüsselt"):
        sperre.reverse_code(django_apps, None)
    with override_settings(FELDVERSCHLUESSELUNG=False):
        call_command(
            "dateien_verschluesseln", "--rueckwaerts", "--feld", "work.TaskAttachment.file", stdout=io.StringIO()
        )
    sperre.reverse_code(django_apps, None)


def test_geteilte_datei_wird_nicht_geloescht(anhang: TaskAttachment) -> None:
    storage = anhang.file.storage
    alt = storage.save("tasks/attachments/geteilt.pdf", ContentFile(INHALT))
    zweiter = TaskAttachment.objects.create(
        task=anhang.task, file="", filename="b.pdf", mime_type="application/pdf", file_size=len(INHALT)
    )
    TaskAttachment.objects.filter(pk__in=[anhang.pk, zweiter.pk]).update(file=alt, file_schluessel=None)
    call_command("dateien_verschluesseln", "--feld", "work.TaskAttachment.file", stdout=io.StringIO())
    assert not storage.exists(alt)  # gelöscht erst mit dem letzten Verweis, nicht beim ersten
    for pk in (anhang.pk, zweiter.pk):
        assert TaskAttachment.objects.get(pk=pk).file.read() == INHALT


def test_schluesselwechsel_laesst_dateien_lesbar(anhang: TaskAttachment) -> None:
    roh_vorher = _roh(TaskAttachment.objects.get(pk=anhang.pk))
    KeyRotation().run()
    cache_leeren()
    KeyRotation().run(finalize=True)
    cache_leeren()
    geladen = TaskAttachment.objects.get(pk=anhang.pk)
    assert _roh(geladen) == roh_vorher  # die Datei selbst bleibt
    assert geladen.file.read() == INHALT


def test_ersetzte_klartextdatei_wird_nicht_ausgeliefert(anhang: TaskAttachment) -> None:
    """Wer im Speicher eine verschlüsselte Datei durch Klartext ersetzt, bekommt keine Auslieferung (404)."""
    from django.http import Http404

    geladen = TaskAttachment.objects.get(pk=anhang.pk)
    pfad = Path(geladen.file.storage.path(str(geladen.file.name)))
    pfad.write_bytes(b"%PDF manipuliert")
    with pytest.raises(Http404):
        attachment_response(TaskAttachment.objects.get(pk=anhang.pk).file, "anlage.pdf")
    ausgabe = io.StringIO()
    with pytest.raises(CommandError):
        call_command("dateien_verschluesseln", "--feld", "work.TaskAttachment.file", stdout=ausgabe)
    assert "Fehler" in ausgabe.getvalue()


# --- Format in Abschnitten ---------------------------------------------------------------------------------------

FELD = "work.TaskAttachment.file"
SCHLUESSEL = bytes(range(32))


@pytest.fixture
def kleine_abschnitte(monkeypatch: pytest.MonkeyPatch) -> int:
    """16 Byte je Abschnitt: Grenzen, Sprünge und Manipulationen mit kleinen Inhalten."""
    monkeypatch.setattr(dateiverschluesselung, "ABSCHNITT", 16)
    return 16


def _lesen(daten: bytes) -> Any:
    return dateiverschluesselung.entschluesselt_lesen(io.BytesIO(daten), SCHLUESSEL, FELD)


@pytest.mark.parametrize("laenge", [0, 1, 15, 16, 17, 32, 47, 100])
def test_abschnitte_lesen_auch_mit_spruengen(kleine_abschnitte: int, laenge: int) -> None:
    klartext = bytes(range(256))[:laenge]
    geheim = dateiverschluesselung.inhalt_verschluesseln(SCHLUESSEL, FELD, klartext)
    # Ganz kurze Inhalte kommen im Geheimtext auch zufällig vor (Kopf, Nonce); geprüft wird ab 8 Byte
    assert geheim.startswith(MAGIE) and (laenge < 8 or klartext not in geheim)
    with _lesen(geheim) as datei:
        assert datei.size == laenge and datei.read() == klartext
        for versatz in (0, 5, 16, 31, laenge):
            datei.seek(versatz)
            assert datei.read(10) == klartext[versatz : versatz + 10]
        datei.seek(0, io.SEEK_END)
        assert datei.tell() == laenge


def test_abschnitte_bemerken_manipulation(kleine_abschnitte: int) -> None:
    """Abgeschnitten, angehängt, vertauscht oder verändert: Lesen scheitert, statt falschen Inhalt zu liefern."""
    from apps.common.dateiverschluesselung import DateiNichtLesbarError

    klartext = b"A" * 16 + b"B" * 16 + b"C" * 5
    geheim = dateiverschluesselung.inhalt_verschluesseln(SCHLUESSEL, FELD, klartext)
    kopf, voll = len(MAGIE) + 4, 16 + 28
    erster, zweiter = geheim[kopf : kopf + voll], geheim[kopf + voll : kopf + 2 * voll]
    varianten = {
        "letzter Abschnitt fehlt": geheim[: kopf + 2 * voll],
        "an der Grenze abgeschnitten, leerer Rest angehängt": geheim[: kopf + 2 * voll] + bytes(28),
        "nur der Kopf und ein leerer Rest": geheim[:kopf] + bytes(28),
        "Ende abgeschnitten": geheim[:-3],
        "Abschnitt angehängt": geheim + erster,
        "vertauscht": geheim[:kopf] + zweiter + erster + geheim[kopf + 2 * voll :],
        "verändert": geheim[:-1] + bytes([geheim[-1] ^ 1]),
        "anderes Feld": dateiverschluesselung.inhalt_verschluesseln(SCHLUESSEL, "work.MotionDocument.file", klartext),
    }
    durchgegangen = []
    for fall, daten in varianten.items():
        try:
            with _lesen(daten) as datei:  # Öffnen oder Lesen scheitert
                datei.read()
        except DateiNichtLesbarError:
            continue
        durchgegangen.append(fall)
    assert not durchgegangen, f"Nicht bemerkt: {durchgegangen}"


def test_erstes_format_bleibt_lesbar(anhang: TaskAttachment) -> None:
    """Dateien aus dem ersten Format (ein Block) liest die Anwendung weiter."""
    from apps.common.encryption import aes_seal

    geladen = TaskAttachment.objects.get(pk=anhang.pk)
    feld = cast(Any, TaskAttachment._meta.get_field("file"))
    datenschluessel = bytes(32)
    alt = MAGIE_V1 + aes_seal(datenschluessel, INHALT, f"mandari-datei-v1|{feld.feldname}".encode())
    pfad = Path(geladen.file.storage.path(str(geladen.file.name)))
    pfad.write_bytes(alt)
    TaskAttachment.objects.filter(pk=anhang.pk).update(file_schluessel=feld.einpacken(geladen, datenschluessel))
    assert TaskAttachment.objects.get(pk=anhang.pk).file.read() == INHALT
