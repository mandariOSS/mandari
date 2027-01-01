# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Inhalte der Musterfraktion (Demo) in der Basisdemo (``setup_demo_environment``, Issue #1588).

Ordner mit Freigabe an den Gast, zwei Anträge (einer im Entwurf, einer eingereicht und mit der Vorlage im RIS
verknüpft), die Vorbereitung der kommenden Ratssitzung mit Positionen und einer Notiz sowie drei Aufgaben. Alle
Objekte entstehen über natürliche Schlüssel (Titel, Ordnername, Tagesordnungspunkt) per ``update_or_create``; ein
wiederholter Lauf aktualisiert statt zu duplizieren.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

from django.utils import timezone

from apps.common.demo_daten import DEMO_ANTRAG_SITZBAENKE, DEMO_ANTRAG_TRINKBRUNNEN, demo_ext
from apps.common.feldverschluesselung import aktualisieren_oder_anlegen
from apps.tenants.models import Membership, Organization
from apps.work.meetings.models import AgendaItemNote, AgendaItemPosition, MeetingPreparation
from apps.work.motions.models import DocumentFolder, FolderGuestShare, Motion
from apps.work.tasks.models import Task
from hub.ris import selectors as ris

#: Zähler der Ausgabe: Bezeichnung und Anzahl (``Command._count`` des Befehls)
Zaehlen = Callable[[str, int], None]


def musterfraktion_inhalte(
    org: Organization,
    *,
    vorsitz: Membership,
    mitglied: Membership,
    gast: Any,
    ratssitzung: Any,
    trinkbrunnen: Any,
    zaehlen: Zaehlen,
) -> None:
    """
    Inhalte der Musterfraktion anlegen bzw. aktualisieren.

    ``vorsitz`` und ``mitglied`` sind die Mitgliedschaften der Demo-Konten, ``gast`` das Konto des Gasts mit
    Ordner-Freigabe. ``ratssitzung`` (kommende Ratssitzung) und ``trinkbrunnen`` (Vorlage zum eingereichten Antrag)
    sind Objekte der Musterstadt im RIS.
    """
    now = timezone.now()
    today = timezone.localdate(now)

    # --- Ordner + Gast-Freigabe -----------------------------------
    folder, _ = aktualisieren_oder_anlegen(
        DocumentFolder.objects,
        "name",
        "Öffentliche Unterlagen (Demo)",
        organization=org,
        parent=None,
        defaults={"color": "blue", "created_by": vorsitz},
    )
    FolderGuestShare.objects.update_or_create(
        folder=folder,
        user=gast,
        defaults={"level": "view", "created_by": vorsitz.user},
    )
    zaehlen("Work: Ordner mit Gast-Freigabe", 1)

    # --- Dokumente / Anträge --------------------------------------
    motion_draft, _ = aktualisieren_oder_anlegen(
        Motion.objects,
        "title",
        DEMO_ANTRAG_SITZBAENKE,
        organization=org,
        defaults={
            "motion_type": "motion",
            "status": "draft",
            "visibility": "organization",
            "author": vorsitz,
            "summary": "Entwurf: Aufstellung von zehn zusätzlichen Bänken entlang der Fußgängerzone.",
            "folder": None,
        },
    )
    cast(Any, motion_draft).set_content_encrypted(
        "<h2>Antrag: Mehr Sitzgelegenheiten in der Innenstadt</h2>"
        "<p>Die Verwaltung wird beauftragt, entlang der Fußgängerzone zehn zusätzliche "
        "Sitzbänke aufzustellen. Die Kosten in Höhe von ca. 12.000 Euro brutto werden aus "
        "dem Budget für Stadtmobiliar gedeckt.</p>"
        "<p><em>Begründung:</em> Insbesondere ältere Menschen wünschen sich mehr "
        "Verweilmöglichkeiten in der Innenstadt.</p>"
    )
    motion_draft.save()

    motion_submitted, _ = aktualisieren_oder_anlegen(
        Motion.objects,
        "title",
        DEMO_ANTRAG_TRINKBRUNNEN,
        organization=org,
        defaults={
            "motion_type": "motion",
            "status": "submitted",
            "visibility": "organization",
            "author": vorsitz,
            "responsible": mitglied,
            "summary": "Eingereicht: Errichtung von drei Trinkwasserbrunnen bis Sommer 2026.",
            "submitted_at": now - timedelta(days=14),
            "folder": folder,
            "related_paper": trinkbrunnen,
            "related_meeting": ratssitzung,
        },
    )
    cast(Any, motion_submitted).set_content_encrypted(
        "<h2>Antrag: Öffentliche Trinkwasserbrunnen in der Innenstadt</h2>"
        "<p>Der Rat möge beschließen: Die Verwaltung errichtet bis Sommer 2026 drei "
        "öffentliche Trinkwasserbrunnen in der Innenstadt (Marktplatz, Stadtpark, Bahnhofsvorplatz). "
        "Die Kosten betragen ca. 45.000 Euro brutto.</p>"
        "<p><em>Begründung:</em> Angesichts zunehmender Hitzetage verbessert kostenloses "
        "Trinkwasser die Aufenthaltsqualität und die Gesundheitsvorsorge.</p>"
    )
    motion_submitted.save()
    zaehlen("Work: Dokumente/Anträge", 2)

    _vorbereitung(org, vorsitz, mitglied, ratssitzung, now)
    zaehlen("Work: Sitzungsvorbereitung (Positionen/Notizen)", 1)

    # --- Aufgaben -------------------------------------------------
    tasks_def = [
        (
            "Redebeitrag Trinkwasserbrunnen vorbereiten (Demo)",
            "Kernpunkte: Kosten, Standorte, Hitzevorsorge. Maximal 3 Minuten.",
            "in_progress",
            "high",
            vorsitz,
            vorsitz,
            10,
        ),
        (
            "Pressemitteilung zum Jugendbeirat entwerfen (Demo)",
            "Entwurf bis zwei Tage vor der Ratssitzung an alle Mitglieder schicken.",
            "todo",
            "medium",
            vorsitz,
            mitglied,
            7,
        ),
        (
            "Rückmeldungen zur Baumschutzsatzung sammeln (Demo)",
            "Hinweise aus der Bürgersprechstunde zusammentragen und im Wiki ablegen.",
            "todo",
            "low",
            mitglied,
            mitglied,
            21,
        ),
    ]
    for title, description, status, priority, created_by, assigned_to, due_in in tasks_def:
        aktualisieren_oder_anlegen(
            Task.objects,
            "title",
            title,
            organization=org,
            defaults={
                "description": description,
                "visibility": "organization",
                "status": status,
                "priority": priority,
                "created_by": created_by,
                "assigned_to": assigned_to,
                "due_date": today + timedelta(days=due_in),
            },
        )
    zaehlen("Work: Aufgaben", len(tasks_def))


