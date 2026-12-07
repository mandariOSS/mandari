# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Aktualisierung in Work (Issue #1821, Anleitung ``docs/ECHTZEIT.md``): Themen, ihre Prüfung und die Quellen.

Themen
    ``fraktionssitzung.<sitzung>``: alles, was eine geöffnete Fraktionssitzung zeigt (Anwesenheit und Zusagen,
    Tagesordnung, Vorschläge, Beschlüsse, Protokolleinträge, Stand der Sitzung). Abonnieren darf, wer die Sitzung auf
    ihrer Seite sehen darf: aktive Mitgliedschaft ohne Gaststatus mit ``faction.view_public`` und Sichtbarkeit nach der
    Sitzungsart (``sitzungsarten.darf_sehen``). Nichtöffentliches braucht keine eigene Prüfung: Über den Socket geht kein
    Inhalt, und die Seite holt ihren Stand mit den eigenen Rechten.
    ``fraktionssitzungen.<organisation>``: Liste der internen Sitzungen, für Mitglieder mit ``faction.view_public``.
    Wie beim Board der Aufgaben verrät der Hinweis nicht, welche Sitzung; die Liste lädt mit den eigenen Rechten.
    ``ich.benachrichtigungen``: Glocke und Zahlen an der Navigation der Person.
    ``support.<ticket>``: Nachrichten eines Support-Tickets. Abonnieren darf, wer das Ticket sehen darf
    (``support.view`` und Ersteller:in oder ``support.manage``).
    ``ich.datenexport``: Stand der eigenen Datenexporte (Profil, Auslauf der Mitgliedschaft).
    ``aufgaben.<organisation>``: Board der Aufgaben, für Mitglieder mit ``tasks.view``. Gemeldet werden nur
    organisationsweite Aufgaben; über den Hinweis erfährt niemand, welche, die Seite lädt mit ihren eigenen Rechten.
    ``ich.aufgaben``: Aufgaben, an denen die Person beteiligt ist (erstellt, zuständig, geteilt), auch private.
    ``aufgabe.<aufgabe>``: das offene Panel einer Aufgabe, für alle, die sie sehen (``tasks.selectors.visible_tasks``).
    ``termin.<termin>``: Seite eines Termins (Angaben, Eingeladene und ihre Antworten), für alle mit ``meetings.view``,
    die ihn sehen (``termine.termine.sichtbare``).
    ``terminumfrage.<umfrage>``: Seite einer Terminumfrage (Antworten, Ergebnis, Stand), für alle mit
    ``meetings.view``, die sie sehen (``termine.umfrage.sichtbare``).
    ``dokument.<dokument>``: Kommentare, Freigaben und Status eines offenen Dokuments, für alle mit Zugriff
    (``Motion.access_level``: eigene Organisation, persönliche Freigaben, Gäste, Freigaben an Organisationen). Der Text
    läuft über die Live-Kollaboration und meldet nichts.
    ``dokumente.<organisation>``: Dokumentenliste und Ordner, für Mitglieder mit ``motions.view``. Gemeldet werden
    Ordner und Dokumente, die alle Mitglieder sehen können (organisationsweit, ohne Autor:in, in „Nichtöffentliche
    Vorgänge“), und der Wechsel der Sichtbarkeit; der Hinweis nennt kein Dokument.
    ``ich.dokumente``: Dokumente, an denen die Person beteiligt ist (Autor:in, Federführung, Mitarbeit, persönliche
    Freigabe, als Gast über die Freigabe eines Ordners), auch private.
    ``ich.start``: „Für Sie“ auf der Startseite: Freigaben, um die die Person gebeten ist, Einladungen zu Terminen und
    Terminumfragen ohne Antwort (Aufgaben und eigene Dokumente kommen über ``ich.aufgaben`` und ``ich.dokumente``).
    ``mitglieder.<organisation>``: Verwaltung der Mitglieder (Liste mit offenen Einladungen und Registrierungen, Gäste,
    Seite eines Mitglieds, Rollen), für Mitglieder mit ``members.view`` oder ``organization.manage_roles``.

