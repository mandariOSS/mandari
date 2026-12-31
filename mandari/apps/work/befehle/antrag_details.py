# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Angaben und Abstimmung an einem Dokument der Fraktion als Befehle (Issue #1590): Zuständigkeit, Mitarbeit, Themen,
Ordner, Frist, Bezüge, Checkliste, Kommentare, Änderungsvorschläge und Freigabe-Anfragen.

Rechte und Meldungen wie bisher an den Views (``apps/work/motions/views/actions.py``): Angaben ändert, wer das
Dokument bearbeiten darf (``Motion.can_edit``); kommentieren auch Gäste mit passender Freigabe. Benachrichtigungen
entstehen als Ereignis in der Transaktion des Befehls (Abonnement „benachrichtigung“, ``apps.work.motions.ereignisse``)
oder, wenn es ausgeschaltet ist, wie bisher direkt nach dem Festschreiben.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from typing import Any, Final, cast

from django.db import transaction
from django.utils import timezone

from hub.commands import CommandError, HandlerResult
from hub.commands.fachfunktion import LEERE_ANGABE

from .. import echtzeit
from ..e2e import dienste as e2e_dienste
from ..e2e import models as e2e_models
from ..motions import ereignisse, references, vorschlaege
from ..motions import organisationsfreigaben as freigabe_dienst
from ..motions.models import DocumentFolder, Motion, MotionApproval, MotionChecklistItem, MotionComment, MotionShare
from . import Kontext, befehl, e2e
from .antraege import DOKUMENT, KEINE_BERECHTIGUNG, TITEL_FEHLT, bearbeitbar, dokument, zugaengliches_dokument

logger = logging.getLogger("apps.work.motions")

FEDERFUEHRUNG: Final = "work.document.assign"
MITARBEIT: Final = "work.document.assign_contributors"
THEMEN: Final = "work.document.assign_topics"
VERSCHIEBEN: Final = "work.document.move"
FRIST: Final = "work.document.change_due_date"
BEZUGSANTRAG: Final = "work.document.link_parent"
BEZUGSSITZUNG: Final = "work.document.link_meeting"
PUNKT_ANLEGEN: Final = "work.checklistitem.create"
PUNKT_UMSCHALTEN: Final = "work.checklistitem.toggle"
PUNKT_LOESCHEN: Final = "work.checklistitem.delete"
KOMMENTIEREN: Final = "work.comment.create"
VERSCHLUESSELT_KOMMENTIEREN: Final = "work.encrypted_comment.create"
KOMMENTAR_ERLEDIGEN: Final = "work.comment.resolve"
FREIGABE_ANFRAGEN: Final = "work.approval.request"
FREIGABE_ENTSCHEIDEN: Final = "work.approval.decide"

MITGLIED_UNBEKANNT: Final = "Das Mitglied ist nicht bekannt."
ORDNER_UNBEKANNT: Final = "Ordner nicht gefunden"
PUNKT_UNBEKANNT: Final = "Der Punkt der Checkliste ist nicht bekannt."
KOMMENTAR_UNBEKANNT: Final = "Der Kommentar ist nicht bekannt."
ANTWORT_OHNE_KOMMENTAR: Final = "Die Antwort gehört zu keinem Kommentar dieses Dokuments."
#: Ende-zu-Ende-Verschlüsselung eingeschaltet (Issue #1697): Mitglieder der Gruppe schreiben nur verschlüsselt
NUR_VERSCHLUESSELT: Final = (
    "Diese Organisation verschlüsselt Kommentare Ende-zu-Ende; mandari nimmt Ihre Kommentare nur verschlüsselt an."
)
KOMMENTAR_VORHANDEN: Final = "Einen Kommentar mit dieser Kennung gibt es schon."
#: Beschreibung im Prüfprotokoll der Eigentümerin für Kommentare von Mitgliedern anderer Organisationen (ohne Titel)
KOMMENTAR_EXTERN: Final = "Kommentar einer anderen Organisation zu einem Dokument"
FREIGABE_UNBEKANNT: Final = "Die Freigabe-Anfrage ist nicht bekannt."
ZUWEISUNG_VERWEIGERT: Final = (
    "Die Person hat keinen Zugriff auf dieses Dokument; zuweisen darf nur, wer das Dokument teilen darf."
)
ANFRAGE_VERWEIGERT: Final = (
    "Die angefragte Person hat keinen Zugriff; freigeben darf nur, wer das Dokument teilen darf."
)
SCHON_ENTSCHIEDEN: Final = "Diese Freigabe wurde bereits entschieden."
#: Entscheidungen über einen Änderungsvorschlag (Vertrag) -> Werte in ``apps.work.motions.vorschlaege``
ENTSCHEIDUNGEN: Final = {"accept": vorschlaege.ANNEHMEN, "reject": vorschlaege.ABLEHNEN}


