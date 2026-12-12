# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bestand der verschlüsselten Dateifelder umstellen (Issue #1695, Schritt 3).

Dateien aus der Zeit vor der Umstellung liegen im Klartext im Datei- bzw. Objektspeicher; die Anwendung liest sie
weiter. Dieser Befehl verschlüsselt sie – oder, mit ``--rueckwaerts``, entschlüsselt sie wieder (Rückweg vor dem
Einspielen eines älteren Programmstands, mit ``FELDVERSCHLUESSELUNG=aus``).

Je Datei: Inhalt lesen, unter einem **neuen** Namen schreiben, den Datensatz nur umstellen, wenn er noch auf die alte
Datei zeigt (eine zwischenzeitliche Änderung gewinnt), dann die alte Datei löschen – aber nur, wenn kein anderer
Datensatz eines verschlüsselten Dateifelds sie noch nennt. Scheitert etwas, bleibt die alte Datei, und die neue wird
wieder entfernt. Abbrechen und Wiederholen ist jederzeit möglich. Gelesen und geschrieben wird in Stücken über eine
temporäre Datei, auch große Dateien (Sitzungsmappen) liegen nie ganz im Speicher.

Dateiverweise (``crypto_registry.DATEI_VERWEISE``, etwa die Anlagen in Session) nennen den Speichernamen einer Datei
eines verschlüsselten Felds: Sie ziehen mit, wenn deren Name wechselt. Altbestand eines Verweises ohne Ziel (Anlagen
aus der Zeit vor der Versionierung) wird vorher erfasst, damit auch seine Datei umgestellt wird.

    python manage.py dateien_verschluesseln --dry-run
    python manage.py dateien_verschluesseln
    FELDVERSCHLUESSELUNG=aus python manage.py dateien_verschluesseln --rueckwaerts

Ausgegeben werden nur Anzahlen und Datensatzkennungen, nie Inhalte oder Dateinamen.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from collections import Counter
from typing import IO, Any, cast

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import File
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, models, transaction

from apps.common.crypto_registry import DATEI_VERWEISE, ENCRYPTED_FIELDS, EncryptedField, Speicherform
from apps.common.dateiverschluesselung import (
    MAGIE,
    SPEICHER_GRENZE,
    VerschluesseltesDateifeld,
    entschluesselt_lesen,
    ist_verschluesselt,
    pruefsumme,
    verschluesseln,
)
from apps.common.encryption import DecryptionError
from apps.common.key_rotation import _model

logger = logging.getLogger(__name__)

MAX_KENNUNGEN = 5


def dateifelder() -> list[EncryptedField]:
    return [e for e in ENCRYPTED_FIELDS if e.form is Speicherform.DATEI]


def _verweise(ziel: str) -> list[tuple[type[models.Model], str]]:
    """(Modell, Feld) der Dateiverweise auf das Dateifeld ``ziel`` (``app.Modell.feld``)."""
    gefunden = []
    for verweis, verweis_ziel in DATEI_VERWEISE.items():
        if verweis_ziel == ziel:
            modell, feld = verweis.rsplit(".", 1)
            gefunden.append((_model(modell), feld))
    return gefunden


def _hat_feld(modell: type[models.Model], attname: str) -> bool:
    return any(getattr(feld, "attname", None) == attname for feld in modell._meta.concrete_fields)


