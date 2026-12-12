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
from .models import Anbindung, Zustellstatus, Zustellung

#: Höchstzahl der Einträge in ``einstellungen`` und ``zugang`` (Schutz vor beliebig großen Inhalten)
MAX_FELDER = 30
MAX_WERT = 2000
ZIEL_BELEGT = (
    "Dieses Ziel ist schon einem anderen Mandanten dieser Installation zugeordnet (gleiches System und gleicher "
    "Bereich, etwa Buchungskreis), jetzt oder früher. Je Ziel ist nur ein Mandant möglich."
)
ZIEL_UNGEKLAERT = (
    "Über diese Anbindung ist noch etwas offen (etwa eine Buchung ohne lesbare Antwort oder ein gebuchter, noch nicht "
    "ausgezahlter Beleg). Bis dahin lassen sich System und Bereich (etwa Buchungskreis) weder ändern noch leeren. "
    "Zugangsdaten und Kontierung lassen sich ändern; zum Ausschalten die übrigen Angaben stehen lassen."
)


class AnbindungError(ValueError):
    """Fehlerhafte Angabe; ``feld`` nennt das Formularfeld, die Meldung ist fest formuliert."""

    def __init__(self, feld: str, meldung: str) -> None:
        super().__init__(meldung)
        self.feld = feld
        self.meldung = meldung


def holen(mandant: str, name: str) -> Anbindung | None:
    return Anbindung.objects.filter(tenant_ref=mandant, adapter=name).first()


def _werte(feld: str, roh: Mapping[str, Any] | None, *, zeichengenau: bool = False) -> dict[str, str]:
    """Angaben als Text; ``zeichengenau`` für Geheimnisse (ein Kennwort darf mit Leerzeichen beginnen oder enden)."""
    if roh is None:
        return {}
    if len(roh) > MAX_FELDER:
        raise AnbindungError(feld, "Zu viele Angaben.")
    werte: dict[str, str] = {}
    for schluessel, wert in roh.items():
        text = "" if wert is None else str(wert) if zeichengenau else str(wert).strip()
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
    with transaction.atomic():
        # Zeilensperre wie beim Beginn einer Zustellung (``lesen_zum_zustellen``): Ein Wechsel des Ziels sieht jeden
        # Versuch, der die bisherige Anbindung schon gelesen hat, und jeder spätere liest die neue
        anbindung = Anbindung.objects.select_for_update().filter(tenant_ref=mandant, adapter=name).first() or Anbindung(
            tenant_ref=mandant, adapter=name
        )
        bisher = anbindung.daten()
        if bisher["adresse"] != pruefbar:
            anbindung.geprueft_am = None
            anbindung.pruefergebnis = ""
        neue_einstellungen = (
            _werte("einstellungen", einstellungen) if einstellungen is not None else bisher["einstellungen"]
        )
        neuer_zugang = dict(bisher["zugang"])
        for schluessel, wert in _werte("zugang", zugang, zeichengenau=True).items():
            if wert:
                neuer_zugang[schluessel] = wert
        _ablageort_pruefen(eintrag, mandant, bisher, pruefbar, neue_einstellungen)
        ziel = eintrag.ziel(pruefbar, neue_einstellungen)
        ziele = _ziele(eintrag, mandant, bisher, ziel)
        anbindung.aktiv = aktiv
        anbindung.daten_setzen(adresse=pruefbar, einstellungen=neue_einstellungen, zugang=neuer_zugang, ziele=ziele)
        _ziel_frei(eintrag, mandant, ziel)
        anbindung.save()
    return anbindung


def lesen_zum_zustellen(mandant: str, name: str) -> dict[str, Any] | None:
    """
    Daten der Anbindung für einen Zustellversuch, gelesen unter der Zeilensperre, die auch ``speichern`` nimmt (nur
    für die Dauer des Lesens). Aufruf in ``deliver``, also nachdem der Rahmen den Versuch im Protokoll vermerkt hat:
    Entweder sieht ein gleichzeitiger Wechsel des Ziels diesen Versuch und wird abgelehnt
    (``OutboundAdapter.ungeklaert``), oder der Versuch liest schon das neue Ziel. ``None``, wenn die Anbindung fehlt
    oder nicht eingeschaltet und vollständig ist.
    """
    with transaction.atomic():
        anbindung = Anbindung.objects.select_for_update().filter(tenant_ref=mandant, adapter=name).first()
        return anbindung.daten() if anbindung is not None and anbindung.bereit else None


def _ablageort_pruefen(
    eintrag: OutboundAdapter, mandant: str, bisher: Mapping[str, Any], adresse: str, einstellungen: Mapping[str, str]
) -> None:
    """Wechsel des Ablageorts (``OutboundAdapter.ablageort``) ablehnen, solange eine Zustellung ungeklärt ist."""
    vorher = eintrag.ablageort(bisher["adresse"], bisher["einstellungen"])
    if vorher and vorher != eintrag.ablageort(adresse, einstellungen) and eintrag.ungeklaert(mandant):
        raise AnbindungError("adresse", eintrag.ungeklaert_meldung or ZIEL_UNGEKLAERT)


def _ziele(eintrag: OutboundAdapter, mandant: str, bisher: Mapping[str, Any], ziel: str) -> list[str]:
    """
    Früher benutzte Ziele nach dieser Änderung. Wechselt das Ziel, nachdem der Adapter für den Mandanten schon
    zugestellt hat, bleibt das bisherige ihm zugeordnet: Dort liegen seine Belege, und ein anderer Mandant mit eigenen
    Referenzen könnte sie für seine halten. Solange eine Zustellung ungeklärt ist, ist der Wechsel gesperrt
    (``OutboundAdapter.ungeklaert``); ein Ausschalten bleibt möglich.
    """
    ziele = list(bisher.get("ziele") or [])
    vorher = eintrag.ziel(bisher["adresse"], bisher["einstellungen"])
    if not vorher or vorher == ziel:
        return ziele
    if eintrag.ungeklaert(mandant):
        raise AnbindungError("adresse", eintrag.ungeklaert_meldung or ZIEL_UNGEKLAERT)
    zugestellt = (
        Zustellung.objects.filter(adapter=eintrag.name, tenant_ref=mandant).exclude(status=Zustellstatus.PROBE).exists()
    )
    if zugestellt and vorher not in ziele:
        ziele.append(vorher)
    return ziele


def _ziel_frei(eintrag: OutboundAdapter, mandant: str, ziel: str) -> None:
    """
    ``AnbindungError``, wenn ein anderer Mandant dasselbe Ziel hat (``OutboundAdapter.ziel``), auch mit
    ausgeschalteter Anbindung, oder es früher benutzt hat: Sonst könnte ein Mandant das Ziel übernehmen, sobald der
    bisherige ausschaltet oder wechselt, und dessen Belege für eigene halten. Prüfen und Speichern laufen je Adapter
    nacheinander (Sperre bis zum Ende der Transaktion), damit zwei gleichzeitige Einrichtungen nicht beide durchkommen.
    """
    if not ziel:
        return
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"hub.anbindung.ziel:{eintrag.name}"]
            )
    for andere in Anbindung.objects.filter(adapter=eintrag.name).exclude(tenant_ref=mandant):
        daten = andere.daten()
        if ziel == eintrag.ziel(daten["adresse"], daten["einstellungen"]) or ziel in daten["ziele"]:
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