def _vorbereitung(org: Organization, vorsitz: Membership, mitglied: Membership, ratssitzung: Any, now: Any) -> None:
    """Vorbereitung der kommenden Ratssitzung: Notiz, Positionen zu den eigenen Anträgen, Notiz zur Eröffnung."""
    prep, _ = MeetingPreparation.objects.update_or_create(
        organization=org,
        meeting=ratssitzung,
        defaults={
            "membership": vorsitz,
            "is_prepared": True,
            "prepared_at": now,
            "prepared_by": vorsitz,
        },
    )
    cast(Any, prep).set_notes_encrypted(
        "Demo-Notiz: Schwerpunkt der Sitzung sind unsere beiden Anträge "
        "(Trinkwasserbrunnen, Jugendbeirat). Redebeitrag übernimmt Vera."
    )
    prep.save()

    kennungen = {nummer: demo_ext("agendaitem", f"rat-3-{nummer}") for nummer in (1, 2, 3)}
    tops = {top.external_id: top for top in ris.agenda_items_by_external_id(kennungen.values())}
    top_eroeffnung, top_trinkbrunnen, top_jugendbeirat = (tops[kennungen[nummer]] for nummer in (1, 2, 3))

    pos1, _ = AgendaItemPosition.objects.update_or_create(
        organization=org,
        agenda_item=top_trinkbrunnen,
        defaults={"preparation": prep, "position": "for", "is_final": True, "set_by": vorsitz},
    )
    cast(Any, pos1).set_reasoning_encrypted("Eigener Antrag - geschlossene Zustimmung der Fraktion.")
    pos1.save()

    pos2, _ = AgendaItemPosition.objects.update_or_create(
        organization=org,
        agenda_item=top_jugendbeirat,
        defaults={"preparation": prep, "position": "for", "is_final": False, "set_by": mitglied},
    )
    cast(Any, pos2).set_reasoning_encrypted("Zustimmung mit Prüfauftrag zur Geschäftsordnung des Beirats.")
    pos2.save()

    note, _ = AgendaItemNote.objects.update_or_create(
        organization=org,
        agenda_item=top_eroeffnung,
        author=vorsitz,
        defaults={"visibility": "organization"},
    )
    cast(Any, note).set_content_encrypted("Demo-Notiz: Zu Beginn Dringlichkeitsantrag zur Tagesordnung ankündigen.")
    note.save()
