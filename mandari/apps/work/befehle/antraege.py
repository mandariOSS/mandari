# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente der Fraktion als Befehle (Anträge, Anfragen …; Issue #1590): anlegen, speichern, Status, Papierkorb,
frühere Fassungen.

Dokumente sind interne Daten von Work, eigene ``mandari:``-Typen und nie OParl-Typen: Ein Antrag der Fraktion ist kein
``Paper``, solange ihn die Verwaltung nicht als Vorlage führt (``docs/adr/20261105-eine-schnittstelle-api-first.md``,
Regel 3). Die Verträge heißen deshalb ``work.document.*`` wie die Ereignisse der Dokumente.

Zugriff prüft jede Fachfunktion mit der Zugriffsregel des Dokuments (``Motion.access_level``, ``can_edit``,
``can_delete``, ``can_manage``) mit denselben Meldungen und Statuscodes wie bisher die Views. Das Prüfprotokoll nennt
Dokumente nur als „Dokument“, nie mit Titel: Die Hash-Kette lässt sich nicht bereinigen, und nicht jede Person mit
Einsicht in die Historie sieht das Dokument (wie ``freigaben.log_guest_download``). Das Speichern des Textes steht
nicht im Prüfprotokoll; seine Geschichte sind die Fassungen (``MotionRevision``).
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any, Final, cast

from django.db import transaction
from django.utils import timezone

from apps.work.sanitize import sanitize_editor_html
from hub.commands import CommandError, HandlerResult

from ..motions import neuladen
from ..motions.models import (
    DocumentFolder,
    Motion,
    MotionRevision,
    MotionTemplate,
    MotionType,
    OrganizationLetterhead,
    StatusTransitionError,
    content_fingerprint,
)
from ..motions.services import (
    KONFLIKT_HINWEIS,
    META_UEBERHOLT_HINWEIS,
    FremdeAuswahlError,
    document_type_for,
    inhalt_ueberholt,
    letterhead_for,
    lock_for_save,
    meta_stand_zaehlen,
)
from . import Kontext, befehl

logger = logging.getLogger("apps.work.motions")

ANLEGEN: Final = "work.document.create"
SPEICHERN: Final = "work.document.save"
STATUS_AENDERN: Final = "work.document.change_status"
IN_DEN_PAPIERKORB: Final = "work.document.trash"
WIEDERHERSTELLEN: Final = "work.document.restore"
ENDGUELTIG_LOESCHEN: Final = "work.document.purge"
PAPIERKORB_LEEREN: Final = "work.trash.empty"
FASSUNG_WIEDERHERSTELLEN: Final = "work.revision.restore"

#: Beschreibung der Dokumente im Prüfprotokoll (ohne Titel, siehe Moduldokumentation)
DOKUMENT: Final = "Dokument"

DOKUMENT_UNBEKANNT: Final = "Das Dokument ist nicht bekannt."
ORDNER_UNBEKANNT: Final = "Ordner nicht gefunden."
FASSUNG_UNBEKANNT: Final = "Die Fassung ist nicht bekannt."
KEINE_BERECHTIGUNG: Final = "Keine Berechtigung"
KEIN_ZUGRIFF: Final = "Kein Zugriff auf dieses Dokument."
FREIGEBEN_NUR_MIT_RECHT: Final = "Freigeben dürfen nur Mitglieder mit dem Recht „Anträge freigeben“."
#: Status, die die Einreichung als freigegeben liest (``ris_submission.can_submit``)
FREIGEGEBENE_STATUS: Final = frozenset({"approved", "submitted"})
KEIN_ZUGRIFF_GELOESCHT: Final = "Keine Berechtigung für dieses Dokument."
UNGUELTIGE_AUSWAHL: Final = "Ungültiger Dokumenttyp oder Briefkopf."
TITEL_FEHLT: Final = "Titel ist erforderlich."
ENDGUELTIG_NUR_BERECHTIGTE: Final = "Endgültig löschen dürfen nur Autor:in oder Berechtigte zum Löschen von Anträgen."
#: Fassung, die das Speichern ohne eigene Angabe anlegt
AUTOMATISCH: Final = "Automatische Speicherung"


def dokument(kontext: Kontext, kennung: Any = None, *, sperren: bool = False, **bezug: Any) -> Motion:
    """Dokument der Organisation (auch im Papierkorb); sonst 404."""
    gefunden: Motion = kontext.hole(
        Motion,
        kennung if kennung is not None else kontext.inhalt["document"],
        meldung=DOKUMENT_UNBEKANNT,
        sperren=sperren,
        **bezug,
    )
    return gefunden


