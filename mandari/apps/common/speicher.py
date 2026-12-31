# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Speicherkontingent je Organisation (Issue #2076, Grundschutz++ KONF.15.1).

Eine Organisation darf den Speicher der Installation nicht allein füllen. Jede hat deshalb eine Obergrenze für ihre
Dateien: ``SPEICHER_WORK_GB`` für Organisationen in Work, ``SPEICHER_SESSION_GB`` für Mandanten in Session, im Admin je
Organisation änderbar (``speicher_gb``; leer = Vorgabe, 0 = ohne Grenze). Ist sie erreicht, lehnt mandari neue Dateien
mit einer klaren Meldung ab; Lesen, Löschen und Exportieren gehen weiter. Ab ``WARNUNG_PROZENT`` meldet
``check_service_levels`` die Organisation dem Betrieb.

Gezählt werden alle Dateifelder aus dem Verzeichnis der verschlüsselten Felder (``crypto_registry``), ein neues Feld
zählt also von selbst mit. Der Stand liegt kurz im Cache und wächst mit jeder neuen Datei. Bevor eine Datei abgelehnt
wird, misst mandari neu: Wer gerade Platz geschaffen hat, kann sofort weiterarbeiten.

Zwei Gruppen lehnt die Grenze nie ab. ``OHNE_SPERRE`` nennt Dateien, die mandari selbst erzeugt oder die nicht am Platz
scheitern dürfen: Niederschriften und Sitzungsmappen, fristgebundene Einreichungen, Anlagen an den Support. In Session
prüft deshalb der Befehl, der eine Datei von Hand hochlädt (``pruefen``), nicht das Feld. ``NICHT_GEZAEHLT`` sind die
Pakete des Gesamtexports: Sie verschwinden nach sieben Tagen, und der Export muss immer gehen.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Final

from django.apps import apps
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models

from apps.common.crypto_registry import ENCRYPTED_FIELDS, SELF, Speicherform
from apps.common.formatting import human_size

GB: Final = 1024**3
WARNUNG_PROZENT: Final = 80
#: So lange gilt ein gemessener Stand; Löschungen wirken in der Anzeige spätestens danach
STAND_SEKUNDEN: Final = 600

NICHT_GEZAEHLT: Final = frozenset({"work.Gesamtexport.file", "session.SessionGesamtexport.file"})
OHNE_SPERRE: Final = NICHT_GEZAEHLT | {
    "session.SessionFileBlob.file",
    "session.SessionFileBlob.pdf",
    "session.SessionMeetingPackage.pdf_file",
    "session.SessionMeetingPackage.zip_file",
    "session.SessionSubmissionUpload.file",
    "work.SupportTicketAttachment.file",
    "tenants.Organization.logo",
}


class SpeicherVollError(ValidationError):
    """Die Datei passt nicht mehr in das Kontingent; die Meldung ist ein Satz für die Oberfläche."""


@dataclass(frozen=True)
class Stand:
    """Belegter Speicher und Grenze in Byte (``grenze`` 0: ohne Grenze)."""

    belegt: int
    grenze: int

    @property
    def prozent(self) -> int:
        return min(100, self.belegt * 100 // self.grenze) if self.grenze else 0

    @property
    def text(self) -> str:
        """„1,2 GB von 50 GB belegt“, ohne Grenze „1,2 GB belegt“."""
        belegt, gesamt = (human_size(wert).replace(".0 ", " ").replace(".", ",") for wert in (self.belegt, self.grenze))
        return f"{belegt} von {gesamt} belegt" if self.grenze else f"{belegt} belegt"

    @property
    def knapp(self) -> bool:
        return bool(self.grenze) and self.belegt * 100 >= self.grenze * WARNUNG_PROZENT


def grenze(mandant: Any) -> int:
    """Obergrenze in Byte, 0 = ohne Grenze."""
    eigene = getattr(mandant, "speicher_gb", None)
    if eigene is None:
        name = "SPEICHER_WORK_GB" if mandant._meta.label == "tenants.Organization" else "SPEICHER_SESSION_GB"
        eigene = getattr(settings, name, 0)
    return max(int(eigene or 0), 0) * GB


def _felder(mandant: Any) -> Iterator[tuple[models.FileField, str]]:
    """Dateifelder, deren Dateien zu Mandanten dieser Art gehören, mit dem Weg zum Mandanten."""
    for eintrag in ENCRYPTED_FIELDS:
        if eintrag.form is not Speicherform.DATEI or f"{eintrag.model}.{eintrag.field}" in NICHT_GEZAEHLT:
            continue
        modell = apps.get_model(eintrag.model)
        for weg in eintrag.tenant_paths:
            ziel: Any = modell
            if weg != SELF:
                for teil in weg.split("__"):
                    ziel = ziel._meta.get_field(teil).related_model
            if ziel is type(mandant):
                feld = modell._meta.get_field(eintrag.field)
                assert isinstance(feld, models.FileField)
                yield feld, weg


def messen(mandant: Any) -> int:
    """Belegter Speicher in Byte, gemessen an den abgelegten Dateien; fehlende Dateien zählen nicht."""
    summe = 0
    for feld, weg in _felder(mandant):
        namen = feld.model._base_manager.filter(**{weg: mandant.pk}).values_list(feld.name, flat=True)
        for name in {str(name) for name in namen if name}:
            try:
                summe += feld.storage.size(name)
            except OSError:
                continue
    return summe


def _schluessel(mandant: Any) -> str:
    return f"speicher:{mandant._meta.label_lower}:{mandant.pk}"


def stand(mandant: Any, *, neu: bool = False) -> Stand:
    """Aktueller Stand; ``neu`` misst sofort statt den gemerkten Wert zu nehmen. Ohne Cache wird jedes Mal gemessen."""
    belegt = None
    with suppress(Exception):
        belegt = None if neu else cache.get(_schluessel(mandant))
    if belegt is None:
        belegt = messen(mandant)
        with suppress(Exception):
            cache.set(_schluessel(mandant), belegt, STAND_SEKUNDEN)
    return Stand(int(belegt), grenze(mandant))


def pruefen(mandant: Any, groesse: int) -> None:
    """Passt eine neue Datei dieser Größe noch hinein? Sonst ``SpeicherVollError``."""
    if not grenze(mandant):
        return
    aktuell = stand(mandant)
    if aktuell.belegt + groesse > aktuell.grenze:
        aktuell = stand(mandant, neu=True)
    if aktuell.belegt + groesse > aktuell.grenze:
        raise SpeicherVollError(
            f"Die Datei passt nicht mehr in den Speicher ({aktuell.text}). Bitte nicht mehr benötigte Dateien löschen "
            "oder beim Betreiber mehr Speicher anfragen."
        )


def gespeichert(mandant: Any, groesse: int) -> None:
    """Neue Datei zum gemerkten Stand zählen; ohne gemerkten Stand misst der nächste Zugriff ohnehin."""
    with suppress(Exception):
        cache.incr(_schluessel(mandant), groesse)
