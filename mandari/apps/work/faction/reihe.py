# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bestehende Sitzungsreihe bearbeiten (Issue #1071, Muster einstellungen.html „Sitzungsreihe bearbeiten“).

Geändert werden Name, Wiederholung, Wochentag, Beginn, Dauer, Ort und Videolink. Die Änderung wirkt auf künftige,
noch nicht eingeladene Termine der Reihe; laufende, abgeschlossene, vergangene und von Hand abgesagte Sitzungen bleiben,
wie sie sind. Vorher zeigt die Seite, wie viele Termine sich ändern (:func:`plan` und :meth:`Plan.satz`, dieselbe
Rechnung wie beim Übernehmen in :func:`apply`).

Eingeladene Sitzungen (Issue #1227, Häkchen „Auch Sitzungen ändern, zu denen schon eingeladen wurde“, standardmäßig an):
Noch nicht begonnene, eingeladene Sitzungen ändern sich nach denselben Regeln mit, und wer eingeladen ist, erfährt die
Änderung per Benachrichtigung und E-Mail (:func:`apps.work.faction.invitations.notify_invitees_of_change`), ohne Inhalte
nichtöffentlicher TOPs. Zu- und Absagen bleiben stehen; ändert sich der Termin, bittet die Nachricht, sie zu prüfen.
Eingeladene Sitzungen sagt Work nie selbst ab und löscht sie nie: Nach einem Rhythmuswechsel wandern sie nur auf einen
freien Tag ohne Pause oder Ausfallregel; gibt es keinen, bleiben sie am bisherigen Tag. Läuft für eine Sitzung der Reihe gerade
der Einladungsversand (beansprucht, nicht abgeschlossen), übernimmt Work die Änderung nicht und bittet, es nach dem
Versand noch einmal zu versuchen (:data:`VERSAND_LAEUFT`): Die Einladung ginge sonst mit dem alten Stand hinaus, und die
Sitzung behielte ihn, weil die Reihe danach schon die neuen Werte hat. Ohne Häkchen bleibt es beim bisherigen Verhalten.

Regeln je betroffenem Termin:

- Liegt sein Datum auch im neuen Rhythmus, bleibt er an diesem Tag. Beginn, Dauer, Ort, Videolink und Titel übernimmt
  er nur, wenn sie noch dem bisherigen Stand der Reihe entsprechen; was jemand am Termin selbst geändert hat, bleibt.
- Bearbeitete Termine (alles, was nicht genau dem automatisch angelegten Stand entspricht, :func:`_unveraendert`)
  wandern auf den nächstgelegenen freien Tag des neuen Rhythmus. Gibt es keinen, bleiben sie unverändert.
- Unveränderte Termine wandern der Reihe nach auf die freien Tage. Was ohne Tag bleibt, sagt Work ab („Entfällt:
  Rhythmus der Sitzungsreihe geändert“) statt zu löschen; liegt sein Tag nach einer weiteren Änderung wieder im
  Rhythmus, setzt Work ihn wieder an. Gelöscht werden nur automatisch als „Entfällt“ angelegte Einträge, die nie
  jemand berührt hat und die keine Daten tragen.
- Fehlende Tage legt die Reihe danach wie gewohnt an (``generation.generate_meetings_now``); gelöschte Termine
  (Ausnahme „Gelöscht“) kommen auch dann nicht wieder. Danach ordnet Work die Nummern der nicht eingeladenen
  künftigen Sitzungen nach Datum (``generation.renumber_upcoming``).
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any, cast

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.common.formatting import WEEKDAY_CHOICES, count_label

from . import ereignisse, generation

if TYPE_CHECKING:
    from .models import FactionMeeting, FactionMeetingSchedule

logger = logging.getLogger(__name__)

#: Felder der Reihe, die sich bearbeiten lassen
FELDER = ("name", "recurrence", "weekday", "time", "duration_minutes", "default_location", "default_video_link")

#: Formularfeld des Häkchens „Auch Sitzungen ändern, zu denen schon eingeladen wurde“ (Issue #1227)
EINGELADENE_FELD = "eingeladene"

#: Was ein leerer, automatisch angelegter Termin beim Löschen höchstens mitnimmt (deletion.DELETED_LABELS)
_LEER_ERLAUBT = {"Tagesordnungspunkte", "Anwesenheiten und Zusagen"}

#: Ausfallgrund für Termine, die nach einem Rhythmuswechsel keinen Tag mehr haben
RHYTHMUS_GRUND = "Entfällt: Rhythmus der Sitzungsreihe geändert"

#: Feste Meldungen
GESPERRT = "Die Reihe legt gerade Termine an. Bitte versuchen Sie es in einer Minute noch einmal."
VERSAND_LAEUFT = (
    "Zur Sitzung am {tag} wird gerade eingeladen. Bitte übernehmen Sie die Änderung noch einmal, wenn der Versand "
    "fertig ist (meist nach einer Minute)."
)

#: Kurze Wochentage für Vorschau und Nachricht, 0 = Montag
_TAGE = {nummer: name[:2] for nummer, name in WEEKDAY_CHOICES}


def mit_eingeladenen(form: Any) -> bool:
    """Ist das Häkchen „Auch Sitzungen ändern, zu denen schon eingeladen wurde“ gesetzt? Ohne Feld: nein (bisher)."""
    return (form.get(EINGELADENE_FELD) or "") in ("1", "on", "true")


def _wann(zeitpunkt: datetime) -> str:
    """„Mo 10.11.2026, 18:00 Uhr“ in der Ortszeit der Installation."""
    lokal = timezone.localtime(zeitpunkt, timezone.get_default_timezone())
    return f"{_TAGE[lokal.weekday()]} {lokal:%d.%m.%Y}, {lokal:%H:%M} Uhr"


def _eingeladen(meeting: FactionMeeting) -> bool:
    """Ist zur Sitzung eingeladen (Versand abgeschlossen)?"""
    return bool(meeting.invitation_sent and meeting.invitation_sent_at is not None)


class ReiheError(ValueError):
    """Ungültige Eingabe; die Meldung ist ein Satz für die Oberfläche."""


@dataclass(frozen=True)
class Werte:
    """Neue Werte der Reihe (geprüft)."""

    name: str
    recurrence: str
    weekday: int
    time: time
    duration_minutes: int
    default_location: str
    default_video_link: str


def werte_aus(form: Any) -> Werte:
    """Eingaben prüfen: Name, Rhythmus, Wochentag und Beginn Pflicht, Videolink nur als http(s)-Adresse."""
    from .models import FactionMeetingSchedule
    from .services import safe_link_url

    name = (form.get("name") or "").strip()
    if not name:
        raise ReiheError("Bitte einen Namen für die Sitzungsreihe angeben.")
    recurrence = form.get("recurrence") or ""
    if recurrence not in dict(FactionMeetingSchedule.RECURRENCE_CHOICES):
        raise ReiheError("Bitte eine Wiederholung wählen.")
    try:
        weekday = int(form.get("weekday", ""))
    except (TypeError, ValueError):
        weekday = -1
    if weekday not in dict(FactionMeetingSchedule.WEEKDAY_CHOICES):
        raise ReiheError("Bitte einen Wochentag wählen.")
    try:
        beginn = time.fromisoformat((form.get("time") or "").strip())
    except ValueError:
        raise ReiheError("Bitte den Beginn als Uhrzeit angeben, z. B. 18:00.") from None
    try:
        dauer = int(form.get("duration_minutes") or 120)
    except (TypeError, ValueError):
        dauer = 0
    if not 15 <= dauer <= 24 * 60:
        raise ReiheError("Bitte eine Dauer von 15 bis 1440 Minuten angeben.")
    video = (form.get("default_video_link") or "").strip()
    if video and not safe_link_url(video):
        raise ReiheError("Bitte den Videolink als vollständige Adresse mit https:// angeben.")
    if len(video) > 200:
        raise ReiheError("Der Videolink ist zu lang (höchstens 200 Zeichen).")
    return Werte(
        name=name[:200],
        recurrence=recurrence,
        weekday=weekday,
        time=beginn.replace(second=0, microsecond=0),
        duration_minutes=dauer,
        default_location=(form.get("default_location") or "").strip()[:500],
        default_video_link=video,
    )


@dataclass
class Schritt:
    """Ein betroffener Termin: neues Datum und die Felder, die sich ändern."""

    meeting: FactionMeeting
    datum: Any
    felder: dict[str, Any] = field(default_factory=dict)
    #: Nur eingeladene Sitzungen (Issue #1227): bisheriger Beginn, was sich ändert (Sätze für Vorschau und Nachricht)
    #: und ob sich Tag oder Uhrzeit ändern (dann bittet die Nachricht, die Zu- oder Absage zu prüfen)
    vorher: str = ""
    hinweise: list[str] = field(default_factory=list)
    termin_geaendert: bool = False
    #: Dieselben Änderungen als Codes (``apps.work.faction.ereignisse.AENDERUNGEN``) und der bisherige Beginn als
    #: Zeitpunkt, für das Ereignis ``work.factionmeeting.rescheduled`` (Issue #529)
    aenderungen: list[str] = field(default_factory=list)
    vorher_beginn: datetime | None = None

    @property
    def verschoben(self) -> bool:
        return bool(self.datum != self.meeting.scheduled_date)


@dataclass
class Plan:
    """Was eine Änderung der Reihe mit den kommenden Terminen macht."""

    reihe_felder: dict[str, Any]
    rhythmus_geaendert: bool
    #: Häkchen „Auch Sitzungen ändern, zu denen schon eingeladen wurde“ (Issue #1227)
    mit_eingeladenen: bool = False
    #: Eingeladene Sitzungen, die sich ändern; wer eingeladen ist, erhält eine Nachricht (Issue #1227)
    informiert: list[Schritt] = field(default_factory=list)
    #: Sitzungen, zu denen gerade eingeladen wird (Versand beansprucht, nicht abgeschlossen): Übernehmen wartet
    versand_laeuft: list[Any] = field(default_factory=list)
    angepasst: list[Schritt] = field(default_factory=list)
    verschoben: list[Schritt] = field(default_factory=list)
    #: Geplante Termine ohne Tag im neuen Rhythmus: abgesagt („Entfällt“, ``RHYTHMUS_GRUND``), Inhalte bleiben
    abgesagt: list[Any] = field(default_factory=list)
    #: Wegen eines früheren Rhythmuswechsels abgesagte Termine, deren Tag wieder im Rhythmus liegt
    wieder: list[Schritt] = field(default_factory=list)
    #: Automatisch als „Entfällt“ angelegte, nie berührte Platzhalter ohne Tag im neuen Rhythmus (ohne Daten)
    entfernt: list[Any] = field(default_factory=list)
    #: Termine mit Inhalten ohne freien Tag im neuen Rhythmus: bleiben, wie sie sind
    bleiben: list[Any] = field(default_factory=list)
    #: Tage, die die Reihe danach neu anlegt
    neu: int = 0
    #: Künftige Sitzungen der Reihe, die schon eingeladen sind oder laufen (bleiben unverändert)
    eingeladen: int = 0

    @property
    def zahl(self) -> int:
        """Termine, die sich ändern."""
        return (
            len(self.informiert)
            + len(self.angepasst)
            + len(self.verschoben)
            + len(self.abgesagt)
            + len(self.wieder)
            + len(self.entfernt)
            + self.neu
        )

    @property
    def sperre(self) -> str:
        """Warum sich die Änderung gerade nicht übernehmen lässt (Einladungsversand läuft), sonst leer."""
        if not self.versand_laeuft:
            return ""
        return VERSAND_LAEUFT.format(tag=_wann(self.versand_laeuft[0].start).split(",")[0])

    def zahlen(self) -> dict[str, Any]:
        """
        Was sich ändert, als Zahlen und Feldnamen (Quittung von ``work.factionmeetingschedule.update``, Issue #1590):
        daraus bildet :func:`satz_aus` den Satz der Meldung, ohne Termine oder Inhalte.
        """
        return {
            "fields": sorted(self.reihe_felder),
            "informed": len(self.informiert),
            "adjusted": len(self.angepasst),
            "moved": len(self.verschoben),
            "restored": len(self.wieder),
            "cancelled": len(self.abgesagt),
            "removed": len(self.entfernt),
            "created": self.neu,
            "kept": len(self.bleiben),
            "invited": self.eingeladen,
            "include_invited": self.mit_eingeladenen,
        }

    def satz(self) -> str:
        """„Ändert 6 kommende Termine: 4 angepasst, 2 verschoben. …“ für Vorschau und Meldung."""
        satz = satz_aus(self.zahlen())
        if self.sperre:
            satz += f" {self.sperre}"
        return satz


def satz_aus(zahlen: Mapping[str, Any]) -> str:
    """Satz zu einer Änderung der Reihe aus :meth:`Plan.zahlen` (Vorschau, Meldung nach dem Befehl)."""

    def zahl(schluessel: str) -> int:
        return int(zahlen.get(schluessel) or 0)

    teile = []
    if zahl("informed"):
        anzahl = count_label(zahl("informed"), "eingeladene Sitzung", "eingeladene Sitzungen")
        teile.append(f"{anzahl} mit Nachricht an die Eingeladenen")
    if zahl("adjusted"):
        teile.append(f"{zahl('adjusted')} angepasst")
    if zahl("moved"):
        teile.append(f"{zahl('moved')} mit Inhalten verschoben")
    if zahl("restored"):
        teile.append(f"{zahl('restored')} wieder angesetzt")
    if zahl("cancelled"):
        teile.append(f"{zahl('cancelled')} ohne Tag im neuen Rhythmus abgesagt, mit allen Inhalten")
    if zahl("removed"):
        teile.append(f"{zahl('removed')} leere „Entfällt“-Einträge entfernt")
    if zahl("created"):
        teile.append(f"{zahl('created')} neu angelegt")
    gesamt = sum(zahl(s) for s in ("informed", "adjusted", "moved", "cancelled", "restored", "removed", "created"))
    if teile:
        satz = f"Ändert {count_label(gesamt, 'kommenden Termin', 'kommende Termine')}: {', '.join(teile)}."
    elif zahlen.get("fields"):
        satz = "Die kommenden Termine bleiben, wie sie sind; die Änderung gilt für neu angelegte Termine."
    else:
        satz = "Keine Änderung."
    if zahl("kept"):
        satz += (
            f" {count_label(zahl('kept'), 'Termin', 'Termine')} mit Inhalten "
            f"{'bleibt' if zahl('kept') == 1 else 'bleiben'} am bisherigen Tag, weil es im neuen Rhythmus "
            "keinen passenden freien Tag gibt."
        )
    if zahl("invited") and zahlen.get("include_invited"):
        satz += f" {count_label(zahl('invited'), 'weitere Sitzung bleibt', 'weitere Sitzungen bleiben')} unverändert."
    elif zahl("invited"):
        satz += (
            f" {count_label(zahl('invited'), 'eingeladene Sitzung bleibt', 'eingeladene Sitzungen bleiben')} "
            "unverändert."
        )
    return satz


#: Felder der Sitzung, die nach dem Anlegen durch die Reihe leer sind; ist eines gesetzt, hat jemand den Termin bearbeitet
_LEER_FELDER = (
    "chaired_by_id",
    "chaired_by_name_snapshot",
    "minute_taker_id",
    "minute_taker_name_snapshot",
    "related_meeting_id",
    "started_at",
    "invitation_released_at",
    "release_notice_first_sent_at",
    "release_notice_final_sent_at",
    "attendance_confirmed_at",
    "agenda_reminder_sent_at",
    "rsvp_reminder_sent_at",
    "reminder_sent_at",
    "protocol_sent_at",
    "protocol_approved",
    "protocol_approved_at",
)
#: Felder eines TOPs, die nach dem Anlegen leer sind
_TOP_LEER_FELDER = (
    "parent_id",
    "has_decision",
    "notes_updated_at",
    "notes_encrypted",
    "decision_encrypted",
    "proposed_by_id",
    "reviewed_by_id",
    "related_agenda_item_id",
    "reference_links",
    "votes_for",
    "votes_against",
    "votes_abstain",
)
#: Audit-Einträge, die beim automatischen Anlegen entstehen (Sitzung, TOPs, Teilnahmen)
_AUDIT_ANLAGE = {"generated", "auto_cancelled", "create"}
_AUDIT_ANLAGE_MODELLE = {"FactionMeeting", "FactionAgendaItem", "FactionAttendance"}


def _unveraendert(meeting: FactionMeeting, alt: FactionMeetingSchedule) -> bool:
    """
    Steht der Termin noch genau so da, wie die Reihe ihn angelegt hat? Nur dann zählt er als leer. Geprüft werden
    Titel, Beschreibung, Zeit, Ort, Videolink, Vorsitz, Protokollführung und alle Abläufe der Sitzung, jeder TOP gegen
    seine Vorlage (Standard-TOP bzw. Genehmigungs-TOP aus den Einstellungen), Teilnahmen, Anhänge, Protokoll,
    verknüpfte Dokumente, die Löschkaskade (etwa Aufgaben) und die Änderungshistorie. Im Zweifel nicht leer.
    """
    from apps.work.faction import deletion

    from .models import FactionAgendaItemAttachment, FactionAuditLog

    if meeting.description or meeting.title != alt.name or meeting.protocol_status != "draft":
        return False
    if meeting.location != alt.default_location or meeting.video_link != alt.default_video_link:
        return False
    if meeting.is_virtual != bool(alt.default_video_link) or meeting.rsvp_enabled != alt.rsvp_enabled:
        return False
    if not _folgt(meeting, alt) or meeting.end is None:
        return False
    if meeting.end - meeting.start != timedelta(minutes=alt.duration_minutes or 120):
        return False
    if any(getattr(meeting, name, None) for name in _LEER_FELDER):
        return False
    for item in meeting.agenda_items.select_related("standard_item"):
        if any(getattr(item, name, None) for name in _TOP_LEER_FELDER) or item.proposal_status != "active":
            return False
        if item.is_approval_item:
            if not cast(Any, generation).approval_item_unchanged(meeting):
                return False
            continue
        standard = item.standard_item
        if standard is None or item.title != standard.title or item.description_encrypted:
            return False
    if FactionAgendaItemAttachment.objects.filter(agenda_item__meeting=meeting).exists():
        return False
    if meeting.agenda_items.filter(related_motions__isnull=False).exists():
        return False
    if meeting.agenda_items.filter(related_papers__isnull=False).exists():
        return False
    if meeting.protocol_entries.exists():
        return False
    if meeting.attendances.exclude(
        status="invited",
        responded_at__isnull=True,
        is_guest=False,
        checked_in_at__isnull=True,
        confirmed_final_at__isnull=True,
        response_message="",
    ).exists():
        return False
    try:
        folgen = deletion.impact_of(meeting)
    except deletion.DeletionBlockedError:
        return False
    if folgen.kept or {zeile.label for zeile in folgen.deleted} - _LEER_ERLAUBT:
        return False
    historie = FactionAuditLog.objects.filter(meeting_id_ref=meeting.pk)
    if historie.exclude(action__in=_AUDIT_ANLAGE).exists():
        return False
    return not historie.exclude(model_name__in=_AUDIT_ANLAGE_MODELLE).exists()


def _folgt(meeting: FactionMeeting, alt: FactionMeetingSchedule) -> bool:
    """Beginnt der Termin noch zur bisherigen Zeit der Reihe (niemand hat ihn einzeln verlegt)?"""
    lokal = timezone.localtime(meeting.start)
    return lokal.date() == meeting.scheduled_date and lokal.time().replace(second=0, microsecond=0) == alt.time


def _felder(
    meeting: FactionMeeting, alt: FactionMeetingSchedule, neu: Any, datum: Any, now: datetime
) -> dict[str, Any]:
    """
    Felder des Termins, die sich mit der Reihe ändern (nur was noch dem bisherigen Stand der Reihe entspricht). Ein
    heutiger Termin, dessen neuer Beginn schon vorbei wäre, behält seinen Beginn.
    """
    felder: dict[str, Any] = {}
    verschoben = datum != meeting.scheduled_date
    if verschoben:
        felder["scheduled_date"] = datum
    folgt = _folgt(meeting, alt)
    if verschoben or (folgt and neu.time != alt.time):
        uhrzeit = neu.time if folgt else timezone.localtime(meeting.start).time()
        start = datetime.combine(datum, uhrzeit)
        if timezone.is_naive(start):
            start = timezone.make_aware(start, timezone.get_default_timezone())
        if start > now or verschoben:
            felder["start"] = start
    start = felder.get("start", meeting.start)
    if meeting.end is not None:
        dauer = meeting.end - meeting.start
        if dauer == timedelta(minutes=alt.duration_minutes or 120):
            dauer = timedelta(minutes=neu.duration_minutes)
        if start + dauer != meeting.end:
            felder["end"] = start + dauer
    if meeting.location == alt.default_location and neu.default_location != alt.default_location:
        felder["location"] = neu.default_location
    if meeting.video_link == alt.default_video_link and neu.default_video_link != alt.default_video_link:
        felder["video_link"] = neu.default_video_link
        if meeting.is_virtual == bool(alt.default_video_link):
            felder["is_virtual"] = bool(neu.default_video_link)
    if meeting.title == alt.name and neu.name != alt.name:
        felder["title"] = neu.name
    return felder


def _naechster_tag(frei: set[Any], datum: Any) -> Any:
    """Nächstgelegener freier Tag; bei Gleichstand der spätere."""

    def abstand(tag: Any) -> tuple[int, int]:
        return abs((tag - datum).days), -tag.toordinal()

    return min(frei, key=abstand)


def _art(meeting: FactionMeeting, alt: FactionMeetingSchedule) -> str | None:
    """
    Wie der Termin bei einer Änderung der Reihe behandelt wird: ``eingeladen`` (eingeladen, noch nicht begonnen; wie
    ``inhalt``, aber nie abgesagt, Issue #1227), ``inhalt`` (geplant, bearbeitet), ``leer`` (geplant, unverändert),
    ``rhythmus`` (von einem früheren Rhythmuswechsel abgesagt), ``platzhalter`` (automatisch als „Entfällt“ angelegt und
    nie berührt) oder ``None`` (bleibt außen vor, etwa von Hand abgesagt).
    """
    if meeting.invitation_sent:
        eingeladen = _eingeladen(meeting) and meeting.status in ("draft", "planned", "invited")
        return "eingeladen" if eingeladen else None
    if meeting.status in ("draft", "planned"):
        return "leer" if _unveraendert(meeting, alt) else "inhalt"
    if meeting.cancellation_reason == RHYTHMUS_GRUND:
        return "rhythmus"
    if (
        meeting.cancellation_reason.startswith("Entfällt")
        and meeting.meeting_number is None
        and not meeting.attendances.exists()
        and _unveraendert(meeting, alt)
    ):
        return "platzhalter"
    return None


def _aenderungen(schritt: Schritt) -> list[str]:
    """
    Was sich an einer eingeladenen Sitzung ändert, als Codes (``apps.work.faction.ereignisse.AENDERUNGEN``): Termin
    (anderer Tag) oder Beginn, Ende, Ort, Videolink, Titel. Nur Angaben der Sitzung selbst, nie Inhalte von TOPs.
    """
    meeting, felder = schritt.meeting, schritt.felder
    codes: list[str] = []
    if "start" in felder:
        codes.append("termin" if schritt.verschoben else "beginn")
    # Das Ende nur, wenn sich die Dauer ändert; sonst wandert es mit dem Beginn
    start = felder.get("start", meeting.start)
    if (
        felder.get("end") is not None
        and meeting.end is not None
        and felder["end"] - start != meeting.end - meeting.start
    ):
        codes.append("ende")
    if "location" in felder:
        codes.append("ort")
    if "video_link" in felder:
        codes.append("videolink")
    if "title" in felder and felder["title"] != meeting.title:
        codes.append("titel")
    return codes


def hinweise(codes: list[str], werte: Mapping[str, Any]) -> list[str]:
    """
    Die Änderungen als kurze Angaben für Vorschau und Nachricht (Issue #1227), mit den neuen Werten aus ``werte``
    (``start``, ``end``, ``location``, ``video_link``, ``title``): beim Planen die geplanten Felder, im Abonnement
    ``benachrichtigung`` die gespeicherte Sitzung.
    """
    saetze = {
        "termin": lambda: f"neuer Termin {_wann(werte['start'])}",
        "beginn": lambda: f"neuer Beginn {timezone.localtime(werte['start']):%H:%M} Uhr",
        "ende": lambda: f"neues Ende {timezone.localtime(werte['end']):%H:%M} Uhr",
        "ort": lambda: f"neuer Ort: {werte['location']}" if werte["location"] else "ohne Ortsangabe",
        "videolink": lambda: f"neuer Videolink: {werte['video_link']}" if werte["video_link"] else "ohne Videolink",
        "titel": lambda: f"neuer Titel: {werte['title']}",
    }
    return [saetze[code]() for code in codes if code in saetze and (code != "ende" or werte.get("end") is not None)]


def hinweise_der_sitzung(meeting: FactionMeeting, codes: list[str]) -> list[str]:
    """:func:`hinweise` mit den gespeicherten Angaben der Sitzung."""
    return hinweise(
        codes,
        {
            "start": meeting.start,
            "end": meeting.end,
            "location": meeting.location,
            "video_link": meeting.video_link,
            "title": meeting.title,
        },
    )


def wann(zeitpunkt: datetime) -> str:
    """„Mo 10.11.2026, 18:00 Uhr“ in der Ortszeit der Installation (bisheriger Termin in der Nachricht)."""
    return _wann(zeitpunkt)


def plan(
    schedule: FactionMeetingSchedule, werte: Werte, now: datetime | None = None, *, eingeladene: bool = False
) -> Plan:
    """
    Was die Änderung mit den kommenden Terminen macht (ohne zu schreiben). ``eingeladene``: auch Sitzungen ändern, zu
    denen schon eingeladen wurde (Issue #1227).
    """
    from .models import FactionMeeting

    now = now or timezone.now()
    reihe_felder = {name: getattr(werte, name) for name in FELDER if getattr(schedule, name) != getattr(werte, name)}
    rhythmus = "recurrence" in reihe_felder or "weekday" in reihe_felder
    ergebnis = Plan(reihe_felder=reihe_felder, rhythmus_geaendert=rhythmus, mit_eingeladenen=eingeladene)

    neu = copy.copy(schedule)
    for name in FELDER:
        setattr(neu, name, getattr(werte, name))

    kuenftig = FactionMeeting.objects.filter(schedule=schedule, start__gt=now)
    offen_q = Q(invitation_sent=False, invitation_claimed_at__isnull=True, status__in=["draft", "planned", "cancelled"])
    if eingeladene:
        # Eingeladen und noch nicht begonnen; laufende, abgeschlossene und abgesagte bleiben außen vor
        offen_q |= Q(invitation_sent=True, invitation_sent_at__isnull=False, status__in=["draft", "planned", "invited"])
        # Versand beansprucht, aber nicht abgeschlossen: Die Einladung geht gerade mit dem bisherigen Stand hinaus
        ergebnis.versand_laeuft = list(
            kuenftig.filter(
                invitation_sent=True,
                invitation_sent_at__isnull=True,
                invitation_claimed_at__isnull=False,
                status__in=["draft", "planned"],
            ).order_by("start")
        )
    kandidaten = list(kuenftig.filter(offen_q, scheduled_date__isnull=False).order_by("scheduled_date"))
    betroffen: list[FactionMeeting] = []
    art: dict[Any, str] = {}
    for meeting in kandidaten:
        einordnung = _art(meeting, schedule)
        if einordnung is not None:
            betroffen.append(meeting)
            art[meeting.pk] = einordnung
    ergebnis.eingeladen = (
        kuenftig.exclude(pk__in=[m.pk for m in [*betroffen, *ergebnis.versand_laeuft]])
        .exclude(status="cancelled")
        .count()
    )

    if not reihe_felder:
        return ergebnis

    heute = timezone.localtime(now, timezone.get_default_timezone()).date()
    ende = heute + timedelta(days=generation._horizon_days())
    belegt = set(
        kuenftig.exclude(pk__in=[m.pk for m in betroffen])
        .filter(scheduled_date__isnull=False)
        .values_list("scheduled_date", flat=True)
    )
    ausnahmen = list(schedule.exceptions.all())
    geloescht = generation.deleted_occurrence_dates(ausnahmen)
    # Tage betroffener Termine zählen mit, auch wenn der neue Beginn heute schon vorbei wäre (sie bleiben dann)
    eigene = {m.scheduled_date for m in betroffen}
    erzeugung = cast(Any, generation)
    tage = [
        tag
        for tag in erzeugung.occurrence_dates(neu, heute, ende)
        if tag not in belegt and tag not in geloescht and (tag in eigene or erzeugung._occurrence_start(neu, tag) > now)
    ]
    frei = set(tage)
    ausfall: dict[Any, bool] = {}
    regeln: list[Any] | None = None

    def ohne_ausfall(tag: Any) -> bool:
        """Liegt auf dem Tag weder Pause noch Ausfallregel? Eingeladene Sitzungen sagt Work nie selbst ab."""
        nonlocal regeln
        if regeln is None:
            regeln = list(schedule.suspension_rules.filter(is_active=True).select_related("ris_organization"))
        if tag not in ausfall:
            ausfall[tag] = bool(generation.evaluate_cancellation(neu, tag, exceptions=ausnahmen, rules=regeln))
        return not ausfall[tag]

    schritte: list[Schritt] = []
    offen: list[FactionMeeting] = []
    for meeting in betroffen:
        if meeting.scheduled_date in frei:
            frei.discard(meeting.scheduled_date)
            schritt = Schritt(meeting, meeting.scheduled_date)
            (ergebnis.wieder if art[meeting.pk] == "rhythmus" else schritte).append(schritt)
        else:
            offen.append(meeting)
    # Termine mit Inhalten (auch eingeladene) auf den nächstgelegenen freien Tag (bei Gleichstand den späteren), sonst
    # bleiben sie; eingeladene nur auf einen Tag ohne Pause oder Ausfallregel
    for meeting in [m for m in offen if art[m.pk] in ("eingeladen", "inhalt")]:
        moeglich = frei if art[meeting.pk] == "inhalt" else {tag for tag in frei if ohne_ausfall(tag)}
        if not moeglich:
            ergebnis.bleiben.append(meeting)
            continue
        ziel = _naechster_tag(moeglich, meeting.scheduled_date)
        frei.discard(ziel)
        schritte.append(Schritt(meeting, ziel))
    # Unveränderte Termine der Reihe nach auf die übrigen Tage (Nummern bleiben in Folge); ohne Tag: absagen, nie löschen
    for meeting in [m for m in offen if art[m.pk] == "leer"]:
        if frei:
            ziel = min(frei)
            frei.discard(ziel)
            schritte.append(Schritt(meeting, ziel))
        else:
            ergebnis.abgesagt.append(meeting)
    # Nie berührte „Entfällt“-Platzhalter ohne Tag verschwinden; von einem Rhythmuswechsel abgesagte bleiben abgesagt
    ergebnis.entfernt = [m for m in offen if art[m.pk] == "platzhalter"]

    for schritt in [*schritte, *ergebnis.wieder]:
        schritt.felder = _felder(schritt.meeting, schedule, neu, schritt.datum, now)
    for schritt in schritte:
        if art[schritt.meeting.pk] == "eingeladen":
            if schritt.verschoben or schritt.felder:
                schritt.vorher = _wann(schritt.meeting.start)
                schritt.vorher_beginn = schritt.meeting.start
                schritt.aenderungen = _aenderungen(schritt)
                schritt.hinweise = hinweise(schritt.aenderungen, schritt.felder)
                schritt.termin_geaendert = schritt.verschoben or "start" in schritt.felder
                ergebnis.informiert.append(schritt)
        elif schritt.verschoben:
            (ergebnis.verschoben if art[schritt.meeting.pk] == "inhalt" else ergebnis.angepasst).append(schritt)
        elif schritt.felder:
            ergebnis.angepasst.append(schritt)
    # Nur nach einem Rhythmuswechsel beginnt die Reihe von vorn; sonst bleibt der Wasserstand (gelöschte Termine)
    if rhythmus and schedule.is_active:
        ergebnis.neu = len(frei)
    return ergebnis


def _speichern(meeting: FactionMeeting, felder: dict[str, Any], extra: dict[str, Any]) -> None:
    """Felder setzen und speichern; ein unbearbeiteter Genehmigungs-TOP bekommt den Titel zum neuen Datum."""
    beschriften = cast(Any, generation).approval_item_unchanged(meeting)
    for name, wert in {**felder, **extra}.items():
        setattr(meeting, name, wert)
    meeting.save(update_fields=sorted({*felder, *extra, "updated_at"}))
    if beschriften and ("start" in felder or "title" in felder):
        meeting.create_approval_agenda_item()


def apply(schedule: FactionMeetingSchedule, werte: Werte, membership: Any = None, *, eingeladene: bool = False) -> Plan:
    """
    Änderung übernehmen: Reihe speichern, Termine nach :func:`plan` anpassen, verschieben, absagen oder wieder
    ansetzen, danach fehlende Tage anlegen und die Nummern ordnen. Gelöscht werden nur nie berührte
    „Entfällt“-Platzhalter. Unter der Sperre der Reihe und mit gesperrten Terminen: Was gerade eingeladen wird, ist nach
    der Sperre nicht mehr betroffen.

    ``eingeladene`` (Issue #1227): Eingeladene Sitzungen ändern sich mit; nach dem Speichern erfahren die Eingeladenen
    je Sitzung, was sich geändert hat. Läuft für eine Sitzung der Reihe gerade der Einladungsversand, übernimmt Work
    nichts (:data:`VERSAND_LAEUFT`).
    """
    from django.core.cache import cache

    from . import audit, deletion
    from .models import FactionMeeting

    key = generation._schedule_lock_key(schedule.pk)
    if not cache.add(key, "1", timeout=generation._SCHEDULE_LOCK_TIMEOUT):
        raise ReiheError(GESPERRT)
    # Mit WORK_NOTIFICATION_SUBSCRIPTION=aktiv informiert das Abonnement benachrichtigung (Issue #529)
    im_abonnement = ereignisse.aktiv()
    try:
        with transaction.atomic():
            schedule.refresh_from_db()
            # Künftige Termine sperren; plan() liest danach den gesperrten, aktuellen Stand (Einladung, Status)
            list(
                FactionMeeting.objects.select_for_update()
                .filter(schedule=schedule, start__gt=timezone.now())
                .values_list("pk", flat=True)
            )
            ergebnis = plan(schedule, werte, eingeladene=eingeladene)
            if not ergebnis.reihe_felder:
                return ergebnis
            if ergebnis.sperre:
                raise ReiheError(ergebnis.sperre)
            for meeting in ergebnis.entfernt:
                deletion._delete_with_audit(meeting, deletion.impact_of(meeting))
            schritte = ergebnis.informiert + ergebnis.angepasst + ergebnis.verschoben
            # Erst alle wandernden Termine vom alten Tag lösen (eindeutig je Reihe und Tag), dann neu setzen
            wandernd = [s.meeting.pk for s in schritte if s.verschoben]
            if wandernd:
                FactionMeeting.objects.filter(pk__in=wandernd).update(scheduled_date=None)
            for name, wert in ergebnis.reihe_felder.items():
                setattr(schedule, name, wert)
            update_fields = list(ergebnis.reihe_felder)
            if ergebnis.rhythmus_geaendert:
                schedule.generated_until = None
                update_fields.append("generated_until")
            schedule.save(update_fields=update_fields)
            ausnahmen = list(schedule.exceptions.all())
            regeln = list(schedule.suspension_rules.filter(is_active=True).select_related("ris_organization"))

            def grund(tag: Any) -> str:
                return (generation.evaluate_cancellation(schedule, tag, exceptions=ausnahmen, rules=regeln) or "")[:300]

            for schritt in schritte:
                extra: dict[str, Any] = {}
                if schritt.verschoben:
                    extra["scheduled_date"] = schritt.datum
                    # Eingeladene Sitzungen sagt Work nie selbst ab (plan() wählt für sie nur Tage ohne Ausfall)
                    absagbar = schritt.meeting.status in ("draft", "planned") and not _eingeladen(schritt.meeting)
                    if absagbar and grund(schritt.datum):
                        extra.update(status="cancelled", cancellation_reason=grund(schritt.datum))
                _speichern(schritt.meeting, schritt.felder, extra)
            # Kalender erkennen die Änderung eingeladener Sitzungen an der höheren ICS-SEQUENCE (Abo und nächste Mail)
            if ergebnis.informiert:
                FactionMeeting.objects.filter(pk__in=[s.meeting.pk for s in ergebnis.informiert]).update(
                    invitation_sequence=F("invitation_sequence") + 1
                )
            # Mit ``aktiv`` das Ereignis je eingeladener Sitzung in derselben Transaktion; sonst informiert der
            # bisherige Weg nach dem Speichern (im Schatten danach das Ereignis, :func:`_informieren`)
            if im_abonnement:
                for s in ergebnis.informiert:
                    if s.hinweise:
                        ereignisse.verlegt(
                            s.meeting,
                            schedule=schedule,
                            vorher=cast(datetime, s.vorher_beginn),
                            aenderungen=s.aenderungen,
                            termin_geaendert=s.termin_geaendert,
                            actor=membership,
                        )
            for schritt in ergebnis.wieder:
                ausfall = grund(schritt.datum)
                extra = (
                    {"cancellation_reason": ausfall} if ausfall else {"status": "planned", "cancellation_reason": ""}
                )
                _speichern(schritt.meeting, schritt.felder, extra)
            for meeting in ergebnis.abgesagt:
                meeting.status = "cancelled"
                meeting.cancellation_reason = RHYTHMUS_GRUND
                meeting.save(update_fields=["status", "cancellation_reason", "updated_at"])
            audit.log_event(
                "schedule_changed",
                schedule,
                membership=membership,
                changes={
                    "Eingeladene Sitzungen geändert (Eingeladene informiert)": {
                        "alt": 0,
                        "neu": len(ergebnis.informiert),
                    },
                    "Termine angepasst": {"alt": 0, "neu": len(ergebnis.angepasst)},
                    "Termine mit Inhalten verschoben": {"alt": 0, "neu": len(ergebnis.verschoben)},
                    "Termine wieder angesetzt": {"alt": 0, "neu": len(ergebnis.wieder)},
                    "Termine abgesagt (Rhythmuswechsel)": {"alt": 0, "neu": len(ergebnis.abgesagt)},
                    "Leere Entfällt-Einträge entfernt": {"alt": 0, "neu": len(ergebnis.entfernt)},
                    "Termine neu angelegt": {"alt": 0, "neu": ergebnis.neu},
                },
            )
    finally:
        cache.delete(key)
    organization = schedule.organization
    nachrichten = [] if im_abonnement else [Nachricht.aus(s) for s in ergebnis.informiert]

    def danach() -> None:
        generation.generate_meetings_now(schedule)
        cast(Any, generation).renumber_upcoming(organization)

    if nachrichten:
        # Erst nach dem Speichern und unabhängig vom Anlegen der Termine: Die Nachricht nennt nur gespeicherte Werte
        transaction.on_commit(lambda: _informieren(schedule, nachrichten, membership), robust=True)
    transaction.on_commit(danach)
    return ergebnis


@dataclass(frozen=True)
class Nachricht:
    """Was :func:`_informieren` nach dem Speichern über eine geänderte, eingeladene Sitzung braucht."""

    pk: Any
    vorher: str
    hinweise: list[str]
    termin_geaendert: bool
    aenderungen: list[str]
    vorher_beginn: datetime | None

    @classmethod
    def aus(cls, schritt: Schritt) -> Nachricht:
        return cls(
            schritt.meeting.pk,
            schritt.vorher,
            schritt.hinweise,
            schritt.termin_geaendert,
            schritt.aenderungen,
            schritt.vorher_beginn,
        )


def _informieren(schedule: FactionMeetingSchedule, nachrichten: list[Nachricht], actor: Any) -> None:
    """Eingeladene je geänderter Sitzung informieren (Issue #1227); nach dem Speichern, eine Sitzung hält keine auf.

    Im Schatten (Issue #529) entsteht danach je Sitzung das Ereignis ``work.factionmeeting.rescheduled`` mit dem
    Zeitpunkt vor der Nachricht; mit ``aus`` schreibt der Aufruf nichts.
    """
    from .invitations import notify_invitees_of_change
    from .models import FactionMeeting

    sitzungen = FactionMeeting.objects.select_related("organization").in_bulk([n.pk for n in nachrichten])
    for nachricht in nachrichten:
        meeting = sitzungen.get(nachricht.pk)
        if meeting is None:
            continue
        zuvor = timezone.now()
        try:
            notify_invitees_of_change(
                meeting,
                schedule.name,
                nachricht.vorher,
                nachricht.hinweise,
                date_changed=nachricht.termin_geaendert,
                actor=actor,
            )
        except Exception:
            logger.exception("Eingeladene nicht informiert (meeting=%s)", nachricht.pk)
        if nachricht.hinweise and nachricht.vorher_beginn is not None:
            ereignisse.verlegt(
                meeting,
                schedule=schedule,
                vorher=nachricht.vorher_beginn,
                aenderungen=nachricht.aenderungen,
                termin_geaendert=nachricht.termin_geaendert,
                actor=actor,
                occurred_at=zuvor,
            )
