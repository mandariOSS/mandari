# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anlagen lesen und schreiben über ihren Inhalt (Issue #1695, Entscheidung 4 vom 05.12.2026).

Den Dateiinhalt hält ``SessionFileBlob`` (Speicherkonzept #226: je Mandant einmal abgelegt), verschlüsselt mit einem
Datenschlüssel je Datei (``apps/common/dateiverschluesselung.py``). ``SessionFile.file`` nennt nur dessen
Speichernamen. Damit jede Stelle, die eine Anlage liest (Auslieferung, OParl, Sitzungsmappe, Suche), Klartext bekommt,
ohne den Inhalt zu kennen, liest das Feld über ihn:

- ``open()``, ``read()``, ``chunks()``, ``size``: Inhalt mit diesem Speichernamen suchen und über sein Feld
  entschlüsselt lesen. Ohne passenden Inhalt ist die Datei Altbestand aus der Zeit vor der Versionierung im
  Klartext; ``manage.py dateien_verschluesseln`` erfasst und verschlüsselt ihn (``inhalte_erfassen``).
- ``save()`` (auch ``SessionFile(file=…)`` beim Speichern): legt den Inhalt über
  ``file_version_service.store_content`` ab (dedupliziert, verschlüsselt) und nennt dessen Speichernamen.
- ``delete()``: löst nur den Verweis; die Datei gehört dem Inhalt und verschwindet mit ihm.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any, cast

from django.core.files.base import File
from django.db import models
from django.db.models.fields.files import FieldFile

from apps.common.dateiverschluesselung import (
    MAGIE,
    DateiNichtLesbarError,
    VerschluesselteDatei,
    ist_verschluesselt,
    klein_in_den_speicher,
)

if TYPE_CHECKING:
    from apps.session.models import SessionFileBlob


def _klartext_pruefen(roh: File[Any], name: str) -> None:
    """
    Altbestand ist Klartext. Eine verschlüsselte Datei ohne Inhaltseintrag (ihr Datenschlüssel ist weg) wird nie als
    Klartext ausgeliefert, sondern ist nicht lesbar (Download und OParl: 404).
    """
    kopf = roh.read(len(MAGIE))
    roh.seek(0)
    if ist_verschluesselt(kopf):
        roh.close()
        raise DateiNichtLesbarError(f"{name}: verschlüsselte Datei ohne Inhaltseintrag")


class InhaltsverweisDatei(FieldFile):
    """Datei einer Anlage: gelesen und geschrieben über ihren Inhalt (``SessionFileBlob``)."""

    _file: Any

    def inhalt(self) -> SessionFileBlob | None:
        """Der Inhalt mit diesem Speichernamen beim Mandanten der Anlage (gelöschte zählen nicht)."""
        from apps.session.models import SessionFileBlob

        if not self.name:
            return None
        return (
            SessionFileBlob.objects.filter(
                tenant_id=cast(Any, self.instance).tenant_id, file=self.name, purged_at__isnull=True
            )
            .order_by("created_at")
            .first()
        )

    # --- Lesen -----------------------------------------------------------------------------------------------------

    def _klartext(self, *, streamen: bool = False) -> File[Any]:
        """Klartext über den Inhalt; ohne ``streamen`` eine kleine Datei ganz im Speicher (wie ``VerschluesselteDatei``)."""
        cast(Any, self)._require_file()
        inhalt = self.inhalt()
        if inhalt is None:
            # Altbestand ohne Inhaltseintrag: Klartext, bis dateien_verschluesseln ihn erfasst
            roh = self.storage.open(str(self.name), "rb")
            _klartext_pruefen(roh, str(self.name))
            return roh if streamen else klein_in_den_speicher(roh)
        datei = cast(VerschluesselteDatei, inhalt.file)
        return datei._klartext(streamen=streamen)

    def lesen(self) -> File[Any]:
        """Eigener Lesezugriff auf den Klartext (neuer Handle je Aufruf, abschnittsweise); der Aufrufer schließt ihn."""
        return self._klartext(streamen=True)

    def _get_file(self) -> Any:
        if getattr(self, "_file", None) is None:
            self._file = self._klartext()
        return self._file

    def _set_file(self, file: Any) -> None:
        self._file = file

    def _del_file(self) -> None:
        del self._file

    file = property(_get_file, _set_file, _del_file)

    def open(self, mode: str | None = "rb", *args: Any, **kwargs: Any) -> InhaltsverweisDatei:
        mode = mode or "rb"
        if "w" in mode or "a" in mode or "+" in mode:
            raise ValueError("Anlagen werden über save() geschrieben, nicht über open().")
        if getattr(self, "_file", None) is None or getattr(self._file, "closed", False):
            self._file = self._klartext()
        else:
            self._file.seek(0)
        return self

    @property
    def size(self) -> int:
        """Größe des Klartexts: aus dem Inhalt, ohne die Datei zu öffnen."""
        cast(Any, self)._require_file()
        if not self._committed:
            return int(self.file.size)
        inhalt = self.inhalt()
        if inhalt is not None:
            return int(inhalt.size)
        return int(self.storage.size(str(self.name)))

    # --- Schreiben -------------------------------------------------------------------------------------------------

    def save(self, name: str, content: Any, save: bool = True) -> None:
        from apps.session.services import file_version_service

        inhalt = file_version_service.store_content(cast(Any, self.instance).tenant, content, name)
        self.name = str(inhalt.file.name)
        setattr(self.instance, self.field.attname, self.name)
        self._committed = True
        self._file = None
        if save:
            self.instance.save()

    def delete(self, save: bool = True) -> None:
        """Nur den Verweis lösen: Die Datei gehört dem Inhalt (``collect_garbage`` räumt sie, wenn nichts mehr auf ihn zeigt)."""
        from apps.session.services import file_version_service

        if not self:
            return
        name = str(self.name)
        if getattr(self, "_file", None) is not None:
            self.close()
            del self.file
        self.name = None
        setattr(self.instance, self.field.attname, self.name)
        self._committed = False
        if save:
            self.instance.save()
        file_version_service.release_storage_names([name])


class InhaltsverweisFeld(models.FileField):
    """
    Dateifeld einer Anlage ohne eigenen Inhalt (``crypto_registry.DATEI_VERWEISE``): nennt den Speichernamen des
    verschlüsselten Inhalts und liest und schreibt über ihn.
    """

    attr_class = InhaltsverweisDatei
    description = "Verweis auf einen verschlüsselt gespeicherten Dateiinhalt"

    #: Das verschlüsselte Dateifeld, über das gelesen wird (``crypto_registry.DATEI_VERWEISE``)
    verweis_ziel = "session.SessionFileBlob.file"

    @staticmethod
    def inhalte_erfassen(*, trocken: bool) -> Counter[str]:
        """Altbestand ohne Inhaltseintrag erfassen (für ``dateien_verschluesseln``); Zähler je Befund."""
        from apps.session.services import file_version_service

        return file_version_service.capture_unversioned(trocken=trocken)