def zugaengliches_dokument(kontext: Kontext, kennung: Any = None, *, abfrage: Any = None) -> Motion:
    """
    Dokument der Organisation oder ein Dokument einer anderen Organisation, das die Person über eine Freigabe an ihre
    Organisation erreicht (Issue #582, ``Motion.access_level``); sonst 404 wie bei jeder fremden Kennung.

    Nur für die Befehle, die Mitglieder anderer Organisationen ausdrücklich ausführen dürfen: Titel und Text speichern,
    live sichern, kommentieren und Kommentare erledigen. Alle anderen Befehle holen Dokumente mit ``dokument`` nur in
    der eigenen Organisation; Verwaltung, Status, Angaben, Anhänge und Freigaben bleiben so bei der Eigentümerin.
    """
    kennung = kennung if kennung is not None else kontext.inhalt["document"]
    gefunden: Motion | None = (abfrage if abfrage is not None else Motion.objects.all()).filter(pk=kennung).first()
    if gefunden is None:
        raise CommandError.of(404, "nicht-gefunden", DOKUMENT_UNBEKANNT)
    if gefunden.organization_id == kontext.organization.pk:
        return gefunden
    if kontext.membership is None or gefunden.access_level(kontext.membership, status_lock=False) == "none":
        raise CommandError.of(404, "nicht-gefunden", DOKUMENT_UNBEKANNT)
    return gefunden


def bearbeitbar(kontext: Kontext, *, sperren: bool = False) -> Motion:
    """Dokument, das die Person bearbeiten darf (``can_edit``), sonst 403 wie bisher an den Views."""
    gefunden = dokument(kontext, sperren=sperren)
    if not gefunden.can_edit(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_ZUGRIFF)
    return gefunden


def _aus_organisation(kontext: Kontext, modell: Any, kennung: Any) -> Any:
    """Objekt der Organisation oder ``None`` (ohne Kennung oder fremd): Fremdes bleibt wie bisher unbeachtet."""
    if not kennung:
        return None
    with contextlib.suppress(modell.DoesNotExist):
        return modell.objects.get(id=kennung, organization=kontext.organization)
    return None


# =============================================================================
# Anlegen
# =============================================================================


@befehl(ANLEGEN, recht="motions.create")
def anlegen(kontext: Kontext) -> HandlerResult:
    """Dokument anlegen: Entwurf mit der Person als Autorin und Federführung, optional aus einer Vorlage."""
    from ..motions import references

    inhalt = kontext.inhalt
    titel = str(inhalt["title"]).strip()
    if not titel:
        raise CommandError.rule(TITEL_FEHLT, "title")
    motion = Motion(
        organization=kontext.organization,
        author=kontext.membership,
        title=titel,
        summary=str(inhalt.get("summary") or "").strip(),
        status="draft",
        responsible=kontext.membership,  # Standard: Federführung = Autor
    )

    # Bezugsantrag und Sichtbarkeit (Issue #735): nur sichtbare Bezugsanträge, Sichtbarkeit nur mit Freigaberecht
    fehler = references.apply_to_new_document(
        motion,
        kontext.membership,
        {"parent_motion": inhalt.get("parent_document") or "", "visibility": inhalt.get("visibility") or ""},
    )
    if fehler:
        raise CommandError.rule(fehler, "parent_document")

    # Ordner-Ablage: Dokument im gewählten Ordner anlegen
    if inhalt.get("folder"):
        ordner = (
            cast(Any, DocumentFolder)
            .visible_to(kontext.organization, kontext.membership)
            .filter(pk=inhalt["folder"])
            .first()
        )
        if ordner is None:
            raise CommandError.of(404, "nicht-gefunden", ORDNER_UNBEKANNT)
        motion.folder = ordner
        # „Nichtöffentliche Vorgänge“: alle Vereidigten sehen es über den Ordner; gespeichert als „privat“
        # für den Rückfall auf eine ältere Version, Freigaben gibt es dort nicht (Issue #873)
        if ordner.is_sworn_in_only():
            motion.visibility = "private"

    dokumenttyp = _aus_organisation(kontext, MotionType, inhalt.get("document_type"))
    if dokumenttyp is not None:
        motion.document_type = dokumenttyp
    if inhalt.get("motion_type"):
        motion.motion_type = inhalt["motion_type"]

    vorlage = _aus_organisation(kontext, MotionTemplate, inhalt.get("template"))
    if vorlage is not None:
        motion.template = vorlage
        if vorlage.letterhead:
            motion.letterhead = vorlage.letterhead
        # Inhalt aus der Vorlage, Platzhalter ersetzt
        if vorlage.content_template:
            from ..motions.export_service import replace_placeholders

            cast(Any, motion).set_content_encrypted(
                sanitize_editor_html(replace_placeholders(vorlage.content_template, motion))
            )

    # Briefpapier (geht dem der Vorlage vor)
    briefpapier = _aus_organisation(kontext, OrganizationLetterhead, inhalt.get("letterhead"))
    if briefpapier is not None:
        motion.letterhead = briefpapier

    motion.save()
    # Standard-Checkliste des Dokumenttyps anlegen
    cast(Any, motion).apply_default_checklist()
    kontext.protokoll("create", motion, beschreibung=DOKUMENT)
    return kontext.quittung(motion)


