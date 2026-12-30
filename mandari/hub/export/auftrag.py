# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport anlegen, im Hintergrund erzeugen, ablegen, ausliefern und löschen (Issue #1795).

Je Mandant läuft höchstens ein Export. Das fertige Paket liegt verschlüsselt im Dateispeicher (Datenschlüssel je Datei,
eingepackt mit dem Schlüssel des Mandanten) und wird nach ``AUFBEWAHRUNG`` gelöscht; der Eintrag bleibt als Nachweis.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Final

from django.apps import apps
from django.core.files.base import File
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import FileResponse
from django.utils import timezone

from . import openpgp
from .lauf import Lauf, paketname
from .modell import Exportauftrag

logger = logging.getLogger(__name__)

#: So lange liegt ein fertiges Paket bereit
AUFBEWAHRUNG: Final = timedelta(days=7)
#: So lange darf ein Export dauern (Zeitgrenze des Auftrags in ``settings.TASKS``)
ZEITGRENZE: Final = 3600
#: Danach gilt ein begonnener Export als abgebrochen und sperrt keinen neuen
VERALTET: Final = timedelta(seconds=ZEITGRENZE) + timedelta(minutes=15)
#: Fortschritt höchstens so oft in die Datenbank schreiben (in Prozentpunkten)
_SCHRITT: Final = 5

Status = Exportauftrag.Status


class ExportLaeuftError(Exception):
    """Für den Mandanten läuft schon ein Export."""


class ExportBesetztError(Exception):
    """Ein anderer Versuch erzeugt den Export gerade; der Runner versucht es später erneut."""


def modelle() -> list[type[Exportauftrag]]:
    """Alle Auftragsmodelle der Fachmodule."""
    return [modell for modell in apps.get_models() if issubclass(modell, Exportauftrag)]


def _name(mandant: Any) -> str:
    return str(mandant.name)


# --- Anlegen --------------------------------------------------------------------------------------------------------


def anlegen(modell: type[Exportauftrag], mandant: Any, *, schluessel: str = "", **angaben: Any) -> Exportauftrag:
    """
    Export anstoßen. Mit ``id`` in ``angaben`` ist der Aufruf wiederholbar: Gibt es den Auftrag schon, kommt er zurück.
    ``schluessel``: öffentlicher OpenPGP-Schlüssel, für den das Paket zusätzlich verschlüsselt wird.
    """
    mandantenfeld = modell.mandant_feld
    if (kennung := angaben.get("id")) and (vorhanden := modell._base_manager.filter(pk=kennung).first()):
        if getattr(vorhanden, f"{mandantenfeld}_id") != mandant.pk:
            raise ExportLaeuftError
        return vorhanden
    if schluessel:
        angaben |= {"openpgp_key": schluessel, "openpgp_fingerprint": openpgp.pruefen(schluessel).fingerabdruck}
    _abgebrochene_abschliessen(modell, mandant)
    try:
        with transaction.atomic():
            auftrag = modell._base_manager.create(**{mandantenfeld: mandant}, **angaben)
    except IntegrityError:
        # Die Datenbank lässt je Mandant nur einen laufenden Export zu
        raise ExportLaeuftError from None
    auftrag.vermerken("full_export")
    auftrag.benachrichtigen()
    from .auftraege import gesamtexport_erzeugen

    transaction.on_commit(lambda: gesamtexport_erzeugen.enqueue(modell._meta.label, str(auftrag.pk)))
    return auftrag


def _abgebrochene_abschliessen(modell: type[Exportauftrag], mandant: Any = None) -> None:
    """Nach einem Absturz ohne weiteren Versuch bliebe der Export sonst für immer „in Arbeit“."""
    grenze = timezone.now() - VERALTET
    modell._base_manager.filter(**({modell.mandant_feld: mandant} if mandant else {})).filter(
        Q(status=Status.LAEUFT, started_at__lt=grenze) | Q(status=Status.WARTET, created_at__lt=grenze)
    ).update(status=Status.FEHLGESCHLAGEN, completed_at=timezone.now())


