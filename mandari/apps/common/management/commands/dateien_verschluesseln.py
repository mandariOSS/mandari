# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bestand der verschlüsselten Dateifelder umstellen (Issue #1695, Schritt 3).

Dateien aus der Zeit vor der Umstellung liegen im Klartext im Datei- bzw. Objektspeicher; die Anwendung liest sie
weiter. Dieser Befehl verschlüsselt sie – oder, mit ``--rueckwaerts``, entschlüsselt sie wieder (Rückweg vor dem
Einspielen eines älteren Programmstands, mit ``FELDVERSCHLUESSELUNG=aus``).

Je Datei: Inhalt lesen, unter einem **neuen** Namen schreiben, den Datensatz nur umstellen, wenn er noch auf die alte
Datei zeigt (eine zwischenzeitliche Änderung gewinnt), dann die alte Datei löschen – aber nur, wenn kein anderer
Datensatz eines verschlüsselten Dateifelds sie noch nennt. Scheitert etwas, bleibt die alte Datei, und die neue wird
wieder entfernt. Abbrechen und Wiederholen ist jederzeit möglich.

    python manage.py dateien_verschluesseln --dry-run
    python manage.py dateien_verschluesseln
    FELDVERSCHLUESSELUNG=aus python manage.py dateien_verschluesseln --rueckwaerts

Ausgegeben werden nur Anzahlen und Datensatzkennungen, nie Inhalte oder Dateinamen.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from typing import Any

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, models, transaction

from apps.common.crypto_registry import ENCRYPTED_FIELDS, EncryptedField, Speicherform
from apps.common.dateiverschluesselung import (
    MAGIE,
    VerschluesseltesDateifeld,
    inhalt_entschluesseln,
    inhalt_verschluesseln,
    ist_verschluesselt,
)
from apps.common.encryption import DecryptionError
from apps.common.key_rotation import _model

logger = logging.getLogger(__name__)

MAX_KENNUNGEN = 5


def dateifelder() -> list[EncryptedField]:
    return [e for e in ENCRYPTED_FIELDS if e.form is Speicherform.DATEI]


def _noch_genannt(name: str) -> bool:
    """Nennt irgendein Datensatz eines verschlüsselten Dateifelds diesen Namen (geteilte Dateien)?"""
    return any(_model(entry.model)._base_manager.filter(**{entry.field: name}).exists() for entry in dateifelder())


