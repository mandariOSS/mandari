# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einen Mandanten mit je einem Datensatz in jedem Modell füllen, jedes Feld mit einem erkennbaren Wert.

Damit prüfen die Tests nicht eine Auswahl, sondern jedes Feld jedes Modells: Was hier hineingeht, muss im Export stehen.
Angelegt wird mit ``bulk_create``, also ohne ``save()`` und Signale der Modelle; auf fachlich sinnvolle Werte kommt es
nicht an.
"""

from __future__ import annotations

import datetime
import decimal
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.core.files.base import ContentFile
from django.db import connection, models

from apps.common.encryption import EncryptedTextField
from apps.common.feldverschluesselung import PersonenschluesselFeld, VerschluesseltesJSONFeld
from hub.export.verzeichnis import mandantenmodelle

ZEIT = datetime.datetime(2026, 5, 4, 9, 30, tzinfo=datetime.UTC)


@contextmanager
def ohne_pruefregeln() -> Iterator[None]:
    """
    Prüfregeln der Datenbank (``CheckConstraint``) aussetzen: Die Werte hier passen fachlich nicht zusammen, etwa beide
    Seiten eines Entweder-oder. In PostgreSQL gilt das bis zum Ende der Transaktion des Tests.
    """
    with connection.cursor() as cursor:
        if connection.vendor == "sqlite":
            cursor.execute("PRAGMA ignore_check_constraints = ON")
        else:
            for modell in mandantenmodelle():
                for regel in modell._meta.constraints:
                    if isinstance(regel, models.CheckConstraint):
                        tabelle, name = map(connection.ops.quote_name, (modell._meta.db_table, regel.name))
                        cursor.execute(f"ALTER TABLE {tabelle} DROP CONSTRAINT IF EXISTS {name}")
    try:
        yield
    finally:
        if connection.vendor == "sqlite":
            with connection.cursor() as cursor:
                cursor.execute("PRAGMA ignore_check_constraints = OFF")


class Fueller:
    """Legt Datensätze an und merkt sich je Modell den einen, auf den alle Verweise zeigen."""

    def __init__(self, mandant: models.Model) -> None:
        self.mandant = mandant
        self.angelegt: dict[type[models.Model], models.Model] = {type(mandant): mandant}
        #: (Modell, Feld) → Text, der im Export stehen muss
        self.marken: dict[tuple[str, str], str] = {}
        self._eigene = set(mandantenmodelle())
        self._in_arbeit: set[type[models.Model]] = set()

    def fuellen(self, modell: type[models.Model], **vorgaben: Any) -> Any:
        if modell in self.angelegt:
            return self.angelegt[modell]
        self._in_arbeit.add(modell)
        objekt: Any = modell()
        dateien = []
        for feld in modell._meta.concrete_fields:
            if feld.primary_key and not feld.is_relation:
                continue
            if feld.name in vorgaben:
                setattr(objekt, feld.name, vorgaben[feld.name])
            elif feld.is_relation:
                self._verweis(objekt, feld)
            elif isinstance(feld, models.FileField):
                dateien.append(feld)
            elif not isinstance(feld, EncryptedTextField | PersonenschluesselFeld | models.BinaryField):
                setattr(objekt, feld.attname, self._wert(modell, feld))
        for feld in modell._meta.concrete_fields:
            if isinstance(feld, EncryptedTextField) and feld.name not in vorgaben:
                marke = self._marke(modell, feld)
                getattr(objekt, f"set_{feld.name.replace('_encrypted', '')}_encrypted")(marke)
        for datei in dateien:
            getattr(objekt, datei.name).save(
                f"{modell.__name__}.txt", ContentFile(self._marke(modell, datei)), save=False
            )
        modell._base_manager.bulk_create([objekt])
        self._in_arbeit.discard(modell)
        self.angelegt[modell] = objekt
        return objekt

    def _marke(self, modell: type[models.Model], feld: Any) -> str:
        marke = f"Märke {modell.__name__} {feld.name}"
        self.marken[modell._meta.label, feld.name] = marke
        return marke

    def _verweis(self, objekt: Any, feld: Any) -> None:
        ziel = feld.related_model
        if ziel in self.angelegt:
            setattr(objekt, feld.name, self.angelegt[ziel])
        elif not feld.null and ziel not in self._in_arbeit:
            setattr(objekt, feld.name, self.fuellen(ziel))

    def _wert(self, modell: type[models.Model], feld: Any) -> Any:
        if feld.choices:
            return feld.flatchoices[0][0]
        if isinstance(feld, VerschluesseltesJSONFeld | models.JSONField):
            return {"marke": self._marke(modell, feld)}
        for klasse, wert in (
            (models.BooleanField, False),
            (models.UUIDField, uuid.uuid4()),
            (models.DateTimeField, ZEIT),
            (models.DateField, ZEIT.date()),
            (models.TimeField, ZEIT.time()),
            (models.DecimalField, decimal.Decimal("1.5")),
            (models.IntegerField, 1),
            (models.FloatField, 1.5),
        ):
            if isinstance(feld, klasse):
                return wert
        marke = self._marke(modell, feld)
        if feld.max_length and len(marke) > feld.max_length:
            marke = f"{len(self.marken):x}"[: feld.max_length]
            self.marken[modell._meta.label, feld.name] = marke
        return marke
