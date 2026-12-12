# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einen Termin aus iCalendar-Daten lesen (RFC 5545), für den Abgleich über CalDAV (Issue #1489, Schritt 3).

Gelesen wird nur, was ein Termin in Work kennt: Kennung (UID), Titel, Beginn, Ende oder Dauer, ganztägig und Ort. Die
Beschreibung bleibt in Work und wird weder ausgeliefert noch übernommen (wie beim Kalender-Abruf). Nicht möglich und
deshalb abgelehnt (``TerminUnpassendError`` mit Satz): Serien (RRULE, RDATE), mehrere Termine in einer Datei und
Termine mit Uhrzeit über mehrere Tage. Zeiten mit TZID nach IANA-Name (``Europe/Berlin``), in UTC („Z“) oder
ohne Zone (dann Ortszeit der Anwendung); unbekannte Zonennamen gelten ebenfalls als Ortszeit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone

#: Größte Datei, die gelesen wird
MAX_BYTES: Final = 256 * 1024

_DAUER = re.compile(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


class TerminUnpassendError(ValueError):
    """Die Daten lassen sich nicht als Termin in Work speichern; der Text erklärt warum."""


@dataclass(frozen=True)
class GelesenerTermin:
    uid: str
    titel: str
    tag: date
    ganztaegig: bool
    beginn: time | None
    ende: time | None
    letzter_tag: date | None
    ort: str


@dataclass
class _Eigenschaft:
    name: str
    parameter: dict[str, str]
    wert: str


def _entfalten(text: str) -> list[str]:
    """Zeilen entfalten: Eine Fortsetzung beginnt mit Leerzeichen oder Tabulator (RFC 5545, 3.1)."""
    zeilen: list[str] = []
    for zeile in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if zeile[:1] in (" ", "\t") and zeilen:
            zeilen[-1] += zeile[1:]
        elif zeile:
            zeilen.append(zeile)
    return zeilen


def _eigenschaft(zeile: str) -> _Eigenschaft:
    """Name, Parameter und Wert einer Zeile; Doppelpunkte in Anführungszeichen gehören zu einem Parameter."""
    in_text = False
    trenner = -1
    for nummer, zeichen in enumerate(zeile):
        if zeichen == '"':
            in_text = not in_text
        elif zeichen == ":" and not in_text:
            trenner = nummer
            break
    if trenner < 0:
        return _Eigenschaft(zeile.upper(), {}, "")
    kopf, wert = zeile[:trenner], zeile[trenner + 1 :]
    teile = kopf.split(";")
    parameter = {}
    for teil in teile[1:]:
        schluessel, _, inhalt = teil.partition("=")
        parameter[schluessel.upper()] = inhalt.strip('"')
    return _Eigenschaft(teile[0].upper(), parameter, wert)


def _text(wert: str) -> str:
    """Text entschlüsseln (\\n, \\, \\; \\\\)."""
    ergebnis = []
    zeichen = iter(wert)
    for c in zeichen:
        if c == "\\":
            folgend = next(zeichen, "")
            ergebnis.append("\n" if folgend in ("n", "N") else folgend)
        else:
            ergebnis.append(c)
    return "".join(ergebnis)


def _zeitpunkt(eigenschaft: _Eigenschaft) -> tuple[datetime | date, bool]:
    """(Zeitpunkt in Ortszeit oder Tag, ganztägig)."""
    wert = eigenschaft.wert.strip()
    try:
        if eigenschaft.parameter.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", wert):
            return datetime.strptime(wert[:8], "%Y%m%d").date(), True
        if wert.endswith("Z"):
            utc = datetime.strptime(wert[:-1], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
            return timezone.localtime(utc), False
        naiv = datetime.strptime(wert[:15], "%Y%m%dT%H%M%S")
    except ValueError:
        raise TerminUnpassendError("Der Zeitpunkt des Termins ist nicht lesbar.") from None
    zone = eigenschaft.parameter.get("TZID", "")
    try:
        bewusst = naiv.replace(tzinfo=ZoneInfo(zone)) if zone else timezone.make_aware(naiv)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        bewusst = timezone.make_aware(naiv)
    return timezone.localtime(bewusst), False


def _dauer(wert: str) -> timedelta:
    treffer = _DAUER.fullmatch(wert.strip())
    if treffer is None:
        raise TerminUnpassendError("Die Dauer des Termins ist nicht lesbar.")
    vorzeichen, wochen, tage, stunden, minuten, sekunden = treffer.groups()
    dauer = timedelta(
        weeks=int(wochen or 0),
        days=int(tage or 0),
        hours=int(stunden or 0),
        minutes=int(minuten or 0),
        seconds=int(sekunden or 0),
    )
    return -dauer if vorzeichen == "-" else dauer


def lesen(daten: bytes) -> GelesenerTermin:
    """Genau einen Termin (VEVENT) aus einer iCalendar-Datei lesen; wirft ``TerminUnpassendError``."""
    if len(daten) > MAX_BYTES:
        raise TerminUnpassendError("Die Datei ist zu groß.")
    try:
        # „utf-8-sig“: Eine Byte-Reihenfolge-Marke am Anfang (manche Programme schreiben sie) wird übergangen
        text = daten.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise TerminUnpassendError("Die Datei ist nicht in UTF-8.") from None
    try:
        return _termin(text)
    except (OverflowError, OSError):
        # Zeitpunkte am Rand des Kalenders oder riesige Dauern (P99999999W)
        raise TerminUnpassendError("Der Zeitpunkt des Termins ist nicht lesbar.") from None


def _termin(text: str) -> GelesenerTermin:
    termine: list[list[_Eigenschaft]] = []
    tiefe: list[str] = []
    for zeile in _entfalten(text):
        eigenschaft = _eigenschaft(zeile)
        if eigenschaft.name == "BEGIN":
            tiefe.append(eigenschaft.wert.upper())
            if tiefe == ["VCALENDAR", "VEVENT"]:
                termine.append([])
            continue
        if eigenschaft.name == "END":
            if tiefe:
                tiefe.pop()
            continue
        if tiefe == ["VCALENDAR", "VEVENT"]:
            termine[-1].append(eigenschaft)
    if not termine:
        raise TerminUnpassendError("Die Datei enthält keinen Termin.")
    if len(termine) > 1:
        raise TerminUnpassendError("Serien und Ausnahmen von Serien sind in mandari nicht möglich.")
    felder = {eigenschaft.name: eigenschaft for eigenschaft in termine[0]}
    if "RRULE" in felder or "RDATE" in felder or "RECURRENCE-ID" in felder:
        raise TerminUnpassendError("Serien sind in mandari nicht möglich; bitte einzelne Termine anlegen.")
    uid = felder["UID"].wert.strip() if "UID" in felder else ""
    if not uid or "DTSTART" not in felder:
        raise TerminUnpassendError("Dem Termin fehlen Kennung oder Beginn.")
    beginn, ganztaegig = _zeitpunkt(felder["DTSTART"])
    ende: datetime | date | None = None
    if "DTEND" in felder:
        ende, _ = _zeitpunkt(felder["DTEND"])
    elif "DURATION" in felder:
        ende = beginn + _dauer(felder["DURATION"].wert)
    titel = _text(felder["SUMMARY"].wert).strip() if "SUMMARY" in felder else ""
    ort = _text(felder["LOCATION"].wert).strip() if "LOCATION" in felder else ""
    if ganztaegig:
        tag = beginn if isinstance(beginn, date) and not isinstance(beginn, datetime) else beginn.date()
        letzter: date | None = None
        if ende is not None:
            ende_tag = ende if not isinstance(ende, datetime) else ende.date()
            # Das Ende ganztägiger Termine ist der Tag danach (RFC 5545)
            letzter = max(tag, ende_tag - timedelta(days=1))
        return GelesenerTermin(uid[:255], titel[:200] or "Termin", tag, True, None, None, letzter, ort[:500])
    assert isinstance(beginn, datetime)
    ende_zeit: time | None = None
    if isinstance(ende, datetime) and ende > beginn:
        if ende.date() != beginn.date() and not (
            ende.date() == beginn.date() + timedelta(days=1) and ende.time() == time.min
        ):
            raise TerminUnpassendError("Termine mit Uhrzeit über mehrere Tage sind in mandari nicht möglich.")
        ende_zeit = ende.time() if ende.date() == beginn.date() else time(23, 59)
    return GelesenerTermin(
        uid[:255],
        titel[:200] or "Termin",
        beginn.date(),
        False,
        beginn.time().replace(second=0, microsecond=0),
        ende_zeit.replace(second=0, microsecond=0) if ende_zeit else None,
        None,
        ort[:500],
    )