# --- Erzeugen -------------------------------------------------------------------------------------------------------


class _Leser:
    """Datenstrom mit ``read``, wie ihn das Dateifeld erwartet; zählt mit und bildet die Prüfsumme."""

    def __init__(self, stuecke: Iterable[bytes]) -> None:
        self._stuecke = iter(stuecke)
        self._rest = bytearray()
        self._summe = hashlib.sha256()
        self.laenge = 0

    def read(self, anzahl: int = -1) -> bytes:
        while anzahl < 0 or len(self._rest) < anzahl:
            stueck = next(self._stuecke, None)
            if stueck is None:
                break
            self._rest += stueck
        ende = len(self._rest) if anzahl < 0 else anzahl
        daten = bytes(self._rest[:ende])
        del self._rest[:ende]
        self._summe.update(daten)
        self.laenge += len(daten)
        return daten

    @property
    def pruefsumme(self) -> str:
        return self._summe.hexdigest()


def _uebernehmen(auftrag: Exportauftrag, versuch: int) -> bool:
    """Den Export für diesen Lauf sichern; bedingt und in einem Schritt, damit ihn nie zwei zugleich erzeugen."""
    jetzt = timezone.now()
    frei = Q(status=Status.WARTET) | Q(status=Status.LAEUFT, started_at__lt=jetzt - VERALTET)
    if versuch > 1:
        # Einen weiteren Versuch gibt der Runner erst aus, wenn der vorige beendet ist
        frei |= Q(status=Status.LAEUFT)
    zeilen = type(auftrag)._base_manager.filter(pk=auftrag.pk)
    if zeilen.filter(frei).update(status=Status.LAEUFT, started_at=jetzt, progress=0):
        auftrag.refresh_from_db()
        return True
    auftrag.refresh_from_db(fields=["status"])
    if auftrag.status == Status.LAEUFT:
        raise ExportBesetztError(str(auftrag.pk))
    return False


def erzeugen(auftrag: Exportauftrag, versuch: int = 1) -> bool:
    """Paket erzeugen und ablegen. ``False``: nichts zu tun (schon erledigt oder inzwischen gelöscht)."""
    if not _uebernehmen(auftrag, versuch):
        return False
    auftrag.melden()
    zeilen = type(auftrag)._base_manager.filter(pk=auftrag.pk)
    gemeldet = 0

    def fortschritt(anteil: int) -> None:
        nonlocal gemeldet
        if anteil - gemeldet >= _SCHRITT:
            gemeldet = anteil
            zeilen.update(progress=anteil)
            auftrag.melden()

    jetzt = timezone.now()
    lauf = Lauf(
        auftrag.mandant,
        jetzt,
        _name(auftrag.mandant),
        mit_pruefprotokoll=auftrag.includes_audit_log,
        fortschritt=fortschritt,
    )
    strom: Iterable[bytes] = lauf.paketdaten()
    if auftrag.openpgp_key:
        strom = openpgp.verschluesseln(strom, str(auftrag.openpgp_key))
    leser = _Leser(strom)
    # Das Feld verschlüsselt beim Lesen aus dem Strom: Auch die Zwischendatei enthält nie Klartext
    auftrag.file.save(f"paket.{'gpg' if auftrag.openpgp_key else 'zip'}", File(leser), save=False)  # type: ignore[arg-type]
    ergebnis = {
        "status": Status.FERTIG,
        "progress": 100,
        "completed_at": timezone.now(),
        "expires_at": timezone.now() + AUFBEWAHRUNG,
        "file": auftrag.file.name,
        "file_schluessel": auftrag.file_schluessel,
        "size": leser.laenge,
        "sha256": leser.pruefsumme,
        "records": lauf.datensaetze,
        "files": lauf.paket.dateien,
        "errors": len(lauf.fehler),
    }
    if not _abschliessen(auftrag, ergebnis):
        # Mandant oder Auftrag inzwischen gelöscht: kein Paket zurücklassen
        auftrag.file.storage.delete(str(auftrag.file.name))
        return False
    auftrag.refresh_from_db()
    auftrag.melden()
    return True