# =============================================================================
# Speichern (Editor)
# =============================================================================


def _schreibstufe(motion: Motion, membership: Any) -> bool:
    return motion.editor_access_level(membership) in ("edit", "admin")


def _aenderungen(kontext: Kontext, motion: Motion) -> dict[str, Any]:
    """
    Mitgeschickte Angaben (Feld des Dokuments: neuer Wert). Ein leerer Titel ändert nichts (wie bisher); Gäste ändern
    nur Titel und Text, Zusammenfassung, Dokumenttyp und Briefpapier bleiben für sie unberührt (Issue #76).
    """
    inhalt = kontext.inhalt
    aenderungen: dict[str, Any] = {}
    titel = str(inhalt.get("title") or "").strip()
    if titel:
        aenderungen["title"] = titel
    # Mitglieder anderer Organisationen wie Gäste: Dokumenttyp und Briefpapier gehören der Eigentümerin (Issue #582)
    if kontext.membership.is_guest or motion.is_external_for(kontext.membership):
        return aenderungen
    # Nur übernehmen, wenn mitgeschickt: Der Editor sendet die beim Anlegen erfasste Zusammenfassung nicht mit (#183)
    if "summary" in inhalt:
        aenderungen["summary"] = str(inhalt["summary"]).strip()
    try:
        if "document_type" in inhalt:
            aenderungen["document_type"] = document_type_for(kontext.organization, inhalt["document_type"] or "")
        if "letterhead" in inhalt:
            gewaehlt = str(inhalt["letterhead"] or "")
            # Das dokumenteigene Briefpapier (#1600) steht in keiner Auswahl der Organisation
            eigenes = next(
                (b for b in OrganizationLetterhead.alle.filter(dokument=motion) if str(b.id) == gewaehlt), None
            )
            aenderungen["letterhead"] = eigenes or letterhead_for(kontext.organization, gewaehlt)
    except FremdeAuswahlError as fehler:
        raise CommandError.rule(UNGUELTIGE_AUSWAHL, "document_type") from fehler
    return aenderungen


def _meta_pruefen(kontext: Kontext, motion: Motion) -> None:
    """Überholte Aufrufe für Titel, Dokumenttyp und Briefpapier schreiben nichts (#1199): 409 mit dem Stand."""
    mit_meta = any(feld in kontext.inhalt for feld in ("title", "document_type", "letterhead"))
    basis = kontext.inhalt.get("meta_version")
    if isinstance(basis, str):
        # Aus dem Formular; eine unlesbare Angabe passt zu keinem Stand (der Zähler ist nie negativ)
        basis = int(basis) if basis.isascii() and basis.isdigit() and len(basis) <= 9 else -1
    if not meta_stand_zaehlen(motion, mit_meta=mit_meta, basis=basis):
        raise CommandError.of(409, "meta-ueberholt", META_UEBERHOLT_HINWEIS, meta_version=motion.meta_version)


