"""
Base OParl Entity Model

Pydantic base class for all processed OParl entities.
"""

import math
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
)

from .enums import OParlType


def speicherbar(wert: Any) -> Any:
    """
    Wert aus einer Antwort der Quelle, wie PostgreSQL ihn speichern kann.

    Nullzeichen und einzelne Surrogate fallen aus Texten heraus (beides kommt in Texten aus PDF-Dateien vor), ``NaN``
    und unendliche Zahlen gelten als nicht angegeben. Ein einziges solches Zeichen ließ sonst das ganze Objekt aus.
    Unveränderte Werte bleiben dieselben Objekte.
    """
    if isinstance(wert, str):
        if "\x00" in wert:
            wert = wert.replace("\x00", "")
        if wert.isascii():
            return wert
        try:
            wert.encode("utf-8")
        except UnicodeEncodeError:
            return wert.encode("utf-8", "ignore").decode("utf-8")
        return wert
    if isinstance(wert, float):
        return wert if math.isfinite(wert) else None
    if isinstance(wert, dict):
        neu = {speicherbar(schluessel): speicherbar(inhalt) for schluessel, inhalt in wert.items()}
        gleich = len(neu) == len(wert) and all(neu.get(k, neu) is v for k, v in wert.items())
        return wert if gleich else neu
    if isinstance(wert, list):
        liste = [speicherbar(eintrag) for eintrag in wert]
        return wert if all(a is b for a, b in zip(liste, wert, strict=True)) else liste
    return wert


class ProcessedEntity(BaseModel):
    """
    Base class for all processed OParl entities.

    Quellen liefern Felder oft anders als in der Spezifikation: ``null`` statt eines Textes, eine Liste statt eines
    Werts, einen Text, der länger ist als die Spalte. Ein solches Feld gilt als nicht angegeben (``_nachsichtig``),
    damit nicht die ganze Sitzung oder Vorlage im Bestand fehlt; die Angabe der Quelle bleibt in ``raw_json``.
    """

    model_config = ConfigDict(coerce_numbers_to_str=True, validate_assignment=True)

    #: Längster Text je Feld (Spalten in ``ingestor/src/storage/models.py``); längere werden gekürzt
    LAENGEN: ClassVar[Mapping[str, int]] = {}
    #: Adressen: Eine gekürzte Adresse zeigt woandershin, deshalb gilt eine zu lange als nicht angegeben
    ADRESSEN: ClassVar[frozenset[str]] = frozenset({"website", "access_url", "download_url", "email"})
    #: Wert für ein unlesbares Feld, wenn der Vorgabewert zu großzügig wäre
    BEI_UNLESBAR: ClassVar[Mapping[str, Any]] = {}

    id: UUID
    external_id: str
    oparl_type: OParlType
    raw_json: dict[str, Any]
    body_external_id: str | None = None
    oparl_created: datetime | None = None
    oparl_modified: datetime | None = None

    # Extracted nested entities
    nested_entities: list["ProcessedEntity"] = Field(default_factory=list)

    # Extracted references (external IDs)
    references: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("*", mode="wrap")
    @classmethod
    def _nachsichtig(cls, wert: Any, pruefen: ValidatorFunctionWrapHandler, info: ValidationInfo) -> Any:
        """Unlesbare Angabe eines Feldes durch seinen Vorgabewert ersetzen; Pflichtfelder bleiben streng."""
        name = info.field_name or ""
        feld = cls.model_fields[name]
        try:
            ergebnis = pruefen(speicherbar(wert))
        except ValidationError:
            if feld.is_required():
                raise
            if wert is not None and name in cls.BEI_UNLESBAR:
                return cls.BEI_UNLESBAR[name]
            return feld.get_default(call_default_factory=True)
        laenge = cls.LAENGEN.get(name)
        if laenge is None or not isinstance(ergebnis, str) or len(ergebnis) <= laenge:
            return ergebnis
        return None if name in cls.ADRESSEN else ergebnis[: laenge - 3] + "..."
