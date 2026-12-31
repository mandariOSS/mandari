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
    ``vorbereitung.<organisation>``: Vorbereitungsstand der Sitzungen aus dem Ratsinformationssystem auf der Startseite
    (Positionen der Organisation), für Mitglieder mit ``dashboard.view``.
    ``ris_sitzungen.<kommune>``: Sitzungen und Tagesordnungen einer Kommune aus dem Ratsinformationssystem (Startseite:
    nächste Sitzungen, „Neu in Ihren Gremien“), für Mitglieder mit ``dashboard.view`` einer Organisation, die mit der
    Kommune verknüpft ist. Gemeldet von der Zustellung ``work.echtzeit`` aus öffentlichen Ereignissen der
    Datendrehscheibe (``ris_hinweise``), ohne Abfrage des RIS-Bestands.
    ``geteilt.<organisation>``: „Mit uns geteilt“ (Freigaben anderer Organisationen, Koalitionen, „Von uns geteilt“) und
    der Eintrag dazu in der Dokumentenliste, für Mitglieder mit ``motions.view``. ``geteilt_partei.<partei>``: Freigaben an
    die ganze Partei, für Mitglieder mit ``motions.view`` einer Organisation, deren bestätigte Partei sie erreicht.
    ``ich.geteilt``: persönliche Freigaben anderer Organisationen an die Person.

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
    um; das meldet der Ordner selbst. Wer viele Dokumente auf einmal ändert (Verschieben), sammelt mit
    ``dokumente_gesammelt``: Die Hinweise entstehen dann am Ende mit wenigen Abfragen für alle.

    Positionen zu Tagesordnungspunkten melden den Vorbereitungsstand ihrer Organisation. Freigaben an andere
    Organisationen melden „Mit uns geteilt“ der Empfängerinnen (Organisation, Mitglieder einer Koalition, Partei oder die
    Person) und der Eigentümerin; ebenso Dokumente und Ordner in einer solchen Freigabe, solange andere Organisationen sie
    sehen (nicht privat, nicht in „Nichtöffentliche Vorgänge“), und Koalitionen mit ihren Mitgliedern.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final

from apps.common import echtzeit

logger = logging.getLogger(__name__)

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
VORBEREITUNG: Final = "vorbereitung"
RIS_SITZUNGEN: Final = "ris_sitzungen"
GETEILT: Final = "geteilt"
GESAMTEXPORT: Final = "gesamtexport"
GETEILT_PARTEI: Final = "geteilt_partei"

#: Ereignisse der Datendrehscheibe, die Sitzungen und Tagesordnungen aus dem Ratsinformationssystem ändern
#: (Zustellung ``work.echtzeit``); ``ris.object.depublished`` nur für diese Objekttypen
RIS_TYPEN: Final = (
    "ris.meeting.scheduled",
    "ris.meeting.changed",
    "ris.agendaitem.changed",
    "ris.consultation.changed",
    "ris.object.depublished",
)
RIS_OBJEKTE: Final = frozenset({"Meeting", "AgendaItem", "Consultation"})
#: Zustellung der Datendrehscheibe für ``ris_sitzungen`` und ihre Batchgröße (ein Hinweis je Kommune und Lauf)
ABONNEMENT: Final = "work.echtzeit"
ABONNEMENT_BATCH: Final = 500

#: Felder, die der Dokument-Editor beim Tippen speichert (Text, Stand der Live-Zusammenarbeit): Ändert ein Speichern nur
#: sie, meldet es der Dokumentenliste nichts. Sonst holten alle offenen Listen der Organisation alle paar Sekunden neu.
TIPPFELDER: Final = ("content_encrypted", "yjs_document_encrypted", "yjs_document_legacy", "updated_at")
#: Felder eines Kontos, die keine Mitgliederliste zeigt (Anmeldung, Passwort, Einstellungen, Schlüssel)
KONTO_OHNE_ANZEIGE: Final = ("last_login", "password", "settings", "personenschluessel")