def _mitglieder(kontext: Kontext, kennungen: Sequence[Any]) -> Any:
    from apps.tenants.models import Membership

    return Membership.objects.filter(id__in=list(kennungen), organization=kontext.organization, is_active=True)


def _zuweisen_erlaubt(motion: Motion, actor: Any, members: Sequence[Any]) -> bool:
    """
    Federführung und Mitarbeit erhalten Zugang zum Dokument. Personen, die es bisher nicht sehen durften, zuzuweisen,
    ist damit eine Freigabe – nur mit Freigaberecht (``Motion.can_share``).
    """
    return all(motion.can_access(member) for member in members) or motion.can_share(actor)


def benachrichtigen(aufruf: Callable[[], Any]) -> None:
    """
    Ohne Abonnement „benachrichtigung“ wie bisher direkt benachrichtigen, in der Transaktion des Befehls und in einem
    eigenen Sicherungspunkt: Ein Fehler beim Benachrichtigen bricht die Änderung nicht ab.
    """
    try:
        with transaction.atomic():
            aufruf()
    except Exception:
        logger.exception("[Dokumente] Benachrichtigung fehlgeschlagen")


# =============================================================================
# Zuständigkeit, Mitarbeit, Themen, Ordner, Frist, Bezüge
# =============================================================================


@befehl(FEDERFUEHRUNG, recht="motions.edit")
def federfuehrung(kontext: Kontext) -> HandlerResult:
    """Federführung übertragen oder entfernen; die neu zuständige Person wird benachrichtigt."""
    from apps.work.notifications.services import NotificationHub

    motion = bearbeitbar(kontext, sperren=True)
    vorher = motion.responsible_id
    kennung = kontext.inhalt.get("responsible")
    if kennung:
        person = _mitglieder(kontext, [kennung]).first()
        if person is None:
            raise CommandError.of(404, "nicht-gefunden", MITGLIED_UNBEKANNT)
        # Federführung öffnet das Dokument: wer es damit erst zugänglich macht, gibt es frei
        if not _zuweisen_erlaubt(motion, kontext.membership, [person]):
            raise CommandError.of(403, "keine-berechtigung", ZUWEISUNG_VERWEIGERT)
        motion.responsible = person
    else:
        motion.responsible = None
    neu_zugewiesen = motion.responsible is not None and motion.responsible_id != vorher
    motion.save(update_fields=["responsible", "updated_at"])
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, federfuehrung=str(motion.responsible_id or ""))
    if neu_zugewiesen and not ereignisse.melden(
        ereignisse.ZUGEWIESEN, motion, kontext.membership, responsible=motion.responsible_id
    ):
        zustaendig, membership = motion.responsible, kontext.membership
        benachrichtigen(lambda: NotificationHub.notify_motion_assigned(motion, zustaendig, membership))
    return kontext.quittung(motion)


