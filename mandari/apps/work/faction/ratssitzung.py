# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen in die Tagesordnung importieren (Issue #1819; vorher „Aus Ratssitzung übernehmen“, Issue #1071).

Eine Fraktionssitzung bereitet meist Sitzungen des Rats und der Ausschüsse vor. Wer die Tagesordnung verwaltet, holt
deren Vorlagen als Fraktions-TOPs herein, mit Bezug zur Vorlage (``related_papers``) und, sobald die Vorlage auf einer
Tagesordnung steht, zum Ratspunkt (``related_agenda_item``).

Ablauf:

1. **Suchen und filtern** (``angebot``): Suchfeld über Titel und Vorlagennummer, dazu zwei Wege ohne Auswahlliste –
   eine anstehende Sitzung (ihre Punkte in der Reihenfolge der Tagesordnung) oder ein Gremium (seine Vorlagen, auch
   solche, deren Beratung noch keine Sitzung nennt). Schon importierte stehen angehakt und gesperrt da; ein Ratspunkt,
   dessen Vorlage schon ohne Punkt importiert ist, bleibt wählbar und ergänzt dann den Bezug des vorhandenen TOPs.
2. **Wählen**: je Vorlage der Teil der Tagesordnung (öffentlich oder nichtöffentlich) und „Änderungsantrag
   vorbereiten“ (zu der Vorlage der Zeile, auch wenn der Punkt mehrere hat). Die Auswahl hält die Oberfläche über
   Suchen und Filter hinweg fest.
3. **Importieren** (``importieren``, Befehl ``work.factionmeeting.import_ris_items``): TOPs anlegen; mit
   „Änderungsantrag vorbereiten“ zusätzlich ein Entwurf „Änderungsantrag zu …“ (Bezugsvorlage gesetzt, am TOP
   verknüpft, privat) und die Aufgabe, ihn bis vor der Fraktionssitzung auszuarbeiten.

Grenzen:

