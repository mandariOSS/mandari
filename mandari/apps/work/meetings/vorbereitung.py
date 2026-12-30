# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsvorbereitung (#856): feste Werte der Seite ``work/meetings/vorbereitung/seite.html``.

Positionen für Leiste, Blatt und Legende kommen aus ``AgendaItemPosition.POSITION_CHOICES``. Der Reiter „Aufgaben“ bekommt Rechte, Zahl der sichtbaren Aufgaben
je TOP, die Liste der möglichen Zuständigen und den Endpunkt zum Abhaken (``aufgaben_config``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypedDict

from django.urls import reverse

from apps.common.formatting import member_name
from apps.work.tasks import selectors as task_selectors

from .models import AgendaItemPosition

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization

#: Tagesordnung, Unterlagen groß, Arbeit der Fraktion, Leiste unten
VORLAGE = "work/meetings/vorbereitung/seite.html"
#: Vier gleichrangige Positionen in der Leiste (in dieser Reihenfolge); alle übrigen stehen unter „Andere …“
HAUPT_POSITIONEN = ("for", "against", "abstain", "open")
#: Letzter Eintrag unter „Andere …“ („Eigener Text …“): daneben ein Textfeld für genau diesen TOP (#1856)
EIGENE_POSITION = "other"
#: Farbklasse des Positionspunkts (static/css/work-vorbereitung.css), immer zusammen mit dem Text
POSITIONS_KLASSEN = {"for": "zustimmung", "against": "ablehnung", "abstain": "enthaltung", "open": "offen"}


class Positionen(TypedDict):
    """Positionen der Vorbereitung als (Code, Beschriftung[, Farbklasse])."""

    positionen_haupt: list[tuple[str, str, str]]
    positionen_andere: list[tuple[str, str]]
    positionen_alle: list[tuple[str, str, str]]
    eigene_position: str


def positionen_fuer_leiste() -> Positionen:
    """Positionen für Leiste, Blatt und Legende (Werte aus ``POSITION_CHOICES``)."""
    labels = {code: str(label) for code, label in AgendaItemPosition.POSITION_CHOICES}
    andere = [code for code in labels if code not in HAUPT_POSITIONEN]
    return {
        "positionen_haupt": [(code, labels[code], POSITIONS_KLASSEN[code]) for code in HAUPT_POSITIONEN],
        "positionen_andere": [(code, labels[code]) for code in andere if code != EIGENE_POSITION],
        "positionen_alle": [
            (code, labels[code], POSITIONS_KLASSEN.get(code, "andere")) for code in (*HAUPT_POSITIONEN, *andere)
        ],
        "eigene_position": EIGENE_POSITION,
    }


def redner(organization: Organization) -> list[dict[str, str]]:
    """Mitglieder für „Es redet“ (Issue #1839), nach Namen: alle aktiven ohne Gastzugänge."""
    return sorted(
        ({"id": str(m.id), "name": member_name(m)} for m in task_selectors.assignable_members(organization)),
        key=lambda eintrag: eintrag["name"].casefold(),
    )


def aufgaben_config(
    organization: Organization,
    membership: Membership,
    agenda_item_ids: list[Any],
    *,
    darf_sehen: bool,
    darf_anlegen: bool,
) -> dict[str, Any]:
    """
    Reiter „Aufgaben“ der neuen Vorbereitung: Rechte, Zahl der sichtbaren Aufgaben je TOP, mögliche Zuständige.

    Gastzugänge sehen und erstellen keine Aufgaben (wie im Aufgaben-Modul). ``darf_sehen``/``darf_anlegen`` sind die
    Rechte „Aufgaben anzeigen“/„Aufgaben erstellen“ der Mitgliedschaft. ``abhaken`` ist der Endpunkt des
    Aufgabenboards (Aktion ``toggle_complete``, prüft selbst, ob das Mitglied die Aufgabe bearbeiten darf).
    """
    darf_sehen = darf_sehen and not membership.is_guest
    darf_anlegen = darf_anlegen and darf_sehen
    return {
        "darfSehen": darf_sehen,
        "darfAnlegen": darf_anlegen,
        "zahlen": task_selectors.task_counts_for_agenda_items(organization, membership, agenda_item_ids)
        if darf_sehen
        else {},
        "ich": str(membership.id),
        "abhaken": reverse("work:tasks_api", kwargs={"org_slug": organization.slug}) if darf_sehen else "",
        "mitglieder": redner(organization) if darf_anlegen else [],
    }
