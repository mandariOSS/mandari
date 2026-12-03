# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bestand der transparent verschlüsselten Felder umstellen (Issue #1695, Schritt 2).

Die Felder lesen Klartext und Geheimtext; neu geschrieben wird verschlüsselt. Dieser Befehl verschlüsselt den Bestand,
der noch im Klartext steht – oder, mit ``--rueckwaerts``, entschlüsselt ihn wieder (Rückweg vor dem Einspielen eines
älteren Programmstands). Es ist eine Datenmigration, keine Schema-Migration: Sie läuft im Betrieb nach dem Deploy,
in Seiten zu ``--batch-size`` Zeilen, jede Seite in einer Transaktion, und lässt sich jederzeit abbrechen und
wiederholen. Geschrieben wird nur, wenn der Wert noch der gelesene ist; eine zwischenzeitliche Änderung gewinnt.

    python manage.py inhalte_verschluesseln --dry-run          # nur zählen
    python manage.py inhalte_verschluesseln                    # Klartext verschlüsseln
    python manage.py inhalte_verschluesseln --feld work.Task.description
    FELDVERSCHLUESSELUNG=aus python manage.py inhalte_verschluesseln --rueckwaerts

Ausgegeben werden nur Anzahlen und Datensatzkennungen, nie Inhalte.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from typing import Any, cast

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import models, transaction
from django.db.models import Value

from apps.common.crypto_registry import ENCRYPTED_FIELDS, SELF, EncryptedField, KeyKind, Speicherform
from apps.common.encryption import DecryptionError
from apps.common.feldverschluesselung import ART_PERSON, Geheimtext, Unlesbar, entschluesseln, verschluesseln
from apps.common.key_rotation import _batches, _model, _store, _tenant_paths, rohwert

logger = logging.getLogger(__name__)

#: Höchstzahl gemeldeter Kennungen je Feld und Befund
MAX_KENNUNGEN = 5


def transparente_felder() -> list[EncryptedField]:
    return [
        e
        for e in ENCRYPTED_FIELDS
        if e.kind in (KeyKind.TENANT, KeyKind.PERSON) and e.form in (Speicherform.TEXT, Speicherform.JSON)
    ]


