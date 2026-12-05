# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verschlüsselte Dateien einer Organisation (Issue #1695, Schritt 3).

Jede Datei bekommt einen eigenen Datenschlüssel (Umschlag): Der Inhalt liegt im Datei- bzw. Objektspeicher als
``MAGIE ‖ AES-256-GCM(Datenschlüssel, Inhalt)``; der Datenschlüssel steht, eingepackt mit dem Mandantenschlüssel, in
einer Binärspalte neben dem Dateifeld (``<feld>_schluessel``). Damit

- ist ein entwendeter Datei- oder Objektspeicher ohne Datenbank und Hauptschlüssel wertlos,
- erfasst der Schlüsselwechsel (``rotate_encryption``) die Dateien, ohne sie neu zu schreiben: Nur die eingepackten
  Datenschlüssel in der Datenbank wechseln (die Spalte steht im Verzeichnis wie jedes Binärfeld),
- bleibt eine Datei an ihr Feld gebunden (Feld als zusätzliche authentifizierte Daten).

Lesen über das Feld (``instanz.datei.open("rb")``, ``.read()``, ``.chunks()``) liefert Klartext, auch für Dateien aus
der Zeit vor der Umstellung (ohne ``MAGIE``). Schreiben über das Feld (Upload, ``FieldFile.save``) verschlüsselt. Wer
am Feld vorbei direkt in den Speicher schreibt (``storage.save``), schreibt Klartext; den stellt
``manage.py dateien_verschluesseln`` um.
"""

from __future__ import annotations

import functools
import io
import logging
import os
from typing import Any, cast

from django import forms
from django.conf import settings
from django.core.files.base import ContentFile, File
from django.db import models
from django.db.models.fields.files import FieldFile
from django.db.models.signals import post_save, pre_save

from apps.common.encryption import DecryptionError, TenantEncryption, aes_open, aes_seal

logger = logging.getLogger(__name__)

#: Kennzeichen einer verschlüsselten Datei
MAGIE = b"MANDARI-ENC1\n"

#: Endung der Spalte mit dem eingepackten Datenschlüssel
SCHLUESSEL_ENDUNG = "_schluessel"


def _zusatzdaten(feld: str) -> bytes:
    return f"mandari-datei-v1|{feld}".encode()


def ist_verschluesselt(daten: bytes) -> bool:
    return daten.startswith(MAGIE)


def inhalt_verschluesseln(datenschluessel: bytes, feld: str, daten: bytes) -> bytes:
    return MAGIE + aes_seal(datenschluessel, daten, _zusatzdaten(feld))


class DateiNichtLesbarError(OSError):
    """
    Verschlüsselte Datei nicht lesbar (Schlüssel fehlt oder passt nicht, Inhalt verändert oder ersetzt). Eine
    ``OSError``: Auslieferung und Verarbeitung behandeln sie wie eine fehlende Datei (404 statt 500).
    """


def inhalt_entschluesseln(datenschluessel: bytes, feld: str, daten: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag

    if not ist_verschluesselt(daten):
        raise DateiNichtLesbarError(f"{feld}: Datei ohne Kennzeichen, obwohl ein Datenschlüssel gesetzt ist")
    try:
        return aes_open(datenschluessel, memoryview(daten)[len(MAGIE) :].tobytes(), _zusatzdaten(feld))
    except (InvalidTag, ValueError):
        raise DateiNichtLesbarError(
            f"{feld}: Datei nicht lesbar (Schlüssel passt nicht oder Inhalt verändert)"
        ) from None


class VerschluesselteDatei(FieldFile):
    """``FieldFile``, das beim Speichern verschlüsselt und beim Lesen entschlüsselt."""

    field: VerschluesseltesDateifeld

    # --- Schreiben -------------------------------------------------------------------------------------------------

    def save(self, name: str, content: Any, save: bool = True) -> None:
        if getattr(settings, "FELDVERSCHLUESSELUNG", True):
            if hasattr(content, "seek"):
                content.seek(0)
            daten = content.read()
            if isinstance(daten, str):
                daten = daten.encode("utf-8")
            datenschluessel = os.urandom(32)
            eingepackt = self.field.einpacken(self.instance, datenschluessel)
            content = ContentFile(inhalt_verschluesseln(datenschluessel, self.field.feldname, daten), name=name)
            setattr(self.instance, self.field.schluessel_attname, eingepackt)
        else:
            setattr(self.instance, self.field.schluessel_attname, None)
        # Django führt die Datei danach als abgelegt (``_committed``); dass ihr Datenschlüssel noch nicht in der
        # Datenbank steht, merkt sich die Instanz bis zum nächsten Speichern
        _offene_schluessel(self.instance).add(self.field.name)
        super().save(name, content, save)

    # --- Lesen -----------------------------------------------------------------------------------------------------

    def _klartext(self) -> File[bytes]:
        """
        Ob entschlüsselt wird, entscheidet die Schlüsselspalte, nicht der Dateianfang: Ist ein Datenschlüssel gesetzt,
        muss die Datei verschlüsselt und unverändert sein. Wer im Speicher eine Datei durch Klartext ersetzt, bekommt
        keine Auslieferung. Ohne Datenschlüssel ist die Datei Altbestand im Klartext.
        """
        cast(Any, self)._require_file()  # FieldFile: Fehler ohne Datei
        with self.storage.open(cast(str, self.name), "rb") as roh:
            daten = roh.read()
        eingepackt = getattr(self.instance, self.field.schluessel_attname, None)
        if eingepackt:
            try:
                datenschluessel = self.field.auspacken(self.instance, bytes(eingepackt))
            except DecryptionError:
                logger.error("Datenschlüssel einer Datei nicht lesbar", extra={"feld": self.field.feldname})
                raise DateiNichtLesbarError(f"{self.field.feldname}: Datenschlüssel nicht lesbar") from None
            daten = inhalt_entschluesseln(datenschluessel, self.field.feldname, daten)
        return File(io.BytesIO(daten), name=self.name)

    def _get_file(self) -> Any:
        if getattr(self, "_file", None) is None:
            self._file = self._klartext()
        return self._file

    def _set_file(self, file: Any) -> None:
        self._file = file

    def _del_file(self) -> None:
        del self._file

    def delete(self, save: bool = True) -> None:
        """Mit der Datei geht ihr Datenschlüssel (vor einem ``save`` der Instanz, sonst bliebe er stehen)."""
        setattr(self.instance, self.field.schluessel_attname, None)
        super().delete(save)

    file = property(_get_file, _set_file, _del_file)

    def open(self, mode: str | None = "rb", *args: Any, **kwargs: Any) -> VerschluesselteDatei:
        mode = mode or "rb"
        if "w" in mode or "a" in mode or "+" in mode:
            raise ValueError("Verschlüsselte Dateien werden über save() geschrieben, nicht über open().")
        if getattr(self, "_file", None) is None or getattr(self._file, "closed", False):
            self._file = self._klartext()
        else:
            self._file.seek(0)
        return self


class VerschluesseltesDateifeld(models.FileField):
    """
    Dateifeld mit Umschlag je Datei. Braucht im selben Modell die Spalte ``<name>_schluessel`` (``BinaryField``,
    nullbar) **nach** dem Dateifeld und den Mandanten über ``get_encryption_organization()``.
    """

    attr_class = VerschluesselteDatei
    description = "Datei, verschlüsselt mit einem Datenschlüssel je Datei"

    model: type[models.Model]
    name: str

    @property
    def feldname(self) -> str:
        return f"{self.model._meta.label}.{self.name}"

    @property
    def schluessel_attname(self) -> str:
        return f"{self.attname}{SCHLUESSEL_ENDUNG}"

    def _verschluesselung(self, instance: models.Model) -> TenantEncryption:
        hole = getattr(instance, "get_encryption_organization", None)
        mandant = hole() if callable(hole) else None
        if mandant is None:
            raise ValueError(f"{self.feldname}: kein Mandant – get_encryption_organization() fehlt oder ist leer.")
        return TenantEncryption(mandant)

    def pre_save(self, model_instance: models.Model, add: bool) -> Any:
        datei = super().pre_save(model_instance, add)
        if not datei:
            # Ohne Datei kein Datenschlüssel: Der „Löschen“-Haken im Formular leert nur den Namen. Die Schlüsselspalte
            # steht nach dem Dateifeld und wird deshalb danach gelesen
            setattr(model_instance, self.schluessel_attname, None)
        return datei

    def einpacken(self, instance: models.Model, datenschluessel: bytes) -> bytes:
        """Datenschlüssel mit dem Mandantenschlüssel einpacken (Format der Binärfelder, ``rotate_encryption``)."""
        return self._verschluesselung(instance).encrypt_bytes(datenschluessel)

    def auspacken(self, instance: models.Model, eingepackt: bytes) -> bytes:
        return self._verschluesselung(instance).decrypt_bytes(eingepackt)


class VerschluesseltesBildfeld(VerschluesseltesDateifeld):
    """Wie ``VerschluesseltesDateifeld``, im Formular aber ein Bild (``forms.ImageField`` prüft es mit Pillow)."""

    description = "Bild, verschlüsselt mit einem Datenschlüssel je Datei"

    def formfield(self, **kwargs: Any) -> Any:
        return super().formfield(**{"form_class": forms.ImageField, **kwargs})


@functools.cache
def _dateischluessel(modell: type[models.Model]) -> dict[str, str]:
    """Verschlüsselte Dateifelder eines Modells: Feldname → Name der Schlüsselspalte."""
    return {
        feld.name: feld.schluessel_attname
        for feld in modell._meta.concrete_fields
        if isinstance(feld, VerschluesseltesDateifeld)
    }


#: Attribut der Instanz: Dateifelder, deren neuer Datenschlüssel noch nicht in der Datenbank steht
OFFENE_SCHLUESSEL = "_dateischluessel_offen"


def _offene_schluessel(instance: models.Model) -> set[str]:
    offen: set[str] | None = instance.__dict__.get(OFFENE_SCHLUESSEL)
    if offen is None:
        offen = instance.__dict__[OFFENE_SCHLUESSEL] = set()
    return offen


def _schluessel_mitspeichern(
    sender: type[models.Model], instance: models.Model, update_fields: Any = None, **kwargs: Any
) -> None:
    """
    ``save(update_fields=[…])`` mit einer **neuen** Datei in einem verschlüsselten Dateifeld, aber ohne seine
    Schlüsselspalte, schriebe die neue Datei ohne ihren Datenschlüssel: Sie wäre nicht mehr lesbar. Deshalb ein Fehler,
    bevor etwas geschrieben wird. Neu ist eine Datei, die noch nicht abgelegt ist, und eine, die schon abgelegt ist,
    deren Schlüssel aber noch nicht gespeichert wurde (``feld.save(name, inhalt, save=False)``). Ein unverändertes Feld
    in der Liste (etwa aus ``update_or_create``, das jedes Feld mit eigenem ``pre_save`` mitschreibt) ist harmlos.
    """
    if not update_fields:
        return
    offen = instance.__dict__.get(OFFENE_SCHLUESSEL) or set()
    fehlend = [
        spalte
        for feld, spalte in _dateischluessel(sender).items()
        if feld in update_fields
        and spalte not in update_fields
        and (feld in offen or not getattr(getattr(instance, feld, None), "_committed", True))
    ]
    if fehlend:
        raise ValueError(
            f"{sender._meta.label}: save(update_fields=…) mit einer verschlüsselten Datei braucht auch {', '.join(fehlend)}"
        )


def _schluessel_gespeichert(
    sender: type[models.Model], instance: models.Model, update_fields: Any = None, **kwargs: Any
) -> None:
    """Nach dem Speichern steht der Datenschlüssel in der Datenbank, sofern seine Spalte mitgeschrieben wurde."""
    offen = instance.__dict__.get(OFFENE_SCHLUESSEL)
    if not offen:
        return
    spalten = _dateischluessel(sender)
    offen.difference_update({feld for feld in offen if update_fields is None or spalten.get(feld) in update_fields})


pre_save.connect(_schluessel_mitspeichern, dispatch_uid="dateiverschluesselung-schluessel-mitspeichern")
post_save.connect(_schluessel_gespeichert, dispatch_uid="dateiverschluesselung-schluessel-gespeichert")
