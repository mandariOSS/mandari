# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen im Mandanten (Issue #1883): Objekte einer Organisation (Work) oder Verwaltung (Session) laden.

Statt den Filter an jeder Stelle selbst zu schreiben, nennt eine Ansicht nur den Mandanten::

    fuer_organisation(Motion, self.organization).filter(status="draft")
    hole_oder_404(SessionProtocolCorrection, self.tenant, correction_id)

Den Weg vom Modell zum Mandanten (``protocol__meeting__tenant``) leiten die Funktionen aus den Fremdschlüsseln ab. Ein
unbekanntes und ein fremdes Objekt ergeben dasselbe: 404. ``test_mandantenfilter.py`` lässt Zugriffe per Kennung ohne
Mandanten in Ansichten, Schnittstellen und Befehlen nicht zu; Anleitung: ``docs/MANDANTENTRENNUNG.md``.
"""

from __future__ import annotations

from functools import cache
from typing import Any

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models
from django.http import Http404

#: Modelle, die selbst Mandant sind
MANDANTEN = ("tenants.Organization", "session.SessionTenant")
#: So heißt der Fremdschlüssel auf den Mandanten; bei mehreren (Empfänger einer Freigabe) gilt dieser
_NAMEN = ("organization", "tenant")
#: So viele Fremdschlüssel weit sucht ``mandantenpfad``
_TIEFE = 5


def ist_mandant(modell: type[models.Model]) -> bool:
    return modell._meta.label in MANDANTEN


def _mandanten() -> list[Any]:
    """Die Mandantenmodelle dieser Installation (Work oder Session kann fehlen)."""
    return [modell for modell in apps.get_models() if ist_mandant(modell)]


def _pflichtbezuege(modell: type[models.Model]) -> list[Any]:
    """Fremdschlüssel, die immer gesetzt sind. Ein leerer (``responsible``) sagt nicht, wem die Zeile gehört."""
    return [
        f for f in modell._meta.concrete_fields if f.is_relation and not f.null and isinstance(f.related_model, type)
    ]


@cache
def mandantenpfad(modell: type[models.Model], mandant: type[models.Model]) -> str | None:
    """
    Weg über Fremdschlüssel vom Modell zum Mandanten, etwa ``meeting__tenant``; ``None``, wenn es keinen gibt.

    Es gilt der kürzeste Weg über Pflichtfelder, unter gleich langen der über ``organization`` bzw. ``tenant``. Führen
    zwei gleichwertige hin (Teilnahme: Person und Termin), nennt das Modell den richtigen als ``mandanten_pfad``; so
    steht es auch an Modellen mit verschlüsselten Feldern. Gehört eine Zeile nur manchmal einem Mandanten (Mail im
    Postausgang), gilt sein eigenes, leer erlaubtes Feld ``organization`` oder ``tenant``.
    """
    eigener = getattr(modell, "mandanten_pfad", None)
    if eigener and _ziel(modell, eigener) is mandant:
        return str(eigener)
    if pfad := _pflichtpfad(modell, mandant):
        return pfad
    if eigener or any(_pflichtpfad(modell, anderer) for anderer in _mandanten() if anderer is not mandant):
        return None
    return next((f.name for f in modell._meta.concrete_fields if f.name in _NAMEN and f.related_model is mandant), None)


@cache
def _pflichtpfad(modell: type[models.Model], mandant: type[models.Model]) -> str | None:
    rand: list[tuple[type[models.Model], str]] = [(modell, "")]
    gesehen = {modell}
    for _ in range(_TIEFE):
        treffer: list[tuple[bool, str]] = []
        naechste = []
        for quelle, pfad in rand:
            for feld in _pflichtbezuege(quelle):
                weg = f"{pfad}__{feld.name}" if pfad else feld.name
                if feld.related_model is mandant:
                    treffer.append((feld.name not in _NAMEN, weg))
                elif feld.related_model not in gesehen:
                    naechste.append((feld.related_model, weg))
        if treffer:
            treffer.sort()
            if len(treffer) > 1 and treffer[0][0] == treffer[1][0]:
                raise ImproperlyConfigured(
                    f"{modell._meta.label}: mehrere Wege zu {mandant._meta.label} ({treffer[0][1]}, {treffer[1][1]}). "
                    "Den richtigen als mandanten_pfad am Modell nennen."
                )
            return treffer[0][1]
        gesehen |= {ziel for ziel, _ in naechste}
        rand = naechste
    return None


def _ziel(modell: type[models.Model], pfad: str) -> type[models.Model] | None:
    """Modell am Ende eines Wegs über Fremdschlüssel."""
    ziel: Any = modell
    for teil in pfad.split("__"):
        ziel = ziel._meta.get_field(teil).related_model
    return ziel if isinstance(ziel, type) else None


def mandantenmodelle() -> dict[type[models.Model], tuple[type[models.Model], ...]]:
    """Alle Modelle, deren Zeilen einem Mandanten gehören, mit ihren Mandanten."""
    ergebnis = {}
    for modell in apps.get_models():
        if ist_mandant(modell):
            continue
        ziele = tuple(mandant for mandant in _mandanten() if mandantenpfad(modell, mandant) is not None)
        if ziele:
            ergebnis[modell] = ziele
    return ergebnis


def fuer_organisation[M: models.Model](
    quelle: type[M] | models.QuerySet[M], mandant: models.Model
) -> models.QuerySet[M]:
    """Die Zeilen des Modells oder der Abfrage, die dieser Organisation oder Verwaltung gehören."""
    abfrage = quelle if isinstance(quelle, models.QuerySet) else quelle._default_manager.all()
    pfad = mandantenpfad(abfrage.model, type(mandant))
    if pfad is None:
        raise ImproperlyConfigured(f"{abfrage.model._meta.label} hat keinen Bezug zu {type(mandant)._meta.label}.")
    return abfrage.filter(**{pfad: mandant})


def hole_oder_404[M: models.Model](
    quelle: type[M] | models.QuerySet[M], mandant: models.Model, kennung: Any, **bezug: Any
) -> M:
    """
    Objekt mit der Kennung in diesem Mandanten, sonst 404: unbekannt, fremd oder keine gültige Kennung.

    ``bezug`` grenzt weiter ein, etwa ``meeting=meeting`` für einen Tagesordnungspunkt dieser Sitzung.
    """
    abfrage = fuer_organisation(quelle, mandant)
    try:
        objekt = abfrage.filter(pk=kennung, **bezug).first()
    except (ValidationError, ValueError, TypeError):
        objekt = None
    if objekt is None:
        raise Http404(f"{abfrage.model._meta.verbose_name} nicht gefunden.")
    return objekt