Quellen
    Speichern und Löschen von Sitzung, Teilnahme, TOP, Beschluss und Protokolleintrag melden die Sitzung, die Sitzung
    selbst auch die Liste ihrer Organisation (die Zahl der TOPs in der Liste folgt beim nächsten Hinweis). Die Notizen
    eines TOPs speichert ``sitzung.notizen_speichern`` ohne Signal (``QuerySet.update``): Sie laufen schon live über das
    Mitschreiben (``faction.live``) und lösen keinen Abruf der ganzen Seite aus. Den Zähler der Glocke meldet
    ``NotificationHub`` überall dort, wo er seinen Zwischenspeicher verwirft.

    Ticket, Nachricht und Anhang melden ihr Ticket. Exporte melden die Person (Speichern hier, die Statuswechsel per
    ``QuerySet.update`` im Hintergrundauftrag ausdrücklich über ``datenexport_melden``). Aufgabe, Kommentar,
    Checkliste, Anhang, Freigabe und Aktivität melden ihre Aufgabe: das Panel, die Beteiligten und, wenn sie
    organisationsweit ist, das Board der Organisation.

    Termin und Einladung melden den Termin; die Antwort auf eine Einladung (``QuerySet.update``) meldet
    ``termine.antworten`` selbst. Umfrage, Vorschlag, Gefragte, Gäste und alle Antworten melden die Umfrage.

    Verknüpfungen ohne Signal beim Speichern (``ManyToManyField``) melden über ``echtzeit.verknuepfung``: Anträge an
    einem TOP die Sitzung, weitere Zuständige die Aufgabe.

    Ist Work abgeschaltet (``MODUL_WORK=aus``), meldet ``register`` nichts an, und die Hilfen zum Melden tun nichts.

    Kommentare und Freigabeanfragen melden ihr Dokument, das Dokument selbst nur einen Statuswechsel
    (``Motion.transition_to`` speichert ``status``): Beim Tippen speichert es ständig, und jedes Speichern ließe alle
    offenen Editoren die ganze Seite holen.

    Freigabeanfragen melden die gefragte Person, Einladungen zu Terminen, Gefragte und Antworten einer Terminumfrage die
    eingeladene bzw. gefragte Person, eine Umfrage selbst (etwa abgeschlossen) alle Gefragten; die Antwort auf eine
    Einladung (``QuerySet.update``) meldet ``termine.antworten`` selbst.

    Mitgliedschaft (auch Rollen, einzelne Rechte, Gremien, Fachgebiete), Einladung, Rolle (auch ihre Rechte) und
    Freigaben an Gäste (deren Zahl die Liste zeigt) melden die Mitgliederverwaltung ihrer Organisation; ein Konto, dessen
    Name oder Adresse sich ändert, die aller seiner Organisationen (nicht bei Anmeldung, Passwort, Einstellungen).

    Für die Dokumentenliste meldet jedes Speichern eines Dokuments außer dem Tippen (Text und Stand der
    Live-Zusammenarbeit, ``TIPPFELDER``), dazu Themen, Mitarbeit, Checkliste, Freigabeanfragen, persönliche Freigaben,
    Ordner und deren Freigaben an Gäste. Ein Ordner, der gelöscht wird, hängt seine Dokumente per ``QuerySet.update``
    um; das meldet der Ordner selbst.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from typing import Any, Final

from apps.common import echtzeit

FRAKTIONSSITZUNG: Final = "fraktionssitzung"
FRAKTIONSSITZUNGEN: Final = "fraktionssitzungen"
BENACHRICHTIGUNGEN: Final = "benachrichtigungen"
SUPPORT: Final = "support"
DATENEXPORT: Final = "datenexport"
AUFGABEN: Final = "aufgaben"
AUFGABE: Final = "aufgabe"
TERMIN: Final = "termin"
TERMINUMFRAGE: Final = "terminumfrage"
DOKUMENT: Final = "dokument"
DOKUMENTE: Final = "dokumente"
MITGLIEDER: Final = "mitglieder"
START: Final = "start"

#: Felder, die der Dokument-Editor beim Tippen speichert (Text, Stand der Live-Zusammenarbeit): Ändert ein Speichern nur
#: sie, meldet es der Dokumentenliste nichts. Sonst holten alle offenen Listen der Organisation alle paar Sekunden neu.
TIPPFELDER: Final = ("content_encrypted", "yjs_document_encrypted", "yjs_document_legacy", "updated_at")
#: Felder eines Kontos, die keine Mitgliederliste zeigt (Anmeldung, Passwort, Einstellungen, Schlüssel)
KONTO_OHNE_ANZEIGE: Final = ("last_login", "password", "settings", "personenschluessel")

