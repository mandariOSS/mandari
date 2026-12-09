# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fachregeln der Ablage je Mandant (Issue #154): Zielsystem, Zeitpunkt der Übergabe je Dokumentart, Löschfrist der Kopie.

**Zielsystem:** kein DMS (mandari bleibt führend), CMIS 1.1 Browser Binding, xdomea-Nachricht, Ablage als Datei mit
Metadaten-XML, oder das DMS holt selbst über die Schnittstelle ab (Bereich ``ablage``). Liefert mandari, übernimmt das
der Ausgangsadapter ``dms.<ziel>`` der Datendrehscheibe (``ADAPTER``). Dessen Adresse, Ablageort und Zugang stehen in
der Anbindung des Adapters (``hub.adapters.anbindungen``), nicht hier. Die Seite der DMS-Anbindung schreibt sie über
einen eigenen Befehl, sobald die Adapter da sind (Paket 5b).

**Was Session entscheidet:** wann ein Dokument abgeschlossen ist und übergeben wird (Zeitpunkte je Dokumentart) und wie
lange die schreibgeschützte Kopie bleibt. Das sind Fachregeln und bleiben im Fachmodul.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from django.core.exceptions import ValidationError

from apps.session.models import (
    ZEITPUNKTE_BESCHLUSS,
    ZEITPUNKTE_NIEDERSCHRIFT,
    ZEITPUNKTE_SITZUNG,
    ZEITPUNKTE_VORLAGE,
    ZIELSYSTEME,
    SessionAblageEinstellung,
    SessionTenant,
)

ZIELE: Final = frozenset(ziel for ziel, _ in ZIELSYSTEME)
ABHOLEN: Final = "abholen"
#: Zielsystem → Ausgangsadapter der Datendrehscheibe (``abholen`` braucht keinen)
ADAPTER: Final[dict[str, str]] = {"cmis": "dms.cmis", "xdomea": "dms.xdomea", "datei": "dms.datei"}
#: Feld → erlaubte Werte der Zeitpunkte
ZEITPUNKTE: Final[dict[str, frozenset[str]]] = {
    "zeitpunkt_vorlage": frozenset(wert for wert, _ in ZEITPUNKTE_VORLAGE),
    "zeitpunkt_niederschrift": frozenset(wert for wert, _ in ZEITPUNKTE_NIEDERSCHRIFT),
    "zeitpunkt_beschluss": frozenset(wert for wert, _ in ZEITPUNKTE_BESCHLUSS),
    "zeitpunkt_sitzung": frozenset(wert for wert, _ in ZEITPUNKTE_SITZUNG),
}
MAX_MONATE: Final = 600

UNBEKANNTES_ZIEL: Final = "Dieses Zielsystem gibt es nicht."
UNBEKANNTER_ZEITPUNKT: Final = "Diesen Zeitpunkt gibt es nicht."
UNGUELTIGE_FRIST: Final = "Bitte eine Frist zwischen 1 und 600 Monaten angeben oder das Feld leer lassen."


def fuer_mandant(tenant: SessionTenant) -> SessionAblageEinstellung | None:
    """Einstellung des Mandanten, falls angelegt."""
    return SessionAblageEinstellung.objects.filter(tenant=tenant).first()


def eingerichtet(tenant: SessionTenant) -> SessionAblageEinstellung | None:
    """Einstellung, wenn ein DMS angebunden ist; sonst ``None`` (dann bleibt mandari führend)."""
    einstellung = fuer_mandant(tenant)
    return einstellung if einstellung is not None and einstellung.eingerichtet else None


def adapter(einstellung: SessionAblageEinstellung | None) -> str | None:
    """Name des Ausgangsadapters für das Zielsystem; ``None`` ohne DMS oder beim Abholen."""
    return ADAPTER.get(einstellung.ziel) if einstellung is not None else None


def speichern(tenant: SessionTenant, werte: Mapping[str, Any]) -> tuple[SessionAblageEinstellung, dict[str, Any]]:
    """
    Einstellung anlegen oder ändern; nur die genannten Felder ändern sich. Liefert die Einstellung und die Änderungen
    für das Prüfprotokoll. ``ValidationError`` mit ``params={"feld": …}`` bei ungültigen Angaben.

    Läuft in der Transaktion des Befehls: Die Zeile ist gesperrt, bis er endet, und gespeichert werden nur die
    geänderten Spalten. So überschreibt ein gleichzeitiger Befehl keine Angabe, die er nicht nennt, auch nicht beim
    ersten Anlegen (``get_or_create`` fängt den Wettlauf um die eine Zeile je Mandant ab).
    """
    SessionAblageEinstellung.objects.get_or_create(tenant=tenant)
    einstellung = SessionAblageEinstellung.objects.select_for_update().get(tenant=tenant)
    aenderungen: dict[str, Any] = {}

    if "ziel" in werte:
        ziel = str(werte["ziel"] or "")
        if ziel not in ZIELE:
            raise ValidationError(UNBEKANNTES_ZIEL, params={"feld": "ziel"})
        if ziel != einstellung.ziel:
            aenderungen["ziel"] = ziel or "kein DMS"
            einstellung.ziel = ziel

    for feld, erlaubt in ZEITPUNKTE.items():
        if feld in werte:
            wert = str(werte[feld])
            if wert not in erlaubt:
                raise ValidationError(UNBEKANNTER_ZEITPUNKT, params={"feld": feld})
            if wert != getattr(einstellung, feld):
                aenderungen[feld] = wert
                setattr(einstellung, feld, wert)

    if "kopie_loeschen_monate" in werte:
        monate = _monate(werte["kopie_loeschen_monate"])
        if monate != einstellung.kopie_loeschen_monate:
            aenderungen["kopie_loeschen_monate"] = monate
            einstellung.kopie_loeschen_monate = monate

    if aenderungen:
        einstellung.save(update_fields=[*aenderungen, "updated_at"])
    return einstellung, aenderungen


def _monate(roh: Any) -> int | None:
    if roh in (None, ""):
        return None
    try:
        monate = int(roh)
    except (TypeError, ValueError):
        raise ValidationError(UNGUELTIGE_FRIST, params={"feld": "kopie_loeschen_monate"}) from None
    if not 1 <= monate <= MAX_MONATE:
        raise ValidationError(UNGUELTIGE_FRIST, params={"feld": "kopie_loeschen_monate"})
    return monate