- Mandantentrennung: nur Sitzungen, Punkte und Vorlagen der Kommunen, mit denen die Organisation verknüpft ist.
- Nichtöffentliche Punkte des RIS sehen und importieren nur Vereidigte; sie werden nichtöffentliche TOPs. Den
  nichtöffentlichen Teil wählen nur Vereidigte und nur in Sitzungsarten, die ihn haben (Issue #1240).
- Keine Dubletten: Ein Ratspunkt oder eine Vorlage, die schon als TOP dieser Sitzung steht (auch als offener
  Vorschlag eines Mitglieds), wird nicht noch einmal angelegt, auch nicht bei gleichzeitigem Klick (Sperre der
  Sitzung). Ein offener Vorschlag aus dem RIS (Issue #1826) bleibt wählbar und wird beim Import zum TOP. Kommt eine
  Vorlage, die ohne Sitzung importiert wurde, später mit ihrem Ratspunkt, bekommt der vorhandene TOP den Bezug –
  außer ein nichtöffentlicher Ratspunkt träfe auf einen öffentlichen TOP: Dann entsteht ein nichtöffentlicher TOP.

Lesen über die RIS-Lesefassade (:mod:`hub.ris.selectors`, :mod:`hub.ris.recherche`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final, cast

from django.db import transaction
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.formats import date_format

from . import agenda
from .visibility import can_view_internal

if TYPE_CHECKING:
    from apps.tenants.models import Membership
    from apps.work.motions.models import Motion
    from apps.work.tasks.models import Task

    from .models import FactionAgendaItem, FactionMeeting

#: Wie viele anstehende Sitzungen die Auswahl kennt
SITZUNGEN_HOECHSTENS = 40
#: Länge eines TOP-Titels (wie ``FactionAgendaItem.title``)
TITEL_LAENGE = 500
#: Länge eines Dokumenttitels (``Motion.title``) und eines Aufgabentitels (``Task.title``)
ANTRAG_TITEL_LAENGE = 500
AUFGABE_TITEL_LAENGE = 200
#: Treffer je Ansicht
ZEILEN_HOECHSTENS = 60

#: Ansichten der Auswahl: Punkte einer Sitzung bzw. Vorlagen der Gremien (auch ohne Sitzung)
SITZUNG: Final = "sitzung"
GREMIUM: Final = "gremium"
#: Präfixe der Auswahl: Punkt einer Ratssitzung bzw. Vorlage ohne Punkt
PUNKT: Final = "t"
VORLAGE: Final = "v"
#: Dokumenttypen der Organisation, die ein Änderungsantrag bekommt, wenn es sie gibt (Kurzname)
ANTRAG_TYPEN: Final = ("aenderungsantrag", "amendment")

KEINE_KOMMUNE: Final = "Ihre Organisation ist mit keiner Kommune verknüpft."
SITZUNG_FEHLT: Final = "Diese Ratssitzung gibt es im RIS Ihrer Kommune nicht."
NICHTS_GEWAEHLT: Final = "Wählen Sie mindestens eine Vorlage oder einen Punkt aus."
NOE_NUR_VEREIDIGTE: Final = "Den nichtöffentlichen Teil können nur vereidigte Mitglieder wählen."
NOE_AUS: Final = "Diese Sitzungsart hat keinen nichtöffentlichen Teil."
ELTERN_FEHLT: Final = "Den gewählten TOP gibt es nicht mehr. Bitte laden Sie die Seite neu."
ANTRAG_OHNE_RECHT: Final = "Änderungsanträge vorbereiten können nur Mitglieder, die Dokumente anlegen dürfen."


def _bodies(meeting: FactionMeeting) -> Any:
    from apps.work.meetings.selectors import organization_bodies

    return organization_bodies(meeting.organization)


def moeglich(meeting: FactionMeeting) -> bool:
    """Gibt es eine Kommune, aus deren RIS sich Vorlagen importieren lassen?"""
    return _bodies(meeting) is not None


# =============================================================================
# Auswahl
# =============================================================================


@dataclass
class Zeile:
    """Eine wählbare Zeile: Punkt einer Ratssitzung (``t:<id>``) oder Vorlage ohne Punkt (``v:<id>``)."""

    schluessel: str
    titel: str
    #: Nummer des Punkts in der Ratssitzung (nur in der Ansicht einer Sitzung)
    nummer: str = ""
    #: Drucksachennummer(n)
    vorlage: str = ""
    art: str = ""
    #: Wo und wann beraten: „Umweltausschuss, Mi 16.12., TOP 4“, „Umweltausschuss, Sitzung noch offen“
    wo: str = ""
    #: Nichtöffentlicher Ratspunkt: kommt nur in den nichtöffentlichen Teil
    intern: bool = False
    #: Nummer des TOPs, als der der Punkt oder die Vorlage schon importiert ist (dann nicht wählbar)
    schon_als: str = ""
    #: Nummer des TOPs, als der die Vorlage ohne diesen Ratspunkt importiert ist: Der Import ergänzt dort den Bezug
    nachtrag_zu: str = ""
    #: Es gibt eine Vorlage: „Änderungsantrag vorbereiten“ ist möglich
    mit_vorlage: bool = False
    #: Vorlage, zu der „Änderungsantrag vorbereiten“ den Entwurf anlegt (bei mehreren Vorlagen eines Punkts die erste)
    antrag_id: str = ""
    #: Vorlage in Work (neuer Tab)
    href: str = ""


@dataclass
class Abschnitt:
    titel: str
    zeilen: list[Zeile] = field(default_factory=list)


@dataclass
class Angebot:
    """Inhalt des Dialogs: Filter, Treffer in Abschnitten und die Möglichkeiten der Person."""

    ansicht: str = SITZUNG
    suche: str = ""
    #: Anstehende Sitzungen mit Tagesordnung: ``{"id", "name", "datum", "titel", "anzahl"}``
    sitzungen: list[dict[str, Any]] = field(default_factory=list)
    gewaehlt: Any = None
    #: Gremien mit anstehenden Vorlagen: ``{"id", "name", "anzahl"}``
    gremien: list[dict[str, Any]] = field(default_factory=list)
    gremium: Any = None
    stand: str = ""
    abschnitte: list[Abschnitt] = field(default_factory=list)
    #: Nichtöffentliche Punkte, die die Person nicht sehen darf (nur die Zahl)
    gesperrt: int = 0
    #: Die Sitzungsart hat keinen nichtöffentlichen Teil (Issue #1240)
    ohne_noe: bool = False
    #: Die Person darf den nichtöffentlichen Teil wählen
    teil_waehlbar: bool = False
    #: Die Person darf Dokumente anlegen: „Änderungsantrag vorbereiten“
    antrag_moeglich: bool = False
    eltern: list[Any] = field(default_factory=list)
    eltern_vorschlag: str = ""
    #: Fälligkeit der Aufgabe zu einem Änderungsantrag (``faelligkeit``)
    faellig: Any = None

    @property
    def stand_wahl(self) -> list[tuple[str, str]]:
        """Schaltflächen „Stand“ als (Wert, Text)."""
        from hub.ris import recherche

        return [
            ("", "Alle"),
            (recherche.AUF_TAGESORDNUNG, "Auf einer Tagesordnung"),
            (recherche.OHNE_TAGESORDNUNG, "Noch ohne Tagesordnung"),
        ]


@dataclass
class _Top:
    """Vorhandener TOP mit einer Vorlage: für den nachträglichen Bezug zum Ratspunkt."""

    pk: Any
    nummer: str
    hat_punkt: bool
    intern: bool


@dataclass
class _Vorhanden:
    """Was schon auf der Tagesordnung steht: Ratspunkte und Vorlagen mit der Nummer ihres TOPs."""

    punkte: dict[Any, str] = field(default_factory=dict)
    vorlagen: dict[Any, str] = field(default_factory=dict)
    #: Vorlage → erster TOP mit ihr
    top_je_vorlage: dict[Any, _Top] = field(default_factory=dict)

    def fuer_punkt(self, punkt: Any, papiere: list[Any]) -> tuple[str, _Top | None]:
        """
        Was der Import mit dem Ratspunkt täte: ``(nummer, None)``, wenn er (oder seine Vorlage mit einem anderen
        Punkt) schon als TOP ``nummer`` steht; ``("", top)``, wenn ``top`` seine Vorlage ohne Punkt trägt und den
        Bezug bekommt; sonst ``("", None)``, ein neuer TOP. Einen nichtöffentlichen Punkt bekommt nur ein
        nichtöffentlicher TOP, sonst entsteht ein neuer im nichtöffentlichen Teil.
        """
        if punkt.pk in self.punkte:
            return self.punkte[punkt.pk], None
        top = next((self.top_je_vorlage[p.pk] for p in papiere if p.pk in self.top_je_vorlage), None)
        if top is None:
            return "", None
        if top.hat_punkt:
            return top.nummer, None
        if punkt.public or top.intern:
            return "", top
        return "", None


def _vorhanden(meeting: FactionMeeting) -> _Vorhanden:
    """
    Ratspunkte und Vorlagen, die schon als TOP dieser Sitzung stehen (offene Vorschläge ohne Nummer). Offene Vorschläge
    aus dem RIS zählen nicht: Wer sie importiert, nimmt sie auf (:func:`_vorgeschlagene`).
    """
    from .models import FactionAgendaItem

    ergebnis = _Vorhanden()
    zeilen = (
        FactionAgendaItem.objects.filter(meeting=meeting)
        .exclude(proposal_status="rejected")
        .exclude(proposal_status="proposed", proposal_source=FactionAgendaItem.PROPOSAL_SOURCE_RIS)
        .order_by("order", "pk")
        .values_list("pk", "number", "related_agenda_item_id", "related_papers", "visibility", "parent__visibility")
    )
    for pk, nummer, punkt_id, paper_id, teil, teil_eltern in zeilen:
        anzeige = nummer or "Vorschlag"
        if punkt_id:
            ergebnis.punkte[punkt_id] = anzeige
        if paper_id:
            ergebnis.vorlagen.setdefault(paper_id, anzeige)
            intern = "internal" in (teil, teil_eltern)
            ergebnis.top_je_vorlage.setdefault(paper_id, _Top(pk, anzeige, bool(punkt_id), intern))
    return ergebnis


def _sitzung_name(ris: Any) -> str:
    datum = date_format(timezone.localtime(ris.start), "D d.m.Y, H:i") if ris.start else ""
    name = ris.bezeichnung()
    return f"{name}, {datum}" if datum else name


def _kurzdatum(wann: Any) -> str:
    return date_format(timezone.localtime(wann), "D d.m.") if wann else ""


def _verknuepfte_sitzung_id(meeting: FactionMeeting) -> Any:
    """Schon vorbereitete Ratssitzung: Feld der Sitzung oder die Sitzung eines verknüpften TOPs."""
    if meeting.related_meeting_id:
        return meeting.related_meeting_id
    from .models import FactionAgendaItem

    return (
        FactionAgendaItem.objects.filter(meeting=meeting, related_agenda_item__isnull=False)
        .values_list("related_agenda_item__meeting_id", flat=True)
        .first()
    )


def sitzungen(meeting: FactionMeeting) -> tuple[list[Any], Any]:
    """Anstehende Sitzungen der eigenen Kommunen (ab heute) und der Vorschlag für die Auswahl."""
    from hub.ris import selectors as ris

    bodies = _bodies(meeting)
    if bodies is None:
        return [], None
    heute = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    liste = list(ris.upcoming_meetings(bodies, since=heute)[:SITZUNGEN_HOECHSTENS])
    verknuepft = _verknuepfte_sitzung_id(meeting)
    if verknuepft and all(s.pk != verknuepft for s in liste):
        alt = ris.meeting(bodies, verknuepft)
        if alt is not None:
            liste.insert(0, alt)
    vorschlag = next((s for s in liste if s.pk == verknuepft), None)
    if vorschlag is None:
        # Die Fraktion bereitet meist die nächste Sitzung nach ihrem eigenen Termin vor
        vorschlag = next((s for s in liste if s.start and s.start >= meeting.start - timedelta(hours=1)), None)
    return liste, vorschlag or (liste[0] if liste else None)


def _vorlage_href(meeting: FactionMeeting, paper: Any) -> str:
    try:
        return reverse("work:ris_paper_detail", kwargs={"org_slug": meeting.organization.slug, "paper_id": paper.pk})
    except NoReverseMatch:  # pragma: no cover
        return ""


def angebot(
    meeting: FactionMeeting,
    membership: Membership,
    ris_meeting_id: Any = None,
    *,
    ansicht: str = "",
    gremium_id: Any = None,
    stand: str = "",
    suche: str = "",
) -> Angebot:
    """
    Auswahl für den Dialog. ``ansicht`` wählt den Weg: ``SITZUNG`` (Punkte der Sitzung ``ris_meeting_id`` oder der
    vorgeschlagenen) oder ``GREMIUM`` (Vorlagen mit anstehender Beratung, mit ``gremium_id`` die eines Gremiums, mit
    ``stand`` nur die auf bzw. ohne Tagesordnung; ``hub.ris.recherche``). ``suche`` grenzt die Punkte der Sitzung ein
    und sucht unter den Gremien in allen Vorlagen. Ohne Sitzung mit Tagesordnung gilt ``GREMIUM``.
    """
    from hub.ris import recherche
    from hub.ris import selectors as ris

    suche = " ".join(str(suche or "").split())[:200]
    ergebnis = Angebot(ohne_noe=not meeting.nichtoeffentlich_erlaubt, suche=suche)
    ergebnis.stand = stand if stand in (recherche.AUF_TAGESORDNUNG, recherche.OHNE_TAGESORDNUNG) else ""
    # Nichtöffentliche Punkte nur für Vereidigte und nur in Sitzungsarten mit nichtöffentlichem Teil (Issue #1240)
    intern = can_view_internal(membership) and meeting.nichtoeffentlich_erlaubt
    ergebnis.teil_waehlbar = intern
    ergebnis.antrag_moeglich = not getattr(membership, "is_guest", False) and bool(
        membership.has_permission("motions.create")
    )
    ergebnis.faellig = faelligkeit(meeting)
    bodies = _bodies(meeting)
    if bodies is None:
        return ergebnis

    liste, vorschlag = sitzungen(meeting)
    uebersicht = ris.agenda_overview([s.pk for s in liste])
    mit_tagesordnung = [s for s in liste if s.pk in uebersicht]
    gewaehlt = None
    if ris_meeting_id:
        gewaehlt = ris.meeting(bodies, ris_meeting_id)
    if gewaehlt is None:
        gewaehlt = vorschlag if vorschlag is not None and vorschlag.pk in uebersicht else None
    if gewaehlt is None and mit_tagesordnung:
        ab = vorschlag.start if vorschlag is not None and vorschlag.start else None
        gewaehlt = next((s for s in mit_tagesordnung if ab is None or (s.start and s.start >= ab)), None)
        gewaehlt = gewaehlt or mit_tagesordnung[0]
    sichtbar = list(mit_tagesordnung)
    if gewaehlt is not None and all(s.pk != gewaehlt.pk for s in sichtbar):
        sichtbar.insert(0, gewaehlt)
    ergebnis.sitzungen = [
        {
            "id": str(s.pk),
            "name": s.get_display_name(),
            "datum": _kurzdatum(s.start),
            "titel": _sitzung_name(s),
            "anzahl": uebersicht[s.pk].items if s.pk in uebersicht else 0,
            "aktiv": gewaehlt is not None and s.pk == gewaehlt.pk,
        }
        for s in sichtbar
    ]
    ergebnis.gremium = recherche.gremium_for_import(bodies, gremium_id)

    if gewaehlt is None or ansicht == GREMIUM or (not ansicht and (ergebnis.gremium is not None or ergebnis.stand)):
        ergebnis.ansicht = GREMIUM
    else:
        ergebnis.ansicht = SITZUNG

    vorhanden = _vorhanden(meeting)
    if ergebnis.ansicht == SITZUNG:
        ergebnis.gewaehlt = gewaehlt
        _punkte_der_sitzung(ergebnis, meeting, gewaehlt, vorhanden, intern=intern)
    else:
        aktiv = str(ergebnis.gremium.pk) if ergebnis.gremium is not None else ""
        ergebnis.gremien = [{**g, "aktiv": g["id"] == aktiv} for g in recherche.gremien_mit_vorlagen(bodies)]
        if aktiv and not any(g["aktiv"] for g in ergebnis.gremien):
            # Gewähltes Gremium ohne anstehende Vorlagen: trotzdem als gewählt zeigen
            ergebnis.gremien.insert(0, {"id": aktiv, "name": ergebnis.gremium.name or "", "anzahl": 0, "aktiv": True})
        beratungen = recherche.vorlagen_in_beratung(
            bodies, text=suche, gremium=ergebnis.gremium, stand=ergebnis.stand, limit=ZEILEN_HOECHSTENS
        )
        paare = _ohne_doppelte([(_zeile_aus_beratung(meeting, b, vorhanden, intern=intern), b) for b in beratungen])
        if suche:
            ergebnis.abschnitte = [Abschnitt("Treffer", [z for z, _ in paare])] if paare else []
        else:
            auf = [z for z, b in paare if b.auf_tagesordnung]
            ohne = [z for z, b in paare if not b.auf_tagesordnung]
            ergebnis.abschnitte = [
                a
                for a in (Abschnitt("Auf einer Tagesordnung", auf), Abschnitt("Noch ohne Tagesordnung", ohne))
                if a.zeilen
            ]

    ergebnis.eltern = list(agenda.numbered_items(meeting, "public").order_by("order"))
    beschluesse = next((e for e in ergebnis.eltern if "beschl" in (e.title or "").lower()), None)
    ergebnis.eltern_vorschlag = str(beschluesse.pk) if beschluesse else ""
    return ergebnis


def angebot_aus_formular(meeting: FactionMeeting, membership: Membership, daten: Mapping[str, Any]) -> Angebot:
    """``angebot`` aus den Feldern des Dialogs: ``ris_meeting_id``, ``ansicht``, ``gremium``, ``stand``, ``q``."""
    return angebot(
        meeting,
        membership,
        daten.get("ris_meeting_id"),
        ansicht=str(daten.get("ansicht") or ""),
        gremium_id=daten.get("gremium"),
        stand=str(daten.get("stand") or ""),
        suche=str(daten.get("q") or ""),
    )


def nur_bereich(daten: Mapping[str, Any]) -> bool:
    """Fragt der Dialog nur Filter und Treffer an (``teil=bereich``), nicht Suchfeld und Auswahl?"""
    return daten.get("teil") == "bereich"


def befehl_aus_formular(meeting: FactionMeeting, daten: Any) -> dict[str, Any]:
    """
    Inhalt des Befehls ``work.factionmeeting.import_ris_items`` aus den Feldern des Dialogs (``QueryDict``): ``punkt``
    und ``vorlage`` (gewählt), ``intern`` (nichtöffentlicher Teil), ``antrag`` (Änderungsantrag vorbereiten),
    ``ris_meeting_id`` und ``parent_id``.
    """
    inhalt: dict[str, Any] = {"meeting": str(meeting.pk), "items": [p for p in daten.getlist("punkt") if p]}
    for feld, name in (("papers", "vorlage"), ("internal", "intern"), ("amendments", "antrag")):
        werte = [w for w in daten.getlist(name) if w]
        if werte:
            inhalt[feld] = werte
    ris_meeting = str(daten.get("ris_meeting_id") or "").strip()
    if ris_meeting:
        inhalt["ris_meeting"] = ris_meeting
    eltern = str(daten.get("parent_id") or "").strip()
    if eltern:
        inhalt["parent"] = eltern
    return inhalt


def import_meldung(quittung: Mapping[str, Any]) -> str:
    """Satz nach dem Import aus der Quittung: neue TOPs, vorbereitete Änderungsanträge, nachträglich verknüpfte TOPs."""
    zahl = int(quittung.get("angelegt") or 0)
    antraege = int(quittung.get("antraege") or 0)
    verknuepft = int(quittung.get("verknuepft") or 0)
    saetze = []
    if zahl:
        saetze.append(f"{zahl} TOP{'s' if zahl != 1 else ''} in die Tagesordnung importiert.")
    if verknuepft == 1:
        saetze.append("Ein vorhandener TOP ist jetzt mit seinem Ratspunkt verknüpft.")
    elif verknuepft:
        saetze.append(f"{verknuepft} vorhandene TOPs sind jetzt mit ihrem Ratspunkt verknüpft.")
    if antraege == 1:
        saetze.append("Entwurf und Aufgabe für einen Änderungsantrag sind angelegt.")
    elif antraege:
        saetze.append(f"Entwürfe und Aufgaben für {antraege} Änderungsanträge sind angelegt.")
    return " ".join(saetze) or "Die gewählten Vorlagen stehen schon auf der Tagesordnung."


def _punkte_der_sitzung(
    ergebnis: Angebot, meeting: FactionMeeting, sitzung: Any, vorhanden: _Vorhanden, *, intern: bool
) -> None:
    """Punkte der gewählten Ratssitzung in der Reihenfolge ihrer Tagesordnung."""
    from hub.ris import selectors as ris

    if sitzung is None:
        return
    punkte = ris.visible_agenda_items(sitzung)
    vorlagen = ris.papers_of_agenda_items(punkte)
    such = ergebnis.suche.lower()
    zeilen: list[Zeile] = []
    for item in punkte:
        if not item.public and not intern:
            ergebnis.gesperrt += 1
            continue
        papiere = vorlagen.get(item.pk, [])
        titel = item.name or f"TOP {item.number or ''}".strip()
        schon, nachtrag = vorhanden.fuer_punkt(item, papiere)
        zeilen.append(
            Zeile(
                schluessel=f"{PUNKT}:{item.pk}",
                titel=titel,
                nummer=item.number or "",
                vorlage=", ".join(p.reference or p.name or "Vorlage" for p in papiere),
                art=next((p.paper_type for p in papiere if p.paper_type), "") or "",
                intern=not item.public,
                schon_als=schon,
                nachtrag_zu=nachtrag.nummer if nachtrag is not None else "",
                mit_vorlage=bool(papiere),
                antrag_id=str(papiere[0].pk) if papiere else "",
                href=_vorlage_href(meeting, papiere[0]) if papiere else "",
            )
        )
    if such:
        # Suche in der Sitzung: Titel, Vorlagennummer oder Nummer des Punkts
        zeilen = [z for z in zeilen if such in f"{z.titel} {z.vorlage} {z.nummer}".lower()]
    titel = sitzung.get_display_name()
    if sitzung.start:
        titel = f"{titel}, {date_format(timezone.localtime(sitzung.start), 'l, d.m.Y')}"
    # Ohne Treffer kein leerer Abschnitt: dann sagt der Leerzustand, warum, und bietet die Suche in allen Vorlagen
    ergebnis.abschnitte = [Abschnitt(titel, zeilen)] if zeilen else []


def _wo(beratung: Any, punkt: Any) -> str:
    """Wo und wann die Vorlage beraten wird, als kurzer Satzteil."""
    gremium = beratung.gremium or "Gremium"
    sitzung = beratung.meeting
    if beratung.vergangen:
        datum = date_format(timezone.localtime(sitzung.start), "d.m.Y") if sitzung and sitzung.start else ""
        return f"zuletzt {gremium}{', ' + datum if datum else ''}"
    if sitzung is not None:
        datum = _kurzdatum(sitzung.start)
        if punkt is not None and punkt.number:
            return f"{gremium}, {datum}, TOP {punkt.number}"
        if punkt is not None:
            return f"{gremium}, {datum}"
        return f"{gremium}, {datum}, Tagesordnung folgt"
    if beratung.gremium:
        return f"{gremium}, Sitzung noch offen"
    return ""


def _zeile_aus_beratung(meeting: FactionMeeting, beratung: Any, vorhanden: _Vorhanden, *, intern: bool) -> Zeile:
    """Vorlage mit ihrer nächsten Beratung; steht sie auf einer Tagesordnung, ist der Punkt die Wahl."""
    paper = beratung.paper
    punkt = beratung.agenda_item if beratung.auf_tagesordnung else None
    # Nichtöffentlicher Ratspunkt ohne Recht dazu: nur die (öffentliche) Vorlage, ohne den Punkt
    zeige_punkt = punkt is not None and (punkt.public or intern)
    nachtrag = None
    if punkt is not None and zeige_punkt:
        schon, nachtrag = vorhanden.fuer_punkt(punkt, [paper])
    else:
        schon = vorhanden.vorlagen.get(paper.pk, "")
    wo = _wo(beratung, punkt) if punkt is None or zeige_punkt else _wo_ohne_punkt(beratung)
    return Zeile(
        schluessel=f"{PUNKT}:{punkt.pk}" if punkt is not None and zeige_punkt else f"{VORLAGE}:{paper.pk}",
        titel=paper.name or paper.reference or "Vorlage",
        vorlage=paper.reference or "",
        art=paper.paper_type or "",
        wo=wo,
        intern=punkt is not None and zeige_punkt and not punkt.public,
        schon_als=schon,
        nachtrag_zu=nachtrag.nummer if nachtrag is not None else "",
        mit_vorlage=True,
        antrag_id=str(paper.pk),
        href=_vorlage_href(meeting, paper),
    )


def _ohne_doppelte(paare: list[tuple[Zeile, Any]]) -> list[tuple[Zeile, Any]]:
    """
    Eine Zeile je Schlüssel: Stehen mehrere Vorlagen auf demselben Ratspunkt, zeigt die erste Zeile alle Nummern;
    „Änderungsantrag vorbereiten“ gilt ihrer Vorlage.
    """
    erste: dict[str, Zeile] = {}
    ergebnis: list[tuple[Zeile, Any]] = []
    for zeile, beratung in paare:
        frueher = erste.get(zeile.schluessel)
        if frueher is None:
            erste[zeile.schluessel] = zeile
            ergebnis.append((zeile, beratung))
        elif zeile.vorlage and zeile.vorlage not in frueher.vorlage.split(", "):
            frueher.vorlage = f"{frueher.vorlage}, {zeile.vorlage}" if frueher.vorlage else zeile.vorlage
    return ergebnis


def _wo_ohne_punkt(beratung: Any) -> str:
    sitzung = beratung.meeting
    return f"{beratung.gremium or 'Gremium'}, {_kurzdatum(sitzung.start)}" if sitzung is not None else ""


# =============================================================================
# Import
# =============================================================================


def _vorgeschlagene(meeting: FactionMeeting) -> dict[Any, FactionAgendaItem]:
    """Offene Vorschläge aus dem RIS (Issue #1826) dieser Sitzung je Kennung ihres Ratspunkts und ihrer Vorlagen."""
    from .models import FactionAgendaItem

    je_kennung: dict[Any, FactionAgendaItem] = {}
    for item in FactionAgendaItem.objects.filter(
        meeting=meeting, proposal_status="proposed", proposal_source=FactionAgendaItem.PROPOSAL_SOURCE_RIS
    ).prefetch_related("related_papers"):
        for kennung in (item.related_agenda_item_id, *(p.pk for p in item.related_papers.all())):
            if kennung:
                je_kennung.setdefault(kennung, item)
    return je_kennung


class UebernahmeError(Exception):
    """Import nicht möglich; die Meldung ist ein Satz für die Oberfläche."""


@dataclass
class Importergebnis:
    tops: list[FactionAgendaItem] = field(default_factory=list)
    antraege: list[Motion] = field(default_factory=list)
    aufgaben: list[Task] = field(default_factory=list)
    #: Vorhandene TOPs (Vorlage ohne Sitzung), die jetzt ihren Ratspunkt kennen
    verknuepft: int = 0


def importieren(
    meeting: FactionMeeting,
    membership: Membership,
    *,
    punkte: list[Any] | None = None,
    vorlagen: list[Any] | None = None,
    intern: list[Any] | None = None,
    antraege: list[Any] | None = None,
    parent_id: str = "",
    ris_meeting_id: Any = None,
) -> Importergebnis:
    """
    Gewählte Ratspunkte (``punkte``) und Vorlagen ohne Punkt (``vorlagen``) als TOPs anlegen.

    Öffentliche Ratspunkte und Vorlagen kommen in den öffentlichen Teil (mit ``parent_id`` als Unterpunkte dieses
    TOPs), außer ihre Kennung steht in ``intern``; nichtöffentliche Ratspunkte immer in den nichtöffentlichen Teil.
    Für Kennungen in ``antraege`` entstehen Entwurf und Aufgabe „Änderungsantrag zu …“: die Kennung einer gewählten
    Vorlage oder einer Vorlage eines gewählten Punkts; die Kennung eines Punkts meint seine erste Vorlage. Mit
    ``ris_meeting_id`` gelten nur Punkte dieser Sitzung (bisheriger Weg). Schon importierte werden übersprungen; steht
    die Vorlage eines Punkts schon ohne Punkt da, bekommt dieser TOP den Bezug (``_Vorhanden.fuer_punkt``).
    """
    from apps.work.durchlauf import zustaendigkeit
    from hub.ris import recherche
    from hub.ris import selectors as ris

    from .models import FactionAgendaItem

    bodies = _bodies(meeting)
    if bodies is None:
        raise UebernahmeError(KEINE_KOMMUNE)
    gewuenscht = [str(pid) for pid in (punkte or []) if pid]
    if ris_meeting_id:
        ris_meeting = ris.meeting(bodies, ris_meeting_id)
        if ris_meeting is None:
            raise UebernahmeError(SITZUNG_FEHLT)
        auswahl = set(gewuenscht)
        ris_punkte = [p for p in ris.visible_agenda_items(ris_meeting) if str(p.pk) in auswahl]
    else:
        ris_punkte = recherche.agenda_items_for_import(bodies, gewuenscht)
    papiere = recherche.papers_for_import(bodies, [v for v in (vorlagen or []) if v])
    if not ris_punkte and not papiere:
        raise UebernahmeError(NICHTS_GEWAEHLT)

    vorlagen_je_punkt = ris.papers_of_agenda_items(ris_punkte)
    gewaehlt = {str(p.pk) for p in ris_punkte} | {str(p.pk) for p in papiere}
    noe_wunsch = {str(k) for k in (intern or [])} & gewaehlt
    vorlagen_der_punkte = {str(p.pk) for liste in vorlagen_je_punkt.values() for p in liste}
    antrag_wunsch = {str(k) for k in (antraege or [])} & (gewaehlt | vorlagen_der_punkte)
    noe_punkte = any(not p.public for p in ris_punkte)
    if (noe_punkte or noe_wunsch) and not can_view_internal(membership):
        raise UebernahmeError(NOE_NUR_VEREIDIGTE)
    if (noe_punkte or noe_wunsch) and not meeting.nichtoeffentlich_erlaubt:
        raise UebernahmeError(NOE_AUS)
    if antrag_wunsch and (getattr(membership, "is_guest", False) or not membership.has_permission("motions.create")):
        raise UebernahmeError(ANTRAG_OHNE_RECHT)

    ergebnis = Importergebnis()
    with transaction.atomic():
        agenda.lock_meeting(meeting)
        eltern = _eltern(meeting, parent_id)
        vorhanden = _vorhanden(meeting)
        vorgeschlagen = _vorgeschlagene(meeting)

        def anlegen(titel: str, teil: str, punkt: Any, zugehoerige: list[Any]) -> FactionAgendaItem:
            unter = eltern if teil == "public" else None
            if unter is not None:
                nummer = f"{unter.number}.{unter.children.count() + 1}"
            else:
                nummer = agenda.next_number(meeting, teil)
            kennungen = [punkt.pk] if punkt is not None else []
            offen = next(
                (vorgeschlagen[k] for k in (*kennungen, *(p.pk for p in zugehoerige)) if k in vorgeschlagen), None
            )
            if offen is not None and cast(Any, offen).accept_proposal(membership):
                # Vorschlag aus dem RIS: beim Import aufnehmen statt daneben noch einmal anlegen
                item = offen
                item.number, item.visibility, item.parent = nummer, teil, unter
                item.order = agenda.next_order(meeting)
                item.related_agenda_item = punkt or item.related_agenda_item
                item.save(update_fields=["number", "visibility", "parent", "order", "related_agenda_item"])
            else:
                item = FactionAgendaItem.objects.create(
                    meeting=meeting,
                    title=titel[:TITEL_LAENGE],
                    number=nummer,
                    visibility=teil,
                    order=agenda.next_order(meeting),
                    parent=unter,
                    related_agenda_item=punkt,
                )
            if zugehoerige:
                item.related_papers.add(*zugehoerige)
            ergebnis.tops.append(item)
            for p in zugehoerige:
                vorhanden.vorlagen.setdefault(p.pk, nummer)
                vorhanden.top_je_vorlage.setdefault(p.pk, _Top(item.pk, nummer, punkt is not None, teil == "internal"))
            return item

        for punkt in ris_punkte:
            zugehoerige = vorlagen_je_punkt.get(punkt.pk, [])
            ziel = [p for p in zugehoerige if str(p.pk) in antrag_wunsch]
            if not ziel and str(punkt.pk) in antrag_wunsch:
                ziel = zugehoerige[:1]
            schon, nachtrag = vorhanden.fuer_punkt(punkt, zugehoerige)
            if schon:
                continue
            if nachtrag is not None:
                # Vorlage stand schon ohne Ratspunkt auf der Tagesordnung: Bezug nachtragen statt Dublette
                ergebnis.verknuepft += FactionAgendaItem.objects.filter(
                    pk=nachtrag.pk, related_agenda_item__isnull=True
                ).update(related_agenda_item=punkt)
                nachtrag.hat_punkt = True
                vorhanden.punkte[punkt.pk] = nachtrag.nummer
                if ziel:
                    item = FactionAgendaItem.objects.get(pk=nachtrag.pk)
                    for p in ziel:
                        _aenderungsantrag(meeting, membership, item, p, punkt.meeting, ergebnis)
                continue
            teil = "internal" if not punkt.public or str(punkt.pk) in noe_wunsch else "public"
            item = anlegen(punkt.name or f"TOP {punkt.number or ''}".strip(), teil, punkt, zugehoerige)
            vorhanden.punkte[punkt.pk] = item.number
            for p in ziel:
                _aenderungsantrag(meeting, membership, item, p, punkt.meeting, ergebnis)
        for paper in papiere:
            if paper.pk in vorhanden.vorlagen:
                continue
            teil = "internal" if str(paper.pk) in noe_wunsch else "public"
            item = anlegen(paper.name or paper.reference or "Vorlage", teil, None, [paper])
            if str(paper.pk) in antrag_wunsch:
                _aenderungsantrag(meeting, membership, item, paper, None, ergebnis)

        for sichtbarkeit in {i.visibility for i in ergebnis.tops}:
            agenda.renumber(meeting, sichtbarkeit)
        erste = next((i.related_agenda_item for i in ergebnis.tops if i.related_agenda_item_id), None)
        if erste is not None and not meeting.related_meeting_id:
            meeting.related_meeting = erste.meeting
            meeting.save(update_fields=["related_meeting", "updated_at"])
        # Zuständige gibt es wie bei der Annahme nur zu Vorschlägen aus dem RIS (Issue #1839)
        zustaendigkeit.angenommen(ergebnis.tops)
    return ergebnis


def _eltern(meeting: FactionMeeting, parent_id: str) -> Any:
    """Öffentlicher TOP, unter den die öffentlichen Punkte kommen; ``None`` ohne Wahl."""
    from .models import FactionAgendaItem

    if not parent_id:
        return None
    if not _ist_uuid(parent_id):
        raise UebernahmeError(ELTERN_FEHLT)
    eltern = FactionAgendaItem.objects.filter(
        pk=parent_id,
        meeting=meeting,
        parent__isnull=True,
        is_approval_item=False,
        proposal_status=agenda.ACTIVE,
        visibility="public",
    ).first()
    if eltern is None:
        raise UebernahmeError(ELTERN_FEHLT)
    return eltern


def faelligkeit(meeting: FactionMeeting) -> Any:
    """Bis wann der Änderungsantrag ausgearbeitet sein soll: Tag vor der Fraktionssitzung, sonst ihr Tag."""
    heute = timezone.localdate()
    tag = timezone.localtime(meeting.start).date() if meeting.start else None
    if tag is None or tag < heute:
        return None
    vortag = tag - timedelta(days=1)
    return vortag if vortag >= heute else tag


def _aenderungsantrag(
    meeting: FactionMeeting,
    membership: Membership,
    item: FactionAgendaItem,
    paper: Any,
    ris_meeting: Any,
    ergebnis: Importergebnis,
) -> None:
    """
    Entwurf „Änderungsantrag zu …“ (Art Änderungsantrag, Bezugsvorlage, privat, Federführung bei der Person) am TOP
    und die Aufgabe, ihn bis vor der Fraktionssitzung auszuarbeiten. Ein nichtöffentlicher TOP macht die Aufgabe
    nichtöffentlich (``Task.is_internal`` folgt dem TOP).
    """
    from apps.work.motions.models import Motion, MotionType
    from apps.work.tasks import services as task_services
    from apps.work.tasks.models import Task

    nummer = (paper.reference or "").strip()
    name = " ".join((paper.name or "").split())
    titel = (
        f"Änderungsantrag zu {nummer}: {name}" if nummer and name else f"Änderungsantrag: {name or nummer or 'Vorlage'}"
    )
    motion = Motion(
        organization=meeting.organization,
        author=membership,
        responsible=membership,
        title=titel[:ANTRAG_TITEL_LAENGE],
        summary=f"Änderungsantrag zur Vorlage {nummer or name}, vorbereitet für die Fraktionssitzung „{meeting.title}“.",
        status="draft",
        motion_type="amendment",
        parent_paper=paper,
        related_meeting=ris_meeting,
    )
    typ = MotionType.objects.filter(organization=meeting.organization, slug__in=ANTRAG_TYPEN).order_by("slug").first()
    if typ is not None:
        motion.document_type = typ
    motion.save()
    cast(Any, motion).apply_default_checklist()
    item.related_motions.add(motion)
    aufgabe = Task(
        title=f"Änderungsantrag zu {nummer or 'der Vorlage'} ausarbeiten"[:AUFGABE_TITEL_LAENGE],
        description=f"Aus Fraktionssitzung: {meeting.title}\nTOP: {item.number} {item.title}\nVorlage: {nummer or name}",
        assigned_to=membership,
        due_date=faelligkeit(meeting),
        related_faction_meeting=meeting,
        related_faction_agenda_item=item,
        related_motion=motion,
    )
    task_services.create_task(aufgabe, meeting.organization, membership)
    ergebnis.antraege.append(motion)
    ergebnis.aufgaben.append(aufgabe)


def _ist_uuid(wert: str) -> bool:
    import uuid

    try:
        uuid.UUID(str(wert))
    except (TypeError, ValueError):
        return False
    return True
