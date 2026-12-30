# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Alle Modelle eines Mandanten mit dem Weg zu ihm, abgeleitet aus den Modellen selbst.

Der Weg führt nur über Pflicht-Fremdschlüssel: Über einen Fremdschlüssel, der leer sein darf, fielen Zeilen still aus
dem Export. Wo es keinen solchen Weg gibt, steht er in ``regeln.WEGE``; sonst wirft ``modelle`` einen Fehler, damit
ein neues Modell nicht unbemerkt fehlt.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from typing import Any

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.db.models import Q

from apps.common.crypto_inventar import MANDANTEN, MANDANTEN_APPS, PLATTFORMMODELLE
from apps.common.dateiverschluesselung import SCHLUESSEL_ENDUNG

from . import regeln


@dataclass(frozen=True)
class Modell:
    """Ein exportiertes Modell: sein Weg zum Mandanten und welche Datensätze persönlich sind."""

    klasse: type[models.Model]
    #: Lookup zum Mandanten; leer beim Mandanten selbst
    weg: str
    persoenlich: Q | None

    @property
    def label(self) -> str:
        return str(self.klasse._meta.label)

    @property
    def ordner(self) -> str:
        """Ordner unter ``data/``: das Fachmodul (``organisation`` für die gemeinsamen Angaben)."""
        return {"tenants": "organisation"}.get(self.klasse._meta.app_label, self.klasse._meta.app_label)

    @property
    def titel(self) -> str:
        """Bezeichnung in der Mehrzahl, wie sie in der Beschreibung steht."""
        return str(self.klasse._meta.verbose_name_plural)

    def zeilen(self, mandant: models.Model) -> models.QuerySet[Any]:
        """Alle Datensätze dieses Mandanten."""
        return self.klasse._base_manager.filter(**{self.weg or "pk": mandant.pk})

    def felder(self) -> list[models.Field[Any, Any]]:
        """Exportierte Felder in der Reihenfolge des Modells."""
        return [feld for feld in self.klasse._meta.concrete_fields if feldgrund(feld) is None]


def feldgrund(feld: models.Field[Any, Any]) -> str | None:
    """Warum ein Feld fehlt; ``None``, wenn es exportiert wird."""
    label = f"{feld.model._meta.label}.{feld.name}"
    if label in regeln.FELDER_AUSGENOMMEN:
        return regeln.FELDER_AUSGENOMMEN[label]
    if isinstance(feld, models.BinaryField) and feld.name.endswith(SCHLUESSEL_ENDUNG):
        return "eingepackter Datenschlüssel einer Datei; die Datei selbst liegt entschlüsselt im Export"
    return None


def _pflicht(modell: type[models.Model]) -> Iterator[tuple[str, type[models.Model]]]:
    for feld in modell._meta.concrete_fields:
        ziel = feld.related_model
        if feld.is_relation and not feld.null and isinstance(ziel, type):
            yield feld.name, ziel


def mandantenmodelle() -> list[type[models.Model]]:
    """Modelle der Fachmodule und jedes Modell mit direktem Fremdschlüssel auf einen Mandanten, ohne Plattformdaten."""
    wurzeln = {apps.get_model(label) for label in MANDANTEN}
    return [
        modell
        for modell in apps.get_models()
        if modell._meta.label not in PLATTFORMMODELLE
        and (
            modell._meta.app_label in MANDANTEN_APPS
            or any(feld.related_model in wurzeln for feld in modell._meta.concrete_fields)
        )
    ]


def weg_zum_mandanten(modell: type[models.Model]) -> tuple[str, str] | None:
    """(Mandantenmodell, Lookup) über den kürzesten Weg aus Pflicht-Fremdschlüsseln; ``None``, wenn es keinen gibt."""
    if modell._meta.label in MANDANTEN:
        return modell._meta.label, ""
    if vorgabe := regeln.WEGE.get(modell._meta.label):
        ziel: Any = modell
        for teil in vorgabe.split("__"):
            ziel = ziel._meta.get_field(teil).related_model
        return ziel._meta.label, vorgabe
    schlange: deque[tuple[type[models.Model], tuple[str, ...]]] = deque([(modell, ())])
    gesehen = {modell}
    while schlange:
        aktuell, pfad = schlange.popleft()
        for name, ziel in _pflicht(aktuell):
            if ziel._meta.label in MANDANTEN:
                return ziel._meta.label, "__".join((*pfad, name))
            if ziel._meta.app_label in MANDANTEN_APPS and ziel not in gesehen:
                gesehen.add(ziel)
                schlange.append((ziel, (*pfad, name)))
    return None


def persoenlich(modell: type[models.Model]) -> Q | None:
    """
    Bedingung für persönliche Datensätze, auch geerbt: Kommentare, Fassungen und Anlagen eines privaten Dokuments sind so
    privat wie das Dokument.
    """
    eigene = regeln.PERSOENLICH.get(modell._meta.label)
    if eigene is not None:
        return eigene
    for name, ziel in _pflicht(modell):
        if ziel._meta.app_label in MANDANTEN_APPS and ziel is not modell and ziel._meta.label not in MANDANTEN:
            geerbt = persoenlich(ziel)
            if geerbt is not None:
                return mit_vorsatz(geerbt, name)
    return None


def mit_vorsatz(bedingung: Q, vorsatz: str) -> Q:
    """Dieselbe Bedingung, gesehen von einem Modell mit dem Fremdschlüssel ``vorsatz``."""
    neu = Q(_connector=bedingung.connector, _negated=bedingung.negated)
    for teil in bedingung.children:
        neu.children.append(
            mit_vorsatz(teil, vorsatz) if isinstance(teil, Q) else (f"{vorsatz}__{teil[0]}", teil[1])  # type: ignore[index]
        )
    return neu


@cache
def modelle(mandantenmodell: str) -> tuple[Modell, ...]:
    """Exportierte Modelle eines Mandanten (``regeln.ORGANISATION`` oder ``regeln.MANDANT``), der Mandant zuerst."""
    gefunden = []
    for klasse in mandantenmodelle():
        if klasse._meta.label in regeln.AUSGENOMMEN:
            continue
        weg = weg_zum_mandanten(klasse)
        if weg is None:
            raise ImproperlyConfigured(
                f"{klasse._meta.label}: kein Weg zum Mandanten über Pflicht-Fremdschlüssel. Bitte hub/export/regeln.py "
                "ergänzen (WEGE oder mit Grund AUSGENOMMEN)."
            )
        if weg[0] == mandantenmodell:
            gefunden.append(Modell(klasse, weg[1], persoenlich(klasse)))
    return tuple(sorted(gefunden, key=lambda modell: modell.weg != ""))
