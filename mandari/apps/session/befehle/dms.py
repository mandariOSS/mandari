# SPDX-License-Identifier: AGPL-3.0-or-later
"""
DMS-Anbindung und Übergabe als Befehle (Issue #154, Paket 5b; Fachlogik in ``apps.session.ablage.uebergabe``).

**Anbindung** (Recht „Einstellungen verwalten“): Die Verbindung liegt bei der Drehscheibe
(``hub.adapters.anbindungen``, verschlüsselt mit dem Hauptschlüssel) unter dem Adapter des gewählten Zielsystems
(``dms.cmis``, ``dms.xdomea``, ``dms.datei``); Session nimmt nur das Formular entgegen.

- ``session.dms_connection.configure`` (nur die Person selbst): einschalten, Adresse, Benutzer und Kennwort, Zielordner,
  bei CMIS das Repository und ein Adressmuster „Im DMS öffnen“, bei xdomea der Name der empfangenden Stelle. Ein
  leeres Kennwort lässt das gespeicherte stehen. Im Protokoll stehen nur die Namen der geänderten Angaben. Ohne ein
  Zielsystem, an das mandari liefert, 409.
- ``session.dms_connection.check``: Verbindung prüfen (Anmeldung und Lesezugriff auf den Ablageort, ohne zu schreiben).

**Übergabe von Hand** (Recht zum Bearbeiten der Akte wie bei ``session.record.update``): ``session.record.transfer``
übergibt alle Dokumente der Akte, die noch nicht im DMS liegen. Ohne DMS, ohne bereite Anbindung oder ohne offene
Dokumente 409.

**Rückmeldung des DMS:** ``session.record.confirm_transfer`` (übernommen, mit den Kennungen im DMS) und
``session.record.reject`` (abgelehnt, fester Code; die Dokumente führt wieder mandari). Sie sendet der Adapter als
``system:adapter.dms.<ziel>`` im Prozess; über die Schnittstelle auch ein abholendes DMS oder eine
Integrationsplattform mit dem Recht „Einstellungen verwalten“. Wiederholte Rückmeldungen ändern nichts; eine, die zum
Stand nicht passt (etwa „übernommen“ nach „abgelehnt“), ergibt 409.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..ablage import einstellungen, uebergabe
from ..models import SessionAblageUebergabe
from . import Kontext, befehl
from .ablage import BEARBEITEN, EINSTELLUNGEN, _akte

EINRICHTEN: Final = "session.dms_connection.configure"
PRUEFEN: Final = "session.dms_connection.check"
UEBERGEBEN: Final = "session.record.transfer"
BESTAETIGEN: Final = "session.record.confirm_transfer"
ABLEHNEN: Final = "session.record.reject"
#: Auslöser der Rückmeldungen: die Ausgangsadapter aller Zielsysteme
SYSTEMAUFTRAEGE: Final = tuple(f"adapter.{name}" for name in einstellungen.ADAPTER.values())

KEIN_LIEFERNDES_ZIEL: Final = (
    "Bitte zuerst unter Fachregeln ein Zielsystem wählen, an das mandari liefert (CMIS, xdomea oder Datei)."
)
KEINE_ANBINDUNG: Final = "Für das gewählte Zielsystem ist noch keine Anbindung gespeichert."
UEBERGABE_UNBEKANNT: Final = "Die Übergabe ist nicht bekannt."
ADRESSE_FEHLT: Final = "Zum Einschalten braucht es die Adresse des DMS."
KENNWORT_FEHLT: Final = "Zum Benutzer gehört ein Kennwort."
KENNUNG_LEER: Final = "Jedes Dokument braucht seine Kennung im DMS."
OEFFNEN_UNGUELTIG: Final = "Das Adressmuster beginnt mit https:// und enthält {id} für die Kennung im DMS."

#: Angaben des Formulars → Schlüssel in den Einstellungen der Anbindung (``hub.adapters.dms``)
EINSTELLUNG: Final = {
    "user": "benutzer",
    "folder": "ordner",
    "repository": "repository",
    "open_url": "oeffnen",
    "recipient": "empfaenger",
}


# =============================================================================
# Anbindung
# =============================================================================


def _adapter(kontext: Kontext) -> str:
    """Adapter des gewählten Zielsystems; ohne liefernde Anbindung 409."""
    name = einstellungen.adapter(einstellungen.eingerichtet(kontext.tenant))
    if name is None:
        raise CommandError.of(409, "kein-lieferndes-ziel", KEIN_LIEFERNDES_ZIEL)
    return name


@befehl(EINRICHTEN, recht="einstellung.schnittstellen_verwalten", nur_person=True)
def einrichten(kontext: Kontext) -> HandlerResult:
    """Anbindung an das DMS anlegen oder ändern; ohne ``password`` bleibt das gespeicherte Kennwort."""
    from hub.adapters import anbindungen

    inhalt = kontext.inhalt
    name = _adapter(kontext)
    mandant = uebergabe.mandant_ref(kontext.tenant.pk)
    bisher = anbindungen.ansicht(anbindungen.holen(mandant, name))
    werte = {ziel: str(inhalt.get(feld) or "").strip() for feld, ziel in EINSTELLUNG.items()}
    werte = {schluessel: wert for schluessel, wert in werte.items() if wert}
    oeffnen = werte.get("oeffnen", "")
    if oeffnen and (not oeffnen.lower().startswith("https://") or "{id}" not in oeffnen):
        raise CommandError.rule(OEFFNEN_UNGUELTIG, "open_url")
    # Das Kennwort zeichengenau übernehmen (Leerzeichen am Rand gehören dazu); nur eine leere Eingabe lässt das
    # gespeicherte stehen
    kennwort = str(inhalt.get("password") or "")
    aktiv = bool(inhalt["enabled"])
    if aktiv and not str(inhalt.get("base_url") or "").strip():
        raise CommandError.rule(ADRESSE_FEHLT, "base_url")
    if werte.get("benutzer") and not kennwort and "passwort" not in bisher["zugang_belegt"]:
        raise CommandError.rule(KENNWORT_FEHLT, "password")
    try:
        anbindung = anbindungen.speichern(
            mandant,
            name,
            aktiv=aktiv,
            adresse=str(inhalt.get("base_url") or ""),
            einstellungen=werte,
            zugang={"passwort": kennwort},
        )
    except anbindungen.AnbindungError as fehler:
        feld = "base_url" if fehler.feld == "adresse" else fehler.feld
        raise CommandError.rule(fehler.meldung, feld) from None
    neu = anbindungen.ansicht(anbindung)
    vorher, nachher = bisher["einstellungen"], neu["einstellungen"]
    geaendert = sorted(
        {schluessel for schluessel in ("aktiv", "adresse") if neu[schluessel] != bisher[schluessel]}
        | {schluessel for schluessel in set(vorher) | set(nachher) if vorher.get(schluessel) != nachher.get(schluessel)}
        | ({"kennwort"} if kennwort else set())
    )
    if geaendert:
        kontext.protokoll("update", kontext.tenant, dms_anbindung={"adapter": name, "geaendert": geaendert})
    return HandlerResult(reference=str(anbindung.pk), data={"adapter": name, "geaendert": geaendert})


@befehl(PRUEFEN, recht="einstellung.schnittstellen_verwalten")
def pruefen(kontext: Kontext) -> HandlerResult:
    """Verbindung prüfen; die Quittung nennt den festen Code (``ok`` bei Erfolg)."""
    from hub.adapters import anbindungen

    name = _adapter(kontext)
    anbindung = anbindungen.holen(uebergabe.mandant_ref(kontext.tenant.pk), name)
    if anbindung is None:
        raise CommandError.of(409, "keine-anbindung", KEINE_ANBINDUNG)
    ergebnis = anbindungen.pruefen(anbindung)
    kontext.protokoll("update", kontext.tenant, dms_anbindung={"adapter": name, "geprueft": ergebnis})
    return HandlerResult(reference=str(anbindung.pk), data={"adapter": name, "ergebnis": ergebnis})


# =============================================================================
# Übergabe
# =============================================================================


@befehl(UEBERGEBEN, eines_von=BEARBEITEN)
def uebergeben(kontext: Kontext) -> HandlerResult:
    """Alle Dokumente der Akte, die noch nicht im DMS liegen, an das DMS übergeben."""
    akte = _akte(kontext, kontext.inhalt["record"])
    try:
        neu = uebergabe.von_hand(akte, von=kontext.session_user)
    except uebergabe.UebergabeError as fehler:
        raise CommandError.of(fehler.status, fehler.art, fehler.meldung) from None
    kontext.protokoll(
        "update", akte, dms_uebergabe={"uebergabe": str(neu.pk), "ziel": neu.ziel, "dokumente": len(neu.dokumente)}
    )
    return kontext.quittung(neu, ziel=neu.ziel, dokumente=len(neu.dokumente))


# =============================================================================
# Rückmeldung des DMS
# =============================================================================


def _uebergabe(kontext: Kontext) -> SessionAblageUebergabe:
    gefunden: SessionAblageUebergabe = kontext.hole(
        SessionAblageUebergabe.objects.select_related("akte"),
        kontext.inhalt["transfer"],
        meldung=UEBERGABE_UNBEKANNT,
        sperren=True,
    )
    return gefunden


def _rueckmeldung(kontext: Kontext, gefunden: SessionAblageUebergabe, geaendert: bool, **angaben: Any) -> HandlerResult:
    if geaendert:
        kontext.protokoll(
            "update", gefunden.akte, dms_uebergabe={"uebergabe": str(gefunden.pk), "stand": gefunden.status, **angaben}
        )
    return kontext.quittung(gefunden, stand=gefunden.status, geaendert=geaendert)


@befehl(BESTAETIGEN, recht=EINSTELLUNGEN, systemauftrag=SYSTEMAUFTRAEGE)
def bestaetigen(kontext: Kontext) -> HandlerResult:
    """Das DMS hat die Dokumente übernommen (Kennung der Akte und je Dokument die Kennung im DMS)."""
    gefunden = _uebergabe(kontext)
    dokumente = {}
    for eintrag in kontext.inhalt.get("documents", ()):
        # Der Vertrag verlangt nur ein Zeichen; nur Leerraum ist keine Kennung (422 statt eines Fehlers beim Speichern)
        kennung = str(eintrag["id"]).strip()
        if not kennung:
            raise CommandError.rule(KENNUNG_LEER, "documents")
        dokumente[str(uuid.UUID(str(eintrag["file"])))] = (kennung, str(eintrag.get("url") or "").strip())
    try:
        geaendert = uebergabe.bestaetigen(
            gefunden, akte_kennung=str(kontext.inhalt.get("record_id") or ""), dokumente=dokumente
        )
    except uebergabe.UebergabeError as fehler:
        if fehler.status == 400:
            raise CommandError.rule(fehler.meldung, "documents") from None
        raise CommandError.of(fehler.status, fehler.art, fehler.meldung) from None
    return _rueckmeldung(kontext, gefunden, geaendert, dokumente=len(dokumente))


@befehl(ABLEHNEN, recht=EINSTELLUNGEN, systemauftrag=SYSTEMAUFTRAEGE)
def ablehnen(kontext: Kontext) -> HandlerResult:
    """Das DMS hat die Übergabe abgelehnt (fester Code); die Dokumente führt wieder mandari."""
    gefunden = _uebergabe(kontext)
    code = str(kontext.inhalt["code"])
    try:
        geaendert = uebergabe.ablehnen(gefunden, code)
    except uebergabe.UebergabeError as fehler:
        raise CommandError.of(fehler.status, fehler.art, fehler.meldung) from None
    return _rueckmeldung(kontext, gefunden, geaendert, code=gefunden.fehlercode)