#: Themen angemeldet (``register``, nur mit aktivem Work)? Sonst melden die Hilfen nichts.
_angemeldet = False


def fraktionssitzung(meeting_id: Any) -> str:
    """Thema einer Fraktionssitzung (Vorlagen: ``fraktionssitzung.<uuid>``)."""
    return echtzeit.thema(FRAKTIONSSITZUNG, meeting_id)


def fraktionssitzungen(organization_id: Any) -> str:
    """Thema der Liste der internen Sitzungen einer Organisation."""
    return echtzeit.thema(FRAKTIONSSITZUNGEN, organization_id)


def support(ticket_id: Any) -> str:
    """Thema eines Support-Tickets (Vorlagen: ``support.<uuid>``)."""
    return echtzeit.thema(SUPPORT, ticket_id)


def aufgaben(organization_id: Any) -> str:
    """Thema des Aufgabenboards einer Organisation."""
    return echtzeit.thema(AUFGABEN, organization_id)


def aufgabe(task_id: Any) -> str:
    """Thema des Panels einer Aufgabe."""
    return echtzeit.thema(AUFGABE, task_id)


def termin(termin_id: Any) -> str:
    """Thema der Seite eines Termins."""
    return echtzeit.thema(TERMIN, termin_id)


def terminumfrage(umfrage_id: Any) -> str:
    """Thema der Seite einer Terminumfrage."""
    return echtzeit.thema(TERMINUMFRAGE, umfrage_id)


def dokument(motion_id: Any) -> str:
    """Thema eines offenen Dokuments (Kommentare, Freigaben, Status)."""
    return echtzeit.thema(DOKUMENT, motion_id)


def dokumente(organization_id: Any) -> str:
    """Thema der Dokumentenliste einer Organisation."""
    return echtzeit.thema(DOKUMENTE, organization_id)


def mitglieder(organization_id: Any) -> str:
    """Thema der Mitgliederverwaltung einer Organisation (Mitglieder, Einladungen, Rollen)."""
    return echtzeit.thema(MITGLIEDER, organization_id)


def mitglieder_melden(*organization_ids: Any) -> None:
    """Offene Seiten der Mitgliederverwaltung benachrichtigen (``None`` wird übersprungen)."""
    kennungen = {org for org in organization_ids if org is not None}
    if _angemeldet and kennungen:
        echtzeit.melden(*(mitglieder(org) for org in sorted(kennungen, key=str)))


def _konto_melden(konto: Any) -> None:
    """
    Name oder Adresse eines Kontos geändert: die Mitgliederverwaltung aller seiner Organisationen. Die Organisationen
    sucht erst der Commit heraus: Speichern eines Kontos bleibt eine Abfrage, und was zurückrollt, fragt nichts ab.
    """
    from django.db import transaction

    konto_id = konto.pk

    def nach_dem_commit() -> None:
        from apps.tenants.models import Membership

        mitglieder_melden(*Membership.objects.filter(user_id=konto_id).values_list("organization_id", flat=True))

    transaction.on_commit(nach_dem_commit, robust=True)


def _ordnerfreigabe_der_gaeste(freigabe: Any) -> None:
    """Freigabe eines Ordners an einen Gast: Die Gästeliste zeigt die Zahl der Freigaben."""
    from .motions.models import DocumentFolder

    mitglieder_melden(
        DocumentFolder.objects.filter(pk=freigabe.folder_id).values_list("organization_id", flat=True).first()
    )


def _dokumentfreigabe_der_gaeste(freigabe: Any) -> None:
    """Persönliche Freigabe eines Dokuments: Die Gästeliste zeigt die Zahl der Freigaben."""
    from .motions.models import Motion

    if freigabe.scope == "user":
        mitglieder_melden(
            Motion.objects.filter(pk=freigabe.motion_id).values_list("organization_id", flat=True).first()
        )


def _mitgliedschaften(konto: Any) -> dict[Any, Any]:
    """Aktive Mitgliedschaften ohne Gaststatus in aktiven Organisationen, je Organisation."""
    from apps.tenants.models import Membership

    return {
        m.organization_id: m
        for m in Membership.objects.filter(
            user_id=konto.pk, is_active=True, is_guest=False, organization__is_active=True
        ).select_related("organization")
    }


