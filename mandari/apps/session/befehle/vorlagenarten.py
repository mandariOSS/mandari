# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagenarten und Hausvorlagen als Befehle (Issues #150 und #1774).

- ``session.paperkind.create`` / ``update``: Vorlagenart des Mandanten mit Kürzel, Bezeichnung, Nummernkreis,
  Hausvorlage, Abschnitten, Pflichtabschnitten und -angaben und Standard-Beratungsfolge. Die Grundart (``paper_type``)
  bleibt nach dem Anlegen fest: Sie ist der Schlüssel in Vorlagen, OParl und Mitzeichnungsregeln.
- ``session.housetemplate.create`` / ``update`` / ``delete``: Hausvorlage mit Briefkopf, Rändern, Schrift, Infoblock
  und Gliederung. Höchstens eine ist Standard; ohne Standard gilt die eingebaute (``hausvorlage_service.standard``).

Recht: „Einstellungen verwalten“. Beides sind Einstellungen des Mandanten, kein Teil des RIS-Bestands: keine
Ereignisse für die Drehscheibe, wohl aber Einträge im Prüfprotokoll (ohne Inhalte).
"""

from __future__ import annotations

from typing import Any, Final

from django.db import transaction

from apps.common import schriften
from hub.commands import CommandError, HandlerResult

from ..models import SessionHouseTemplate, SessionNumberRange, SessionOrganization, SessionPaperKind
from ..services import hausvorlage_service
from . import Kontext, befehl

ART_ANLEGEN: Final = "session.paperkind.create"
ART_AENDERN: Final = "session.paperkind.update"
HAUS_ANLEGEN: Final = "session.housetemplate.create"
HAUS_AENDERN: Final = "session.housetemplate.update"
HAUS_LOESCHEN: Final = "session.housetemplate.delete"
RECHT: Final = "manage_settings"

ART_UNBEKANNT: Final = "Die Vorlagenart ist nicht bekannt."
HAUS_UNBEKANNT: Final = "Die Hausvorlage ist nicht bekannt."
NICHT_GEFUNDEN: Final = "nicht gefunden"
ABSCHNITT_UNBEKANNT: Final = "Abschnitt nicht in der Gliederung"
SCHRIFT_UNBEKANNT: Final = "Diese Schrift gibt es im Satz nicht."
DOPPELT: Final = "Kennung doppelt vergeben"
ANGABEN_PRUEFEN: Final = "Bitte die Angaben prüfen."

#: Regeln einer Art (Vertrag → Schlüssel in ``SessionPaperKind.rules``)
_REGELN: Final = {
    "sections": "sections",
    "required_sections": "required_sections",
    "required_fields": "required_fields",
    "consultations": "consultations",
}
#: Felder der Hausvorlage, die der Vertrag 1:1 setzt
_HAUS_FELDER: Final = (
    "is_default",
    "show_logo",
    "font_size",
    "margin_top",
    "margin_right",
    "margin_bottom",
    "margin_left",
)
_HAUS_TEXTE: Final = ("sender_line", "header_text", "footer_text")


# =============================================================================
# Vorlagenarten
# =============================================================================


@befehl(ART_ANLEGEN, recht=RECHT)
def art_anlegen(kontext: Kontext) -> HandlerResult:
    """Vorlagenart zu einer Grundart anlegen (etwa eine zweite Art „Ergänzungsvorlage“ zur Beschlussvorlage)."""
    art = SessionPaperKind(tenant=kontext.tenant, paper_type=kontext.inhalt["paper_type"])
    _art_setzen(kontext, art)
    art.save()
    kontext.protokoll("create", art, grundart=art.paper_type)
    return kontext.quittung(art)


@befehl(ART_AENDERN, recht=RECHT)
def art_aendern(kontext: Kontext) -> HandlerResult:
    """Vorlagenart ändern; nur die genannten Felder ändern sich, die Grundart bleibt."""
    art: SessionPaperKind = kontext.hole(
        SessionPaperKind, kontext.inhalt["paperkind"], meldung=ART_UNBEKANNT, sperren=True
    )
    _art_setzen(kontext, art)
    art.save()
    kontext.protokoll("update", art, grundart=art.paper_type, felder=sorted(set(kontext.inhalt) - {"paperkind"}))
    return kontext.quittung(art)


def _art_setzen(kontext: Kontext, art: SessionPaperKind) -> None:
    inhalt = kontext.inhalt
    fehler: dict[str, str] = {}
    for feld in ("name", "short_name"):
        if feld in inhalt:
            setattr(art, feld, str(inhalt[feld] or "").strip())
    for feld in ("order", "is_active"):
        if feld in inhalt:
            setattr(art, feld, inhalt[feld])
    if "number_range" in inhalt:
        kennung = inhalt["number_range"]
        art.number_range = (
            SessionNumberRange.objects.filter(tenant=kontext.tenant, pk=kennung).first() if kennung else None
        )
        if kennung and art.number_range is None:
            fehler["number_range"] = NICHT_GEFUNDEN
    if "house_template" in inhalt:
        kennung = inhalt["house_template"]
        art.house_template = (
            SessionHouseTemplate.objects.filter(tenant=kontext.tenant, pk=kennung).first() if kennung else None
        )
        if kennung and art.house_template is None:
            fehler["house_template"] = NICHT_GEFUNDEN
    regeln: dict[str, Any] = dict(art.rules) if isinstance(art.rules, dict) else {}
    for vertrag, schluessel in _REGELN.items():
        if vertrag in inhalt:
            if inhalt[vertrag] is None:
                regeln.pop(schluessel, None)
            else:
                regeln[schluessel] = inhalt[vertrag]
    fehler.update(_regeln_pruefen(kontext, art, regeln))
    if fehler:
        raise CommandError.invalid(ANGABEN_PRUEFEN, fehler)
    art.rules = regeln or None


def _regeln_pruefen(kontext: Kontext, art: SessionPaperKind, regeln: dict[str, Any]) -> dict[str, str]:
    """Abschnitte müssen in der Gliederung der Hausvorlage stehen, Gremien zum Mandanten gehören."""
    fehler: dict[str, str] = {}
    hausvorlage = hausvorlage_service.fuer_art(art, kontext.tenant)
    bekannt = {a.key for a in hausvorlage.abschnitte} | {a.key for a in hausvorlage_service.STANDARD_ABSCHNITTE}
    for feld in ("sections", "required_sections"):
        werte = regeln.get(feld) or []
        if any(key not in bekannt for key in werte):
            fehler[feld] = ABSCHNITT_UNBEKANNT
        elif len(set(werte)) != len(werte):
            fehler[feld] = DOPPELT
    stationen = regeln.get("consultations") or []
    kennungen = {str(s["organization"]) for s in stationen}
    if kennungen:
        gefunden = {
            str(pk)
            for pk in SessionOrganization.objects.filter(tenant=kontext.tenant, pk__in=kennungen).values_list(
                "pk", flat=True
            )
        }
        if kennungen - gefunden:
            fehler["consultations"] = NICHT_GEFUNDEN
    return fehler


# =============================================================================
# Hausvorlagen
# =============================================================================


@befehl(HAUS_ANLEGEN, recht=RECHT)
def haus_anlegen(kontext: Kontext) -> HandlerResult:
    """Hausvorlage anlegen; als Standard ersetzt sie die bisherige."""
    hausvorlage = SessionHouseTemplate(tenant=kontext.tenant)
    with transaction.atomic():
        _haus_setzen(kontext, hausvorlage)
        _speichern(hausvorlage)
    kontext.protokoll("create", hausvorlage, standard=hausvorlage.is_default)
    return kontext.quittung(hausvorlage)


@befehl(HAUS_AENDERN, recht=RECHT)
def haus_aendern(kontext: Kontext) -> HandlerResult:
    """Hausvorlage ändern; nur die genannten Felder ändern sich."""
    hausvorlage: SessionHouseTemplate = kontext.hole(
        SessionHouseTemplate, kontext.inhalt["housetemplate"], meldung=HAUS_UNBEKANNT, sperren=True
    )
    with transaction.atomic():
        _haus_setzen(kontext, hausvorlage)
        _speichern(hausvorlage)
    felder = sorted(set(kontext.inhalt) - {"housetemplate"})
    kontext.protokoll("update", hausvorlage, standard=hausvorlage.is_default, felder=felder)
    return kontext.quittung(hausvorlage)


@befehl(HAUS_LOESCHEN, recht=RECHT)
def haus_loeschen(kontext: Kontext) -> HandlerResult:
    """Hausvorlage löschen; Vorlagenarten mit ihr nehmen danach die Standard-Hausvorlage."""
    hausvorlage: SessionHouseTemplate = kontext.hole(
        SessionHouseTemplate, kontext.inhalt["housetemplate"], meldung=HAUS_UNBEKANNT, sperren=True
    )
    quittung = kontext.quittung(hausvorlage)
    kontext.protokoll("delete", hausvorlage)
    hausvorlage.delete()
    return quittung


def _speichern(hausvorlage: SessionHouseTemplate) -> None:
    if hausvorlage.is_default:
        # Höchstens eine Standard-Hausvorlage je Mandant (Bedingung in der Datenbank)
        SessionHouseTemplate.objects.filter(tenant_id=hausvorlage.tenant_id, is_default=True).exclude(
            pk=hausvorlage.pk
        ).update(is_default=False)
    hausvorlage.save()


def _haus_setzen(kontext: Kontext, hausvorlage: SessionHouseTemplate) -> None:
    inhalt = kontext.inhalt
    if "name" in inhalt:
        hausvorlage.name = kontext.texte("name")["name"]
    for feld in _HAUS_FELDER:
        if feld in inhalt:
            setattr(hausvorlage, feld, inhalt[feld])
    for feld in _HAUS_TEXTE:
        if feld in inhalt:
            setattr(hausvorlage, feld, str(inhalt[feld] or "").strip())
    if "font" in inhalt:
        schluessel = str(inhalt["font"] or "")
        if schluessel and schriften.schrift(schluessel) is None:
            raise CommandError.invalid(ANGABEN_PRUEFEN, {"font": SCHRIFT_UNBEKANNT})
        hausvorlage.font = schluessel
    if "info_fields" in inhalt:
        hausvorlage.info_fields = inhalt["info_fields"]
    if "sections" in inhalt:
        abschnitte = inhalt["sections"]
        if abschnitte is not None:
            keys = [a["key"] for a in abschnitte]
            if len(set(keys)) != len(keys):
                raise CommandError.invalid(ANGABEN_PRUEFEN, {"sections": DOPPELT})
            abschnitte = [
                {
                    "key": a["key"],
                    "title": str(a["title"]).strip(),
                    "required": bool(a.get("required")),
                    "template_text": str(a.get("template_text") or "").strip(),
                }
                for a in abschnitte
            ]
            if any(not a["title"] for a in abschnitte):
                raise CommandError.invalid(ANGABEN_PRUEFEN, {"sections": "Überschrift fehlt"})
        hausvorlage.sections = abschnitte
