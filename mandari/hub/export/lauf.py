# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ein Gesamtexport als Folge von Bytes: Datensätze, Dateien, Beiträge der Fachmodule, Beschreibung, Prüfsummen.

Alle Datensätze stammen aus einem einzigen Stand der Datenbank, damit Verweise zueinander passen. Die Dateien folgen
danach, außerhalb dieser Transaktion: Sie zu lesen dauert, und so lange soll kein alter Stand festgehalten werden. Was
zwischendurch verschwindet, steht als Fehler im Paket.

Nichts davon liegt je im Klartext auf der Platte: Der Aufrufer verschlüsselt den Strom, bevor er ihn ablegt.
"""

from __future__ import annotations

import json
import logging
import posixpath
import tomllib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any, Final

from django.conf import settings
from django.db import connection, models, transaction
from django.template.loader import render_to_string
from django.utils.text import slugify

from apps.common.dateiverschluesselung import DateiNichtLesbarError
from apps.common.encryption import DecryptionError
from apps.common.module import entdecken

from . import abbildung, regeln
from .paket import Paket
from .verzeichnis import Modell, feldgrund, modelle

logger = logging.getLogger(__name__)

#: Fassung des Formats (``docs/EXPORTFORMAT.md``): Die erste Zahl wächst, wenn Vorhandenes sich ändert oder entfällt
FORMATVERSION: Final = "1.0"
STUECK: Final = 1024 * 1024
#: Datensätze, deren Dateien zusammen geladen werden
_DATEISEITE: Final = 50


@dataclass(frozen=True)
class Beitrag:
    """Was ein Fachmodul über die Datensätze hinaus beiträgt (Tabellen, PDF/A, Stand der offenen Schnittstelle)."""

    mandantenmodell: str
    ordner: str
    titel: str
    beschreibung: str
    schreiben: Callable[[Lauf, str], Iterator[bytes]]


_BEITRAEGE: list[Beitrag] = []


def beitrag(
    mandantenmodell: str, ordner: str, titel: str, beschreibung: str
) -> Callable[[Callable[[Lauf, str], Iterator[bytes]]], Callable[[Lauf, str], Iterator[bytes]]]:
    """
    Beitrag eines Fachmoduls anmelden (Modul ``gesamtexport`` einer App). Die Funktion bekommt den Lauf und den Ordner
    unter ``data/`` und liefert die Bytes ihrer Dateien (``lauf.paket.nutzdatei``).
    """

    def anmelden(schreiben: Callable[[Lauf, str], Iterator[bytes]]) -> Callable[[Lauf, str], Iterator[bytes]]:
        _BEITRAEGE.append(Beitrag(mandantenmodell, ordner, titel, beschreibung, schreiben))
        return schreiben

    return anmelden


def beitraege(mandantenmodell: str) -> list[Beitrag]:
    entdecken("gesamtexport")
    return [eintrag for eintrag in _BEITRAEGE if eintrag.mandantenmodell == mandantenmodell]


@cache
def mandari_version() -> str:
    """Version aus ``pyproject.toml``; leer, wenn die Datei im Image fehlt."""
    try:
        angaben = tomllib.loads((Path(settings.BASE_DIR) / "pyproject.toml").read_text(encoding="utf-8"))
    except OSError:
        return ""
    return str(angaben.get("project", {}).get("version", ""))


def paketname(name: str, zeitpunkt: datetime) -> str:
    """Name des Ordners im Archiv und des Archivs selbst (ohne Endung)."""
    return f"mandari-export-{slugify(name)[:60] or 'mandant'}-{zeitpunkt:%Y-%m-%d}"


@contextmanager
def _ein_stand() -> Iterator[None]:
    """Alle Abfragen darin sehen denselben Stand der Datenbank (PostgreSQL: ``REPEATABLE READ``)."""
    aussen = not connection.in_atomic_block
    with transaction.atomic():
        if aussen and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        yield


@dataclass
class Zeile:
    """Was über ein Modell in der Beschreibung steht."""

    modell: Modell
    datei: str
    schema: str
    datensaetze: int = 0
    persoenliche: int = 0
    dateien: int = 0


@dataclass
class Lauf:
    """Ein Export. ``paketdaten()`` liefert das Paket; danach stehen Zahlen und Fehler fest."""

    #: Organisation oder Sitzungsdienst-Mandant (Any: die Beiträge der Apps filtern mit ihrem eigenen Mandantenmodell)
    mandant: Any
    zeitpunkt: datetime
    name: str
    mit_pruefprotokoll: bool = True
    #: Wird nach jedem Schritt mit dem Anteil (0–100) gerufen
    fortschritt: Callable[[int], None] = lambda anteil: None
    fehler: list[dict[str, str]] = field(default_factory=list)
    zeilen: list[Zeile] = field(default_factory=list)
    beigetragen: list[tuple[Beitrag, int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.mandantenmodell = self.mandant._meta.label
        self.paket = Paket(paketname(self.name, self.zeitpunkt), self.zeitpunkt)
        self._pfade: dict[str, str] = {}
        self._dateien: list[tuple[abbildung.Abbildung, Zeile, list[tuple[Any, str, str]]]] = []
        self._konten: set[Any] = set()

    @property
    def datensaetze(self) -> int:
        return sum(zeile.datensaetze for zeile in self.zeilen)

    def fehlt(self, objekt: str, kennung: Any, grund: str) -> None:
        """Etwas konnte nicht (vollständig) in den Export; es steht mit Grund in der Beschreibung."""
        self.fehler.append({"object": objekt, "id": str(kennung), "reason": grund})

    # --- Ablauf ----------------------------------------------------------------------------------------------------

    def paketdaten(self) -> Iterator[bytes]:
        with _ein_stand():
            for modell in modelle(self.mandantenmodell):
                if not self.mit_pruefprotokoll and modell.label in regeln.PRUEFPROTOKOLLE:
                    continue
                yield from self._datensaetze(modell)
            yield from self.paket.nutzdatei("konten.json", abbildung.liste(abbildung.konten(self._konten)))
        self.fortschritt(30)
        yield from self._alle_dateien()
        self.fortschritt(70)
        for eintrag in beitraege(self.mandantenmodell):
            vorher = self.paket.dateien
            yield from eintrag.schreiben(self, eintrag.ordner)
            if self.paket.dateien > vorher:
                self.beigetragen.append((eintrag, self.paket.dateien - vorher))
        self.fortschritt(95)
        yield from self._beschreiben()

    def _datensaetze(self, modell: Modell) -> Iterator[bytes]:
        name = modell.klasse.__name__
        zeile = Zeile(modell, f"{modell.ordner}/{name}.json", f"schema/{modell.ordner}/{name}.schema.json")
        dateien: list[tuple[Any, str, str]] = []

        def dateipfad(objekt: Any, feld: models.FileField) -> str | None:
            return self._dateipfad(modell, objekt, feld, dateien)

        abb = abbildung.Abbildung(
            modell,
            self.mandant,
            konten=self._konten,
            dateipfad=dateipfad,
            fehler=lambda objekt, pk, feld: self.fehlt(objekt, pk, f"{feld}: nicht lesbar"),
        )

        def zaehlen(objekte: Iterable[Any]) -> Iterator[Any]:
            for objekt in objekte:
                zeile.datensaetze += 1
                yield objekt

        yield from self.paket.nutzdatei(zeile.datei, abbildung.liste(zaehlen(abb.objekte())))
        yield from self.paket.beschreibung(zeile.schema, _json(abbildung.schema(modell)))
        zeile.persoenliche = abb.persoenliche
        self.zeilen.append(zeile)
        if dateien:
            self._dateien.append((abb, zeile, dateien))

    # --- Dateien ---------------------------------------------------------------------------------------------------

    def _dateipfad(
        self, modell: Modell, objekt: Any, feld: models.FileField, dateien: list[tuple[Any, str, str]]
    ) -> str | None:
        """
        Pfad einer Datei im Paket, unter ihrem ursprünglichen Namen. Verweisen mehrere Datensätze auf denselben Inhalt
        (Anlage und ihre Fassungen), liegt er einmal im Paket.
        """
        if getattr(objekt, "purged_at", None):
            return None
        speichername = str(getattr(objekt, feld.name).name)
        if speichername not in self._pfade:
            endung = posixpath.splitext(speichername)[1].lower()
            name = next((str(wert) for n in ("filename", "name") if (wert := getattr(objekt, n, ""))), "")
            name = name or posixpath.basename(speichername)
            if not name.lower().endswith(endung):
                name += endung
            pfad = self.paket.freier_pfad(f"{modell.ordner}/dateien/{modell.klasse.__name__}", name)
            self._pfade[speichername] = f"data/{pfad}"
            dateien.append((objekt.pk, feld.name, pfad))
        return self._pfade[speichername]

    def _alle_dateien(self) -> Iterator[bytes]:
        gesamt = sum(len(dateien) for _, _, dateien in self._dateien)
        fertig = 0
        for abb, zeile, dateien in self._dateien:
            for start in range(0, len(dateien), _DATEISEITE):
                seite = dateien[start : start + _DATEISEITE]
                objekte = {objekt.pk: objekt for objekt in abb.laden([pk for pk, _, _ in seite])}
                for pk, feld, pfad in seite:
                    yield from self._datei(zeile, objekte.get(pk), pk, feld, pfad)
                fertig += len(seite)
                self.fortschritt(30 + 40 * fertig // gesamt)

    def _datei(self, zeile: Zeile, objekt: Any, pk: Any, feld: str, pfad: str) -> Iterator[bytes]:
        label = zeile.modell.label
        try:
            if objekt is None:
                raise FileNotFoundError
            datei = getattr(objekt, feld)
            handle = datei.lesen() if hasattr(datei, "lesen") else datei.storage.open(datei.name, "rb")
        except FileNotFoundError:
            self.fehlt(label, pk, f"data/{pfad}: Datei nicht vorhanden")
            return
        except (DateiNichtLesbarError, DecryptionError):
            self.fehlt(label, pk, f"data/{pfad}: Datei nicht lesbar")
            return

        def stuecke() -> Iterator[bytes]:
            try:
                while stueck := handle.read(STUECK):
                    yield stueck
            except DateiNichtLesbarError:
                # Mitten in der Datei beschädigt: Was bis dahin lesbar war, bleibt im Paket
                self.fehlt(label, pk, f"data/{pfad}: Datei beschädigt, nur teilweise enthalten")

        with handle:
            yield from self.paket.nutzdatei(pfad, stuecke(), handle.size)
        zeile.dateien += 1

    # --- Beschreibung ----------------------------------------------------------------------------------------------

    def _ausgelassen(self) -> tuple[dict[str, str], dict[str, str]]:
        """Modelle und Felder dieses Mandanten, die nicht im Paket stehen, mit Grund."""
        felder = {
            f"{zeile.modell.label}.{feld.name}": grund
            for zeile in self.zeilen
            for feld in zeile.modell.klasse._meta.concrete_fields
            if (grund := feldgrund(feld))
        }
        vorsatz = "session." if self.mandantenmodell == regeln.MANDANT else ("work.", "tenants.", "common.")
        ohne = {label: grund for label, grund in regeln.AUSGENOMMEN.items() if label.startswith(vorsatz)}
        if not self.mit_pruefprotokoll:
            ohne |= {label: regeln.OHNE_PRUEFPROTOKOLL for label in regeln.PRUEFPROTOKOLLE if label.startswith(vorsatz)}
        return ohne, felder

    def _beschreiben(self) -> Iterator[bytes]:
        ohne_modelle, ohne_felder = self._ausgelassen()
        angaben = {
            "format": "mandari-export",
            "version": FORMATVERSION,
            "documentation": "https://docs.mandari.de/exportformat/",
            "created_at": abbildung.json_wert(self.zeitpunkt),
            "created_with": f"mandari {mandari_version()}".strip(),
            "tenant": {"type": abbildung.art(type(self.mandant)), "id": str(self.mandant.pk), "name": self.name},
            "models": [
                {
                    "type": abbildung.art(zeile.modell.klasse),
                    "title": zeile.modell.titel,
                    "file": f"data/{zeile.datei}",
                    "schema": zeile.schema,
                    "records": zeile.datensaetze,
                    "withheld": zeile.persoenliche,
                    "files": zeile.dateien,
                }
                for zeile in self.zeilen
            ],
            "additions": [
                {"folder": f"data/{eintrag.ordner}", "title": eintrag.titel, "files": anzahl}
                for eintrag, anzahl in self.beigetragen
            ],
            "omitted_models": ohne_modelle,
            "omitted_fields": ohne_felder,
            "errors": self.fehler,
        }
        yield from self.paket.beschreibung("mandari-export.json", _json(angaben))
        yield from self.paket.beschreibung(
            "LIESMICH.html",
            render_to_string(
                "export/liesmich.html",
                {
                    "lauf": self,
                    "version": FORMATVERSION,
                    "erzeugt_mit": angaben["created_with"],
                    "bereiche": _bereiche(self.zeilen),
                    "ohne_modelle": ohne_modelle,
                    "ohne_felder": ohne_felder,
                },
            ),
        )
        yield from self.paket.abschluss(
            {
                "Source-Organization": self.name,
                "External-Description": f"Gesamtexport aus mandari, Format mandari-export {FORMATVERSION}",
                "External-Identifier": str(self.mandant.pk),
                "Bag-Software-Agent": str(angaben["created_with"]),
            }
        )


_BEREICHE: Final = {"organisation": "Organisation und Mitglieder", "work": "Work", "session": "Session"}


def _bereiche(zeilen: Iterable[Zeile]) -> list[tuple[str, list[Zeile]]]:
    """Nicht leere Modelle nach Bereich, wie sie in der LIESMICH stehen."""
    gruppen: dict[str, list[Zeile]] = {}
    for zeile in zeilen:
        if zeile.datensaetze:
            gruppen.setdefault(_BEREICHE.get(zeile.modell.ordner, zeile.modell.ordner), []).append(zeile)
    return [(titel, sorted(eintraege, key=lambda z: z.modell.titel.lower())) for titel, eintraege in gruppen.items()]


def _json(angaben: Any) -> str:
    return json.dumps(angaben, ensure_ascii=False, indent=2, default=abbildung.json_wert) + "\n"
