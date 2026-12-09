# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage, Aktenplan und DMS-Anbindung als Befehle (Issue #154, Fachlogik in ``apps.session.ablage``).

**Aktenplan** (Recht „Einstellungen verwalten“):

- ``session.file_plan.create|update|delete``: Einträge mit Kennzeichen, Titel, Aufbewahrungsfrist und Aussonderung;
  das Kennzeichen ist je Mandant eindeutig. Gelöscht fallen Akten mit Zuordnung von Hand auf die Regeln zurück, die
  Regeln des Eintrags verschwinden mit ihm.
- ``session.file_plan_rule.create|delete``: Zuordnungsregeln Aktenart (Vorlagenart, Gremium) → Eintrag.

**Akten** (Recht „Vorlagen bearbeiten“ oder „Sitzungen bearbeiten“; die Fachfunktion prüft das genaue: Vorgangsakten
„Vorlagen bearbeiten“, Sitzungsakten „Sitzungen bearbeiten“, Gremienakten und Ordner eines der beiden). Nur Akten, die
die Person sehen darf (sonst 404):

- ``session.record.create``: freien Ordner anlegen. ``session.record.update``: Titel (nur Ordner), Eintrag im Aktenplan
  von Hand (``null``: wieder nach Regel) und Aufbewahrungsfrist. ``session.record.delete``: nur leere Ordner.
- ``session.record.upload``: Dokument in einer Gremienakte oder einem Ordner ablegen (Datei als Anlage des Befehls wie
  bei ``session.file.upload``; geprüft auf Typ, Größe und Viren; Vertraulichkeit ``oeffentlich`` oder ``nichtoeffentlich``, ohne Angabe
  nichtöffentlich).
- ``session.file.classify``: Metadaten eines Dokuments: Akte (nur abgelegte Dokumente, nur Gremienakte oder Ordner),
  Dokumentart, Status, Aufbewahrungsfrist. Schreibgeschützte Kopien (Original im DMS) ändern sich nicht (409).

