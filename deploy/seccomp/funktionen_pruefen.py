# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Läuft die Anwendung mit nur lesbarem Dateisystem und dem Profil der Systemaufrufe (#2076)?

Läuft im Container, ohne Datenbank und Netz, über die Standardeingabe:

    docker exec -i mandari python - < deploy/seccomp/funktionen_pruefen.py

``deploy/scripts/images_pruefen.sh`` nutzt es für die gebauten Images, ``installation_rauchtest.sh`` für den laufenden
Stack. Jede Zeile ist eine Funktion, die Unterprozesse, Bibliotheken in C oder Zwischendateien braucht. Exit 1, sobald
eine scheitert.
"""

from __future__ import annotations

import ctypes
import io
import mmap
import multiprocessing
import os
import platform
import subprocess
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, "/app")

import django

django.setup()

HTML = "<html><body><h1>Niederschrift</h1><p>Der Rat beschließt die Änderung einstimmig.</p></body></html>"


def dateisystem_nur_lesbar() -> None:
    for ordner in ("/app", "/usr/local/lib", "/home"):
        try:
            Path(ordner, "fremd.py").write_text("x", encoding="utf-8")
        except OSError:
            continue
        raise AssertionError(f"{ordner} ist beschreibbar")
    with tempfile.NamedTemporaryFile() as datei:
        datei.write(b"x" * 1024)


def kein_programm_aus_tmp() -> None:
    datei = Path("/tmp/fremd.sh")  # noqa: S108
    datei.write_text("#!/bin/sh\necho gestartet\n", encoding="utf-8")
    datei.chmod(0o755)
    try:
        subprocess.run([str(datei)], check=True, capture_output=True)  # noqa: S603
    except PermissionError:
        pass
    else:
        raise AssertionError("Skript aus /tmp gestartet")
    # Eine Bibliothek lädt der Linker mit PROT_EXEC in den Speicher: ebenfalls gesperrt
    with datei.open("rb") as handle:
        try:
            mmap.mmap(handle.fileno(), 0, flags=mmap.MAP_PRIVATE, prot=mmap.PROT_READ | mmap.PROT_EXEC).close()
        except PermissionError:
            pass
        else:
            raise AssertionError("Datei aus /tmp ausführbar in den Speicher geladen")
    datei.unlink()


def gesperrte_systemaufrufe() -> None:
    """``ptrace`` und ``memfd_create`` antworten mit EPERM (1); ohne eigenes Profil gelängen sie."""
    status = Path("/proc/self/status").read_text(encoding="utf-8")
    assert "Seccomp:\t2" in status, "kein Filter aktiv"
    assert "CapEff:\t0000000000000000" in status and "CapBnd:\t0000000000000000" in status, "Rechte des Kernels übrig"
    nummern = {"x86_64": {"ptrace": 101, "memfd_create": 319}, "aarch64": {"ptrace": 117, "memfd_create": 279}}
    libc = ctypes.CDLL(None, use_errno=True)
    for name, nummer in nummern[platform.machine()].items():
        ctypes.set_errno(0)
        assert libc.syscall(nummer, 0, 0, 0, 0) == -1 and ctypes.get_errno() == 1, f"{name} ist erlaubt"


def threads_und_prozesse() -> None:
    thread = threading.Thread(target=lambda: None)
    thread.start()
    thread.join()
    # Über die Standardeingabe gestartet gibt es keine Datei, die der neue Prozess noch einmal laden könnte
    if getattr(sys.modules["__main__"], "__file__", None) == "<stdin>":
        del sys.modules["__main__"].__file__
    for art in ("spawn", "forkserver"):
        prozess = multiprocessing.get_context(art).Process(target=os.getpid)
        prozess.start()
        prozess.join(60)
        assert prozess.exitcode == 0, f"{art}: {prozess.exitcode}"


def pdf_und_texterkennung() -> None:
    from mandari_dokumente.ocr import ocr_pdf
    from mandari_dokumente.texterkennung import extract_text
    from PIL import Image, ImageDraw, ImageFont

    from apps.common.pdf import html_to_pdf

    pdf = html_to_pdf(HTML)
    assert pdf.startswith(b"%PDF")
    assert "Niederschrift" in extract_text(pdf, "application/pdf", "niederschrift.pdf").text
    seite = Image.new("RGB", (1240, 600), "white")
    ImageDraw.Draw(seite).text((80, 200), "Beschluss des Rates", fill="black", font=ImageFont.load_default(90))
    with tempfile.TemporaryDirectory() as ordner:
        scan = Path(ordner) / "scan.pdf"
        seite.save(scan, "PDF", resolution=150)
        text = ocr_pdf(scan, page_count=1).text
    assert "Beschluss" in text, f"Texterkennung: {text!r}"


def word_und_opendocument() -> None:
    from apps.common.dokumentformate.docx import docx_schreiben
    from apps.common.dokumentformate.modell import lesen
    from apps.common.dokumentformate.odt import odt_schreiben
    from apps.common.schriften import SCHRIFTEN

    raender = {"top": 25.0, "right": 20.0, "bottom": 20.0, "left": 25.0}
    for schreiben in (docx_schreiben, odt_schreiben):
        assert schreiben(lesen(HTML), schrift=SCHRIFTEN[0], groesse=11.0, raender=raender).startswith(b"PK")


def verschluesselung() -> None:
    from hub.export import openpgp

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as heim:
        gpg = ["gpg", "--homedir", heim, "--batch", "--quiet", "--passphrase", "", "--pinentry-mode", "loopback"]
        subprocess.run([*gpg, "--quick-generate-key", "Probe", "future-default"], check=True, capture_output=True)  # noqa: S603
        oeffentlich = subprocess.run([*gpg, "--armor", "--export"], check=True, capture_output=True).stdout.decode()  # noqa: S603
        assert openpgp.pruefen(oeffentlich).fingerabdruck
        assert b"".join(openpgp.verschluesseln([b"Inhalt"], oeffentlich))
        subprocess.run(["gpgconf", "--homedir", heim, "--kill", "all"], check=False, capture_output=True)  # noqa: S603, S607
    subprocess.run(["xmlsec1", "--version"], check=True, capture_output=True)  # noqa: S607


def bilder() -> None:
    from PIL import Image

    for art in ("PNG", "JPEG", "WEBP"):
        puffer = io.BytesIO()
        Image.new("RGB", (64, 64), "red").save(puffer, art)
        Image.open(io.BytesIO(puffer.getvalue())).load()


PRUEFUNGEN: tuple[Callable[[], None], ...] = (
    dateisystem_nur_lesbar,
    kein_programm_aus_tmp,
    gesperrte_systemaufrufe,
    threads_und_prozesse,
    pdf_und_texterkennung,
    word_und_opendocument,
    verschluesselung,
    bilder,
)


def main() -> int:
    fehler = 0
    for pruefung in PRUEFUNGEN:
        try:
            pruefung()
        except Exception as ausnahme:  # noqa: BLE001 – jede Prüfung soll laufen, auch nach einem Fehler
            fehler += 1
            print(f"  FEHLER {pruefung.__name__}: {type(ausnahme).__name__}: {ausnahme}")
            traceback.print_exc()
            if isinstance(ausnahme, subprocess.CalledProcessError):
                print((ausnahme.stderr or b"").decode("utf-8", "replace")[:2000])
        else:
            print(f"  OK     {pruefung.__name__}")
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
