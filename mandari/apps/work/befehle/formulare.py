# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Formulare und Dateien hinter Befehlen von Work (Issue #1590).

Viele Seiten von Work prüfen ihre Eingaben mit einem Django-Formular des Fachmoduls (``TaskForm``, ``TerminForm`` …).
Damit die Regeln nur an einer Stelle stehen, prüft die Fachfunktion des Befehls mit demselben Formular; die View liest
nur die Anfrage in die Form des Vertrags und zeigt die Fehler des Befehls wieder am Formular der Seite:

- :func:`pruefen` (Fachfunktion): Formular binden und prüfen, bei Fehlern 422 mit einem Satz je Feld des Vertrags.
- :func:`ins_formular` (View): Fehler aus dem ``Ergebnis`` am gebundenen Formular der Seite zeigen, ohne es noch
  einmal zu prüfen.
- :func:`anlagen` (View) und :func:`dateien` (Fachfunktion): Dateien gehen als Anlagen des Befehls mit; der Inhalt
  nennt jede mit Name, Größe und SHA-256 (``hub.commands.types``), die Fachfunktion gleicht beides ab.

Über die Schnittstelle kommen Anlagen noch nicht mit (``hub.api.befehle`` nimmt nur JSON an): Ein Befehl, der eine
Datei nennt, scheitert dort mit 422 am Feld. Befehle ohne Datei laufen auf beiden Wegen gleich.
"""

from __future__ import annotations

import hashlib
import mimetypes
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any, Final

from django.core.files.uploadedfile import UploadedFile
from django.forms.utils import ErrorDict

from hub.commands import CommandError, Ergebnis
from hub.commands.fachfunktion import LEERE_ANGABE
from hub.commands.problems import VALIDATION_KIND

from . import Kontext

#: Fehler, der keinem Feld gehört (wie ``hub.commands.oberflaeche.NON_FIELD``)
OHNE_FELD: Final = ""
DATEI_FEHLT: Final = "Datei fehlt"
DATEI_PASST_NICHT: Final = "Datei passt nicht zu Größe und SHA-256"
DATEI_OHNE_ANGABE: Final = "Datei ohne Angabe im Inhalt"
_STUECK: Final = 1024 * 1024


def pruefen(form: Any, felder: Mapping[str, str] | None = None) -> None:
    """
    Ein gebundenes Formular prüfen; bei Fehlern 422 (``validierung``) mit den Sätzen des Formulars je Feld.

    ``felder`` übersetzt Namen des Formulars in Namen des Vertrags (``{"tag": "day"}``); Fehler ohne Feld stehen ohne
    Feld im Problem.
    """
    if form.is_valid():
        return
    namen = felder or {}
    fehler: dict[str, str] = {}
    for name, liste in form.errors.items():
        feld = OHNE_FELD if name == "__all__" else namen.get(name, name)
        satz = " ".join(str(meldung) for meldung in liste)
        fehler[feld] = f"{fehler[feld]} {satz}" if feld in fehler else satz
    raise CommandError.invalid(LEERE_ANGABE, fehler)


def ins_formular(form: Any, ergebnis: Ergebnis, felder: Mapping[str, str] | None = None) -> None:
    """
    Fehler des Befehls am gebundenen Formular der Seite zeigen. Das Formular wird dabei nicht noch einmal geprüft.

    ``felder`` übersetzt Namen des Vertrags in Namen des Formulars (``{"day": "tag"}``). Sätze aus der Fachfunktion
    erscheinen unverändert, Regeln des Vertrags (``ist zu lang``) mit dem Namen des Felds davor; ein Fehler ohne
    passendes Feld und jede andere Ablehnung (Recht, Konflikt) stehen über dem Formular.
    """
    form._errors = ErrorDict()
    form.cleaned_data = {}
    problem = ergebnis.problem
    if problem is None:
        return
    if problem.kind != VALIDATION_KIND or not ergebnis.feldfehler:
        form.add_error(None, ergebnis.meldung)
        return
    namen = felder or {}
    for feld, texte in ergebnis.feldfehler.items():
        name = namen.get(feld, feld)
        for text in texte:
            satz = text if not feld or text.endswith((".", "!", "?")) else f"{ergebnis.label(feld)} {text}."
            form.add_error(name if name and name in form.fields else None, satz)


def anlagen(hochgeladen: Iterable[Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Angaben für den Inhalt (Name, Größe, SHA-256) und die Anlagen des Befehls zu hochgeladenen Dateien."""
    angaben: list[dict[str, Any]] = []
    dateien_je_hash: dict[str, Any] = {}
    for datei in hochgeladen:
        groesse, sha256 = _messen(datei)
        angaben.append({"name": str(datei.name or "Anhang")[:255], "size": groesse, "sha256": sha256})
        dateien_je_hash[sha256] = datei
    return angaben, dateien_je_hash


def dateien(kontext: Kontext, feld: str = "attachments") -> list[UploadedFile[Any]]:
    """
    Die Dateien zu den Angaben im Feld ``feld`` des Inhalts (eine Angabe oder eine Liste), in dessen Reihenfolge; jede
    mit dem genannten Namen, ihrer Größe und dem Dateityp nach der Endung.

    422 am Feld, wenn eine Datei fehlt (etwa über die Schnittstelle), nicht zu Größe und SHA-256 passt oder eine
    Datei ohne Angabe mitkommt.
    """
    mitgegeben = kontext.command.attachments
    wert = kontext.inhalt.get(feld)
    einzeln = isinstance(wert, Mapping)
    angaben: list[Any] = [wert] if einzeln else list(wert or [])
    gefunden: list[UploadedFile[Any]] = []
    fehler: dict[str, str] = {}
    for nummer, angabe in enumerate(angaben):
        stelle = f"/{feld}" if einzeln else f"/{feld}/{nummer}"
        handle = mitgegeben.get(angabe["sha256"])
        if handle is None:
            fehler[stelle] = DATEI_FEHLT
            continue
        if _messen(handle) != (angabe["size"], angabe["sha256"]):
            fehler[stelle] = DATEI_PASST_NICHT
            continue
        name = PurePosixPath(str(angabe["name"]).replace("\\", "/")).name or "Anhang"
        art = mimetypes.guess_type(name)[0] or "application/octet-stream"
        gefunden.append(UploadedFile(file=handle, name=name, content_type=art, size=angabe["size"]))
    if set(mitgegeben) - {angabe["sha256"] for angabe in angaben}:
        fehler[f"/{feld}"] = DATEI_OHNE_ANGABE
    if fehler:
        raise CommandError.invalid(LEERE_ANGABE, fehler)
    return gefunden


def _messen(handle: Any) -> tuple[int, str]:
    """Größe und SHA-256 einer Datei; liest sie einmal ganz und setzt sie an den Anfang zurück."""
    pruefsumme = hashlib.sha256()
    groesse = 0
    handle.seek(0)
    for stueck in iter(lambda: handle.read(_STUECK), b""):
        pruefsumme.update(stueck)
        groesse += len(stueck)
    handle.seek(0)
    return groesse, pruefsumme.hexdigest()