def _abschliessen(auftrag: Exportauftrag, ergebnis: dict[str, Any]) -> bool:
    with transaction.atomic():
        zeile = type(auftrag)._base_manager.select_for_update().filter(pk=auftrag.pk, status=Status.LAEUFT).first()
        if zeile is None:
            return False
        # Prüfsumme und Schlüssel liegen verschlüsselt in der Datenbank; das geht nur über save()
        for name, wert in ergebnis.items():
            setattr(zeile, name, wert)
        zeile.save(update_fields=list(ergebnis))
    return True


def gescheitert(auftrag: Exportauftrag) -> None:
    """Nach dem letzten Versuch: Der Export ist fehlgeschlagen und sperrt keinen neuen."""
    laufend = type(auftrag)._base_manager.filter(pk=auftrag.pk, status__in=(Status.WARTET, Status.LAEUFT))
    if laufend.update(status=Status.FEHLGESCHLAGEN, completed_at=timezone.now()):
        auftrag.refresh_from_db()
        auftrag.melden()


# --- Ausliefern -----------------------------------------------------------------------------------------------------


def dateiname(auftrag: Exportauftrag) -> str:
    stand: datetime = auftrag.completed_at or auftrag.created_at
    return paketname(_name(auftrag.mandant), stand) + (".zip.gpg" if auftrag.openpgp_key else ".zip")


def ausliefern(auftrag: Exportauftrag) -> FileResponse:
    """
    Paket als Download, abschnittsweise entschlüsselt. Wer es bekommt, prüft der Aufrufer (``abrufbar``, Rechte,
    Bestätigung).
    """
    datei: Any = auftrag.file
    handle = datei.lesen()
    auftrag.vermerken("full_export_download")
    type(auftrag)._base_manager.filter(pk=auftrag.pk).update(downloads=F("downloads") + 1, downloaded_at=timezone.now())
    antwort = FileResponse(
        handle,
        as_attachment=True,
        filename=re.sub(r"[^\w.-]", "-", dateiname(auftrag), flags=re.ASCII),
        content_type="application/pgp-encrypted" if auftrag.openpgp_key else "application/zip",
    )
    antwort["Content-Length"] = str(auftrag.size)
    antwort["Cache-Control"] = "private, no-store"
    antwort["X-Content-Type-Options"] = "nosniff"
    return antwort


# --- Löschen --------------------------------------------------------------------------------------------------------


def loeschen(auftrag: Exportauftrag, status: str = Status.GELOESCHT) -> None:
    """Paket löschen; der Eintrag bleibt als Nachweis. Einen laufenden Export hält das an, sobald er fertig ist."""
    datei, speicher = str(auftrag.file.name or ""), auftrag.file.storage
    auftrag.status, auftrag.file, auftrag.file_schluessel, auftrag.openpgp_key = status, "", None, ""
    auftrag.save(update_fields=["status", "file", "file_schluessel", "openpgp_key"])
    if datei:
        transaction.on_commit(lambda: speicher.delete(datei))
    auftrag.melden()


def abgelaufene_loeschen() -> int:
    """Pakete nach ihrer Frist löschen und Abgebrochenes abschließen; liefert die Zahl der Pakete. Wiederholbar."""
    anzahl = 0
    for modell in modelle():
        _abgebrochene_abschliessen(modell)
        for auftrag in modell._base_manager.filter(status=Status.FERTIG, expires_at__lte=timezone.now()):
            loeschen(auftrag, Status.ABGELAUFEN)
            anzahl += 1
    return anzahl
