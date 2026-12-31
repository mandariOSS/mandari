# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verschlüsselte Dateien einer Organisation (Issue #1695, Schritt 3).

Jede Datei bekommt einen eigenen Datenschlüssel (Umschlag): Der Inhalt liegt im Datei- bzw. Objektspeicher
verschlüsselt mit AES-256-GCM; der Datenschlüssel steht, eingepackt mit dem Mandantenschlüssel, in einer Binärspalte
neben dem Dateifeld (``<feld>_schluessel``). Damit

- ist ein entwendeter Datei- oder Objektspeicher ohne Datenbank und Hauptschlüssel wertlos,
- erfasst der Schlüsselwechsel (``rotate_encryption``) die Dateien, ohne sie neu zu schreiben: Nur die eingepackten
  Datenschlüssel in der Datenbank wechseln (die Spalte steht im Verzeichnis wie jedes Binärfeld),
- bleibt eine Datei an ihr Feld gebunden (Feld als zusätzliche authentifizierte Daten).

Format (``MAGIE``, seit Dezember 2026): Kennzeichen, Abschnittsgröße (4 Byte) und der Inhalt in Abschnitten zu
``ABSCHNITT`` Byte, jeder für sich versiegelt (Nonce ‖ Geheimtext ‖ Tag). Nummer und „letzter Abschnitt“ gehören zu
den authentifizierten Daten: Vertauschte, fehlende oder angehängte Abschnitte fallen auf. Der letzte Abschnitt ist
immer kürzer als ``ABSCHNITT`` (notfalls leer) und wird schon beim Öffnen geprüft: Ein abgeschnittenes Ende fällt
an der Länge oder am fehlenden Kennzeichen „letzter Abschnitt“ auf, bevor gelesen oder ausgeliefert wird. Gelesen
wird abschnittsweise und mit Sprüngen (``seek``): Auslieferung, ZIP und PDF-Leser halten nie die ganze Datei im
Speicher, auch nicht bei einer großen Sitzungsmappe. Dateien im ersten Format (``MAGIE_V1``, ein Block) bleiben lesbar.

