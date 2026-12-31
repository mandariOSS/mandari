# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fehlende Objekte für die Prüfläufe zur Mandantentrennung (Issue #1883).

Die Demo hat nicht zu jeder Route ein Objekt (Umlaufverfahren, Website-Verbindung, Supportanfrage). Statt die Demo damit
zu füllen, legt :class:`Bauer` das kleinste gültige Objekt von B an: Pflichtfelder bekommen einen passenden Wert,
Fremdschlüssel ein vorhandenes Objekt von B oder ebenfalls ein neu gebautes. Was eine Ansicht darüber hinaus erwartet
(Stand, Datei), steht in den Vorgaben des Prüflaufs.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Callable, Collection, Mapping
from typing import Any

from django.core.files.base import ContentFile
from django.db import models, transaction
from django.utils import timezone

#: Wert je Feldtyp (``get_internal_type``) für Pflichtfelder ohne Vorgabe
_WERTE: dict[str, Callable[[], Any]] = {
    "BigIntegerField": lambda: 1,
    "BinaryField": lambda: b"Pruefung",
    "BooleanField": lambda: False,
    "DateField": lambda: timezone.localdate(),
    "DateTimeField": timezone.now,
    "DecimalField": lambda: 1,
    "DurationField": lambda: datetime.timedelta(hours=1),
    "FloatField": lambda: 1.0,
    "IntegerField": lambda: 1,
    "JSONField": dict,
    "PositiveBigIntegerField": lambda: 1,
    "PositiveIntegerField": lambda: 1,
    "PositiveSmallIntegerField": lambda: 1,
    "SmallIntegerField": lambda: 1,
    "TimeField": lambda: datetime.time(18, 0),
    "UUIDField": uuid.uuid4,
}


def _text(feld: Any) -> str:
    if isinstance(feld, models.EmailField):
        return f"{uuid.uuid4().hex[:8]}@pruef.example.org"
    if isinstance(feld, models.URLField):
        return "https://pruef.example.org/"
    laenge = feld.max_length or 40
    if isinstance(feld, models.SlugField) or feld.unique:
        return uuid.uuid4().hex[:laenge]
    return f"Prüfung {feld.name}"[:laenge]


def eltern_von(objekt: models.Model, modelle: Collection[type[models.Model]], tiefe: int = 3) -> models.Model | None:
    """Über Fremdschlüssel erreichbares Objekt eines der Modelle (Sitzung zum TOP, Antrag zum Anhang)."""
    rand = [objekt]
    for _ in range(tiefe):
        neu = []
        for obj in rand:
            for feld in obj._meta.get_fields():
                if getattr(feld, "many_to_one", False) and getattr(feld, "concrete", False):
                    ziel = getattr(obj, feld.name, None)
                    if ziel is None:
                        continue
                    if type(ziel) in modelle:
                        return ziel
                    neu.append(ziel)
        rand = neu
    return None


#: Fremdschlüssel auf die Person, der etwas gehört: gesetzt, auch wenn sie leer sein dürften (eigene Notiz, eigene Anlage)
EIGENTUM = {"added_by", "author", "created_by", "membership", "owner", "uploaded_by", "user"}


class Bauer:
    """Baut kleinste gültige Objekte eines Mandanten; ``vorhanden`` liefert zu einem Modell ein Objekt von B oder nichts."""

    def __init__(
        self, vorhanden: Callable[[type[models.Model]], Any], vorgaben: Mapping[str, Callable[[], Any]]
    ) -> None:
        self.vorhanden = vorhanden
        self.vorgaben = vorgaben

    def bauen(self, modell: type[models.Model], pflicht: str = "", tiefe: int = 0) -> models.Model:
        """Neues Objekt; ``pflicht`` ist der Fremdschlüssel auf dem Weg zum Mandanten, auch wenn er leer sein dürfte."""
        vorgabe = self.vorgaben.get(modell.__name__)
        werte: dict[str, Any] = dict(vorgabe()) if vorgabe else {}
        for feld in modell._meta.concrete_fields:
            if feld.name in werte or feld.attname in werte or feld.primary_key:
                continue
            noetig = feld.name == pflicht or (feld.is_relation and feld.name in EIGENTUM)
            if not noetig and (feld.null or feld.has_default() or getattr(feld, "auto_now_add", False)):
                continue
            if not noetig and getattr(feld, "auto_now", False):
                continue
            wert = self._wert(feld, tiefe)
            if wert is not None:
                werte[feld.name] = wert
        with transaction.atomic():
            objekt = modell(**werte)
            objekt.save()
        return objekt

    def _wert(self, feld: Any, tiefe: int) -> Any:
        if feld.is_relation:
            ziel = self.vorhanden(feld.related_model)
            if ziel is None and tiefe < 3:
                ziel = self.bauen(feld.related_model, tiefe=tiefe + 1)
            return ziel
        if feld.choices:
            return next(wert for wert, _ in feld.flatchoices if wert not in ("", None))
        if isinstance(feld, models.FileField):
            return ContentFile(b"Datei aus B", name="datei.txt")
        art = feld.get_internal_type()
        if art in _WERTE:
            return _WERTE[art]()
        return None if feld.blank else _text(feld)