#: Themen angemeldet (``register``, nur mit aktivem Work)? Sonst melden die Hilfen nichts.
_angemeldet = False
#: Gesammelte Dokumente (``dokumente_gesammelt``): Kennung → Dokument; ``None`` außerhalb
_gesammelt: ContextVar[dict[Any, Any] | None] = ContextVar("echtzeit_dokumente_gesammelt", default=None)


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


def gesamtexport(organization_id: Any) -> str:
    """Thema der Gesamtexporte einer Organisation (Seite der Administration)."""
    return echtzeit.thema(GESAMTEXPORT, organization_id)


def vorbereitung(organization_id: Any) -> str:
    """Thema des Vorbereitungsstands der Sitzungen aus dem RIS einer Organisation (Startseite)."""
    return echtzeit.thema(VORBEREITUNG, organization_id)


def ris_sitzungen(body_id: Any) -> str:
    """Thema der Sitzungen und Tagesordnungen einer Kommune aus dem Ratsinformationssystem."""
    return echtzeit.thema(RIS_SITZUNGEN, body_id)


def geteilt(organization_id: Any) -> str:
    """Thema von „Mit uns geteilt“ einer Organisation."""
    return echtzeit.thema(GETEILT, organization_id)


def geteilt_partei(partei_id: Any) -> str:
    """Thema der Freigaben an die ganze Partei."""
    return echtzeit.thema(GETEILT_PARTEI, partei_id)


def themen_der_kommunen(organization: Any) -> str:
    """``ris_sitzungen.<kommune>`` aller Kommunen der Organisation, für ``data-echtzeit`` (höchstens zehn)."""
    kennungen = sorted(str(pk) for pk in organization.get_all_bodies().values_list("pk", flat=True)[:10])
    return " ".join(ris_sitzungen(pk) for pk in kennungen)


def themen_mit_uns_geteilt(membership: Any) -> str:
    """
    Themen von „Mit uns geteilt“ für ``data-echtzeit``: die Organisation, ihre Parteien (Freigaben an die ganze Partei)
    und die persönlichen Freigaben. Gäste lesen keine Freigaben anderer Organisationen und bekommen keine.
    """
    if membership is None or membership.is_guest:
        return ""
    themen = [geteilt(membership.organization_id), f"ich.{GETEILT}"]
    themen += [geteilt_partei(partei) for partei in _parteien(membership.organization)]
    return " ".join(themen)


def _parteien(organization: Any) -> list[Any]:
    """Kennungen der Parteien, deren Freigaben an die ganze Partei die Organisation erreichen (bestätigte Kette)."""
    from apps.tenants.models import partei_kette, parteibaum

    if not organization.partei_bestaetigt or not organization.party_group_id:
        return []
    return list(partei_kette(organization.party_group_id, parteibaum()))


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
    _konto_id_melden(konto.pk)


def _konto_id_melden(konto_id: Any) -> None:
    """Wie ``_konto_melden`` für die Kennung eines Kontos (zweiter Faktor: Spalte der Mitgliederliste)."""
    from django.db import transaction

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


def _kreis_der_organisation(modell_pfad: str) -> Callable[[Any, uuid.UUID], Any]:
    """
    Kreis der Anwesenheit (Stufe 4): die Organisation des Objekts, wenn das Konto dort Mitglied ohne Gaststatus ist.
    Gäste und Mitglieder anderer Organisationen (etwa mit einer Einladung zum Termin) sind auf der Seite weder sichtbar,
    noch sehen sie andere: Ihre Rechte zeigen die Mitglieder der Organisation sonst nirgends.
    """

    def kreis(konto: Any, kennung: uuid.UUID) -> Any:
        from django.apps import apps

        modell = apps.get_model(modell_pfad)
        org = modell.objects.filter(pk=kennung).values_list("organization_id", flat=True).first()
        return org if org is not None and org in _mitgliedschaften(konto) else None

    return kreis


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


def _ris_sitzungen_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    """Kommunen der Organisationen, in denen das Konto die Startseite sieht (``dashboard.view``)."""
    erlaubt: set[uuid.UUID] = set()
    for mitglied in _mitgliedschaften(konto).values():
        if mitglied.has_permission("dashboard.view"):
            erlaubt |= set(mitglied.organization.get_all_bodies().filter(pk__in=kennungen).values_list("pk", flat=True))
    return erlaubt