**Fachregeln der Ablage** (Recht „Einstellungen verwalten“, nur die Person selbst): ``session.filing_settings.save``:
Zielsystem, Zeitpunkt der Übergabe je Dokumentart, Löschfrist der Kopie. Adresse und Zugang des DMS gehören zur
Anbindung des Ausgangsadapters in der Datendrehscheibe (Paket 5b), nicht hierher.
"""

from __future__ import annotations

from typing import Any, Final

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from hub.commands import CommandError, HandlerResult

from ..ablage import akten, einstellungen, fuehrung
from ..models import (
    AKTE_GREMIUM,
    AKTE_ORDNER,
    AKTE_SITZUNG,
    AKTE_VORGANG,
    SessionAkte,
    SessionAktenplanEintrag,
    SessionAktenplanRegel,
    SessionFile,
    SessionOrganization,
)
from ..services import file_service, file_version_service
from . import Kontext, anlagen, befehl

PLAN_ANLEGEN: Final = "session.file_plan.create"
PLAN_AENDERN: Final = "session.file_plan.update"
PLAN_LOESCHEN: Final = "session.file_plan.delete"
REGEL_ANLEGEN: Final = "session.file_plan_rule.create"
REGEL_LOESCHEN: Final = "session.file_plan_rule.delete"
AKTE_ANLEGEN: Final = "session.record.create"
AKTE_AENDERN: Final = "session.record.update"
AKTE_LOESCHEN: Final = "session.record.delete"
ABLEGEN: Final = "session.record.upload"
EINORDNEN: Final = "session.file.classify"
ABLAGE_EINSTELLEN: Final = "session.filing_settings.save"

EINSTELLUNGEN: Final = "manage_settings"
BEARBEITEN: Final = ("edit_papers", "edit_meetings")
#: Bearbeitungsrecht je Aktenart (Gremienakte und Ordner: eines aus ``BEARBEITEN``)
AKTEN_RECHTE: Final = {AKTE_VORGANG: ("edit_papers",), AKTE_SITZUNG: ("edit_meetings",)}
#: Akten, in denen Dokumente selbst abgelegt werden
ABLAGE_AKTEN: Final = (AKTE_GREMIUM, AKTE_ORDNER)
#: Vertraulichkeit eines abgelegten Dokuments (ohne Angabe nichtöffentlich)
OEFFENTLICH: Final = "oeffentlich"

EINTRAG_UNBEKANNT: Final = "Der Eintrag im Aktenplan ist nicht bekannt."
REGEL_UNBEKANNT: Final = "Die Zuordnungsregel ist nicht bekannt."
AKTE_UNBEKANNT: Final = "Die Akte ist nicht bekannt."
DOKUMENT_UNBEKANNT: Final = "Das Dokument ist nicht bekannt."
GREMIUM_UNBEKANNT: Final = "Das Gremium ist nicht bekannt."
KENNZEICHEN_VERGEBEN: Final = "Dieses Kennzeichen steht schon im Aktenplan."
REGEL_DOPPELT: Final = "Eine Regel mit diesen Angaben gibt es schon."
VORLAGENART_NUR_VORGANG: Final = "Eine Vorlagenart gilt nur für Vorgangsakten."
NUR_ORDNER_TITEL: Final = (
    "Nur Ordner haben einen eigenen Titel; die übrigen Akten heißen wie ihre Vorlage, Sitzung oder ihr Gremium."
)
NUR_ORDNER_LOESCHEN: Final = (
    "Nur freie Ordner lassen sich löschen; die übrigen Akten gehören zu ihrer Vorlage, Sitzung oder ihrem Gremium."
)
ORDNER_NICHT_LEER: Final = "Der Ordner enthält noch Dokumente. Bitte sie zuerst verschieben oder löschen."
NUR_ABLAGE_AKTEN: Final = "Dokumente lassen sich nur in einer Gremienakte oder einem Ordner selbst ablegen."
NICHT_VERSCHIEBBAR: Final = (
    "Anlagen einer Vorlage oder Sitzung gehören zu deren Akte und lassen sich nicht verschieben."
)
FEHLENDES_RECHT: Final = "Für diese Akte fehlt das Recht zum Bearbeiten."


# =============================================================================
# Aktenplan
# =============================================================================


@befehl(PLAN_ANLEGEN, recht=EINSTELLUNGEN)
def plan_anlegen(kontext: Kontext) -> HandlerResult:
    """Eintrag im Aktenplan anlegen."""
    eintrag = SessionAktenplanEintrag(tenant=kontext.tenant)
    _plan_werte(kontext, eintrag)
    _plan_speichern(eintrag)
    kontext.protokoll("create", eintrag, kennzeichen=eintrag.kennzeichen)
    return kontext.quittung(eintrag)


@befehl(PLAN_AENDERN, recht=EINSTELLUNGEN)
def plan_aendern(kontext: Kontext) -> HandlerResult:
    """Eintrag im Aktenplan ändern; nur die genannten Felder ändern sich."""
    eintrag = kontext.hole(
        SessionAktenplanEintrag, kontext.inhalt["file_plan"], meldung=EINTRAG_UNBEKANNT, sperren=True
    )
    felder = _plan_werte(kontext, eintrag)
    _plan_speichern(eintrag)
    kontext.protokoll("update", eintrag, kennzeichen=eintrag.kennzeichen, felder=felder)
    return kontext.quittung(eintrag)


@befehl(PLAN_LOESCHEN, recht=EINSTELLUNGEN)
def plan_loeschen(kontext: Kontext) -> HandlerResult:
    """Eintrag löschen; Akten mit Zuordnung von Hand folgen danach wieder den Regeln."""
    eintrag = kontext.hole(
        SessionAktenplanEintrag, kontext.inhalt["file_plan"], meldung=EINTRAG_UNBEKANNT, sperren=True
    )
    quittung = kontext.quittung(eintrag)
    kontext.protokoll("delete", eintrag, kennzeichen=eintrag.kennzeichen, akten_von_hand=eintrag.akten.count())
    eintrag.delete()
    return quittung


def _plan_werte(kontext: Kontext, eintrag: SessionAktenplanEintrag) -> list[str]:
    inhalt = kontext.inhalt
    werte: dict[str, Any] = dict(kontext.texte(*(feld for feld in ("kennzeichen", "titel") if feld in inhalt)))
    for feld in ("aufbewahrung_jahre", "aussonderung", "is_active"):
        if feld in inhalt:
            werte[feld] = inhalt[feld]
    for feld, wert in werte.items():
        setattr(eintrag, feld, wert)
    return sorted(werte)


def _plan_speichern(eintrag: SessionAktenplanEintrag) -> None:
    doppelt = SessionAktenplanEintrag.objects.filter(tenant=eintrag.tenant, kennzeichen=eintrag.kennzeichen).exclude(
        pk=eintrag.pk
    )
    if doppelt.exists():
        raise CommandError.rule(KENNZEICHEN_VERGEBEN, "kennzeichen")
    try:
        with transaction.atomic():
            eintrag.save()
    except IntegrityError:
        raise CommandError.rule(KENNZEICHEN_VERGEBEN, "kennzeichen") from None


@befehl(REGEL_ANLEGEN, recht=EINSTELLUNGEN)
def regel_anlegen(kontext: Kontext) -> HandlerResult:
    """Zuordnungsregel anlegen: Aktenart, wahlweise Vorlagenart (nur Vorgangsakten) und Gremium → Eintrag."""
    inhalt = kontext.inhalt
    eintrag = kontext.hole(SessionAktenplanEintrag, inhalt["file_plan"], meldung=EINTRAG_UNBEKANNT)
    aktenart = str(inhalt["aktenart"])
    paper_type = str(inhalt.get("paper_type") or "")
    if paper_type and aktenart != AKTE_VORGANG:
        raise CommandError.rule(VORLAGENART_NUR_VORGANG, "paper_type")
    gremium = None
    if inhalt.get("organization"):
        gremium = SessionOrganization.objects.filter(tenant=kontext.tenant, pk=inhalt["organization"]).first()
        if gremium is None:
            raise CommandError.rule(GREMIUM_UNBEKANNT, "organization")
    # Die Eindeutigkeit der Datenbank entscheidet auch bei zwei gleichzeitigen Befehlen (Sicherungspunkt)
    try:
        with transaction.atomic():
            regel = SessionAktenplanRegel.objects.create(
                tenant=kontext.tenant, eintrag=eintrag, aktenart=aktenart, paper_type=paper_type, organization=gremium
            )
    except IntegrityError:
        raise CommandError.rule(REGEL_DOPPELT, "aktenart") from None
    kontext.protokoll(
        "create",
        regel,
        kennzeichen=eintrag.kennzeichen,
        aktenart=aktenart,
        vorlagenart=paper_type or None,
        gremium=str(gremium.pk) if gremium else None,
    )
    return kontext.quittung(regel)


@befehl(REGEL_LOESCHEN, recht=EINSTELLUNGEN)
def regel_loeschen(kontext: Kontext) -> HandlerResult:
    """Zuordnungsregel löschen; die Akten folgen danach der nächstgenauen Regel."""
    regel = kontext.hole(SessionAktenplanRegel, kontext.inhalt["file_plan_rule"], meldung=REGEL_UNBEKANNT, sperren=True)
    quittung = kontext.quittung(regel)
    kontext.protokoll("delete", regel, aktenart=regel.aktenart)
    regel.delete()
    return quittung


# =============================================================================
# Akten
# =============================================================================


@befehl(AKTE_ANLEGEN, eines_von=BEARBEITEN)
def akte_anlegen(kontext: Kontext) -> HandlerResult:
    """Freien Ordner anlegen (Satzungen, Geschäftsordnung, Schriftverkehr …)."""
    akte = SessionAkte(tenant=kontext.tenant, art=AKTE_ORDNER, titel=kontext.texte("titel")["titel"])
    if "aufbewahrung_jahre" in kontext.inhalt:
        akte.aufbewahrung_jahre = kontext.inhalt["aufbewahrung_jahre"]
    akte.save()
    kontext.protokoll("create", akte, art=akte.art)
    return kontext.quittung(akte)


@befehl(AKTE_AENDERN, eines_von=BEARBEITEN)
def akte_aendern(kontext: Kontext) -> HandlerResult:
    """Titel (nur Ordner), Eintrag im Aktenplan von Hand und Aufbewahrungsfrist; nur die genannten Felder."""
    inhalt = kontext.inhalt
    akte = _akte(kontext, inhalt["record"], sperren=True)
    felder: list[str] = []
    if "titel" in inhalt:
        if akte.art != AKTE_ORDNER:
            raise CommandError.rule(NUR_ORDNER_TITEL, "titel")
        akte.titel = kontext.texte("titel")["titel"]
        felder.append("titel")
    if "file_plan" in inhalt:
        kennung = inhalt["file_plan"]
        akte.aktenplan = kontext.hole(SessionAktenplanEintrag, kennung, meldung=EINTRAG_UNBEKANNT) if kennung else None
        felder.append("aktenplan")
    if "aufbewahrung_jahre" in inhalt:
        akte.aufbewahrung_jahre = inhalt["aufbewahrung_jahre"]
        felder.append("aufbewahrung_jahre")
    # Nur die genannten Felder schreiben: ein gleichzeitiger Befehl auf ein anderes Feld bleibt erhalten
    akte.save(update_fields=[*felder, "updated_at"])
    kontext.protokoll(
        "update",
        akte,
        art=akte.art,
        felder=felder,
        kennzeichen=akte.aktenplan.kennzeichen if akte.aktenplan else None,
    )
    return kontext.quittung(akte)


@befehl(AKTE_LOESCHEN, eines_von=BEARBEITEN)
def akte_loeschen(kontext: Kontext) -> HandlerResult:
    """Leeren Ordner löschen; Vorgangs-, Sitzungs- und Gremienakten bleiben mit ihrem Objekt."""
    # Gesperrt, damit kein gleichzeitiges Ablegen zwischen Leerprüfung und Löschen ein Dokument verwaist
    akte = _akte(kontext, kontext.inhalt["record"], sperren=True)
    if akte.art != AKTE_ORDNER:
        raise CommandError.of(409, "nicht-loeschbar", NUR_ORDNER_LOESCHEN)
    if akten.alle_dokumente(akte).exists():
        raise CommandError.of(409, "nicht-leer", ORDNER_NICHT_LEER)
    quittung = kontext.quittung(akte)
    kontext.protokoll("delete", akte, art=akte.art)
    akte.delete()
    return quittung


@befehl(ABLEGEN, eines_von=BEARBEITEN)
def ablegen(kontext: Kontext) -> HandlerResult:
    """Dokument in einer Gremienakte oder einem Ordner ablegen; legt Fassung 1 an (wie eine Anlage)."""
    inhalt = kontext.inhalt
    akte = _akte(kontext, inhalt["record"], sperren=True)
    if akte.art not in ABLAGE_AKTEN:
        raise CommandError.rule(NUR_ABLAGE_AKTEN, "record")
    datei = anlagen._datei(kontext)
    anlagen._pruefen(datei)
    mime_type = file_service.mime_type_for_name(datei.name or "")
    dokument = SessionFile(
        tenant=kontext.tenant,
        akte=akte,
        name=datei.name or "",
        mime_type=mime_type,
        size=datei.size or 0,
        is_public=inhalt.get("vertraulichkeit") == OEFFENTLICH,
        dokumentart=str(inhalt.get("dokumentart") or ""),
        created_by=kontext.session_user,
        text_content=file_service.extract_text(anlagen._lesen(datei), mime_type, datei.name or ""),
    )
    # Speichert Inhalt (dedupliziert, verschlüsselt) und Dokument, legt Fassung 1 an (Issue #226)
    file_version_service.attach_upload(dokument, datei, user=kontext.session_user)
    return kontext.quittung(dokument, version=dokument.version)


@befehl(EINORDNEN, eines_von=BEARBEITEN)
def einordnen(kontext: Kontext) -> HandlerResult:
    """Metadaten eines Dokuments: Akte (nur abgelegte), Dokumentart, Status, Aufbewahrungsfrist."""
    inhalt = kontext.inhalt
    dokument = _dokument(kontext, inhalt["file"])
    if fuehrung.schreibgeschuetzt(dokument):
        raise CommandError.of(409, "schreibgeschuetzt", fuehrung.SCHREIBGESCHUETZT)
    felder: list[str] = []
    if "record" in inhalt:
        if not akten.ist_abgelegt(dokument):
            raise CommandError.rule(NICHT_VERSCHIEBBAR, "record")
        ziel = _akte(kontext, inhalt["record"], sperren=True)
        if ziel.art not in ABLAGE_AKTEN:
            raise CommandError.rule(NUR_ABLAGE_AKTEN, "record")
        dokument.akte = ziel
        felder.append("akte")
    for feld in ("dokumentart", "ablage_status", "aufbewahrung_jahre"):
        if feld in inhalt:
            setattr(dokument, feld, inhalt[feld])
            felder.append(feld)
    dokument.save(update_fields=[*felder, "updated_at"])
    return kontext.quittung(dokument, felder=felder)


# =============================================================================
# Fachregeln der Ablage
# =============================================================================


@befehl(ABLAGE_EINSTELLEN, recht=EINSTELLUNGEN, nur_person=True)
def ablage_einstellen(kontext: Kontext) -> HandlerResult:
    """Zielsystem, Zeitpunkte der Übergabe und Löschfrist der Kopie; nur die genannten Felder ändern sich."""
    try:
        einstellung, aenderungen = einstellungen.speichern(kontext.tenant, kontext.inhalt)
    except ValidationError as exc:
        feld = str((exc.params or {}).get("feld", "ziel"))
        raise CommandError.rule(exc.messages[0], feld) from None
    if aenderungen:
        kontext.protokoll("update", einstellung, **aenderungen)
    return kontext.quittung(einstellung, geaendert=sorted(aenderungen))


# =============================================================================
# Hilfen
# =============================================================================


def _akte(kontext: Kontext, kennung: Any, *, sperren: bool = False) -> SessionAkte:
    """
    Akte, die die Person sieht (sonst 404), mit dem Bearbeitungsrecht ihrer Art (sonst 403); ``sperren`` hält die
    Zeile bis zum Ende des Befehls (Ändern, Löschen, Ablegen gegen gleichzeitige Befehle auf dieselbe Akte).
    """
    akte: SessionAkte = kontext.hole(
        akten.sichtbare_akten(kontext.tenant, kontext.rechte), kennung, meldung=AKTE_UNBEKANNT, sperren=sperren
    )
    noetig = AKTEN_RECHTE.get(akte.art, BEARBEITEN)
    if not set(noetig) & kontext.rechte:
        raise CommandError.of(403, "keine-berechtigung", FEHLENDES_RECHT)
    return akte


def _dokument(kontext: Kontext, kennung: Any) -> SessionFile:
    """
    Dokument einer Akte: Anlagen wie bei ``session.file.update`` (Recht des Bezugs, NÖ nur mit Sichtrecht), abgelegte
    Dokumente mit einem Bearbeitungsrecht und nach der Anlagenregel.
    """
    queryset = SessionFile.objects.select_related("paper", "meeting", "agenda_item__meeting", "akte")
    dokument: SessionFile = kontext.hole(queryset, kennung, meldung=DOKUMENT_UNBEKANNT)
    if akten.ist_abgelegt(dokument) and dokument.akte_id is None:
        # Anhang eines eingereichten Antrags: gehört (noch) zu keiner Akte
        raise CommandError.of(404, "nicht-gefunden", DOKUMENT_UNBEKANNT)
    if akten.ist_abgelegt(dokument):
        if not set(BEARBEITEN) & kontext.rechte:
            raise CommandError.of(403, "keine-berechtigung", FEHLENDES_RECHT)
        if not file_service.file_visible(kontext.rechte, dokument):
            raise CommandError.of(404, "nicht-gefunden", DOKUMENT_UNBEKANNT)
        return dokument
    return anlagen._anlage(kontext, kennung)
