# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lesezugriffe auf die Live-Übertragungen (Issue #915).

- ``live_stand(meeting_id)``: alles für die öffentliche Live-Seite in Insight (Sitzung, Status, Player, jetzt
  laufender TOP, wer am Wort ist, Verlauf). ``None``, wenn es für kein Gremium der Sitzung eine Quelle gibt.
- ``live_verweis(meeting)``: Verweis der Sitzungsseiten von Insight und Work auf die Live-Seite (Issue #951), nur mit
  Quelle und Übertragung bzw. aktiver Quelle, ohne Verlauf und Wortmeldungen zu laden.
  Ohne Übertragungsdatensatz gilt eine Sitzung als ``geplant``, länger als ``NICHT_UEBERTRAGEN_NACH`` nach ihrem
  Beginn als ``nicht_uebertragen`` (die Seite fragt dann nicht mehr nach). Nach dem Ende fragt sie weiter nach,
  solange die Übertragung nach einer langen Pause wieder anlaufen kann (``LiveStand.nachfragen``).
- ``wortmeldung(speech_id)``: Angaben einer Wortmeldung für Abonnenten von ``ris.broadcast.speaker_changed``
  (z. B. die Fraktionszuordnung, Issue #916): Person, Kommune, gelesene Fraktion bzw. Funktion, Zuordnung und Zahl
  gleicher Lesungen.
- ``wortmeldungen_mit_fraktion(...)``: Kennungen vorhandener Wortmeldungen mit Person und gelesener Fraktion, in
  zeitlicher Folge (Fraktionen nachträglich ableiten, etwa für eingespielte Protokolle).

Personenseiten werden nur bei eindeutiger Zuordnung verlinkt; sonst steht nur der gelesene Name da. Wortmeldungen
einer als gelöscht markierten Person (in der Quelle gelöscht oder zurückgenommen) erscheinen nicht (``_sichtbar``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from hub.ris.selectors import consultation_agenda_item_in_source
from insight_core.models import OParlConsultation, OParlMeeting

from .anbieter import anbieter
from .models import Broadcast, BroadcastSection, BroadcastSource, BroadcastSpeech, BroadcastStatus, SpeechAssignment
from .services import NICHT_UEBERTRAGEN_NACH, WIEDERAUFNAHME
from .zuordnung import gremiumsmitglieder, sitzungstag


@dataclass(frozen=True)
class WortmeldungStand:
    name: str
    fraktion: str
    funktion: str
    person_id: uuid.UUID | None
    begonnen_am: datetime


@dataclass(frozen=True)
class AbschnittStand:
    nummer: str
    titel: str
    agenda_item_id: uuid.UUID | None
    paper_id: uuid.UUID | None
    begonnen_am: datetime
    beendet_am: datetime | None
    wortmeldungen: list[WortmeldungStand] = field(default_factory=list)


@dataclass(frozen=True)
class LiveStand:
    meeting: OParlMeeting
    gremium: str
    status: str
    begonnen_am: datetime | None
    beendet_am: datetime | None
    einbettung_url: str | None
    seiten_url: str
    anbieter_name: str
    jetzt_abschnitt: AbschnittStand | None
    am_wort: WortmeldungStand | None
    verlauf: list[AbschnittStand]
    #: Wortmeldungen vor dem ersten erkannten TOP
    ohne_abschnitt: list[WortmeldungStand]
    #: Anzeigename der Körperschaft (Link „Offizielle Übertragung“)
    koerperschaft: str = ""

    @property
    def laeuft(self) -> bool:
        return self.status == BroadcastStatus.LIVE

    @property
    def nachfragen(self) -> bool:
        """Kann sich der Status noch ändern? Nach dem Ende nur, solange die Übertragung wieder anlaufen kann."""
        if self.status == BroadcastStatus.NICHT_UEBERTRAGEN:
            return False
        if self.status == BroadcastStatus.BEENDET and self.beendet_am is not None:
            return timezone.now() - self.beendet_am <= WIEDERAUFNAHME
        return True


def quelle_fuer_sitzung(meeting: OParlMeeting) -> BroadcastSource | None:
    """Quelle eines Gremiums der Sitzung in derselben Kommune (aktive zuerst)."""
    return (
        BroadcastSource.objects.filter(body_id=meeting.body_id, organization__in=meeting.organizations.all())
        .select_related("organization")
        .order_by("-active", "created_at")
        .first()
    )


def _sichtbar(speech: BroadcastSpeech) -> bool:
    """
    Darf die Wortmeldung auf der Live-Seite erscheinen? Nicht, wenn ihre Person als gelöscht markiert ist (in der
    Quelle gelöscht oder zurückgenommen): Name, Fraktion und Funktion sind Kopien als Freitext und nennten die Person
    sonst bis zum endgültigen Löschen (``purge_deleted``) weiter. Dieselbe Regel wie für Personen im ganzen
    Bürgerportal (``insight_core.services.personen_sichtbarkeit``). Wortmeldungen ohne Verweis auf eine Person
    erreicht die Prüfung nicht; ``purge_deleted`` nennt sie zum Prüfen von Hand.
    """
    person = speech.person
    return person is None or not person.deleted


def _wortmeldung(speech: BroadcastSpeech) -> WortmeldungStand:
    eindeutig = speech.assignment == SpeechAssignment.EINDEUTIG and speech.person_id is not None
    return WortmeldungStand(
        name=speech.name_read,
        fraktion=speech.faction_read,
        funktion=speech.function_read,
        person_id=speech.person_id if eindeutig else None,
        begonnen_am=speech.started_at,
    )


def _vorlagen(abschnitte: list[BroadcastSection]) -> dict[uuid.UUID, uuid.UUID]:
    """Vorlage je Tagesordnungspunkt (erste nicht zurückgenommene Beratung)."""
    externe = {a.agenda_item.external_id: a.agenda_item.pk for a in abschnitte if a.agenda_item is not None}
    if not externe:
        return {}
    ergebnis: dict[uuid.UUID, uuid.UUID] = {}
    for extern, paper_id in (
        OParlConsultation.objects.filter(
            agenda_item_external_id__in=list(externe), deleted=False, paper__isnull=False, paper__deleted=False
        )
        .filter(consultation_agenda_item_in_source())
        .order_by("agenda_item_external_id", "created_at")
        .values_list("agenda_item_external_id", "paper_id")
    ):
        if extern and paper_id:
            ergebnis.setdefault(externe[extern], paper_id)
    return ergebnis


def _abschnitt(
    abschnitt: BroadcastSection, vorlagen: dict[uuid.UUID, uuid.UUID], sprecher: list[BroadcastSpeech]
) -> AbschnittStand:
    punkt = abschnitt.agenda_item
    if punkt is not None and punkt.deleted:
        # Zurückgenommen oder in der Quelle gelöscht: Der Abschnitt bleibt im Verlauf, aber ohne Titel (auch nicht
        # den aus dem Bild gelesenen), ohne Verweis auf den Punkt und ohne Vorlage
        punkt, titel = None, ""
    else:
        titel = (punkt.name if punkt is not None and punkt.name else "") or abschnitt.title_read
    return AbschnittStand(
        nummer=abschnitt.number,
        titel=titel,
        agenda_item_id=punkt.pk if punkt is not None else None,
        paper_id=vorlagen.get(punkt.pk) if punkt is not None else None,
        begonnen_am=abschnitt.started_at,
        beendet_am=abschnitt.ended_at,
        wortmeldungen=[_wortmeldung(s) for s in sprecher],
    )


@dataclass(frozen=True)
class LiveVerweis:
    """
    Verweis einer Sitzungsseite auf die Live-Seite: Adresse und Status der Übertragung, dazu der Tagesordnungspunkt, der
    gerade beraten wird (nur während der Übertragung und nur, wenn der erkannte Abschnitt einem Punkt zugeordnet ist).
    Ob der Punkt öffentlich und sichtbar ist, prüft der Aufrufer gegen seine Tagesordnung.
    """

    url: str
    status: str
    top_id: uuid.UUID | None = None

    @property
    def laeuft(self) -> bool:
        return self.status == BroadcastStatus.LIVE


def live_verweis(meeting: OParlMeeting) -> LiveVerweis | None:
    """
    Verweis auf die Live-Seite der Sitzung (Issue #951), wenn es sie gibt (dieselben Bedingungen wie ``live_stand``
    und die Seite selbst) und die Sitzung übertragen wird, wurde oder werden kann. ``None``:

    - ohne Quelle, bei unbekanntem Anbieter und ohne Bürgerportal (``MODUL_PORTAL=aus``: keine Live-Seite);
    - für gelöschte oder zurückgenommene Sitzungen und für Sitzungen, die nicht übertragen wurden;
    - ohne Übertragung, solange keine kommen kann: Quelle ruht, Schalter ``LIVE_UEBERTRAGUNG_AKTIV`` aus, Sitzung
      abgesagt oder ohne Beginn (der Zeitplan fragt sie nie ab);
    - bei „geplant“ oder „läuft“, wenn niemand den Stand mehr fortschreibt (Quelle ruht, Schalter aus) bzw. die Sitzung
      abgesagt ist: Ein veralteter Stand soll nicht als laufende Übertragung werben.
    """
    if meeting.deleted or meeting.withdrawn_by_publisher:
        return None
    quelle = quelle_fuer_sitzung(meeting)
    if quelle is None:
        return None
    try:
        anbieter(quelle.provider)
    except KeyError:
        return None
    abgefragt = quelle.active and getattr(settings, "LIVE_UEBERTRAGUNG_AKTIV", False)
    zeile = (
        Broadcast.objects.filter(source=quelle, meeting=meeting)
        .values_list("status", "current_section__agenda_item_id")
        .first()
    )
    status, top_id = zeile if zeile is not None else (None, None)
    if status is None:
        if not abgefragt or meeting.cancelled or meeting.start is None:
            return None
        status = _ohne_uebertragung(meeting)
    elif status in (BroadcastStatus.GEPLANT, BroadcastStatus.LIVE) and (not abgefragt or meeting.cancelled):
        return None
    if status == BroadcastStatus.NICHT_UEBERTRAGEN:
        return None
    try:
        url = reverse("insight_core:insight:meeting_live", kwargs={"pk": meeting.pk})
    except NoReverseMatch:
        return None
    return LiveVerweis(url=url, status=status, top_id=top_id if status == BroadcastStatus.LIVE else None)


def _ohne_uebertragung(meeting: OParlMeeting) -> str:
    """Status einer Sitzung, für die es (noch) keine Übertragung gibt."""
    if meeting.start is not None and timezone.now() - meeting.start > NICHT_UEBERTRAGEN_NACH:
        return BroadcastStatus.NICHT_UEBERTRAGEN
    return BroadcastStatus.GEPLANT


def live_stand(meeting_id: uuid.UUID) -> LiveStand | None:
    """Stand der Live-Seite einer Sitzung (siehe Moduldokumentation)."""
    meeting = (
        OParlMeeting.objects.filter(pk=meeting_id, deleted=False)
        .select_related("body")
        .prefetch_related("organizations")
        .first()
    )
    if meeting is None:
        return None
    quelle = quelle_fuer_sitzung(meeting)
    if quelle is None:
        return None
    broadcast = (
        Broadcast.objects.filter(source=quelle, meeting=meeting)
        .select_related("current_section", "current_speech", "current_speech__person")
        .first()
    )
    if broadcast is None and not (quelle.active and getattr(settings, "LIVE_UEBERTRAGUNG_AKTIV", False)):
        return None
    try:
        adapter = anbieter(quelle.provider)
    except KeyError:
        return None

    verlauf: list[AbschnittStand] = []
    ohne_abschnitt: list[WortmeldungStand] = []
    jetzt_abschnitt: AbschnittStand | None = None
    am_wort: WortmeldungStand | None = None
    if broadcast is not None:
        abschnitte = list(broadcast.sections.select_related("agenda_item").order_by("started_at"))
        sprecher = [s for s in broadcast.speeches.select_related("person").order_by("started_at") if _sichtbar(s)]
        vorlagen = _vorlagen(abschnitte)
        je_abschnitt: dict[uuid.UUID | None, list[BroadcastSpeech]] = {}
        for s in sprecher:
            je_abschnitt.setdefault(s.section_id, []).append(s)
        verlauf = [_abschnitt(a, vorlagen, je_abschnitt.get(a.pk, [])) for a in abschnitte]
        ohne_abschnitt = [_wortmeldung(s) for s in je_abschnitt.get(None, [])]
        if broadcast.status == BroadcastStatus.LIVE:
            if broadcast.current_section_id is not None:
                jetzt_abschnitt = next(
                    (v for a, v in zip(abschnitte, verlauf, strict=True) if a.pk == broadcast.current_section_id),
                    None,
                )
            if broadcast.current_speech is not None and _sichtbar(broadcast.current_speech):
                am_wort = _wortmeldung(broadcast.current_speech)

    return LiveStand(
        meeting=meeting,
        gremium=quelle.organization.name or "",
        status=broadcast.status if broadcast is not None else _ohne_uebertragung(meeting),
        begonnen_am=broadcast.started_at if broadcast is not None else None,
        beendet_am=broadcast.ended_at if broadcast is not None else None,
        einbettung_url=adapter.einbettung_url(quelle.identifier),
        seiten_url=quelle.page_url,
        anbieter_name=adapter.name,
        jetzt_abschnitt=jetzt_abschnitt,
        am_wort=am_wort,
        verlauf=list(reversed(verlauf)),
        ohne_abschnitt=ohne_abschnitt,
        koerperschaft=meeting.body.get_display_name() if meeting.body is not None else "",
    )


@dataclass(frozen=True)
class WortmeldungDaten:
    """Angaben einer Wortmeldung für Abonnenten (keine Bilddaten, keine Redezeit)."""

    speech_id: uuid.UUID
    broadcast_id: uuid.UUID
    meeting_id: uuid.UUID
    body_id: uuid.UUID
    organization_id: uuid.UUID
    person_id: uuid.UUID | None
    fraktion_gelesen: str
    funktion_gelesen: str
    zuordnung: str
    lesungen: int
    begonnen_am: datetime
    #: Die Person gehört dem Gremium der Übertragung am Sitzungstag an (nicht nur namensgleich in der Kommune)
    mitglied_am_sitzungstag: bool = False

    @property
    def eindeutig(self) -> bool:
        """
        Bedingung für eine Fraktionszuordnung ohne Bestätigung von Hand: Person eindeutig zugeordnet, mehrfach
        gleich gelesen und am Sitzungstag Mitglied des Gremiums.

        Die Mitgliedschaft ist der Beleg außerhalb des Bildes: Die Namenssuche ordnet auch eine einzige
        namensgleiche Person der Kommune eindeutig zu, die dem Gremium gar nicht angehört. Deren gelesene Fraktion
        wartet als Vorschlag.
        """
        return (
            self.zuordnung == SpeechAssignment.EINDEUTIG
            and self.person_id is not None
            and self.lesungen >= 2
            and self.mitglied_am_sitzungstag
        )


def wortmeldung(speech_id: uuid.UUID | str) -> WortmeldungDaten | None:
    """Angaben einer Wortmeldung (für Abonnenten von ``ris.broadcast.speaker_changed``)."""
    speech = (
        BroadcastSpeech.objects.filter(pk=speech_id).select_related("broadcast__source", "broadcast__meeting").first()
    )
    if speech is None:
        return None
    quelle = speech.broadcast.source
    mitglied = False
    if speech.person_id is not None:
        # Stichtag wie bei der Namenssuche (``zuordnung.person_zuordnen``): der Sitzungstag in Ortszeit
        stichtag = sitzungstag(speech.broadcast.meeting.start or speech.started_at)
        mitglied = any(p.pk == speech.person_id for p in gremiumsmitglieder(quelle.organization_id, stichtag))
    return WortmeldungDaten(
        speech_id=speech.pk,
        broadcast_id=speech.broadcast_id,
        meeting_id=speech.broadcast.meeting_id,
        body_id=quelle.body_id,
        organization_id=quelle.organization_id,
        person_id=speech.person_id,
        fraktion_gelesen=speech.faction_read,
        funktion_gelesen=speech.function_read,
        zuordnung=speech.assignment,
        lesungen=speech.readings,
        begonnen_am=speech.started_at,
        mitglied_am_sitzungstag=mitglied,
    )


def wortmeldungen_mit_fraktion(
    *, meeting_id: uuid.UUID | None = None, body_id: uuid.UUID | None = None
) -> list[uuid.UUID]:
    """Kennungen der Wortmeldungen mit Person und gelesener Fraktion (ohne Funktion), älteste zuerst."""
    wortmeldungen = (
        BroadcastSpeech.objects.filter(person__isnull=False).exclude(faction_read="").filter(function_read="")
    )
    if meeting_id is not None:
        wortmeldungen = wortmeldungen.filter(broadcast__meeting_id=meeting_id)
    if body_id is not None:
        wortmeldungen = wortmeldungen.filter(broadcast__source__body_id=body_id)
    return list(wortmeldungen.order_by("started_at", "id").values_list("id", flat=True))