class Command(BaseCommand):
    help = "Dateien der verschlüsselten Dateifelder verschlüsseln (oder mit --rueckwaerts entschlüsseln)"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="nur zählen, nichts ändern")
        parser.add_argument("--rueckwaerts", action="store_true", help="wieder im Klartext speichern")
        parser.add_argument("--feld", action="append", default=[], help="nur dieses Feld (app.Modell.feld), mehrfach")

    def handle(self, *args: Any, **options: Any) -> None:
        felder = dateifelder()
        if options["feld"]:
            unbekannt = sorted(set(options["feld"]) - {e.label for e in felder})
            if unbekannt:
                raise CommandError(f"Kein verschlüsseltes Dateifeld: {', '.join(unbekannt)}")
            felder = [e for e in felder if e.label in options["feld"]]
        rueckwaerts, trocken = bool(options["rueckwaerts"]), bool(options["dry_run"])
        schreiben = getattr(settings, "FELDVERSCHLUESSELUNG", True)
        if not trocken and rueckwaerts and schreiben:
            raise CommandError("Rückweg nur mit FELDVERSCHLUESSELUNG=aus für alle Dienste (docs/KRYPTOKONZEPT.md).")
        if not trocken and not rueckwaerts and not schreiben:
            raise CommandError("FELDVERSCHLUESSELUNG=aus: erst wieder einschalten.")

        gesamt: Counter[str] = Counter()
        self.stdout.write(f"{'Feld':<48}{'Klartext':>10}{'verschl.':>10}{'fehlt':>8}{'Fehler':>8}{'geändert':>10}")
        for entry in felder:
            zaehler, kennungen = self._feld(entry, rueckwaerts, trocken)
            gesamt.update(zaehler)
            self.stdout.write(
                f"{entry.label:<48}{zaehler['klartext']:>10}{zaehler['geheim']:>10}{zaehler['fehlt']:>8}"
                f"{zaehler['fehler']:>8}{zaehler['geaendert']:>10}"
            )
            for befund, liste in kennungen.items():
                self.stdout.write(f"    {befund}: z. B. {', '.join(liste)}")
        modus = "Trockenlauf" if trocken else ("Rückweg" if rueckwaerts else "Verschlüsseln")
        self.stdout.write(
            f"{modus}: {gesamt['klartext']} Klartext, {gesamt['geheim']} verschlüsselt, {gesamt['geaendert']} geändert, "
            f"{gesamt['fehlt']} fehlen im Speicher, {gesamt['fehler']} Fehler"
        )
        logger.warning("Dateien umgestellt", extra={"modus": modus, **dict(gesamt)})
        if gesamt["fehler"]:
            raise CommandError("Dateien mit Fehlern (Kennungen oben); sie sind unverändert.")

    def _feld(
        self, entry: EncryptedField, rueckwaerts: bool, trocken: bool
    ) -> tuple[Counter[str], dict[str, list[str]]]:
        model = _model(entry.model)
        feld = model._meta.get_field(entry.field)
        assert isinstance(feld, VerschluesseltesDateifeld)
        zaehler: Counter[str] = Counter()
        kennungen: dict[str, list[str]] = {}

        def merken(befund: str, pk: Any) -> None:
            zaehler[befund] += 1
            liste = kennungen.setdefault(befund, [])
            if len(liste) < MAX_KENNUNGEN:
                liste.append(str(pk))

        abfrage = model._base_manager.exclude(**{entry.field: ""}).exclude(**{f"{entry.field}__isnull": True})
        for pk in list(abfrage.order_by("pk").values_list("pk", flat=True)):
            instanz = model._base_manager.filter(pk=pk).first()
            if instanz is None:
                continue
            datei = getattr(instanz, entry.field)
            name = datei.name
            # Verschlüsselt ist, was einen Datenschlüssel hat; der Dateianfang muss dazu passen
            verschluesselt = bool(getattr(instanz, feld.schluessel_attname, None))
            try:
                with datei.storage.open(name, "rb") as roh:
                    daten = roh.read() if not trocken else roh.read(len(MAGIE))
            except (FileNotFoundError, OSError):
                merken("fehlt", pk)
                continue
            if verschluesselt != ist_verschluesselt(daten):
                merken("fehler", pk)  # Datei passt nicht zur Schlüsselspalte (ersetzt oder beschädigt)
                continue
            zaehler["geheim" if verschluesselt else "klartext"] += 1
            if trocken or verschluesselt != rueckwaerts:
                continue
            try:
                self._umstellen(model, feld, instanz, name, daten, rueckwaerts)
            except (DecryptionError, OSError, ValueError, SuspiciousFileOperation):
                merken("fehler", pk)
                continue
            zaehler["geaendert"] += 1
        return zaehler, kennungen

    @staticmethod
    def _umstellen(
        model: type[models.Model],
        feld: VerschluesseltesDateifeld,
        instanz: models.Model,
        name: str,
        daten: bytes,
        rueckwaerts: bool,
    ) -> None:
        schluessel_feld = feld.schluessel_attname
        if rueckwaerts:
            eingepackt = getattr(instanz, schluessel_feld, None)
            if not eingepackt:
                raise DecryptionError("Datenschlüssel fehlt")
            neu_inhalt = inhalt_entschluesseln(feld.auspacken(instanz, bytes(eingepackt)), feld.feldname, daten)
            neu_schluessel: bytes | None = None
        else:
            datenschluessel = os.urandom(32)
            neu_inhalt = inhalt_verschluesseln(datenschluessel, feld.feldname, daten)
            neu_schluessel = feld.einpacken(instanz, datenschluessel)
        storage = getattr(instanz, feld.attname).storage
        # Mit der Länge der Spalte: Der neue Name ist der alte mit Zusatz und wüchse sonst mit jedem Lauf darüber hinaus
        neuer_name = storage.save(
            feld.generate_filename(instanz, os.path.basename(name)), ContentFile(neu_inhalt), max_length=feld.max_length
        )
        # Probe: Die neue Datei muss sich lesen lassen und den alten Inhalt ergeben, bevor etwas umgestellt wird
        with storage.open(neuer_name, "rb") as probe:
            gelesen = probe.read()
        if gelesen != neu_inhalt:
            storage.delete(neuer_name)
            raise OSError("Probe der neuen Datei fehlgeschlagen")
        try:
            with transaction.atomic():
                geaendert = model._base_manager.filter(
                    pk=instanz.pk, **{feld.attname: name, f"{schluessel_feld}__isnull": not rueckwaerts}
                ).update(**{feld.attname: neuer_name, schluessel_feld: neu_schluessel})
        except DatabaseError as fehler:
            storage.delete(neuer_name)  # Zeile unverändert, die alte Datei gilt weiter; die übrigen laufen weiter
            raise ValueError("Datenbank hat die Umstellung abgewiesen") from fehler
        if not geaendert:
            storage.delete(neuer_name)  # zwischenzeitlich geändert: die Anwendung gewinnt
            return
        if not _noch_genannt(name):
            storage.delete(name)