@befehl(MITARBEIT, recht="motions.edit")
def mitarbeit(kontext: Kontext) -> HandlerResult:
    """Mitarbeitende festlegen (ersetzt die bisherige Liste); unbekannte Kennungen bleiben unbeachtet."""
    motion = bearbeitbar(kontext, sperren=True)
    personen = list(_mitglieder(kontext, kontext.inhalt["contributors"]))
    # Mitarbeit öffnet das Dokument (siehe Federführung)
    if not _zuweisen_erlaubt(motion, kontext.membership, personen):
        raise CommandError.of(403, "keine-berechtigung", ZUWEISUNG_VERWEIGERT)
    motion.contributors.set(personen)
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, mitarbeit=sorted(str(p.pk) for p in personen))
    return kontext.quittung(motion)


@befehl(THEMEN, recht="motions.edit")
def themen(kontext: Kontext) -> HandlerResult:
    """Themen des Dokuments festlegen (ersetzt die bisherigen); Themen anderer Organisationen bleiben unbeachtet."""
    from apps.tenants.models import Topic

    motion = bearbeitbar(kontext, sperren=True)
    auswahl = list(Topic.objects.filter(id__in=list(kontext.inhalt["topics"]), organization=kontext.organization))
    motion.topics.set(auswahl)
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, themen=sorted(str(t.pk) for t in auswahl))
    return kontext.quittung(motion)


def zielordner(kontext: Kontext, kennung: Any) -> DocumentFolder | None:
    """Ordner der Organisation, den die Person sieht (``None`` = Wurzel); sonst 404 wie ein fremder Ordner."""
    if not kennung:
        return None
    ordner: DocumentFolder | None = (
        cast(Any, DocumentFolder).visible_to(kontext.organization, kontext.membership).filter(pk=kennung).first()
    )
    if ordner is None:
        raise CommandError.of(404, "nicht-gefunden", ORDNER_UNBEKANNT)
    return ordner


@befehl(VERSCHIEBEN, recht="motions.edit")
def verschieben(kontext: Kontext) -> HandlerResult:
    """Ein Dokument in einen Ordner verschieben; nennt den Grund, wenn das nicht geht."""
    motion = bearbeitbar(kontext, sperren=True)
    ziel = zielordner(kontext, kontext.inhalt.get("folder"))
    # „Nichtöffentliche Vorgänge“: weder heraus noch hinein (#873); in einen für Gäste freigegebenen Ordner nur mit
    # Freigaberecht
    grund = (
        motion.folder_move_denied(ziel)
        or motion.guest_folder_move_denied(ziel, kontext.membership)
        or motion.ki_folder_move_denied(ziel, kontext.membership)
    )
    if grund:
        raise CommandError.of(403, "keine-berechtigung", grund)
    bisher = motion.folder_id
    motion.folder = ziel
    motion.save(update_fields=["folder", "updated_at"])
    # Echtzeit (#1821): Wer das Dokument nur über den bisherigen Ordner sah, erfährt es ebenfalls
    echtzeit.ordner_verlassen(motion.organization_id, [(bisher, motion.visibility)])
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, ordner=str(ziel.pk) if ziel else "")
    return kontext.quittung(motion)


@befehl(FRIST, recht="motions.edit")
def frist(kontext: Kontext) -> HandlerResult:
    """Frist setzen oder entfernen."""
    from datetime import date

    motion = bearbeitbar(kontext, sperren=True)
    wert = kontext.inhalt.get("due_date")
    motion.due_date = date.fromisoformat(wert) if wert else None
    motion.save(update_fields=["due_date", "updated_at"])
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, frist=wert or "")
    return kontext.quittung(motion)


@befehl(BEZUGSANTRAG, recht="motions.edit")
def bezugsantrag(kontext: Kontext) -> HandlerResult:
    """Bezugsantrag setzen (Dokument der Organisation oder RIS-Vorlage, Issue #586); ohne Angabe entfernen."""
    motion = bearbeitbar(kontext, sperren=True)
    fehler = references.set_parent(
        motion,
        kontext.membership,
        motion_id=str(kontext.inhalt.get("parent_document") or ""),
        paper_id=str(kontext.inhalt.get("parent_paper") or ""),
    )
    if fehler:
        raise CommandError.rule(fehler, "parent_paper" if kontext.inhalt.get("parent_paper") else "parent_document")
    kontext.protokoll(
        "update",
        motion,
        beschreibung=DOKUMENT,
        bezugsantrag=str(motion.parent_motion_id or ""),
        bezugsvorlage=str(motion.parent_paper_id or ""),
    )
    return kontext.quittung(motion)


