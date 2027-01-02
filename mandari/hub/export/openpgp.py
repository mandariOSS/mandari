# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Paket zusätzlich für einen öffentlichen OpenPGP-Schlüssel verschlüsseln (Issue #1795), mit GnuPG.

mandari baut dafür keine eigene Kryptografie: Verschlüsselt wird mit dem Programm ``gpg``, als Datenstrom und ohne
Schlüsselbund. Auf der Platte liegt dabei nur der öffentliche Schlüssel. Fehlt das Programm, gibt es die Möglichkeit
in der Oberfläche nicht (``verfuegbar``).
"""

from __future__ import annotations

import queue
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Final, cast

#: Größter angenommener Schlüssel (mit vielen Unterschriften); ein üblicher hat wenige KiB
SCHLUESSEL_MAX: Final = 64 * 1024
_STUECK: Final = 1024 * 1024
_WARTEN: Final = 60


class OpenPGPError(ValueError):
    """Schlüssel nicht brauchbar oder Verschlüsselung fehlgeschlagen; ``meldung`` ist für die Person gedacht."""

    def __init__(self, meldung: str) -> None:
        super().__init__(meldung)
        self.meldung = meldung


@dataclass(frozen=True)
class Schluessel:
    fingerabdruck: str
    inhaber: str


def verfuegbar() -> bool:
    return shutil.which("gpg") is not None


def _befehl(heim: str, *angaben: str) -> list[str]:
    programm = shutil.which("gpg")
    if programm is None:
        raise OpenPGPError("GnuPG ist auf diesem Server nicht installiert.")
    fest = ["--homedir", heim, "--no-options", "--batch", "--no-tty", "--quiet", "--no-autostart"]
    return [programm, *fest, *angaben]


def pruefen(text: str) -> Schluessel:
    """Öffentlichen Schlüssel lesen: genau einer, gültig, zum Verschlüsseln geeignet."""
    if "PRIVATE KEY" in text:
        raise OpenPGPError("Das ist ein privater Schlüssel. Bitte nur den öffentlichen Schlüssel angeben.")
    daten = text.strip().encode("utf-8")
    if len(daten) > SCHLUESSEL_MAX:
        raise OpenPGPError("Der Schlüssel ist zu groß.")
    with tempfile.TemporaryDirectory(prefix="mandari-gpg-", ignore_cleanup_errors=True) as heim:
        ergebnis = subprocess.run(  # noqa: S603
            _befehl(heim, "--with-colons", "--show-keys"),
            input=daten,
            capture_output=True,
            timeout=_WARTEN,
            check=False,
        )
    zeilen = [zeile.split(":") for zeile in ergebnis.stdout.decode("utf-8", "replace").splitlines()]
    haupt = [zeile for zeile in zeilen if zeile[0] == "pub"]
    if ergebnis.returncode != 0 or not haupt:
        raise OpenPGPError("Das ist kein öffentlicher OpenPGP-Schlüssel. Bitte den ganzen Schlüsselblock einfügen.")
    if len(haupt) > 1:
        raise OpenPGPError("Bitte genau einen öffentlichen Schlüssel angeben.")
    if haupt[0][1] in ("e", "r"):
        raise OpenPGPError("Der Schlüssel ist abgelaufen oder widerrufen.")
    # Großes E: Der Schlüssel oder ein gültiger Unterschlüssel kann verschlüsseln
    if "E" not in haupt[0][11]:
        raise OpenPGPError("Mit diesem Schlüssel lässt sich nicht verschlüsseln.")
    fingerabdruck = next((zeile[9] for zeile in zeilen if zeile[0] == "fpr"), "")
    inhaber = next((zeile[9] for zeile in zeilen if zeile[0] == "uid"), "")
    return Schluessel(fingerabdruck, inhaber)


def verschluesseln(stuecke: Iterable[bytes], schluessel: str) -> Iterator[bytes]:
    """
    Datenstrom für ``schluessel`` verschlüsseln. Gelesen und geschrieben wird im Thread des Aufrufers (die Quelle fragt
    die Datenbank, deren Verbindung an ihm hängt); nur die Ausgabe von ``gpg`` holt ein zweiter ab, sonst warteten
    beide aufeinander.
    """
    with tempfile.TemporaryDirectory(prefix="mandari-gpg-", ignore_cleanup_errors=True) as heim:
        datei = Path(heim) / "empfaenger.asc"
        datei.write_text(schluessel, encoding="utf-8")
        # Ohne Komprimierung: Das ZIP ist schon komprimiert
        befehl = _befehl(heim, "--trust-model", "always", "--compress-algo", "none")
        befehl += ["--recipient-file", str(datei), "--output", "-", "--encrypt"]
        with (
            tempfile.TemporaryFile() as meldungen,  # nur Meldungen von gpg, nie Inhalt
            subprocess.Popen(  # noqa: S603
                befehl, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=meldungen
            ) as prozess,
        ):
            eingabe, ausgabe = cast(IO[bytes], prozess.stdin), cast(IO[bytes], prozess.stdout)
            ergebnis: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()

            def abholen() -> None:
                while stueck := ausgabe.read(_STUECK):
                    ergebnis.put(stueck)
                ergebnis.put(None)

            leser = threading.Thread(target=abholen, name="gesamtexport-gpg", daemon=True)
            leser.start()
            try:
                for stueck in stuecke:
                    eingabe.write(stueck)
                    while not ergebnis.empty():
                        fertig = ergebnis.get()
                        if fertig is None:
                            raise BrokenPipeError
                        yield fertig
                eingabe.close()
            except BrokenPipeError:
                raise OpenPGPError("Die Verschlüsselung mit OpenPGP ist fehlgeschlagen.") from None
            except BaseException:
                prozess.kill()
                raise
            while (rest := ergebnis.get()) is not None:
                yield rest
            leser.join()
            if prozess.wait(_WARTEN) != 0:
                raise OpenPGPError("Die Verschlüsselung mit OpenPGP ist fehlgeschlagen.")