class Command(BaseCommand):
    help = "Klartext der transparent verschlüsselten Felder verschlüsseln (oder mit --rueckwaerts entschlüsseln)"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="nur zählen, nichts ändern")
        parser.add_argument(
            "--rueckwaerts",
            action="store_true",
            help="Geheimtext wieder als Klartext speichern (nur mit FELDVERSCHLUESSELUNG=aus)",
        )
        parser.add_argument("--feld", action="append", default=[], help="nur dieses Feld (app.Modell.feld), mehrfach")
        parser.add_argument("--batch-size", type=int, default=0, help="Zeilen je Seite (Standard je Feld)")

    def handle(self, *args: Any, **options: Any) -> None:
        felder = transparente_felder()
        if options["feld"]:
            bekannt = {e.label for e in felder}
            unbekannt = sorted(set(options["feld"]) - bekannt)
            if unbekannt:
                raise CommandError(f"Kein transparent verschlüsseltes Feld: {', '.join(unbekannt)}")
            felder = [e for e in felder if e.label in options["feld"]]
        rueckwaerts = bool(options["rueckwaerts"])
        schreiben = getattr(settings, "FELDVERSCHLUESSELUNG", True)
        if not rueckwaerts and not options["dry_run"] and not schreiben:
            raise CommandError(
                "FELDVERSCHLUESSELUNG=aus: Erst den Schalter wieder einschalten, sonst schreibt die Anwendung neben dem "
                "verschlüsselten Bestand weiter Klartext."
            )
        if rueckwaerts and not options["dry_run"] and schreiben:
            raise CommandError(
                "Rückweg nur mit FELDVERSCHLUESSELUNG=aus für alle Dienste: Sonst schreibt die Anwendung weiter "
                "verschlüsselt. Ablauf: docs/KRYPTOKONZEPT.md, Abschnitt 1.2."
            )

        if not rueckwaerts and (not options["feld"] or "accounts.User.email" in options["feld"]):
            self._email_indizes(bool(options["dry_run"]))
        if not rueckwaerts and (not options["feld"] or "insight_core.DecisionSubscription.email" in options["feld"]):
            self._abo_indizes(bool(options["dry_run"]))
        if not options["feld"]:
            self._session_person_umzug(rueckwaerts, bool(options["dry_run"]))

        gesamt: Counter[str] = Counter()
        self.stdout.write(
            f"{'Feld':<52}{'leer':>8}{'Klartext':>10}{'verschl.':>10}{'ohne M.':>9}{'unlesb.':>9}{'geändert':>10}"
        )
        for entry in felder:
            zaehler, kennungen = self._feld(entry, rueckwaerts, bool(options["dry_run"]), options["batch_size"])
            gesamt.update(zaehler)
            self.stdout.write(
                f"{entry.label:<52}{zaehler['leer']:>8}{zaehler['klartext']:>10}{zaehler['geheim']:>10}"
                f"{zaehler['ohne_mandant']:>9}{zaehler['unlesbar']:>9}{zaehler['geaendert']:>10}"
            )
            for befund, liste in kennungen.items():
                self.stdout.write(f"    {befund}: z. B. {', '.join(liste)}")
        modus = "Trockenlauf" if options["dry_run"] else ("Rückweg" if rueckwaerts else "Verschlüsseln")
        self.stdout.write(
            f"{modus}: {gesamt['klartext']} Klartext, {gesamt['geheim']} verschlüsselt, "
            f"{gesamt['umschluesseln']} mit anderer Schlüsselart, {gesamt['geaendert']} geändert, "
            f"{gesamt['ohne_mandant'] + gesamt['ohne_person']} ohne Mandant oder Person, {gesamt['unlesbar']} unlesbar"
        )
        logger.warning("Inhalte umgestellt", extra={"modus": modus, **dict(gesamt)})
        if gesamt["unlesbar"]:
            raise CommandError("Unlesbare Werte gefunden (Kennungen oben). Stimmen die Schlüssel?")

    def _session_person_umzug(self, rueckwaerts: bool, dry_run: bool) -> None:
        """
        Kontakt- und Bankdaten der Session-Person (Issue #1696): aus der bisherigen binären Ablage (Mandantenschlüssel)
        in die Felder mit dem Personenschlüssel – oder, mit ``--rueckwaerts``, zurück. Je Person eine Transaktion.
        """
        from django.apps import apps
        from django.db.models import Q

        from apps.common.encryption import TenantEncryption

        # Über die App-Registry statt per Import: Die Plattform importiert keine Fachmodule (import-linter)
        SessionPerson: Any = apps.get_model("session", "SessionPerson")
        PERSON_UMZUG: dict[str, str] = cast(Any, apps.get_app_config("session").models_module).PERSON_UMZUG

        if rueckwaerts:
            bedingung = Q()
            for neu in PERSON_UMZUG.values():
                bedingung |= ~Q(**{neu: ""})
        else:
            bedingung = Q()
            for alt in PERSON_UMZUG:
                bedingung |= Q(**{f"{alt}__isnull": False})
        kennungen = list(SessionPerson._base_manager.filter(bedingung).values_list("pk", flat=True))
        unlesbar: list[str] = []
        if not dry_run:
            for pk in kennungen:
                with transaction.atomic():
                    person = SessionPerson._base_manager.select_for_update().select_related("tenant").get(pk=pk)
                    felder: list[str] = []
                    for alt, neu in PERSON_UMZUG.items():
                        basis = alt.removesuffix("_encrypted")
                        if rueckwaerts:
                            gelesen = getattr(person, neu)
                            if isinstance(gelesen, Unlesbar):
                                unlesbar.append(str(pk))  # bleibt stehen; der Befehl bricht am Ende ab
                                continue
                            wert = str(gelesen or "")
                            if wert:
                                setattr(person, alt, TenantEncryption(person.tenant).encrypt(wert))
                                setattr(person, neu, "")
                                felder += [alt, neu]
                        elif getattr(person, alt):
                            wert = getattr(person, f"get_{basis}_decrypted")()
                            getattr(person, f"set_{basis}_encrypted")(wert)  # neues Feld, bisherige Ablage leer
                            felder += [alt, neu]
                    if felder:
                        person.save(update_fields=felder)
        richtung = "zurück in die bisherige Ablage" if rueckwaerts else "in die Felder mit Personenschlüssel"
        self.stdout.write(
            f"Session-Personen mit Kontakt- oder Bankdaten {richtung}: {len(kennungen)}"
            f"{' (Trockenlauf)' if dry_run else ''}"
        )
        if unlesbar:
            # Sonst gingen die Werte mit dem Zurücknehmen von session.0077 verloren
            raise CommandError(
                f"{len(unlesbar)} Werte nicht lesbar (Schlüsseltresor?), z. B. Personen {', '.join(sorted(set(unlesbar))[:5])}"
            )

    def _abo_indizes(self, dry_run: bool) -> None:
        """
        Blind-Index der Adressen von Beschluss-Abos nachtragen (Issue #1696): Das Eintragen findet ein Abo darüber.
        Zwei Abos desselben Tagesordnungspunkts, die sich nur in der Schreibweise unterscheiden, bekommen nicht beide
        einen Index; das zweite bleibt ohne und wird gemeldet (nur Anzahl).
        """
        from django.apps import apps
        from django.db import IntegrityError

        # Über die App-Registry: Die Plattform importiert keine Fachmodule (import-linter)
        DecisionSubscription: Any = apps.get_model("insight_core", "DecisionSubscription")
        abo_email_index = cast(Any, apps.get_app_config("insight_core").models_module).abo_email_index

        ohne = nachgetragen = uebersprungen = 0
        for pk, item_id, email in DecisionSubscription._base_manager.filter(email_index__isnull=True).values_list(
            "pk", "agenda_item_id", "email"
        ):
            ohne += 1
            index = abo_email_index(str(email))
            if not index:
                continue
            if DecisionSubscription._base_manager.filter(agenda_item_id=item_id, email_index=index).exists():
                uebersprungen += 1
                continue
            nachgetragen += 1
            if dry_run:
                continue
            try:
                with transaction.atomic():
                    DecisionSubscription._base_manager.filter(pk=pk, email_index__isnull=True).update(email_index=index)
            except IntegrityError:  # inzwischen eingetragen
                nachgetragen -= 1
                uebersprungen += 1
        self.stdout.write(
            f"Beschluss-Abos ohne Index: {ohne}, {'nachzutragen' if dry_run else 'nachgetragen'}: {nachgetragen}, "
            f"ohne Index geblieben (gleiche Adresse in anderer Schreibweise): {uebersprungen}"
        )

    def _email_indizes(self, dry_run: bool) -> None:
        """
        Blind-Index der Konto-Adressen nachtragen (Issue #1696): Anmeldung und Suche nach Adresse laufen darüber.
        Fallen zwei Konten aus der Zeit vor #1397 auf dieselbe klein geschriebene Adresse, bekommt nur das klein
        geschriebene den Index; die übrigen meldet der Befehl (nur Anzahl).
        """
        from collections import defaultdict

        from apps.accounts.models import User

        manager: Any = User._default_manager
        vergeben = set(User._base_manager.exclude(email_index__isnull=True).values_list("email_index", flat=True))
        gruppen: dict[str, list[tuple[Any, str]]] = defaultdict(list)
        ohne = 0
        for pk, email in User._base_manager.filter(email_index__isnull=True).values_list("pk", "email"):
            ohne += 1
            index = manager.email_index(email)
            if index:
                gruppen[index].append((pk, str(email)))
        neu: dict[Any, str] = {}
        uebersprungen = 0
        for index, konten in gruppen.items():
            if index in vergeben:
                uebersprungen += len(konten)
                continue
            klein = [pk for pk, email in konten if email == manager.normalize_email(email)]
            if len(konten) == 1 or len(klein) == 1:
                neu[konten[0][0] if len(konten) == 1 else klein[0]] = index
                uebersprungen += len(konten) - 1
            else:
                uebersprungen += len(konten)
        if not dry_run:
            from django.db import IntegrityError

            for pk, index in list(neu.items()):
                try:
                    with transaction.atomic():
                        User._base_manager.filter(pk=pk, email_index__isnull=True).update(email_index=index)
                except IntegrityError:  # inzwischen hat ein anderes Konto diese Adresse
                    del neu[pk]
                    uebersprungen += 1
        self.stdout.write(
            f"Konto-Adressen ohne Index: {ohne}, {'nachzutragen' if dry_run else 'nachgetragen'}: {len(neu)}, "
            f"ohne Index geblieben (gleiche Adresse in anderer Schreibweise): {uebersprungen}"
        )

    def _feld(
        self, entry: EncryptedField, rueckwaerts: bool, trocken: bool, batch_size: int
    ) -> tuple[Counter[str], dict[str, list[str]]]:
        model = _model(entry.model)
        paths = _tenant_paths(entry)
        extra = [path for path, _ziel in paths if path != SELF]
        mandanten: dict[tuple[str, Any], models.Model | None] = {}
        zaehler: Counter[str] = Counter()
        kennungen: dict[str, list[str]] = {}

        def merken(befund: str, pk: Any) -> None:
            zaehler[befund] += 1
            liste = kennungen.setdefault(befund, [])
            if len(liste) < MAX_KENNUNGEN:
                liste.append(str(pk))

        for rows in _batches(model, entry.field, extra, size=batch_size or entry.batch_size, roh=True):
            with transaction.atomic():
                for row in rows:
                    wert = rohwert(entry, row[1])
                    if wert is None:
                        zaehler["leer"] += 1
                        continue
                    if wert.beschaedigt:
                        merken("unlesbar", row[0])
                        continue
                    if wert.geheim is not None and rueckwaerts:
                        zaehler["geheim"] += 1
                        self._zurueck(entry, model, row[0], wert.geheim, trocken, zaehler, merken)
                        continue
                    if wert.geheim is not None and (wert.geheim.art == ART_PERSON) == (entry.kind is KeyKind.PERSON):
                        zaehler["geheim"] += 1  # schon mit der richtigen Schlüsselart
                        continue
                    if rueckwaerts:
                        zaehler["klartext"] += 1
                        continue
                    if wert.geheim is not None:
                        # andere Schlüsselart, etwa Mandant statt Person (Feld später umgestellt): umschlüsseln
                        zaehler["umschluesseln"] += 1
                        try:
                            klartext = entschluesseln(entry.label, wert.geheim.text())
                        except DecryptionError:
                            merken("unlesbar", row[0])
                            continue
                    else:
                        zaehler["klartext"] += 1
                        klartext = (
                            json.dumps(wert.vergleich, ensure_ascii=False)
                            if entry.form is Speicherform.JSON
                            else str(wert.vergleich)
                        )
                    if entry.kind is KeyKind.PERSON:
                        neu = None if trocken else self._fuer_person(entry, model, row[0], klartext, merken)
                    else:
                        mandant = self._mandant(paths, row, mandanten)
                        neu = verschluesseln(mandant, entry.label, klartext) if mandant and not trocken else None
                        if mandant is None:
                            merken("ohne_mandant", row[0])
                    if neu is not None and not trocken:
                        zaehler["geaendert"] += _store(model, row[0], entry.field, wert.vergleich, neu)
        return zaehler, kennungen

    @staticmethod
    def _fuer_person(
        entry: EncryptedField, model: type[models.Model], pk: Any, klartext: str, merken: Any
    ) -> str | None:
        """Mit dem Personenschlüssel des Inhabers verschlüsseln (vergibt ihn bei Bedarf)."""
        feld: Any = model._meta.get_field(entry.field)
        instanz = model._base_manager.filter(pk=pk).first()
        if instanz is None:
            return None
        try:
            return str(feld.verschluesseln_fuer(instanz, klartext))
        except ValueError:
            merken("ohne_person", pk)
            return None

    @staticmethod
    def _zurueck(
        entry: EncryptedField,
        model: type[models.Model],
        pk: Any,
        geheim: Geheimtext,
        trocken: bool,
        zaehler: Counter[str],
        merken: Any,
    ) -> None:
        try:
            klartext = entschluesseln(entry.label, geheim.text())
        except DecryptionError:
            merken("unlesbar", pk)
            return
        if isinstance(klartext, Unlesbar):
            merken("unlesbar", pk)  # Schlüssel fehlt ohne Vernichtung oder Tresor nicht erreichbar: nicht „vernichtet“
            return
        if geheim.art == ART_PERSON and klartext == "":
            zaehler["vernichtet"] += 1  # Person gelöscht: bleibt unlesbar
            return
        if trocken:
            return
        if entry.form is Speicherform.JSON:
            neu: Any = Value(json.loads(klartext), output_field=models.JSONField())
        else:
            neu = Value(klartext, output_field=models.TextField())
        zaehler["geaendert"] += _store(model, pk, entry.field, geheim.text(), neu)

    @staticmethod
    def _mandant(
        paths: list[tuple[str, str]], row: tuple[Any, ...], mandanten: dict[tuple[str, Any], models.Model | None]
    ) -> models.Model | None:
        werte = iter(row[2:])
        for path, ziel in paths:
            pk = row[0] if path == SELF else next(werte)
            if pk is None:
                continue
            schluessel = (ziel, pk)
            if schluessel not in mandanten:
                mandanten[schluessel] = _model(ziel)._base_manager.filter(pk=pk).first()
            return mandanten[schluessel]
        return None