@befehl(BEZUGSSITZUNG, recht="motions.edit")
def bezugssitzung(kontext: Kontext) -> HandlerResult:
    """Bezugssitzung aus dem RIS setzen; ohne Angabe entfernen."""
    motion = bearbeitbar(kontext, sperren=True)
    fehler = references.set_reference_meeting(motion, str(kontext.inhalt.get("meeting") or ""))
    if fehler:
        raise CommandError.rule(fehler, "meeting")
    kontext.protokoll("update", motion, beschreibung=DOKUMENT, bezugssitzung=str(motion.related_meeting_id or ""))
    return kontext.quittung(motion)


# =============================================================================
# Checkliste
# =============================================================================


def _punkt(kontext: Kontext, motion: Motion) -> MotionChecklistItem:
    punkt: MotionChecklistItem = kontext.hole(
        MotionChecklistItem, kontext.inhalt["item"], meldung=PUNKT_UNBEKANNT, sperren=True, motion=motion
    )
    return punkt


@befehl(PUNKT_ANLEGEN, recht="motions.edit")
def punkt_anlegen(kontext: Kontext) -> HandlerResult:
    """Punkt am Ende der Checkliste anlegen."""
    motion = bearbeitbar(kontext, sperren=True)
    titel = str(kontext.inhalt["title"]).strip()
    if not titel:
        raise CommandError.rule(TITEL_FEHLT, "title")
    punkt = MotionChecklistItem.objects.create(
        motion=motion, title=titel[:300], position=motion.checklist_items.count()
    )
    kontext.protokoll("create", punkt, beschreibung="Punkt der Checkliste")
    return kontext.quittung(punkt)


@befehl(PUNKT_UMSCHALTEN, recht="motions.edit")
def punkt_umschalten(kontext: Kontext) -> HandlerResult:
    """Punkt der Checkliste abhaken oder wieder öffnen."""
    motion = bearbeitbar(kontext)
    punkt = _punkt(kontext, motion)
    punkt.is_completed = not punkt.is_completed
    punkt.completed_by = kontext.membership if punkt.is_completed else None
    punkt.completed_at = timezone.now() if punkt.is_completed else None
    punkt.save(update_fields=["is_completed", "completed_by", "completed_at"])
    kontext.protokoll("update", punkt, beschreibung="Punkt der Checkliste", erledigt=punkt.is_completed)
    return kontext.quittung(punkt, completed=punkt.is_completed)


@befehl(PUNKT_LOESCHEN, recht="motions.edit")
def punkt_loeschen(kontext: Kontext) -> HandlerResult:
    """Punkt der Checkliste löschen."""
    motion = bearbeitbar(kontext)
    punkt = _punkt(kontext, motion)
    quittung = kontext.quittung(punkt)
    kontext.protokoll("delete", punkt, beschreibung="Punkt der Checkliste")
    punkt.delete()
    return quittung


# =============================================================================
# Kommentare und Änderungsvorschläge
# =============================================================================