@befehl(SPEICHERN, recht="motions.view", gaeste=True)
def speichern(kontext: Kontext) -> HandlerResult:
    """
    Titel, Zusammenfassung, Dokumenttyp, Briefpapier und Text speichern; geschrieben werden nur die mitgeschickten
    Felder. Schreibstufe im Editor nötig (``editor_access_level``, mit Status-Sperre). Mitglieder anderer
    Organisationen mit der Stufe „Bearbeiten“ speichern Titel und Text eines Dokuments, das mit ihrer Organisation geteilt
    ist (Issue #582).
    """
    motion = zugaengliches_dokument(kontext)
    if not _schreibstufe(motion, kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    aenderungen = _aenderungen(kontext, motion)

    if "content" not in kontext.inhalt:
        # Mit Live-Zusammenarbeit sichert Yjs den Text; der Editor schickt dann nur Titel, Dokumenttyp und Briefpapier
        # (#1018). Text und Kollaborationsstand bleiben unberührt.
        motion = lock_for_save(motion)
        _meta_pruefen(kontext, motion)
        for feld, wert in aenderungen.items():
            setattr(motion, feld, wert)
        motion.save(update_fields=["updated_at", *aenderungen])
        return kontext.quittung(motion, meta_version=motion.meta_version)

    # Gespeichert wird nur die Positivliste des Editors (apps/work/sanitize.py), vor der Zeilensperre bereinigt
    neu = sanitize_editor_html(kontext.inhalt["content"])
    # Frisch und gesperrt lesen: Seit dem Laden können Status, Sichtbarkeit, Ordner, Papierkorb oder die Einreichung
    # an anderer Stelle geändert worden sein. Die Stufe gilt für diesen Stand, geschrieben werden nur die eigenen Felder.
    motion = lock_for_save(motion)
    if not _schreibstufe(motion, kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    try:
        alt = motion.get_content_decrypted() or ""
    except Exception:
        alt = ""
    # Konflikt sichtbar machen statt still überschreiben (#184)
    if inhalt_ueberholt(
        str(kontext.inhalt.get("base_content_hash") or ""), bool(kontext.inhalt.get("force")), alt, neu
    ):
        raise CommandError.of(409, "konflikt", KONFLIKT_HINWEIS, content_hash=content_fingerprint(alt))
    _meta_pruefen(kontext, motion)
    for feld, wert in aenderungen.items():
        setattr(motion, feld, wert)

    # Fassung des bisherigen Textes, wenn er sich ändert
    if alt and alt != neu:
        try:
            # Eigener Sicherungspunkt: Scheitert die Fassung, bleibt die Transaktion benutzbar
            with transaction.atomic():
                fassung = MotionRevision(
                    motion=motion,
                    version=motion.revisions.count() + 1,
                    changed_by=kontext.membership,
                    change_summary=str(kontext.inhalt.get("change_summary") or AUTOMATISCH),
                )
                cast(Any, fassung).set_content_encrypted(alt)
                fassung.save()
        except Exception as e:
            logger.exception(f"[DocumentEditor] REVISION CREATION FAILED: {e}")

    cast(Any, motion).set_content_encrypted(neu)
    felder = ["content_encrypted", "updated_at", *aenderungen]
    geaendert = neu != alt
    if geaendert:
        # Ein gespeicherter Text macht den Kollaborationsstand veraltet (#184): verwerfen, der Client übernimmt HTML
        motion.set_yjs_state(None)
        felder += Motion.YJS_FIELDS
    motion.save(update_fields=felder)
    if geaendert:
        neuladen.nach_dem_festschreiben(motion)
    return kontext.quittung(
        motion, content_hash=content_fingerprint(neu), meta_version=motion.meta_version, content_changed=geaendert
    )


# =============================================================================
# Status
# =============================================================================


@befehl(STATUS_AENDERN, recht="motions.edit")
def status_aendern(kontext: Kontext) -> HandlerResult:
    """Status nach der Übergangsmatrix ändern (``Motion.VALID_TRANSITIONS``), einziger Weg dafür."""
    motion = bearbeitbar(kontext, sperren=True)
    neu = kontext.inhalt["status"]
    alt = motion.status
    gesperrt = motion.is_status_locked
    # Wer ein Dokument in einen freigegebenen Status bringt, gibt es frei: nur mit „Anträge freigeben“, auch über
    # Umwege wie „Bei der Verwaltung“ → „Eingereicht“. Zwischen „Freigegeben“ und „Eingereicht“ bleibt es frei.
    if (
        neu in FREIGEGEBENE_STATUS
        and alt not in FREIGEGEBENE_STATUS
        and neu in motion.VALID_TRANSITIONS.get(alt, [])
        and not kontext.darf("motions.approve")
    ):
        raise CommandError.of(403, "keine-berechtigung", FREIGEBEN_NUR_MIT_RECHT)
    try:
        motion.transition_to(neu)
    except StatusTransitionError as fehler:
        labels = dict(Motion.STATUS_CHOICES)
        satz = f"Ungültiger Statusübergang von „{labels.get(alt, alt)}“ zu „{labels[neu]}“."
        raise CommandError.rule(satz, "status") from fehler
    kontext.protokoll("status", motion, beschreibung=DOKUMENT, status=neu, vorher=alt)
    # Über die Sperrgrenze (Motion.EDITABLE_STATUSES): offene Editoren laden neu und erhalten ihre neue Stufe; das
    # auslösende Fenster hat vorher gesichert und lädt selbst neu (#1018)
    if motion.is_status_locked != gesperrt:
        from ..motions.consumers import fenster_kennung

        neuladen.nach_dem_festschreiben(motion, ausser_fenster=fenster_kennung(kontext.inhalt.get("window")))
    return kontext.quittung(motion, status=motion.status)


# =============================================================================
# Papierkorb
# =============================================================================


def sichtbarer_papierkorb(membership: Any) -> Any:
    """Gelöschte Dokumente, die das Mitglied sehen darf – nie fremde private."""
    return cast(Any, Motion).visible_to(membership, include_deleted=True).filter(status="deleted")


def geloeschtes_dokument(kontext: Kontext) -> Motion:
    """Gelöschtes Dokument zum Wiederherstellen oder Löschen; 404, wenn nicht sichtbar, 403 ohne Bearbeiten."""
    gefunden: Motion = kontext.hole(
        sichtbarer_papierkorb(kontext.membership),
        kontext.inhalt["document"],
        meldung=DOKUMENT_UNBEKANNT,
        organization=kontext.organization,
    )
    if not gefunden.can_edit(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_ZUGRIFF_GELOESCHT)
    return gefunden


@befehl(IN_DEN_PAPIERKORB, recht="motions.view")
def in_den_papierkorb(kontext: Kontext) -> HandlerResult:
    """In den Papierkorb: Schreibstufe im Editor und Löschrecht (``Motion.can_delete``), nie Gäste."""
    motion = dokument(kontext)
    if kontext.membership.is_guest or not _schreibstufe(motion, kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    if not motion.can_delete(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    motion.status = "deleted"
    motion.deleted_at = timezone.now()
    # Nur diese Felder: Was inzwischen an anderer Stelle gespeichert wurde, bleibt unberührt
    motion.save(update_fields=["status", "deleted_at", "updated_at"])
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, papierkorb=True)
    return kontext.quittung(motion, status=motion.status)


@befehl(WIEDERHERSTELLEN, recht="motions.edit")
def wiederherstellen(kontext: Kontext) -> HandlerResult:
    """Aus dem Papierkorb als Entwurf wiederherstellen."""
    motion = geloeschtes_dokument(kontext)
    motion.status = "draft"
    motion.deleted_at = None
    # Nur diese Felder: Was inzwischen an anderer Stelle gespeichert wurde, bleibt unberührt
    motion.save(update_fields=["status", "deleted_at", "updated_at"])
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, papierkorb=False)
    return kontext.quittung(motion, status=motion.status)


def _im_papierkorb_sperren(kennungen: list[Any]) -> set[Any]:
    """
    Dokumente im Papierkorb vor dem endgültigen Löschen sperren, in fester Reihenfolge (Issue #1820): Der stündliche
    Lauf sperrt erst das Dokument, dann den Kettenkopf des Protokolls; dieselbe Reihenfolge verhindert Verklemmungen.
    Ergebnis: die Kennungen, die noch im Papierkorb liegen.
    """
    # mandant: Die Aufrufer übergeben Dokumente, die sie in der Organisation geladen haben
    return set(
        Motion.objects.select_for_update()
        .filter(pk__in=kennungen, status="deleted")
        .order_by("pk")
        .values_list("pk", flat=True)
    )


@befehl(ENDGUELTIG_LOESCHEN, recht="motions.edit")
def endgueltig_loeschen(kontext: Kontext) -> HandlerResult:
    """Endgültig löschen: eigene Dokumente bzw. ``motions.delete`` (``Motion.can_delete``)."""
    motion = geloeschtes_dokument(kontext)
    if not motion.can_delete(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", ENDGUELTIG_NUR_BERECHTIGTE)
    # Das Dokument vor dem Protokoll sperren, wie der automatische Lauf (``papierkorb``): erst Dokument, dann Kettenkopf
    if not _im_papierkorb_sperren([motion.pk]):
        raise CommandError.of(404, "nicht-gefunden", DOKUMENT_UNBEKANNT)
    quittung = kontext.quittung(motion)
    kontext.protokoll("delete", motion, beschreibung=DOKUMENT)
    motion.delete()
    return quittung


@befehl(PAPIERKORB_LEEREN, recht="motions.edit")
def papierkorb_leeren(kontext: Kontext) -> HandlerResult:
    """Papierkorb leeren: nur, was die Person endgültig löschen darf – nie fremde Dokumente."""
    zu_loeschen = [
        motion for motion in sichtbarer_papierkorb(kontext.membership) if motion.can_delete(kontext.membership)
    ]
    # Wie beim einzelnen Dokument: erst die Dokumente sperren, dann protokollieren (nur, was noch im Papierkorb liegt)
    gesperrt = _im_papierkorb_sperren([motion.pk for motion in zu_loeschen])
    zu_loeschen = [motion for motion in zu_loeschen if motion.pk in gesperrt]
    for motion in zu_loeschen:
        kontext.protokoll("delete", motion, beschreibung=DOKUMENT)
    Motion.objects.filter(pk__in=[motion.pk for motion in zu_loeschen]).delete()
    return HandlerResult(reference=str(kontext.organization.pk), data={"count": len(zu_loeschen)})


# =============================================================================
# Frühere Fassung wiederherstellen
# =============================================================================


def _darf_wiederherstellen(motion: Motion, membership: Any) -> bool:
    """Verwaltungsrecht und Schreibstufe mit Status-Sperre – eine Wiederherstellung ändert den Inhalt wie der Editor."""
    return motion.can_manage(membership) and _schreibstufe(motion, membership)


@befehl(FASSUNG_WIEDERHERSTELLEN, recht="motions.edit")
def fassung_wiederherstellen(kontext: Kontext) -> HandlerResult:
    """Den Text einer früheren Fassung wiederherstellen; der bisherige Text bleibt als Fassung erhalten."""
    motion = dokument(kontext)
    fassung: MotionRevision = kontext.hole(
        MotionRevision, kontext.inhalt["revision"], meldung=FASSUNG_UNBEKANNT, motion=motion
    )
    if not _darf_wiederherstellen(motion, kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    # Vor der Zeilensperre bereinigen, damit ein langer Inhalt die Zeile nicht hält
    wiederhergestellt = sanitize_editor_html(cast(Any, fassung).get_content_decrypted())
    # Frisch und gesperrt lesen (wie beim Speichern): Ist das Dokument inzwischen freigegeben oder eingereicht, ändert
    # die Wiederherstellung den Inhalt nicht mehr
    motion = lock_for_save(motion)
    if not _darf_wiederherstellen(motion, kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)

    # Bisherigen Text als Fassung sichern
    version = motion.revisions.count() + 1
    sicherung = MotionRevision(
        motion=motion,
        version=version,
        changed_by=kontext.membership,
        change_summary=f"Automatische Sicherung vor Wiederherstellung von v{fassung.version}",
    )
    cast(Any, sicherung).set_content_encrypted(cast(Any, motion).get_content_decrypted())
    sicherung.save()

    cast(Any, motion).set_content_encrypted(wiederhergestellt)
    # Kollaboration: Yjs-Zustand verwerfen, damit alle Clients nach dem Neuladen aus dem HTML beginnen
    motion.set_yjs_state(None)
    # Nur Inhalt und Kollaborationsstand: Status, Sichtbarkeit oder Ordner bleiben, wie sie gespeichert sind
    motion.save(update_fields=["content_encrypted", *Motion.YJS_FIELDS, "updated_at"])

    neue_version = version + 1
    markierung = MotionRevision(
        motion=motion,
        version=neue_version,
        changed_by=kontext.membership,
        change_summary=f"Wiederhergestellt von Version {fassung.version}",
    )
    cast(Any, markierung).set_content_encrypted(wiederhergestellt)
    markierung.save()
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, fassung=fassung.version)
    neuladen.nach_dem_festschreiben(motion, version=neue_version)
    return kontext.quittung(motion, version=neue_version)