def _noch_genannt(name: str) -> bool:
    """Nennt irgendein Datensatz eines verschlüsselten Dateifelds oder Verweises diesen Namen (geteilte Dateien)?"""
    felder = [(_model(entry.model), entry.field) for entry in dateifelder()]
    felder += [(_model(verweis.rsplit(".", 1)[0]), verweis.rsplit(".", 1)[1]) for verweis in DATEI_VERWEISE]
    return any(modell._base_manager.filter(**{feld: name}).exists() for modell, feld in felder)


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
        if not rueckwaerts:
            self._erfassen(felder, trocken, gesamt)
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

    def _erfassen(self, felder: list[EncryptedField], trocken: bool, gesamt: Counter[str]) -> None:
        """Altbestand der Verweise ohne Ziel erfassen, bevor die Dateien des Ziels umgestellt werden."""
        ziele = {entry.label for entry in felder}
        for verweis, ziel in DATEI_VERWEISE.items():
            if ziel not in ziele:
                continue
            modell, name = verweis.rsplit(".", 1)
            feld = _model(modell)._meta.get_field(name)
            zaehler: Counter[str] = cast(Any, feld).inhalte_erfassen(trocken=trocken)
            gesamt["fehlt"] += zaehler["nicht_lesbar"]
            self.stdout.write(
                f"{verweis}: {zaehler['ohne_inhalt']} ohne Eintrag in {ziel}"
                + ("" if trocken else f", {zaehler['erfasst']} erfasst, {zaehler['nicht_lesbar']} fehlen im Speicher")
            )

    def _feld(
        self, entry: EncryptedField, rueckwaerts: bool, trocken: bool
    ) -> tuple[Counter[str], dict[str, list[str]]]:
        model = _model(entry.model)
        feld = model._meta.get_field(entry.field)
        assert isinstance(feld, VerschluesseltesDateifeld)
        verweise = _verweise(entry.label)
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
                    kopf = roh.read(len(MAGIE))
            except (FileNotFoundError, OSError):
                merken("fehlt", pk)
                continue
            if verschluesselt != ist_verschluesselt(kopf):
                merken("fehler", pk)  # Datei passt nicht zur Schlüsselspalte (ersetzt oder beschädigt)
                continue
            zaehler["geheim" if verschluesselt else "klartext"] += 1
            if trocken or verschluesselt != rueckwaerts:
                continue
            try:
                self._umstellen(model, feld, instanz, name, rueckwaerts, verweise)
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
        rueckwaerts: bool,
        verweise: list[tuple[type[models.Model], str]],
    ) -> None:
        schluessel_feld = feld.schluessel_attname
        storage = getattr(instanz, feld.attname).storage
        with cast(IO[bytes], tempfile.SpooledTemporaryFile(max_size=SPEICHER_GRENZE)) as neu_inhalt:
            if rueckwaerts:
                eingepackt = getattr(instanz, schluessel_feld, None)
                if not eingepackt:
                    raise DecryptionError("Datenschlüssel fehlt")
                datenschluessel = feld.auspacken(instanz, bytes(eingepackt))
                # Ganz gelesen und damit geprüft (jeder Abschnitt), bevor etwas umgestellt wird
                with entschluesselt_lesen(storage.open(name, "rb"), datenschluessel, feld.feldname) as klartext:
                    shutil.copyfileobj(klartext, neu_inhalt, 1024 * 1024)
                neu_schluessel: bytes | None = None
            else:
                datenschluessel = os.urandom(32)
                with storage.open(name, "rb") as quelle:
                    verschluesseln(datenschluessel, feld.feldname, quelle, neu_inhalt)
                neu_schluessel = feld.einpacken(instanz, datenschluessel)
            erwartet = pruefsumme(neu_inhalt)
            neu_inhalt.seek(0)
            # Mit der Länge der Spalte: Der neue Name ist der alte mit Zusatz und wüchse sonst mit jedem Lauf darüber
            # hinaus (Felder mit Zufallsnamen bekommen einen neuen Zufallsnamen)
            neuer_name = storage.save(
                feld.generate_filename(instanz, os.path.basename(name)),
                File(neu_inhalt),
                max_length=feld.max_length,
            )
        # Probe: Die neue Datei muss sich lesen lassen und den neuen Inhalt ergeben, bevor etwas umgestellt wird
        with storage.open(neuer_name, "rb") as probe:
            gelesen = pruefsumme(probe)
        if gelesen != erwartet:
            storage.delete(neuer_name)
            raise OSError("Probe der neuen Datei fehlgeschlagen")
        try:
            with transaction.atomic():
                geaendert = model._base_manager.filter(
                    pk=instanz.pk, **{feld.attname: name, f"{schluessel_feld}__isnull": not rueckwaerts}
                ).update(**{feld.attname: neuer_name, schluessel_feld: neu_schluessel})
                if geaendert:
                    # Verweise auf die alte Datei (etwa Anlagen in Session) ziehen mit, nur beim selben Mandanten: Die
                    # neue Datei ist mit dessen Schlüssel verschlüsselt (Verweise anderer behalten die alte Datei)
                    for verweis_modell, verweis_feld in verweise:
                        bedingung: dict[str, Any] = {verweis_feld: name}
                        if hasattr(instanz, "tenant_id") and _hat_feld(verweis_modell, "tenant_id"):
                            bedingung["tenant_id"] = instanz.tenant_id
                        verweis_modell._base_manager.filter(**bedingung).update(**{verweis_feld: neuer_name})
        except DatabaseError as fehler:
            storage.delete(neuer_name)  # Zeile unverändert, die alte Datei gilt weiter; die übrigen laufen weiter
            raise ValueError("Datenbank hat die Umstellung abgewiesen") from fehler
        if not geaendert:
            storage.delete(neuer_name)  # zwischenzeitlich geändert: die Anwendung gewinnt
            return
        if not _noch_genannt(name):
            storage.delete(name)