@befehl(KOMMENTIEREN, recht="motions.comment", gaeste=True)
def kommentieren(kontext: Kontext) -> HandlerResult:
    """
    Kommentar, Antwort oder Änderungsvorschlag (Modus „Vorschlagen“, #856) an einer markierten Stelle anlegen.

    Ein Vorschlag gilt nur für einen Kommentar mit markierter Stelle, nicht für Antworten. Ohne eigene Notiz beschreibt
    der Kommentartext den Vorschlag. Kommentieren darf, wer mindestens die Stufe „Kommentieren“ hat (auch Gäste).
    """
    # Auch ein Dokument einer anderen Organisation, das mit der eigenen geteilt ist (Issue #582)
    motion = zugaengliches_dokument(kontext)
    if not motion.can_comment(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    # Wer zur Gruppe der Ende-zu-Ende-Verschlüsselung gehört, schreibt nur verschlüsselt (Issue #1697); Gäste und
    # Mitglieder anderer Organisationen gehören nicht dazu und kommentieren wie bisher, gekennzeichnet als nicht
    # Ende-zu-Ende verschlüsselt (ADR 2026-12-02, ADR 2026-12-03 Nachtrag 05.12.)
    if e2e_dienste.ist_aktiv(motion.organization) and e2e_dienste.darf_teilnehmen(
        _gruppenmitgliedschaft(kontext, motion)
    ):
        raise CommandError.of(409, "ende-zu-ende", NUR_VERSCHLUESSELT)
    return _kommentar_anlegen(kontext, motion, None, None)


def _gruppenmitgliedschaft(kontext: Kontext, motion: Motion) -> Any:
    """
    Mitgliedschaft der Person in der Eigentümerin des Dokuments, für die Prüfung der Ende-zu-Ende-Gruppe: die eigene
    oder, wer über eine andere Organisation kommt (Issue #582), eine aktive in der Eigentümerin. Wer dort zur Gruppe
    gehört, schreibt auch über die andere Organisation keinen Klartext. ``None`` ohne Mitgliedschaft dort.
    """
    if motion.organization_id == kontext.organization.pk:
        return kontext.membership
    from apps.tenants.models import Membership

    return Membership.objects.filter(
        user_id=kontext.membership.user_id, organization_id=motion.organization_id, is_active=True
    ).first()


def _kommentar_anlegen(
    kontext: Kontext, motion: Motion, kennung: uuid.UUID | None, e2e_inhalt: dict[str, Any] | None
) -> HandlerResult:
    """Gemeinsamer Teil beider Befehle: Regeln für Antworten, Marken und Vorschläge, Speichern, Benachrichtigen."""
    from apps.work.notifications.services import NotificationHub

    inhalt = kontext.inhalt
    markiert = str(inhalt.get("selected_text") or "")
    text = str(inhalt.get("content") or "").strip()
    vorschlag: str | None = None
    if "suggestion" in inhalt and not inhalt.get("parent") and markiert:
        vorschlag = str(inhalt["suggestion"]).replace("\r\n", "\n").replace("\r", "\n")
        grund = vorschlaege.fehler(markiert, vorschlag)
        if grund:
            raise CommandError.rule(grund, "suggestion")
        if not text and e2e_inhalt is None:
            text = vorschlaege.beschreibung(markiert, vorschlag)
    if e2e_inhalt is None and not text:
        raise CommandError.invalid(LEERE_ANGABE, {"ciphertext" if kennung else "content": "fehlt"})

    antwort_auf = None
    if inhalt.get("parent"):
        # Nur auf Kommentare, die die Person sieht (Mitglieder anderer Organisationen: Motion.comments_for)
        antwort_auf = motion.comments_for(kontext.membership).filter(pk=inhalt["parent"]).first()
        if antwort_auf is None:
            raise CommandError.rule(ANTWORT_OHNE_KOMMENTAR, "parent")

    kommentar = MotionComment(
        motion=motion,
        author=kontext.membership,
        content=text,
        e2e_inhalt=e2e_inhalt or None,
        parent=antwort_auf,
        selection_start=inhalt.get("selection_start"),
        selection_end=inhalt.get("selection_end"),
        selected_text=markiert.strip(),
        vorschlag=vorschlag,
        # Vom KI-Assistenten formulierter Vorschlag (#1584): nur als Vorschlag, nie als gewöhnlicher Kommentar
        ki_erzeugt=vorschlag is not None and bool(inhalt.get("ai_generated")),
    )
    # Inline-Kommentar: Marke aus dem Editor oder eine neue
    if kommentar.selected_text:
        kommentar.mark_id = uuid.UUID(inhalt["mark"]) if inhalt.get("mark") else uuid.uuid4()
    if kennung is not None:
        kommentar.pk = kennung
        # mandant: Die Kennung vergibt der Browser; sie muss in der ganzen Tabelle neu sein
        if MotionComment.objects.filter(pk=kennung).exists():
            raise CommandError.of(409, "schon-vorhanden", KOMMENTAR_VORHANDEN)
    kommentar.save(force_insert=True)
    extern = motion.is_external_for(kontext.membership)
    if extern:
        from apps.work.faction import audit

        # Zwei Protokolle (eigenes und das der Eigentümerin): Kettenköpfe vorab in fester Reihenfolge
        audit.kettenkoepfe_sperren([kontext.organization, motion.organization])
    kontext.protokoll(
        "create",
        kommentar,
        beschreibung="Verschlüsselter Kommentar zu einem Dokument" if e2e_inhalt else "Kommentar zu einem Dokument",
    )
    if extern:
        # Auch im Prüfprotokoll der Eigentümerin, ohne Inhalt und ohne IP-Adresse (Issue #582)
        freigabe_dienst.bei_eigentuemerin("create", kommentar, motion, kontext.organization, KOMMENTAR_EXTERN)
    # Beteiligte informieren (Autor:in und bisherige Kommentierende, Issue #75)
    if not ereignisse.melden(ereignisse.KOMMENTIERT, motion, kontext.membership, comment=kommentar.id):
        membership = kontext.membership
        benachrichtigen(lambda: NotificationHub.notify_motion_comment(kommentar, membership))
    return kontext.quittung(kommentar, mark=str(kommentar.mark_id) if kommentar.mark_id else None)


@befehl(VERSCHLUESSELT_KOMMENTIEREN, recht="motions.comment", nur_person=e2e.NUR_PERSON)
def verschluesselt_kommentieren(kontext: Kontext) -> HandlerResult:
    """
    Ende-zu-Ende verschlüsselter Kommentar, Antwort oder Änderungsvorschlag an einem Dokument (Issue #1697). Der Text
    ist Megolm-Chiffrat aus dem Browser, die Kennung erzeugt der Browser. Ein Vorschlag bleibt lesbar (er ändert den
    Dokumenttext); verschlüsselt ist nur die Notiz dazu, ohne Notiz steht die Beschreibung aus dem Dokumenttext da.
    Nur für Mitglieder der Gruppe einer Organisation, die verschlüsselt; Prüfprotokoll und Quittung ohne Inhalt.
    """
    motion = dokument(kontext)
    if not motion.can_comment(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    if motion.organization_id != kontext.organization.pk:
        raise CommandError.of(409, "ende-zu-ende", e2e_dienste.KEIN_TEILNEHMER)
    with e2e.fachfehler():
        e2e_dienste.pruefe_teilnahme(kontext.organization, kontext.membership)
        chiffrat = kontext.inhalt.get("ciphertext")
        inhalt = (
            e2e_dienste.kommentar_pruefen(e2e_dienste.json_aus(str(chiffrat), e2e_dienste.MAX_KOMMENTAR))
            if chiffrat
            else None
        )
    # Ohne Chiffrat (Vorschlag ohne Notiz) gibt es nichts zu verschlüsseln: Die Beschreibung stammt aus dem Dokument
    e2e_inhalt = {"absender": e2e_models.matrix_kennung(kontext.membership.pk), "inhalt": inhalt} if inhalt else None
    return _kommentar_anlegen(kontext, motion, uuid.UUID(str(kontext.inhalt["comment"])), e2e_inhalt)


@befehl(KOMMENTAR_ERLEDIGEN, recht="motions.comment", gaeste=True)
def kommentar_erledigen(kontext: Kontext) -> HandlerResult:
    """
    Kommentar als erledigt markieren oder einen Änderungsvorschlag annehmen bzw. ablehnen (#856).

    Erledigen dürfen die Verfasser und wer alle Dokumente bearbeiten darf; einen Vorschlag annehmen, wer den Text
    gerade bearbeiten darf. Ein schon entschiedener Vorschlag bleibt, wie er ist; die Quittung sagt das
    (``already_decided``), der Editor ändert den Text dann nur, wenn die gespeicherte Entscheidung seine eigene ist.
    """
    kommentar = _kommentar_fuer_person(kontext)
    membership = kontext.membership
    if not kommentar.motion.can_access(membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    extern = kommentar.motion.is_external_for(membership)

    entscheidung = ENTSCHEIDUNGEN.get(str(kontext.inhalt.get("decision") or ""), "")
    if kommentar.vorschlag is not None and entscheidung:
        if not vorschlaege.darf_entscheiden(kommentar, membership, entscheidung):
            raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
        if kommentar.is_resolved:
            # Wiederholung oder eine andere Person war schneller: nichts überschreiben
            return kontext.quittung(
                kommentar,
                mark=str(kommentar.mark_id) if kommentar.mark_id else None,
                suggestion_accepted=kommentar.vorschlag_angenommen,
                already_decided=True,
                own=kommentar.resolved_by_id == membership.id,
            )
        kommentar.vorschlag_angenommen = entscheidung == vorschlaege.ANNEHMEN
    elif kommentar.author_id != membership.id and (extern or not membership.has_permission("motions.edit_all")):
        # „Alle Anträge bearbeiten“ gilt nur in der eigenen Organisation: Mitglieder anderer Organisationen erledigen
        # nur ihre eigenen Kommentare (Issue #582)
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)

    kommentar.is_resolved = True
    kommentar.resolved_by = membership
    kommentar.resolved_at = timezone.now()
    kommentar.save()
    if extern:
        from apps.work.faction import audit

        audit.kettenkoepfe_sperren([kontext.organization, kommentar.motion.organization])
    kontext.protokoll(
        "update",
        kommentar,
        beschreibung="Kommentar zu einem Dokument",
        erledigt=True,
        vorschlag_angenommen=kommentar.vorschlag_angenommen,
    )
    if extern:
        freigabe_dienst.bei_eigentuemerin(
            "update",
            kommentar,
            kommentar.motion,
            kontext.organization,
            KOMMENTAR_EXTERN,
            erledigt=True,
            vorschlag_angenommen=kommentar.vorschlag_angenommen,
        )
    return kontext.quittung(
        kommentar,
        mark=str(kommentar.mark_id) if kommentar.mark_id else None,
        suggestion_accepted=kommentar.vorschlag_angenommen,
        already_decided=False,
        own=True,
    )


def _kommentar_fuer_person(kontext: Kontext) -> MotionComment:
    """
    Kommentar an einem Dokument der Organisation oder – über eine Freigabe an die eigene Organisation – an einem
    Dokument einer anderen, den die Person dort sieht (``Motion.comments_for``, Issue #582); sonst 404. Gesperrt bis
    zum Ende des Befehls.
    """
    kennung = kontext.inhalt["comment"]
    # mandant: auch aus einer anderen Organisation, wenn sie das Dokument freigegeben hat; geprüft gleich darunter
    gefunden = MotionComment.objects.select_for_update(of=("self",)).select_related("motion").filter(pk=kennung).first()
    if gefunden is None:
        raise CommandError.of(404, "nicht-gefunden", KOMMENTAR_UNBEKANNT)
    motion = gefunden.motion
    if motion.organization_id == kontext.organization.pk:
        return gefunden
    if (
        kontext.membership is None
        or motion.access_level(kontext.membership, status_lock=False) == "none"
        or not motion.comments_for(kontext.membership).filter(pk=gefunden.pk).exists()
    ):
        raise CommandError.of(404, "nicht-gefunden", KOMMENTAR_UNBEKANNT)
    return gefunden


# =============================================================================
# Freigabe-Anfragen
# =============================================================================


@befehl(FREIGABE_ANFRAGEN, recht="motions.edit")
def freigabe_anfragen(kontext: Kontext) -> HandlerResult:
    """
    Freigabe (Zustimmung) bei einem Mitglied anfragen. Braucht die Person dafür erst Zugriff, ist das eine Freigabe des
    Dokuments und nur mit Freigaberecht möglich; sie erhält dann die Stufe „Kommentieren“.
    """
    from apps.tenants.models import Membership
    from apps.work.notifications.services import NotificationHub

    motion = dokument(kontext, sperren=True)
    membership = kontext.membership
    # Nur wer das Dokument selbst sehen darf, kann Freigaben anfragen (sonst Zugriff auf Fremdes über diesen Weg)
    if not motion.can_access(membership):
        raise CommandError.of(403, "keine-berechtigung", "Kein Zugriff auf dieses Dokument.")
    # Freigaben entscheiden Mitglieder, nie Gäste
    person = Membership.objects.filter(
        id=kontext.inhalt["approver"], organization=kontext.organization, is_active=True, is_guest=False
    ).first()
    if person is None:
        raise CommandError.of(404, "nicht-gefunden", MITGLIED_UNBEKANNT)
    if not motion.can_access(person) and not motion.can_share(membership):
        raise CommandError.of(403, "keine-berechtigung", ANFRAGE_VERWEIGERT)

    anfrage, neu = MotionApproval.objects.get_or_create(
        motion=motion, approver=person, approval_type=kontext.inhalt["approval_type"]
    )
    if not neu and anfrage.approved is not None:
        raise CommandError.rule(SCHON_ENTSCHIEDEN, "approver")
    if neu:
        # Die angefragte Person braucht Zugriff, um entscheiden zu können
        if not motion.can_access(person):
            MotionShare.objects.get_or_create(
                motion=motion,
                scope="user",
                user=person.user,
                defaults={"level": "comment", "created_by": membership.user},
            )
            if motion.visibility == "private":
                motion.visibility = "shared"
                motion.save(update_fields=["visibility"])
        kontext.protokoll("create", anfrage, beschreibung="Freigabe-Anfrage zu einem Dokument")
        if not ereignisse.melden(ereignisse.FREIGABE_ANGEFRAGT, motion, membership, approval=anfrage.id):
            benachrichtigen(lambda: NotificationHub.notify_motion_approval_requested(anfrage, membership))
    return kontext.quittung(anfrage, created=neu)


@befehl(FREIGABE_ENTSCHEIDEN, recht="motions.view")
def freigabe_entscheiden(kontext: Kontext) -> HandlerResult:
    """Angefragte Freigabe erteilen oder ablehnen, mit Kommentar; nur die angefragte Person, solange sie Zugriff hat."""
    from apps.work.notifications.services import NotificationHub

    anfrage: MotionApproval = kontext.hole(
        MotionApproval.objects.select_related("motion"),
        kontext.inhalt["approval"],
        meldung=FREIGABE_UNBEKANNT,
        sperren=True,
        motion__organization=kontext.organization,
    )
    membership = kontext.membership
    if anfrage.approver_id != membership.id or not anfrage.motion.can_access(membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    if anfrage.approved is not None:
        raise CommandError.rule(SCHON_ENTSCHIEDEN, "decision")
    anfrage.approved = kontext.inhalt["decision"] == "approve"
    anfrage.comment = str(kontext.inhalt.get("comment") or "").strip()
    anfrage.decided_at = timezone.now()
    anfrage.save(update_fields=["approved", "comment", "decided_at"])
    kontext.protokoll("update", anfrage, beschreibung="Freigabe-Anfrage zu einem Dokument", erteilt=anfrage.approved)
    # Autor und Federführung informieren
    if not ereignisse.melden(
        ereignisse.FREIGABE_ENTSCHIEDEN, anfrage.motion, membership, approval=anfrage.id, approved=anfrage.approved
    ):
        benachrichtigen(lambda: NotificationHub.notify_motion_approval_decision(anfrage, membership))
    return kontext.quittung(anfrage, approved=anfrage.approved)