def _fraktionssitzungen_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    from .faction.models import FactionMeeting
    from .faction.sitzungsarten import darf_sehen

    mitgliedschaften = _mitgliedschaften(konto)
    if not mitgliedschaften:
        return []
    sitzungen = FactionMeeting.objects.filter(
        pk__in=kennungen, organization_id__in=list(mitgliedschaften)
    ).select_related("meeting_type")
    erlaubt = []
    for sitzung in sitzungen:
        mitglied = mitgliedschaften[sitzung.organization_id]
        if mitglied.has_permission("faction.view_public") and darf_sehen(mitglied, sitzung):
            erlaubt.append(sitzung.pk)
    return erlaubt


def _organisationen_mit(*rechte: str) -> Callable[[Any, list[uuid.UUID]], Iterable[uuid.UUID]]:
    """Prüfung für Themen einer Organisation: Mitgliedschaft ohne Gaststatus mit einem der ``rechte``."""

    def pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
        mitgliedschaften = _mitgliedschaften(konto)
        return [
            org
            for org in kennungen
            if org in mitgliedschaften and any(mitgliedschaften[org].has_permission(recht) for recht in rechte)
        ]

    return pruefen


def _support_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    from .support.models import SupportTicket

    mitgliedschaften = _mitgliedschaften(konto)
    erlaubt = []
    for ticket in SupportTicket.objects.filter(pk__in=kennungen, organization_id__in=list(mitgliedschaften)):
        mitglied = mitgliedschaften[ticket.organization_id]
        if not mitglied.has_permission("support.view"):
            continue
        if ticket.created_by_id == mitglied.pk or mitglied.has_permission("support.manage"):
            erlaubt.append(ticket.pk)
    return erlaubt


def _sichtbar(
    konto: Any, modell: Any, kennungen: list[uuid.UUID], recht: str, sichtbare: Callable[[Any], Any]
) -> list[uuid.UUID]:
    """
    Kennungen von ``modell``, die das Konto sieht: je Organisation eine Abfrage über die Auswahl, die auch die Seite
    nutzt (``sichtbare(mitgliedschaft)``), wenn die Mitgliedschaft dort ``recht`` hat.
    """
    mitgliedschaften = _mitgliedschaften(konto)
    je_organisation: dict[Any, list[uuid.UUID]] = {}
    for kennung, org_id in modell.objects.filter(
        pk__in=kennungen, organization_id__in=list(mitgliedschaften)
    ).values_list("pk", "organization_id"):
        je_organisation.setdefault(org_id, []).append(kennung)
    erlaubt: list[uuid.UUID] = []
    for org_id, auswahl in je_organisation.items():
        mitglied = mitgliedschaften[org_id]
        if mitglied.has_permission(recht):
            erlaubt += sichtbare(mitglied).filter(pk__in=auswahl).values_list("pk", flat=True)
    return erlaubt


def _aufgabe_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    from .tasks import selectors
    from .tasks.models import Task

    return _sichtbar(
        konto, Task, kennungen, "tasks.view", lambda mitglied: selectors.visible_tasks(mitglied.organization, mitglied)
    )


def _termin_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    from .termine import termine
    from .termine.models import Termin

    return _sichtbar(konto, Termin, kennungen, "meetings.view", termine.sichtbare)


def _terminumfrage_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    from .termine import umfrage
    from .termine.models import Terminumfrage

    return _sichtbar(konto, Terminumfrage, kennungen, "meetings.view", umfrage.sichtbare)


def _sitzung(meeting_id: Any) -> list[str]:
    return [fraktionssitzung(meeting_id)] if meeting_id else []


def _sitzung_des_tops(item_id: Any) -> list[str]:
    from .faction.models import FactionAgendaItem

    return _sitzung(FactionAgendaItem.objects.filter(pk=item_id).values_list("meeting_id", flat=True).first())


def benachrichtigungen_melden(konten: Iterable[Any]) -> None:
    """Glocke der ``konten`` (Kennungen der Konten) nach dem Commit neu laden lassen."""
    if _angemeldet:
        echtzeit.melden_ich(konten, BENACHRICHTIGUNGEN)


