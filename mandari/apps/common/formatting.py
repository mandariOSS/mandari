# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kleinsthelfer für Datum, Geldbeträge, Dateigröße und Personennamen, die vorher mehrfach kopiert waren.

Die Namen sind fest deutsch und bewusst nicht aus ``django.utils.dates`` übersetzt: Viele Aufrufer
laufen in Hintergrundaufgaben oder Befehlen, und die Ausgabe soll unabhängig von der aktiven Sprache
dieselbe bleiben.
"""

import re
from collections.abc import Iterable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

#: Monatsnamen, Index = Monatsnummer (Index 0 bleibt leer)
MONTH_NAMES = [
    "",
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
]

#: Kurze Monatsnamen, Index 0 = Januar (Diagramme, Kalender)
MONTH_ABBREVIATIONS = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]

#: Wochentage als Auswahl, 0 = Montag wie ``date.weekday()``
WEEKDAY_CHOICES = [
    (0, "Montag"),
    (1, "Dienstag"),
    (2, "Mittwoch"),
    (3, "Donnerstag"),
    (4, "Freitag"),
    (5, "Samstag"),
    (6, "Sonntag"),
]


def parse_iso_date(value: str | None) -> date | None:
    """Datum im Format JJJJ-MM-TT aus einer Formulareingabe; leer oder ungültig ergibt ``None``."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


#: Betrag mit deutscher Tausendergruppierung („1.234,56“) bzw. ohne („1234,56“, „1234.56“)
_MONEY_GROUPED = re.compile(r"^[1-9]\d{0,2}(?:\.\d{3})+(?:,\d{1,2})?$")
_MONEY_PLAIN = re.compile(r"^\d+(?:[.,]\d{1,2})?$")


def parse_money(value: Any) -> Decimal | None:
    """
    Geldbetrag aus einer Formulareingabe mit höchstens zwei Nachkommastellen; sonst ``None``.

    Deutsch mit Tausenderpunkt („1.000“, „1.000,50“) wie im Platzhalter „300,00“, dazu „300.50“.
    Mehr als zwei Nachkommastellen, Exponenten („1e3“) und Vorzeichen gelten als ungültig – nichts wird
    stillschweigend gerundet. Ungültig ist auch eine Zahl mit mehr Stellen, als ``Decimal`` genau rechnet.
    """
    text = "".join(str(value or "").replace("€", "").split())
    if _MONEY_GROUPED.match(text):
        text = text.replace(".", "").replace(",", ".")
    elif _MONEY_PLAIN.match(text):
        text = text.replace(",", ".")
    else:
        return None
    try:
        return Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def format_money(amount: Decimal) -> str:
    """Betrag deutsch mit zwei Nachkommastellen und Euro-Zeichen, z. B. „1.000,50 €“."""
    text = f"{amount:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    return f"{text} €"


def format_count(n: int) -> str:
    """Ganze Zahl mit Tausenderpunkt: „1.234“."""
    return f"{n:,}".replace(",", ".")


def count_label(n: int, singular: str, plural: str | None = None) -> str:
    """
    Anzahl mit Wort, Tausender mit Punkt: „1 Entwurf“, „3 Entwürfe“, „1.234 Vorgänge“.

    Ohne ``plural`` bleibt das Wort unverändert („2 eingereicht“). Zahlen stehen in Work im Satz statt
    in Zählerkacheln (Issue #851).
    """
    word = singular if n == 1 or plural is None else plural
    return f"{format_count(n)} {word}"


def join_parts(parts: Iterable[str]) -> str:
    """Teile als Aufzählung im Satz: „a“, „a und b“, „a, b und c“; leere Teile entfallen."""
    items = [part for part in parts if part]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " und " + items[-1]


def human_size(size: float, *, whole_bytes: bool = False) -> str:
    """
    Dateigröße lesbar, z. B. „1.5 MB“.

    Mit ``whole_bytes`` stehen Größen unter 1 KB ohne Nachkommastelle („512 B“ statt „512.0 B“).
    """
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size} {unit}" if whole_bytes and unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


#: Anzeige für Inhalte, deren Mitglied aus der Organisation entfernt wurde (Issue #420)
FORMER_MEMBER = "Ehemaliges Mitglied"
FORMER_MEMBER_INITIALS = "EM"

#: Länge eines gesicherten Namens: Vor- und Nachname (je 150 Zeichen) mit Leerzeichen (Issue #591)
MEMBER_NAME_MAX_LENGTH = 301


def member_name(membership: Any, snapshot: str = "") -> str:
    """
    Anzeigename einer Mitgliedschaft.

    Ist der Verweis geleert (Mitglied entfernt), gilt der gesicherte Name des Eintrags
    (``snapshot``, Issue #591), ohne ihn „Ehemaliges Mitglied“.
    """
    if not membership:
        return snapshot or FORMER_MEMBER
    return str(membership.user.get_display_name())


#: Anzeige im Team für ein Konto ohne Namen, das seine Adresse nicht zeigt
NAMELESS_MEMBER = "Mitglied"


def team_display_name(user: Any) -> str:
    """
    Name einer Person in Teamverzeichnis und Teamprofil.

    Der volle Name; hat das Konto keinen, die E-Mail-Adresse nur, wenn die Person sie im Team zeigt
    (``User.settings["profile"]["show_email"]``, Standard ja), sonst „Mitglied“.
    """
    name = str(user.get_full_name() or "").strip()
    if name:
        return name
    profile = (getattr(user, "settings", None) or {}).get("profile") or {}
    return str(user.email) if profile.get("show_email", True) else NAMELESS_MEMBER


def member_name_snapshot(membership: Any) -> str:
    """Name einer Mitgliedschaft zum Sichern an Protokoll- und Anwesenheitseinträgen (Issue #591)."""
    if not membership:
        return ""
    return str(membership.user.get_display_name())[:MEMBER_NAME_MAX_LENGTH]


def member_initials(membership: Any) -> str:
    """Initialen für Avatare; „EM“ für ein ehemaliges Mitglied."""
    if not membership:
        return FORMER_MEMBER_INITIALS
    return str(membership.user.get_initials())
