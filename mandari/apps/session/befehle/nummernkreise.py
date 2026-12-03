# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nummernkreise als Befehle (Issue #150, Befehlsschicht #1589), Recht „Einstellungen verwalten“.

- ``session.reference_label.save``: Bezeichnung der Nummer (Vorlagennummer, Drucksache …).
- ``session.numberrange.create`` / ``update``: Muster, Zählerbereich, Zeitpunkt der Vergabe, Vorlagenarten, Muster der
  Unternummern und Körperschaft (Issue #756). Aus einem Kreis, der schon Nummern vergeben hat, bleiben Muster,
  Zählerbereich und Körperschaft, damit keine Nummer zweimal entsteht.
- ``session.numbering_preset.apply``: verbreitete Praxis übernehmen; passende Kreise behalten ihre Zählerstände.
- ``session.numberrange.advance``: nächste laufende Nummer setzen, nur aufwärts (Umstieg aus einem Altsystem).
"""

from __future__ import annotations

from typing import Any, Final

from apps.common.feldverschluesselung import fuer_update
from hub.commands import CommandError, HandlerResult

from ..models import SessionNumberRange, SessionTenant
from ..services import body_service, numbering_service
from ..services.numbering_service import NumberingError
from . import Kontext, befehl

BEZEICHNUNG: Final = "session.reference_label.save"
KREIS_ANLEGEN: Final = "session.numberrange.create"
KREIS_AENDERN: Final = "session.numberrange.update"
VORLAGE_UEBERNEHMEN: Final = "session.numbering_preset.apply"
WEITERZAEHLEN: Final = "session.numberrange.advance"
RECHT: Final = "manage_settings"

UNBEKANNT: Final = "Der Nummernkreis ist nicht bekannt."
BEZEICHNUNG_FEHLT: Final = "Bitte eine Bezeichnung angeben, z. B. „Drucksache“."
KOERPERSCHAFT_UNBEKANNT: Final = "Unbekannte Körperschaft."
ZAEHLER_UNGUELTIG: Final = "Ungültiger Zählerbereich."
PRESET_UNBEKANNT: Final = "Unbekanntes Preset."
GANZE_ZAHL: Final = "Bitte eine ganze Zahl angeben."
SCHON_VERGEBEN: Final = (
    "Aus diesem Kreis wurden schon Nummern vergeben – Muster, Zählerbereich und Körperschaft bleiben. "
    "Für ein neues Schema bitte einen neuen Kreis anlegen und diesen deaktivieren."
)
#: Standard der Unternummern, wenn der Inhalt keines nennt
UNTERMUSTER: Final = "{parent}.{sub}"


@befehl(BEZEICHNUNG, recht=RECHT)
def bezeichnung(kontext: Kontext) -> HandlerResult:
    """Bezeichnung der Nummer im Mandanten."""
    label = kontext.texte("reference_label")["reference_label"]
    tenant = SessionTenant.objects.select_for_update().get(pk=kontext.tenant.pk)
    alt = tenant.reference_label
    if alt != label:
        # Bezeichnung verschlüsselt (#1695): ``fuer_update`` schreibt den Geheimtext und setzt sie an der Instanz
        SessionTenant.objects.filter(pk=tenant.pk).update(**fuer_update(tenant, {"reference_label": label}))
        kontext.protokoll("update", tenant, reference_label={"alt": alt, "neu": label})
    return kontext.quittung(tenant)


@befehl(KREIS_ANLEGEN, recht=RECHT)
def kreis_anlegen(kontext: Kontext) -> HandlerResult:
    """Nummernkreis anlegen."""
    return _kreis(kontext, SessionNumberRange(tenant=kontext.tenant))


@befehl(KREIS_AENDERN, recht=RECHT)
def kreis_aendern(kontext: Kontext) -> HandlerResult:
    """Nummernkreis ändern; nur die genannten Felder ändern sich."""
    rng = kontext.hole(SessionNumberRange, kontext.inhalt["range"], meldung=UNBEKANNT, sperren=True)
    return _kreis(kontext, rng)


def _kreis(kontext: Kontext, rng: SessionNumberRange) -> HandlerResult:
    inhalt = kontext.inhalt
    pattern = str(inhalt.get("pattern", rng.pattern)).strip()
    reset = inhalt.get("reset", rng.reset)
    sub_pattern = str(inhalt.get("sub_pattern", rng.sub_pattern or UNTERMUSTER)).strip()
    fehler = numbering_service.validate_pattern(pattern, reset) + numbering_service.validate_sub_pattern(sub_pattern)
    if fehler:
        raise CommandError.rule(" ".join(fehler), "pattern")
    body_id = _koerperschaft(kontext, rng)
    # Laufender Kreis: Muster, Zählerbereich und Körperschaft bestimmen bereits vergebene Nummern mit
    geaendert = rng.pattern != pattern or rng.reset != reset or rng.body_id != body_id
    if rng.pk and not rng._state.adding and geaendert and rng.counters.filter(value__gt=0).exists():
        raise CommandError.of(409, "nummern-vergeben", SCHON_VERGEBEN)
    rng.body_id = body_id
    if "name" in inhalt:
        rng.name = kontext.texte("name")["name"]
    if "prefix" in inhalt:
        rng.prefix = str(inhalt["prefix"]).strip()
    rng.pattern, rng.reset, rng.sub_pattern = pattern, reset, sub_pattern
    for feld in ("assign_on", "paper_types", "is_active"):
        if feld in inhalt:
            setattr(rng, feld, list(inhalt[feld]) if feld == "paper_types" else inhalt[feld])
    rng.save()
    kontext.protokoll("update", rng, muster=pattern, zuruecksetzen=reset)
    return kontext.quittung(rng)


def _koerperschaft(kontext: Kontext, rng: SessionNumberRange) -> Any:
    """Körperschaft des Kreises (Issue #756); ``null`` = alle Körperschaften, ohne Angabe bleibt sie."""
    if "body" not in kontext.inhalt:
        return rng.body_id
    kennung = kontext.inhalt["body"]
    if kennung is None:
        return None
    body = body_service.bodies(kontext.tenant, include_inactive=True).filter(pk=kennung).first()
    if body is None:
        raise CommandError.rule(KOERPERSCHAFT_UNBEKANNT, "body")
    return body.pk


@befehl(VORLAGE_UEBERNEHMEN, recht=RECHT)
def vorlage_uebernehmen(kontext: Kontext) -> HandlerResult:
    """Preset übernehmen: passende Kreise reaktivieren, alle anderen deaktivieren (nie löschen)."""
    key = kontext.inhalt["preset"]
    if key not in numbering_service.PRESETS:
        raise CommandError.rule(PRESET_UNBEKANNT, "preset")
    numbering_service.apply_preset(kontext.tenant, key)
    kontext.protokoll("update", kontext.tenant, nummernkreis_preset=key)
    return kontext.quittung(kontext.tenant, preset=key)


@befehl(WEITERZAEHLEN, recht=RECHT)
def weiterzaehlen(kontext: Kontext) -> HandlerResult:
    """Nächste laufende Nummer im aktuellen Zählerbereich setzen; nur aufwärts."""
    rng = kontext.hole(SessionNumberRange, kontext.inhalt["range"], meldung=UNBEKANNT, sperren=True)
    naechste = kontext.inhalt["next_number"]
    try:
        numbering_service.set_next_number(rng, naechste)
    except NumberingError as exc:
        raise CommandError.rule(str(exc), "next_number") from None
    kontext.protokoll("update", rng, naechste_nummer=naechste)
    return kontext.quittung(rng)