Lesen über das Feld (``instanz.datei.open("rb")``, ``.read()``, ``.chunks()``) liefert Klartext, auch für Dateien aus
der Zeit vor der Umstellung (ohne Kennzeichen). Schreiben über das Feld (Upload, ``FieldFile.save``) verschlüsselt.
Wer am Feld vorbei direkt in den Speicher schreibt (``storage.save``), schreibt Klartext; den stellt
``manage.py dateien_verschluesseln`` um.
"""

from __future__ import annotations

import contextlib
import datetime
import functools
import hashlib
import io
import logging
import os
import posixpath
import re
import tempfile
import uuid
from collections.abc import Iterator
from typing import IO, Any, cast

from django import forms
from django.conf import settings
from django.core.files.base import File
from django.db import models
from django.db.models.fields.files import FieldFile
from django.db.models.signals import post_save, pre_save
from django.utils.deconstruct import deconstructible

from apps.common import speicher
from apps.common.encryption import DecryptionError, TenantEncryption, aes_open, aes_seal

logger = logging.getLogger(__name__)

#: Kennzeichen einer verschlüsselten Datei (Format in Abschnitten)
MAGIE = b"MANDARI-ENC2\n"
#: Kennzeichen des ersten Formats (ein Block, ganz im Speicher); nur noch gelesen
MAGIE_V1 = b"MANDARI-ENC1\n"

#: Klartext je Abschnitt
ABSCHNITT = 1024 * 1024
#: Nonce und Authentifizierungs-Tag je Abschnitt
_HUELLE = 12 + 16
#: Kennzeichen und Abschnittsgröße
_KOPF = len(MAGIE) + 4
#: Größte Abschnittsgröße, die das Lesen annimmt (der Kopf ist nicht authentifiziert)
_ABSCHNITT_MAX = 64 * 1024 * 1024
#: Bis zu dieser Größe bleibt eine Datei beim Ver- und Entschlüsseln im Speicher, darüber auf der Platte
SPEICHER_GRENZE = 8 * 1024 * 1024

#: Endung der Spalte mit dem eingepackten Datenschlüssel
SCHLUESSEL_ENDUNG = "_schluessel"


def _zusatzdaten(feld: str) -> bytes:
    return f"mandari-datei-v1|{feld}".encode()


def _abschnitt_zusatzdaten(feld: str, groesse: int, nummer: int, letzter: bool) -> bytes:
    return b"".join(
        (
            _zusatzdaten(feld),
            b"|",
            groesse.to_bytes(4, "big"),
            nummer.to_bytes(8, "big"),
            b"\x01" if letzter else b"\x00",
        )
    )


def ist_verschluesselt(daten: bytes) -> bool:
    """Beginnt die Datei mit dem Kennzeichen eines der beiden Formate?"""
    return daten.startswith(MAGIE) or daten.startswith(MAGIE_V1)


def _stuecke(quelle: Any) -> Iterator[bytes]:
    """Inhalt einer Datei (Django-``File``, Upload oder Datei-Objekt) in Stücken, von vorn."""
    with contextlib.suppress(AttributeError, OSError, ValueError):
        quelle.seek(0)
    while True:
        stueck = quelle.read(ABSCHNITT)
        if not stueck:
            return
        yield stueck.encode("utf-8") if isinstance(stueck, str) else bytes(stueck)


def verschluesseln(datenschluessel: bytes, feld: str, quelle: Any, ziel: IO[bytes]) -> None:
    """``quelle`` abschnittsweise verschlüsselt nach ``ziel`` schreiben (Format ``MAGIE``)."""
    ziel.write(MAGIE + ABSCHNITT.to_bytes(4, "big"))
    puffer = bytearray()
    nummer = 0
    for stueck in _stuecke(quelle):
        puffer += stueck
        # Ein voller Abschnitt ist nie der letzte: Endet der Inhalt genau an einer Grenze, folgt ein leerer
        while len(puffer) >= ABSCHNITT:
            klartext = bytes(puffer[:ABSCHNITT])
            del puffer[:ABSCHNITT]
            ziel.write(aes_seal(datenschluessel, klartext, _abschnitt_zusatzdaten(feld, ABSCHNITT, nummer, False)))
            nummer += 1
    ziel.write(aes_seal(datenschluessel, bytes(puffer), _abschnitt_zusatzdaten(feld, ABSCHNITT, nummer, True)))


def verschluesselt_zwischenspeichern(datenschluessel: bytes, feld: str, quelle: Any) -> IO[bytes]:
    """Verschlüsselter Inhalt in einer temporären Datei (bis ``SPEICHER_GRENZE`` im Speicher), auf den Anfang gestellt."""
    # Der Aufrufer schließt die Datei, wenn sie abgelegt ist
    ziel = cast(IO[bytes], tempfile.SpooledTemporaryFile(max_size=SPEICHER_GRENZE))  # noqa: SIM115
    verschluesseln(datenschluessel, feld, quelle, ziel)
    ziel.seek(0)
    return ziel


def inhalt_verschluesseln(datenschluessel: bytes, feld: str, daten: bytes) -> bytes:
    """Kleiner Inhalt verschlüsselt als Bytes (Format ``MAGIE``)."""
    ziel = io.BytesIO()
    verschluesseln(datenschluessel, feld, io.BytesIO(daten), ziel)
    return ziel.getvalue()


def pruefsumme(datei: IO[bytes]) -> str:
    """SHA-256 einer Datei vom Anfang an (in Stücken); die Datei steht danach am Ende."""
    summe = hashlib.sha256()
    for stueck in _stuecke(datei):
        summe.update(stueck)
    return summe.hexdigest()


class DateiNichtLesbarError(OSError):
    """
    Verschlüsselte Datei nicht lesbar (Schlüssel fehlt oder passt nicht, Inhalt verändert oder ersetzt). Eine
    ``OSError``: Auslieferung und Verarbeitung behandeln sie wie eine fehlende Datei (404 statt 500).
    """


def _nicht_lesbar(feld: str) -> DateiNichtLesbarError:
    return DateiNichtLesbarError(f"{feld}: Datei nicht lesbar (Schlüssel passt nicht oder Inhalt verändert)")


def _lesen_genau(roh: IO[bytes], anzahl: int) -> bytes:
    """Genau ``anzahl`` Byte (manche Speicher liefern je Aufruf weniger), weniger nur am Dateiende."""
    teile = []
    while anzahl > 0:
        teil = roh.read(anzahl)
        if not teil:
            break
        teile.append(teil)
        anzahl -= len(teil)
    return b"".join(teile)


class Abschnittsleser(io.RawIOBase):
    """
    Klartext einer Datei im Format ``MAGIE``, abschnittsweise entschlüsselt, mit Sprüngen (``seek``) wie eine
    gewöhnliche Datei. Im Speicher liegt höchstens ein Abschnitt. ``roh`` muss Sprünge können (Datei- und
    Objektspeicher von Django können es) und gehört danach dem Leser (``close`` schließt es).
    """

    def __init__(self, roh: IO[bytes], datenschluessel: bytes, feld: str) -> None:
        super().__init__()
        self._roh = roh
        self._schluessel = datenschluessel
        self._feld = feld
        roh.seek(0)
        kopf = _lesen_genau(roh, _KOPF)
        groesse = int.from_bytes(kopf[len(MAGIE) :], "big") if len(kopf) == _KOPF else 0
        if not kopf.startswith(MAGIE) or not 0 < groesse <= _ABSCHNITT_MAX:
            raise _nicht_lesbar(feld)
        roh.seek(0, io.SEEK_END)
        inhalt = roh.tell() - _KOPF
        voll = groesse + _HUELLE
        anzahl = inhalt // voll + 1
        letzter = inhalt - (anzahl - 1) * voll
        # Der letzte Abschnitt ist kürzer als ein voller: Sonst fehlt er (abgeschnitten)
        if letzter < _HUELLE or letzter >= voll:
            raise _nicht_lesbar(feld)
        self._groesse = groesse
        self._anzahl = anzahl
        self._letzter = letzter
        self.size = (anzahl - 1) * groesse + letzter - _HUELLE
        self._pos = 0
        self._nummer = -1
        self._klartext = b""
        # Den letzten Abschnitt gleich prüfen: Nur er trägt das Kennzeichen „letzter“. Ein an einer Abschnittsgrenze
        # abgeschnittenes Ende mit angehängtem kurzem Rest fällt so schon beim Öffnen auf, auch wenn niemand bis zum
        # Ende liest (und bevor eine Auslieferung beginnt); zugleich prüft das Schlüssel und Feld einer leeren Datei.
        self._laden(anzahl - 1)

    def _laden(self, nummer: int) -> None:
        from cryptography.exceptions import InvalidTag

        letzter = nummer == self._anzahl - 1
        self._roh.seek(_KOPF + nummer * (self._groesse + _HUELLE))
        daten = _lesen_genau(self._roh, self._letzter if letzter else self._groesse + _HUELLE)
        try:
            self._klartext = aes_open(
                self._schluessel, daten, _abschnitt_zusatzdaten(self._feld, self._groesse, nummer, letzter)
            )
        except (InvalidTag, ValueError):
            raise _nicht_lesbar(self._feld) from None
        self._nummer = nummer

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def readinto(self, puffer: Any) -> int:
        if self._pos >= self.size:
            return 0
        nummer, versatz = divmod(self._pos, self._groesse)
        if nummer != self._nummer:
            self._laden(nummer)
        anzahl = min(len(puffer), len(self._klartext) - versatz)
        puffer[:anzahl] = self._klartext[versatz : versatz + anzahl]
        self._pos += anzahl
        return anzahl

    def seek(self, versatz: int, woher: int = io.SEEK_SET) -> int:
        basis = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self.size}[woher]
        self._pos = max(0, basis + versatz)
        return self._pos

    def tell(self) -> int:
        return self._pos

    def close(self) -> None:
        if not self.closed:
            self._roh.close()
            self._klartext = b""
        super().close()


def entschluesselt_lesen(roh: IO[bytes], datenschluessel: bytes, feld: str) -> File[bytes]:
    """
    Klartext einer verschlüsselten Datei aus dem Speicher (``roh``, wird übernommen und geschlossen): im Format
    ``MAGIE`` abschnittsweise, im ersten Format ganz im Speicher. ``size`` ist die Größe des Klartexts.
    """
    from cryptography.exceptions import InvalidTag

    kopf = _lesen_genau(roh, len(MAGIE))
    if kopf == MAGIE:
        try:
            leser = Abschnittsleser(roh, datenschluessel, feld)
        except BaseException:
            roh.close()
            raise
        # Kleiner Puffer: Den Abschnitt hält der Leser selbst (sonst je offenem Handle zweimal 1 MiB, etwa beim
        # Zusammenstellen einer Sitzungsmappe mit vielen eingebundenen PDFs)
        datei: File[bytes] = File(cast(Any, io.BufferedReader(leser, buffer_size=io.DEFAULT_BUFFER_SIZE)))
        datei.size = leser.size
        return datei
    try:
        if kopf != MAGIE_V1:
            raise DateiNichtLesbarError(f"{feld}: Datei ohne Kennzeichen, obwohl ein Datenschlüssel gesetzt ist")
        try:
            daten = aes_open(datenschluessel, roh.read(), _zusatzdaten(feld))
        except (InvalidTag, ValueError):
            raise _nicht_lesbar(feld) from None
    finally:
        roh.close()
    return File(io.BytesIO(daten))


def klein_in_den_speicher(datei: File[Any]) -> File[Any]:
    """
    Bis ``SPEICHER_GRENZE`` ganz gelesen (der Handle im Speicher ist danach geschlossen), größer unverändert: Wer über
    das Feld liest, ohne zu schließen, hält so nur bei großen Dateien einen Handle offen.
    """
    if int(datei.size or 0) > SPEICHER_GRENZE:
        return datei
    with datei:
        daten = datei.read()
    klein: File[Any] = File(io.BytesIO(daten), name=datei.name)
    klein.size = len(daten)
    return klein


@deconstructible
class Zufallsname:
    """
    ``upload_to`` mit Zufallsnamen: Ordner (mit Platzhaltern von ``strftime`` wie ``%Y``) und eine Kennung mit der
    Endung des Uploads. Der Name im Speicher verrät so nichts vom Inhalt; der Dateiname einer Anlage ist selbst Inhalt
    und steht verschlüsselt in der Datenbank.
    """

    def __init__(self, ordner: str) -> None:
        self.ordner = ordner

    def __call__(self, instance: Any, filename: str) -> str:
        endung = posixpath.splitext(str(filename or "").replace("\\", "/"))[1].lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", endung):
            endung = ""
        return posixpath.join(datetime.datetime.now().strftime(self.ordner), f"{uuid.uuid4().hex}{endung}")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Zufallsname) and other.ordner == self.ordner

    def __hash__(self) -> int:
        return hash(self.ordner)


class VerschluesselteDatei(FieldFile):
    """``FieldFile``, das beim Speichern verschlüsselt und beim Lesen entschlüsselt."""

    field: VerschluesseltesDateifeld
    _file: Any

    # --- Schreiben -------------------------------------------------------------------------------------------------

    def save(self, name: str, content: Any, save: bool = True) -> None:
        # Speicherkontingent der Organisation (Issue #2076), geprüft vor dem Schreiben
        mandant, groesse = self.field.mandant(self.instance), int(getattr(content, "size", 0) or 0)
        if mandant is not None and self.field.feldname not in speicher.OHNE_SPERRE:
            speicher.pruefen(mandant, groesse)
        zwischen: IO[bytes] | None = None
        if getattr(settings, "FELDVERSCHLUESSELUNG", True):
            datenschluessel = os.urandom(32)
            eingepackt = self.field.einpacken(self.instance, datenschluessel)
            zwischen = verschluesselt_zwischenspeichern(datenschluessel, self.field.feldname, content)
            content = File(zwischen, name=name)
            setattr(self.instance, self.field.schluessel_attname, eingepackt)
        else:
            setattr(self.instance, self.field.schluessel_attname, None)
        # Django führt die Datei danach als abgelegt (``_committed``); dass ihr Datenschlüssel noch nicht in der
        # Datenbank steht, merkt sich die Instanz bis zum nächsten Speichern
        _offene_schluessel(self.instance).add(self.field.name)
        try:
            super().save(name, content, save)
        finally:
            if zwischen is not None:
                zwischen.close()
        if mandant is not None and self.field.feldname not in speicher.NICHT_GEZAEHLT:
            speicher.gespeichert(mandant, groesse)
        # Gelesen wird ab jetzt aus dem Speicher (entschlüsselt), nicht mehr aus dem übergebenen Inhalt
        self._file = None

    # --- Lesen -----------------------------------------------------------------------------------------------------

    def _klartext(self, *, streamen: bool = False) -> File[bytes]:
        """
        Ob entschlüsselt wird, entscheidet die Schlüsselspalte, nicht der Dateianfang: Ist ein Datenschlüssel gesetzt,
        muss die Datei verschlüsselt und unverändert sein. Wer im Speicher eine Datei durch Klartext ersetzt, bekommt
        keine Auslieferung. Ohne Datenschlüssel ist die Datei Altbestand im Klartext.

        Ohne ``streamen`` kommt eine kleine Datei ganz in den Speicher und der Handle im Speicher wird gleich wieder
        geschlossen (``instanz.datei.read()`` hält so keine Datei offen); eine große wird abschnittsweise gelesen.
        """
        cast(Any, self)._require_file()  # FieldFile: Fehler ohne Datei
        eingepackt = getattr(self.instance, self.field.schluessel_attname, None)
        datenschluessel = None
        if eingepackt:
            try:
                datenschluessel = self.field.auspacken(self.instance, bytes(eingepackt))
            except DecryptionError:
                logger.error("Datenschlüssel einer Datei nicht lesbar", extra={"feld": self.field.feldname})
                raise DateiNichtLesbarError(f"{self.field.feldname}: Datenschlüssel nicht lesbar") from None
        roh = self.storage.open(cast(str, self.name), "rb")
        if datenschluessel is None:
            datei: File[bytes] = roh
        else:
            datei = entschluesselt_lesen(roh, datenschluessel, self.field.feldname)
        datei.name = self.name
        return datei if streamen else klein_in_den_speicher(datei)

    def lesen(self) -> File[bytes]:
        """
        Eigener Lesezugriff auf den Klartext: je Aufruf ein neuer Handle, unabhängig von ``open()`` und den übrigen
        Lesern derselben Instanz (etwa für den PDF-Leser der Sitzungsmappe), abschnittsweise. Der Aufrufer schließt ihn.
        """
        return self._klartext(streamen=True)

    @property
    def size(self) -> int:
        """Größe des Klartexts (im Speicher ist die Datei größer)."""
        cast(Any, self)._require_file()
        return int(self.file.size)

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

    def mandant(self, instance: models.Model) -> Any:
        """Organisation bzw. Session-Mandant, dem die Datei gehört."""
        hole = getattr(instance, "get_encryption_organization", None)
        return hole() if callable(hole) else None

    def _verschluesselung(self, instance: models.Model) -> TenantEncryption:
        mandant = self.mandant(instance)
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
