# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Datensatz → JSON-Objekt des Exports, einheitlich für alle Modelle.

Jedes Objekt trägt ``type`` (``mandari:<app>.<Modell>``) und alle exportierten Felder unter ihrem Namen; verschlüsselte
Inhalte stehen im Klartext und ohne den Zusatz ``_encrypted``. Verweise sind Kennungen. Zeigt ein Verweis auf Ratsdaten
aus einem anderen Ratsinformationssystem, steht dessen dauerhafte Adresse (``external_id``) daneben, denn die eigene
Kennung gilt nur in dieser Installation.

Entschlüsselt wird Seite für Seite im Arbeitsspeicher. Ein nicht lesbarer Wert hält den Export nicht auf, er steht als
Fehler im Paket (``mandari-export.json``).
"""

from __future__ import annotations

import base64
import datetime
import decimal
import json
import uuid
from collections.abc import Callable, Iterable, Iterator
from functools import cache
from typing import Any, Final

from django.apps import apps
from django.conf import settings
from django.db import models

from apps.common.crypto_registry import ENCRYPTED_FIELDS
from apps.common.encryption import DecryptionError, EncryptedTextField
from apps.common.feldverschluesselung import Unlesbar, UnlesbarJSON

from . import regeln
from .verzeichnis import Modell, mandantenmodelle

#: Datensätze je Abfrage
SEITE: Final = 200
#: Kennzeichen eines Datensatzes, dessen Inhalt nur einer Person gehört
PERSOENLICH: Final = "personal"
_ZUSATZ: Final = "_encrypted"
#: Felder, die an einem persönlichen Datensatz stehen bleiben: wem er gehört und von wann er ist
_INHABER: Final = frozenset(
    [
        "author",
        "membership",
        "created_by",
        "owner",
        "organization",
        "motion",
        "task",
        "termin",
        "created_at",
        "updated_at",
    ]
)


def schluessel(feld: models.Field[Any, Any]) -> str:
    """Name des Felds im Export: ohne ``_encrypted``, denn dort steht der Klartext."""
    return regeln.FELDNAMEN.get(f"{feld.model._meta.label}.{feld.name}", feld.name.removesuffix(_ZUSATZ))


def _zwischentabelle(viele: Any) -> Any:
    """Modell hinter einem Mehrfachverweis."""
    return viele.remote_field.through


def art(modell: type[models.Model]) -> str:
    return f"mandari:{modell._meta.label}"


@cache
def _eigene() -> frozenset[type[models.Model]]:
    return frozenset(mandantenmodelle())


def _eigenes(ziel: type[models.Model]) -> bool:
    """Gehört das Ziel einem Mandanten (und steht damit selbst im Export)?"""
    return ziel in _eigene()


class Abbildung:
    """Bildet die Datensätze eines Modells ab; eine Instanz je Modell und Lauf."""

    def __init__(
        self,
        modell: Modell,
        mandant: models.Model,
        *,
        konten: set[Any],
        dateipfad: Callable[[Any, models.FileField], str | None],
        fehler: Callable[[str, Any, str], None],
    ) -> None:
        self.modell = modell
        self.mandant = mandant
        self.konten = konten
        self.dateipfad = dateipfad
        self.fehler = fehler
        self.persoenliche = 0
        self._felder = modell.felder()
        self._viele = [
            feld
            for feld in modell.klasse._meta.many_to_many
            if _zwischentabelle(feld)._meta.auto_created  # sonst ist die Zwischentabelle selbst ein Modell im Export
        ]
        self._wege = sorted(
            {pfad for eintrag in ENCRYPTED_FIELDS if eintrag.model == modell.label for pfad in eintrag.tenant_paths}
            - {"pk"}
            | ({modell.weg} if modell.weg else set())
        )
        self._namen: dict[tuple[type[models.Model], Any], str] = {}

    # --- Datensätze ------------------------------------------------------------------------------------------------

    def objekte(self) -> Iterator[dict[str, Any]]:
        """Alle Datensätze des Mandanten, in der Reihenfolge ihrer Kennungen."""
        zeilen = self.modell.zeilen(self.mandant)
        kennungen = list(zeilen.order_by("pk").values_list("pk", flat=True))
        privat: set[Any] = set()
        if self.modell.persoenlich is not None:
            privat = set(zeilen.filter(self.modell.persoenlich).values_list("pk", flat=True))
            self.persoenliche = len(privat)
        for start in range(0, len(kennungen), SEITE):
            seite = kennungen[start : start + SEITE]
            objekte = self.laden(seite)
            verweise = self._externe(objekte)
            mengen = self._mengen(seite)
            for objekt in objekte:
                yield self._objekt(objekt, verweise, mengen, privat=objekt.pk in privat)

    def laden(self, kennungen: list[Any]) -> list[Any]:
        """Datensätze mit eingesetztem Mandanten, für alles, was nach den Zeilen noch einmal gelesen wird (Dateien)."""
        objekte = self._laden(kennungen)
        self._mandant_setzen(objekte)
        return objekte

    def _laden(self, kennungen: list[Any]) -> list[Any]:
        basis = self.modell.klasse._base_manager
        try:
            return list(basis.filter(pk__in=kennungen).order_by("pk"))
        except DecryptionError:
            objekte: list[Any] = []
            for kennung in kennungen:
                try:
                    objekte.extend(basis.filter(pk=kennung))
                except DecryptionError:
                    # Ohne die verschlüsselten Felder geladen; jedes davon meldet sich beim Lesen als Fehler
                    objekte.extend(basis.filter(pk=kennung).only(*self._offene_felder()))
            return objekte

    def _offene_felder(self) -> list[str]:
        gesperrt = {eintrag.field for eintrag in ENCRYPTED_FIELDS if eintrag.model == self.modell.label}
        return [feld.name for feld in self.modell.klasse._meta.concrete_fields if feld.name not in gesperrt]

    def _mandant_setzen(self, objekte: list[Any]) -> None:
        """
        Den Mandanten an jedem Datensatz einsetzen, damit das Entschlüsseln ihn nicht je Zeile nachlädt. Zwischenstationen
        (Kommentar → Dokument → Organisation) kommen je Seite in einer Abfrage, nur mit ihren Schlüsseln.
        """
        for weg in self._wege:
            teile = weg.split("__")
            stufe: list[Any] = objekte
            for nummer, teil in enumerate(teile[:-1]):
                if not stufe:
                    break
                feld = type(stufe[0])._meta.get_field(teil)
                kennungen = {getattr(objekt, feld.attname) for objekt in stufe} - {None}
                naechstes = feld.related_model._meta.get_field(teile[nummer + 1])
                gefunden = {
                    ziel.pk: ziel
                    for ziel in feld.related_model._base_manager.filter(pk__in=kennungen).only("pk", naechstes.attname)
                }
                for objekt in stufe:
                    if ziel := gefunden.get(getattr(objekt, feld.attname)):
                        setattr(objekt, teil, ziel)
                stufe = list(gefunden.values())
            for objekt in stufe:
                feld = objekt._meta.get_field(teile[-1])
                if getattr(objekt, feld.attname) == self.mandant.pk:
                    setattr(objekt, teile[-1], self.mandant)

    # --- Verweise --------------------------------------------------------------------------------------------------

    @staticmethod
    def _hat_adresse(ziel: type[models.Model]) -> bool:
        """Ratsdaten mit dauerhafter Adresse (OParl-Kennung des Quellsystems)."""
        return ziel._meta.app_label == "insight_core" and any(
            f.name == "external_id" for f in ziel._meta.concrete_fields
        )

    def _externe(self, objekte: list[Any]) -> dict[tuple[type[models.Model], Any], str]:
        gesucht: dict[type[models.Model], set[Any]] = {}
        for feld in self._felder:
            ziel = feld.related_model
            if feld.is_relation and isinstance(ziel, type) and self._hat_adresse(ziel):
                gesucht.setdefault(ziel, set()).update(getattr(objekt, feld.attname) for objekt in objekte)
        return {
            (ziel, kennung): adresse
            for ziel, kennungen in gesucht.items()
            for kennung, adresse in ziel._base_manager.filter(pk__in=kennungen - {None}).values_list(
                "pk", "external_id"
            )
        }

    def _mengen(self, kennungen: list[Any]) -> dict[str, dict[Any, list[Any]]]:
        """Mehrfachverweise der Seite: Feld → Datensatz → Ziele."""
        ergebnis: dict[str, dict[Any, list[Any]]] = {}
        for feld in self._viele:
            von, nach = feld.m2m_field_name(), feld.m2m_reverse_field_name()
            je: dict[Any, list[Any]] = {}
            paare = (
                _zwischentabelle(feld)
                ._base_manager.filter(**{f"{von}__in": kennungen})
                .order_by("pk")
                .values_list(f"{von}_id", f"{nach}_id")
            )
            ziele = list(paare)
            adressen: dict[Any, str] = {}
            if self._hat_adresse(feld.related_model):
                adressen = dict(
                    feld.related_model._base_manager.filter(pk__in={z for _, z in ziele}).values_list(
                        "pk", "external_id"
                    )
                )
            for quelle, ziel in ziele:
                je.setdefault(quelle, []).append(self._verweis(feld.related_model, ziel, adressen.get(ziel)))
            ergebnis[feld.name] = je
        return ergebnis

    def _verweis(self, ziel: type[models.Model], kennung: Any, adresse: str | None = None) -> Any:
        if ziel._meta.label == settings.AUTH_USER_MODEL:
            self.konten.add(kennung)
            return json_wert(kennung)
        if adresse is not None:
            return {"id": json_wert(kennung), "external_id": adresse}
        if _eigenes(ziel):
            return json_wert(kennung)
        return {"id": json_wert(kennung), "name": self._name(ziel, kennung)}

    def _name(self, ziel: type[models.Model], kennung: Any) -> str:
        """Bezeichnung eines Eintrags aus einem Verzeichnis der Plattform (Rechte, Parteien, Landesprofile)."""
        if (ziel, kennung) not in self._namen:
            objekt: Any = ziel._base_manager.filter(pk=kennung).first()
            self._namen[ziel, kennung] = str(getattr(objekt, "codename", "") or objekt or "")
        return self._namen[ziel, kennung]

    # --- Ein Datensatz ---------------------------------------------------------------------------------------------

    def _objekt(
        self,
        objekt: Any,
        verweise: dict[tuple[type[models.Model], Any], str],
        mengen: dict[str, dict[Any, list[Any]]],
        *,
        privat: bool,
    ) -> dict[str, Any]:
        daten: dict[str, Any] = {"type": art(self.modell.klasse)}
        if privat:
            daten["withheld"] = PERSOENLICH
        for feld in self._felder:
            if privat and not feld.primary_key and feld.name not in _INHABER:
                continue
            daten[schluessel(feld)] = self._feld(objekt, feld, verweise)
        if not privat:
            for name, je in mengen.items():
                daten[name] = je.get(objekt.pk, [])
        return daten

    def _feld(self, objekt: Any, feld: Any, verweise: dict[tuple[type[models.Model], Any], str]) -> Any:
        try:
            if feld.is_relation:
                kennung = getattr(objekt, feld.attname)
                ziel = feld.related_model
                return None if kennung is None else self._verweis(ziel, kennung, verweise.get((ziel, kennung)))
            if isinstance(feld, models.FileField):
                return self.dateipfad(objekt, feld) if getattr(objekt, feld.name) else None
            if isinstance(feld, EncryptedTextField):
                return getattr(objekt, f"get_{feld.name.replace(_ZUSATZ, '')}_decrypted")()
            wert = getattr(objekt, feld.attname)
        except (DecryptionError, ValueError):
            wert = Unlesbar("")
        if isinstance(wert, Unlesbar | UnlesbarJSON):
            self.fehler(self.modell.label, objekt.pk, schluessel(feld))
            return None
        return json_wert(wert)


def json_wert(wert: Any) -> Any:
    """Python-Wert als JSON-Wert: Zeiten nach ISO 8601 (UTC), Dezimalzahlen und Kennungen als Text."""
    if wert is None or isinstance(wert, bool | int | float | str | list | dict):
        return str(wert) if isinstance(wert, str) else wert
    if isinstance(wert, datetime.datetime):
        return wert.astimezone(datetime.UTC).isoformat().replace("+00:00", "Z") if wert.tzinfo else wert.isoformat()
    if isinstance(wert, datetime.date | datetime.time):
        return wert.isoformat()
    if isinstance(wert, decimal.Decimal | uuid.UUID):
        return str(wert)
    if isinstance(wert, bytes | memoryview):
        return base64.b64encode(bytes(wert)).decode("ascii")
    return str(wert)


def zeile(daten: Any) -> bytes:
    """Ein JSON-Wert in einer Zeile, UTF-8."""
    return json.dumps(daten, ensure_ascii=False, separators=(",", ":"), default=json_wert).encode("utf-8")


def liste(objekte: Iterable[Any]) -> Iterator[bytes]:
    """JSON-Liste mit einem Eintrag je Zeile: gewöhnliches JSON und zugleich zeilenweise lesbar."""
    yield b"["
    trenner = b"\n"
    for objekt in objekte:
        yield trenner + zeile(objekt)
        trenner = b",\n"
    yield b"\n]\n"


# --- Beschreibung ---------------------------------------------------------------------------------------------------


def _json_typ(feld: Any) -> dict[str, Any]:
    if feld.is_relation:
        ziel = feld.related_model
        if ziel._meta.label == settings.AUTH_USER_MODEL or _eigenes(ziel):
            zahl = isinstance(ziel._meta.pk, models.IntegerField)
            return {"type": "integer" if zahl else "string", "description": f"Kennung: {ziel._meta.verbose_name}"}
        return {"type": "object", "description": f"Verweis auf {ziel._meta.verbose_name}"}
    if isinstance(feld, models.FileField):
        return {"type": "string", "description": "Pfad der Datei in diesem Paket"}
    for klassen, angabe in (
        (models.BooleanField, {"type": "boolean"}),
        ((models.DecimalField, models.UUIDField), {"type": "string"}),
        ((models.IntegerField, models.AutoField), {"type": "integer"}),
        (models.FloatField, {"type": "number"}),
        (models.DateTimeField, {"type": "string", "format": "date-time"}),
        (models.DateField, {"type": "string", "format": "date"}),
        (models.TimeField, {"type": "string", "format": "time"}),
        (models.JSONField, {}),
    ):
        if isinstance(feld, klassen):
            return dict(angabe)
    return {"type": "string"}


def schema(modell: Modell) -> dict[str, Any]:
    """JSON-Schema der Objekte eines Modells, aus dem Modell selbst: Bezeichnungen, Auswahlwerte, Typen."""
    eigenschaften: dict[str, Any] = {"type": {"const": art(modell.klasse)}}
    for feld in modell.felder():
        angabe = _json_typ(feld)
        angabe["title"] = str(feld.verbose_name)
        if feld.help_text:
            angabe["description"] = " ".join(filter(None, (angabe.get("description"), str(feld.help_text))))
        if feld.choices and not feld.is_relation:
            werte = dict(feld.flatchoices)
            if feld.blank and not feld.null:
                werte.setdefault("", "keine Angabe")
            angabe["oneOf"] = [{"const": wert, "title": str(name)} for wert, name in werte.items()]
        leer = feld.null or isinstance(feld, models.FileField)
        eigenschaften[schluessel(feld)] = {"anyOf": [angabe, {"type": "null"}]} if leer else angabe
    for viele in modell.klasse._meta.many_to_many:
        if _zwischentabelle(viele)._meta.auto_created:
            eigenschaften[viele.name] = {"type": "array", "title": str(viele.verbose_name)}
    if modell.persoenlich is not None:
        eigenschaften["withheld"] = {
            "const": PERSOENLICH,
            "description": "Nur für eine Person bestimmt; der Inhalt fehlt hier und steht im Export dieser Person",
        }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:mandari:export:1:{modell.label}",
        "title": str(modell.klasse._meta.verbose_name),
        "type": "object",
        "required": ["type"],
        "properties": eigenschaften,
    }


def konten(kennungen: Iterable[Any]) -> Iterator[dict[str, Any]]:
    """Name und Adresse der Konten, auf die exportierte Datensätze verweisen; ohne Anmeldedaten."""
    modell = apps.get_model(settings.AUTH_USER_MODEL)
    alle = sorted(kennungen, key=str)
    for start in range(0, len(alle), SEITE):
        for konto in modell._base_manager.filter(pk__in=alle[start : start + SEITE]).order_by("pk"):
            yield {
                "type": "mandari:accounts.User",
                "id": json_wert(konto.pk),
                "first_name": str(konto.first_name),
                "last_name": str(konto.last_name),
                "email": str(konto.email),
            }
