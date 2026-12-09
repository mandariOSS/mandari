# SPDX-License-Identifier: AGPL-3.0-or-later
"""Daten von Session, die ältere Images falsch lesen (``apps.common.rueckfall``, ``manage.py rueckfall_pruefen``)."""

from __future__ import annotations

from django.db import connection
from django.db.models import Q

from apps.common.rueckfall import sperre


@sperre(
    "session",
    "0086_entschaedigung_regeln_profile_fraktionssitzungen",
    "Entschädigungsposten einer anderen Art als Sitzungsgeld oder ohne Anwesenheit: Ältere Images zeigen sie als "
    "Sitzungsgeld oder scheitern an ihnen (Issue #152)",
)
def entschaedigungsposten_neuer_art() -> int:
    from apps.session.models import POSTENART_SITZUNGSGELD, SessionAllowance

    return SessionAllowance.objects.filter(~Q(kind=POSTENART_SITZUNGSGELD) | Q(attendance__isnull=True)).count()


@sperre(
    "session",
    "0091_zahlungsauftraege",
    "Entschädigungsposten im Stand „übergeben“ oder „Rückläufer“ oder Zahlungsaufträge: Ältere Images kennen diese "
    "Stände nicht, zeigen sie weder in Listen noch in Summen und haben keinen Adapter, der angeordnete Aufträge zu "
    "Ende bucht (deren Posten blieben gebunden); ihr Modell kennt die Aufträge nicht, deren Fremdschlüssel verhinderte "
    "dann das Löschen eines Mandanten (Issue #593)",
)
def entschaedigungsposten_im_finanzverfahren() -> int:
    """
    In einer Anweisung (ein Datenbankstand): Ein Adapter, der während der Prüfung einen Auftrag bestätigt, verschiebt
    sonst einen Posten zwischen den Zählungen. Aufträge zählen in jedem Stand; ohne sie entstehen keine neuen Stände.
    """
    from apps.session.models import SessionAllowance, SessionZahlungsauftrag

    posten = SessionAllowance._meta.db_table
    auftraege = SessionZahlungsauftrag._meta.db_table
    abfrage = (
        f"SELECT (SELECT count(*) FROM {posten} WHERE status IN (%s, %s)) "  # noqa: S608 – Tabellen aus dem Modell
        f"+ (SELECT count(*) FROM {auftraege})"
    )
    with connection.cursor() as cursor:
        cursor.execute(abfrage, ["transferred", "returned"])
        zeile = cursor.fetchone()
    return int(zeile[0]) if zeile else 0