def _konten(membership_ids: Iterable[Any]) -> list[Any]:
    """Konten zu Mitgliedschaften (eine Abfrage; gelöschte fallen weg)."""
    from apps.tenants.models import Membership

    kennungen = {m for m in membership_ids if m}
    if not kennungen:
        return []
    return list(Membership.objects.filter(pk__in=kennungen).values_list("user_id", flat=True))


def datenexport_melden(membership_id: Any) -> None:
    """Export der Mitgliedschaft hat seinen Stand geändert: offene Seiten der Person laden ihn nach."""
    if _angemeldet:
        echtzeit.melden_ich(_konten([membership_id]), DATENEXPORT)


def aufgabe_melden(task: Any) -> None:
    """
    Änderung an einer Aufgabe melden: Panel, Beteiligte und, wenn organisationsweit, das Board der Organisation.

    Beteiligt sind Ersteller:in, Zuständige, weitere Zuständige und Personen mit Freigabe. Nach dem Löschen der Aufgabe
    sind Freigaben und weitere Zuständige schon fort; dann erfahren es Ersteller:in und Zuständige.
    """
    from .tasks.models import Task, TaskShare

    themen = [aufgabe(task.pk)]
    if task.visibility == "organization":
        themen.append(aufgaben(task.organization_id))
    echtzeit.melden(*themen)
    beteiligte = {task.created_by_id, task.assigned_to_id}
    beteiligte |= set(
        Task.weitere_zustaendige.through.objects.filter(task_id=task.pk).values_list("membership_id", flat=True)
    )
    beteiligte |= set(TaskShare.objects.filter(task_id=task.pk).values_list("membership_id", flat=True))
    echtzeit.melden_ich(_konten(beteiligte), AUFGABEN)


def _aufgabe_der(task_id: Any) -> None:
    from .tasks.models import Task

    task = Task.objects.filter(pk=task_id).first()
    if task is not None:
        aufgabe_melden(task)


def _freigabe_melden(freigabe: Any) -> None:
    _aufgabe_der(freigabe.task_id)
    # Wem die Freigabe entzogen wurde, ist danach keine Beteiligte mehr: eigens melden
    echtzeit.melden_ich(_konten([freigabe.membership_id]), AUFGABEN)


def _dokument_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    """
    Dokumente, auf die das Konto über eine seiner Mitgliedschaften zugreift (dieselbe Stufenlogik wie Editor und
    Live-Kollaboration, ``Motion.access_level``). Gäste zählen mit: Sie öffnen ihnen freigegebene Dokumente.
    """
    from apps.tenants.models import Membership

    from .motions.models import Motion

    mitgliedschaften = list(
        Membership.objects.filter(
            user_id=konto.pk, is_active=True, user__is_active=True, organization__is_active=True
        ).select_related("organization")
    )
    if not mitgliedschaften:
        return []
    erlaubt = []
    for motion in Motion.objects.defer(*Motion.YJS_FIELDS).filter(pk__in=kennungen):
        if any(motion.access_level(mitglied) != "none" for mitglied in mitgliedschaften):
            erlaubt.append(motion.pk)
    return erlaubt


def _ordnerkette(folder_id: Any) -> tuple[list[Any], bool]:
    """
    Ordner und seine übergeordneten Ordner (eine Abfrage) und ob einer davon „Nichtöffentliche Vorgänge“ ist.
    """
    from .motions.models import DocumentFolder

    felder: list[str] = []
    pfad = ""
    for _ in range(DocumentFolder.MAX_DEPTH):
        felder += [f"{pfad}id", f"{pfad}sworn_in_only"]
        pfad = f"{pfad}parent__"
    zeile = DocumentFolder.objects.filter(pk=folder_id).values_list(*felder).first()
    if zeile is None:
        return [], False
    kette = [zeile[i] for i in range(0, len(zeile), 2) if zeile[i] is not None]
    return kette, any(zeile[i] for i in range(1, len(zeile), 2))


