# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsamer ICS-/iCalendar-Baustein (Issue #29).

Erzeugt RFC-5545-konforme Kalenderanhänge (VCALENDAR/VEVENT) für
Einladungs-E-Mails — wiederverwendbar für Session-Ladungen und
Work-Fraktionssitzungen.
"""

import re
from datetime import UTC, datetime
from typing import Any

from django.utils import timezone

PRODID = "-//mandari//Sitzungsdienst//DE"


#: Steuerzeichen (C0 ohne Tabulator, DEL, C1) sowie die Unicode-Zeilen- und Absatztrenner
_STEUERZEICHEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")


def _escape(value: str) -> str:
    """
    Text nach RFC 5545 escapen (Backslash, Semikolon, Komma, Zeilenumbruch).

    Jede Schreibweise eines Zeilenumbruchs wird zu ``\\n``, auch ein einzelnes CR; übrige Steuerzeichen entfallen.
    Der Text bleibt so im Wert einer Eigenschaft: Mailprogramme und die E-Mail-Bibliothek behandeln auch ein
    einzelnes CR und weitere Trennzeichen als Zeilenende, und eine neue Zeile wäre eine neue Eigenschaft.
    """
    if not value:
        return ""
    value = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    return _STEUERZEICHEN.sub("", value)


def _einzeilig(value: str) -> str:
    """Wert, der nicht wie Text maskiert wird (Adresse, URL): ohne Zeilenumbrüche und Steuerzeichen."""
    return _STEUERZEICHEN.sub("", value.replace("\r", "").replace("\n", "").replace("\t", ""))


def _fold(line: str) -> str:
    """Zeilen länger als 75 Oktette falten (RFC 5545, Fortsetzung mit Leerzeichen)."""
    encoded = line.encode("utf-8")
    if len(encoded) <= 75:
        return line
    parts = []
    current = b""
    for char in line:
        char_bytes = char.encode("utf-8")
        limit = 75 if not parts else 74  # Fortsetzungszeilen beginnen mit Leerzeichen
        if len(current) + len(char_bytes) > limit:
            parts.append(current.decode("utf-8"))
            current = char_bytes
        else:
            current += char_bytes
    if current:
        parts.append(current.decode("utf-8"))
    return parts[0] + "\r\n" + "\r\n".join(" " + p for p in parts[1:])


def _format_dt(value: datetime) -> str:
    """Zeitstempel als UTC im ICS-Format (YYYYMMDDTHHMMSSZ)."""
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _format_tag(value: datetime) -> str:
    """Kalendertag in der Zeitzone der Anwendung (YYYYMMDD), für ganztägige Termine."""
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    return timezone.localtime(value).strftime("%Y%m%d")


def _vevent_lines(
    *,
    uid: str,
    summary: str,
    start: datetime,
    end: datetime | None = None,
    description: str = "",
    location: str = "",
    organizer_name: str = "",
    organizer_email: str = "",
    sequence: int = 0,
    status: str = "CONFIRMED",
    url: str = "",
    all_day: bool = False,
    dtstamp: datetime | None = None,
) -> list[str]:
    """
    Zeilen eines einzelnen VEVENT (gemeinsam für Einzel-ICS und Feeds); ``url`` ist die Seite des Termins.

    ``all_day``: ganztägiger Termin, Beginn und Ende als Kalendertage; das Ende ist wie in RFC 5545 der Tag nach
    dem letzten Tag.
    """
    lines = [
        "BEGIN:VEVENT",
        f"UID:{_escape(uid)}",
        f"DTSTAMP:{_format_dt(dtstamp or timezone.now())}",
        f"DTSTART;VALUE=DATE:{_format_tag(start)}" if all_day else f"DTSTART:{_format_dt(start)}",
    ]
    if end is not None:
        lines.append(f"DTEND;VALUE=DATE:{_format_tag(end)}" if all_day else f"DTEND:{_format_dt(end)}")
    lines.append(f"SUMMARY:{_escape(summary)}")
    if location:
        lines.append(f"LOCATION:{_escape(location)}")
    if description:
        lines.append(f"DESCRIPTION:{_escape(description)}")
    if url:
        # URI-Wert (RFC 5545, 3.8.4.6): nicht wie Text maskieren
        lines.append(f"URL:{_einzeilig(url)}")
    if organizer_email:
        cn = f";CN={_escape(organizer_name)}" if organizer_name else ""
        lines.append(f"ORGANIZER{cn}:mailto:{_einzeilig(organizer_email)}")
    lines.extend(
        [
            f"SEQUENCE:{sequence}",
            f"STATUS:{status}",
            "END:VEVENT",
        ]
    )
    return lines


def build_ics_event(
    *,
    uid: str,
    summary: str,
    start: datetime,
    end: datetime | None = None,
    description: str = "",
    location: str = "",
    organizer_name: str = "",
    organizer_email: str = "",
    method: str = "PUBLISH",
    sequence: int = 0,
    status: str = "CONFIRMED",
    url: str = "",
) -> bytes:
    """
    Einzelnes VEVENT als vollständige ICS-Datei erzeugen.

    Args:
        uid: stabile, weltweit eindeutige Ereignis-ID (z. B. "<meeting-uuid>@mandari")
        summary: Titel des Termins
        start/end: Beginn/Ende (aware oder naiv in lokaler Zeit)
        description: Beschreibungstext
        location: Ort
        organizer_name/organizer_email: optionaler Organisator
        method: PUBLISH (Standard) oder REQUEST
        sequence: Versionszähler bei Aktualisierungen
        status: CONFIRMED (Standard) oder CANCELLED
        url: Seite des Termins (optional)

    Returns:
        bytes: ICS-Inhalt (UTF-8, CRLF-Zeilenenden)
    """
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        f"METHOD:{method}",
    ]
    lines.extend(
        _vevent_lines(
            uid=uid,
            summary=summary,
            start=start,
            end=end,
            description=description,
            location=location,
            organizer_name=organizer_name,
            organizer_email=organizer_email,
            sequence=sequence,
            status=status,
            url=url,
        )
    )
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold(line) for line in lines) + "\r\n").encode("utf-8")


def build_ics_feed(events: list[dict], *, name: str = "mandari Sitzungen") -> bytes:
    """
    Abonnierbaren Kalender-Feed (mehrere VEVENTs) erzeugen (Issue #70).

    Args:
        events: Liste von dicts mit den Argumenten von :func:`_vevent_lines`
            (uid, summary, start, optional end/description/location/status/sequence/url/all_day)
        name: Kalendername (X-WR-CALNAME)

    Returns:
        bytes: ICS-Inhalt (UTF-8, CRLF-Zeilenenden)
    """
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "METHOD:PUBLISH",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_escape(name)}",
    ]
    for event in events:
        lines.extend(_vevent_lines(**event))
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold(line) for line in lines) + "\r\n").encode("utf-8")


def build_ics_object(event: dict[str, Any]) -> bytes:
    """
    Ein einzelnes Kalenderobjekt für CalDAV (RFC 4791, 4.1): VCALENDAR mit genau einem VEVENT und ohne METHOD.

    Args:
        event: Argumente von :func:`_vevent_lines` (uid, summary, start, optional end/location/url/all_day …)

    Returns:
        bytes: ICS-Inhalt (UTF-8, CRLF-Zeilenenden)
    """
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN"]
    lines.extend(_vevent_lines(**event))
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold(line) for line in lines) + "\r\n").encode("utf-8")
