# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen als Befehle (Issue #1589, Befehlsschicht #1588): anlegen, ändern, Unternummer, Freigabelauf, Fassungen.

- ``session.paper.create`` / ``session.paper.update``: Angaben einer Vorlage. Dieselben Regeln wie bisher im Formular:
  Nummer von Hand nur vor der Vergabe und nur mit „Einstellungen verwalten“ (Altbestand, Issue #150), Körperschaft
  passend zum federführenden Gremium und fest ab der Nummer (Issue #756), Inhalt ab der Vorlage zur Freigabe
  festgeschrieben (Issue #226), nicht nichtöffentlich, solange öffentliche TOPs die Vorlage zeigen, Status nur über den
  Freigabelauf (im Formular nur Abschluss, Rücknahme und zurück in den Entwurf).
- ``session.paper.derive``: Unternummer zu einer Vorlage mit Nummer (Ergänzung, Neufassung …).
- ``session.paper.submit`` / ``approve`` / ``reject``: Freigabelauf (Issue #33) mit Mitzeichnungskette (Issue #81),
  Vier-Augen-Prinzip und Vertretung (Issue #222). E-Mails gehen erst nach dem Festschreiben bzw. mit
  ``SESSION_NOTIFICATION_SUBSCRIPTION=aktiv`` aus dem Abonnement ``session.benachrichtigung`` (``services/paper_mail.py``).
- ``session.paperversion.create`` / ``restore``: Fassung von Hand sichern bzw. wiederherstellen (Issue #226).
- ``session.paper.save_content``: Dokument aus dem Vorlageneditor (Issue #150). Der Server bereinigt es, setzt es in
  der Gliederung der Vorlagenart zusammen und leitet die bisherigen Textfelder daraus ab (``vorlagen_inhalt``). Vor
  der Vorlage zur Freigabe prüft ``session.paper.submit`` Pflichtabschnitte (nur mit Dokument) und Pflichtangaben.

Nichtöffentliche Vorlagen gibt es ohne das Recht „Nichtöffentliche Vorlagen sehen“ nicht (404). Ereignisse für die
Drehscheibe (Issue #534) entstehen wie bisher über ``hub_events.track`` im selben Commit; das Prüfprotokoll schreiben
die Signale der Vorlage, mit der Person des Befehls.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from typing import Any, Final

from django.db import models
from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from .. import audit, hub_events
from ..ablage import uebergabe
from ..models import (
    SessionBody,
    SessionConsultation,
    SessionOrganization,
    SessionPaper,
    SessionPaperKind,
    SessionPaperVersion,
    SessionPerson,
)
from ..services import (
    body_service,
    cosign_service,
    four_eyes_service,
    hausvorlage_service,
    paper_mail,
    paper_version_service,
    vertraulichkeit,
    vorlage_ausgabe,
    vorlagen_inhalt,
    vorlagenart_service,
)
from ..services.numbering_service import ART_JE_BEZUG, NumberingError
from ..visibility import paper_q
from . import Kontext, befehl

ANLEGEN: Final = "session.paper.create"
AENDERN: Final = "session.paper.update"
UNTERNUMMER: Final = "session.paper.derive"
VORLEGEN: Final = "session.paper.submit"
FREIGEBEN: Final = "session.paper.approve"
ZURUECKWEISEN: Final = "session.paper.reject"
FASSUNG_SICHERN: Final = "session.paperversion.create"
FASSUNG_WIEDERHERSTELLEN: Final = "session.paperversion.restore"
DOKUMENT_SPEICHERN: Final = "session.paper.save_content"

UNBEKANNT: Final = "Die Vorlage ist nicht bekannt."
FASSUNG_UNBEKANNT: Final = "Fassung nicht gefunden."
NICHT_GEFUNDEN: Final = "nicht gefunden"
ANGABEN_PRUEFEN: Final = "Bitte die Angaben prüfen."
FINANZEN_FEHLT: Final = "Bitte zuerst angeben, ob die Vorlage finanzielle Auswirkungen hat (Vorlage bearbeiten)."
PFLICHT_FEHLT: Final = "Vor der Vorlage zur Freigabe fehlt noch: {liste}."
STAND_VERALTET: Final = (
    "Inzwischen hat jemand anderes das Dokument gespeichert. Ihre letzten Änderungen sind nicht gespeichert: "
    "Bitte kopieren Sie sie und laden Sie die Seite neu."
)
KEINE_ABSCHNITTE: Final = (
    'Das Dokument besteht nicht aus Abschnitten der Gliederung (<section data-abschnitt="…">); '
    "Text außerhalb eines Abschnitts ginge verloren."
)
TEXT_IM_DOKUMENT: Final = "Dieser Text steht im Dokument der Vorlage und wird im Vorlageneditor geändert."
NUMMER_NUR_EINSTELLUNGEN: Final = "Eine Nummer von Hand (Altbestand) setzt nur, wer die Einstellungen verwalten darf."
NUMMER_FEST: Final = "Die Nummer ist vergeben und bleibt unverändert."
KOERPERSCHAFT_FEST: Final = "Die Körperschaft ist fest, seit die Vorlage ihre Nummer hat."
KOERPERSCHAFT_FEHLT: Final = "Bitte die Körperschaft wählen – oder ein federführendes Gremium, dem sie folgt."
KOERPERSCHAFT_ANDERS: Final = "Das federführende Gremium gehört zu einer anderen Körperschaft."
STATUS_NICHT_WAEHLBAR: Final = (
    "Der Status wechselt über den Freigabelauf; hier sind nur Abschluss und Rücknahme einer freigegebenen Vorlage "
    "und die Rückkehr einer zurückgezogenen in den Entwurf möglich."
)
RUECKNAHME_OHNE_RECHT: Final = "Eine Vorlage zurückziehen oder die Rücknahme aufheben darf nur, wer das Recht dazu hat."

#: Status, die beim Bearbeiten nach der Freigabe zusätzlich zum aktuellen wählbar sind
MANUELLE_STATUS: Final = ("withdrawn", "completed")
#: Freigegebene Stände – nur von hier aus lassen sich Abschluss und Rücknahme von Hand setzen
FREIGEGEBEN: Final = ("approved", "scheduled", "completed")
#: Inhaltliche Felder – ab der Vorlage zur Freigabe festgeschrieben (paper_version_service.CONTENT_LOCKED_STATUSES)
INHALT: Final = (
    "name",
    "paper_type",
    "kind",
    "content_html",
    "main_text",
    "resolution_text",
    "has_financial_impact",
    "financial_impact_note",
)
#: Textfelder (ohne Leerraum am Rand wie im Formular)
TEXTE: Final = ("main_text", "resolution_text", "financial_impact_note")
#: Verweise auf Gremien, Ämter und Personen des Mandanten
_VERWEISE: Final = ("main_organization", "lead_department", "originator_organization", "originator_person")


def erlaubte_status(paper: SessionPaper) -> set[str]:
    """Status, die beim Bearbeiten für diese Vorlage wählbar sind (Formular und Befehl, Issue #150)."""
    erlaubt = {paper.status}
    if paper.status in FREIGEGEBEN:
        erlaubt.update(MANUELLE_STATUS)
    elif paper.status == "withdrawn":
        # Zurück in den Entwurf (erneuter Freigabelauf); abschließen nur, was einmal freigegeben war
        erlaubt.add("draft")
        if paper.approved_at is not None:
            erlaubt.add("completed")
    return erlaubt


# =============================================================================
# Angaben
# =============================================================================


@befehl(ANLEGEN, recht="create_papers", im_bereich=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Vorlage anlegen; die Nummer vergibt der Nummernkreis (beim Speichern oder bei der Freigabe)."""
    paper = SessionPaper(tenant=kontext.tenant, created_by=kontext.session_user)
    _speichern(kontext, paper)
    _beratungsfolge_anlegen(kontext, paper)
    return kontext.quittung(paper, status=paper.status)


def _beratungsfolge_anlegen(kontext: Kontext, paper: SessionPaper) -> None:
    """Standard-Beratungsfolge der Vorlagenart (Issue #150) an eine neue Vorlage; inaktive Gremien entfallen."""
    stationen = vorlagenart_service.regeln(vorlagenart_service.art_fuer(paper), paper.paper_type).beratungsfolge
    if not stationen:
        return
    gremien = {
        str(gremium.pk): gremium
        for gremium in SessionOrganization.objects.filter(
            tenant=kontext.tenant, is_active=True, pk__in=[s.gremium for s in stationen]
        )
    }
    with hub_events.track(kontext.tenant) as tracked:
        tracked.paper(paper)
        for nummer, station in enumerate((s for s in stationen if s.gremium in gremien), start=1):
            SessionConsultation.objects.create(
                paper=paper,
                organization=gremien[station.gremium],
                role=station.rolle,
                authoritative=station.rolle == "decision",
                order=nummer,
            )


@befehl(AENDERN, recht="edit_papers", im_bereich=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """Vorlage ändern; nur die genannten Felder ändern sich."""
    paper = _vorlage(kontext, kontext.inhalt["paper"], sperren=True)
    _speichern(kontext, paper)
    return kontext.quittung(paper, status=paper.status)


def _speichern(kontext: Kontext, paper: SessionPaper) -> None:
    neu = paper._state.adding
    inhalt = kontext.inhalt
    vorher = {feld: _wert(paper, feld) for feld in (*INHALT, "status", "is_public", "is_confidential")}
    gesperrt = not neu and paper_version_service.content_locked(paper)
    erlaubt = erlaubte_status(paper)
    hatte_nummer = bool(paper.reference)
    choice = body_service.choice(kontext.tenant)

    if "name" in inhalt:
        paper.name = kontext.texte("name")["name"]
    for feld in TEXTE:
        if feld in inhalt:
            wert = str(inhalt[feld]).strip()
            # Mit Dokument (Issue #150) kommen die Texte aus seinen Abschnitten: sonst liefen Dokument und Felder
            # auseinander, und das nächste Speichern im Editor überschriebe den Text still
            if wert != (getattr(paper, feld) or "") and _text_im_dokument(paper, feld):
                raise CommandError.rule(TEXT_IM_DOKUMENT, feld)
            setattr(paper, feld, wert)
    for feld in ("paper_type", "is_public", "has_financial_impact"):
        if feld in inhalt:
            setattr(paper, feld, inhalt[feld])
    regel = vertraulichkeit.stufe_uebernehmen(paper, inhalt)
    if regel:
        raise CommandError.rule(regel, "is_public")
    if paper.is_confidential and not vorher["is_confidential"] and not neu and paper.circular_resolutions.exists():
        raise CommandError.rule(vertraulichkeit.UMLAUF, "is_confidential")
    if "paper_type" in inhalt and paper.kind is not None and paper.kind.paper_type != paper.paper_type:
        paper.kind = None  # Andere Grundart: erste aktive Art zur neuen Grundart
    for feld in ("date", "deadline"):
        if feld in inhalt:
            setattr(paper, feld, datetime.date.fromisoformat(inhalt[feld]) if inhalt[feld] else None)
    fehler = {feld: NICHT_GEFUNDEN for feld in _VERWEISE if feld in inhalt and not _verweis(kontext, paper, feld)}
    if "kind" in inhalt and not _art(kontext, paper):
        fehler["kind"] = NICHT_GEFUNDEN
    if "body" in inhalt and not _koerperschaft(kontext, paper, hatte_nummer):
        fehler["body"] = NICHT_GEFUNDEN
    ortschaften = _ortschaften(kontext, paper, neu)
    if ortschaften is None:
        fehler["local_councils"] = NICHT_GEFUNDEN
    if fehler:
        raise CommandError.invalid(ANGABEN_PRUEFEN, fehler)

    # Körperschaft und federführendes Gremium passen zusammen (Issue #756); ohne beides landete die Vorlage still
    # bei der Standardkörperschaft und wäre mit der Nummer dort festgelegt
    if choice.active:
        lead = paper.main_organization
        if paper.body_id is None and lead is None and not hatte_nummer:
            raise CommandError.rule(KOERPERSCHAFT_FEHLT, "body")
        if (
            paper.body_id is not None
            and lead is not None
            and body_service.effective_body_id(lead, choice.default_id) != paper.body_id
        ):
            raise CommandError.rule(KOERPERSCHAFT_ANDERS, "main_organization")
    # Ab der Vorlage zur Freigabe: Inhalt festgeschrieben – Änderungen im Entwurf, als Neufassung oder nach Rücknahme
    if gesperrt and any(vorher[feld] != _wert(paper, feld) for feld in INHALT):
        raise CommandError.rule(paper_version_service.CONTENT_LOCKED_MESSAGE)
    # Ö→NÖ: Steht die Vorlage noch auf einem öffentlichen TOP, erschiene ihr Betreff dort weiter
    if not neu and vorher["is_public"] and not paper.is_public:
        offen = list(paper.agenda_items.filter(is_public=True).select_related("meeting").order_by("meeting__start")[:3])
        if offen:
            tops = ", ".join(f"TOP {item.number} ({item.meeting.name})" for item in offen)
            raise CommandError.rule(
                f"Die Vorlage steht noch auf öffentlichen Tagesordnungspunkten: {tops}. "
                "Bitte zuerst diese TOPs auf nicht-öffentlich stellen.",
                "is_public",
            )
    if "status" in inhalt and not neu:
        if inhalt["status"] not in erlaubt:
            raise CommandError.rule(STATUS_NICHT_WAEHLBAR, "status")
        if paper.status != inhalt["status"] and "withdrawn" in (paper.status, inhalt["status"]):
            kontext.verlange("vorlage.zurueckziehen", RUECKNAHME_OHNE_RECHT)
        paper.status = inhalt["status"]
        # Zurück in den Entwurf (nach der Rücknahme): Der Freigabevermerk gehört zum alten Stand – wie bei der
        # Zurückweisung im Freigabelauf; eine erneute Freigabe setzt ihn wieder
        if paper.status == "draft" and vorher["status"] != "draft":
            paper.approved_by = None
            paper.approved_at = None
            paper.approved_on_behalf_of = None
    _nummer(kontext, paper, hatte_nummer)
    if paper.content_html and not gesperrt:
        # Geänderte Angaben (Datum, Federführung, Nummer …) stehen über die Platzhalter auch in den Textfeldern
        for feld, wert in vorlage_ausgabe.felder_ableiten(paper).items():
            setattr(paper, feld, wert)
    try:
        # Drehscheibe (Issue #534): angelegt, geändert, zurück in den Entwurf – samt TOPs mit ihrem Betreff
        with hub_events.track(kontext.tenant) as tracked:
            tracked.paper(paper)
            paper.save()
            if ortschaften is not None and "local_councils" in inhalt:
                paper.local_councils.set(ortschaften)
            # Stufe „vertraulich“ (Issue #774): erster Kreis, TOPs der Vorlage ziehen mit
            vertraulichkeit.gespeichert(paper, vorher=vorher["is_confidential"], von=kontext.session_user)
    except NumberingError as exc:
        raise CommandError.of(409, "nummernkreis", str(exc)) from None


def _text_im_dokument(paper: SessionPaper, feld: str) -> bool:
    """Kommt das Textfeld aus dem Dokument? Die Erläuterung der Finanzen nur, wenn es den Abschnitt hat."""
    if not paper.content_html:
        return False
    return feld != "financial_impact_note" or vorlagen_inhalt.hat_abschnitt(
        paper.content_html, hausvorlage_service.FINANZEN
    )


def _wert(paper: SessionPaper, feld: str) -> Any:
    return getattr(paper, feld)


def _art(kontext: Kontext, paper: SessionPaper) -> bool:
    """Vorlagenart des Mandanten setzen (aktiv oder unverändert) samt ihrer Grundart; False, wenn unbekannt."""
    kennung = kontext.inhalt["kind"]
    if not kennung:
        paper.kind = None
        return True
    art = SessionPaperKind.objects.filter(tenant=kontext.tenant, pk=kennung).first()
    if art is None or (not art.is_active and art.pk != paper.kind_id):
        return False
    paper.kind = art
    paper.paper_type = art.paper_type
    return True


def _verweis(kontext: Kontext, paper: SessionPaper, feld: str) -> bool:
    """Gremium, Amt oder Person des Mandanten setzen (aktiv oder unverändert); False, wenn unbekannt."""
    kennung = kontext.inhalt[feld]
    if kennung is None:
        setattr(paper, feld, None)
        return True
    if str(getattr(paper, f"{feld}_id") or "") == str(kennung):
        return True
    queryset: models.QuerySet[Any]
    if feld == "originator_person":
        queryset = SessionPerson.objects.filter(tenant=kontext.tenant, is_active=True)
    else:
        queryset = SessionOrganization.objects.filter(tenant=kontext.tenant, is_active=True)
        if feld == "lead_department":
            queryset = queryset.filter(organization_type="department")
    objekt = queryset.filter(pk=kennung).first()
    if objekt is None:
        return False
    setattr(paper, feld, objekt)
    return True


def _ortschaften(kontext: Kontext, paper: SessionPaper, neu: bool) -> list[SessionOrganization] | None:
    """Ortsräte aus „Betrifft Ortschaft“ (Issue #761), aktiv oder unverändert; ``None``, wenn einer unbekannt ist."""
    kennungen = {str(kennung) for kennung in kontext.inhalt.get("local_councils", ())}
    if not kennungen:
        return []
    waehlbar = models.Q(is_active=True)
    if not neu:
        waehlbar |= models.Q(pk__in=paper.local_councils.values("pk"))
    treffer = list(
        SessionOrganization.objects.filter(
            waehlbar, tenant=kontext.tenant, organization_type="local_council", pk__in=kennungen
        )
    )
    return treffer if len(treffer) == len(kennungen) else None


def _koerperschaft(kontext: Kontext, paper: SessionPaper, hatte_nummer: bool) -> bool:
    """Körperschaft aus dem Inhalt; fest ab der Nummer (409), False, wenn unbekannt."""
    kennung = kontext.inhalt["body"]
    if str(paper.body_id or "") == str(kennung or ""):
        return True
    if hatte_nummer:
        raise CommandError.rule(KOERPERSCHAFT_FEST, "body")
    if kennung is None:
        paper.body = None
        return True
    body: SessionBody | None = body_service.selectable(kontext.tenant, paper.body_id).filter(pk=kennung).first()
    if body is None:
        return False
    paper.body = body
    return True


def _nummer(kontext: Kontext, paper: SessionPaper, hatte_nummer: bool) -> None:
    """Nummer von Hand (Altbestand aus einem Vorsystem): nur vor der Vergabe und nur mit „Einstellungen verwalten“."""
    ref = str(kontext.inhalt.get("reference") or "").strip()
    if not ref or ref == paper.reference:
        return
    if hatte_nummer:
        raise CommandError.rule(NUMMER_FEST, "reference")
    if "manage_settings" not in kontext.rechte:
        raise CommandError.of(403, "keine-berechtigung", NUMMER_NUR_EINSTELLUNGEN)
    if SessionPaper.objects.filter(tenant=kontext.tenant, reference=ref).exclude(pk=paper.pk).exists():
        raise CommandError.rule(f"{kontext.tenant.reference_label} {ref} ist bereits vergeben.", "reference")
    paper.reference = ref


@befehl(UNTERNUMMER, recht="create_papers", im_bereich=True)
def unternummer(kontext: Kontext) -> HandlerResult:
    """
    Unternummer anlegen (Issue #150): Ergänzung, Neufassung, Änderungsantrag, Antwort oder Beschlussempfehlung. Die neue
    Vorlage bekommt sofort die Unternummer der Bezugsvorlage (z. B. 22-0593.1).
    """
    parent = _vorlage(kontext, kontext.inhalt["paper"])
    relation = kontext.inhalt["relation_type"]
    labels = dict(SessionPaper.RELATION_CHOICES)
    if not parent.reference:
        raise CommandError.of(
            409,
            "ohne-nummer",
            f"Die Bezugsvorlage hat noch keine {kontext.tenant.reference_label} – Unternummern entstehen erst danach.",
        )
    try:
        # Drehscheibe (Issue #534): neue Vorlage (Unternummer)
        with hub_events.track(kontext.tenant) as tracked:
            child = SessionPaper.objects.create(
                tenant=kontext.tenant,
                parent_paper=parent,
                relation_type=relation,
                name=f"{labels[relation]} zu {parent.reference}: {parent.name}"[:500],
                paper_type=ART_JE_BEZUG.get(relation, parent.paper_type),
                is_public=parent.is_public,
                is_confidential=parent.is_confidential,
                main_organization=parent.main_organization,
                # Körperschaft der Bezugsvorlage (Issue #756), auch wenn sie dort ausdrücklich gewählt ist
                body_id=parent.body_id,
                lead_department=parent.lead_department,
                date=timezone.localdate(),
                created_by=kontext.session_user,
            )
            tracked.paper(child, created=True)
            if child.is_confidential:
                # Titel und Bezug stammen aus der vertraulichen Vorlage: derselbe Kreis (Issue #774)
                vertraulichkeit.uebernehmen(parent, child, von=kontext.session_user)
    except NumberingError as exc:
        raise CommandError.of(409, "nummernkreis", str(exc)) from None
    return kontext.quittung(child, parent=str(parent.pk), relation_type=relation)


# =============================================================================
# Freigabelauf
# =============================================================================


@befehl(VORLEGEN, recht="vorlage.einreichen", im_bereich=True)
def vorlegen(kontext: Kontext) -> HandlerResult:
    """
    Entwurf zur Freigabe vorlegen: Status „In Prüfung“ zusammen mit der Mitzeichnungskette (Issue #81), unter der
    Zeilensperre der Vorlage; danach eine E-Mail an alle Freigabeberechtigten.
    """
    paper = _vorlage(kontext, kontext.inhalt["paper"], sperren=True)
    _status(paper, "draft")
    # Pflichtangabe „Finanzielle Auswirkungen" vor dem Freigabelauf (Issue #81)
    if paper.has_financial_impact is None:
        raise CommandError.of(409, "angabe-fehlt", FINANZEN_FEHLT)
    fehlt = pflicht_luecken(paper)
    if fehlt:
        raise CommandError.of(409, "angabe-fehlt", PFLICHT_FEHLT.format(liste=", ".join(fehlt)))
    paper.status = "review"
    # Drehscheibe (Issue #534): Bearbeitungsstand „In Prüfung“ (nur intern)
    with hub_events.track(kontext.tenant) as tracked:
        tracked.paper(paper)
        paper.save()  # Audit: update über Signal
    # Mitzeichnungskette aus den Regeln aufbauen (Issue #81)
    stationen = cosign_service.build_chain(paper)
    # Mail an die Freigabeberechtigten nach dem Festschreiben bzw. als Ereignis für das Abonnement (Issue #529)
    paper_mail.vorgelegt(kontext.tenant, paper, kontext.session_user)
    return kontext.quittung(paper, status=paper.status, mitzeichnungen=stationen)


@befehl(FREIGEBEN, recht="approve_papers", im_bereich=True)
def freigeben(kontext: Kontext) -> HandlerResult:
    """
    Vorlage freigeben: erst nach vollständiger Mitzeichnung (Issue #81), mit Vier-Augen-Prinzip und Vertretung
    (Issue #222). Die Freigabe vergibt ggf. die Nummer (Issue #150) und veröffentlicht eine öffentliche Vorlage.
    """
    paper = _vorlage(kontext, kontext.inhalt["paper"], sperren=True)
    _status(paper, "review")
    offen = list(cosign_service.pending_blockers(paper).select_related("department")[:5])
    if offen:
        namen = ", ".join(station.department.name for station in offen)
        raise CommandError.of(409, "mitzeichnung-offen", f"Freigabe nicht möglich — Mitzeichnung noch offen: {namen}.")
    vertreten = _berechtigt(kontext, paper, vier_augen=True)
    paper.status = "approved"
    paper.approved_by = kontext.session_user
    paper.approved_on_behalf_of = vertreten
    paper.approved_at = timezone.now()
    try:
        # Drehscheibe (Issue #534): Freigabe veröffentlicht eine öffentliche Vorlage (ris.paper.released)
        with audit.in_vertretung(vertreten), hub_events.track(kontext.tenant) as tracked:
            tracked.paper(paper)
            paper.save()  # Audit: approve-Aktion über Signal; vergibt ggf. die Nummer (Issue #150)
    except NumberingError as exc:
        raise CommandError.of(409, "nummernkreis", f"Freigabe nicht möglich: {exc}") from None
    # Ablage (Issue #154): Mit der Freigabe abgeschlossen gehen die Anlagen an das DMS, wenn so eingestellt
    uebergabe.vorlage_freigegeben(paper, von=kontext.session_user)
    return kontext.quittung(paper, status=paper.status, **_vertretung(vertreten))


@befehl(ZURUECKWEISEN, recht="vorlage.zurueckweisen", im_bereich=True)
def zurueckweisen(kontext: Kontext) -> HandlerResult:
    """Vorlage mit Anmerkungen zurück in den Entwurf; die erstellende Person erfährt es per E-Mail."""
    paper = _vorlage(kontext, kontext.inhalt["paper"], sperren=True)
    _status(paper, "review")
    vertreten = _berechtigt(kontext, paper, vier_augen=False, recht="vorlage.zurueckweisen")
    kommentar = str(kontext.inhalt.get("comment", "")).strip()
    paper.status = "draft"
    paper.approved_by = None
    paper.approved_at = None
    paper.approved_on_behalf_of = None
    # Für die Mail aus dem Abonnement (Issue #529): Das Ereignis nennt nur die Vorlage
    paper.rejection_note = kommentar
    with audit.in_vertretung(vertreten):
        with hub_events.track(kontext.tenant) as tracked:
            tracked.paper(paper)
            paper.save()
        # Zurückweisung mit Kommentar nachvollziehbar machen
        kontext.protokoll(
            "update",
            paper,
            status={"alt": "review", "neu": "draft"},
            zurueckweisungs_kommentar=kommentar[:300],
        )
    paper_mail.zurueckgewiesen(kontext.tenant, paper, kommentar)
    return kontext.quittung(paper, status=paper.status, **_vertretung(vertreten))


def _status(paper: SessionPaper, erwartet: str) -> None:
    if paper.status != erwartet:
        raise CommandError.of(
            409, "falscher-status", f"Aktion nicht möglich: Vorlage ist im Status „{paper.get_status_display()}“."
        )


def _berechtigt(kontext: Kontext, paper: SessionPaper, *, vier_augen: bool, recht: str | None = None) -> Any:
    """Vier-Augen-Prinzip und Vertretung (Issue #222): vertretene Person oder ``None``; sonst 403."""
    try:
        return four_eyes_service.authorize(
            four_eyes_service.PROCESS_PAPER, paper, kontext.session_user, four_eyes=vier_augen, recht=recht
        )
    except four_eyes_service.ApprovalError as exc:
        raise CommandError.of(403, "vier-augen-prinzip", exc.user_message) from None


def _vertretung(vertreten: Any) -> dict[str, str]:
    return {"on_behalf_of": str(vertreten.pk)} if vertreten is not None else {}


# =============================================================================
# Fassungen (Issue #226)
# =============================================================================


@befehl(FASSUNG_SICHERN, recht="edit_papers", im_bereich=True)
def fassung_sichern(kontext: Kontext) -> HandlerResult:
    """„Fassung sichern“: aktuellen Stand von Hand festhalten."""
    paper = _vorlage(kontext, kontext.inhalt["paper"])
    version = paper_version_service.save_manually(
        paper, user=kontext.session_user, note=str(kontext.inhalt.get("note", ""))
    )
    return kontext.quittung(version, number=version.number)


@befehl(FASSUNG_WIEDERHERSTELLEN, recht="edit_papers", im_bereich=True)
def fassung_wiederherstellen(kontext: Kontext) -> HandlerResult:
    """Fassung als neue Fassung wiederherstellen (nur im Entwurf); Hinweise in der Quittung nur mit Kennungen."""
    # Gesperrt wie beim Ändern: Die Fassung setzt auch Amt und Gremium, geprüft wird deshalb am geltenden Stand
    paper = _vorlage(kontext, kontext.inhalt["paper"], sperren=True)
    version = (
        SessionPaperVersion.objects.filter(paper=paper, tenant=kontext.tenant, number=kontext.inhalt["number"])
        .select_related("restored_from")
        .first()
    )
    if version is None or not paper_version_service.version_visible(kontext.rechte, paper, version):
        raise CommandError.of(404, "nicht-gefunden", FASSUNG_UNBEKANNT)
    try:
        ergebnis = paper_version_service.restore(paper, version, user=kontext.session_user, permissions=kontext.rechte)
    except paper_version_service.RestoreRefusedError as exc:
        raise CommandError.of(409, "nicht-wiederherstellbar", str(exc)) from None
    return kontext.quittung(
        ergebnis.version, number=ergebnis.version.number, restored_from=version.number, hints=ergebnis.hints
    )


def pflicht_luecken(paper: SessionPaper) -> list[str]:
    """
    Was vor der Vorlage zur Freigabe noch fehlt (Issue #150): Pflichtangaben der Vorlagenart und, wenn die Vorlage ein
    Dokument aus dem Vorlageneditor hat, leere Pflichtabschnitte. Vorlagen ohne Dokument prüft nur die Angabe zu den
    finanziellen Auswirkungen (wie bisher).
    """
    art = vorlagenart_service.art_fuer(paper)
    regeln = vorlagenart_service.regeln(art, paper.paper_type)
    fehlt = [
        vorlagenart_service.PFLICHTANGABEN[feld] for feld in regeln.pflichtangaben if getattr(paper, feld) in (None, "")
    ]
    if paper.content_html:
        fehlt += vorlagen_inhalt.pflichtluecken(paper.content_html, vorlage_ausgabe.dokument(paper).gliederung)
    return fehlt


@befehl(DOKUMENT_SPEICHERN, recht="edit_papers", im_bereich=True)
def dokument_speichern(kontext: Kontext) -> HandlerResult:
    """
    Dokument aus dem Vorlageneditor speichern: bereinigt, in der Gliederung der Art, mit abgeleiteten Textfeldern.
    Ab der Vorlage zur Freigabe festgeschrieben wie die übrigen Inhalte; die letzte Bearbeitung (Vier-Augen-Prinzip)
    hält das Signal der Vorlage fest (``four_eyes_service.track_paper_edit``).
    """
    paper = _vorlage(kontext, kontext.inhalt["paper"], sperren=True)
    if paper_version_service.content_locked(paper):
        raise CommandError.of(409, "festgeschrieben", paper_version_service.CONTENT_LOCKED_MESSAGE)
    # Gleichzeitig im Editor: nicht still überschreiben, was jemand anderes inzwischen gespeichert hat
    basis = kontext.inhalt.get("stand")
    if basis is not None and basis != vorlagen_inhalt.stand(paper):
        raise CommandError.of(409, "veraltet", STAND_VERALTET)
    roh = str(kontext.inhalt["content_html"])
    if not vorlagen_inhalt.in_abschnitten(roh):
        raise CommandError.rule(KEINE_ABSCHNITTE, "content_html")
    gliederung = vorlage_ausgabe.dokument(paper).gliederung
    paper.content_html = vorlagen_inhalt.normalisieren(roh, gliederung)
    for feld, wert in vorlage_ausgabe.felder_ableiten(paper).items():
        setattr(paper, feld, wert)
    # Drehscheibe (Issue #534): Texte geändert – wie beim Ändern der Vorlage samt TOPs
    with hub_events.track(kontext.tenant) as tracked:
        tracked.paper(paper)
        paper.save()
    luecken = vorlagen_inhalt.pflichtluecken(paper.content_html, gliederung)
    # Neuer Stand unter der Sperre: Der Editor baut sein nächstes Speichern darauf auf
    return kontext.quittung(paper, status=paper.status, pflicht_leer=len(luecken), stand=vorlagen_inhalt.stand(paper))


def _vorlage(kontext: Kontext, kennung: Any, *, sperren: bool = False) -> SessionPaper:
    """Vorlage des Mandanten, nichtöffentliche nur mit dem NÖ-Sichtrecht (sonst 404)."""
    sichtbar = SessionPaper.objects.filter(paper_q(kontext.rechte))
    vorlage: SessionPaper = kontext.hole(sichtbar, kennung, meldung=UNBEKANNT, sperren=sperren)
    return vorlage


def inhalt_aus_formular(form: Any, felder: Iterable[str] | None = None) -> dict[str, Any]:
    """
    Werte eines Django-Formulars in der Form des Vertrags: Objekte als Kennung, Daten als ISO-Datum.

    ``felder``: nur diese Felder (sonst alle gültigen). Für die Views von Vorlagen (``views/papers.py``).
    """
    namen = felder if felder is not None else form.cleaned_data
    inhalt: dict[str, Any] = {}
    for name in namen:
        if name not in form.cleaned_data:
            continue
        wert = form.cleaned_data[name]
        if isinstance(wert, models.Model):
            wert = str(wert.pk)
        elif isinstance(wert, datetime.date):
            wert = wert.isoformat()
        elif isinstance(wert, models.QuerySet):
            wert = [str(objekt.pk) for objekt in wert]
        inhalt[name] = wert
    return inhalt