def dokumentenliste_melden(motion: Any) -> None:
    """
    Änderung an einem Dokument den Dokumentenlisten melden: der Liste der Organisation, wenn alle Mitglieder es sehen
    können (organisationsweit, ohne Autor:in, in „Nichtöffentliche Vorgänge“), und den Beteiligten persönlich
    (Autor:in, Federführung, Mitarbeit, persönliche Freigaben und, außer bei privaten Dokumenten, Gäste mit Freigabe des
    Ordners). Entwürfe anderer sieht nicht jedes Mitglied; der Hinweis nennt kein Dokument, die Liste lädt mit den
    eigenen Rechten.
    """
    from .motions.models import FolderGuestShare, Motion, MotionShare

    kette, nichtoeffentlich = _ordnerkette(motion.folder_id) if motion.folder_id else ([], False)
    if motion.visibility == "organization" or motion.author_id is None or nichtoeffentlich:
        echtzeit.melden(dokumente(motion.organization_id))
    beteiligte = {motion.author_id, motion.responsible_id}
    beteiligte |= set(
        Motion.contributors.through.objects.filter(motion_id=motion.pk).values_list("membership_id", flat=True)
    )
    konten = set(_konten(beteiligte))
    konten |= set(MotionShare.objects.filter(motion_id=motion.pk, scope="user").values_list("user_id", flat=True))
    if kette and motion.visibility != "private":
        konten |= set(FolderGuestShare.objects.filter(folder_id__in=kette).values_list("user_id", flat=True))
    echtzeit.melden_ich({konto for konto in konten if konto}, DOKUMENTE)


def _dokumentenliste_der(motion_id: Any) -> None:
    from .motions.models import Motion

    motion = (
        Motion.objects.filter(pk=motion_id)
        .only("pk", "organization_id", "folder_id", "visibility", "author_id", "responsible_id")
        .first()
    )
    if motion is not None:
        dokumentenliste_melden(motion)


def _dokumentfreigabe_melden(freigabe: Any) -> None:
    _dokumentenliste_der(freigabe.motion_id)
    # Wem die Freigabe entzogen wurde, ist danach nicht mehr beteiligt: eigens melden
    if freigabe.user_id:
        echtzeit.melden_ich([freigabe.user_id], DOKUMENTE)


def start_melden(membership_ids: Iterable[Any]) -> None:
    """„Für Sie“ auf der Startseite der Mitgliedschaften neu laden lassen (Freigaben, Einladungen, Umfragen)."""
    if _angemeldet:
        echtzeit.melden_ich(_konten(membership_ids), START)


def _umfrage_start_melden(umfrage: Any) -> None:
    """Umfrage geändert (etwa abgeschlossen): „Für Sie“ aller Gefragten."""
    from .termine.models import UmfrageTeilnahme

    start_melden(UmfrageTeilnahme.objects.filter(umfrage_id=umfrage.pk).values_list("membership_id", flat=True))


def termin_melden(termin_id: Any) -> None:
    """Änderung ohne Signal (``QuerySet.update``) an einem Termin melden."""
    if _angemeldet:
        echtzeit.melden(termin(termin_id))


def _umfrage_des_vorschlags(vorschlag_id: Any) -> list[str]:
    from .termine.models import Terminvorschlag

    umfrage_id = Terminvorschlag.objects.filter(pk=vorschlag_id).values_list("umfrage_id", flat=True).first()
    return [terminumfrage(umfrage_id)] if umfrage_id else []


def _umfrage_des_gastes(gast_id: Any) -> list[str]:
    from .termine.models import UmfrageGast

    umfrage_id = UmfrageGast.objects.filter(pk=gast_id).values_list("umfrage_id", flat=True).first()
    return [terminumfrage(umfrage_id)] if umfrage_id else []


