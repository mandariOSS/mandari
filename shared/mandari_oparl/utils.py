"""
OParl Utility Functions

Deterministic UUID generation, datetime/date parsing for OParl data.
"""

from datetime import UTC, date, datetime
from uuid import UUID

from .ids import canonical_id


def generate_uuid(external_id: str) -> UUID:
    """
    Kanonische Kennung aus der externen ID (Alias von :func:`mandari_oparl.ids.canonical_id`).

    Bleibt für bestehende Aufrufer erhalten; neuer Code verwendet ``canonical_id``.
    """
    return canonical_id(external_id)


def parse_datetime(value: str | None) -> datetime | None:
    """
    Parse OParl datetime string to datetime object.

    Angaben, die kein Text sind, und Zeitpunkte außerhalb des Kalenders gelten als nicht angegeben: Programme mit .NET
    schreiben für „kein Datum“ ``0001-01-01T00:00:00+01:00``, in UTC liegt das vor dem Jahr 1 und ließ sich nicht
    speichern.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        # Handle various ISO 8601 formats
        value = value.replace("Z", "+00:00")
        # Handle dates without time
        if "T" not in value:
            return datetime.fromisoformat(f"{value}T00:00:00+00:00")
        zeitpunkt = datetime.fromisoformat(value)
        if zeitpunkt.tzinfo is not None:
            zeitpunkt.astimezone(UTC)
        return zeitpunkt
    except (ValueError, OverflowError):
        return None


def parse_date(value: str | None) -> date | None:
    """Parse OParl date string to date object (date-only, no time)."""
    if not value or not isinstance(value, str):
        return None
    try:
        # Strip time part if present
        date_str = value.split("T")[0]
        return date.fromisoformat(date_str)
    except ValueError:
        return None
