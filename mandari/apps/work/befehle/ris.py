# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle der RIS-Ansichten in Work (Issue #1590).

- ``work.document.create_from_inquiry``: Antwortentwurf von „Anfrage beantworten“ als Dokument übernehmen
  (``apps/work/ris/anfrage_dokument.py``, Issue #1488). Rechte wie die Übernahme in der Oberfläche: RIS-Daten
  anzeigen, Anträge erstellen und anzeigen (der Editor verlangt das Leserecht).
- ``work.inquiryinbox.update``: Eingang per Weiterleitung der Organisation einschalten, ausschalten oder die Adresse
  erneuern (``apps/work/ris/eingang.py``, Issue #1488, Schritt 5). Recht „Organisationseinstellungen bearbeiten“.
- ``work.inquiry.dismiss``: eine eigene weitergeleitete Anfrage löschen, auch nach dem Entwurf. Nur die Person, die
  sie weitergeleitet hat; Recht „RIS-Daten anzeigen“.
- ``work.risreassignment.revert``: Übernahme der Work-Daten nach einer Neuveröffentlichung im RIS zurücknehmen
  (``apps/work/ris/verknuepfungen.py``, Issues #547, #868). Recht „Organisationseinstellungen bearbeiten“: Die
  Rücknahme betrifft die Daten der ganzen Organisation, auch private Notizen und Redebeiträge anderer.

Das Umhängen selbst ist kein Befehl: Es läuft als Zeitplan im Worker, ohne Person, hinter ``WORK_RIS_RELINK``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from django.db import IntegrityError, transaction
from django.utils import timezone

from hub.commands import CommandError, HandlerResult
from hub.ris import neuveroeffentlichung as ris_neu

from ..ris import anfrage_dokument, eingang, verknuepfungen
from ..ris.models import AnfrageEingang, EingegangeneAnfrage, RisNeuzuordnung
from . import Kontext, befehl

AUS_ANFRAGE: Final = "work.document.create_from_inquiry"
ZURUECKNEHMEN: Final = "work.risreassignment.revert"
EINGANG_EINSTELLEN: Final = "work.inquiryinbox.update"
EINGANG_VERWERFEN: Final = "work.inquiry.dismiss"

KEIN_EINGANG: Final = "Für diese Installation ist kein Eingang für Anfragen eingerichtet."
ANFRAGE_UNBEKANNT: Final = "Die Anfrage ist nicht bekannt."
EINGANG_GLEICHZEITIG: Final = "Der Eingang wurde gerade eingerichtet. Bitte laden Sie die Seite neu."

UEBERNAHME_UNBEKANNT: Final = "Die Übernahme ist nicht bekannt."
KEIN_UMZUG: Final = "Bei dieser Zuordnung sind keine Daten umgezogen; es gibt nichts zurückzunehmen."
SCHON_ZURUECK: Final = "Diese Übernahme ist schon zurückgenommen."
ABGLEICH_LAEUFT: Final = (
    "Gerade gleicht Work die Daten mit dem Ratsinformationssystem ab. Bitte versuchen Sie es in einigen Minuten erneut."
)


def inhalt_aus_anfrage(post: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.document.create_from_inquiry`` aus dem Formular „Als Dokument übernehmen“."""
    return {"seal": str(post.get("siegel", ""))}


def inhalt_zuruecknehmen(post: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.risreassignment.revert`` aus dem Formular „Übernahme zurücknehmen“."""
    return {"reassignment": str(post.get("uebernahme", ""))}


def inhalt_eingang_einstellen(post: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.inquiryinbox.update`` aus den Formularen des Eingangs unter „Anfrage beantworten“."""
    return {"active": post.get("aktiv") == "1", "renew": post.get("erneuern") == "1"}


def eingang_kennung(daten: Mapping[str, Any]) -> str:
    """Kennung einer weitergeleiteten Anfrage aus Formular oder Adresse (``eingang``)."""
    return str(daten.get("eingang", "")).strip()


@befehl(AUS_ANFRAGE, recht=anfrage_dokument.RECHTE)
def aus_anfrage(kontext: Kontext) -> HandlerResult:
    paket = anfrage_dokument.oeffnen({"siegel": kontext.inhalt["seal"]}, kontext.organization, kontext.membership)
    if paket is None:
        raise CommandError.rule(anfrage_dokument.UNGUELTIG, "seal")
    dokument, neu = anfrage_dokument.anlegen(
        kontext.organization, kontext.membership, paket, heute=timezone.localdate()
    )
    if dokument is None:
        # Dasselbe Paket läuft gerade ein zweites Mal: Das Dokument steht gleich in der Liste
        raise CommandError.of(409, "schon-angelegt", anfrage_dokument.SCHON_ANGELEGT)
    if neu:
        kontext.protokoll("create", dokument, beschreibung="Dokument", quelle="anfrage")
    return kontext.quittung(dokument, created=neu)


@befehl(ZURUECKNEHMEN, recht="organization.edit")
def zuruecknehmen(kontext: Kontext) -> HandlerResult:
    eintrag: RisNeuzuordnung = kontext.hole(
        RisNeuzuordnung, kontext.inhalt["reassignment"], meldung=UEBERNAHME_UNBEKANNT, sperren=True
    )
    if eintrag.ergebnis != ris_neu.NACHFOLGER or eintrag.nach is None or not eintrag.verschoben:
        raise CommandError.rule(KEIN_UMZUG, "reassignment")
    if eintrag.zurueckgedreht_am is not None:
        raise CommandError.of(409, "schon-zurueckgenommen", SCHON_ZURUECK)
    bericht = verknuepfungen.zuruecknehmen(eintrag)
    if bericht.gesperrt:
        raise CommandError.of(409, "abgleich-laeuft", ABGLEICH_LAEUFT)
    kontext.protokoll(
        "update",
        eintrag,
        beschreibung="Übernahme aus dem Ratsinformationssystem",
        art=eintrag.art,
        zurueckgenommen=bericht.datensaetze,
        offen=len(bericht.offen),
    )
    return kontext.quittung(eintrag, art=eintrag.art, datensaetze=bericht.datensaetze, offen=len(bericht.offen))


@befehl(EINGANG_EINSTELLEN, recht="organization.edit")
def eingang_einstellen(kontext: Kontext) -> HandlerResult:
    """Eingang einschalten (beim ersten Mal mit neuer Adresse), ausschalten oder die Adresse erneuern."""
    if not eingang.konfiguriert():
        raise CommandError.rule(KEIN_EINGANG, "active")
    vorhanden = AnfrageEingang.objects.select_for_update().filter(organization=kontext.organization).first()
    aktiv = bool(kontext.inhalt["active"])
    if vorhanden is None:
        vorhanden = AnfrageEingang(organization=kontext.organization, kennung=eingang.neue_kennung(), aktiv=aktiv)
        aktion = "create"
    else:
        vorhanden.aktiv = aktiv
        if kontext.inhalt.get("renew"):
            vorhanden.kennung = eingang.neue_kennung()
        aktion = "update"
    try:
        with transaction.atomic():
            vorhanden.save()
    except IntegrityError as fehler:
        # Zwei erste Anlagen zur selben Zeit: Die andere war schneller
        raise CommandError.of(409, "schon-angelegt", EINGANG_GLEICHZEITIG) from fehler
    kontext.protokoll(aktion, vorhanden, beschreibung="Eingang für Anfragen", aktiv=aktiv)
    return kontext.quittung(vorhanden, active=aktiv, address=eingang.adresse(vorhanden))


@befehl(EINGANG_VERWERFEN, recht="ris.view")
def eingang_verwerfen(kontext: Kontext) -> HandlerResult:
    """Eine eigene weitergeleitete Anfrage löschen; fremde gibt es für die Person nicht (404)."""
    anfrage: EingegangeneAnfrage = kontext.hole(
        EingegangeneAnfrage.objects.filter(weitergeleitet_von=kontext.membership),
        kontext.inhalt["inquiry"],
        meldung=ANFRAGE_UNBEKANNT,
        sperren=True,
    )
    quittung = kontext.quittung(anfrage)
    anfrage.delete()
    return quittung