def register() -> None:
    """Themenarten und Quellen anmelden (aus ``WorkConfig.ready``, nur mit aktivem Work)."""
    global _angemeldet
    from django.contrib.auth import get_user_model

    from apps.tenants.models import Membership, Role, UserInvitation

    from .faction.models import (
        FactionAgendaItem,
        FactionAttendance,
        FactionDecision,
        FactionMeeting,
        FactionProtocolEntry,
    )
    from .motions.models import (
        DocumentFolder,
        FolderGuestShare,
        Motion,
        MotionApproval,
        MotionChecklistItem,
        MotionComment,
        MotionShare,
    )
    from .organization.models import DataExport
    from .support.models import SupportTicket, SupportTicketAttachment, SupportTicketMessage
    from .tasks.models import Task, TaskActivity, TaskAttachment, TaskChecklistItem, TaskComment, TaskShare
    from .termine.models import (
        Termin,
        TerminTeilnahme,
        Terminumfrage,
        Terminvorschlag,
        UmfrageGast,
        UmfrageGastAntwort,
        UmfrageTeilnahme,
        VorschlagAntwort,
    )

    echtzeit.registrieren(FRAKTIONSSITZUNG, _fraktionssitzungen_pruefen)
    echtzeit.registrieren(SUPPORT, _support_pruefen)
    echtzeit.registrieren(FRAKTIONSSITZUNGEN, _organisationen_mit("faction.view_public"))
    echtzeit.registrieren(AUFGABEN, _organisationen_mit("tasks.view"))
    echtzeit.registrieren(AUFGABE, _aufgabe_pruefen)
    echtzeit.registrieren(TERMIN, _termin_pruefen)
    echtzeit.registrieren(TERMINUMFRAGE, _terminumfrage_pruefen)
    echtzeit.registrieren(DOKUMENT, _dokument_pruefen)
    echtzeit.registrieren(DOKUMENTE, _organisationen_mit("motions.view"))
    echtzeit.registrieren(MITGLIEDER, _organisationen_mit("members.view", "organization.manage_roles"))
    echtzeit.ich_bereich(BENACHRICHTIGUNGEN)
    echtzeit.ich_bereich(DATENEXPORT)
    echtzeit.ich_bereich(AUFGABEN)
    echtzeit.ich_bereich(DOKUMENTE)
    echtzeit.ich_bereich(START)

    echtzeit.quelle(
        FactionMeeting, lambda sitzung: [*_sitzung(sitzung.pk), fraktionssitzungen(sitzung.organization_id)]
    )
    echtzeit.quelle(FactionAttendance, lambda teilnahme: _sitzung(teilnahme.meeting_id))
    echtzeit.quelle(FactionAgendaItem, lambda top: _sitzung(top.meeting_id))
    echtzeit.quelle(FactionProtocolEntry, lambda eintrag: _sitzung(eintrag.meeting_id))
    echtzeit.quelle(FactionDecision, lambda beschluss: _sitzung_des_tops(beschluss.agenda_item_id))
    # Anträge am TOP (Vorbereitung: Unterlagen) über ``related_motions.add``/``remove``, ohne post_save
    echtzeit.verknuepfung(FactionAgendaItem, "related_motions", lambda top: echtzeit.melden(*_sitzung(top.meeting_id)))

    echtzeit.quelle(SupportTicket, lambda ticket: [support(ticket.pk)])
    echtzeit.quelle(SupportTicketMessage, lambda nachricht: [support(nachricht.ticket_id)])
    echtzeit.quelle(SupportTicketAttachment, lambda anhang: [support(anhang.ticket_id)])

    echtzeit.beobachten(DataExport, lambda export: datenexport_melden(export.membership_id))

    echtzeit.beobachten(Task, aufgabe_melden)
    # Wer als weitere Zuständige gelöst wird, ist danach nicht mehr beteiligt: eigens melden (wie beim Entzug einer
    # Freigabe)
    echtzeit.verknuepfung(
        Task,
        "weitere_zustaendige",
        aufgabe_melden,
        verknuepfte=lambda mitgliedschaften: echtzeit.melden_ich(_konten(mitgliedschaften), AUFGABEN),
    )
    for aufgabenteil in (TaskComment, TaskChecklistItem, TaskAttachment):
        echtzeit.beobachten(aufgabenteil, lambda teil: _aufgabe_der(teil.task_id))
    echtzeit.beobachten(TaskShare, _freigabe_melden)
    # Aktivitäten entstehen mit fast jeder Änderung: nur das Panel (Verlauf), ohne weitere Abfrage
    echtzeit.quelle(TaskActivity, lambda aktivitaet: [aufgabe(aktivitaet.task_id)])

    echtzeit.quelle(Termin, lambda eintrag: [termin(eintrag.pk)])
    echtzeit.quelle(TerminTeilnahme, lambda teilnahme: [termin(teilnahme.termin_id)])
    echtzeit.quelle(Terminumfrage, lambda umfrage: [terminumfrage(umfrage.pk)])
    for umfrageteil in (Terminvorschlag, UmfrageTeilnahme, UmfrageGast):
        echtzeit.quelle(umfrageteil, lambda teil: [terminumfrage(teil.umfrage_id)])
    # Antworten kennen ihre Umfrage nur über den Vorschlag (eine Abfrage je Antwort)
    echtzeit.quelle(VorschlagAntwort, lambda antwort: _umfrage_des_vorschlags(antwort.vorschlag_id))
    echtzeit.quelle(UmfrageGastAntwort, lambda antwort: _umfrage_des_gastes(antwort.gast_id))

    echtzeit.quelle(Motion, lambda motion: [dokument(motion.pk)], nur=["status"])
    echtzeit.quelle(MotionComment, lambda kommentar: [dokument(kommentar.motion_id)])
    echtzeit.quelle(MotionApproval, lambda freigabe: [dokument(freigabe.motion_id)])

    # Dokumentenliste: jedes Speichern außer dem Tippen im Editor
    echtzeit.beobachten(Motion, dokumentenliste_melden, ignorieren=TIPPFELDER, kennung="liste")
    # Wird ein organisationsweites Dokument privat oder geteilt, erfahren es die Listen der übrigen Mitglieder nur hier
    echtzeit.beobachten(
        Motion, lambda motion: echtzeit.melden(dokumente(motion.organization_id)), nur=["visibility"], kennung="sicht"
    )
    echtzeit.verknuepfung(Motion, "topics", dokumentenliste_melden)
    # Wer aus der Mitarbeit gelöst wird, sieht ein privates Dokument danach nicht mehr: eigens melden
    echtzeit.verknuepfung(
        Motion,
        "contributors",
        dokumentenliste_melden,
        verknuepfte=lambda mitgliedschaften: echtzeit.melden_ich(_konten(mitgliedschaften), DOKUMENTE),
    )
    for dokumentteil in (MotionChecklistItem, MotionApproval):
        echtzeit.beobachten(dokumentteil, lambda teil: _dokumentenliste_der(teil.motion_id), kennung="liste")
    echtzeit.beobachten(MotionShare, _dokumentfreigabe_melden)
    echtzeit.quelle(DocumentFolder, lambda ordner: [dokumente(ordner.organization_id)])
    echtzeit.beobachten(FolderGuestShare, lambda freigabe: echtzeit.melden_ich([freigabe.user_id], DOKUMENTE))

    # „Für Sie“ auf der Startseite: Freigabeanfragen, Einladungen zu Terminen, Terminumfragen
    echtzeit.beobachten(MotionApproval, lambda anfrage: start_melden([anfrage.approver_id]), kennung="start")
    for teilnahme in (TerminTeilnahme, UmfrageTeilnahme, VorschlagAntwort):
        echtzeit.beobachten(teilnahme, lambda eintrag: start_melden([eintrag.membership_id]), kennung="start")
    echtzeit.beobachten(Terminumfrage, _umfrage_start_melden, kennung="start")

    # Mitgliederverwaltung: Mitgliedschaften, Einladungen, Rollen, Konten und die Zahl der Freigaben an Gäste
    echtzeit.beobachten(Membership, lambda m: mitglieder_melden(m.organization_id), kennung="mitglieder")
    for feld in ("roles", "individual_permissions", "denied_permissions", "oparl_committees", "expertise_topics"):
        echtzeit.verknuepfung(Membership, feld, lambda m: mitglieder_melden(m.organization_id), kennung="mitglieder")
    echtzeit.beobachten(UserInvitation, lambda e: mitglieder_melden(e.organization_id), kennung="mitglieder")
    echtzeit.verknuepfung(UserInvitation, "roles", lambda e: mitglieder_melden(e.organization_id), kennung="mitglieder")
    echtzeit.beobachten(Role, lambda rolle: mitglieder_melden(rolle.organization_id), kennung="mitglieder")
    echtzeit.verknuepfung(
        Role, "permissions", lambda rolle: mitglieder_melden(rolle.organization_id), kennung="mitglieder"
    )
    echtzeit.beobachten(get_user_model(), _konto_melden, ignorieren=KONTO_OHNE_ANZEIGE, kennung="mitglieder")
    echtzeit.beobachten(FolderGuestShare, _ordnerfreigabe_der_gaeste, kennung="mitglieder")
    echtzeit.beobachten(MotionShare, _dokumentfreigabe_der_gaeste, kennung="mitglieder")

    _angemeldet = True
