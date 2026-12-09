# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindungen der Mandanten an Fremdsysteme (``Anbindung``): anlegen, ändern, prüfen, ohne Geheimnisse anzeigen.

Aufrufer ist der Befehl des Fachmoduls, das die Anbindung in seinen Einstellungen anbietet (etwa
``session.finance_connection.configure``). Er prüft Recht und Mandant; diese Funktionen prüfen Adresse und Form und
schreiben. Zugangsdaten kommen nur hinein, nie heraus: ``ansicht`` nennt je Feld nur, ob es belegt ist.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from . import verbindung
from .ausgang import OutboundAdapter, ZustellError, adapter
from .models import Anbindung

#: Höchstzahl der Einträge in ``einstellungen`` und ``zugang`` (Schutz vor beliebig großen Inhalten)
MAX_FELDER = 30
MAX_WERT = 2000
ZIEL_BELEGT = (
    "Dieses Ziel ist schon einem anderen Mandanten dieser Installation zugeordnet (gleiches System und gleicher "
    "Bereich, etwa Buchungskreis). Je Ziel ist nur ein Mandant möglich."
)


class AnbindungError(ValueError):
    """Fehlerhafte Angabe; ``feld`` nennt das Formularfeld, die Meldung ist fest formuliert."""

    def __init__(self, feld: str, meldung: str) -> None:
        super().__init__(meldung)
        self.feld = feld
        self.meldung = meldung


def holen(mandant: str, name: str) -> Anbindung | None:
    return Anbindung.objects.filter(tenant_ref=mandant, adapter=name).first()


def _werte(feld: str, roh: Mapping[str, Any] | None) -> dict[str, str]:
    if roh is None:
        return {}
    if len(roh) > MAX_FELDER:
        raise AnbindungError(feld, "Zu viele Angaben.")
    werte: dict[str, str] = {}
    for schluessel, wert in roh.items():
        text = "" if wert is None else str(wert).strip()
        if len(str(schluessel)) > 80 or len(text) > MAX_WERT:
            raise AnbindungError(feld, "Eine Angabe ist zu lang.")
        werte[str(schluessel)] = text
    return werte


def speichern(
    mandant: str,
    name: str,
    *,
    aktiv: bool,
    adresse: str,
    einstellungen: Mapping[str, Any] | None = None,
    zugang: Mapping[str, Any] | None = None,
) -> Anbindung:
    """
    Anbindung anlegen oder ändern. In ``zugang`` lässt ein leerer Wert das gespeicherte Geheimnis stehen (Formulare
    zeigen Geheimnisse nie an); ``None`` lässt alle stehen. Wirft ``AnbindungError``.
    """
    eintrag = adapter(name)
    if eintrag is None:
        raise AnbindungError("adapter", "Diese Anbindung gibt es in dieser Installation nicht.")
    pruefbar = (adresse or "").strip()
    if pruefbar:
        try:
            pruefbar = verbindung.adresse_pruefen(pruefbar)
        except ValidationError as fehler:
            raise AnbindungError("adresse", str(fehler.messages[0])) from None
    elif aktiv:
        raise AnbindungError("adresse", "Zum Einschalten braucht es die Adresse des Systems.")
    anbindung = holen(mandant, name) or Anbindung(tenant_ref=mandant, adapter=name)
    bisher = anbindung.daten()
    if bisher["adresse"] != pruefbar:
        anbindung.geprueft_am = None
        anbindung.pruefergebnis = ""
    neue_einstellungen = (
        _werte("einstellungen", einstellungen) if einstellungen is not None else bisher["einstellungen"]
    )
    neuer_zugang = dict(bisher["zugang"])
    for schluessel, wert in _werte("zugang", zugang).items():
        if wert:
            neuer_zugang[schluessel] = wert
    anbindung.aktiv = aktiv
    anbindung.daten_setzen(adresse=pruefbar, einstellungen=neue_einstellungen, zugang=neuer_zugang)
    with transaction.atomic():
        _ziel_frei(eintrag, mandant, pruefbar, neue_einstellungen)
        anbindung.save()
    return anbindung


def _ziel_frei(eintrag: OutboundAdapter, mandant: str, adresse: str, einstellungen: Mapping[str, str]) -> None:
    """
    ``AnbindungError``, wenn eine Anbindung eines anderen Mandanten dasselbe Ziel hat (``OutboundAdapter.ziel``),
    auch eine ausgeschaltete: Sonst könnte ein Mandant das Ziel übernehmen, sobald der bisherige ausschaltet, und
    dessen Belege für eigene halten. Prüfen und Speichern laufen je Adapter nacheinander (Sperre bis zum Ende der
    Transaktion), damit zwei gleichzeitige Einrichtungen nicht beide durchkommen.
    """
    ziel = eintrag.ziel(adresse, einstellungen)
    if not ziel:
        return
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"hub.anbindung.ziel:{eintrag.name}"]
            )
    for andere in Anbindung.objects.filter(adapter=eintrag.name).exclude(tenant_ref=mandant):
        daten = andere.daten()
        if eintrag.ziel(daten["adresse"], daten["einstellungen"]) == ziel:
            raise AnbindungError("adresse", ZIEL_BELEGT)


def pruefen(anbindung: Anbindung) -> str:
    """Verbindung prüfen und das Ergebnis (fester Code, ``ok`` bei Erfolg) an der Anbindung festhalten."""
    eintrag = adapter(anbindung.adapter)
    if eintrag is None or not anbindung.adresse:
        ergebnis = "nicht_pruefbar"
    else:
        try:
            eintrag.verbindung_pruefen(anbindung)
            ergebnis = "ok"
        except ZustellError as fehler:
            ergebnis = fehler.code
    anbindung.geprueft_am = timezone.now()
    anbindung.pruefergebnis = ergebnis
    anbindung.save(update_fields=["geprueft_am", "pruefergebnis", "geaendert_am"])
    return ergebnis


def mandant_entfernen(mandant: str) -> int:
    """Alle Anbindungen eines Mandanten löschen (Aufruf aus dem Löschweg des Fachmoduls); gibt die Zahl zurück."""
    anzahl, _ = Anbindung.objects.filter(tenant_ref=mandant).delete()
    return anzahl


def ansicht(anbindung: Anbindung | None) -> dict[str, Any]:
    """Anbindung für Formular und Schnittstelle: Einstellungen im Klartext, von Zugangsdaten nur „belegt“."""
    if anbindung is None:
        return {"aktiv": False, "adresse": "", "einstellungen": {}, "zugang_belegt": [], "geprueft_am": None}
    daten = anbindung.daten()
    return {
        "aktiv": anbindung.aktiv,
        "adresse": daten["adresse"],
        "einstellungen": dict(daten["einstellungen"]),
        "zugang_belegt": sorted(schluessel for schluessel, wert in daten["zugang"].items() if wert),
        "geprueft_am": anbindung.geprueft_am.isoformat() if anbindung.geprueft_am else None,
        "pruefergebnis": anbindung.pruefergebnis,
    }