def _geteilt_partei_pruefen(konto: Any, kennungen: list[uuid.UUID]) -> Iterable[uuid.UUID]:
    """Parteien, deren Freigaben an die ganze Partei eine Organisation des Kontos erreichen (mit ``motions.view``)."""
    erlaubt: set[Any] = set()
    for mitglied in _mitgliedschaften(konto).values():
        if mitglied.has_permission("motions.view"):
            erlaubt |= set(_parteien(mitglied.organization))
    return [kennung for kennung in kennungen if kennung in erlaubt]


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

    # mandant: Kennung aus dem Objekt eines Signals, ergibt nur ein Thema; ob ein Konto es bekommt, prüft das Abonnement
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
    # mandant: Beteiligte eines geladenen Objekts; sie bekommen einen Hinweis ohne Inhalt
    return list(Membership.objects.filter(pk__in=kennungen).values_list("user_id", flat=True))


def datenexport_melden(membership_id: Any) -> None:
    """Export der Mitgliedschaft hat seinen Stand geändert: offene Seiten der Person laden ihn nach."""
    if _angemeldet:
        echtzeit.melden_ich(_konten([membership_id]), DATENEXPORT)


def gesamtexport_melden(organization_id: Any) -> None:
    """Gesamtexport der Organisation hat seinen Stand geändert (Fortschritt per ``QuerySet.update``)."""
    if _angemeldet:
        echtzeit.melden(gesamtexport(organization_id))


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

    # mandant: Kennung aus dem Objekt eines Signals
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
    # mandant: auch freigegebene Dokumente anderer Organisationen; ``access_level`` prüft jedes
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
    # mandant: Ordner eines geladenen Dokuments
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
    eigenen Rechten. Läuft im Speichern (``post_save``) mit Sicherungspunkt: Ein Datenbankfehler kostet nur den Hinweis,
    nie die umgebende Transaktion.
    """
    sammlung = _gesammelt.get()
    if sammlung is not None:
        sammlung[motion.pk] = motion
        return
    _ohne_risiko(_dokumentenlisten_melden, [motion])


@contextmanager
def dokumente_gesammelt() -> Iterator[None]:
    """
    Viele Dokumente auf einmal ändern (Verschieben in der Mehrfachauswahl): Die Hinweise an die Dokumentenlisten
    entstehen erst am Ende, gemeinsam für alle Dokumente (wenige Abfragen statt einiger je Dokument). Innerhalb der
    Transaktion der Änderung aufrufen; gemeldet wird wie immer erst nach dem Commit.
    """
    if _gesammelt.get() is not None:
        yield
        return
    sammlung: dict[Any, Any] = {}
    token = _gesammelt.set(sammlung)
    try:
        yield
    finally:
        _gesammelt.reset(token)
    if sammlung:
        _ohne_risiko(_dokumentenlisten_melden, list(sammlung.values()))


def _ohne_risiko(melder: Callable[..., None], *args: Any) -> None:
    """
    Hinweise bestimmen, ohne die Aktion zu gefährden (wie ``beobachten``): Ein Fehler kostet nur den Hinweis. Der
    Sicherungspunkt hält einen Datenbankfehler aus der umgebenden Transaktion heraus.
    """
    from django.db import transaction

    try:
        with transaction.atomic():
            melder(*args)
    except Exception:  # noqa: BLE001 – die Aktion ist wichtiger als der Hinweis
        logger.warning("Echtzeit: Hinweis zu %s nicht bestimmt", melder.__name__, exc_info=True)


def _dokumentenlisten_melden(motions: list[Any]) -> None:
    """Hinweise an die Dokumentenlisten für ``motions`` (``dokumentenliste_melden``), mit wenigen Abfragen für alle."""
    from .motions.models import FolderGuestShare, Motion, MotionShare

    ketten = {ordner: _ordnerkette(ordner) for ordner in {motion.folder_id for motion in motions if motion.folder_id}}
    kennungen = [motion.pk for motion in motions]
    organisationen: set[Any] = set()
    beteiligte: set[Any] = set()
    gast_ordner: set[Any] = set()
    sichtbar_fuer_andere: list[tuple[Any, list[Any]]] = []
    for motion in motions:
        kette, nichtoeffentlich = ketten.get(motion.folder_id, ([], False))
        if motion.visibility == "organization" or motion.author_id is None or nichtoeffentlich:
            organisationen.add(motion.organization_id)
        beteiligte |= {motion.author_id, motion.responsible_id}
        if kette and motion.visibility != "private":
            gast_ordner |= set(kette)
        if motion.visibility != "private" and not nichtoeffentlich:
            sichtbar_fuer_andere.append((motion.pk, kette))
    if organisationen:
        echtzeit.melden(*(dokumente(org) for org in sorted(organisationen, key=str)))
    beteiligte |= set(
        Motion.contributors.through.objects.filter(motion_id__in=kennungen).values_list("membership_id", flat=True)
    )
    konten = set(_konten(beteiligte))
    konten |= set(MotionShare.objects.filter(motion_id__in=kennungen, scope="user").values_list("user_id", flat=True))
    if gast_ordner:
        konten |= set(FolderGuestShare.objects.filter(folder_id__in=gast_ordner).values_list("user_id", flat=True))
    echtzeit.melden_ich({konto for konto in konten if konto}, DOKUMENTE)
    # „Mit uns geteilt“ anderer Organisationen: nur, was sie sehen (nicht privat, nicht nichtöffentlich)
    if sichtbar_fuer_andere:
        geteilt_der_inhalte(
            [pk for pk, _ in sichtbar_fuer_andere], {ordner for _, kette in sichtbar_fuer_andere for ordner in kette}
        )


def _dokumentenliste_der(motion_id: Any) -> None:
    from .motions.models import Motion

    # mandant: Kennung aus dem Objekt eines Signals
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


def ordner_verlassen(organization_id: Any, verlassen: Iterable[tuple[Any, str]]) -> None:
    """
    Dokumente aus Ordnern verschoben, je Dokument ``(bisheriger Ordner, Sichtbarkeit)``: Wer sie nur über den bisherigen
    Ordner sah, erfährt es (Gäste mit Freigabe des Ordners oder eines Vorfahren, „Mit uns geteilt“ anderer
    Organisationen, aus „Nichtöffentliche Vorgänge“ alle Vereidigten über die Liste der Organisation). Private
    Dokumente sehen Gäste und andere Organisationen nie: Sie melden dorthin nichts. Das Speichern meldet nur den neuen
    Ordner. Ein Fehler kostet nur den Hinweis, nie das Verschieben.
    """
    if _angemeldet:
        _ohne_risiko(_ordner_verlassen_melden, organization_id, list(verlassen))


def _ordner_verlassen_melden(organization_id: Any, verlassen: list[tuple[Any, str]]) -> None:
    kette: set[Any] = set()
    nichtoeffentlich = False
    # Je Ordner: ob ein Dokument daraus auch für Gäste und andere Organisationen sichtbar war (nicht privat)
    ordner_: dict[Any, bool] = {}
    for ordner, sichtbarkeit in verlassen:
        if ordner:
            ordner_[ordner] = ordner_.get(ordner, False) or sichtbarkeit != "private"
    for ordner, fuer_andere in ordner_.items():
        teil, noe = _ordnerkette(ordner)
        # Aus „Nichtöffentliche Vorgänge“ nur die Liste der Organisation, die übrigen Ordner wie sonst (gemischte Auswahl)
        if noe:
            nichtoeffentlich = True
        elif fuer_andere:
            kette |= set(teil)
    if nichtoeffentlich:
        echtzeit.melden(dokumente(organization_id))
    if not kette:
        return
    echtzeit.melden_ich(_gaeste_der_ordner(kette), DOKUMENTE)
    geteilt_der_inhalte([], kette)


def _gaeste_der_ordner(ordner: Iterable[Any]) -> set[Any]:
    """Konten der Gäste mit Freigabe eines dieser Ordner (eine Abfrage)."""
    from .motions.models import FolderGuestShare

    return {k for k in FolderGuestShare.objects.filter(folder_id__in=ordner).values_list("user_id", flat=True) if k}


# ---- „Mit uns geteilt“ ----------------------------------------------------------------------------------------------


def geteilt_melden(freigaben: Iterable[Any]) -> None:
    """
    Freigaben an andere Organisationen geändert (oder etwas darin): „Mit uns geteilt“ der Empfängerinnen (Organisation,
    aktive Mitglieder einer Koalition, die ganze Partei) bzw. der Person bei einer persönlichen Freigabe, und „Von uns
    geteilt“ der Eigentümerin. Eine persönliche Freigabe sieht in der empfangenden Organisation nur die Person.
    """
    from .motions.models import KoalitionMitglied

    themen: set[str] = set()
    personen: set[Any] = set()
    koalitionen: set[Any] = set()
    for freigabe in freigaben:
        themen.add(geteilt(freigabe.organization_id))
        if freigabe.person_id:
            personen.add(freigabe.person_id)
        elif freigabe.partei_id:
            themen.add(geteilt_partei(freigabe.partei_id))
        elif freigabe.koalition_id:
            koalitionen.add(freigabe.koalition_id)
        elif freigabe.recipient_id:
            themen.add(geteilt(freigabe.recipient_id))
    if koalitionen:
        themen |= {
            geteilt(org)
            for org in KoalitionMitglied.objects.filter(
                koalition_id__in=koalitionen, status=KoalitionMitglied.AKTIV
            ).values_list("organization_id", flat=True)
        }
    if themen:
        echtzeit.melden(*sorted(themen))
    if personen:
        echtzeit.melden_ich(_konten(personen), GETEILT)


def geteilt_der_inhalte(motion_ids: Iterable[Any], folder_ids: Iterable[Any]) -> None:
    """Dokumente bzw. Ordner geändert: „Mit uns geteilt“ aller Freigaben, die sie erreichen (eine Abfrage)."""
    from django.db.models import Q

    from .motions.models import OrganizationShare

    dokumente_ = list(motion_ids)
    ordner = list(folder_ids)
    if not dokumente_ and not ordner:
        return
    geteilt_melden(
        OrganizationShare.objects.filter(Q(motion_id__in=dokumente_) | Q(folder_id__in=ordner)).only(
            "organization_id", "person_id", "partei_id", "koalition_id", "recipient_id"
        )
    )


#: Am Ordner vor dem Speichern: bisheriger übergeordneter Ordner, wenn er umgehängt wird (``None``: bisher oben)
_BISHER_OBEN = "_echtzeit_bisher_oben"


def _ordner_vorher(sender: Any, instance: Any, raw: bool = False, update_fields: Any = None, **kwargs: Any) -> None:
    """
    ``pre_save`` eines Ordners: Wird er umgehängt, den bisherigen übergeordneten Ordner merken (eine Abfrage, nur für
    bestehende Ordner, deren ``parent`` sich ändern kann). Danach meldet ``_ordner_geteilt_melden`` auch die Freigaben
    der bisherigen Vorfahren.
    """
    instance.__dict__.pop(_BISHER_OBEN, None)
    if raw or instance._state.adding or instance.pk is None:
        return
    if update_fields is not None and not {"parent", "parent_id"} & set(update_fields):
        return
    _ohne_risiko(_bisher_oben_merken, instance)


def _bisher_oben_merken(ordner: Any) -> None:
    from .motions.models import DocumentFolder

    bisher = list(DocumentFolder.objects.filter(pk=ordner.pk).values_list("parent_id", flat=True))
    if bisher and bisher[0] != ordner.parent_id:
        ordner.__dict__[_BISHER_OBEN] = bisher[0]


def _ordner_geteilt_melden(ordner: Any) -> None:
    """
    Ordner geändert (Name, verschoben, gelöscht): „Mit uns geteilt“ der Freigaben an ihn und seine Vorfahren.
    Umgehängt auch die Freigaben der bisherigen Vorfahren, dazu die Gäste mit Freigabe eines Ordners beider Ketten: Wer
    ihn nur über den bisherigen Vorfahren sah, sieht ihn nicht mehr, wer über den neuen, sieht ihn jetzt.
    """
    kette, nichtoeffentlich = _ordnerkette(ordner.pk)
    if not kette:
        # Gelöscht: Die Zeile ist schon weg, die Vorfahren kennt das Objekt noch
        oben, nichtoeffentlich = _ordnerkette(ordner.parent_id) if ordner.parent_id else ([], False)
        kette = [ordner.pk, *oben]
        nichtoeffentlich = nichtoeffentlich or bool(getattr(ordner, "sworn_in_only", False))
    umgehaengt = _BISHER_OBEN in ordner.__dict__
    bisher_oben = ordner.__dict__.pop(_BISHER_OBEN, None)
    betroffen = set() if nichtoeffentlich else set(kette)
    if umgehaengt and bisher_oben is not None:
        bisherige, bisher_nichtoeffentlich = _ordnerkette(bisher_oben)
        if not bisher_nichtoeffentlich:
            betroffen |= set(bisherige)
    if not betroffen:
        return
    geteilt_der_inhalte([], betroffen)
    if umgehaengt:
        echtzeit.melden_ich(_gaeste_der_ordner(betroffen), DOKUMENTE)


def _koalition_melden(koalition_id: Any) -> None:
    """Koalition oder Mitgliedschaft darin geändert: „Mit uns geteilt“ und Koalitionen aller ihrer Organisationen."""
    from .motions.models import KoalitionMitglied

    orgs = set(KoalitionMitglied.objects.filter(koalition_id=koalition_id).values_list("organization_id", flat=True))
    if orgs:
        echtzeit.melden(*(geteilt(org) for org in sorted(orgs, key=str)))


def _sicht_melden(motion: Any) -> None:
    """
    Sichtbarkeit eines Dokuments gewechselt: die Liste der Organisation (organisationsweit ↔ privat oder geteilt) und
    „Mit uns geteilt“ anderer Organisationen, auch wenn es jetzt privat ist (dann verschwindet es dort).
    """
    echtzeit.melden(dokumente(motion.organization_id))
    kette, nichtoeffentlich = _ordnerkette(motion.folder_id) if motion.folder_id else ([], False)
    if not nichtoeffentlich:
        geteilt_der_inhalte([motion.pk], kette)


def _koalitionsmitglied_melden(mitglied: Any) -> None:
    # Die Organisation selbst auch nach dem Austritt (sie gehört der Koalition dann nicht mehr an)
    echtzeit.melden(geteilt(mitglied.organization_id))
    _koalition_melden(mitglied.koalition_id)


# ---- Startseite: Sitzungen aus dem Ratsinformationssystem ----------------------------------------------------------


def ris_hinweise(ereignisse: list[Any], delivery: Any = None) -> None:
    """
    Zustellung ``work.echtzeit``: Ereignisse zu Sitzungen, Tagesordnungspunkten und Beratungen aus dem
    Ratsinformationssystem melden ``ris_sitzungen.<kommune>``. Nur öffentliche Ereignisse mit Kommune; keine Abfrage,
    die Kommune steht am Ereignis. Mehrere Ereignisse einer Kommune ergeben einen Hinweis (``echtzeit.gebuendelt`` je
    Lauf der Zustellung).
    """
    if not _angemeldet:
        return
    kommunen: set[Any] = set()
    for ereignis in ereignisse:
        if ereignis.visibility != "oeffentlich" or not ereignis.body_id:
            continue
        if ereignis.type == "ris.object.depublished" and ereignis.aggregate_type not in RIS_OBJEKTE:
            continue
        kommunen.add(ereignis.body_id)
    if kommunen:
        echtzeit.melden(*(ris_sitzungen(body) for body in sorted(kommunen, key=str)))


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

    # mandant: Kennung aus dem Objekt eines Signals
    umfrage_id = Terminvorschlag.objects.filter(pk=vorschlag_id).values_list("umfrage_id", flat=True).first()
    return [terminumfrage(umfrage_id)] if umfrage_id else []


def _umfrage_des_gastes(gast_id: Any) -> list[str]:
    from .termine.models import UmfrageGast

    # mandant: Kennung aus dem Objekt eines Signals
    umfrage_id = UmfrageGast.objects.filter(pk=gast_id).values_list("umfrage_id", flat=True).first()
    return [terminumfrage(umfrage_id)] if umfrage_id else []


def register() -> None:
    """Themenarten und Quellen anmelden (aus ``WorkConfig.ready``, nur mit aktivem Work)."""
    global _angemeldet
    from django.contrib.auth import get_user_model
    from django.db.models.signals import pre_save

    from apps.accounts.models import TwoFactorDevice
    from apps.tenants.models import Membership, Role, UserInvitation

    from .faction.models import (
        FactionAgendaItem,
        FactionAttendance,
        FactionDecision,
        FactionMeeting,
        FactionProtocolEntry,
    )
    from .meetings.models import AgendaItemPosition
    from .motions.models import (
        DocumentFolder,
        FolderGuestShare,
        Koalition,
        KoalitionMitglied,
        Motion,
        MotionApproval,
        MotionChecklistItem,
        MotionComment,
        MotionShare,
        OrganizationShare,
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
    echtzeit.registrieren(GESAMTEXPORT, _organisationen_mit("organization.admin"))
    echtzeit.registrieren(VORBEREITUNG, _organisationen_mit("dashboard.view"))
    echtzeit.registrieren(RIS_SITZUNGEN, _ris_sitzungen_pruefen)
    echtzeit.registrieren(GETEILT, _organisationen_mit("motions.view"))
    echtzeit.registrieren(GETEILT_PARTEI, _geteilt_partei_pruefen)
    # Anwesenheit (Stufe 4): Fraktionssitzung und Termin, nur innerhalb der Organisation
    echtzeit.anwesenheit(FRAKTIONSSITZUNG, _kreis_der_organisation("work.FactionMeeting"))
    echtzeit.anwesenheit(TERMIN, _kreis_der_organisation("work.Termin"))
    echtzeit.ich_bereich(BENACHRICHTIGUNGEN)
    echtzeit.ich_bereich(DATENEXPORT)
    echtzeit.ich_bereich(AUFGABEN)
    echtzeit.ich_bereich(DOKUMENTE)
    echtzeit.ich_bereich(START)
    echtzeit.ich_bereich(GETEILT)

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
    # Wird ein organisationsweites Dokument privat oder geteilt, erfahren es die Listen der übrigen Mitglieder und
    # anderer Organisationen nur hier
    echtzeit.beobachten(Motion, _sicht_melden, nur=["visibility"], kennung="sicht")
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
    # Umhängen: die bisherigen Vorfahren vor dem Speichern merken (ihre Freigaben erfahren es sonst nicht)
    pre_save.connect(_ordner_vorher, sender=DocumentFolder, weak=False, dispatch_uid="echtzeit-ordner-vorher")
    echtzeit.beobachten(DocumentFolder, _ordner_geteilt_melden, kennung="geteilt")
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
    # Spalte „Zweiter Faktor“: Einrichten, Bestätigen, Abschalten (nicht jede Anmeldung, nicht neue Backup-Codes)
    echtzeit.beobachten(
        TwoFactorDevice,
        lambda geraet: _konto_id_melden(geraet.user_id),
        ignorieren=("last_used_at", "backup_codes_encrypted"),
        kennung="mitglieder",
    )
    echtzeit.beobachten(FolderGuestShare, _ordnerfreigabe_der_gaeste, kennung="mitglieder")
    echtzeit.beobachten(MotionShare, _dokumentfreigabe_der_gaeste, kennung="mitglieder")

    # Startseite: Vorbereitungsstand der Sitzungen aus dem RIS (die Sitzungen selbst meldet ``ris_hinweise``)
    echtzeit.quelle(
        AgendaItemPosition,
        lambda position: [vorbereitung(position.organization_id)] if position.organization_id else [],
    )

    # „Mit uns geteilt“: Freigaben an andere Organisationen und Koalitionen
    echtzeit.beobachten(OrganizationShare, lambda freigabe: geteilt_melden([freigabe]))
    echtzeit.beobachten(Koalition, lambda koalition: _koalition_melden(koalition.pk))
    echtzeit.beobachten(KoalitionMitglied, _koalitionsmitglied_melden)

    _angemeldet = True
